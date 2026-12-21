// REST hydration + commands. WS keeps the store fresh afterwards.
import { api } from "./api.js";
import { watch } from "vue";
import { store, toast, applySessions, applyOrderView, applyStoplosses, bumpContextRevision, captureMcpContext,
  isMcpContextCurrent, invalidateMcpStatus, applyMcpStatus } from "./store.js";

let mcpStatusRequest = 0;
let mcpRefreshQueued = false;
let contextChanges = 0;

watch(() => store.mcpContextRevision, () => {
  if (mcpRefreshQueued) return;
  mcpRefreshQueued = true;
  Promise.resolve().then(() => {
    mcpRefreshQueued = false;
    if (store.auth.authenticated && !store.mcpContextPending && !store.mcpBusy) {
      hydrateMcp(false).catch(() => {});
    }
  });
}, { flush: "sync" });

async function changeContext(action) {
  contextChanges += 1;
  store.mcpContextPending = true;
  invalidateMcpStatus();
  try {
    return await action();
  } finally {
    contextChanges -= 1;
    store.mcpContextPending = contextChanges > 0;
    if (!store.mcpContextPending) await hydrateMcp(false).catch(() => {});
  }
}

export async function hydrateAll() {
  store.meta = await api.get("/api/meta");
  await hydrateSessions();
  const tasks = [hydrateMcp()];
  if (store.sessions.length) {
    tasks.push(hydratePortfolio(), hydrateOrders(), hydrateStoplosses());
  }
  await Promise.all(tasks);
}

export async function hydrateMcp(includeLog = true) {
  if (store.mcpContextPending || store.mcpBusy) return false;
  const context = captureMcpContext();
  const request = ++mcpStatusRequest;
  store.mcpPending = true;
  try {
    const payload = await api.get("/api/mcp/status");
    if (!isMcpContextCurrent(context)) return false;
    const currentRequest = request === mcpStatusRequest;
    const applied = currentRequest && applyMcpStatus(payload, context);
    if (currentRequest && !applied) store.mcpError = "Authorization status is unavailable for this account.";
    if (includeLog) {
      const log = await api.get("/api/mcp/log");
      if (isMcpContextCurrent(context)) store.mcpLog = log.entries || [];
    }
    return applied;
  } catch (exc) {
    if (request === mcpStatusRequest && isMcpContextCurrent(context)) {
      store.mcpPending = true;
      store.mcpError = exc.payload?.detail || exc.message;
    }
    throw exc;
  }
}

export async function hydrateSessions() {
  const context = captureMcpContext();
  const payload = await api.get("/api/sessions");
  if (!isMcpContextCurrent(context)) return;
  applySessions(payload);
  invalidateMcpStatus();
}

export async function hydratePortfolio() {
  const context = captureMcpContext();
  const payload = await api.get("/api/portfolio");
  if (isMcpContextCurrent(context)) store.portfolio = payload;
}

export async function hydrateOrders() {
  const context = captureMcpContext();
  const prior = store.orderView;
  try {
    const payload = await api.get("/api/orders/open");
    if (isMcpContextCurrent(context) && store.orderView === prior) applyOrderView(payload);
  } catch (error) {
    if (isMcpContextCurrent(context) && store.orderView === prior) {
      store.orderView = { available: false, last_success_at: prior?.last_success_at };
    }
    throw error;
  }
}

export async function hydrateStoplosses() {
  const context = captureMcpContext();
  const payload = await api.get("/api/stoplosses");
  if (isMcpContextCurrent(context)) applyStoplosses(payload);
}

function boundedLogin(promise, milliseconds) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error("Sign-in request timed out. Refresh sessions before retrying.")), milliseconds);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

export async function addSession(body) {
  return changeContext(async () => {
    const result = await boundedLogin(api.post("/api/sessions", body), 310000);
    applySessions(result);
    await boundedLogin(hydrateAll(), 30000);
    bumpContextRevision();
    return result;
  });
}

export async function addSavedSessions(profiles) {
  return changeContext(async () => {
    const result = await boundedLogin(api.post("/api/sessions/batch", { profiles }), profiles.length * 300000 + 10000);
    applySessions(result);
    try {
      await boundedLogin(hydrateAll(), 30000);
    } catch (exc) {
      result.hydration_error = exc.message;
    }
    bumpContextRevision();
    return result;
  });
}

export async function activateSession(sessionId) {
  return changeContext(async () => {
    const result = await api.post(`/api/sessions/${encodeURIComponent(sessionId)}/activate`);
    applySessions(result);
    await Promise.all([hydratePortfolio(), hydrateOrders(), hydrateStoplosses()]);
    bumpContextRevision();
  });
}

export async function logoutSession(sessionId) {
  return changeContext(async () => {
    const result = await api.del(`/api/sessions/${encodeURIComponent(sessionId)}`);
    applySessions(result);
    if (store.sessions.length) {
      await Promise.all([hydratePortfolio(), hydrateOrders(), hydrateStoplosses()]);
    } else {
      store.portfolio = null;
      store.orderView = null;
      store.stoplosses = [];
    }
    bumpContextRevision();
  });
}

export async function selectAccount(accountId) {
  return changeContext(async () => {
    const tenantSessionId = store.activeSessionId;
    const result = await api.post(`/api/accounts/${encodeURIComponent(accountId)}/select`);
    if (store.activeSessionId !== tenantSessionId) return;
    store.selectedAccountId = result.selected_account_id || accountId;
    const active = store.sessions.find((session) => session.session_id === store.activeSessionId);
    if (active) active.selected_account_id = store.selectedAccountId;
    await Promise.all([hydratePortfolio(), hydrateOrders(), hydrateStoplosses()]);
    bumpContextRevision();
  });
}

export async function manualRefresh() {
  try {
    await api.post("/api/refresh");
    toast("Refresh requested", "info", 1500);
  } catch (exc) {
    toast(`Refresh failed: ${exc.message}`, "error");
  }
}
