// Both MCP views share display preferences, never the order of the event buffer.
import { computed, defineComponent, nextTick, onMounted, ref, watch } from "vue";
import { store } from "../store.js";
import { highlightLog } from "../loghl.js";

function preference(name, fallback) {
  const key = `avanza.web.mcpLog.${name}`;
  const choice = ref(fallback);
  try {
    const saved = localStorage.getItem(key);
    if (saved === "true" || saved === "false") choice.value = saved === "true";
  } catch {}
  watch(choice, value => {
    try { localStorage.setItem(key, String(value)); } catch {}
  });
  return choice;
}

const newestFirst = preference("newestFirst", false);
const autoScroll = preference("autoScroll", true);

export default defineComponent({
  name: "McpLog",
  props: { title: { type: String, required: true } },
  setup() {
    const host = ref(null);
    // Timestamps and messages can repeat. Keep each event's DOM identity and
    // highlighted text while it moves through the rolling buffer.
    const rendered = new WeakMap();
    let nextId = 0;
    const lines = computed(() => {
      const rows = store.mcpLog.map(entry => {
        let row = rendered.get(entry);
        if (!row) {
          row = { id: nextId++, timestamp: entry.timestamp, html: highlightLog(entry.message) };
          rendered.set(entry, row);
        }
        return row;
      });
      return newestFirst.value ? rows.reverse() : rows;
    });

    function showNewest() {
      const node = host.value;
      if (node) node.scrollTop = newestFirst.value ? 0 : node.scrollHeight;
    }

    onMounted(() => { if (autoScroll.value) showNewest(); });
    watch([() => store.mcpLog.at(-1), newestFirst, autoScroll], async ([last, first, follow], [previous, wasFirst]) => {
      if (follow || first !== wasFirst) {
        await nextTick();
        showNewest();
      } else if (previous && last !== previous) {
        // Anchor to the previous newest row: appends may also evict a wrapped
        // row at the opposite end, so the change in scrollHeight isn't enough.
        const node = host.value;
        const anchor = first ? node.firstElementChild : node.lastElementChild;
        const top = anchor.getBoundingClientRect().top;
        await nextTick();
        if (node.contains(anchor)) node.scrollTop += anchor.getBoundingClientRect().top - top;
      }
    });
    return { host, lines, newestFirst, autoScroll };
  },
  template: `
    <div class="panel-title mcp-log-heading">
      <h2>{{ title }}</h2><span class="muted">{{ lines.length }}</span>
      <label class="check-row"><input type="checkbox" v-model="newestFirst">Newest first</label>
      <label class="check-row"><input type="checkbox" v-model="autoScroll">Auto-scroll</label>
    </div>
    <div ref="host" class="log-scroll mcp-log-scroll mono" :aria-label="title" aria-live="polite" tabindex="0">
      <div v-if="!lines.length" class="muted">Tool calls and bridge events appear here.</div>
      <div v-for="line in lines" :key="line.id" class="log-line">
        <span class="muted">{{ line.timestamp }}</span> <span v-html="line.html"></span>
      </div>
    </div>
  `,
});
