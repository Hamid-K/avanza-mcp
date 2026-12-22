# LLM Client Interoperability

Avanza-MCP uses one provider-neutral repository context and one local MCP
server command. Codex, Claude Code, and Gemini CLI can therefore work against
the same checkout, handoff, ledgers, logs, authenticated UI bridge, and MCP
tool catalog.

This does not transfer hidden model reasoning or chat history. Continuity is
provided by durable state: Git, the shared handoff, project documentation,
private instruction ledgers, runtime files, and logs.

## Shared Context Layout

The provider entry points are symbolic links to one canonical file:

```text
AGENTS.md  ----\
CLAUDE.md  -----+--> INSTRUCTIONS/PROVIDER_ENTRYPOINT.md
GEMINI.md  ----/
```

The canonical entry point tells every provider to read the same project
documentation and, when present, the ignored local handoff at
`INSTRUCTIONS/SESSION_HANDOFF.md`. Create the handoff from
`INSTRUCTIONS/SESSION_HANDOFF.template.md`.

Private trading instructions and ledgers remain ignored and local. The entry
point references them by their canonical paths rather than duplicating them
for each provider. Runtime logs and session files also remain in their existing
locations; provider-specific copies are not created.

### Agent startup

Open the checkout root so the client sees the shared entry point. Follow
[role and approval](../INSTRUCTIONS/PROVIDER_ENTRYPOINT.md#role-and-approval)
first. Start from the [prompt examples](../README.md#example-prompts) and
read only the [tool group](../README.md#available-mcp-tools) needed for the
task. The interactive [operating map](diagrams/avanza.html) and
[before/after comparison](diagrams/review-shift.html) are for people, not
startup context. Do not paste their source into an agent prompt.

For trading work, load the required private context, then follow the
[deterministic review route](../INSTRUCTIONS/PROVIDER_ENTRYPOINT.md#deterministic-review-route).
A published template does not update an existing private goal, saved prompt,
scheduled job or running session. Verify the actual tool profile and bridge
on each client. Do not assume it inherits OMP's model routing or permissions.

## Switching Clients

1. Before leaving a substantial session, update
   `INSTRUCTIONS/SESSION_HANDOFF.md` with completed work, current branch and
   commit, remaining actions, verification, and unresolved risks.
2. Stop the current client. Concurrent model sessions are not required and can
   create conflicting edits or stale account assumptions.
3. Start the next client in this repository. Its provider entry point resolves
   to the same canonical instructions.
4. Verify the handoff against current Git status and runtime state. For account
   work, start with `avanza_status` and `review_startup=true`. Recheck scope
   and refresh native evidence. Prior receipts and packet revisions are
   references, not proof of freshness or authorization.

## Common MCP Transport

Codex, Claude Code, and Gemini CLI all support local stdio MCP servers, so they
use the same command:

```bash
uv run --project /ABSOLUTE/PATH/TO/avanza-mcp \
  python /ABSOLUTE/PATH/TO/avanza-mcp/avanza_cli.py mcp
```

The proxy supports newline-delimited and legacy `Content-Length` stdio framing.
It negotiates the supported initialized MCP revisions and also implements the
stateless MCP discovery path. There is no provider-specific MCP implementation.

The authenticated TUI or Web UI must be running with MCP enabled. It owns the
Avanza sessions; the stdio process only forwards tool calls through the local,
token-protected bridge.

## Client Registration

Replace `/ABSOLUTE/PATH/TO/avanza-mcp` in these commands.

### OMP

Open OMP at the repository root with `uv` on `PATH`. `.omp/mcp.json` registers
`avanza_cli` and `avanza_review` (the same command with `--review-only`).
Both connect to the same operator-controlled UI; neither authenticates a
separate session. Only the operator should reload the UI when upgrading the
bridge. Check the actual mode and grants after a restart. In a fresh OMP
session, verify both profiles in `/mcp list`, all five review features and
`review_version: 2` in `avanza_status` with `review_startup=true`
before relying on the [review workflow](mcp-performance.md#deterministic-review-workflow).
A new proxy catalog alone does not upgrade the running bridge.

`.omp/config.yml` scopes `slow`, `advisor` and `avanza-support` to the review
profile and the executor to the standard profile. The read-only profile
can validate three registry operations but cannot confirm them, preview
orders, manage credentials, switch accounts or access login-wide raw orders.

The project extension activates the trading guard on compact status discovery
through `avanza_review`, on dispatch of a trading worker, or on an action
review request. It stays active across resume. `/avanza-review on` and
`/avanza-review status` are manual controls, not prerequisites for the owner. Use
`/avanza-review off` only outside trading work. If the command is missing,
stop and check project extension discovery; do not assume the guard loaded.
Other clients must follow the same rules but do not inherit OMP hooks.

- Trading workers cannot inspect repository source, scripts, tests or diagram
  exports. Read policy Markdown by exact path and supply exact `output/` JSON
  or Markdown paths **in each worker's task text**. Use field selectors such
  as `?q=.packet.decisions[0]`. For truncated output, read at most three
  non-overlapping `local://N.log:A-B` gaps of 100 lines each per spill.
  Request narrower evidence if coverage is still incomplete.
- Each new advisor task must name one hash-matching handoff file. Only the
  assigned handoff may be used for native validation. With the guard on,
  the coordinator can create new JSON inputs under existing `output/`
  directories, use native MCP or a single mounted command and run the offline
  review CLI. Shell pipelines, arbitrary code and changes to existing ledgers
  are not permitted. Report any required ledger updates for separate authorized
  handling. This is a tool policy, not an OS sandbox or trade permission.

For [on-demand orders](mcp-performance.md#on-demand-order-review) check
`action_review_supported: true` and the standard validator's `action_review`
property. The coordinator dispatches the returned task with `agent: "advisor"`.
If it stops before dispatch, the guard can remind it once for that pending
handoff. Normal reads, errors, cancelled tasks and verdict checks do not start
background reviews. The extension never turns on the watchdog or submits orders.

The project disables background advisors and progress-estimation requests.
`/advisor off` affects only the current session's automatic reviewer, not
explicit review tasks. An explicit financial review still requires an
independent verdict on the exact current packet. The extension limits each
advisor worker to 25 model requests across follow-ups, fallback and revival.
The last request is for the verdict, not more tools. Transport-internal retries
are not individually metered. Aborted or incomplete work is **BLOCKED**;
do not respawn to reset the limit. Required safety work must still finish.
Developer tasks and prompt changes require Astra 6.3. See `.omp/RULES.md`.
Keep local credentials, runtime data and personal overrides out of Git.

For the other clients below, append `--review-only` after `mcp` to register
the restricted profile instead of the standard catalog. Register it under a
distinct client name if both are needed. Do not let a restricted reviewer
fall back to the standard profile.

#### Guarded startup in OMP

Prefer native MCP calls on the assigned profile. Trading workers have no
shell. If the **coordinator** uses OMP's mounted commands, send each example
as its **own Bash tool call**. Start with compact status:

```bash
mcp-avanza_review avanza_status -j '{"review_startup":true}'
```

Check `review_version: 2`, the five review features, mode and grants. Then
request the session inventory separately:

```bash
mcp-avanza_review avanza_sessions
```

Use `avanza_accounts` for the intended tenant before a scoped review.
Do not repeat the same status on both profiles just to check the bridge.
For an installation check, compare the mounted catalogs with the
[profile table](../README.md#mcp-server-registration--run) and stop.
A missing tool in the mount and a missing feature in compact status are
different failures: refresh the client for the former; the operator may
need to reload the UI at a safe break for the latter.

If OMP says `BLOCKED: Use a single mounted MCP command`, nothing in that
call ran. Remove labels, `print`, newlines, shell chains, pipes and redirects.
Use the command alone, `--help` or one single-quoted `-j` JSON object.
Do not disable the guard. A CLI `missing required argument` error also
precedes the native check. For registry work, [describe the operation and
validate the proposal](mcp-performance.md#registry-and-campaign-checks)
rather than trying successive guesses on the standard profile.

### Codex

```bash
codex mcp add avanza-mcp -- \
  uv run --project /ABSOLUTE/PATH/TO/avanza-mcp \
  python /ABSOLUTE/PATH/TO/avanza-mcp/avanza_cli.py mcp
codex mcp get avanza-mcp
```

### Claude Code

```bash
claude mcp add --scope project avanza-mcp -- \
  uv run --project /ABSOLUTE/PATH/TO/avanza-mcp \
  python /ABSOLUTE/PATH/TO/avanza-mcp/avanza_cli.py mcp
claude mcp get avanza-mcp
```

### Gemini CLI

```bash
gemini mcp add --scope project --transport stdio avanza-mcp \
  uv run --project /ABSOLUTE/PATH/TO/avanza-mcp \
  python /ABSOLUTE/PATH/TO/avanza-mcp/avanza_cli.py mcp
gemini mcp list
```

Use project scope for reproducible per-checkout configuration. Use user scope
only when the same absolute checkout should be available from unrelated
directories.

## Compatibility And Safety

The stdio proxy currently supports:

- initialized MCP protocol versions `2024-11-05`, `2025-03-26`,
  `2025-06-18`, and `2025-11-25`;
- stateless discovery and per-request version metadata for `2026-07-28`;
- text tool results for all clients and structured results where the negotiated
  protocol supports them.

Client trust settings do not bypass Avanza-MCP safety. Read-only and paper mode
remain the defaults. Live broker mutations still require every server-side
gate, active-session authorization, explicit confirmation, and post-mutation
verification.

Clients that accept only remote streamable HTTP MCP cannot directly use this
local stdio command. Supporting those clients would require a separately
authenticated remote transport and is intentionally outside this local
interchangeability layer.
