# Development Workflow

Every meaningful change should be versioned in git and pass tests before it is committed.

## Setup

```bash
uv sync --extra dev
```

If `uv` is missing:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

## Test

```bash
uv run scripts/verify.sh
```

### Browser Verification

The browser suite uses one session-scoped Playwright Chromium process with
isolated per-test contexts and offline/synthetic data. Browser cases run last
so the synchronous Playwright driver's event loop cannot interfere with
independent asyncio/Textual tests. Install its executable
with `uv run playwright install chromium`; Linux CI also installs the required
system dependencies. The selected executable and prerequisite check must match.

`pytest --browser-tests=auto` is the normal exploratory mode. Known restricted
Codex macOS execution blocks startup before Playwright is started, and browser
tests are visibly skipped. `--browser-tests=off` explicitly disables only
browser-dependent tests; ordinary API/static tests still run. Neither mode can
claim complete browser verification when coverage was skipped.

The mandatory `scripts/verify.sh` gate and CI use
`pytest --browser-tests=required`. A missing dependency/executable, restricted
environment, startup failure, or skipped browser coverage prevents success.
Run this gate from an ordinary permitted terminal, or an explicitly approved
external tool execution. Do not clear the sandbox marker inside a restricted
command, blindly retry browser launches, or use Chrome's `--no-sandbox` as a
workaround: it does not remove the enclosing macOS restriction. Changing macOS
entitlements, SIP, privacy permissions, or normal Chrome profiles is unnecessary.

Inert launch-policy regression tests may run inside the restricted environment:

```bash
uv run pytest --browser-tests=off tests/test_browser_runtime.py tests/test_browser_policy.py
```

The release gate compiles the code and runs deterministic public/synthetic
tests, including required browser coverage. It does not read or regenerate
private ledgers or treat their expiry as a code-release failure. Git hooks and
CI use this same gate; missing required browser coverage still fails.

### Private Governance Verification

Time-sensitive account evidence is a separate mandatory trading-review gate:

```bash
uv run --extra dev scripts/verify_governance.sh
```

Before using this gate, configure `.avanza_governance_scope.json` from the
public `governance-scope.example.json` structure, or supply an explicit
`AVANZA_GOVERNANCE_SCOPE_FILE` path. The checked-in example contains synthetic
accounts only; it is never a production fallback. Keep the real file local,
ignored and owner-readable only. Missing, malformed or ambiguous configured
scope fails closed. Public tests explicitly use the synthetic example rather
than inheriting workstation account configuration.
Governance validators pin configuration when they initialize. Start a new
process after changing account scope or historical expectations; in-process
refresh is rejected so constants cannot mix old and new configuration.

This private gate retains account identity, provenance, freshness and
objective-completion validation. Expired decisions remain expired and missing
evidence remains missing. A passing code gate does not certify account state,
complete a trading objective, or authorize any live or paper action. The
verification pipeline is read-only. It pins the release selected by
`output/five-role-publication/current` once; `--publication-root` and
`--expected-current-release-id` allow an explicit trusted selection. Use
`--require-complete` to gate on the streak, transaction evidence and objective
as well. Structural validation is not completion.

Regeneration is a separate **writing** operation. Only after explicit
approval to replace derived artifacts, run `scripts/regenerate_governance.sh`
with the same root and expected release ID. It neither refreshes broker state
nor selects a new production release. Never run it to make a stale claim pass.

The private governance verification includes checks for the dynamic
instrument/account-position strategy identity contract, the buy-back
freshness/authority contract,
and the authoritative factor/order/displacement/risk overlays. The fixed
August 6 buy-back ledger is validated only as a historical snapshot. Current
coverage comes from the pinned release's dynamic role, not the newest loose
`PORTFOLIO_BUYBACK_LIVE_COVERAGE` filename. The validator derives every
summary count from exact tenant/account/orderbook rows, requires percentage-only
presentation, rejects copied vectors across different instruments, and keeps
unsupported stages at `PERCENTAGE_NOT_SET`. Both exact account snapshots must
be verified and live authorization must be off. The gate also checks
that the objective-level audit remains explicitly open while live refresh,
event windows, and forward KPI evidence remain incomplete. The forward KPI
audit preserves all 12 scorecard definitions but records zero completed
forward measures until aligned account/benchmark observations and the frozen
starting-holdings replay are available. Each strategy-master
account row must also carry exact tenant/account/orderbook scope. Each current
buy-back row must include an explicit coverage state, low-exposure decision,
protection classification, coverage reason, and exact next gate. The clean-sheet, factor,
pending-order, displacement, risk, and live-reconciliation overlays must carry
the same exact scope and fail-closed authority metadata. Transaction coverage is
also checked independently: historical summary rows must reconcile to both
exact accounts, manual exits must remain attributable, and missing raw or recent
transaction evidence must keep same-day BUY attribution explicitly open.
Those portfolio overlays are stamped with `STAMPED_ANALYSIS_SNAPSHOT`,
`live_state_current=false`, `live_refresh_verified=false`, and
`requires_new_scoped_live_refresh_before_action=true`; these fields are
validated both directly and through the completion audit.
The scheduler ledger is also parsed independently: declared counts must match
parsed rows, every non-terminal row needs its last and next check, and terminal
rows left in the active section remain an explicit archive-gap blocker. Current
objective review scans the actual non-terminal queue; the older canonical
snapshot count is not a current queue target.
Catalyst evidence is also checked independently: every sourced upcoming row
must retain a defined status, unverified dates must remain
`WAITING_OFFICIAL_DATE`, and due issuer rows must remain release/reversal gated.
Completion-audit enrichment is deterministic and idempotent so repeated
verification cannot duplicate requirement evidence clauses.
When live position audits retain intentional holding-only drift, the
completion-audit link also requires owner, reason, review timing,
`allowed_mismatches=[holding]`, and `rebaseline_authorized=false` metadata for
every acknowledged exception; zero unresolved mismatches alone is insufficient.
When linked coverage requires a new scoped refresh, the completion audit must
also mark the previous broker checkpoint as historical and set an explicit
refresh-before-action state.
The completion audit preserves the historical buy-back snapshot as such and
links the latest independently validated dynamic coverage separately. Fixed
44/18/26 candidate counts are never treated as current broker truth. Structural
strategy-master and portfolio-control links are not a substitute for current
scoped broker evidence.

The schema-2 full-governance gate uses one normalized graph and one fresh native
MCP source generation for all five roles: canonical schema 3, remediation
schema 6, dynamic schema 10, path schema 2, and mirror schema 3. The build CLI
publishes prebuilt graph and role inputs; it does not construct the normalized
graph.

Before building a successor graph, derive the current active BUY source set
from fresh exact-account native stop/order readback for both tenants, keyed by
tenant, account, orderbook, source ID, and Antal. Reconcile every prior active
source against that set. An old-to-replacement stop receipt must record exact
tenant, account, orderbook, old and new source IDs, and quantity. It preserves
sale-lot allocation and lineage for recovery rows, while independent target
build remains separate. A retired ID cannot remain current merely because its
historical row is still present. A BUY fill requires its durable
raw broker transaction ID and exact parent-to-transaction and sale-lot links.
For a fully filled parent, move its quantity from active unfilled coverage to
the qualifying fill once. A partial remainder requires separate current native
evidence and cannot be silently discarded. A source may never count the same
quantity as both active and filled, and an unfilled order
earns no executed recovery or economic-restoration credit. Keep independent
target-build BUYs in a separate current-source array. They count toward factor,
capacity, and duplicate risk, but have no sold-lot allocation or recovery
credit. Derive their IDs and quantities from the same current native source
generation; do not reuse a frozen historical inventory count.
Source-transition receipts are local authenticated MCP evidence, not
broker-signed attestations or trade authority. The normalized preimage records
sorted replacement and durable-fill
events plus the current native active BUY set under `source_transition_evidence`
schema 1 as `replacement_events`, `durable_fill_events`, and
`native_active_buy_sources`, with set digests;
`current_parity.source_transition` summarizes the same evidence. The independent
validator checks all three sets against pinned native receipts and the graph.
`current_parity.independent_target_build_sources` is a sorted array, with a
singleton alias only when exactly one source exists.

The canonical summary's `post_base_*` counters describe only the frozen
historical seed window. Canonical
and normalized graph preimage `summary.post_base_metrics_scope` mark that
boundary as `HISTORICAL_SEED_WINDOW_ONLY` and bind the exact seed source set.
Its source/fill counts and filled quantities exclude later observations.
Later durable BUY fills belong in current
source and sale-lot transition arrays; do not add them to historical seed
counters or infer current recovery from the seed-window totals.

Publish the prepared graph and role inputs atomically with:

```bash
python3 scripts/enrich_r17_economic_classification.py \
  --build-five-role-governance \
  --normalized-graph <normalized-graph-schema1.json> \
  --five-role-canonical-input <canonical-schema3.json> \
  --five-role-remediation-input <remediation-schema6.json> \
  --five-role-dynamic-input <dynamic-schema10.json> \
  --five-role-path-input <path-schema2.json> \
  --five-role-mirror-input <mirror-schema3.json> \
  --source-binding-manifest <native-source-bindings.json> \
  --publication-evidence <publication-evidence.json> \
  --publication-root <publication-root> \
  --expected-current-release-id <64-hex-or-ABSENT> \
  --evaluated-at <exact-graph-evaluated-at> \
  > <publisher-result.json>
```

The publisher validates the five semantic projections, exact dual-account
13-source native evidence, source freshness, authorization-off state, lot and
source parity, schema-2 path evidence, terminal withdrawals, and zero executed
or economic credit for unfilled recovery rows before a compare-and-swap of
`current`. `ABSENT` is valid only for the first publication. Source drift, a CAS
conflict, failed semantic validation, or ambiguous durability fails closed.

Read-only governance publication accepts either explicitly boolean paper-mode
value. The bundle safety state, initial and final capabilities, and snapshot
capabilities must agree; missing, null, string, numeric or contradictory mode
evidence fails closed. Raw source values and hashes are preserved. Both modes
still require exact revoked live authorization and false live-action flags.
Publication grants no paper or live execution authority and does not alter
execution readiness or mode gates; never enable live mode to publish a review.

Posted-sale schema 2 supports an opt-in `trade_timestamp_precision` of
`BROKER_DATE_ONLY` for fully unresolved durable SELLs. Keep `trade_timestamp`
as the raw broker date or its literal date-only midnight token; it is never
an execution instant. Bind matching precision and `date_only_evidence` in the
authenticated `NATIVE_POSTED_SALE` receipt, with `intraday=false` and
`cancelled=false`. The evidence contains exactly `schema_version: 1`,
`raw_date`, `reporting_timezone`, `timezone_basis` set to
`AUTHENTICATED_BROKER_REPORTING_TIMEZONE`, `day_start_inclusive`, and
`day_end_exclusive`. The reporting timezone needs source evidence, not an
inference from the instrument venue. Bounds must be the reporting day's actual
local midnights, including DST offsets, and the whole day must precede capture.
These bounds express uncertainty; native execution sequence numbers must not
be supplied for this branch. Existing exact-timestamp inputs remain unchanged.

Date-only lots retain the raw token, precision and evidence, with all sold
quantity unresolved and economically unrestored. Active reservation, recovery
fill, terminal closure and target-reduction credit remain zero. Normalization
proof must cover the whole uncertain day without an intraday change. An
active-to-fill transition cannot allocate to such a lot. The independent
validator enforces the same invariants after ingestion. Path rows must mirror
precision/evidence, remain `PATH_EVIDENCE_INCOMPLETE`, and leave any exact
exclusive start unset. `PATH_BOUNDARY` remains an unavailable evidence surface
requiring a real hash-bound attempt; neither a fabricated boundary nor a
complete-path label is accepted. This accounting support supplies no trade
authority or economic-restoration credit and does not retire absent BUY orders.

Absence does not resolve ambiguous same-account/instrument BUY executions.
Both publisher and independent validator inspect transaction, recent-fill and
order surfaces without matching quantities or requiring the missing source ID.
Provisional, partial, filled or uncertain execution rows block retirement until
a separately validated durable-fill/replacement transition resolves them;
partial execution evidence survives cancellation. Distinct active tail orders
remain separate inventory and are not themselves proof of execution.

Absent unfilled BUY reservations have a separate opt-in schema-1 receipt,
`PORTFOLIO_ABSENT_ACTIVE_BUY_RESERVATION_RETIREMENTS`, pinned in the source
manifest. Each `retirements` row contains a stable `event_id`, exact `source_id`,
tenant/account/orderbook, full `quantity_exact`, `cause: UNKNOWN`, immutable
`original_source`, all `original_allocations`, exact `lot_preimages`, and a
`native_bundle_binding` containing path and raw hash. The referenced bundle
must be the exact account bundle validated within the complete fresh paired
13-source generation, not an additional same-scope empty file. Unfiltered
snapshot, ongoing/raw/failed-order, recent-fill and transaction evidence must
contain no occurrence of that source ID and no malformed/truncated/error
evidence. Absence from the filtered ACTIVE set alone proves nothing.

The transition removes the entire source and its allocations atomically,
reduces each lot's active reservation and increases its unresolved remainder
by the same amount. Filled quantity, economic-unrestored quantity and all
other lot fields stay unchanged. An immutable lifecycle event retains the
receipt and exact lot postimages with `execution_state: UNKNOWN` and zero
execution/economic credit. The independent validator rechecks source bindings,
absence, scope, quantities, history and current lot projections. Partial or
duplicate retirement, still-present IDs, conflicting fill/replacement,
overlapping-lot retirement batches and mismatched replay fail closed. This
initial contract deliberately requires the saved postimages to remain current;
later changes to the same lots or a successor evidence generation need an
explicit reconciled successor transition, not silent renewal of old absence
evidence. The receipt neither infers cancellation, expiry or fill nor changes
any broker order.

An incomplete path lot may pass structural publication only through a schema-1
`fail_closed_evidence` envelope in `PATH_EVIDENCE_INCOMPLETE` or
`REPAIR_REQUIRED_MISSED_PATH`. Its immutable, hash-bound evidence attempts must
cover exactly every unavailable path surface; retain the exact tenant, account,
orderbook, sale-lot, and sale-transaction scope; and cite source-binding roles
that include the matching exact-account native source without a foreign-account
binding. Attempts are canonically ordered and their IDs are unique within and
across lots. The path completion-blocker list must equal the exact row-level
blocker union and remain present in the global completion blockers. The envelope
and any row aliases grant zero planning, accounting, executed-recovery, or
economic-restoration credit. A `COMPLETE` row cannot carry
`fail_closed_evidence`; `REPAIR_REQUIRED_MISSED_PATH` additionally requires an
exact recorded stage with `MISSED_UNSERVED_CROSSING`.

Before the pointer CAS, the publisher reads the staged immutable release and
runs the independent cross-role validator over the receipt, normalized graph,
all five roles, and their bound sources. Structural publication can therefore
preserve honest incomplete evidence, but it cannot turn that evidence into
completion: completion-audit verification with `--require-complete` still fails
while any fail-closed row or completion blocker remains.

Readers resolve `current` once and use only its immutable release directory.
Run `verify_buyback_ladder_artifact.py --publication-root <publication-root>`
and pass the same root to completion-audit enrichment and verification. Loose
latest-glob artifacts and schema-1 links remain diagnostic only. Goal
completion still fails while any current repair, path, parity, freshness, or
streak blocker remains.

After a successor release is staged and published, check the exact pointer and
receipt, then refresh the completion audit from that pinned release:

```bash
python3 scripts/verify_buyback_ladder_artifact.py \
  --publication-root <publication-root> \
  --expected-current-release-id <published-release-id> \
  --publication-result <publisher-result.json>
python3 scripts/enrich_goal_completion_transaction_gate.py \
  --publication-root <publication-root>
python3 scripts/verify_goal_completion_audit.py \
  --publication-root <publication-root>
```

Run the goal-audit verifier with `--require-complete` only to assess the full objective;
a valid accounting publication does not complete open protection, freshness,
economic-exposure, or eligible-review requirements. The independent artifact
validator rejects stale native source bindings, missing replacement/fill
transitions, active-versus-filled overlap, and target-build recovery credit.

### Current Objective Audit

For a separate decision-only inventory, `scripts.reconcile_review_inventory.reconcile`
accepts named native account captures, a dated strategy master and the pinned
path role. Use the original response scope, not the selected UI account.
Include every authorized review scope, even when flat or inaccessible. Retain
unkeyed lots as exceptions. The result distinguishes historical accounting
reservations from actual economic restoration and does not advance `current`.
Freeze the two registry inputs and record their hashes with the source IDs,
times and any gaps in trade history. A later review is not a replacement for
an immutable native release.


Build the objective audit from the immutable five-role release selected by
`--publication-root`. `current_native_review` schema 1 derives exact configured
account holdings, under-SEK-25,000 rows, stop and order counts, raw failed
rows, recent-fill protection, transaction chronology, and final authorization
state from that release's hash-bound native source generation. Each account's
facts and source-result bindings retain their own digests and timestamps. The
audit records `CURRENT` or `STALE` freshness; an old source does not become a
new broker observation when enrichment is rerun. Every row with a native
market value below 25,000 is screened, including the 20,000–25,000 borderline
band; positions without a usable SEK value are listed separately. The
native-only source sets `target_evidence_scope` to
`NATIVE_ACCOUNT_SOURCE_ONLY; APPROVED_TARGETS_NOT_IN_THIS_SOURCE`, and records
`TARGET_UNVERIFIED` and `UNKNOWN_TARGET_GAP` until approved target evidence is
bound. `TARGET_UNSET` is reserved for a full bound target review that confirms
no approved target exists. This native-only result does not erase an approved
target held in another authoritative source. A plan or active BUY has zero
executed recovery and economic-restoration credit until an exact fill is
attributed. Missing native
position, stop, or recent-fill audit fields stay unknown with blocker B15;
they are never read as zero.

`current_four_results` reports accounting integrity, decision freshness,
execution lifecycle, and economic exposure independently. Structural
accounting parity does not turn another result complete.

`current_review_sections` keeps venue/session, under-25 targets,
factor/capacity, rolling 20-session friction, scheduler/catalysts, and
performance outcomes separate from native account facts. Omitted sections are
`UNAVAILABLE` with an explicit reason. Optional review evidence must bind the
same immutable release, native generation, both exact account scopes, current
timestamp, source IDs, and a hash-bound section file. Valid provenance alone
keeps a supplied section `BLOCKED` pending its own semantic review; it cannot
declare the objective complete. Incorrect scope, stale evidence, missing files,
or mismatched hashes fail closed.
Missing independent reviews retain B13; a stale pinned native generation
retains B14 and needs a new paired capture rather than a timestamp refresh.

Older summary artifacts live under `historical_audit_context` for diagnosis.
The pinned schema-3 canonical/mirror link is checked as current evidence; its
legacy schema-1 row checker is marked diagnostic and must not manufacture a
current B9 count. A normal verifier pass establishes only that an incomplete
audit is structurally honest. `--require-complete` fails while any current
protection, planning, freshness, lifecycle, economic, scheduler, performance,
or eligible-review blocker remains. Audit artifacts grant no live or paper
broker authority.

For optional independently sourced review sections, supply a schema-1
`PORTFOLIO_CURRENT_REVIEW_EVIDENCE` manifest whose section files are schema-1
`PORTFOLIO_CURRENT_REVIEW_SECTION` artifacts. The manifest and each section
must bind the pinned release, native generation, and both exact account scopes;
each section also needs its own source IDs and evidence timestamp:

```bash
python3 scripts/enrich_goal_completion_transaction_gate.py \
  --publication-root <publication-root> \
  --current-review-evidence <review-manifest.json>
python3 scripts/verify_goal_completion_audit.py \
  --publication-root <publication-root>
```

Omit `--current-review-evidence` to record all six sections as `UNAVAILABLE`.
The verifier re-reads the same current pointer and native facts. Run it with
`--require-complete` only when testing the full objective; an honest incomplete
audit passes the normal structural check and fails that strict gate.

Governance-streak timing repairs are append-only `timing_annotations` bound to
the target review's index, ID, and canonical SHA-256 hash. They preserve
historical failed attempts and cannot alter eligibility or backfill a review.
Runtime changes under `avanza_mcp/` require restarting the active TUI or Web UI
before the MCP bridge serves the new behavior.

### Venue and post-fill registry contracts

The read-only `avanza_venue_state` tool reports calendar/session, broker
instrument status, halt evidence and source provenance as distinct
inputs. Its tests must show that a regular-session calendar match, public halt
feed silence, or quote activity cannot turn missing broker or halt evidence
into a tradable result. Missing, stale and contradictory inputs stay `UNKNOWN`.
The tool is evidence for a scoped decision, not a broker submission gate or
trading authorization by itself. Verify its discovery, exact
tenant/account/orderbook/side scope and `ready_for_regular_order=false` on
unknown evidence against the restarted TUI/Web bridge before relying on it.
The bridge fetches bounded official 2026 Nasdaq/NYSE calendar pages, both
Nasdaq Trader symbol directories, and the Nasdaq initiated-today halt RSS.
It validates the full scheduled calendar, exact unique listing identity,
source digests and freshness independently. The symbol-directory footer has
no proven timezone. Nasdaq RSS omits active halts begun on earlier days, so
even a fresh no-match is diagnostic only and supplies no complete negative
halt evidence. The pure assessor's injected complete-evidence test does not
prove that the running bridge can produce a ready result. Do not use a test
fixture, public RSS silence or scheduled session as a live-order certificate.
The bridge also does not infer BUY/SELL eligibility from search flags;
it supplies no positive side-eligibility proof. Exercise a cold-cache quote
whose payload lacks ticker and market: authenticated exact-book metadata must
resolve them or leave them unknown, and any orderbook mismatch must fail closed.
Do not label an unsupported market as an unsupported calendar year.

`avanza_position_strategy_register_batch` is dry-run by default. Keep the
following evidence paths distinct; they are not interchangeable ways to clear
a stale fingerprint:

- With a frozen campaign and no executions, only order exposure can change.
  BUY-only replay must explain the entire holding increase. Preserve the
  campaign, including its **absolute** floor, sale allowance and amount
  consumed; check active plus open SELLs against the remainder.
- The named frozen-campaign reconciliation replays from `baseline_at` even
  when the last plan update is newer. Test gross sale charges against split
  executions, rebuys and previously allocated sources. Both native stop
  sides must match durable records. Confirmation binds the review text,
  exact source evidence and campaign preimage, and never certifies protection.
- Without a frozen campaign, a calibrated plan with closed sale history can
  be refreshed after a complete mixed-inventory replay. This records the
  executions and current reviewed stops, not campaign sale or recovery credit.
- For an existing mixed pending decision, `reconcile_pending` deducts gross
  sales from the original target and adds provably later rebuys to core. Only
  actual active SELLs count as coverage; equality with the positive residual
  target can complete protection. An ambiguous same-day SELL/BUY sequence
  must not pass. `complete_pending` is the separate stop-only path: executions
  must remain unchanged.
- Anchored campaign initialization binds the original pending review, complete
  replay and surviving stop terms. It freezes the pre-sale holding and charges
  subsequent SELLs exactly once; a BUY never restores allowance. See
  [Registering a position campaign baseline](operations.md#registering-a-position-campaign-baseline).

The optional `campaign_transition` path is only for a durable exact-account
posted SELL source. The bridge independently scans
nontruncated same-account/book raw BUY+SELL history from the existing plan's
system `updated_at` anchor (or an earlier valid source snapshot), requiring
one later executed SELL with price and amount and no other intervening source.
The broker source ID, date and Antal must match the transition; date-only
same-day anchor ambiguity fails closed. Tests cover exact tenant and review
origin, chronology completeness and anchor, unique transition and source IDs,
unchanged prior campaign terms, pre/post fingerprint compare-and-swap,
holding-delta parity, post-write native chronology readback against the same
prior anchor, and append-only history across restart. A changed or unavailable
post-write chronology leaves the local write committed but the result unconfirmed;
resolve by readback before any retry. Reject
provisional intraday IDs, rejected/cancelled rows, intervening or offsetting
BUYs, multiple SELLs, wrong account/book/quantity, duplicate or omitted
sources, changed frozen floors or allowances, a claimed stop-parent cause other
than `UNKNOWN`, and stale post-fill state.
The complete raw collection is still checked before execution filtering. A
bookless cash withdrawal can be excluded only for the explicitly supported
`WITHDRAW` / `PARTIAL_REPURCHASE_DATA_CLEARING` source shape: exact account,
durable ID, valid date, explicitly non-intraday and non-cancelled, negative
finite monetary amount with currency, and absent instrument/execution fields.
Zero or malformed execution fields are not treated as absent. Unknown types,
other cash shapes, missing accounts and ambiguous bookless trades still fail
closed. The proof lists `excluded_cash_source_ids`; it does not discard those
rows from the raw chronology, turn them into trades, or alter account returns.
The same classifier applies to the mandatory post-write chronology readback;
new execution evidence or offsetting BUY/SELL rows still make that readback
unconfirmed.
Legacy campaigns without an approved baseline remain `BASELINE_UNSET`, and
`REPAIR_REQUIRED` still blocks governance completion. A confirmed transition
writes only local private metadata; verify broker state separately and never
count it as a sale lot, executed recovery, or placement authority.

Run focused checks after edits, then the mandatory full gate below:

```bash
uv run pytest -q tests/test_venue_state.py tests/test_cli.py \
  tests/test_position_strategy_registry.py tests/test_position_strategy_audit.py
git diff --check
uv run bash scripts/verify.sh
```

## Mandatory Quality Gates

When changing the OMP trading guard, also run
`node --test tests/avanza-review-guard.test.mjs` with Node 22.7+.
The isolated discovery check requires OMP on `PATH`; it does not contact a
provider, authenticate to a broker or read an operator profile.

Install local git hooks once per clone:

```bash
git config core.hooksPath .githooks
chmod +x .githooks/pre-commit .githooks/pre-push scripts/verify.sh
```

After this, both `git commit` and `git push` will fail unless `scripts/verify.sh` passes.
The hooks install/use declared test extras through `uv`; no hook bypass is
needed. Private `scripts/verify_governance.sh` failures remain trading-evidence
blockers and must not be described as a passed account audit.

## Versioning Discipline

Use small commits. A commit should describe one coherent change and include matching documentation or tests when behavior changes.

Every behavior-changing code commit must update `CHANGELOG.md` in the same
tracked change. Do not leave source or test changes only in the working tree;
after the quality gates pass, commit and push them unless the user explicitly
requests a local-only change.

### Change Approval

Agents must obtain explicit current-thread user approval before modifying
repository code, tests, scripts, configuration, documentation, or automation.
Analysis, monitoring, diagnosis, test execution, committing, and a standing
task objective do not grant edit approval. Before editing, state the intended
files and scope; do not infer approval from a prior task or from the fact that
the repository is already being reviewed.

Version source of truth is `pyproject.toml` (`project.version`). The runtime surfaces this version in CLI/TUI/MCP.

For each release:

1. Bump `project.version` in `pyproject.toml`.
2. Add a dated release section in `CHANGELOG.md`.
3. Run `uv run scripts/verify.sh`.
4. Commit with release-focused message and tag/push from git.

Before committing:

```bash
uv run scripts/verify.sh
git status --short
git diff --check
```

Do not commit `.env`, credentials, generated caches, or local virtual environments.

## Security Scanning

GitHub Actions run automatically on the repository:

- **CodeQL** (`.github/workflows/codeql.yml`) — static analysis of the
  Python backend and the JavaScript frontend with the security-extended
  query pack, on pushes/PRs to `main` and weekly.
- **Dependency vulnerability audit** (`.github/workflows/security-audit.yml`)
  — `pip-audit` over the exported uv lockfile plus `osv-scanner` over
  `uv.lock` directly, on dependency changes and daily (new advisories hit
  the daily run). OSV results land in the repository Security tab as SARIF.
- **Dependency review** (`.github/workflows/dependency-review.yml`) — PRs
  that introduce dependencies with known high-severity vulnerabilities fail
  and get an explanatory comment.
- **Dependabot** (`.github/dependabot.yml`) — weekly grouped update PRs for
  Python packages and the workflow actions themselves; security updates are
  enabled at the repository level.

Frontend third-party code is not package-managed: the two CDN files (Vue,
lightweight-charts) are version- and SRI-pinned in
`avanza_mcp/web/static/index.html`, with committed fallback copies under
`web/static/vendor/`. Bumping them means updating the URL, the integrity
hash, and the vendor copy together.
