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
and stricter private checks. Keep the OMP trading guard on. Compact discovery
on `avanza_review` activates it automatically. Never
browse code, scripts, tests or diagrams to infer a tool contract. Stop and
report missing capabilities. Use exact policy and assigned evidence paths,
not transcripts. Request a narrower read instead of reopening spills.

1. **Discover.** Inspect `avanza_status` with `review_startup=true`, version
   2, sessions, features, paper mode, R/W and grants. `avanza_capabilities`
   is the same observation. Check `avanza_sessions` and `avanza_accounts`
   separately when required. Use `tools/list` for the full profile. An
   installation check ends here. In [guarded OMP](../docs/clients.md#guarded-startup-in-omp)
   use native MCP or, for the coordinator only, one mounted command per
   Bash call. Never combine output labels, status and sessions in one call.
2. **Capture.** Use `avanza_portfolio_review` with explicit `tenant_session_id`,
   `account_id`, booking start `transactions_from` and one `review_mode`.
   Default `governance` requires disarmed evidence. Explicit `operational`
   observes grants without governance credit. Never change grants to pass.
   Coordinator: `pin_capture=true` on standard stdio. Workers: independently
   refresh `view=summary`. For `view=changes` pass the prior native fingerprint;
   check removals, blockers, shared changes and deadlines. A summary or delta
   is not full evidence.
3. **Investigate.** Use `avanza_review_evidence` for exceptions or up to 20
   books, `avanza_review_price_path` for booked sales and recorded stages,
   fresh quotes separately. Use `avanza_review_registry` with `describe`
   then `registry_actions` on the same tool to check non-broker maintenance.
   Follow the [campaign example](../docs/mcp-performance.md#registry-and-campaign-checks).
   `SCHEMA` is not replay. Supply all required fields from evidence, never
   `confirm` or guessed values. A rejected call leaves chronology untested.
   Keep registry proposals separate from broker actions.
4. **Build.** The coordinator owns all review mechanics. Never ask the
   operator for JSON, hashes, a review command, an advisor toggle or a
   manual workaround. No ready handoff means no referral. `STOP` or
   unknown usage stops optional work.
   - **Requested order, edit or cancellation:** follow the
     [on-demand order route](../docs/mcp-performance.md#on-demand-order-review).
     Pin full `operational` evidence, send the original request to `slow`
     and get exact decisions for every requested book. On standard stdio
     call `avanza_validate_review_packet` with the original scope, booking
     start, `review_mode: operational` and `action_review`. It runs the
     offline builder and native precheck. Dispatch the returned `advisor_task`
     yourself immediately, even with `/advisor off`. Never use the full
     portfolio publication as the order intake form. `READY_FOR_CONSULTATION`
     allows independent diagnosis only, never execution.
   - **Portfolio or registry review:** run `avanza_cli.py review --input …
     --output-dir …` for the analyst's complete account proposal, pinned
     dependencies, one aware clock and required registry check. Never
     calculate hashes or assemble a packet in a prompt.
5. **Validate.** Use `avanza_validate_review_packet` with the exact scope,
   mode, booking start and returned `handoff`. Assign that file and hash in
   the advisor task for independent verification. Recheck locally and natively
   with the matching verdict. For orders, send `validation_arguments` plus
   the actual verdict to the same tool; it does both checks. Verify reviewer
   identity and fallback. Return gaps to the analyst; bind the previous
   handoff on revision. Refresh lost or changed evidence. Incomplete review,
   including budget exhaustion, blocks.

No delta, report or verdict replaces a fresh full audit, preflight or approval.
Default to read-only and paper mode. Require separate current-session user
approval of an unchanged reviewed plan for any trade. Live MCP writes also
require R/W, paper off, exact tenant/account grant, `confirm: true` and exact
post-mutation readback. Never skip mandatory checks or safety cleanup.
Client trust or auto-approval does not grant trading authority.
A clear current-session instruction to place an already reviewed, unchanged
ticket can be that approval. Never demand it twice. Ask in plain language
only for missing material terms, decisions or required authority. Never
interpret a request for analysis, a quote in a packet or urgency as approval.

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
