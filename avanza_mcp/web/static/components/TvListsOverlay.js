// TradingView custom lists overlay: 15s auto-refresh while open.
import { defineComponent, ref, watch, onUnmounted } from "vue";
import { api } from "../api.js";
import { store } from "../store.js";
import DataTable from "./DataTable.js";

const REFRESH_MS = 15000;

export default defineComponent({
  name: "TvListsOverlay",
  components: { DataTable },
  props: { open: { type: Boolean, default: false } },
  emits: ["close", "select-asset"],
  setup(props, { emit }) {
    const lists = ref([]);
    const selected = ref("");
    const rows = ref([]);
    const loading = ref(false);
    const error = ref("");
    const notice = ref("");
    let timer = 0;
    let inFlight = false;
    let reloadQueued = false;
    let requestRevision = 0;
    let applyingSelection = false;
    let disposed = false;

    const columns = [
      { key: "symbol", label: "Symbol" },
      { key: "last", label: "Last", numeric: true },
      { key: "change", label: "Chg", numeric: true, cellClass: (r) => (Number(r.change) >= 0 ? "up" : "down") },
      { key: "change_percent", label: "Chg%", numeric: true, cellClass: (r) => (Number(r.change_percent) >= 0 ? "up" : "down") },
      { key: "volume", label: "Volume", numeric: true },
      { key: "zacks_rank", label: "Zacks" },
      { key: "market_state", label: "Status" },
    ];

    async function load() {
      if (!props.open || disposed) return;
      if (inFlight) {
        reloadQueued = true;
        loading.value = true;
        return;
      }
      inFlight = true;
      reloadQueued = false;
      loading.value = true;
      error.value = "";
      const revision = requestRevision;
      const listId = selected.value;
      const contextRevision = store.contextRevision;
      const isCurrent = () => !disposed && props.open
        && revision === requestRevision && listId === selected.value
        && contextRevision === store.contextRevision;
      try {
        const params = listId ? `?list_id=${encodeURIComponent(listId)}` : "";
        const payload = await api.get(`/api/tv/lists${params}`);
        if (!isCurrent()) return;
        lists.value = payload.lists || payload.watchlists || [];
        rows.value = payload.rows || payload.items || payload.symbols || [];
        notice.value = [payload.warning, ...(payload.warnings || [])].filter(Boolean).join(" ");
        const selectedId = payload.selected_list ? String(payload.selected_list.id || payload.selected_list.list_id || "") : "";
        const knownSelected = lists.value.some((item) => String(item.id || item.list_id || "") === selected.value);
        // The response already contains the server-selected list's rows.
        applyingSelection = true;
        try {
          if (selectedId) selected.value = selectedId;
          else if ((!selected.value || !knownSelected) && lists.value.length) {
            selected.value = String(lists.value[0].id || lists.value[0].list_id || "");
          }
        } finally {
          applyingSelection = false;
        }
      } catch (exc) {
        if (isCurrent()) error.value = exc.payload?.detail || exc.message;
      } finally {
        inFlight = false;
        if (reloadQueued && props.open && !disposed) load();
        else loading.value = false;
      }
    }

    function stopTimer() {
      clearInterval(timer);
      timer = 0;
    }

    function schedule() {
      stopTimer();
      timer = setInterval(() => { if (props.open) load(); }, REFRESH_MS);
    }

    function invalidate() {
      requestRevision += 1;
      if (props.open) load();
    }

    function stop() {
      stopTimer();
      requestRevision += 1;
      reloadQueued = false;
      loading.value = false;
    }

    watch(() => props.open, (isOpen) => {
      if (isOpen) { load(); schedule(); } else { stop(); }
    }, { immediate: true, flush: "sync" });
    watch(selected, () => { if (!applyingSelection) invalidate(); }, { flush: "sync" });
    watch(() => store.contextRevision, invalidate, { flush: "sync" });
    onUnmounted(() => { disposed = true; stop(); });

    return { props, emit, lists, selected, rows, loading, error, notice, columns, load };
  },
  template: `
    <div v-if="props.open" class="overlay fade-in" role="dialog" aria-modal="true">
      <div class="overlay-head">
        <h2>TradingView Lists <span class="muted" style="font-weight:400">(auto-refresh 15s)</span></h2>
        <div class="overlay-filters">
          <select v-model="selected" style="min-width: 200px">
            <option v-for="l in lists" :key="l.id || l.list_id" :value="String(l.id || l.list_id)">
              {{ l.name || l.title || (l.id || l.list_id) }}
            </option>
          </select>
          <button @click="load" :disabled="loading" aria-label="Refresh TradingView lists" title="Refresh TradingView lists">⟳</button>
        </div>
        <button class="ghost" @click="emit('close')" aria-label="Close">✕</button>
      </div>
      <div class="overlay-body">
        <div v-if="error" class="error">{{ error }}</div>
        <div v-if="notice" class="notice warn-text">{{ notice }}</div>
        <div v-else-if="loading && !rows.length" class="skeleton" style="height: 200px"></div>
        <DataTable v-if="rows.length || (!error && !loading)" :columns="columns" :rows="rows"
                   emptyText="No TradingView symbols available">
          <template #cell-symbol="{ row }">
            <button class="asset-link" @click="emit('select-asset', { tv_symbol: row.symbol_full || row.symbol, exchange: row.exchange, name: row.name || row.description || row.symbol })"
                    :aria-label="'Preview ' + (row.name || row.symbol)">{{ row.name || row.symbol }}</button>
          </template>
          <template #cell-zacks_rank="{ row }">
            <span :title="[row.zacks_symbol, row.zacks_esp, row.zacks_note, row.zacks_error].filter(Boolean).join(' · ')">
              {{ row.zacks_rank || "n/a" }}
            </span>
          </template>
        </DataTable>
      </div>
    </div>
  `,
});
