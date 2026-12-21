// MCP management: bridge toggle, R/W, live-trading arming, token, log stream.
import { defineComponent, ref, onMounted, computed, nextTick, watch } from "vue";
import { api } from "../api.js";
import { hydrateMcp } from "../actions.js";
import { store, toast, captureMcpContext, isMcpContextCurrent,
  invalidateMcpStatus, applyMcpStatus } from "../store.js";
import { highlightLog } from "../loghl.js";

export default defineComponent({
  name: "McpPanel",
  setup() {
    const busy = computed(() => store.mcpBusy);
    const error = computed(() => store.mcpError);
    const logHost = ref(null);
    const status = computed(() => store.mcp);
    const pending = computed(() => store.mcpPending || store.mcpContextPending);
    const activeSession = computed(() => store.sessions.find((session) => session.session_id === store.activeSessionId));
    const selectedAccount = computed(() => activeSession.value?.accounts?.find((account) => String(account.id) === String(store.selectedAccountId)));
    const selectedLabel = computed(() => selectedAccount.value?.name || (!pending.value && status.value.selected_account_name) || "No account selected");
    const selectedEligible = computed(() => activeSession.value?.auth_valid === true
      && (!store.portfolio?.account_id || String(store.portfolio.account_id) === String(store.selectedAccountId))
      && !!selectedAccount.value && (status.value.eligible_accounts || []).some((account) =>
        account.tenant_session_id === store.activeSessionId && String(account.account_id) === String(store.selectedAccountId)));
    const selectedDisabled = computed(() => busy.value || pending.value || !status.value.read_write || !selectedEligible.value);
    const enableAllDisabled = computed(() => busy.value || pending.value || !status.value.read_write
      || !status.value.eligible_account_count || status.value.all_accounts_authorized);
    const revokeAllDisabled = computed(() => busy.value || pending.value || !status.value.authorized_account_count);
    const selectedState = computed(() => {
      if (pending.value) return "Checking";
      if (!selectedAccount.value) return "No account";
      if (!activeSession.value?.auth_valid) return "Expired";
      if (!selectedEligible.value) return "Unavailable";
      return status.value.live_trading ? "Authorized" : "Not authorized";
    });
    const authorizationState = computed(() => status.value.authorization_state === "PARTIAL" ? "Mixed"
      : status.value.authorization_state === "ALL" ? "All authorized" : "None authorized");

    async function refreshStatus() {
      await hydrateMcp().catch(() => {});
    }

    async function call(path, body) {
      if (store.mcpBusy || store.mcpContextPending || store.mcpPending) return;
      store.mcpBusy = true;
      invalidateMcpStatus();
      const context = captureMcpContext();
      try {
        const payload = await api.post(path, body);
        if (applyMcpStatus(payload, context) && path === "/api/mcp/live-trading" && body.enabled) {
          toast(`${body.scope === "all" ? "All eligible accounts" : selectedLabel.value} authorized; paper mode is OFF`, "warning");
        }
      } catch (exc) {
        if (isMcpContextCurrent(context)) store.mcpError = exc.payload?.detail || exc.message;
      } finally {
        const commandError = store.mcpError;
        store.mcpBusy = false;
        await hydrateMcp(false).catch(() => {});
        if (commandError && isMcpContextCurrent(context)) store.mcpError = commandError;
      }
    }

    const toggleBridge = () => call("/api/mcp/bridge", { enabled: !status.value.running });
    const toggleReadWrite = () => call("/api/mcp/read-write", { enabled: !status.value.read_write });

    function setLiveAuthorization(scope, enabled) {
      if (scope === "account" ? selectedDisabled.value : enabled ? enableAllDisabled.value : revokeAllDisabled.value) return;
      const body = scope === "account"
        ? { scope: "account", tenant_session_id: store.activeSessionId, account_id: store.selectedAccountId, enabled }
        : { scope: "all", enabled };
      if (enabled) body.acknowledge = true;
      return call("/api/mcp/live-trading", body);
    }
    const armLive = (scope = "account") => setLiveAuthorization(scope, true);
    const revokeLive = (scope = "account") => setLiveAuthorization(scope, false);

    async function copy(text, label) {
      try { await navigator.clipboard.writeText(text); toast(`${label} copied`, "info", 1800); }
      catch { toast("Clipboard unavailable", "warning"); }
    }

    watch(() => store.mcpLog.at(-1), async () => {
      const element = logHost.value;
      const shouldFollow = !element || element.scrollTop + element.clientHeight >= element.scrollHeight - 24;
      await nextTick();
      if (shouldFollow && logHost.value) logHost.value.scrollTop = logHost.value.scrollHeight;
    }, { immediate: true });

    onMounted(refreshStatus);
    return { store, status, busy, error, logHost,
             pending, selectedLabel, selectedState, selectedDisabled, enableAllDisabled, revokeAllDisabled,
             authorizationState, toggleBridge, toggleReadWrite, armLive, revokeLive, copy, highlightLog };
  },
  template: `
    <div class="mcp-grid mcp-authorization">
      <section class="panel">
        <div class="panel-title"><h2>MCP Bridge</h2>
          <span class="badge" :class="status.running ? 'ok' : ''">{{ status.running ? "RUNNING" : "STOPPED" }}</span>
        </div>
        <div class="mcp-controls">
          <label class="toggle-row">
            <input type="checkbox" :checked="status.running" :disabled="busy || pending" @change="toggleBridge">
            <div><strong>MCP bridge</strong>
              <div class="muted">Local HTTP bridge for MCP clients. Started on demand, random port, ephemeral token.</div>
            </div>
          </label>
          <label class="toggle-row">
            <input type="checkbox" :checked="status.read_write" :disabled="busy || pending" @change="toggleReadWrite">
            <div><strong>Read/Write mode</strong>
              <div class="muted">Allow MCP tools to request mutations. Disabling revokes live-trading authorization.</div>
            </div>
          </label>
          <div class="live-auth-strip" :class="{ inactive: !status.read_write, armed: !pending && status.all_accounts_authorized, mixed: !pending && status.authorization_state === 'PARTIAL' }"
               :aria-busy="busy || pending">
            <div class="live-auth-heading">
              <strong>Live Trading authorization</strong>
              <span class="live-auth-count muted" aria-live="polite">{{ pending ? "Checking authorization" : status.authorized_account_count + " of " + status.eligible_account_count + " authorized" }}</span>
            </div>
            <div class="live-auth-account">
              <span class="live-auth-label" :title="selectedLabel">{{ selectedLabel }}</span>
              <span class="live-auth-state" :class="{ up: !pending && status.live_trading }">{{ selectedState }}</span>
              <button class="compact" :class="status.live_trading ? 'warn' : 'danger'"
                      :disabled="selectedDisabled" @click="status.live_trading ? revokeLive() : armLive()">
                {{ status.live_trading ? "Revoke account" : "Authorize account" }}
              </button>
            </div>
            <div class="live-auth-global">
              <span class="live-auth-state muted">{{ pending ? "" : authorizationState }}</span>
              <button class="danger compact" :disabled="enableAllDisabled" @click="armLive('all')">Enable all</button>
              <button class="ghost compact" :disabled="revokeAllDisabled" @click="revokeLive('all')">Revoke all</button>
            </div>
          </div>
        </div>
        <div class="error" role="alert">{{ error }}</div>
      </section>

      <section class="panel">
        <div class="panel-title"><h2>Connection</h2></div>
        <dl class="review-grid">
          <dt>Bridge URL</dt><dd class="mono">{{ status.url || "-" }}</dd>
          <dt>Token</dt>
          <dd>
            <button class="ghost mono" v-if="status.token" @click="copy(status.token, 'Token')" title="Copy token">
              {{ status.token.slice(0, 6) }}… ⧉
            </button>
            <span v-else>-</span>
          </dd>
          <dt>Proxy command</dt>
          <dd><button class="ghost mono" @click="copy(status.proxy_command, 'Proxy command')">{{ status.proxy_command }} ⧉</button></dd>
          <dt>Paper capability</dt><dd>{{ pending || typeof status.paper_supported !== "boolean" ? "unknown" : status.paper_supported ? "supported" : "unsupported" }}</dd>
          <dt>Paper mode</dt><dd>{{ pending || typeof status.paper_mode !== "boolean" ? "unknown" : status.paper_mode ? "on" : "off" }}</dd>
        </dl>
        <div class="muted" style="font-size: var(--fs-tiny)">
          Register in an MCP client with the proxy command; it reads .avanza_mcp_session.json automatically.
        </div>
      </section>

      <section class="panel mcp-log-panel">
        <div class="panel-title"><h2>MCP Log</h2><span class="muted">{{ store.mcpLog.length }}</span></div>
        <div ref="logHost" class="log-scroll mono">
          <div v-if="!store.mcpLog.length" class="muted" style="padding: 8px">Tool calls and bridge events appear here.</div>
          <div v-for="(entry, i) in store.mcpLog" :key="i" class="log-line">
            <span class="muted">{{ entry.timestamp }}</span> <span v-html="highlightLog(entry.message)"></span>
          </div>
        </div>
      </section>
    </div>
  `,
});
