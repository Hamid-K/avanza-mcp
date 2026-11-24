// Dual console pane mirroring the TUI: app activity + live MCP interactions.
import { defineComponent, computed, ref, watch, nextTick, onMounted, onUnmounted } from "vue";
import { store } from "../store.js";
import { highlightLog } from "../loghl.js";

export default defineComponent({
  name: "ActivityLog",
  setup() {
    const entries = computed(() => store.activityLog || []);
    const mcpEntries = computed(() => store.mcpLog || []);
    const appHost = ref(null);
    const mcpHost = ref(null);
    const panelHost = ref(null);
    const rowHost = ref(null);
    const activityWidth = ref(loadWidth());
    const height = ref(loadHeight());
    const resizing = ref(null);
    let resizeObserver = null;

    function loadHeight() {
      try {
        const value = Number(localStorage.getItem("avanza.web.layout.logHeight"));
        return Number.isFinite(value) && value > 0 ? Math.max(180, Math.min(800, value)) : 260;
      } catch { return 260; }
    }

    function setHeight(value) {
      const parsed = Number(value);
      if (!Number.isFinite(parsed) || parsed <= 0) return;
      height.value = Math.max(180, Math.min(800, parsed));
      try { localStorage.setItem("avanza.web.layout.logHeight", String(Math.round(height.value))); } catch {}
    }

    function loadWidth() {
      try {
        const value = Number(localStorage.getItem("avanza.web.layout.activityLogWidth"));
        return Number.isFinite(value) && value > 0 ? Math.max(25, Math.min(75, value)) : 50;
      } catch {
        return 50;
      }
    }

    function saveWidth() {
      try { localStorage.setItem("avanza.web.layout.activityLogWidth", String(Math.round(activityWidth.value))); } catch {}
    }

    const rowStyle = computed(() => ({ "--activity-log-width": `${activityWidth.value}%` }));
    const panelStyle = computed(() => ({ height: `${height.value}px` }));

    function startConsoleResize(event) {
      event.preventDefault();
      const rect = rowHost.value?.getBoundingClientRect();
      if (!rect || rect.width <= 0) return;
      resizing.value = { kind: "width", left: rect.left, width: rect.width };
      startPointerResize();
    }

    function startHeightResize(event) {
      event.preventDefault();
      resizing.value = { kind: "height", startY: event.clientY, height: height.value };
      startPointerResize();
    }

    function startPointerResize() {
      document.body.classList.add("is-resizing");
      window.addEventListener("pointermove", onConsoleResize);
      window.addEventListener("pointerup", stopConsoleResize, { once: true });
    }

    function onConsoleResize(event) {
      const state = resizing.value;
      if (!state) return;
      if (state.kind === "height") { setHeight(state.height + event.clientY - state.startY); return; }
      const percent = ((event.clientX - state.left) / state.width) * 100;
      activityWidth.value = Math.max(25, Math.min(75, percent));
    }

    function stopConsoleResize() {
      if (resizing.value) saveWidth();
      resizing.value = null;
      document.body.classList.remove("is-resizing");
      window.removeEventListener("pointermove", onConsoleResize);
      window.removeEventListener("pointerup", stopConsoleResize);
    }

    function follow(hostRef) {
      return async () => {
        const element = hostRef.value;
        const shouldFollow = !element || element.scrollTop + element.clientHeight >= element.scrollHeight - 24;
        await nextTick();
        if (shouldFollow && hostRef.value) hostRef.value.scrollTop = hostRef.value.scrollHeight;
      };
    }
    watch(() => entries.value.at(-1), follow(appHost), { immediate: true });
    watch(() => mcpEntries.value.at(-1), follow(mcpHost), { immediate: true });
    onMounted(() => {
      resizeObserver = new ResizeObserver(() => {
        const measured = Math.round(panelHost.value?.getBoundingClientRect().height || 0);
        if (measured && measured !== height.value) setHeight(measured);
      });
      if (panelHost.value) resizeObserver.observe(panelHost.value);
    });
    onUnmounted(() => { stopConsoleResize(); resizeObserver?.disconnect(); });

    return { entries, mcpEntries, appHost, mcpHost, panelHost, panelStyle, rowHost, rowStyle, height, setHeight, startHeightResize, startConsoleResize, highlightLog };
  },
  template: `
    <section ref="panelHost" class="panel log-panel" :style="panelStyle" aria-label="Activity and MCP logs">
      <div ref="rowHost" class="console-row" :style="rowStyle">
        <div class="console-pane">
          <div class="panel-title"><h2>Activity</h2><label class="log-height-control">Height
            <input type="number" aria-label="Log height" :value="height" min="180" max="800" step="20" @change="setHeight($event.target.value); $event.target.value = height">
          </label></div>
          <div ref="appHost" class="log-scroll mono" aria-live="polite">
            <div v-if="!entries.length" class="muted" style="padding: 8px">Session activity appears here.</div>
            <div v-for="(entry, i) in entries" :key="i" class="log-line">
              <span class="muted">{{ entry.timestamp }}</span> <span v-html="highlightLog(entry.message)"></span>
            </div>
          </div>
        </div>
        <div class="resize-bar vertical console-splitter" role="separator" aria-label="Resize Activity and MCP Live logs"
             @pointerdown="startConsoleResize"></div>
        <div class="console-pane mcp-pane">
          <div class="panel-title"><h2>MCP Live</h2><span class="muted">{{ mcpEntries.length }}</span></div>
          <div ref="mcpHost" class="log-scroll mono" aria-live="polite">
            <div v-if="!mcpEntries.length" class="muted" style="padding: 8px">MCP tool calls stream here when the bridge is active.</div>
            <div v-for="(entry, i) in mcpEntries" :key="i" class="log-line">
              <span class="muted">{{ entry.timestamp }}</span> <span v-html="highlightLog(entry.message)"></span>
            </div>
          </div>
        </div>
      </div>
      <div class="resize-bar horizontal log-height-resizer" role="separator" aria-label="Resize log height" aria-orientation="horizontal"
           tabindex="0" :aria-valuenow="height" aria-valuemin="180" aria-valuemax="800" title="Resize log height"
           @pointerdown="startHeightResize" @keydown.up.prevent="setHeight(height - 20)" @keydown.down.prevent="setHeight(height + 20)"></div>
    </section>
  `,
});
