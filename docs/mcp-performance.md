# MCP Performance And Response Size

Broker/provider request cost, local reconciliation and LLM response cost are
separate. Smaller JSON byte counts are not model-token counts or guaranteed
billing savings.

## Review evidence

Use `avanza_review_evidence` with explicit `tenant_session_id` and `account_id`.
Without an instrument selector the result is an account exception index, not
an inventory. Use `orderbook_id` or `orderbook_ids` (1–20) for compact rows.
It refreshes holdings, active stops and regular orders on every request.
Read `issues`, registry availability, failed rows and per-source timestamps
even on a repeat. These sequential reads are not atomic.

`evidence_fingerprint` identifies the exposure review for this tenant,
account, requested set, position plans, stop and order terms and findings.
It does not cover balances, market quotes, grants or order authority. Sending
the previous value as `previous_fingerprint` can omit unchanged clean details
(`view: UNCHANGED`); it never suppresses refreshes or unresolved findings.
Keep the original packet with its ID and revision. If evidence changes, review
the affected decisions again, including shared account constraints.

For exceptions, request the specific book's `avanza_position_strategy_audit`
and the necessary native reads. For an account checkpoint run the full fresh
audit without selectors. Neither a projection nor a matching digest counts
as independent approval, a governance checkpoint or execution preflight.

### Response controls

- `avanza_live_snapshot.sections` selects `capabilities`, `portfolio`,
  `stoplosses`, `open_orders`, `realtime_quotes`, `paper_orders`,
  `paper_positions` and/or `paper_trades`. Omit the option for all sections.
  The selected set must be nonempty and unique. Omitted sections are named,
  not reported as empty. Quotes and paper rows respect instrument selection.
  The quote section needs holdings, but omitted order and stop sections do
  not fetch those collections.
- `include_points: false` on `avanza_instrument_chart` or its `_bundle`
  omits chart points while preserving period, resolution and point counts.
  The bundle still reports event coverage and warnings.
- `include_rows: false` on either transaction tool omits normalized rows but
  retains counts and truncation warnings. `include_raw` is independent; use
  it only for required native evidence. On `avanza_recovery_reachability`
  the same switch omits individual BUY rows, not per-instrument findings,
  raw issues or governance results. These options reduce output, not the
  provider history window. Details are included by default.
- The stdio proxy minifies JSON text and preserves negotiated structured
  results. The [review-only profile](clients.md#omp) also reduces the catalog.

## Implemented Position Audit

`avanza_position_strategy_audit` remains fresh and account-wide by default.
Instrument filters and compact presentation are optional:

```json
{
  "tenant_session_id": "YOUR_SESSION_ID",
  "account_id": "YOUR_ACCOUNT_ID",
  "orderbook_id": "5269",
  "compact": true,
  "refresh": true
}
```

- Use `orderbook_id` for one instrument, or `orderbook_ids` for 1-100 IDs.
  Supplying both or an empty basket is rejected; duplicates are deduplicated.
- Filtering happens before position reconciliation and only selected plans are
  considered stale. The exposure union still includes holdings, active stops,
  and regular orders, including positions with zero holdings and live orders.
- Unknown IDs return `not_found_orderbook_ids`; a selected closed plan stays
  stale. An unavailable registry or broker read cannot produce a clean empty
  audit. Auditing never prunes, rebaselines, or changes broker orders.
- `compact: true` retains canonical position findings, plan/evidence fields,
  counts, affected-ID lists, and errors. It removes duplicate coverage-projection
  lists and redundant recorded-state copies for rows without drift. There is
  no row sampling or silent issue truncation.
- `refresh: false` permits the existing short monitoring cache (2 seconds by
  default). Source misses and expired snapshots still fetch. Empty valid
  portfolios are cached as well. Failed or malformed portfolio/stop/order reads
  raise and invalidate their cached-read timestamp rather than reporting empty
  exposure or reusing a previously valid response after an error. Ambiguous
  missing account/orderbook identities or stop status are rejected rather than
  silently discarded; known-expired tenant sessions cannot certify an audit.
- Each response reports `audit_scope`, `requested_orderbook_ids`,
  `refresh_requested`, per-source `as_of`, `age_ms`, `from_cache`, row counts,
  and `timings_ms`. Reads are sequential, not an atomic broker snapshot.
- `complete` and `scoped_complete` describe the returned scope. Instrument-only
  and explicit cached monitoring return `account_audit_complete: null` and
  `governance_review_eligible: false`. Completion verification rejects those
  results as fresh account-wide evidence, even inside success wrappers.

The current broker methods still fetch broader session lists. Filtering lowers
reconciliation work and returned data, not the size of those upstream responses.
Fresh audits still perform three reads; repeated monitoring within the cache
window reuses snapshots. Do not replace a fresh pre-action checkpoint with
cached monitoring or interpret a scoped pass as whole-account protection.

An offline synthetic benchmark retained identical canonical findings while
reducing serialized response bytes:

| Synthetic Positions | Full Audit | Compact Account Audit | One-Instrument Audit | One-Instrument Compact |
|---|---:|---:|---:|---:|
| 100 | 406,483 | 245,775 | 9,378 | 7,863 |
| 200 | 807,585 | 486,080 | 9,380 | 7,863 |

That is roughly 40% smaller for compact account output and 99% smaller for a
single-instrument compact result in this fixture, not a measured token saving.
Every fresh variant made three reads; repeated cached monitoring added none.
Sizes vary slightly with timestamps and measured timings.

## Existing Smaller Calls

Before fetching broad data, use the current catalog's available selectors:

- `avanza_position`, `avanza_instrument_stoplosses`,
  `avanza_instrument_open_orders`, and `avanza_instrument_transactions` select an
  exact account/instrument. Disable `include_raw` unless raw evidence is needed.
- `avanza_portfolio`, `avanza_stoplosses`, `avanza_open_orders`, and
  `avanza_transactions` already accept filters and compact presentation. Narrow
  transaction dates/types; their account/instrument filters are applied locally.
- `avanza_orderbook_quotes` supports `fields`; retain identity, currency,
  timestamps, and freshness when choosing a small quote presentation.
- Prefer TradingView analytics or compact pre-open snapshots to full profile
  payloads when related symbols and profile data are not required. Source
  switches on `signal_context_bundle` avoid disabled-source requests, but see
  the current compact-mode issue below.
- `avanza_paper_session_summary` is smaller than full paper orders/trades/events.
  Attribution tools already default `include_daily` to false.

Smaller existing calls are not interchangeable with the whole-position audit:
they may lack reviewed plan checks, full failure coverage, or history completeness.

## Ranked Follow-Up Proposals

These are review findings and proposed changes, not implemented interfaces.
Each implementation needs its own approved file/scope plan.

| Priority | Tools / Current Issue | Proposed Response Control | Upstream Effect |
|---|---|---|---|
| High | `avanza_market_movers`, `avanza_index_constituents`: normalized data repeats unrestricted raw payloads; movers fetch filter options separately | Optional raw/options; compact rows; explicit returned/total counts | Optional options/enrichment can save requests; local limits alone do not |
| High | `signal_context_bundle`: single-symbol compact is ignored; batch compact drops some already-fetched enabled sources | Consistent per-source summaries, source status/errors, bounded/deduplicated symbols and text/row budgets | Source switches and one shared FRED fetch can save requests |
| High | `zacks_scrape_symbol`: selected analysis repeats inside source summaries/excerpts | Rank-only or bounded summary mode; source references; optional raw analysis | Rank-only mode can avoid analysis-page requests |
| High | `avanza_account_performance`: all points and/or raw series sent for summary questions | Optional points/raw; summary mode; explicit aggregation/point coverage | Provider-dependent; presentation limits must not change analysis horizon silently |
| High | Paper orders/trades: growing history; account-filtered orders still carry session-wide events | Account/session/date-scoped events; optional events; cursor pagination and summary | Local-only savings |
| High | Instrument orders/state: raw/fund sections can bypass the instrument filter; state always fetches history and drops truncation metadata | Scope all sections; preserve history coverage; optional history/quote sections and limits | Skipping history/quotes saves requests |
| Medium | Full TradingView and portfolio pre-open tools: deep profiles/related symbols; portfolio enrichment is sequential | Expose profile switch, selected fields/related-symbol limits; reuse existing bulk pre-open fetch | Avoids profile calls and per-symbol requests where bulk fields suffice |
| Medium | `avanza_search_stock`: enriches up to three times the output limit before trimming | Trim before enrichment; optional quote enrichment with currency provenance retained | Fewer enrichment calls |
| Medium | Quotes/index/scalp baskets: weak schema bounds, duplicate IDs, sequential enrichment | Schema caps, deduplication, selected enrichment; safe bounded scheduling | Deduplication/omission reduce calls; concurrency only reduces latency |
| Medium | TradingView heatmap/custom lists: broad collection before local limiting; large list inventory | Provider-side filters/adaptive fetching, list summary, fields and explicit pagination | Provider-dependent; partial collection must be reported |
| Medium | `data_source_status`: small output but several sequential provider probes, including Zacks analysis | Selected-source probes or timestamped cached health | Fewer provider calls; distinguish configured from verified healthy |

Portfolio/stop/order display aliases also duplicate machine-readable fields in
full responses. Protection/verification summaries can deduplicate repeated
rows, but all errors, affected identities, policy, exclusions and completeness
must remain explicit. Financial attribution proof universes must not be sampled
to claim completeness. FMP/Polygon/SEC/FRED defaults are bounded; lower FMP/SEC
limits are local, while Polygon/FRED limits can reach upstream. Identity,
courtage, fee and authentication status calls are comparatively small.

An offline 50-quote transport example showed compact JSON reducing text bytes
by about 39% and local MCP wire bytes by about 25%, without removing fields.
That is a synthetic byte measurement, not a measured token or billing reduction.

## Safety And Measurement

Keep mutation validation/readback fields and all authority gates intact. A
summary, sampled chart, paginated list, or omitted section must identify its
scope and returned/total counts, omissions, truncation and freshness. Unknown
source reads remain unknown; fewer visible errors cannot mean stronger safety.

Benchmark request counts, fetched/returned rows, elapsed time and serialized
JSON bytes separately using synthetic fixtures. Never publish account IDs,
broker snapshots, raw private payloads, session files, or credentials as
performance examples.
