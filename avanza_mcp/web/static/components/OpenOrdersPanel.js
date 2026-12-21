// Ongoing (open) orders with cancel shortcuts.
import { defineComponent, computed } from "vue";
import { store } from "../store.js";
import DataTable from "./DataTable.js";

export default defineComponent({
  name: "OpenOrdersPanel",
  components: { DataTable },
  emits: ["cancel"],
  setup(_, { emit }) {
    const columns = [
      { key: "displayKind", label: "Kind" },
      { key: "Stock", label: "Instrument" },
      { key: "Side", label: "Side", cellClass: (r) => ({ BUY: "up", SELL: "down" })[r.Side] || "" },
      { key: "Volume", label: "Volume", numeric: true },
      { key: "Price", label: "Price", numeric: true },
      { key: "Valid Until", label: "Valid Until" },
      { key: "Status", label: "Status" },
      { key: "_cancel", label: "" },
    ];
    const view = computed(() => store.orderView);
    const rows = computed(() => {
      const current = view.value;
      const live = (current?.available ? current.items : []) || [];
      const funds = (current?.fund_orders || []).map((r) => ({
        displayKind: "Fund", Stock: r.instrument_name, Side: r.side, Volume: r.volume, Status: r.status,
      }));
      const paper = (current?.paper_items || []).map((r) => ({
        ...r, displayKind: "Paper order", Stock: r.stock, Side: r.side, Volume: r.volume,
        Price: r.trigger_or_price, "Valid Until": r.valid_or_created, Status: r.status,
      }));
      return [...live.map((r) => ({ ...r, displayKind: "Live order" })), ...funds, ...paper];
    });
    return { columns, view, rows, emit };
  },
  template: `
    <section class="panel">
      <div class="panel-title"><h2>Ongoing Orders</h2></div>
      <p class="muted">Last successful live order read: {{ view?.last_success_at || "none" }}</p>
      <p v-if="!view?.available" role="status">Live orders unavailable</p>
      <p v-else-if="!view.fund_orders_available" role="status">Fund orders unavailable</p>
      <DataTable v-if="rows.length || view?.available" :columns="columns" :rows="rows"
                 :emptyText="view?.fund_orders_available ? 'No open orders' : 'No regular orders'">
        <template #cell-_cancel="{ row }">
          <button v-if="row.id || row['Order ID']" class="cell-btn cancel"
                  @click="emit('cancel', { kind: row.displayKind === 'Paper order' ? 'paper' : 'order', row })"
                  :aria-label="'Cancel order for ' + row.Stock">×</button>
        </template>
      </DataTable>
    </section>
  `,
});
