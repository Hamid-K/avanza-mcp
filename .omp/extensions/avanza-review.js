import { createHash } from "node:crypto";
import { lstatSync, readFileSync, realpathSync } from "node:fs";
import { dirname, join } from "node:path";

const roles = new Set(["slow", "advisor", "avanza-support", "avanza-executor"]);
const journal = "avanza.review.guard.v1";
const limit = 25;
const exhausted = "BLOCKED: advisor request budget exhausted. No approval. Report missing checks to the coordinator.";
const referral = "Dispatch the returned advisor_task now using task with agent=advisor and its exact handoff path and digest. Do not ask the owner to prepare files, run the review or enable /advisor. Recheck the exact verdict via validation_arguments. A consultation with blockers can never approve execution.";
const agent = /^agent:\/\/(?!peers$)[A-Za-z][A-Za-z0-9_-]{0,31}$/i;
const evidence = /^output\/(?:[\w-][\w.-]*\/)*[\w-][\w.-]*\.(?:json|md)$/;
const policy = /^(?:README|AGENTS|CLAUDE|GEMINI|\.omp\/RULES|\.omp\/agents\/(?:slow|advisor|avanza-support|avanza-executor)|(?:docs|INSTRUCTIONS)\/[\w-]+)\.md$/;

function worker({ agent }) {
  // The optional depth-zero advisor overlay is not a financial task worker.
  return agent.kind === "sub" && roles.has(agent.name) && !(agent.name === "advisor" && agent.depth === 0);
}

function block(reason) {
  return { block: true, reason: `BLOCKED: ${reason} Use avanza_review_registry (describe / registry_actions) and avanza_validate_review_packet. Escalate missing fields or evidence to the coordinator; no approval by omission.` };
}

// Only explicit file references in the assignment grant workers local output access.
function assign(state, text) {
  if (typeof text !== "string") return;
  for (const match of text.matchAll(/(?:^|[\s"'`(=:])(output\/[\w./-]+\.(?:json|md))(?=\.?(?:$|[\s"'`),;:}]))/g)) {
    state.files.add(match[1]);
  }
}

function hasHandoff(root, task) {
  const grant = { files: new Set() };
  assign(grant, task);
  const files = [...grant.files].filter(path => path.includes("/handoff-"));
  return files.length === 1 && fileAllowed(root, files[0], grant);
}

function restore(ctx) {
  const state = { enabled: false, requests: 0, pending: false, spills: new Map(), files: new Set(), writes: new Set(),
    referrals: new Set() };
  let replies = 0;
  for (const entry of ctx.sessionManager.getBranch()) {
    if (entry.type === "custom" && entry.customType === journal) {
      const { enabled, requests, spill } = entry.data;
      if (enabled !== undefined) state.enabled = enabled;
      if (requests) state.requests = Math.max(requests, state.requests);
      if (spill) recordGap(state, ...spill);
    } else if (ctx.agent.kind === "sub") {
      if (entry.type === "session_init" && entry.task) assign(state, entry.task);
      if (entry.type === "message" && entry.message.role === "assistant") replies++;
      if (entry.type === "message" && entry.message.role === "user") {
        const { content } = entry.message;
        if (typeof content === "string") assign(state, content);
        else for (const part of content) if (part.type === "text") assign(state, part.text);
      }
    }
  }
  // Count existing work even if a parked worker predates this extension.
  state.requests = Math.max(state.requests, replies);
  return state;
}

function recordGap(state, id, first, last) {
  const ranges = state.spills.get(id) ?? [];
  if (ranges.length >= 3 || ranges.some(([a, b]) => first <= b && last >= a)) return false;
  ranges.push([first, last]);
  state.spills.set(id, ranges);
  return true;
}

function exists(path) {
  return lstatSync(path, { throwIfNoEntry: false }) !== undefined;
}

function newOutput(root, path) {
  const target = join(root, path);
  return !exists(target) && realpathSync(dirname(target)) === dirname(target);
}

// Reject links even within output/. A selector may itself be part of a literal filename.
function fileAllowed(root, path, state, suffix = "") {
  if (!policy.test(path) && !(evidence.test(path) && (!state || state.files.has(path)))) return false;
  const file = join(root, path);
  if (suffix && exists(file + suffix)) return false;
  const actual = realpathSync(file);
  if (file !== actual && !(/^(AGENTS|CLAUDE|GEMINI)\.md$/.test(path) && actual === join(root, "INSTRUCTIONS/PROVIDER_ENTRYPOINT.md"))) return false;
  const stat = lstatSync(actual);
  if (!stat.isFile() || stat.nlink !== 1) return false;
  if (!path.includes("/handoff-")) return true;
  const pin = path.match(/\/handoff-([a-f0-9]{64})\.json$/);
  return pin && createHash("sha256").update(readFileSync(actual)).digest("hex") === pin[1];
}

function checkRead(pi, ctx, state, main, tool, path) {
  const spill = /^local:\/\/([1-9]\d*)\.log(?::raw)?:(\d+)-(\d+)(?::raw)?$/.exec(path);
  if (spill && tool === "read") {
    const gap = [spill[1], Number(spill[2]), Number(spill[3])];
    const [, first, last] = gap;
    if (first > 0 && Number.isSafeInteger(last) && last >= first && last - first < 100 && recordGap(state, ...gap)) {
      pi.appendEntry(journal, { spill: gap });
      return;
    }
  }
  if (path.startsWith("local:")) return block("Read only missing local://N.log:A-B lines (100 at once, three non-overlapping gaps per spill). Request a scoped replacement for remaining gaps.");
  if (tool === "read" && agent.test(path)) return;
  const match = /^([\w./-]+\.\w+)((?::raw)?(?::\d+(?:[-+]\d+)?(?:,\d+(?:[-+]\d+)?)*)?(?::raw)?)$/.exec(path);
  if (match && !(tool === "grep" && /raw|,/.test(match[2]))) {
    const [, file, suffix] = match;
    let lines = 0;
    for (const [, start, op, end] of suffix.matchAll(/(\d+)(?:([-+])(\d+))?/g)) {
      const n = !op ? 1 : op === "+" ? Number(end) : Number(end) - Number(start) + 1;
      if (!(Number(start) > 0 && n > 0 && (lines += n) <= 200)) return block("Select at most 200 lines per file read. Request missing coverage explicitly.");
    }
    if (fileAllowed(realpathSync(ctx.cwd), file, main ? null : state, suffix)) return;
  }
  const field = tool === "read" && /^(output\/[\w./-]+\.json)(\?q=(?:\.[\w-]+(?:\[\d+\])*)+)$/.exec(path);
  if (field && fileAllowed(realpathSync(ctx.cwd), field[1], main ? null : state, field[2])) return;
  return block("Use one exact policy Markdown file, assigned output JSON/Markdown or agent://Worker handoff; no source, diagrams, globs, directory or alias searches.");
}

function reviewCommand(root, command) {
  const prefix = /^(?:uv run )?python3? avanza_cli\.py review /;
  if (!prefix.test(command) || !/^[\w. /-]+$/.test(command)) return false;
  const args = command.replace(prefix, "").split(" ");
  const seen = new Set();
  for (let i = 0; i < args.length; i++) {
    const key = args[i];
    if (seen.has(key)) return false;
    seen.add(key);
    if (key === "--usage-only") continue;
    const path = args[++i];
    if (!path || path.split("/").includes("..")) return false;
    if (key === "--input") {
      if (!evidence.test(path) || !path.endsWith(".json") || !fileAllowed(root, path, null)) return false;
    } else if (key === "--output-dir") {
      if (!/^output\/(?:[\w-][\w.-]*\/)*[\w-][\w.-]*$/.test(path) || !newOutput(root, path)) return false;
    } else if (key !== "--stats-db" || !/^\/?(?:[\w.-]+\/)*[\w.-]+\.(?:db|sqlite3?)$/.test(path)) return false;
  }
  return seen.has("--input");
}

// The proxy validates the referenced bytes. Also enforce assignment when the worker
// validates directly through MCP instead of reading the handoff first.
function assignedHandoff(state, { handoff }) {
  if (!state || !handoff) return true;
  const { file, sha256 } = handoff;
  return state.files.has(file) && evidence.test(file) && /^[a-f0-9]{64}$/.test(sha256)
    && file.endsWith(`/handoff-${sha256}.json`);
}

// Only a single mounted command. JSON stays in one single-quoted argument; never @FILE or stdin.
function mcpCommand(command, profiles) {
  const m = /^mcp-(avanza_cli|avanza_review) (?:--help|(?:(?:avanza|tv) )?[a-z][a-z0-9_]*(?: --help| (?:-j|--json) '([^'`$\r\n]+)')?)$/.exec(command);
  if (!m || !profiles.includes(m[1])) return false;
  return !m[2] || (m[2].startsWith("{") && typeof JSON.parse(m[2]) === "object");
}

// Identify only the coordinator's exact native or mounted calls. A quoted user
// request, a normal MCP read and a passive advisor event are not dispatch signals.
function coordinatorCall({ toolName, input }) {
  if (toolName === "mcp__avanza_review_avanza_status" && input.review_startup === true) return "startup";
  if (toolName === "mcp__avanza_cli_avanza_validate_review_packet" && input.action_review) return "action";
  if (toolName !== "bash" || typeof input.command !== "string") return;
  const match = /^mcp-(avanza_review avanza_status|avanza_cli avanza[ _]validate_review_packet) (?:-j|--json) '([^'`$\r\n]+)'$/.exec(input.command);
  if (!match) return;
  const args = JSON.parse(match[2]);
  if (match[1].startsWith("avanza_review ") ? args?.review_startup === true : args?.action_review) {
    return match[1].startsWith("avanza_review ") ? "startup" : "action";
  }
}

function readyReferral(event) {
  const details = event.details;
  const text = (details?.rawContent ?? event.content)?.find(part => part.type === "text")?.text;
  let payload = details?.structuredContent;
  if (!payload && text) {
    try { payload = JSON.parse(text); } catch { return; }
  }
  const result = payload?.result ?? payload;
  if (payload?.ok === false || payload?.verification_ok === false || result?.review_purpose !== "action"
      || !result.local_rechecked || !result.native_rechecked_at || result.ready_for_review !== true
      || result.review_accepted !== false || result.advisor_task?.agent !== "advisor") return;
  const ref = result.validation_arguments?.handoff;
  if (typeof ref?.file === "string" && evidence.test(ref.file) && /^[a-f0-9]{64}$/.test(ref.sha256)
      && ref.file.endsWith(`/handoff-${ref.sha256}.json`)) return ref.file;
}

function checkCall(pi, ctx, state, role, { toolName: tool, input }) {
  const main = role === "coordinator";
  const profiles = main ? ["avanza_cli", "avanza_review"] : [role === "avanza-executor" ? "avanza_cli" : "avanza_review"];
  if (profiles.some(profile => tool.startsWith(`mcp__${profile}_`))) {
    if (role === "advisor" && tool.endsWith("_validate_review_packet") && !input.handoff) {
      return block("Request a pinned handoff from the coordinator. Never rebuild a packet or guess its hashes.");
    }
    if (main || assignedHandoff(state, input)) return;
    return block("Use the exact handoff file and SHA-256 assigned by the coordinator.");
  }
  if (tool === "read" || tool === "grep") return checkRead(pi, ctx, state, main, tool, input.path ?? "");
  if (tool === "yield" || (main && ["wait", "ask", "todo"].includes(tool))) return;
  if (main && tool === "task") {
    const tasks = input.tasks ?? [input];
    if (!tasks.length || tasks.some(t => !roles.has(t.agent) || t.model || t.tools || t.isolated)) {
      return block("Dispatch explicitly to slow, advisor, avanza-support or avanza-executor without overrides.");
    }
    if (tasks.some(t => t.agent === "advisor" && !hasHandoff(realpathSync(ctx.cwd), t.task))) {
      return block("Each advisor task needs one verified handoff. For an order, pin an operational capture, get slow's proposal and use avanza_validate_review_packet(action_review) on standard stdio. Dispatch its advisor_task yourself; not /advisor on.");
    }
    return;
  }
  if (main && tool === "write") {
    const { path, content } = input;
    if (agent.test(path)) return;
    if (evidence.test(path) && path.endsWith(".json") && !/\/handoff-/.test(path) && !state.writes.has(path) && newOutput(realpathSync(ctx.cwd), path)) {
      JSON.parse(content);
      state.writes.add(path);
      return;
    }
    return block("Only new output JSON inputs or agent://Worker messages. Arrange authorized ledger updates separately.");
  }
  if (main && tool === "bash" && !input.pty && !input.name && !input.ready && !input.notify) {
    if (mcpCommand(input.command, profiles) || reviewCommand(realpathSync(ctx.cwd), input.command)) return;
    return block("Use a single mounted MCP command with --help or -j 'JSON', or the coordinator's offline review CLI with explicit file arguments.");
  }
  return block("Tool outside the trading role. Use exact read/grep paths and the assigned MCP profile.");
}

export default function avanzaReview(pi) {
  // OMP rebinds this factory to each restricted child, including cold revival.
  let session, state;
  function current(ctx) {
    const id = ctx.sessionManager.getSessionId();
    if (!state || session !== id) {
      state = restore(ctx);
      session = id;
    }
    return state;
  }
  for (const event of ["session_branch", "session_tree", "session_switch"]) pi.on(event, () => { state = undefined; });
  pi.registerCommand("avanza-review", {
    description: "Coordinator tool guard: on | status | off (not trading authority)",
    handler(args, ctx) {
      if (ctx.agent.kind !== "main") return;
      const guard = current(ctx);
      const mode = args.trim();
      if (mode === "on" || mode === "off") {
        guard.enabled = mode === "on";
        if (!guard.enabled) guard.referrals.clear();
        pi.appendEntry(journal, { enabled: guard.enabled });
      }
      ctx.ui.notify(`Avanza coordinator guard ${guard.enabled ? "ON" : "OFF"}. /avanza-review on|status|off. No trading authority.`, "info");
    },
  });
  pi.on("before_agent_start", (event, ctx) => {
    if (worker(ctx)) assign(current(ctx), event.prompt);
  });
  pi.on("tool_result", (event, ctx) => {
    if (ctx.agent.kind !== "main" || event.isError || !current(ctx).enabled) return;
    const guard = current(ctx);
    if (event.toolName === "task") {
      for (const task of event.input.tasks ?? [event.input]) {
        if (task.agent !== "advisor") continue;
        const assigned = { files: new Set() };
        assign(assigned, task.task);
        for (const file of assigned.files) guard.referrals.delete(file);
      }
    } else if (coordinatorCall(event) === "action") {
      const file = readyReferral(event);
      if (file) {
        guard.referrals.add(file);
        return { additionalContext: referral };
      }
    }
  });
  // Only a freshly validated, still-undispatched order can resume the
  // coordinator once. Ordinary tools and completed referrals never start a turn.
  pi.on("session_stop", (event, ctx) => {
    if (ctx.agent.kind !== "main") return;
    const guard = current(ctx);
    if (!guard.referrals.size) return;
    guard.referrals.clear();
    if (guard.enabled && !event.stop_hook_active && !event.signal?.aborted) {
      return { continue: true, additionalContext: referral };
    }
  });
  pi.on("tool_call", (event, ctx) => {
    const { kind, name } = ctx.agent;
    if (kind === "sub" && !worker(ctx)) return;
    const guard = current(ctx);
    if (kind === "main" && !guard.enabled) {
      const tradingTask = event.toolName === "task" && (event.input.tasks ?? [event.input]).some(t => roles.has(t.agent));
      if (!tradingTask) {
        try {
          if (!coordinatorCall(event)) return;
        } catch (error) {
          if (error instanceof SyntaxError) return block("Invalid MCP JSON.");
          throw error;
        }
      }
      guard.enabled = true;
      pi.appendEntry(journal, { enabled: true });
      ctx.ui.notify("Avanza trading guard ON for this session. This does not grant trading authority.", "info");
    }
    if (kind === "sub" && name === "advisor" && guard.requests >= limit && event.toolName !== "yield") {
      ctx.abort();
      return { block: true, reason: exhausted };
    }
    try {
      return checkCall(pi, ctx, guard, kind === "main" ? "coordinator" : name, event);
    } catch (error) {
      if (error instanceof SyntaxError || error.code) return block("Invalid JSON or missing/unreadable file. Supply a valid exact reference.");
      throw error;
    }
  });

  // Reserve before inference, not after a reply. The payload hook also covers retries
  // without a fresh context pass. Do not count both hooks for one request.
  function meter(event, ctx) {
    if (!worker(ctx) || ctx.agent.name !== "advisor") return;
    const guard = current(ctx);
    if (event.type === "before_provider_request" && guard.pending) {
      guard.pending = false;
      return;
    }
    if (guard.requests >= limit) {
      guard.pending = false;
      ctx.abort();
      ctx.ui.notify(exhausted, "error");
      return;
    }
    guard.pending = event.type === "context";
    pi.appendEntry(journal, { requests: ++guard.requests });
    if (guard.pending && guard.requests === limit) {
      return { messages: [...event.messages, { role: "user", content: "Final request (25/25). No more tools. If any check is incomplete return BLOCKED, never approval.", timestamp: Date.now() }] };
    }
  }
  pi.on("context", meter);
  pi.on("before_provider_request", meter);
  pi.on("cache_warming_decision", (_event, ctx) => {
    if (worker(ctx) && ctx.agent.name === "advisor") return { action: "stop" };
  });
}
