import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { copyFileSync, linkSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import guard from "../.omp/extensions/avanza-review.js";

function project(t) {
  const root = mkdtempSync(join(import.meta.dirname, "guard-"));
  t.after(() => rmSync(root, { force: true, recursive: true }));
  for (const dir of ["docs/diagrams", "INSTRUCTIONS", "output/day", ".omp/agents", ".omp/extensions"]) {
    mkdirSync(join(root, dir), { recursive: true });
  }
  for (const path of [".omp/agents/slow.md", "INSTRUCTIONS/PROVIDER_ENTRYPOINT.md", "INSTRUCTIONS/MANDATES.md", "README.md", "docs/mcp-performance.md", "docs/diagrams/large.json", "source.py", "output/day/report.json"]) {
    writeFileSync(join(root, path), "{}\n");
  }
  symlinkSync("INSTRUCTIONS/PROVIDER_ENTRYPOINT.md", join(root, "AGENTS.md"));
  symlinkSync("../source.py", join(root, "INSTRUCTIONS/ALIAS.md"));
  symlinkSync("../source.py", join(root, "INSTRUCTIONS/MANDATES.md:1-5"));
  symlinkSync("../docs/diagrams", join(root, "output/link"));
  linkSync(join(root, "source.py"), join(root, "INSTRUCTIONS/HARD.md"));
  return root;
}

// Model the public ExtensionAPI at the event boundary. Never open a live session, profile or broker.
function session(cwd, name, entries = []) {
  const events = new Map(), commands = new Map(), notices = [];
  const ctx = {
    cwd, agent: { kind: name ? "sub" : "main", name: name ?? "main", id: "Anonymous", depth: name ? 1 : 0 },
    sessionManager: { getSessionId: () => "test", getBranch: () => entries },
    abort() { this.aborted = true; }, ui: { notify: text => notices.push(text) },
  };
  guard({
    on: (type, handler) => events.set(type, handler),
    registerCommand: (key, spec) => commands.set(key, spec),
    appendEntry: (customType, data) => entries.push({ type: "custom", customType, data }),
  });
  const fire = (type, data) => events.get(type)({ type, ...data }, ctx);
  return {
    ctx, entries, notices, fire,
    mode: value => commands.get("avanza-review").handler(value, ctx),
    call: (toolName, input = {}) => fire("tool_call", { toolName, input }),
  };
}

function blocked(result) {
  assert.equal(result?.block, true);
  assert.match(result.reason, /^BLOCKED:/);
}

test("only explicit trading definitions are guarded, regardless of worker ID, prompt or fallback model", t => {
  const root = project(t);
  for (const role of [undefined, "task", "scout", "reviewer", "sonic"]) {
    const s = session(root, role);
    s.ctx.agent.id = "advisor";
    s.ctx.model = { id: "advisor" };
    s.fire("before_agent_start", { prompt: "slow advisor trading approval" });
    for (const tool of ["glob", "eval", "bash", "read"]) assert.equal(s.call(tool, { path: "source.py" }), undefined);
    s.fire("context", { messages: [] });
    assert.deepEqual(s.entries, []);
  }
  const passive = session(root, "advisor");
  passive.ctx.agent.depth = 0;
  passive.fire("context", { messages: [] });
  assert.equal(passive.call("read", { path: "source.py" }), undefined);
  assert.deepEqual(passive.entries, []);
  for (const role of ["advisor", "slow", "avanza-support", "avanza-executor"]) {
    const s = session(root, role);
    s.ctx.model = { id: "fallback" };
    for (const path of ["AGENTS.md", "README.md:4-8", "INSTRUCTIONS/MANDATES.md:6-20:raw", ".omp/agents/slow.md", "docs/mcp-performance.md", "agent://Plan1"]) {
      assert.equal(s.call("read", { path }), undefined, path);
    }
    assert.equal(s.call("grep", { path: "INSTRUCTIONS/MANDATES.md", pattern: "scope" }), undefined);
    for (const path of [undefined, ".", "output", "**/*", "*.md", "source.py", "source.py:raw:1-5", "docs/diagrams/large.json", "docs/diagrams/other.md", "INSTRUCTIONS/../source.py", "INSTRUCTIONS/ALIAS.md", "INSTRUCTIONS/MANDATES.md:1-5", "INSTRUCTIONS/HARD.md", "README.md;source.py", "README.md source.py", "README.md,source.py", "git://show/HEAD:source.py", "file:///source.py", "agent://A/model", "agent://peers", "agent://A/../source.py", "agent://123/A", "local://../source.py"]) {
      for (const tool of ["read", "grep", "glob"]) blocked(s.call(tool, { path }));
    }
    for (const tool of ["eval", "bash", "write", "task", "ast_grep", "lsp"]) blocked(s.call(tool, { command: "cat source.py" }));
    const profile = role === "avanza-executor" ? "avanza_cli" : "avanza_review";
    assert.equal(s.call(`mcp__${profile}_avanza_status`), undefined);
    blocked(s.call(`mcp__${profile === "avanza_cli" ? "avanza_review" : "avanza_cli"}_avanza_status`));
  }
});

test("a task reference permits only that evidence, not an adjacent, linked or altered handoff", t => {
  const root = project(t);
  const digest = createHash("sha256").update("{}\n").digest("hex");
  const file = `output/day/handoff-${digest}.json`;
  writeFileSync(join(root, file), "{}\n");
  const s = session(root, "advisor");
  blocked(s.call("read", { path: file }));
  const validate = "mcp__avanza_review_avanza_validate_review_packet";
  const request = { handoff: { file, sha256: digest } };
  blocked(s.call(validate, request));
  const task = `Inspect {"file":"${file}","sha256":"${digest}"} and output/link/large.json`;
  const coordinator = session(root);
  blocked(coordinator.call("task", { tasks: [{ agent: "advisor", task: "Guess the receipt" }] }));
  blocked(coordinator.call("read", { path: "source.py" }));
  assert.equal(coordinator.call("task", { tasks: [{ agent: "advisor", task }] }), undefined);
  blocked(s.call(validate, { packet: {}, receipt_sha256: digest }));
  s.fire("before_agent_start", { prompt: task });
  assert.equal(s.call(validate, request), undefined);
  blocked(s.call(validate, { handoff: { file, sha256: "0".repeat(64) } }));
  assert.equal(s.call("read", { path: `${file}:1-10` }), undefined);
  assert.equal(s.call("read", { path: `${file}?q=.packet.decisions[0]` }), undefined);
  blocked(s.call("read", { path: `${file}:1-201` }));
  blocked(s.call("read", { path: `${file}?q=.packet;source.py` }));
  blocked(s.call("read", { path: "output/day/report.json" }));
  blocked(s.call("read", { path: "output/link/large.json" }));
  const resumed = session(root, "advisor", [{ type: "session_init", task }]);
  assert.equal(resumed.call("read", { path: file }), undefined);
  writeFileSync(join(root, file), "{} ");
  blocked(resumed.call("read", { path: file }));
  blocked(coordinator.call("task", { tasks: [{ agent: "advisor", task }] }));
});

test("spill aliases and overlaps cannot reread a gap, including after revival", t => {
  const s = session(project(t), "slow");
  assert.equal(s.call("read", { path: "local://3.log:1-100" }), undefined);
  const resumed = session(s.ctx.cwd, "slow", s.entries);
  for (const path of ["local://3.log", "local://3.log:raw", "local://03.log:1-9", "local://3.log:1-100:raw", "local://3.log:raw:99-101", "local://3.log:101-201", "local://3.log:13+5"]) {
    blocked(resumed.call("read", { path }));
  }
  for (const gap of ["101-110", "211-212"]) assert.equal(resumed.call("read", { path: `local://3.log:${gap}` }), undefined);
  blocked(resumed.call("read", { path: "local://3.log:500-510" }));
  assert.equal(resumed.call("read", { path: "local://4.log:1-10" }), undefined);
});

test("advisor reserves 25 requests across retries, model switch and revival, with no tool or request 26", t => {
  const root = project(t);
  const s = session(root, "advisor");
  for (let i = 1; i <= 22; i++) {
    s.fire("context", { messages: [] });
    s.fire("before_provider_request");
  }
  s.ctx.model = { id: "fallback" };
  s.fire("before_provider_request");
  const resumed = session(root, "advisor", s.entries);
  resumed.fire("context", { messages: [] });
  resumed.fire("before_provider_request");
  assert.equal(resumed.call("mcp__avanza_review_avanza_status"), undefined);
  const last = resumed.fire("context", { messages: [] });
  assert.match(last.messages.at(-1).content, /25\/25.*BLOCKED/);
  resumed.fire("before_provider_request");
  assert.ok(!resumed.ctx.aborted);
  assert.equal(resumed.call("yield", { result: "BLOCKED" }), undefined);
  blocked(resumed.call("read", { path: "README.md" }));
  assert.ok(resumed.ctx.aborted);
  for (const event of ["context", "before_provider_request"]) {
    const next = session(root, "advisor", s.entries);
    next.fire(event, { messages: [] });
    assert.ok(next.ctx.aborted);
    assert.match(next.notices.at(-1), /BLOCKED/);
  }
  const other = session(root, "slow");
  for (let i = 0; i < 30; i++) other.fire("context", { messages: [] });
  assert.ok(!other.ctx.aborted);
  assert.equal(session(root, "advisor").call("read", { path: "README.md" }), undefined);
});

test("explicit coordinator guard survives restart, retains cleanup, and denies shell and delegation escapes", t => {
  const root = project(t);
  const s = session(root);
  s.mode("on");
  const active = session(root, undefined, s.entries);
  active.mode("status");
  assert.match(active.notices.at(-1), /ON/);
  for (const command of ["mcp-avanza_review --help", "mcp-avanza_cli avanza --help", `mcp-avanza_cli avanza live_session_revoke -j '{"tenant_session_id":"demo","account_id":"test"}'`, "uv run python avanza_cli.py review --input output/day/report.json --output-dir output/day/new", "python avanza_cli.py review --input output/day/report.json --stats-db output/usage.db --usage-only"]) {
    assert.equal(active.call("bash", { command }), undefined, command);
    for (const suffix of ["; cat source.py", "\ncat source.py", "|tee x", " $(cat source.py)", " @source.py", " >README.md"]) blocked(active.call("bash", { command: command + suffix }));
  }
  for (const command of ["mcp-avanza_cli avanza status -j 'not-json'", "python avanza_cli.py review --input output/link/large.json", "python avanza_cli.py review --input output/day/report.json --output-dir output/day", "uv run python avanza_cli.py review --input output/../secret.json", "mcp-avanza_cli avanza status -j \"$(cat source.py)\""]) blocked(active.call("bash", { command }));
  assert.equal(active.call("mcp__avanza_cli_avanza_live_session_revoke"), undefined);
  assert.equal(active.call("task", { tasks: [{ agent: "slow", name: "Anyone" }, { agent: "avanza-support" }] }), undefined);
  for (const task of [{}, { name: "advisor" }, { agent: "scout" }, { agent: "advisor", model: "other" }, { agent: "slow", tools: ["eval"] }]) blocked(active.call("task", { tasks: [task] }));
  for (const path of ["INSTRUCTIONS/MANDATES.md", "agent://A/model", "output/day/report.json", "output/link/new.json", "output/day/handoff-bad.json"]) blocked(active.call("write", { path, content: "{}" }));
  assert.equal(active.call("write", { path: "agent://Worker", content: "Clarify" }), undefined);
  const fresh = { path: "output/day/new.json", content: "{}" };
  assert.equal(active.call("write", fresh), undefined);
  blocked(active.call("write", fresh));
  blocked(active.call("read", { path: "source.py" }));
  active.mode("off");
  assert.equal(active.call("read", { path: "source.py" }), undefined);
});

test("a validated action prompts one explicit advisor task, not a reviewer on ordinary work", t => {
  const root = project(t);
  const coordinator = session(root);
  coordinator.call("mcp__avanza_review_avanza_status", { review_startup: true });
  blocked(coordinator.call("read", { path: "source.py" }));
  const check = "mcp__avanza_cli_avanza_validate_review_packet";
  const bytes = JSON.stringify({ packet: { action_review: { request: "synthetic" } } });
  const sha256 = createHash("sha256").update(bytes).digest("hex");
  const file = `output/day/handoff-${sha256}.json`;
  writeFileSync(join(root, file), bytes, { mode: 0o600 });
  const task = { agent: "advisor", task: `Check ${file} (SHA-256 ${sha256}).` };
  const result = {
    review_purpose: "action", local_rechecked: true, native_rechecked_at: "2026-03-10T20:30:01Z",
    ready_for_review: true, review_accepted: false, advisor_task: task, validation_arguments: { handoff: { file, sha256 } },
  };
  const reply = (patch, input = { action_review: {} }) => coordinator.fire("tool_result", {
    toolName: check, input, details: { structuredContent: { ok: true, result: { ...result, ...patch } } },
  });
  const stop = () => coordinator.fire("session_stop", { stop_hook_active: false });
  reply({}, { handoff: { file, sha256 } });
  reply({ ready_for_review: false });
  reply({ native_rechecked_at: undefined });
  reply({ local_rechecked: false });
  coordinator.fire("tool_result", { toolName: "read", input: {}, content: [{ type: "text", text: JSON.stringify(result) }] });
  assert.equal(stop(), undefined);
  assert.match(reply({}).additionalContext, /advisor_task/);
  assert.equal(stop().continue, true);
  assert.equal(stop(), undefined);
  reply({});
  const dispatch = { tasks: [task] };
  assert.equal(coordinator.call("task", dispatch), undefined);
  coordinator.fire("tool_result", { toolName: "task", input: dispatch, isError: false });
  assert.equal(stop(), undefined);
  const reviewer = session(root, "advisor");
  reviewer.fire("before_agent_start", { prompt: task.task });
  assert.equal(reviewer.call("mcp__avanza_review_avanza_validate_review_packet", result.validation_arguments), undefined);
  blocked(reviewer.call("mcp__avanza_review_avanza_validate_review_packet", { action_review: {} }));
  assert.equal(reviewer.fire("session_stop", {}), undefined);
});

test("mounted operational dispatch works with passive review off and respects cancellation", t => {
  const coordinator = session(project(t));
  const command = `mcp-avanza_cli avanza validate_review_packet -j '{"action_review":{}}'`;
  assert.equal(coordinator.call("bash", { command }), undefined);
  blocked(coordinator.call("bash", { command: command + "; echo extra" }));
  const sha256 = "a".repeat(64);
  const payload = { ok: true, result: {
    review_purpose: "action", local_rechecked: true, native_rechecked_at: "2026-03-10T20:30:01Z",
    ready_for_review: true, review_accepted: false, advisor_task: { agent: "advisor" },
    validation_arguments: { handoff: { file: `output/day/handoff-${sha256}.json`, sha256 } },
  } };
  const event = { toolName: "bash", input: { command }, content: [{ type: "text", text: JSON.stringify(payload) }] };
  assert.equal(coordinator.fire("tool_result", { ...event, isError: true }), undefined);
  assert.match(coordinator.fire("tool_result", event).additionalContext, /advisor_task/);
  assert.equal(coordinator.fire("session_stop", { signal: AbortSignal.abort() }), undefined);
  assert.equal(coordinator.fire("session_stop", {}), undefined);
});

test("installed OMP discovers the project extension without a prompt, provider, user profile or MCP", t => {
  const cwd = project(t);
  const mod = fileURLToPath(new URL("../.omp/extensions/avanza-review.js", import.meta.url));
  copyFileSync(mod, join(cwd, ".omp/extensions/avanza-review.js"));
  // OMP skips project discovery when the working directory is the home directory.
  const home = join(cwd, "isolated-home");
  const dir = join(home, ".omp/agent");
  mkdirSync(dir, { recursive: true });
  // RPC needs a selected model even for discovery. Use an inert, keyless local catalog;
  // no provider exists at this address and the only frame is a command-list request.
  writeFileSync(join(dir, "models.yml"), JSON.stringify({
    providers: { fixture: { baseUrl: "http://127.0.0.1:1/v1", auth: "none", api: "openai-completions",
      models: [{ id: "discovery", name: "Offline discovery" }] } },
  }));
  const result = spawnSync("omp", ["--mode", "rpc", "--model=fixture/discovery", "--no-ui", "--no-session", "--offline", "--no-skills", "--no-rules", "--only-mcp=none-for-test"], {
    cwd, env: { PATH: process.env.PATH, HOME: home, PI_CODING_AGENT_DIR: dir, TMPDIR: cwd },
    input: '{"id":"probe","type":"get_available_commands"}\n', encoding: "utf8", timeout: 10000,
  });
  if (result.error?.code === "ENOENT") return t.skip("OMP not installed");
  assert.equal(result.status, 0, String(result.error ?? result.stderr));
  const frames = result.stdout.trim().split("\n").map(line => JSON.parse(line));
  assert.deepEqual(frames.filter(frame => frame.type === "extension_error"), []);
  const command = frames.find(frame => frame.id === "probe")?.data.commands.find(command => command.name === "avanza-review");
  assert.equal(command?.source, "extension", JSON.stringify(command) ?? result.stderr);
});
