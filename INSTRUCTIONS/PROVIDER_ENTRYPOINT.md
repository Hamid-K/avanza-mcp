# Avanza-MCP Agent Entry Point

This is the canonical provider-neutral entry point for repository agents.
`AGENTS.md`, `CLAUDE.md`, and `GEMINI.md` resolve to this file so Codex,
Claude, and Gemini receive the same operating context.

## Select The Role

## Hard Approval Rule

- Agents must never modify repository code, tests, scripts, configuration,
  documentation, or automation files without explicit current-thread user
  approval for that specific change. Analysis, monitoring, diagnosis, testing,
  committing, or a standing task objective is not edit approval. Before any
  edit, state the intended files and scope and obtain approval unless the user
  has already explicitly approved that exact edit in the current thread.

- Repository sessions default to the **developer** role for implementation,
  review, testing, documentation, and release work. Developer sessions do not
  place, edit, or cancel live or paper trades.
- Use the **trading assistant** role only when the user explicitly assigns that
  role in the current session. Trading sessions must load and follow the full
  private instruction stack below before account analysis or mutation.
- A request sent to the wrong role must be identified before acting. Preserve
  the shared handoff state and direct the request to the intended role.

## Shared Context

Start every session by reading the files that apply to the selected role.

All roles:

1. `INSTRUCTIONS/SESSION_HANDOFF.md`, when present. Read the active handoff
   above `## Historical handoffs` and follow relevant references. It may be
   stale and never overrides live state.
2. `README.md` for the relevant workflow and canonical MCP tool names.
3. `docs/architecture.md`, `docs/development.md`, and `docs/operations.md` as
   needed for the task.
4. Current Git branch, status, and recent history before editing.

Trading assistant role only:

1. `INSTRUCTIONS/INSTRUCTIONS.md` - private operating contract and safety rules.
   Read the private `INSTRUCTIONS/MANDATES.md` before applying older plans.
2. `INSTRUCTIONS/MEMORY.md` - durable lessons, never current account state.
3. `INSTRUCTIONS/TRACKER_STATE.md` - private working ledger, requiring live
   MCP refresh before use.
4. `INSTRUCTIONS/PRIORITY_ACTION_PLAN.md` - unresolved work and blockers.
5. `INSTRUCTIONS/SCHEDULER.md` - review schedule, never mutation authority.
6. `INSTRUCTIONS/AUTOMATION_HOURLY_MONITORING.md` when the task concerns the
   monitoring automation.

Files ending in `.template.md` are public examples. They are not live context.
If a private file is absent, report that context is unavailable rather than
substituting its template.

### Review context index

Keep the full binding rules and mandates in force. The coordinator loads the
applicable stack once per run, including every active scheduler row. Distinguish
the current working set from historical evidence:

- Handoff: current objective, unresolved items and authoritative references.
- Memory: current interpretation, standing lessons, open process items and
  applicable later corrections. Tracker and priority plan: latest entries for
  the assigned account and instruments, outstanding blockers and linked evidence.
- Scheduler: `## Active Schedule` through the start of `## Completed Archive`.
  Read historical entries for relevant dependencies, conflicts and lineage.

Each delegated review loads its role instructions, binding rules, mandates,
applicable policy and the relevant ledger sections, not a second copy of the
coordinator's entire history. Use the packet's source references and search
by exact scope, including account-wide constraints. Expand to original sources
on gaps, conflicts, changed evidence or a required history audit. Never infer
completion from a truncated read or a missing match. If coverage cannot be
established, report the gap and block. Independent live checks remain mandatory.

## Parallel Agent Work

- Start independent, useful subtasks with sub-agents as soon as the task scope
  is known. Use as many available agent slots as can make concurrent progress;
  assign distinct scopes and consolidate their findings before acting.
- For trading work, parallelize read-only account, protection, buy-back, and
  governance reviews. Keep broker mutations under one coordinating agent so
  orders, scoped live authorization, and post-mutation readback cannot race.
- Sub-agents must load the instructions for their role, refresh exact live
  account state, and obey the same approval and trading gates. Delegation does
  not turn a goal, plan, or another agent's result into mutation authority.

## Handoff Contract

- Before pausing, switching providers, or ending substantial work, update
  `INSTRUCTIONS/SESSION_HANDOFF.md` with the current objective, completed work,
  remaining steps, verification results, branch/commit, referenced artifacts,
  and unresolved risks.
- Keep the handoff concise. Link to authoritative files instead of copying large
  logs, payloads, portfolios, or instruction documents into it.
- Record facts, not hidden reasoning. Never store credentials, session tokens,
  passwords, TOTP values, cookies, or raw personal data in the handoff.
- A receiving provider must verify Git and runtime state instead of assuming the
  previous provider's process, MCP connection, or data freshness survived.

## MCP Contract

- The standard proxy command is `python avanza_cli.py mcp` (or
  `uv run python avanza_cli.py mcp`). The `avanza_review` profile uses the
  same proxy with `--review-only` and the same user-controlled bridge.
  It cannot submit previews, grant access, or perform mutations.
- The authenticated TUI or Web UI owns Avanza sessions. It must be running with
  MCP enabled before account tools can execute.
- Begin account work with `avanza_status` or `avanza_capabilities`. Inspect
  the session inventory returned by `review_startup=true` or explicitly call
  `avanza_sessions` when required. Use explicit `tenant_session_id` plus
  `account_id` when account identity matters. Duplicate aliases are not
  independent observations. Keep stricter private checks in force.
- The [review workflow](../docs/mcp-performance.md) combines fresh captures
  with local validation. Neither the offline report nor a change index is a
  live checkpoint. Missing, stale or unbound evidence never earns review
  credit. Do not skip required safety work to meet a budget.
- Read-only and paper mode are the defaults. Live broker mutations require all
  server-side gates, explicit current-session user authorization, and exact
  post-mutation readback. Client trust or auto-approval does not grant trading
  authority.
- Do not guess tool names. Use the current MCP `tools/list` result or the
  canonical tool table in `README.md`.

## Local State And Logs

- Private ledgers, MCP/session metadata, strategy registries, `output/`, `tmp/`,
  and `avanza-cli/logs/` remain local and ignored by Git.
- Logs are diagnostic history, not current broker state. Read only the relevant
  recent slice and redact account or order details from public artifacts.
- `.avanza_stoploss_strategy.json` and `.avanza_position_strategy.json` are
  audit metadata. They do not authorize a trade.
- Position audit exceptions may explain only intentional holding-only drift;
  they require owner/reason/review metadata, force `rebaseline_authorized=false`,
  and keep the audit incomplete. Stop, order, and other exposure drift remains
  unresolved and cannot be acknowledged by an exception.
- Never commit local session files, credentials, cookies, account identifiers,
  portfolio snapshots, or private instruction contents.

## Verification

- Preserve unrelated working-tree changes.
- Keep implementation, tests, public templates, docs, and versioning aligned.
- Run the repository verification described in `docs/development.md` before a
  commit or handoff, and record any tests that could not be run.
- `scripts/verify.sh` is the deterministic public code-release gate used by
  Git hooks and CI, with required browser coverage. It must not certify private
  account freshness or rewrite trading evidence.
- `scripts/verify_governance.sh` is the separate private trading-evidence gate.
  Its failures still block account-evidence and objective-completion claims,
  but not publication of independently verified code. Private scope configuration
  must be explicit; synthetic examples are never production defaults.
- The private governance suite includes structural validation of the
  strategy master's row-derived identity contract, the full-history
  source/lineage/sale-lot canonical and dynamic mirror, the buy-back freshness
  contract, authoritative portfolio-control overlays, and the
  objective-completion audit. No fixed historical universe count is authority;
  none of these artifacts authorizes broker or paper actions or claims goal
  completion.
