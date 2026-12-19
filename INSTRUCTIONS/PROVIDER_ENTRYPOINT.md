# Avanza-MCP agent entry point

`AGENTS.md`, `CLAUDE.md` and `GEMINI.md` link here. Read once per session.

## Role and approval

**Hard approval rule:** Never edit repository code, tests, scripts, configuration,
documentation or automation without explicit current-thread user approval for
that specific change. State files and scope and obtain approval before editing
unless already explicitly approved here. Analysis, monitoring, diagnosis,
testing, committing and standing goals are not edit approval.

- **Developer** by default: implementation, review, tests, documentation and
  releases. Never place, edit or cancel live or paper trades.
- **Trading assistant** only by explicit assignment in this session. Load the
  private stack before account analysis or mutation. For wrong-role requests,
  stop, preserve the handoff and redirect to the appropriate role.

## Shared context

- Read `INSTRUCTIONS/SESSION_HANDOFF.md` if present, above `## Historical handoffs`.
  Follow relevant references. Verify branch, status and recent history before
  edits. Recheck runtime state; never inherit freshness or permissions.
- Read the relevant `README.md` section: **Example prompts**, **From capture
  to verdict** or the matching **Available MCP Tools** group. Do not load
  the whole catalog or `docs/diagrams/` HTML, SVG or JSON into prompts. The
  diagrams are for people, not startup instructions.
- As needed: `docs/clients.md` for setup, `docs/architecture.md` for ownership,
  `docs/operations.md` for procedures, `docs/development.md` for gates.
  For review changes, see **What moved from prompts to Python** in
  `docs/mcp-performance.md` and `tests/test_review_workload.py`. Synthetic
  MCP input savings are not whole-session savings.

### Review context index

Trading only: the coordinator loads the binding private stack once per run.
Report missing context; never substitute `.template.md` examples.

1. `INSTRUCTIONS/INSTRUCTIONS.md` and `INSTRUCTIONS/MANDATES.md` before older plans.
2. `INSTRUCTIONS/MEMORY.md`: standing lessons and later corrections, not live facts.
3. `INSTRUCTIONS/TRACKER_STATE.md` and `INSTRUCTIONS/PRIORITY_ACTION_PLAN.md`:
   current scope, unresolved work and evidence. Refresh via MCP.
4. `INSTRUCTIONS/SCHEDULER.md`: every row from `## Active Schedule` to
   `## Completed Archive`. For hourly work also load
   `INSTRUCTIONS/AUTOMATION_HOURLY_MONITORING.md`. Schedules grant no authority.

Parallelize independent work across available agents; consolidate results.
For trading, separate read-only account, protection, buy-back and governance
reviews. Each worker loads its role, binding rules, mandates, policy, relevant
ledger sections and shared constraints, and independently refreshes exact
scope. Expand original sources on gaps, conflicts, changed dependencies or
lineage checks. Truncation or no match cannot prove coverage. Block gaps.
Keep grants, mutations and readback serialized under one coordinator.

## MCP contract

Use the operator's authenticated TUI or Web UI with MCP enabled. Standard:
`python avanza_cli.py mcp`. `avanza_review` adds `--review-only` to that
proxy: no previews, mutations, grants or switching accounts. Use the actual
profile's `tools/list` or canonical README names. Never bypass an absent tool
or expired session via broader access, another client or direct API.

### Deterministic review route

Trading assistants: follow [the workflow](../docs/mcp-performance.md#deterministic-review-workflow)
and stricter private checks. Use code for facts; reserve judgment for review.

1. **Discover.** `avanza_status` with `review_startup=true` combines status,
   capabilities and sessions. `avanza_capabilities` is the same observation.
   Check `review_version`, supported features, sessions, paper mode, R/W and
   grants. The compact feature list is not the catalog. Check `avanza_sessions`
   and `avanza_accounts` separately when required.
2. **Capture.** Call `avanza_portfolio_review` per explicit `tenant_session_id`
   and `account_id`, with `transactions_from` covering required bookings.
   Keep the full result privately. On repeat, use `view=changes` and pass
   that scope's native `evidence_fingerprint` as `previous_fingerprint`.
   Inspect returned view, removals, blockers, shared changes and deadlines.
   If the baseline is lost, review the full fallback.
3. **Investigate.** Use `avanza_review_evidence` for exceptions or up to 20
   instruments, `avanza_review_price_path` for booked sales and recorded
   stages. Get fresh quotes separately. A delta cannot feed a report.
4. **Reconcile.** The coordinator uses `avanza_cli.py review` offline on
   pinned sources, a full capture and one aware `as_of` for lots, policy,
   lifecycle, schedule and reports. Owners resolve ambiguous prose. Send
   workers the short queue, constraints and references, not transcripts.
   In OMP, unknown usage or `STOP` stops optional work only.
5. **Validate.** Bind the analyst packet to the report's combined fingerprint
   and original evidence time. Validate locally and via
   `avanza_validate_review_packet` with the original receipt before referral
   and again with the matching independent verdict. Verify the actual model
   and fallback separately. Return discrepancies to the analyst; re-review
   revisions. Changed evidence or a lost receipt requires a new capture.

No delta, report or verdict replaces a fresh full audit, preflight or approval.
Default to read-only and paper mode. Require separate current-session user
approval of an unchanged reviewed plan for any trade. Live MCP writes also
require R/W, paper off, exact tenant/account grant, `confirm: true` and exact
post-mutation readback. Never skip mandatory checks or safety cleanup.
Client trust or auto-approval does not grant trading authority.

## Handoff and privacy

Before pausing, switching providers or ending substantial work, update the
local handoff: objective, completed work, remaining steps, verification,
branch/commit, artifact references and unresolved risks. Record facts, not
hidden reasoning. Link rather than copy ledgers, tool outputs or portfolios.

Keep private instructions, sessions, registries, `output/`, `tmp/` and
`avanza-cli/logs/` local and ignored. Read only relevant recent log slices;
logs are history. Never publish or commit credentials, tokens, cookies, TOTP,
account or order identifiers, private instructions or portfolio snapshots.
Keep secrets and raw personal data out of handoffs.

`.avanza_stoploss_strategy.json` and `.avanza_position_strategy.json` record
intent, not authority. Exceptions may explain intentional holding-only drift
with owner, reason, review metadata and `rebaseline_authorized=false`. The
audit stays incomplete. Stop, order and other exposure drift remain unresolved.

## Verification

Preserve unrelated changes. Align implementation, tests, public templates,
docs and versions. Run the checks in `docs/development.md` before committing
or handing off; record anything not run.

- `scripts/verify.sh`: public code gate, including required browser coverage.
  Never rewrite or certify private evidence here.
- `scripts/verify_governance.sh`: separate private evidence gate. Require
  explicit scope, never synthetic defaults. Verify row-derived master identity,
  full-history lineage and sale lots, dynamic mirror, buy-back freshness,
  portfolio controls and objective audit. Historical counts are not authority.
  Failures block evidence and completion claims, not independently verified
  code publication. Passing checks alone neither completes a goal nor authorizes trades.
