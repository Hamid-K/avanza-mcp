// Authenticated application shell: topbar + dashboard grid + modals.
import { defineComponent, ref, computed, nextTick, onMounted, onUnmounted } from "vue";
import { store } from "../store.js";
import { manualRefresh, logoutSession } from "../actions.js";
import TopBar from "./TopBar.js";
import SessionLoginModal from "./SessionLoginModal.js";
import PortfolioTable from "./PortfolioTable.js";
import OpenOrdersPanel from "./OpenOrdersPanel.js";
import ActiveTradesPanel from "./ActiveTradesPanel.js";
import PerformanceChart from "./PerformanceChart.js";
import AssetChart from "./AssetChart.js";
import ActivityLog from "./ActivityLog.js";
import OrderTicket from "./OrderTicket.js";
import StopLossTicket from "./StopLossTicket.js";
import CancelDialog from "./CancelDialog.js";
import McpPanel from "./McpPanel.js";
import PaperView from "./PaperView.js";
import HistoryOverlay from "./HistoryOverlay.js";
import TvListsOverlay from "./TvListsOverlay.js";
import RecommendationsOverlay from "./RecommendationsOverlay.js";
import StopLossesOverlay from "./StopLossesOverlay.js";

export default defineComponent({
  name: "AppShell",
  components: {
    TopBar, SessionLoginModal, PortfolioTable, OpenOrdersPanel,
    ActiveTradesPanel, PerformanceChart, AssetChart, ActivityLog,
    OrderTicket, StopLossTicket, CancelDialog, McpPanel,
    PaperView, HistoryOverlay, TvListsOverlay, RecommendationsOverlay, StopLossesOverlay,
  },
  setup() {
    const tab = ref("dashboard");
    const sessionModalOpen = ref(false);
    const reauthSessionId = ref("");
    const needsFirstSession = computed(() => !store.sessions.length);
    const sideWidth = ref(loadLayoutNumber("sideWidth", 360));
    const portfolioHeight = ref(loadLayoutNumber("portfolioHeight", 420));
    const ongoingHeight = ref(loadLayoutNumber("ongoingHeight", 210));
    const performanceHeight = ref(clamp(loadLayoutNumber("performanceChartHeight", 340), 300, 1200));
    const performanceWidth = ref(clamp(loadLayoutNumber("performanceChartWidth", 33), 20, 70));
    const chartsHost = ref(null);
    const maximizedChart = ref("");
    const resizing = ref(null);
    const selectedAsset = ref(null);
    let restoreFocus = null;

    function selectAsset(asset) {
      const symbol = String(asset.tv_symbol || asset.symbol || "").trim();
      selectedAsset.value = {
        ...asset,
        tv_symbol: symbol.includes(":") ? symbol : asset.exchange && symbol ? `${asset.exchange}:${symbol}` : "",
      };
      overlay.value = "";
      tab.value = "dashboard";
      nextTick(() => document.querySelector(".asset-chart")?.scrollIntoView({ block: "nearest", behavior: "smooth" }));
    }

    function loadLayoutNumber(key, fallback) {
      try {
        const value = Number(localStorage.getItem(`avanza.web.layout.${key}`));
        return Number.isFinite(value) && value > 0 ? value : fallback;
      } catch {
        return fallback;
      }
    }

    function saveLayoutNumber(key, value) {
      try { localStorage.setItem(`avanza.web.layout.${key}`, String(Math.round(value))); } catch {}
    }

    function clamp(value, min, max) {
      return Math.max(min, Math.min(max, value));
    }

    const dashboardStyle = computed(() => ({
      "--side-pane-width": `${sideWidth.value}px`,
      "--portfolio-pane-height": `${portfolioHeight.value}px`,
      "--ongoing-pane-height": `${ongoingHeight.value}px`,
    }));
    const chartsStyle = computed(() => ({ "--performance-chart-width": `${performanceWidth.value}%` }));
    const performanceStyle = computed(() => maximizedChart.value === "performance" ? {} : { height: `${performanceHeight.value}px` });

    function setPerformanceHeight(value) {
      const parsed = Number(value);
      if (!Number.isFinite(parsed) || parsed <= 0) return;
      performanceHeight.value = clamp(parsed, 300, 1200);
      saveLayoutNumber("performanceChartHeight", performanceHeight.value);
    }

    function setMaximizedChart(name) {
      if (maximizedChart.value === name) name = "";
      if (name && !maximizedChart.value) restoreFocus = document.activeElement;
      maximizedChart.value = name;
      nextTick(() => {
        if (name) document.querySelector(".dashboard-chart-pane.is-maximized, .asset-chart.is-maximized")?.focus();
        else if (restoreFocus?.isConnected) restoreFocus.focus();
      });
    }

    function setChartWidth(value) {
      const width = chartsHost.value?.clientWidth || 1200;
      const minimum = Math.max(20, 260 / width * 100);
      const maximum = Math.min(70, (width - 388) / width * 100);
      performanceWidth.value = clamp(value, minimum, Math.max(minimum, maximum));
      saveLayoutNumber("performanceChartWidth", performanceWidth.value);
    }

    function onChartSplitKey(event) {
      if (!["ArrowLeft", "ArrowRight", "Home"].includes(event.key)) return;
      event.preventDefault();
      setChartWidth(event.key === "Home" ? 33 : performanceWidth.value + (event.key === "ArrowLeft" ? -2 : 2));
    }

    function startResize(kind, event) {
      event.preventDefault();
      resizing.value = {
        kind,
        startX: event.clientX,
        startY: event.clientY,
        sideWidth: sideWidth.value,
        portfolioHeight: portfolioHeight.value,
        ongoingHeight: ongoingHeight.value,
        chartBounds: chartsHost.value?.getBoundingClientRect(),
      };
      document.body.classList.add("is-resizing");
      window.addEventListener("pointermove", onResizeMove);
      window.addEventListener("pointerup", stopResize, { once: true });
    }

    function onResizeMove(event) {
      const state = resizing.value;
      if (!state) return;
      if (state.kind === "side") {
        sideWidth.value = clamp(state.sideWidth + (state.startX - event.clientX), 280, 760);
      } else if (state.kind === "portfolio") {
        portfolioHeight.value = clamp(state.portfolioHeight + (event.clientY - state.startY), 220, 760);
      } else if (state.kind === "ongoing") {
        ongoingHeight.value = clamp(state.ongoingHeight + (event.clientY - state.startY), 120, 520);
      } else if (state.kind === "charts" && state.chartBounds?.width) {
        setChartWidth((event.clientX - state.chartBounds.left) / state.chartBounds.width * 100);
      }
    }

    function stopResize() {
      if (resizing.value) {
        saveLayoutNumber("sideWidth", sideWidth.value);
        saveLayoutNumber("portfolioHeight", portfolioHeight.value);
        saveLayoutNumber("ongoingHeight", ongoingHeight.value);
      }
      resizing.value = null;
      document.body.classList.remove("is-resizing");
      window.removeEventListener("pointermove", onResizeMove);
      window.removeEventListener("pointerup", stopResize);
    }

    function openAddSession() { reauthSessionId.value = ""; sessionModalOpen.value = true; }
    function openReauth(sessionId) { reauthSessionId.value = sessionId; sessionModalOpen.value = true; }

    const orderTicketOpen = ref(false);
    const orderPrefill = ref(null);
    const stopLossOpen = ref(false);
    const stopLossEditTarget = ref(null);
    const cancelTarget = ref(null);
    const overlay = ref(""); // "" | orders | transactions | stoplosses | tv | recommendations

    function onTrade({ side, row }) {
      orderPrefill.value = {
        side,
        order_book_id: row["Order Book ID"],
        name: row.Stock,
        volume: side === "sell" ? row.volume : "",
      };
      orderTicketOpen.value = true;
    }
    function openOrderTicket() { orderPrefill.value = null; orderTicketOpen.value = true; }
    function openStopLoss() { stopLossEditTarget.value = null; stopLossOpen.value = true; }
    function onCancel({ kind, row }) { cancelTarget.value = { kind, row }; }
    function onEditStopLoss(row) { stopLossEditTarget.value = row; stopLossOpen.value = true; }

    function onKey(event) {
      if (event.key === "Escape" && maximizedChart.value) {
        event.preventDefault();
        setMaximizedChart("");
        return;
      }
      if (maximizedChart.value) {
        if (event.key === "Tab") {
          const pane = document.querySelector(".dashboard-chart-pane.is-maximized, .asset-chart.is-maximized");
          const controls = [...(pane?.querySelectorAll("button:not([disabled]), input:not([disabled]), select:not([disabled]), a[href], [tabindex='0']") || [])]
            .filter((control) => control.getClientRects().length);
          const target = event.shiftKey ? controls.at(-1) : controls[0];
          if (target && (!pane.contains(document.activeElement) || document.activeElement === pane || document.activeElement === (event.shiftKey ? controls[0] : controls.at(-1)))) {
            event.preventDefault();
            target.focus();
          }
        }
        return;
      }
      if (event.target.matches("input, select, textarea")) return;
      if (event.key === "r") manualRefresh();
      else if (event.key === "o") openOrderTicket();
      else if (event.key === "s") openStopLoss();
      else if (event.key === "p") tab.value = "paper";
      else if (event.key === "m") tab.value = "mcp";
      else if (event.key === "d") tab.value = "dashboard";
      else if (event.key === "Escape") {
        sessionModalOpen.value = false;
        orderTicketOpen.value = false;
        stopLossOpen.value = false;
        cancelTarget.value = null;
        overlay.value = "";
      }
    }
    onMounted(() => window.addEventListener("keydown", onKey));
    onUnmounted(() => {
      window.removeEventListener("keydown", onKey);
      stopResize();
    });

    return {
      store, tab, sessionModalOpen, reauthSessionId, needsFirstSession,
      openAddSession, openReauth, onTrade, onCancel, onEditStopLoss, logoutSession,
      orderTicketOpen, orderPrefill, stopLossOpen, stopLossEditTarget, cancelTarget,
      openOrderTicket, openStopLoss, overlay, dashboardStyle, startResize, selectedAsset, selectAsset,
      chartsHost, chartsStyle, performanceStyle, performanceHeight, performanceWidth,
      maximizedChart, setMaximizedChart, setPerformanceHeight, onChartSplitKey,
    };
  },
  template: `
    <div class="shell">
      <TopBar :tab="tab"
              @change-tab="tab = $event"
              @add-session="openAddSession"
              @reauth-session="openReauth"
              @open-order="openOrderTicket"
              @open-stoploss="openStopLoss"
              @open-overlay="overlay = $event" />

      <main v-if="needsFirstSession && tab === 'dashboard' && !selectedAsset" class="first-session">
        <div class="login-card fade-in">
          <h1>No Avanza session</h1>
          <div class="sub">Sign in to an Avanza account to load your portfolio.</div>
          <button class="primary" @click="openAddSession">Sign in to Avanza</button>
        </div>
      </main>

      <main v-else-if="tab === 'dashboard'" class="dashboard-grid" :style="dashboardStyle">
        <div v-if="!needsFirstSession" class="col-main dashboard-stack">
          <PortfolioTable @trade="onTrade" @select-asset="selectAsset" />
          <div class="resize-bar horizontal" role="separator" aria-label="Resize portfolio pane"
               @pointerdown="startResize('portfolio', $event)"></div>
          <OpenOrdersPanel @cancel="onCancel" />
          <div class="resize-bar horizontal" role="separator" aria-label="Resize ongoing orders pane"
               @pointerdown="startResize('ongoing', $event)"></div>
        </div>
        <div v-if="!needsFirstSession" class="resize-bar vertical" role="separator" aria-label="Resize active stop-loss pane"
             @pointerdown="startResize('side', $event)"></div>
        <div v-if="!needsFirstSession" class="col-side">
          <ActiveTradesPanel @cancel="onCancel" @edit="onEditStopLoss" />
        </div>
        <div ref="chartsHost" class="dashboard-charts" :style="chartsStyle">
          <div v-if="!needsFirstSession" class="dashboard-chart-pane performance-chart-pane" :class="{ 'is-maximized': maximizedChart === 'performance' }"
               :style="performanceStyle" tabindex="-1" aria-label="Performance chart">
            <div class="chart-size-controls">
              <label>Height <input type="number" aria-label="Performance chart height" :value="performanceHeight" min="300" max="1200" step="40"
                                  :disabled="maximizedChart === 'performance'" @change="setPerformanceHeight($event.target.value); $event.target.value = performanceHeight"></label>
              <button type="button" class="icon-btn" aria-label="Decrease performance chart height" title="Decrease height"
                      :disabled="maximizedChart === 'performance' || performanceHeight <= 300" @click="setPerformanceHeight(performanceHeight - 40)">&#8722;</button>
              <button type="button" class="icon-btn" aria-label="Increase performance chart height" title="Increase height"
                      :disabled="maximizedChart === 'performance' || performanceHeight >= 1200" @click="setPerformanceHeight(performanceHeight + 40)">+</button>
              <button type="button" class="icon-btn" :aria-label="maximizedChart === 'performance' ? 'Restore performance chart' : 'Maximize performance chart'"
                      :title="maximizedChart === 'performance' ? 'Restore chart' : 'Maximize chart'" :aria-pressed="maximizedChart === 'performance'"
                      @click="setMaximizedChart('performance')"><span v-if="maximizedChart === 'performance'">&#10064;</span><span v-else>&#9974;</span></button>
            </div>
            <PerformanceChart />
          </div>
          <div v-if="!needsFirstSession" class="resize-bar vertical chart-splitter" role="separator" aria-label="Resize graph widths"
               aria-orientation="vertical" tabindex="0" :aria-valuenow="Math.round(performanceWidth)" aria-valuemin="20" aria-valuemax="70"
               title="Resize graph widths" @pointerdown="startResize('charts', $event)" @keydown="onChartSplitKey"></div>
          <AssetChart :asset="selectedAsset" :maximized="maximizedChart === 'asset'" @toggle-maximize="setMaximizedChart('asset')" />
        </div>
        <ActivityLog v-if="!needsFirstSession" />
      </main>

      <main v-else-if="tab === 'paper'" class="single-panel">
        <PaperView />
      </main>

      <main v-else class="single-panel">
        <McpPanel />
      </main>

      <HistoryOverlay :open="overlay === 'orders'" mode="orders" @close="overlay = ''" />
      <HistoryOverlay :open="overlay === 'transactions'" mode="transactions" @close="overlay = ''" />
      <StopLossesOverlay :open="overlay === 'stoplosses'"
                         @close="overlay = ''"
                         @cancel="onCancel"
                         @edit="onEditStopLoss" />
      <TvListsOverlay :open="overlay === 'tv'" @close="overlay = ''" @select-asset="selectAsset" />
      <RecommendationsOverlay :open="overlay === 'recommendations'" @close="overlay = ''" @select-asset="selectAsset" />

      <OrderTicket :open="orderTicketOpen" :prefill="orderPrefill" @close="orderTicketOpen = false" />
      <StopLossTicket :open="stopLossOpen" :editTarget="stopLossEditTarget" @close="stopLossOpen = false" />
      <CancelDialog :target="cancelTarget" @close="cancelTarget = null" />
      <SessionLoginModal :open="sessionModalOpen" :reauthSessionId="reauthSessionId"
                         @close="sessionModalOpen = false" />
    </div>
  `,
});
