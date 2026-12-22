# Changelog

## Unreleased

- In a trading session, ask for an order, change or cancellation in plain
  language. The coordinator prepares the private handoff and requests an
  independent review without turning on the background advisor. You do not
  need to prepare portfolio reports for an order. Audit blockers, exact
  authorization, preflight and readback still apply.

- Web: **Newest first** and **Auto-scroll** now control both the dashboard's
  MCP Live feed and the MCP tab's log. The browser remembers both settings.

- Review v2 separates operational observation from disarmed governance.
  Reviewers can check registry and campaign proposals without write access,
  request compact evidence and validate a generated, pinned handoff. No
  review or registry check grants trade authority.
- Project OMP trading roles now use scoped evidence instead of reading source.
  `/avanza-review on` protects the coordinator; the advisor has a 25-request
  cap. Incomplete reviews stay blocked. Reload the UI and start a fresh OMP
  session to activate the new workflow.
- Added [guarded startup examples](docs/clients.md#guarded-startup-in-omp)
  and a [read-only campaign check](docs/mcp-performance.md#registry-and-campaign-checks).
  The instructions distinguish a rejected command or missing field from a
  completed check against booked executions.

- Reorganized the [README](README.md) around safe setup, example prompts,
  two interactive workflow diagrams and a tool reference grouped by profile.
  The shared provider entry point, OMP roles and public startup templates
  now direct agents to scoped review tools and offline reports. Existing
  private prompts, active sessions and schedules are unchanged.
- Documented the [review milestones and benchmark](docs/mcp-performance.md#review-improvement-milestones).
  The synthetic two-screen workload used 86.38% fewer MCP input tokens,
  including discovery. This does not estimate whole-session billing.

- Added a fresh account review with change detection, daily price-path
  observations and packet validation. The offline `review` command checks
  pinned policies, history and lifecycle evidence, renders private reports
  and can summarize per-review OMP usage. None of these tools grants trade
  authority or publishes governance evidence.

- Added the read-only MCP review profile, fresh exposure exception index and
  scoped evidence fingerprints. Live snapshots can skip unneeded sections;
  instrument filters now cover quotes and paper records. Chart, transaction
  and recovery details are optional. OMP runs financial reviews explicitly
  rather than attaching background reviewers to each worker.

- Restored U.S. session checks against Nasdaq’s current holiday schedule and
  NYSE’s footnoted calendar. Calendar diagnostics now distinguish download
  failures from invalid schedules. An open exchange does not certify trading
  eligibility or halt clearance.

- U.S. venue checks can resolve missing tickers and exchanges from the
  matching Avanza order book. An unknown session is no longer reported as
  outside regular hours. Quotes and monetary stop checks can use an explicit
  order-book currency when guide evidence is missing. Account-side trading
  status and halt clearance still require independent evidence.

## 0.2.52 - 2026-12-16

- Campaign replay recognizes paired dividend withholding debits by posting
  date. Single-side date-only fills on the inventory checkpoint day require
  exact share parity. On later mixed date-only days, replay tests all sales
  before purchases and records this conservative assumption. Purchases never
  replenish sale allowance or establish recovery.

## 0.2.51 - 2026-12-16

- Campaign replay separates cash dividends from share executions. Fund orders
  retain the order-book currency when the amount has no unit. Cost reports
  ignore transactions outside the performance window.
- Same-day sale reviews show unbooked fills separately without recovery credit.
  A complete no-halt report no longer blocks an otherwise verified regular
  session. An incomplete RSS feed still cannot establish halt clearance.

## 0.2.50 - 2026-12-14

- Reviewed actions now check the same account through cleanup. Account order
  views separate unavailable data from an empty book and distinguish fund,
  paper and working regular orders. MCP mode is `paper_trading_enabled`;
  `paper_supported` describes capability.
- Cost reports retain distinct fills and flag unconverted amounts. Sale
  reviews keep unallocated purchases, outstanding quantities and actual
  restoration separate. Campaign audits now report breached floors even when
  no SELL remains.
- Private verification reads one pinned release without regenerating evidence.
  Regeneration is a separate explicit operation. A dated inventory can now
  distinguish absent, flat, unverified and historical exposures.

- Added registry-only reconciliation for frozen campaigns with mixed booked
  fills or active BUY stops. It preserves gross sale charges and the frozen
  floor, records exact native evidence, and leaves protection unresolved.
  Mixed chronology now recognizes booked SEK `WITHDRAW/RISK_COST` debits;
  provisional postings still block reconciliation.

- Block absent BUY reservation retirement on ambiguous same-account/instrument executions, including different-ID provisional and cancelled partial fills, without conflating active tail orders.

- Added evidence-bound retirement of completely absent BUY reservations back
  into unresolved lot quantities. Exact current native evidence, full-source
  allocation parity, immutable history and independent validation are required;
  disappearance never implies a fill or economic restoration, and no broker
  order is changed.

- Added authenticated date-only posted SELL accounting with preserved raw date,
  explicit reporting-day uncertainty and fully unresolved quantities. No
  execution sequence, active reservation, recovery fill or terminal credit can
  be inferred. Downstream validation preserves incomplete path boundaries;
  existing exact-time behavior and broker execution gates remain unchanged.

- Read-only five-role governance publication now accepts explicitly reported
  paper mode without requiring a switch to live mode. Publisher and independent
  validator reject missing, malformed or contradictory mode evidence and retain
  revoked live-authorization checks, source hashes and all execution gates.

- Fixed durable-sale campaign-transition validation being blocked by an
  unrelated, proven cash-only withdrawal without an orderbook. The narrow
  supported withdrawal source shape must retain exact account/date/durable-ID
  proof, a negative finite monetary amount and no instrument/execution fields.
  Unknown, malformed, provisional, cancelled or trade-like rows still fail
  closed. Excluded cash source IDs remain explicit in the proof; full raw
  chronology checks and post-write readback are unchanged. This repairs local
  metadata validation only and neither changes nor authorizes broker orders.

- Added read-only `avanza_venue_state` evidence for an exact U.S. account,
  instrument and side. Calendar, broker trading status, halt information and
  source provenance are reported separately; missing or contradictory inputs
  remain `UNKNOWN` and keep `ready_for_regular_order` false. Public halt
  feed silence or an active quote cannot certify tradability. The tool does
  not place or authorize an order and leaves all account and ticket gates in
  force. The bridge now fetches bounded official 2026 calendar pages, both
  Nasdaq Trader listing directories, and initiated-today halt RSS with
  source hashes and times. Exact unique listing identity is checked; RSS
  no-match remains incomplete for multi-day halts and cannot clear the halt
  gate. Broker account/side status remains independent and unproven. Cold-cache
  instrument identity now uses authenticated exact-book metadata; mismatched
  orderbook identity fails closed, and non-U.S. markets are distinguished from
  unsupported calendar years.

- Added an opt-in, append-only `campaign_transition` for exact post-fill
  position-strategy repair. A verified durable same-account SELL source and
  matching pre/post fingerprints preserve the previous plan, frozen campaign
  baseline, floor and cumulative allowance. Provisional or duplicate
  sale IDs, stale state and changed campaign terms fail closed. The bridge
  requires the prior exact tenant and system review anchor, complete raw
  same-account/book BUY+SELL chronology, and exactly one later durable
  executed SELL with source ID, date and Antal parity and nonzero price/amount
  evidence. Intervening
  BUYs, additional SELLs, rejected/cancelled rows, and same-day date-only
  ambiguity fail closed; current provisional sales cannot use the transition.
  A second exact broker chronology readback after the local write rejects a
  concurrent offsetting fill even when the net holding is unchanged; an
  unconfirmed committed write is reported explicitly for reconciliation.
  Legacy unapproved baselines remain `BASELINE_UNSET` and `REPAIR_REQUIRED` stays
  blocking. This updates private registry metadata only, not broker orders or
  economic exposure.

- Rebuilt the objective audit around the pinned five-role native generation
  and exact two-account evidence. It separates current native facts from
  optional provenance-bound review sections and older diagnostic artifacts;
  absent sections remain `UNAVAILABLE`, and a bound section stays `BLOCKED`
  until its semantics are reviewed. Native-only under-25,000 rows use
  `TARGET_UNVERIFIED` and an unknown exposure gap; only a full bound target
  review can establish `TARGET_UNSET`. Older approved targets are not revoked.
  Missing native audit fields remain unknown under B15 rather than zero.
  Legacy schema-1 B9 diagnostics
  cannot become current schema-3 blockers. The incomplete audit remains
  fail-closed, `--require-complete` still rejects open blockers, and audit
  evidence confers no broker authority.

- Reconciled current active BUY sources against exact dual-account native MCP
  evidence before five-role publication. Authenticated stop replacement
  receipts preserve old-to-new source transitions, including recovery
  lot lineage and separate target-build rows; durable BUY transaction
  receipts move filled quantities out of active unfilled reservations into
  exact fill attribution. Reject stale IDs,
  missing or duplicated transitions, and any active/filled double credit.
  Independent target-build BUYs remain capacity/risk inventory with zero
  sold-lot recovery or economic-restoration credit. Current source counts are
  derived from native readback rather than frozen historical totals; the
  publisher CLI and broker authorization contract are unchanged.
  Canonical `post_base_*` counters now carry an explicit bound historical
  seed-window scope. Historical counters retain their bound source set;
  later durable BUY fills remain in current source/lot transitions, outside
  those counters.

- Added schema-2 five-role governance publication from one normalized lifecycle
  graph and one exact dual-account native MCP source generation. Canonical,
  remediation, dynamic, path, and mirror roles now carry semantic projection
  hashes and publish through one immutable compare-and-swap release. The
  publisher and independent validators fail closed on mixed generations,
  source or pointer drift, incomplete path evidence, expired terminal credit,
  nonzero recovery credit for unfilled rows, or accounting/economic parity
  errors. Completion audits pin that same release; legacy schema-1 links are
  diagnostic only. This contract does not authorize or place broker orders.

- Added schema-1 `fail_closed_evidence` envelopes so incomplete path lots can
  be published structurally without receiving completion credit. Immutable,
  hash-bound attempts must cover exactly the unavailable surfaces, preserve
  exact tenant/account/orderbook/sale-lot/sale-transaction scope, cite the
  matching account-bound native source, remain canonically ordered, and use
  globally unique IDs. Path blockers must equal the exact row-level union, and
  planning, accounting, executed-recovery, and economic-restoration credit must
  all remain zero. `COMPLETE` rows reject these envelopes, while
  `REPAIR_REQUIRED_MISSED_PATH` requires an exact
  `MISSED_UNSERVED_CROSSING`. The publisher runs independent cross-role
  validation before the `current` pointer CAS, and `--require-complete` still
  fails while any fail-closed row or completion blocker remains.

- Added an optional schema-2 posted-sale delta overlay for full-governance
  builds while preserving the legacy Sep 2 producer and CLI. The overlay
  binds exact native sale, order, fill and terminal receipts to deterministic
  lots, validates corporate-action normalization and fill lifecycle, and
  publishes canonical and mirror outputs through one versioned atomic pointer.
  Publication receipts preserve and revalidate the complete manifest and
  immutable source bytes; malformed provenance, orphan receipts, stale
  captures, conflicting replay, and mismatched reconstruction fail closed.
  The local authenticated read-only MCP capture is the authority boundary;
  broker cryptographic attestation and signed broker provenance are unavailable.

- Pin avanza-api to the reviewed upstream order-entry route fix for regular
  order placement and cancellation. Add a regression test for both paths;
  live broker acceptance still requires native MCP dry-run and readback. This
  replaces the prior `avanza-api>=16.1,<17` range with upstream commit
  `16b6e260` (reporting version 16.2.0). That commit also adds insider
  transactions and changes the insights-report request/model; this repository
  does not currently call either collateral API.

- Resolved stock currency from authoritative market-guide `listing` metadata,
  including Euronext listings, and preserved `currency_source` plus
  `currency_verified` across caches and previews. Monetary stops now share one
  fail-closed guard across MCP, TUI, Web and console set/edit: unresolved or
  heuristic-only units render explicitly and cannot reach live submission.
  Metadata refresh timestamps advance only after a stale remote lookup attempt.
  Cold and stale enrichment now checks a complete authoritative market-guide
  record before search; failed enrichment retries after 60 seconds while
  successful verified metadata retains the 30-minute refresh interval.

- Made fee-estimate uncertainty machine-readable: results now report
  `exact=false`, their modeled basis and provenance, and callers can set
  `require_exact=true` to fail closed when no broker fee preview or venue
  tariff readback is available. Existing numeric estimate fields remain
  backward compatible.

- Corrected frozen-holdings attribution currency and inventory horizons:
  require explicit native units, dated historical FX and history through the
  current inventory date; suppress incomplete benchmark figures. Added mocked
  source, price, scope and reconciliation regression coverage and documented
  the unavailable native historical-FX feed and dividend-model limitation.
  Stop readbacks now expose native/unknown currency instead of assuming SEK.
  Preserved hash-bound cross-midnight failed reviews remain ineligible history.
  Goal audit links accept explicitly omitted cross-instrument share totals
  without manufacturing an economic aggregate or weakening completion gates.

- Added MCP position-protection contract
  `2026-09-12.position-protection-v2`: closed, timezone-aware and expiring
  no-stop decision evidence; dated sourced capability evidence for
  `NON_STOP_ELIGIBLE`; and exact calibrated SELL target/retained-core Antal.
  Runtime and artifact validators now reject legacy token-SELL false greens,
  target under/overcoverage, malformed or elapsed evidence, and fabricated
  protected/eligible results. Dry-run, confirmed local-registry persistence,
  restart readback, and capability discovery carry the new fields. Registry
  version remains `1`; legacy rows load but fail closed. This metadata neither
  creates broker coverage nor grants order authority, and requires an operator
  reload before the running bridge advertises the new revision.

- Adopted the strategy audit's agent-review policy and aligned rulebook,
  warmup and monitoring templates: separate accounting, freshness, execution
  and economic exposure; preserve absolute campaign floors; remove generic
  re-entry splits; distinguish independent pre-sale BUY risk and actual fills.
  Added `docs/strategy-governance.md` with an explicit machine-enforcement
  backlog. This documentation update does not implement those controls,
  migrate live registries, change trading authority, or place orders.

- Documented Avanza's 2026-09-08 U.S. extended-hours rollout as distinct
  pre-market, regular, and after-hours windows. Governance now records the
  rollover/cancellation, realtime-price, liquidity/spread, and stop-loss/LOC
  limitations, and fails closed on extended-hours mutations until MCP exposes
  an explicit session selector with preview and readback parity.

- Added an operator-run, preview-by-default reviewed-order manifest runner using
  the existing keychain-backed MCP bridge. It preserves canonical order/stop
  semantics, scoped authorization, exact state guards, durable no-retry
  submission journals, post-readback and authorization revocation. Colored
  terminal output separates executable actions from unresolved review rows;
  no server launch, extra login or automatic strategy decisions are added.
  Explicit reviewed local-registry repairs and post-order plans now preserve
  sequential account audits without masking unrelated drift. Recovery source
  parity, exact sale discounts, capital floors and immutable action journaling
  are checked before user-operated submissions.
  Full-universe decision accounting distinguishes prepared actions, justified
  no-action decisions and evidence blockers. Optional exact portfolio guards
  stop on unrelated holding/order changes or exceeded factor stress before
  submission; only verified scoped changes advance their in-memory state.
  Profit-harvest proposals can require an exact current position-profit floor;
  unresolved or insufficient profit blocks the proposal before submission.
  Quote age and execution expiry are checked at readback after slow MCP calls.

- Resolved the Starlette security alerts by requiring the patched 1.3.1 lock,
  refreshed supported FastAPI, Textual, HTTPX, pytest, and setuptools floors,
  and updated the GitHub Actions dependency set. The TUI now accepts both the
  legacy and current Textual empty-selection sentinels during upgrades.
- Replaced fixed strategy-universe completion checks with row-derived
  instrument and exact account-position identity contracts, including digest
  parity across strategy, objective, factor, portfolio-control, and transaction
  evidence.
- Added an ignored full-history canonical and dynamic governance mirror that
  preserve every source identity, effective lineage, immutable sale lot,
  recovery allocation, terminal closure, official-close state, and current raw
  boundary. Completion now fails closed on omissions, duplicated or mutated
  sources, allocation drift, stale terminal evidence, or unresolved repairs.
- Bound dynamic-governance mirror discovery to the selected canonical payload
  hash, choosing the newest matching mirror and failing closed when none match.
  R17 path-link validation now preserves mixed per-row source timestamps, with
  the artifact timestamp retained as the fallback.
- Tightened sold-slice recovery attribution so strategy metadata dates cannot
  credit an unrelated older sale, and added exact post-split corporate-action
  quantity normalization without changing immutable broker history.
- Added append-only, canonical-hash-bound timing annotations for preserving
  specific historical failed streak attempts without rewriting review records
  or manufacturing eligibility. All R390 controls remain review-only and grant
  no broker or paper mutation authority.

## 0.2.49 - 2026-11-24

- Keep private governance account identities and historical expectations in
  ignored local configuration; public fixtures and examples use synthetic
  accounts. Missing or invalid configured scope fails closed without changing
  exact-account, provenance, freshness or authorization checks.
  Validator initialization pins one configuration generation; changing scope
  or historical expectations requires a new process rather than partial refresh.
- Separate deterministic code-release verification from time-sensitive private
  trading-evidence validation. Commit/push hooks and CI require the public code
  suite and browser coverage; the dedicated private governance gate remains
  required for account-evidence and completion claims, not publication of code.
  No expired decision is renewed and no broker or paper action is authorized.
- Remove personal account labels and trading-history details from public
  documentation, and keep local client settings, private prompts and governance
  configuration out of Git.

## 0.2.48 - 2026-10-13

- Refuse instrumented browser startup inside the known restricted Codex macOS
  environment before starting Playwright or touching a persistent profile.
  Browser launch failures no longer provoke an automatic launch cascade;
  macOS application-registration failures block subsequent launches for the
  process lifetime. Ordinary permitted terminal execution remains supported.
- Serialize TradingView profile ownership across threads and processes, bound
  Chromium launch to 30 seconds, and cool down failed launches for five minutes.
  Retain the original operation error if browser cleanup also fails.
- Coalesce TradingView Lists refresh requests, discard stale responses after
  selection/context changes or closing the panel, and retain previously loaded
  rows when a refresh fails.
- Share one test browser with isolated contexts. Explicit browser-test modes
  distinguish restricted/disabled coverage from a full verification pass;
  quality gates and CI require actual browser coverage with a matching installed
  Chromium executable. Add inert prelaunch/locking/failure tests and offline
  refresh concurrency coverage. No macOS permissions or browser sandbox
  protections are weakened.

## 0.2.47 - 2026-10-12

- Aligned public instruction templates with exact tenant/account authorization
  and scoped revocation. Private operating instructions remain local and intact.

- Scope MCP live grants to exact tenant/account pairs. Selected-account
  enable/disable affects only that account; Web enable-all covers currently
  authenticated logged-in accounts across loaded sessions. R/W off and Web
  revoke-all clear grants globally. New/future accounts and sessions cannot
  inherit grants. Re-authentication, expiry and logout clear the affected
  session's grants; restart starts blocked.
- Retain `avanza_live_session_authorize` and `avanza_live_session_revoke` with
  account-scoped semantics and selected-account defaults. Check the actual
  request target independently of UI selection, require explicit tenant scope
  for duplicate account IDs, and retain R/W plus per-call `confirm: true` gates.
- Add explicit account/all scope to the Web live-trading endpoint and inline
  controls with friendly account names, enabled/total counts and mixed status.
  Successful acknowledged enable turns paper mode off atomically; failed
  validation changes neither grants nor paper mode. No popup or compatibility
  tool layer is added. Manual UI review and typed `PLACE` remain unchanged;
  MCP authorization toggles do not govern manual orders. Other pending UI
  features are not implemented by this release.

## 0.2.46 - 2026-10-07

- Added optional single-instrument/basket filters and compact output to the
  read-only position strategy audit. Reconciliation scopes stale-plan checks
  correctly, preserves order-only exposure and exact stop metadata checks, and
  reports unknown IDs without mutating registries.
- Added explicit cached monitoring, source ages and read/reconciliation timings.
  Fresh full-account reads remain the default; instrument-only and cached
  results cannot qualify as account-wide governance/completion evidence.
- Stopped swallowing failed regular-order reads as empty exposure. Failed or
  malformed portfolio/stop/order reads invalidate their cached timestamp;
  expired tenants cannot certify cached audits. Valid empty portfolios now
  reuse the monitoring cache. Unavailable empty registries remain fail-closed,
  and rebound stop failures stay visible in their recorded instrument's audit.
- Reviewed the full MCP catalog for provider latency and excessive LLM payloads;
  documented existing smaller calls and ranked follow-up proposals in
  `docs/mcp-performance.md`. Broader tool interfaces remain unchanged.

## 0.2.45 - 2026-10-07

- Correct nested Avanza chart resolution metadata, expose actual and available
  resolutions, and make chart timeframe changes observable. Add visible chart
  resizing and maximize/restore controls with remembered sizes.
- Move Activity/MCP Live below both graphs. Bound and resize their height,
  preserve independent reading positions, and follow new entries even after
  log buffers reach capacity instead of expanding the dashboard.
- Default saved 1Password login to `All Saved`, with sequential exact-profile
  sign-in, individual results, duplicate-session reuse, bounded timeouts and no
  visible account switching. Re-authentication stays single-session and resets
  that session's live authorization.
- Remember web access on a paired browser for 30 days across server restarts;
  provide a revoke control, keep HttpOnly/Strict cookies and CSRF/origin checks,
  and persist only token hashes in ignored owner-only storage. Browser trust
  never restores broker credentials, MCP write mode or live authorization.

## 0.2.44 - 2026-10-06

- Added read-only Web UI Asset preview and `avanza_instrument_chart_bundle`
  with native Avanza OHLC, sourced date markers, a separate future-event
  timeline, and explicit coverage/warnings. Optional exact-account overlays
  show executed BUY/SELL, posted dividend payments, and absolute stop levels.
- Added an optional TradingView provider view and clickable symbol/full-chart
  links. Unmapped TradingView-only symbols remain separate from Avanza data;
  paid plans do not change widget entitlements or import private indicators.
  Chart price change is not account P&L or dividend-inclusive total return.

## 0.2.43 - 2026-10-01

- Added tenant-scoped MCP courtage-class read and preview/confirm switch tools.
  Confirmed changes require live authorization and paper mode off, reject
  unsupported classes and derivative-order blocks, and read back Avanza's
  account-holder-wide class without placing an order. Leaving Start requires
  an additional acknowledgement; uncertain submissions are never retried.

## 0.2.42 - 2026-08-28

- Refresh the requirement-level live-reconciliation checkpoint from the exact
  current R19 dynamic and sold-marker sources so a later schema revision cannot
  leave the goal audit pinned to stale schema-7 metadata.
- Clear inherited instrument path context whenever R19 mixed-lot remediation
  changes the exact residual lot set, then rebuild that context only from the
  surviving authenticated complete path.
- Reject schema-8 dynamic ledgers that retain a crossed-lot explanation after
  the surviving residual is noncrossed. This prevents stale maximum drawdown
  and quantity evidence from keeping an otherwise exact row in false repair.
- Add regression coverage for the mixed-lot residual transition and retain the
  local review-only, no-broker-authority contract.

## 0.2.40 - 2026-08-26

- Added review-only R17 terminal-decision overlays that close only the exact
  unrecovered remainder of immutable sale lots. Prior qualifying fills,
  original sold quantities, transaction identities, and multi-sale cycle
  boundaries remain intact instead of being double-counted or erased.
- Reconciled cycle-level and per-lot no-reentry quantities across the dynamic
  buyback ledger, sold-marker remediation, complete-path source, governance
  gap audit, and completion validator. Full-exit holdings and older valid
  decisions remain supported without weakening current evidence checks.
- Added regression coverage for a partially recovered multi-sale cycle and
  corrected post-enrichment summary drift. The controls remain local
  review-only and grant no broker, paper, order, or stop mutation authority.

## 0.2.39 - 2026-08-26

- Bound every open R17 sold-cycle row to exact authenticated price-path
  evidence. Dynamic schema 5 and remediation schema 4 now reconcile the same
  tenant/account/orderbook, remaining quantity, open lot count, immutable sale
  transactions, active BUY classification, and path source.
- Preserved `66` ordinary missed-crossing repairs and two named SpaceX path
  reviews across later rebounds. A fresh structural FIFO replay can no longer
  reset crossed-alarm state to zero or treat unattributed same-ticker BUY
  inventory as sale-lot recovery.
- Added fail-closed validation and regression coverage for missing or stale
  path rows, quantity mismatch, source drift, summary drift, named-exception
  handling, and ordinary crossed rows downgraded to `LADDER_GAP`. The controls
  remain local review-only and grant no broker or paper mutation authority.

## 0.2.38 - 2026-08-26

- Added exact full-account multi-sale governance for all `105` prior-sale
  account/instrument identities. The R17 contract preserves immutable broker
  sale IDs, timestamps and raw quantities, records explicit corporate-action
  normalization, and validates `1,980` sale lots plus `2,700` FIFO allocations
  against current holdings without crediting pre-sale or unattributed BUYs.
- Added schema-4 economic exposure classification for the dynamic buyback
  ledger. A completed cycle can be an intentional core/marker hold only when
  the exact current position plan is complete and no active recovery inventory
  contradicts it; open sold cycles, unsupported percentages and protection
  repairs remain fail-closed.
- Expanded buyback and objective regression coverage for omitted older sales,
  source overallocation, corporate-action parity, malformed live-value bands,
  and economic-resolution contradictions. All changes are local read-only
  governance controls and grant no broker or paper mutation authority.

## 0.2.37 - 2026-08-21

- Made terminal sold-slice no-reentry decisions exact-sale, quantity-complete,
  evidence-bearing, and time-bounded. Decisions now expire within 14 days and
  must be revalidated against current thesis, event, technical, and full-path
  evidence with no newer contradiction.
- Rejected mismatched remediation/dynamic decisions, stale scheduler or
  risk-off labels, and exit/no-reentry classifications that coexist with
  active recovery inventory. Invalid closures now remain explicit `B9` and
  `B11` blockers instead of silently completing buyback coverage.
- Added Coinbase-, Noble-, and Shopify-shaped regression coverage for missing,
  expired, contradicted, quantity-mismatched, and mixed recovery semantics.
  The change is read-only governance enforcement and grants no broker or paper
  mutation authority.

## 0.2.36 - 2026-08-19

- Added a fail-closed validator for the latest variable-size buy-back coverage
  universe. It derives all account, one-share, low-exposure, exit, state, and
  percentage totals from exact rows and rejects copied percentage vectors
  across different instruments.
- Preserved the August 6 44-row ledger as a historical stamped snapshot while
  linking the latest dynamic live coverage separately into the objective audit;
  fixed 44/18/26/42/43 counts are no longer treated as current truth.
- Added regression coverage for variable universe sizes, stale filename
  selection, count drift, cross-instrument vector reuse, and fail-closed goal
  linkage. All artifacts remain review-only and grant no broker authority.

## 0.2.35 - 2026-08-17

- Preserved raw BUY reachability failures while adding a separate plan-aware
  governance result for explicit named exceptions, locked residuals, secondary
  review inventory, and dormant review inventory.
- Kept missing or active-BUY-stale plans, `REPAIR_REQUIRED`, unclassifiable
  rows, unresolved broker cleanup, and plan-versus-distance contradictions fail
  closed. Explained raw issues remain visible and never become practical
  coverage or trade authority.
- Added focused regression coverage and documented the distinction between
  mechanical reachability and governed review inventory.

## 0.2.34 - 2026-08-14

- Added a required, explicit protection classification and instrument-specific
  reason to every reviewed account-position plan. Audits now fail closed on
  missing, invalid, contradictory, or `REPAIR_REQUIRED` protection states and
  distinguish strict fingerprint equality from governance-complete intentional
  holding-only drift.
- Added a runtime capability and MCP contract revision for the protection
  schema, including exact dry-run visibility and restart-durable registry
  coverage without granting broker or paper authority.
- Added a fail-closed twice-daily governance-streak ledger and verifier. A
  completion claim now requires ten chronological eligible reviews spanning
  paired morning/evening windows across five regular sessions, both exact
  accounts, every required gate, fresh evidence, zero blockers, and live
  authorization off.

## 0.2.33 - 2026-08-14

- Added an explicit exception-preserving semantic update mode to
  `avanza_position_strategy_register_batch`. It retains the reviewed live
  fingerprint and holding-only audit exception while updating plan semantics,
  and refuses missing or changed exception metadata, no actual holding drift,
  every stop/open-order mismatch, and any attempted rebaseline.
- Validated dry runs through the same atomic registry preparation path used by
  confirmed private metadata writes and exposed the post-write recorded
  holding in the preview. Added the
  `position_strategy_exception_preserve` runtime capability flag so clients
  can verify the loaded contract. Broker and paper state remain untouched.
- Added restart-durability, schema, exact Shopify-shaped, and fail-closed
  regression coverage.

## 0.2.32 - 2026-08-14

- Enforced requested transaction date bounds locally after broker retrieval so
  nearest-prior, future, missing-date, and malformed-date rows cannot leak into
  exact transaction reads, same-day sold-slice reconstruction, raw evidence,
  instrument state, or recent-fill protection review.
- Added regression coverage for broker responses that ignore exact day and
  since-date filters.

## 0.2.31 - 2026-08-14

- Fixed `sec_filings_recent` HTTP 403 failures by separating SEC's declared
  application/contact identity from the browser user agent used by TradingView.
- Cached the SEC ticker-to-CIK index for 24 hours, serialized SEC requests below
  the fair-access ceiling, and added actionable identity and rate-limit errors.
- Scoped `avanza_transactions(include_raw=true)` raw transaction envelopes to
  the requested exact account while preserving broker structure and exposing
  raw source/scope counts; added a multi-account regression test.
- Added read-only event-protection triage for material moves and
  event-sensitive holdings without turning review flags into broker authority.
- Added fail-closed metadata for intentional holding-only drift, while keeping
  stop, order, and other exposure drift unresolved.
- Added `avanza_transactions(include_raw=true)` evidence preservation,
  `contract_features`, and `mcp_contract_revision` runtime fingerprints so
  historical raw-source gates can distinguish a loaded bridge from an older
  long-running process.
- Enforced matching `strategy_intent` and `strategy_reason` metadata for live
  and paper stop workflows, including stop deletion reason checks.
- Bounded TradingView pre-open batches and preserved per-symbol failures for
  large or mixed-exchange reviews.
- Added read-only artifact builders and validators for buy-back coverage,
  catalysts, forward KPIs, transactions, scheduler state, strategy scope,
  portfolio controls, and objective completion; expanded the verification
  workflow and regression tests accordingly.
- Established the repository-wide rule that agents require explicit
  current-thread user approval before modifying code, tests, scripts,
  configuration, documentation, or automation.

## 0.2.30 - 2026-08-04

- Added one canonical provider-neutral agent entry point, linked from Codex,
  Claude Code, and Gemini CLI instruction files, plus an ignored shared session
  handoff for durable cross-client continuity.
- Expanded the stdio MCP proxy to negotiate legacy initialized protocol
  revisions and the stateless discovery protocol while preserving both newline
  and `Content-Length` framing.
- Documented registration, switching, safety, and context boundaries for all
  three supported local MCP clients.

## 0.2.29 - 2026-08-04

- Tightened recovery reachability semantics: fixed BUY rows within `8%` are practical participation, `8-15%` rows are secondary review only, and rows beyond `15%` are deep review. Secondary- or deep-only recovery now fails closed.

## 0.2.28 - 2026-08-04

- Added a read-only frozen-starting-holdings attribution replay using authenticated Avanza daily charts, current holdings, transactions, dividends, and external cash events.
- The replay reconstructs start volumes from exact account-scoped trades and fails closed on missing order-book identity, unavailable prices, unsupported non-zero cash events, or truncated transaction history.

## 0.2.27 - 2026-08-04

- Added a read-only authenticated `avanza_instrument_chart` MCP tool for normalized OHLC history by order book, period, and resolution so portfolio attribution does not substitute third-party or guessed prices.
- Corrected numeric Avanza chart timestamps to Europe/Stockholm calendar dates, preventing one-day cash-flow and transaction misalignment during CET/CEST.
- Added a fail-closed `avanza_account_cost_attribution` replay that preserves Avanza's cash-flow-adjusted actual path while separately adding back posted commission and explicitly modeled FX; it reports monthly and worst-day damage without granting trade authority.

## 0.2.26 - 2026-08-03

- Added a read-only recovery-reachability audit that flags fixed BUY rows beyond a configurable review distance, overly wide reversal gliders, and deep-only designs without treating mechanical thresholds as entry advice.
- Made deep residuals fail closed as practical recovery coverage unless a separate reachable participation path exists; every result remains analysis-only and carries no broker mutation or trade authority.
- Replaced the obsolete crash-only ladder convention with instrument-calibrated reachable participation, secondary residual, and dormant event/reversal tranches, plus an economically constrained one-third SELL framework for sufficiently large positions.

## 0.2.25 - 2026-08-03

- Added a read-only, fail-closed semantic audit across the instrument master, account clean sheet, and private position registry, including exact 65-instrument/107-position coverage, live-fingerprint checks, source hashes, and field-level contradiction evidence.
- Added a guarded analysis-only semantic synchronizer that requires matching live fingerprints and a documented reason before copying later reviewed account semantics into the clean sheet and master; it never changes the broker or private registry and never grants trade authority.
- Added an explicit account-level semantic-plan schema to the strategy master so account-specific gates, statuses, theses, risk rules, and next reviews remain auditable without forcing aggregate prose onto both accounts.

## 0.2.24 - 2026-08-03

- Made `avanza_sold_today_buyback_state` fail closed on economic sold-slice recovery: pre-existing or generic BUY stops and unattributed regular BUY orders remain visible as conditional exposure but no longer conceal a missing recovery row.
- Added per-stop recovery attribution evidence and regression coverage for the ETH failure mode where an older named-exception deep BUY was incorrectly counted against a later same-day sale.

## 0.2.23 - 2026-08-03

- Canonicalized legacy `EPA` and broker `Euronext Paris` exchange labels to TradingView's current `EURONEXT` scanner symbol so Airbus participates in complete portfolio evidence batches.

## 0.2.22 - 2026-08-03

- Normalized common U.S. TradingView market aliases to the scanner's canonical `america` route so portfolio pre-open and regular-session batches no longer fail with HTTP 404 when callers supply `US`.
- Marked partial or total TradingView batch failures unsafe for execution instead of reporting failed evidence as usable.

## 0.2.21 - 2026-08-03

- Tightened the reusable portfolio instruction template with thesis-invalidation position sizing, volatility-scaled risk caps, and lower rolling turnover/full-friction brakes to prevent stop/rebuy churn from replacing mid-term investment intent.
- Added a non-sensitive portfolio-governance audit trail covering per-instrument theses, intended exposure, catalysts, entry/exit/invalidation gates, risk and friction rules, dated reviews, factor/capacity controls, and transaction-lifecycle KPIs; private account snapshots and generated analysis remain excluded from Git.
- Added an exact current-stop reconciliation layer that supersedes stale historical row arrays, requires every live conditional order to map to durable strategy intent and a named next action, and keeps unresolved broker hygiene explicitly fail-closed rather than bypassing MCP controls.
- Added a reusable immutable live-order protocol: urgent complete tuples bypass redundant analysis but never hard caps, exact quantities, account scope, order-kind fields, same-account readback, or immediate per-tenant authorization revocation; complaints and missed-price observations remain analysis-only.
- Required MCP stop-loss deletion to carry strategy intent and reason matching the exact durable live-stop fingerprint, with pre-delete target verification, post-delete absence readback, and fail-closed metadata retention when deletion cannot be verified.
- Added instrument-currency enrichment to stop-loss previews so absolute USD/EUR/etc. trigger and child prices are no longer mislabeled as SEK.

## 0.2.20 - 2026-07-31

- Added account-scoped, file-backed position and stop-loss strategy registries with atomic persistence, exact broker fingerprints, drift/mismatch detection, and fail-closed audit states.
- Added MCP audit and batch-registration tools for durable position plans and stop-loss intent metadata without granting broker mutation authority.
- Required explicit strategy intent and rationale for stop-loss creation and editing across MCP, TUI, and Web flows, including fixed-price enforcement for deep residual recovery orders.
- Reworked SELL coverage checks around explicit strategy-classified targets instead of automatically treating nearly an entire holding as disposable stop volume.
- Expanded portfolio, stop-loss, and order snapshots with strategy metadata, exact exposure reconciliation, and improved instrument/orderbook identity handling.
- Fixed the MCP stdio proxy to use newline-delimited JSON-RPC required by the MCP specification while retaining compatibility with legacy `Content-Length` clients.
- Added registry, strategy-validation, coverage-policy, Web API, kernel, and MCP transport regression tests and updated operating documentation.
- Excluded local portfolio-analysis output and temporary runtime artifacts from Git tracking.

## 0.2.19 - 2026-07-24

- Suppressed expected MCP bridge `BrokenPipeError`/connection-reset tracebacks when a local client cancels or times out while a response is being written.
- Prevented the bridge from attempting a second HTTP error response on an already-closed client socket and added compact `client_disconnected` session-log events.

## 0.2.18 - 2026-07-13

- Replaced the Web Research Candidates generic partial-enrichment warning with per-source attempted/succeeded/failed health counts on the source filters.
- Moved the research-only disclaimer into the existing `Research input only` tooltip and logged exact source failures to the timestamped Web session log for diagnosis.

## 0.2.17 - 2026-07-13

- Turned the Web Research Candidates source labels into instant client-side filters with selected state, per-source counts, and no network request when toggling TradingView heatmap, TradingView technicals, Zacks, or optional sources.

## 0.2.16 - 2026-07-09

- Fixed false Web/MCP Avanza tenant-session expiry by confirming generic Avanza `403 Forbidden` errors against the baseline account overview endpoint before marking a session expired.
- Prevented optional performance-chart endpoint failures from pausing live refresh for an otherwise healthy authenticated session.

## 0.2.15 - 2026-07-09

- Added a Zacks quote-feed fallback so `zacks_scrape_symbol`, TradingView hot lists, and Web `Research candidates` can still show Zacks Rank when Zacks HTML pages are blocked by bot protection.

## 0.2.14 - 2026-07-09

- Fixed Web `Research candidates` rows with blank `Why` values by adding base heatmap/mover reasons for every row, even when deeper TradingView/Zacks enrichment is not run.
- Made Zacks enrichment failures/no-data results visible as row-level warnings instead of silently marking Zacks as a successful source.

## 0.2.13 - 2026-07-09

- Fixed Web saved 1Password login profiles so selecting a saved profile submits its exact item/vault and does not reuse a stale previously selected profile ID.
- Added saved-profile normalization to repair duplicate browser-local profile IDs created by earlier modal state leakage.

## 0.2.12 - 2026-07-09

- Added bounded, cached Zacks rank enrichment to the Web UI TradingView hot/list rows and exposed the result in the TradingView Lists table.

## 0.2.11 - 2026-07-09

- Fixed the Web UI Performance chart period buttons so period changes force a fresh account-specific load, ignore stale responses, and redraw the chart cleanly.

## 0.2.10 - 2026-07-09

- Fixed the Web UI `Research candidates` panel returning no rows when TradingView's first scanner slice was dominated by OTC/outlier symbols before local exchange filtering.
- Added a safe Avanza market-movers fallback for research candidates when TradingView heatmap data is empty or shape-shifted.

## 0.2.9 - 2026-07-08

- Added live-refresh behavior to Web Completed Orders and Transactions overlays: they reload after relevant WebSocket order/portfolio/stop-loss updates and poll every 10 seconds while open as a fallback.

## 0.2.8 - 2026-07-08

- Reload active Web overlay panels after session or account dropdown changes so Orders, Transactions, Stop-Losses, TradingView lists, and Research candidates reflect the newly selected context.

## 0.2.7 - 2026-07-08

- Added a visible Web Transactions `P/L SEK` column backed by Avanza's transaction result field, with gain/loss coloring for realized trade damage checks.

## 0.2.6 - 2026-07-08

- Added a full-page Web `Stop-Losses` overlay for configured live and paper stop-losses, with refresh, edit, and guarded cancel actions.
- Added browser-local saved 1Password login profiles for primary and extra-session Web logins; profiles store only the item name, optional vault, and display label.

## 0.2.5 - 2026-07-08

- Disabled browser caching for all local Web UI static assets to avoid stale Vue modules after Web UI updates.
- Added compact Web transaction load/failure events to the app/session logs with account, date range, type filters, and fetched/returned row counts.

## 0.2.4 - 2026-07-08

- Fixed Web Transactions filtering so non-order transaction rows such as dividends, deposits, withdrawals, and unknown/service rows are not discarded after being fetched.
- Hardened transaction account matching for Avanza payloads that provide `accountName` or top-level account fields instead of nested `account.id`.

## 0.2.3 - 2026-07-08

- Fixed the Web Transactions/Completed Orders overlay so blank date fields default to the past calendar month, both in the visible date inputs and in `/api/transactions` backend calls.

## 0.2.2 - 2026-07-08

- Added a Web UI `Research candidates` overlay next to TradingView lists. It assembles read-only source-ranked stock candidates from TradingView movers/technicals and Zacks rank/analysis summaries, with optional FMP analyst history when `FMP_API_KEY` is configured.
- Added `/api/recommendations/stocks`, a bounded research aggregation endpoint with per-symbol source errors, source provenance, transparent scores, and a clear research-only disclaimer.
- Added Web API/static tests covering research candidate aggregation and toolbar/overlay wiring.

## 0.2.1 - 2026-07-08

- Fixed Web UI completed-order history filtering so `BUY,SELL` transaction filters are parsed once and sent to Avanza with valid enum values.
- Restored Web UI CSRF tokens after authenticated page reloads via `/api/auth/me`, so mutating requests do not fail after refresh.
- Improved Web UI live data freshness: login, account switching, and live refresh now update portfolio, ongoing orders, and stop-loss panes together.
- Reworked the Web dashboard layout:
  - moved Activity and MCP Live logs directly under Ongoing Orders,
  - moved Orders, Transactions, TradingView lists, Order, and Stop-Loss actions into a second top-toolbar row,
  - removed the fixed bottom-right floating action row,
  - added persisted splitters for main/side panes, portfolio/ongoing/log panes, and Activity/MCP Live logs.
- Simplified Web MCP live authorization into a compact warning strip and removed duplicate tick boxes; authorizing live MCP trading now also disables paper mode.
- Removed the browser confirmation popup when toggling paper mode in the Web UI.
- Fixed Web Transactions/Completed Orders table rendering so API rows with title-case fields display real dates, accounts, types, descriptions, and amounts instead of blank `-` cells; Transactions now requests all Avanza transaction categories.
- Made Web TradingView lists degrade to public TradingView scanner movers when authenticated custom-list scraping is unavailable, so the overlay still presents TradingView data without Playwright/profile setup.
- Added focused Web API/static regression tests for transaction filters, CSRF reload recovery, stale order/stop-loss refreshes, toolbar placement, log scrolling, and live authorization UX.

## 0.2.0 - 2026-07-07

- Restructured the 16.7k-line `avanza_cli.py` monolith into the `avanza_mcp` package (config, domain modules, external integrations, MCP server, TUI); the root file is now a thin shim and all documented invocations keep working.
- Extracted a UI-agnostic trading kernel (`avanza_mcp/core`): tenant sessions, caches, MCP bridge + tool dispatch, snapshot providers, trading submission bodies, and refresh workers shared by every front-end.
- Added a full Web UI (`python avanza_cli.py web`): dark single-page trading console with portfolio + live WebSocket updates, order/stop-loss tickets (dry-run → single-use review nonce → typed PLACE), guarded cancellations, multi-tenant sessions with re-auth, MCP management (bridge/R-W/live-arming, token + proxy command, streaming log), a dedicated Paper workspace, TradingView lists, performance charts, and orders/transactions history.
- Web security: 127.0.0.1-only bind, startup access token → HttpOnly SameSite=Strict cookie, double-submit CSRF header, Origin validation, strict CSP with SRI-pinned CDN assets (offline vendor fallbacks committed).
- The TUI and Web UI are mutually exclusive per checkout via a pid lock; both manage the same MCP bridge and session-file contract.
- New dependencies: fastapi, uvicorn, websockets, rich (previously transitive).

## 0.1.12 - 2026-07-02

- Optimized TradingView pre-open batch snapshots to use one scanner request for normal multi-symbol calls, with per-symbol fallback/error isolation only for missing rows.
- Cached TradingView unsupported scanner fields per market to avoid repeated field-negotiation retries.
- Added a short per-account Avanza read cache for MCP portfolio, stop-loss, and open-order list pulls to reduce repeated full-list requests during focused workflows.
- Reduced quote polling overhead by deduplicating orderbook IDs, coalescing rapid repeated quote refreshes, and skipping remote metadata enrichment for price-only field projections.

## 0.1.11 - 2026-07-02

- Added TradingView pre-open MCP snapshots:
  - `tv_preopen_symbol_snapshot` for one symbol,
  - `tv_preopen_batch_snapshot` for ordered batch reviews with per-symbol errors.
- Added read-only `avanza_tv_preopen_portfolio_bundle` to merge Avanza position/protection state with TradingView pre-open technical and extended-hours context.
- Improved `tv_scrape_heatmap` with exchange, OTC, market-cap, price, volume, sector/industry, premarket, and sort filters for cleaner U.S. trading reviews.
- Hardened `signal_context_bundle` so TradingView/source failures are returned under `errors`, and added `symbols` batch input support.
- Documented the TradingView pre-open workflow and local MCP bridge fallback path for agents when direct `tv_*` tool exposure is missing.

## 0.1.10 - 2026-06-18

- Added per-tenant, per-account snapshot caching for positions, stop-losses, and open orders.
- Refactored inactive multi-session refresh to update tenant caches in the background without activating or visibly switching TUI sessions/accounts.
- Updated active-session refresh so one full Avanza fetch refreshes cached data for all accounts in the selected tenant while rendering only the selected account.
- Account switching now paints from cached account data immediately, then live refresh fills in fresh quote/status data.
- Hardened background refresh worker shutdown/inflight cleanup and added regression coverage for invisible background refresh behavior.

## 0.1.4 - 2026-05-26

- Fixed critical live stop-loss default/config bug for triggered-order validity:
  - changed default `order_valid_days` from `8` to `1`,
  - applied consistently across CLI, TUI, MCP, and paper stop-loss preview paths.
- Added stop-loss validity safety guardrails:
  - dry-run/preview now warns when `order_valid_days > 1` can fail on foreign/non-SEK instruments,
  - live non-SEK/foreign stop-loss placement/edit is blocked when `order_valid_days > 1`.
- Expanded stop-loss request previews/logging to include:
  - trigger valid-until,
  - triggered order valid-days,
  - derived triggered-order expiry (`if triggered today`).
- Added focused tests for stop-loss defaulting/safety and updated docs for `Ogiltigt giltighetsdatum` failure handling.

## 0.1.3 - 2026-05-04

- Added TUI bottom-right update indicator with automatic GitHub release/tag checks against `Hamid-K/avanza-mcp`.
- Added outdated-version warning state with blinking highlight in the status bar.
- Added configurable update-check controls:
  - `AVANZA_UPDATE_CHECK_ENABLED` (`1`/`0`)
  - `AVANZA_UPDATE_CHECK_INTERVAL_SECONDS`
  - `AVANZA_UPDATE_CHECK_TIMEOUT_SECONDS`
  - `AVANZA_UPDATE_BLINK_INTERVAL_SECONDS`
  - `AVANZA_GITHUB_REPO`
- Added version comparison and GitHub update-check tests.

## 0.1.2 - 2026-05-04

- Added runtime app version management from `pyproject.toml` and exposed it in:
  - TUI title/header (`Avanza vX.Y.Z` and window title),
  - MCP initialize `serverInfo.version`,
  - MCP status payload (`app_version`),
  - CLI `--version`.
- Added hard `Reload TUI` process restart button for code-reload workflows.
- Added TradingView custom list monitoring (`tv_auth_custom_lists`) and TUI `TradingView Lists` view with list switching and live refresh.
- Moved TradingView session cookie storage to macOS Keychain by default with metadata dotfile + fallback to file mode.
- Moved Avanza MCP bridge session token storage to macOS Keychain by default with metadata dotfile + fallback to file mode.

## 0.1.1 - 2026-04-30

- Updated stop-loss defaults to auto-fill maximum allowed `valid_until` (today + 90 days) when omitted.
- Standardized stop-loss triggered-order `valid_days` default to `8` across CLI, TUI, and MCP schemas.
- Expanded docs to cover regular order (`orders`) CLI flows and current TUI P/L cycle timeframes (`1D/1W/1M/1Y/Total`).
- Renamed project metadata/docs title to `Avanza-MCP`.
- Hardened `.gitignore` for local state and runtime logs that can contain account/order/session metadata.

## 0.1.0 - 2026-04-28

- Added interactive CLI for account overview, portfolio positions, stock search, and stop-loss management.
- Added Textual TUI for portfolio and stop-loss viewing plus stop-loss dry-run/live placement.
- Added TUI account enumeration and account switching.
- Added masked password and TOTP entry.
- Replaced raw console/TUI API payload output with human-readable tables and summaries.
- Improved console help with examples, safety notes, and detailed stop-loss option guidance.
- Fixed TUI startup by avoiding a Textual logger name collision and added a headless TUI smoke test.
- Redesigned the TUI around a temporary login screen, top-bar account switching, live selected-account refresh, position state table, combined stop-loss/open-order table, and a cleaner stop-loss entry panel with selects and switches.
- Tightened TUI button styling to use compact one-line controls instead of Textual's default bulky beveled buttons.
- Added TUI resize handling so layout and selected-account data refresh after terminal size changes.
- Added gentle per-cell highlighting for changed live position metrics instead of highlighting entire rows.
- Added a searchable stop-loss holding selector populated from the selected account portfolio, with owned share counts and automatic volume prefill.
- Made live position cell highlights directional: muted green for positive changes and muted red for negative changes.
- Added a draggable TUI pane divider between positions and stop-loss/open-order tables.
- Rendered stop-loss relative values as `%` in UI, console output, docs, and help.
- Widened the TUI account bar, defaulted account selection to the largest account, and added colored account stats.
- Added explicit `SEK`/`%` units to stop-loss activity prices.
- Added a portfolio stock column showing whether Avanza reports real-time quote data for the instrument.
- Added clickable TUI table-header sorting with repeated clicks toggling ascending/descending order.
- Resolved missing real-time quote statuses from Avanza market/orderbook/instrument detail endpoints with a short cache.
- Rendered real-time status as green/yellow dot indicators and fixed TUI pane drag resizing.
- Added TUI-managed MCP mode with a stdio proxy command, read-only default, optional R/W toggle, and a dedicated MCP activity log.
- Preserved selected table rows across live refreshes when the selected row still exists.
- Registered `avanza_cli` with Codex MCP config while preserving existing MCP servers, and documented ChatGPT's remote-MCP limitation.
- Split the TUI top bar into separate account and action rows so account stats, buttons, and MCP switches do not crowd or clip each other.
- Hardened MCP stdio startup so Codex can initialize and list tools even before the authenticated TUI session file exists.
- Added MCP live snapshots for polling-based auto-trading loops.
- Added read-only-safe paper stop-loss tools with persisted local paper session state.
- Added a right-side TUI Active Trades panel for live and paper orders.
- Added timestamped JSONL session, app, MCP, and trading logs under `avanza-cli/logs/`.
- Added regular buy/sell order support across CLI, TUI, MCP, and paper trading.
- Made Active Trades resizable and expanded its columns for order ids, order-book ids, and validity timestamps.
- Reworked the TUI top panel into colored account metric cards, grouped action controls, compact labeled toggles, and a live clock/market countdown.
- Renamed stock-position table headers from `Instrument` to `Stock`.
- Added project documentation, packaging metadata, and tests.
