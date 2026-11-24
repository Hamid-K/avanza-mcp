import { defineComponent, ref, computed, nextTick, onMounted, onUnmounted, watch } from "vue";
import { ApiError } from "../api.js";
import { store } from "../store.js";

const PERIODS = [
  ["ONE_WEEK", "1W"], ["ONE_MONTH", "1M"], ["THREE_MONTHS", "3M"],
  ["YEAR_TO_DATE", "YTD"], ["ONE_YEAR", "1Y"], ["THREE_YEARS", "3Y"], ["SINCE_START", "All"],
];
const RESOLUTIONS = [
  ["MINUTE", "1 min"], ["FIVE_MINUTES", "5 min"], ["THIRTY_MINUTES", "30 min"],
  ["HOUR", "1 hour"], ["DAY", "Daily"], ["WEEK", "Weekly"], ["MONTH", "Monthly"],
];
const TV_INTERVALS = { MINUTE: "1", FIVE_MINUTES: "5", THIRTY_MINUTES: "30", HOUR: "60", DAY: "D", WEEK: "W", MONTH: "M" };
const TV_RANGES = { ONE_WEEK: "5D", ONE_MONTH: "1M", THREE_MONTHS: "3M", YEAR_TO_DATE: "YTD", ONE_YEAR: "12M", THREE_YEARS: "36M", SINCE_START: "ALL" };
const DAY_RESOLUTIONS = new Set(["DAY", "WEEK", "MONTH", "QUARTER", "DAILY", "D", "1D", "W", "M"]);
const POLL_MS = 10_000;
const REQUEST_TIMEOUT_MS = 12_000;
const SOURCE_LABELS = {
  AVANZA_CHART: "Avanza prices", AVANZA_MARKET_GUIDE: "Avanza event dates",
  TRADINGVIEW: "Earnings dates", AVANZA_TRANSACTIONS: "My transactions", AVANZA_STOPLOSS: "My stops",
};
const priceFormatter = new Intl.NumberFormat("sv-SE", { maximumFractionDigits: 4 });

export function chartResolution(value, fallback = "DAY") {
  const aliases = { DAILY: "DAY", D: "DAY", "1D": "DAY", W: "WEEK", "1W": "WEEK", M: "MONTH", "1M": "MONTH" };
  const text = typeof value === "string" ? value.trim().toUpperCase() : "";
  const canonical = aliases[text] || text;
  return RESOLUTIONS.some(([key]) => key === canonical) || canonical === "QUARTER" ? canonical : fallback;
}

function loadChartPreference(key, fallback, valid) {
  try {
    const value = localStorage.getItem(`avanza.web.layout.${key}`);
    return value !== null && valid(value) ? value : fallback;
  } catch { return fallback; }
}

function number(value) {
  if (value === null || value === undefined || value === "" || typeof value === "boolean") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function epoch(value) {
  if (value === null || value === undefined || value === "") return null;
  const numeric = typeof value === "number" || /^\d+(\.\d+)?$/.test(String(value)) ? number(value) : null;
  const seconds = numeric === null ? Date.parse(String(value)) / 1000 : numeric >= 1e11 ? numeric / 1000 : numeric;
  return Number.isFinite(seconds) && seconds >= 0 && seconds <= 253402300799 ? Math.floor(seconds) : null;
}

function day(value) {
  if (value && typeof value === "object") {
    value = `${value.year}-${String(value.month).padStart(2, "0")}-${String(value.day).padStart(2, "0")}`;
  }
  const text = String(value || "").slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(text)) return "";
  const timestamp = epoch(`${text}T00:00:00Z`);
  return timestamp !== null && new Date(timestamp * 1000).toISOString().slice(0, 10) === text ? text : "";
}

function timeEpoch(value) {
  const date = day(value);
  return date ? epoch(`${date}T00:00:00Z`) : epoch(value);
}

// Daily bars keep their supplied calendar dates; intraday bars retain distinct timestamps.
export function prepareChartSeries(points, resolution = "DAY") {
  const daily = DAY_RESOLUTIONS.has(String(resolution).toUpperCase());
  const byTime = new Map();
  for (const point of Array.isArray(points) ? points : []) {
    if (!point || typeof point !== "object") continue;
    const close = number(point.close);
    const timestamp = epoch(point.timestamp ?? point.time ?? point.date);
    const date = day(point.date) || day(point.time) || (timestamp === null ? "" : new Date(timestamp * 1000).toISOString().slice(0, 10));
    const time = daily ? date : epoch(point.time ?? point.timestamp ?? point.date);
    if (close === null || time === null || time === "") continue;
    byTime.set(time, {
      time, date, close, open: number(point.open), high: number(point.high),
      low: number(point.low), volume: number(point.volume),
    });
  }
  return [...byTime.values()].sort((a, b) => timeEpoch(a.time) - timeEpoch(b.time));
}

function eventKey(event) {
  if (event.id !== undefined && event.id !== null && event.id !== "") return String(event.id);
  return JSON.stringify([event.kind || "", event.event_date || "", event.event_at || "", event.label || "", event.source || "", event.source_url || ""]);
}

function privateEvent(event) {
  return ["TRADE", "TRANSACTION", "STOP", "STOPLOSS", "STOP_LOSS", "BUY", "SELL", "FILL", "ORDER"].includes(String(event.kind || "").toUpperCase()) ||
    /TRANSACTION|STOPLOSS/.test(String(event.source || "").toUpperCase()) ||
    Boolean(event.details?.account_id || event.details?.tenant_session_id || event.details?.private);
}

// Never invent a bar or move an event backward onto the last known price.
export function buildEventTimeline(events, bars, now = Date.now(), colors = {}) {
  const palette = { up: "#2ecc8f", down: "#ff5d6c", event: "#f5b94e", ...colors };
  const history = [], upcoming = [], undated = [];
  const unique = new Map();
  for (const event of Array.isArray(events) ? events : []) {
    if (event && typeof event === "object") unique.set(eventKey(event), event);
  }
  const today = new Date(now).toISOString().slice(0, 10);
  for (const event of unique.values()) {
    const eventTime = epoch(event.event_at);
    const date = day(event.event_date) || day(event.event_at) || (eventTime === null ? "" : new Date(eventTime * 1000).toISOString().slice(0, 10));
    const timestamp = epoch(event.event_at) ?? timeEpoch(date);
    const item = { ...event, key: eventKey(event), original_date: date, sort_time: timestamp };
    if (timestamp === null) undated.push(item);
    else if (timestamp > now / 1000 || date > today || /^(UPCOMING|SCHEDULED|EXPECTED|WAITING_OFFICIAL_DATE)$/.test(String(event.status || "").toUpperCase())) upcoming.push(item);
    else history.push(item);
  }
  const chronological = (a, b) => (a.sort_time ?? Infinity) - (b.sort_time ?? Infinity) || a.key.localeCompare(b.key);
  history.sort(chronological);
  upcoming.sort(chronological);
  undated.sort(chronological);
  const times = [...new Set((Array.isArray(bars) ? bars : []).map((bar) => bar.time))]
    .filter((time) => timeEpoch(time) !== null).sort((a, b) => timeEpoch(a) - timeEpoch(b));
  const groups = new Map();
  for (const event of history) {
    if (!times.length) break;
    const target = typeof times[0] === "string" ? timeEpoch(event.original_date) : event.sort_time;
    if (target === null || target < timeEpoch(times[0]) || target > timeEpoch(times[times.length - 1])) continue;
    let low = 0, high = times.length - 1;
    while (low < high) {
      const middle = Math.floor((low + high) / 2);
      if (timeEpoch(times[middle]) < target) low = middle + 1;
      else high = middle;
    }
    const time = times[low];
    if (!groups.has(time)) groups.set(time, []);
    groups.get(time).push(event);
  }
  const markers = [...groups.entries()].map(([time, grouped]) => {
    const kind = String(grouped[0].kind || "").toUpperCase();
    const buy = grouped.length === 1 && /BUY/.test(kind);
    const sell = grouped.length === 1 && /SELL/.test(kind);
    const dates = [...new Set(grouped.map((event) => event.original_date))];
    return {
      id: `asset-event:${time}`, time, position: buy ? "belowBar" : "aboveBar",
      shape: buy ? "arrowUp" : sell ? "arrowDown" : "circle",
      color: buy ? palette.up : sell ? palette.down : palette.event,
      text: grouped.length === 1 ? `${dates[0]} ${String(grouped[0].label || grouped[0].kind || "Event").slice(0, 30)}` : `${grouped.length} events (${dates.join(", ")})`,
      events: grouped, event_dates: dates,
    };
  });
  return { history, upcoming, undated, markers };
}

function safeUrl(value, tradingViewOnly = false) {
  try {
    const url = new URL(String(value || ""));
    if (url.protocol !== "https:" || url.username || url.password) return "";
    if (tradingViewOnly && !["www.tradingview.com", "tradingview.com"].includes(url.hostname)) return "";
    return url.href;
  } catch { return ""; }
}

export function publicTradingViewSymbol(value) {
  const symbol = String(value || "").trim();
  return /^[A-Za-z0-9_]{1,32}:[A-Za-z0-9][A-Za-z0-9_.!^-]{0,127}$/.test(symbol) ? symbol.toUpperCase() : "";
}

function formatPrice(value) {
  const parsed = number(value);
  return parsed === null ? "-" : priceFormatter.format(parsed);
}

function formatPercent(value) {
  const parsed = number(value);
  return parsed === null ? "-" : `${parsed > 0 ? "+" : ""}${parsed.toFixed(2)}%`;
}

function readable(value) {
  if (typeof value !== "string") return "";
  return value.toLowerCase().replace(/_/g, " ");
}

function sourceLabel(value) {
  return SOURCE_LABELS[value] || value || "Source";
}

export default defineComponent({
  name: "AssetChart",
  props: {
    asset: { type: Object, default: null },
    visible: { type: Boolean, default: true },
    maximized: { type: Boolean, default: false },
  },
  emits: ["toggle-maximize"],
  setup(props) {
    const root = ref(null), host = ref(null), embedHost = ref(null);
    const period = ref(loadChartPreference("assetChartPeriod", "ONE_MONTH", (value) => PERIODS.some(([key]) => key === value)));
    const resolution = ref(loadChartPreference("assetChartResolution", "DAY", (value) => RESOLUTIONS.some(([key]) => key === value)));
    const chartHeight = ref(number(loadChartPreference("assetChartHeight", null, (value) => number(value) > 0)));
    const compactQuery = window.matchMedia("(max-width: 900px)");
    const compact = ref(compactQuery.matches);
    const mode = ref("price"), style = ref("candles"), view = ref("native");
    const volume = ref(true), includePrivate = ref(false);
    const payload = ref(null), loading = ref(false), error = ref(""), chartError = ref(""), embedError = ref("");
    const inViewport = ref(false), pageVisible = ref(!document.hidden), clock = ref(Date.now());
    const highlightedMarker = ref("");
    let chart = null, priceSeries = null, volumeSeries = null, priceLines = [];
    let seriesKind = "", previousTimes = [], savedRange = null;
    let resizeObserver = null, intersectionObserver = null, embedFrame = null, embedKey = "";
    let mounted = false, disposed = false, generation = 0, timer = null, flight = null, pending = false;

    const selected = computed(() => Boolean(props.asset?.orderbook_id || publicTradingViewSymbol(props.asset?.tv_symbol)));
    const activeSession = computed(() => store.sessions.find((session) => session.session_id === store.activeSessionId));
    const accountId = computed(() => {
      const ids = (activeSession.value?.accounts || []).map((account) => String(account.id));
      const portfolioId = String(store.portfolio?.account_id || "");
      const portfolioSession = store.portfolio?.tenant_session_id;
      if (portfolioId && ids.includes(portfolioId) && portfolioSession === store.activeSessionId) return portfolioId;
      const sessionSelected = String(activeSession.value?.selected_account_id || "");
      return ids.includes(sessionSelected) ? sessionSelected : "";
    });
    const hasPrivateScope = computed(() => Boolean(/^\d+$/.test(String(props.asset?.orderbook_id || "")) && store.activeSessionId && accountId.value && activeSession.value && activeSession.value.auth_valid !== false));
    const requestKey = computed(() => JSON.stringify([
      props.asset?.orderbook_id || "", props.asset?.tv_symbol || "", period.value, resolution.value,
      includePrivate.value && hasPrivateScope.value, store.activeSessionId, accountId.value, store.contextRevision,
    ]));
    const eligible = computed(() => mounted && !disposed && selected.value && props.visible && inViewport.value && pageVisible.value);
    const instrument = computed(() => payload.value?.instrument || {});
    const tvSymbol = computed(() => publicTradingViewSymbol(instrument.value.tradingview_symbol) || publicTradingViewSymbol(props.asset?.tv_symbol));
    const ticker = computed(() => String(instrument.value.display_symbol || props.asset?.symbol || tvSymbol.value.split(":").pop() || "").trim());
    const heading = computed(() => {
      const name = String(instrument.value.name || props.asset?.name || "Asset preview").trim();
      return ticker.value && !name.toUpperCase().endsWith(`(${ticker.value.toUpperCase()})`) && name !== ticker.value ? `${name} (${ticker.value})` : name;
    });
    const symbolUrl = computed(() => safeUrl(instrument.value.tradingview_symbol_url, true) || (tvSymbol.value ? `https://www.tradingview.com/symbols/${encodeURIComponent(tvSymbol.value.replace(/[:/]/g, "-"))}/` : ""));
    const chartUrl = computed(() => safeUrl(instrument.value.tradingview_chart_url, true) || (tvSymbol.value ? `https://www.tradingview.com/chart/?symbol=${encodeURIComponent(tvSymbol.value)}` : ""));
    const minimumHeight = computed(() => compact.value ? 440 : 300);
    const normalHeight = computed(() => Math.max(minimumHeight.value, Math.min(1200, chartHeight.value || (compact.value ? 480 : 340))));
    const sizeStyle = computed(() => props.maximized ? {} : { height: `${normalHeight.value}px` });
    const effectiveResolution = computed(() => chartResolution(payload.value?.chart?.effective_resolution ?? payload.value?.chart?.resolution, resolution.value));
    const requestedResolution = computed(() => chartResolution(payload.value?.chart?.requested_resolution, resolution.value));
    const effectiveIntervalLabel = computed(() => RESOLUTIONS.find(([key]) => key === effectiveResolution.value)?.[1] || "Quarterly");
    const requestedIntervalLabel = computed(() => RESOLUTIONS.find(([key]) => key === requestedResolution.value)?.[1] || "Quarterly");
    const availableResolutions = computed(() => new Set((Array.isArray(payload.value?.chart?.available_resolutions) ? payload.value.chart.available_resolutions : [])
      .map((value) => chartResolution(value, "")).filter(Boolean)));
    const requestedUnavailable = computed(() => availableResolutions.value.size > 0 && !availableResolutions.value.has(requestedResolution.value));
    const bars = computed(() => prepareChartSeries(payload.value?.chart?.points, effectiveResolution.value));
    const candlesAvailable = computed(() => bars.value.length > 0 && bars.value.every((bar) =>
      [bar.open, bar.high, bar.low].every((value) => value !== null) && bar.high >= Math.max(bar.open, bar.close, bar.low) && bar.low <= Math.min(bar.open, bar.close)));
    const percentAvailable = computed(() => bars.value.length > 0 && bars.value[0].close > 0);
    const nativeAvailable = computed(() => payload.value?.chart?.available !== false && bars.value.length > 0);
    const timeline = computed(() => buildEventTimeline(
      (payload.value?.events || []).filter((event) => includePrivate.value && hasPrivateScope.value || !privateEvent(event)), bars.value, clock.value,
      { up: cssVar("--up"), down: cssVar("--down"), event: cssVar("--warn") },
    ));
    const eventSections = computed(() => [
      { key: "upcoming", label: "Upcoming", items: timeline.value.upcoming },
      { key: "history", label: "History", items: [...timeline.value.history].reverse() },
      { key: "undated", label: "Date unconfirmed", items: timeline.value.undated },
    ].filter((section) => section.items.length));
    const highlightedKeys = computed(() => new Set(timeline.value.markers.find((marker) => marker.id === highlightedMarker.value)?.events.map((event) => event.key) || []));
    const lastPrice = computed(() => bars.value[bars.value.length - 1]?.close);
    const firstPrice = computed(() => bars.value[0]?.close);
    const change = computed(() => payload.value?.chart?.price_change_percent);
    const asOf = computed(() => {
      const time = epoch(payload.value?.chart?.as_of);
      return time === null ? "" : new Date(time * 1000).toLocaleString("sv-SE", { dateStyle: "short", timeStyle: "short" });
    });
    const warnings = computed(() => (Array.isArray(payload.value?.warnings) ? payload.value.warnings : []).map((warning) =>
      typeof warning === "string" ? warning : String(warning.message || warning.detail || warning.code || "")).filter(Boolean));
    const sources = computed(() => (Array.isArray(payload.value?.sources) ? payload.value.sources : []).map((source) => ({
      label: typeof source === "string" ? SOURCE_LABELS[source] || source : SOURCE_LABELS[source.source] || String(source.name || source.label || source.source || "Source"),
      url: typeof source === "string" ? "" : safeUrl(source.url || source.source_url),
      status: typeof source === "string" ? "" : readable(source.status),
    })).filter((source) => source.status !== "not requested"));
    const emptyMessage = computed(() => !selected.value ? "Select an asset" : loading.value && !payload.value ? "Loading chart..." : error.value && !payload.value ? "Chart unavailable" : "No native price history");

    function cssVar(name) {
      return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    }

    function setHeight(value) {
      const parsed = number(value);
      if (parsed === null || parsed <= 0) return;
      chartHeight.value = Math.max(minimumHeight.value, Math.min(1200, parsed));
      try { localStorage.setItem("avanza.web.layout.assetChartHeight", String(Math.round(chartHeight.value))); } catch {}
    }

    function onCompactChange(event) { compact.value = event.matches; }
    function intervalUnavailable(value) { return view.value === "native" && availableResolutions.value.size > 0 && !availableResolutions.value.has(value); }

    function clearTimer() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
    }

    function rememberRange() {
      if (chart) savedRange = chart.timeScale().getVisibleLogicalRange();
    }

    function removeChart() {
      if (chart) chart.remove();
      chart = null; priceSeries = null; volumeSeries = null; priceLines = []; seriesKind = ""; previousTimes = [];
    }

    function removeEmbed() {
      if (embedFrame) {
        embedFrame.onload = null;
        embedFrame.onerror = null;
        embedFrame.remove();
      }
      embedFrame = null; embedKey = "";
      embedHost.value?.replaceChildren();
    }

    function invalidate() {
      generation += 1;
      clearTimer();
      pending = false;
      if (flight) flight.controller.abort();
      payload.value = null; error.value = ""; chartError.value = ""; embedError.value = ""; loading.value = false;
      highlightedMarker.value = ""; savedRange = null;
      removeChart();
      removeEmbed();
      if (mounted) {
        refresh();
        nextTick(syncEmbed);
      }
    }

    function schedule() {
      clearTimer();
      if (eligible.value) timer = setTimeout(refresh, POLL_MS);
    }

    async function refresh() {
      clearTimer();
      if (!eligible.value) return;
      if (flight) { pending = true; return; }
      const key = requestKey.value, version = generation;
      const controller = new AbortController();
      const request = { controller, timedOut: false };
      flight = request; pending = false; loading.value = true; error.value = "";
      const timeout = setTimeout(() => { request.timedOut = true; controller.abort(); }, REQUEST_TIMEOUT_MS);
      const params = new URLSearchParams({ period: period.value, resolution: resolution.value, include_private_markers: String(includePrivate.value && hasPrivateScope.value) });
      if (props.asset.orderbook_id) params.set("orderbook_id", props.asset.orderbook_id);
      else params.set("tv_symbol", props.asset.tv_symbol);
      if (hasPrivateScope.value) {
        params.set("account_id", accountId.value);
        params.set("tenant_session_id", store.activeSessionId);
      }
      try {
        const response = await fetch(`/api/asset-chart?${params}`, { credentials: "same-origin", cache: "no-store", signal: controller.signal });
        const data = await response.json();
        if (!response.ok) throw new ApiError(response.status, data);
        if (request.timedOut || controller.signal.aborted || version !== generation || key !== requestKey.value || !eligible.value) return;
        if (!data || typeof data !== "object") throw new Error("Invalid chart response");
        clock.value = Date.now();
        payload.value = data;
        if (mode.value === "percent" && !percentAvailable.value) mode.value = "price";
        await nextTick();
        if (version !== generation || key !== requestKey.value || !eligible.value) return;
        draw();
        syncEmbed();
      } catch (exc) {
        if (version === generation && key === requestKey.value && eligible.value && (request.timedOut || !controller.signal.aborted)) {
          error.value = request.timedOut ? "Chart request timed out" : String(exc.payload?.detail || exc.message || "Chart request failed");
        }
      } finally {
        clearTimeout(timeout);
        if (flight === request) flight = null;
        if (version === generation) loading.value = false;
        if (disposed) return;
        if (pending && eligible.value) { pending = false; refresh(); }
        else schedule();
      }
    }

    function resizeChart() {
      if (chart && host.value?.clientWidth && host.value?.clientHeight) chart.resize(host.value.clientWidth, host.value.clientHeight);
    }

    function draw() {
      if (!host.value || view.value !== "native" || !nativeAvailable.value) { removeChart(); return; }
      if (!globalThis.LightweightCharts) { chartError.value = "Native chart library unavailable"; return; }
      chartError.value = "";
      try {
        const percentage = mode.value === "percent" && percentAvailable.value;
        const base = bars.value[0].close;
        const value = (price) => percentage ? (price / base - 1) * 100 : price;
        const kind = style.value === "candles" && candlesAvailable.value ? "candles" : "line";
        const oldRange = chart?.timeScale().getVisibleLogicalRange() || savedRange;
        const oldTimes = previousTimes;
        if (!chart) {
          chart = globalThis.LightweightCharts.createChart(host.value, {
            width: host.value.clientWidth, height: Math.max(140, host.value.clientHeight),
            layout: { background: { color: "transparent" }, textColor: cssVar("--muted"), fontSize: 11 },
            grid: { vertLines: { color: cssVar("--panel-3") }, horzLines: { color: cssVar("--panel-3") } },
            rightPriceScale: { borderColor: cssVar("--border") },
            timeScale: { borderColor: cssVar("--border"), timeVisible: !DAY_RESOLUTIONS.has(effectiveResolution.value), secondsVisible: false },
            localization: { locale: "sv-SE" },
          });
          chart.subscribeClick((param) => { highlightedMarker.value = String(param.hoveredObjectId || ""); });
        }
        chart.applyOptions({ localization: { priceFormatter: percentage ? (price) => `${price.toFixed(2)}%` : formatPrice } });
        if (priceSeries && seriesKind !== kind) { chart.removeSeries(priceSeries); priceSeries = null; priceLines = []; }
        if (!priceSeries) {
          priceSeries = kind === "candles" ? chart.addCandlestickSeries({
            upColor: cssVar("--up"), downColor: cssVar("--down"), borderVisible: false,
            wickUpColor: cssVar("--up"), wickDownColor: cssVar("--down"), priceLineVisible: false,
          }) : chart.addLineSeries({ color: cssVar("--info"), lineWidth: 2, priceLineVisible: false });
          seriesKind = kind;
        }
        priceSeries.applyOptions({ priceFormat: { type: "custom", minMove: percentage ? 0.01 : 0.0001, formatter: percentage ? (price) => `${price.toFixed(2)}%` : formatPrice } });
        priceSeries.setData(bars.value.map((bar) => kind === "candles" ? {
          time: bar.time, open: value(bar.open), high: value(bar.high), low: value(bar.low), close: value(bar.close),
        } : { time: bar.time, value: value(bar.close) }));
        priceSeries.setMarkers(timeline.value.markers.map(({ events, event_dates, ...marker }) => marker));
        for (const line of priceLines) priceSeries.removePriceLine(line);
        priceLines = [];
        if (includePrivate.value && hasPrivateScope.value) {
          for (const level of payload.value.levels || []) {
            const price = number(level.price);
            if (price === null || level.currency && instrument.value.currency && level.currency !== instrument.value.currency) continue;
            priceLines.push(priceSeries.createPriceLine({
              price: value(price), color: String(level.side).toUpperCase() === "BUY" ? cssVar("--up") : cssVar("--down"),
              lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: String(level.label || level.side || "Stop").slice(0, 24),
            }));
          }
        }
        if (!volumeSeries) volumeSeries = chart.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "volume", priceLineVisible: false, lastValueVisible: false });
        volumeSeries.applyOptions({ visible: volume.value });
        volumeSeries.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 }, visible: false });
        priceSeries.priceScale().applyOptions({ scaleMargins: { top: 0.15, bottom: volume.value ? 0.22 : 0.1 } });
        volumeSeries.setData(bars.value.filter((bar) => bar.volume !== null && bar.volume >= 0).map((bar) => ({
          time: bar.time, value: bar.volume, color: bar.close >= (bar.open ?? bar.close) ? cssVar("--up-dim") : cssVar("--down-dim"),
        })));
        // Preserve the user's logical zoom, including when a rolling window loses its first bar.
        if (oldRange) {
          const positions = new Map(bars.value.map((bar, index) => [bar.time, index]));
          const anchor = oldTimes.findIndex((time) => positions.has(time));
          const shift = anchor < 0 ? 0 : positions.get(oldTimes[anchor]) - anchor;
          chart.timeScale().setVisibleLogicalRange({ from: oldRange.from + shift, to: oldRange.to + shift });
        } else chart.timeScale().fitContent();
        previousTimes = bars.value.map((bar) => bar.time);
        savedRange = null;
        resizeChart();
      } catch (exc) { chartError.value = String(exc.message || "Native chart unavailable"); removeChart(); }
    }

    function syncEmbed() {
      if (!eligible.value || view.value !== "tradingview" || !tvSymbol.value || !embedHost.value) { removeEmbed(); return; }
      const theme = document.documentElement.dataset.theme === "light" ? "light" : "dark";
      const key = JSON.stringify([tvSymbol.value, resolution.value, period.value, style.value, theme]);
      if (key === embedKey && embedFrame) return;
      removeEmbed(); embedError.value = "";
      // No credentialed fallback: the official widget only receives public configuration.
      if (!("credentialless" in HTMLIFrameElement.prototype)) {
        embedError.value = "Cookie-isolated TradingView view unavailable in this browser. Open full chart.";
        return;
      }
      const configuration = {
        autosize: true, symbol: tvSymbol.value, interval: TV_INTERVALS[resolution.value] || "D",
        range: TV_RANGES[period.value] || "1M", timezone: "Etc/UTC", theme,
        style: style.value === "candles" ? "1" : "2", locale: "en", allow_symbol_change: false,
        calendar: false, hide_side_toolbar: true, save_image: false, support_host: "https://www.tradingview.com",
      };
      const frame = document.createElement("iframe");
      frame.className = "asset-chart-embed-frame";
      frame.title = `${heading.value} TradingView chart`;
      frame.credentialless = true;
      frame.referrerPolicy = "no-referrer";
      frame.setAttribute("sandbox", "allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox");
      const url = new URL("https://www.tradingview-widget.com/embed-widget/advanced-chart/");
      url.searchParams.set("locale", "en");
      url.searchParams.set("symbol", tvSymbol.value);
      url.hash = encodeURIComponent(JSON.stringify(configuration));
      frame.src = url.href;
      frame.onerror = () => { if (embedFrame === frame) embedError.value = "TradingView view unavailable. Open full chart."; };
      embedFrame = frame; embedKey = key;
      embedHost.value.appendChild(frame);
    }

    function visibilityChanged() {
      if (!eligible.value) {
        clearTimer(); pending = false;
        if (flight) flight.controller.abort();
        removeEmbed();
      } else { refresh(); nextTick(() => { resizeChart(); syncEmbed(); }); }
    }

    function onPageVisibility() { pageVisible.value = !document.hidden; }
    function onTheme() { clock.value = Date.now(); rememberRange(); removeChart(); draw(); removeEmbed(); syncEmbed(); }
    function fitChart() { chart?.timeScale().fitContent(); }
    function eventDate(event) { return event.original_date || "Date unconfirmed"; }
    function eventDetail(event) {
      if (typeof event.details === "string") return event.details;
      const detail = event.details || {};
      if (detail.summary || detail.description) return String(detail.summary || detail.description);
      const parts = [];
      if (number(detail.volume) !== null) parts.push(`${formatPrice(detail.volume)} units`);
      if (number(detail.price) !== null) parts.push(`@ ${formatPrice(detail.price)} ${detail.currency || ""}`.trim());
      else if (number(detail.amount) !== null) parts.push(`${formatPrice(detail.amount)} ${detail.currency || ""}`.trim());
      return parts.join(" ");
    }

    watch(requestKey, invalidate, { flush: "sync" });
    watch([period, resolution], () => {
      try {
        localStorage.setItem("avanza.web.layout.assetChartPeriod", period.value);
        localStorage.setItem("avanza.web.layout.assetChartResolution", resolution.value);
      } catch {}
    });
    watch(() => props.maximized, () => nextTick(resizeChart));
    watch([() => props.visible, inViewport, pageVisible], visibilityChanged, { flush: "sync" });
    watch([mode, style, volume], () => { draw(); syncEmbed(); });
    watch(view, () => {
      rememberRange(); removeEmbed();
      if (view.value === "tradingview") removeChart();
      nextTick(() => { draw(); syncEmbed(); });
    });
    onMounted(() => {
      mounted = true;
      resizeObserver = new ResizeObserver(() => {
        resizeChart();
        const measured = Math.round(root.value?.getBoundingClientRect().height || 0);
        if (!props.maximized && measured && measured !== normalHeight.value) setHeight(measured);
      });
      if (host.value) resizeObserver.observe(host.value);
      if (root.value) resizeObserver.observe(root.value);
      intersectionObserver = new IntersectionObserver((entries) => { inViewport.value = entries.some((entry) => entry.isIntersecting); });
      if (root.value) intersectionObserver.observe(root.value);
      document.addEventListener("visibilitychange", onPageVisibility);
      window.addEventListener("themechange", onTheme);
      compactQuery.addEventListener("change", onCompactChange);
    });
    onUnmounted(() => {
      disposed = true; mounted = false; generation += 1;
      clearTimer(); if (flight) flight.controller.abort();
      resizeObserver?.disconnect(); intersectionObserver?.disconnect();
      document.removeEventListener("visibilitychange", onPageVisibility);
      window.removeEventListener("themechange", onTheme);
      compactQuery.removeEventListener("change", onCompactChange);
      removeEmbed(); removeChart();
    });

    return {
      root, host, embedHost, period, resolution, mode, style, view, volume, includePrivate,
      loading, error, chartError, embedError, payload, selected, hasPrivateScope, heading, ticker,
      symbolUrl, chartUrl, tvSymbol, nativeAvailable, percentAvailable, candlesAvailable,
      eventSections, highlightedKeys, lastPrice, firstPrice, change, asOf, warnings, sources, emptyMessage,
      sizeStyle, normalHeight, minimumHeight, setHeight, effectiveResolution, requestedResolution, effectiveIntervalLabel, requestedIntervalLabel,
      availableResolutions, requestedUnavailable, intervalUnavailable,
      PERIODS, RESOLUTIONS, formatPrice, formatPercent, safeUrl, readable, sourceLabel, eventDate, eventDetail, refresh, fitChart,
    };
  },
  template: `
    <section ref="root" class="panel asset-chart" :class="{ 'is-maximized': maximized }" :style="sizeStyle" tabindex="-1" aria-label="Asset preview" :aria-busy="loading">
      <header class="asset-chart-header">
        <h2 :title="heading">{{ selected ? heading : 'Asset preview' }}</h2>
        <div class="asset-chart-links">
          <a v-if="symbolUrl" :href="symbolUrl" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer" title="TradingView symbol page">{{ ticker || 'Symbol' }} &#8599;</a>
          <a v-if="chartUrl" :href="chartUrl" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer" title="Open full TradingView chart">Full chart &#8599;</a>
          <button class="asset-chart-icon" type="button" @click="refresh" :disabled="!selected || loading" title="Refresh chart" aria-label="Refresh chart">&#8635;</button>
          <div class="asset-chart-size-controls">
            <label class="chart-height-control">Height <input type="number" aria-label="Asset chart height" :value="normalHeight" :min="minimumHeight" max="1200" step="40"
                      :disabled="maximized" @change="setHeight($event.target.value); $event.target.value = normalHeight"></label>
            <button class="asset-chart-icon" type="button" @click="setHeight(normalHeight - 40)" :disabled="maximized || normalHeight <= minimumHeight" title="Decrease height" aria-label="Decrease asset chart height">&#8722;</button>
            <button class="asset-chart-icon" type="button" @click="setHeight(normalHeight + 40)" :disabled="maximized || normalHeight >= 1200" title="Increase height" aria-label="Increase asset chart height">+</button>
            <button class="asset-chart-icon" type="button" @click="$emit('toggle-maximize')" :aria-pressed="maximized"
                      :title="maximized ? 'Restore chart' : 'Maximize chart'" :aria-label="maximized ? 'Restore asset chart' : 'Maximize asset chart'"><span v-if="maximized">&#10064;</span><span v-else>&#9974;</span></button>
          </div>
        </div>
      </header>
      <div class="asset-chart-toolbar">
        <div class="asset-chart-segment" role="group" aria-label="Chart provider">
          <button type="button" :aria-pressed="view === 'native'" :class="{ active: view === 'native' }" @click="view = 'native'">Native</button>
          <button type="button" :aria-pressed="view === 'tradingview'" :class="{ active: view === 'tradingview' }" :disabled="!tvSymbol" @click="view = 'tradingview'">TradingView</button>
        </div>
        <div class="asset-chart-segment" role="group" aria-label="Price scale">
          <button type="button" :aria-pressed="mode === 'price'" :class="{ active: mode === 'price' }" :disabled="view !== 'native'" @click="mode = 'price'">Price</button>
          <button type="button" :aria-pressed="mode === 'percent'" :class="{ active: mode === 'percent' }" :disabled="view !== 'native' || !percentAvailable" @click="mode = 'percent'" title="Change from the first price in the selected period">%</button>
        </div>
        <select v-model="style" aria-label="Chart style" title="Chart style" :disabled="!selected">
          <option value="candles">Candles</option><option value="line">Line</option>
        </select>
        <label class="asset-chart-select">Period <select v-model="period" aria-label="Chart period" title="Chart period" :disabled="!selected">
          <option v-for="[value, label] in PERIODS" :key="value" :value="value">{{ label }}</option>
        </select></label>
        <label class="asset-chart-select">Interval <select v-model="resolution" aria-label="Chart resolution" title="Chart resolution" :disabled="!selected">
          <option v-for="[value, label] in RESOLUTIONS" :key="value" :value="value" :disabled="intervalUnavailable(value) && value !== resolution">{{ label }}{{ intervalUnavailable(value) ? ' (unavailable)' : '' }}</option>
        </select></label>
        <label class="asset-chart-toggle"><input v-model="volume" type="checkbox" :disabled="view !== 'native'">Volume</label>
        <label class="asset-chart-toggle"><input v-model="includePrivate" type="checkbox" :disabled="!hasPrivateScope">My trades &amp; stops</label>
        <button class="asset-chart-icon" type="button" @click="fitChart" :disabled="view !== 'native' || !nativeAvailable" title="Fit chart" aria-label="Fit chart">&#10530;</button>
      </div>
      <div class="asset-chart-body">
        <div class="asset-chart-plot">
          <div v-show="view === 'native'" ref="host" class="asset-chart-host"></div>
          <div v-show="view === 'tradingview'" ref="embedHost" class="asset-chart-embed"></div>
          <div v-if="view === 'native' && (!nativeAvailable || chartError)" class="asset-chart-empty" role="status">{{ chartError || emptyMessage }}</div>
          <div v-if="view === 'tradingview' && embedError" class="asset-chart-empty" role="status">{{ embedError }}</div>
        </div>
        <aside class="asset-chart-events" aria-label="Asset events" tabindex="0">
          <template v-for="section in eventSections" :key="section.key">
            <h3>{{ section.label }}</h3>
            <ol :class="'asset-chart-timeline ' + section.key">
              <li v-for="event in section.items" :key="event.key" :class="{ highlighted: highlightedKeys.has(event.key) }">
                <time :datetime="event.original_date || undefined" :title="event.event_at || event.event_date || ''">{{ eventDate(event) }}</time>
                <span class="asset-chart-event-label">{{ event.label || readable(event.kind) || 'Event' }}</span>
                <span class="asset-chart-event-meta">
                  <span v-if="event.status">{{ readable(event.status) }}</span>
                  <span v-if="event.verification">{{ readable(event.verification) }}</span>
                  <a v-if="safeUrl(event.source_url)" :href="safeUrl(event.source_url)" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">{{ sourceLabel(event.source) }} &#8599;</a>
                  <span v-else-if="event.source">{{ sourceLabel(event.source) }}</span>
                </span>
                <span v-if="eventDetail(event)" class="asset-chart-event-detail">{{ eventDetail(event) }}</span>
              </li>
            </ol>
          </template>
          <span v-if="!eventSections.length" class="asset-chart-no-events">{{ loading ? 'Loading events...' : 'No dated events' }}</span>
        </aside>
      </div>
      <footer class="asset-chart-footer">
        <div class="asset-chart-summary num">
          <span v-if="lastPrice !== undefined">{{ formatPrice(lastPrice) }} {{ payload?.instrument?.currency || '' }}</span>
          <span v-if="change !== null && change !== undefined" :class="Number(change) >= 0 ? 'up' : 'down'">{{ formatPercent(change) }}</span>
          <span v-if="view === 'native' && mode === 'percent' && percentAvailable">From {{ formatPrice(firstPrice) }}</span>
          <span v-if="view === 'native' && style === 'candles' && nativeAvailable && !candlesAvailable">OHLC unavailable; line view</span>
          <span v-if="asOf">As of {{ asOf }}</span>
          <span v-if="view === 'native' && nativeAvailable" class="asset-chart-effective-interval" :class="{ 'warn-text': requestedUnavailable || effectiveResolution !== requestedResolution }" role="status">Interval: {{ effectiveIntervalLabel }}<template v-if="requestedUnavailable"> (requested {{ requestedIntervalLabel }} unavailable)</template><template v-else-if="effectiveResolution !== requestedResolution"> (requested {{ requestedIntervalLabel }})</template></span>
          <template v-for="(source, index) in sources" :key="index">
            <a v-if="source.url" :href="source.url" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer" :title="source.status">{{ source.label }}</a>
            <span v-else :title="source.status">{{ source.label }}<template v-if="source.status && source.status !== 'available'"> ({{ source.status }})</template></span>
          </template>
        </div>
        <span v-if="error" class="asset-chart-warning" role="status">{{ error }}<span v-if="payload">; showing last received data</span></span>
        <span v-for="(warning, index) in warnings" :key="index" class="asset-chart-warning">{{ warning }}</span>
      </footer>
    </section>
  `,
});
