// Single reactive store. WS frames land here; components read from here.
import { reactive, watch } from "vue";

export const store = reactive({
  auth: { authenticated: false, checking: true, remembered: false },
  meta: { app_version: "", paper_mode: true, update: {}, has_session: false },
  wsState: "disconnected", // disconnected | connecting | connected
  sessions: [],
  activeSessionId: null,
  contextRevision: 0,
  historyRevision: 0,
  accounts: [],
  selectedAccountId: null,
  portfolio: null, // { rows, metrics, realtime }
  orderView: null,
  stoplosses: [],
  paperStoplosses: [],
  activityLog: [],
  paper: null,
  mcp: { running: false, read_write: false, live_trading: false, url: "", proxy_command: "" },
  mcpContextRevision: 0,
  mcpContextPending: false,
  mcpPending: true,
  mcpBusy: false,
  mcpError: "",
  mcpLog: [],
  toasts: [],
  loginProgress: null, // { message, index }
});

let toastId = 0;

export function toast(message, kind = "info", timeoutMs = 5000) {
  const id = ++toastId;
  store.toasts.push({ id, message, kind });
  if (timeoutMs > 0) {
    setTimeout(() => dismissToast(id), timeoutMs);
  }
}

export function dismissToast(id) {
  const index = store.toasts.findIndex((t) => t.id === id);
  if (index >= 0) store.toasts.splice(index, 1);
}

export function applySessionAccent() {
  const active = store.sessions.find((s) => s.session_id === store.activeSessionId);
  if (active && active.color) {
    document.documentElement.style.setProperty("--session-color", active.color);
  }
}

export function bumpContextRevision() {
  store.contextRevision += 1;
}

export function bumpHistoryRevision() {
  store.historyRevision += 1;
}

const scopeId = (value) => value == null || value === "" ? null : String(value);

export function captureMcpContext() {
  return {
    revision: store.mcpContextRevision,
    sessionId: scopeId(store.activeSessionId),
    accountId: scopeId(store.selectedAccountId),
  };
}

export function isMcpContextCurrent(context) {
  return context.revision === store.mcpContextRevision
    && context.sessionId === scopeId(store.activeSessionId)
    && context.accountId === scopeId(store.selectedAccountId);
}

export function invalidateMcpStatus() {
  store.mcpPending = true;
  store.mcpError = "";
  store.mcp = { ...store.mcp, live_trading: false, authorization_state: "NONE",
    authorized_account_count: 0, eligible_account_count: 0, all_accounts_authorized: false,
    authorized_accounts: [], eligible_accounts: [] };
  store.mcpContextRevision += 1;
}

export function applyMcpStatus(payload, context = captureMcpContext()) {
  if (!payload || !isMcpContextCurrent(context) || store.mcpContextPending) return false;
  if (payload.authorization_scope !== "ACCOUNT"
      || scopeId(payload.active_session_id) !== context.sessionId
      || scopeId(payload.selected_account_id) !== context.accountId
      || !Number.isInteger(payload.authorization_revision)
      || payload.authorization_revision < (store.mcp.authorization_revision ?? -1)) return false;
  store.mcp = payload;
  store.mcpPending = false;
  store.mcpError = "";
  if (typeof payload.paper_mode === "boolean") store.meta.paper_mode = payload.paper_mode;
  return true;
}

export function applySessions(payload) {
  store.sessions = payload.sessions || [];
  store.activeSessionId = payload.active_session_id || null;
  const active = store.sessions.find((session) => session.session_id === store.activeSessionId);
  store.accounts = active?.accounts || [];
  store.selectedAccountId = active?.selected_account_id || null;
  applySessionAccent();
}

watch(() => [store.activeSessionId, store.selectedAccountId, store.auth.authenticated], () => {
  invalidateMcpStatus();
  store.orderView = null;
  store.stoplosses = [];
  store.paperStoplosses = [];
}, { flush: "sync" });

function matchesSelectedAccount(payload) {
  return !!store.activeSessionId && !!store.selectedAccountId
    && payload?.tenant_session_id === store.activeSessionId
    && scopeId(payload.account_id) === scopeId(store.selectedAccountId);
}

export function applyOrderView(payload) {
  if (matchesSelectedAccount(payload)) store.orderView = payload;
}

export function applyStoplosses(payload) {
  if (!matchesSelectedAccount(payload)) return;
  store.stoplosses = payload.items || [];
  store.paperStoplosses = payload.paper_items || [];
}

const MCP_LOG_LIMIT = 500;

export function handleWsFrame(frame) {
  const { type, payload } = frame;
  switch (type) {
    case "portfolio":
      if (payload) store.portfolio = payload;
      bumpHistoryRevision();
      break;
    case "sessions":
      if (payload && payload.sessions) {
        applySessions(payload);
        invalidateMcpStatus();
      }
      break;
    case "orders":
      applyOrderView(payload);
      bumpHistoryRevision();
      break;
    case "stoplosses":
      applyStoplosses(payload);
      bumpHistoryRevision();
      break;
    case "paper":
      if (payload) store.paper = payload;
      break;
    case "mcp_status":
      if (!store.mcpBusy) applyMcpStatus(payload);
      break;
    case "mcp_log":
      store.mcpLog.push(payload);
      if (store.mcpLog.length > MCP_LOG_LIMIT) store.mcpLog.shift();
      break;
    case "notice":
      if (payload) {
        store.activityLog.push(payload);
        if (store.activityLog.length > 300) store.activityLog.shift();
        if (payload.severity && payload.severity !== "information") {
          toast(payload.message, payload.severity === "error" ? "error" : "warning");
        }
      }
      break;
    case "login_progress":
      store.loginProgress = payload;
      break;
    case "update_check":
      if (payload) store.meta.update = payload;
      break;
    default:
      break;
  }
}
