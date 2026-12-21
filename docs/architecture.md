# Architecture

This project is intentionally small and explicit.

## Surfaces

- `avanza_cli.py` is the single user-facing entry point: a thin shim over the `avanza_mcp` package. It provides scriptable console subcommands, the Textual terminal UI via `python avanza_cli.py tui`, and the Web UI via `python avanza_cli.py web` (the two UIs are mutually exclusive per checkout, enforced by `.avanza_ui.lock`).
- `python avanza_cli.py mcp` is a provider-neutral stdio MCP proxy. It forwards calls to the authenticated UI's localhost bridge. `--review-only` restricts the catalog and checks requests without creating a separate login.
- `python avanza_cli.py review` is an offline report command. It consumes pinned evidence and can produce a private handoff for fresh validation through MCP. It cannot refresh broker data or authorize a trade.

## Package layout

The implementation lives in the `avanza_mcp` package:

- `core/` — the UI-agnostic **trading kernel** (`TradingKernel`): tenant
  sessions, caches, MCP bridge lifecycle and tool dispatch, snapshot
  providers, trading submission bodies, and refresh workers. Both front-ends
  are views over this kernel; `avanza_mcp.core` never imports `textual`
  (guard-tested). Hosts customize via seams (`write_log`, `write_mcp_log`,
  `on_state_changed`, `call_from_thread`, ...).
- `web/` — the FastAPI Web UI: token/cookie/CSRF auth, optional expiring
  hash-only browser trust, REST + WebSocket API
  over the kernel, and the no-build Vue 3 frontend under `web/static/`.

- `config.py` — constants, session/log file paths, choice tables, external URLs
- `models.py`, `utils.py`, `auth.py`, `stoploss_rules.py` — shared dataclasses, generic helpers, credentials/1Password/connect, stop-loss validation rules
- `rendering.py`, `records.py`, `market_data.py`, `paper.py`, `avanza_ext.py` — row builders and previews, payload normalization, quote/metadata/performance helpers, the paper-trading engine, private-API pokes and fee estimation
- `external/` — outbound integrations: generic HTTP (`http.py`), TradingView session and data (`tradingview_session.py`, `tradingview_data.py`), Zacks, and SEC/FRED/FMP/Polygon feeds (`feeds.py`)
- `mcp/` — the MCP tool catalog (`catalog.py`), the localhost HTTP bridge and session storage (`server.py`), and the stdio proxy (`proxy.py`)
- `core/portfolio_review.py` and `review_*.py` — fresh scoped capture, comparison, registry checks, policy and lifecycle validation, packet assembly and local reports. See the [review workflow](mcp-performance.md#deterministic-review-workflow) for the online/offline boundary.
- `tui/` — layout widgets plus the trading app (`app.py`), split across mixins: MCP snapshots, MCP bridge/dispatch, login, tenant sessions, trading actions, and data refresh
- `cli.py` — subcommands, argument parser, and `main()`

Within the package, functions that tests monkeypatch are always called through their defining module (`module.name(...)`, never `from module import name`), so a single patch point works everywhere.

The console and UI surfaces call `avanza-api` directly. MCP uses the UI-owned authenticated client through a local bridge so credentials and TOTP remain handled by the TUI or Web UI.

## Provider-Neutral Agent Context

`AGENTS.md`, `CLAUDE.md`, and `GEMINI.md` are symbolic links to
`INSTRUCTIONS/PROVIDER_ENTRYPOINT.md`. This prevents provider instructions from
drifting. The ignored local `INSTRUCTIONS/SESSION_HANDOFF.md` carries explicit
work-in-progress state between clients, while Git, the existing private ledgers,
runtime files, and logs remain authoritative in their original locations.

The MCP proxy accepts newline-delimited and legacy `Content-Length` stdio
framing. It negotiates initialized MCP protocol revisions and implements the
stateless discovery path for newer clients. See `docs/clients.md` for the
supported revisions and client registration commands.

Transaction history retrieval (`avanza_transactions`) is exposed on CLI and MCP as a read-only path for audit/review workflows (executed orders by default, optional broader transaction types, date filters, and an explicit `include_raw` payload for evidence preservation). Normalized and raw transaction rows are filtered to the requested exact account; the raw broker envelope structure is preserved while its transaction array is scoped and the response records source/returned/foreign-row counts. Runtime capability fingerprints must confirm raw support before a historical raw-source gate can close.

## Asset Preview Data Boundary

The Web UI `Asset preview` and MCP `avanza_instrument_chart_bundle` use a
shared read-only bundle contract: `instrument`, `chart`, `events`, `levels`,
`sources`, `coverage`, and `warnings`. Inputs identify an Avanza `orderbook_id`
or exchange-qualified `tv_symbol`, with `period=ONE_MONTH`, `resolution=DAY`,
and `include_private_markers=false` by default. `account_id` and
`tenant_session_id` are optional for instrument-only requests; private
overlays require explicit valid account/tenant scope and verified Avanza
instrument identity. Neither entry point routes to order or paper mutations.

Native `chart` data is Avanza OHLC. Event markers retain provenance and
confirmed/estimated status; source gaps remain explicit instead of implying
complete calendar coverage. Future events use a separate timeline, not future
price bars. Opt-in private events are exact-account executed BUY/SELL and
posted dividend payments. Available absolute stop prices are separate
`levels`; percent-only triggers are not guessed into absolute prices. Chart
price change is not account P&L or dividend-inclusive total return.

The optional TradingView embed is an external provider view, not another
rendering of Avanza data. Only public symbol configuration belongs in the
embed; private account events, stop overlays, broker credentials, and session
tokens remain local. The instrument contract carries symbol and full-chart
URLs when a qualified symbol is available. A TradingView-only symbol may
embed without an Avanza map; ticker similarity is not identity evidence.
Widget data permissions are independent of paid TradingView plans, and the
embed does not inherit private custom Pine indicators or personal chart
layouts. See TradingView's [data FAQ](https://www.tradingview.com/widget-docs/faq/data/)
and [widget FAQ](https://www.tradingview.com/widget-docs/faq/general/).

## Credentials

Credentials are entered at runtime. Password and TOTP fields are masked and must not be committed or pasted into issue logs, transcripts, or documentation.

## Trading Safety

The [strategy-review contract](strategy-governance.md) includes both
implemented checks and policy obligations. Campaign audits compare held
and projected inventory with the frozen floor and check cumulative gross
sales. Structural checks alone cannot prove economic restoration, a current
investment decision or a complete order history.

Position-protection contract revision
`2026-09-12.position-protection-v2` adds closed, expiring no-stop decision
evidence, dated broker-capability evidence for `NON_STOP_ELIGIBLE`, and exact
strategy SELL target/retained-core Antal. The registry remains version `1` so
legacy rows load, but missing new evidence stays fail-closed and is never
inferred from prose. Runtime reconciliation compares every active SELL target
to the same orderbook's exact live Antal; undercoverage, overcoverage, and a
token SELL without a calibrated target all require review. The bridge only
previews and persists local metadata. It cannot synthesize a broker order,
protected Antal, or mutation authority.

Read operations may run after login. Mutating operations must remain explicit:

- dry-run by default where practical
- live order and stop-loss placement require an explicit confirmation action
- live edits/deletions require explicit confirmation
- MCP starts read-only; the UI's `R/W` switch must be enabled before live MCP mutations are accepted
- live MCP mutations require paper mode off and an in-memory grant for the actual request's exact `(tenant_session_id, account_id)` pair, independently of UI selection
- live MCP mutations also require `confirm: true` in the tool arguments
- stop-losses are trigger-based controls, not guaranteed fills through after-hours, pre-market, halted, or fast-gap markets
- Avanza Stop-loss and Limit-on-Close are unavailable during its U.S. pre-market and after-hours windows; extended-hours orders require an explicit session selector and must fail closed while the MCP contract cannot represent and read it back
- catalyst gap risk must be handled through explicit sizing, trim, sell, hedge, or hold-and-accept decisions before relying on stop-loss rows

Future order placement features should follow the same pattern.

### MCP Authorization Boundary

The status and snapshot contracts expose the effective mode as
`paper_trading_enabled` and capability as `paper_supported`. Neither signals
an authorized account. Normalized orders are account-scoped; the original
provider envelope is available only as an explicit diagnostic. A failed
read must not turn a prior working order into evidence of an empty book.

The UI order cache belongs to one tenant and account. A failed background
read invalidates the affected view without replacing another tenant's rows.
Local paper orders and stops are separate from live orders. Direct CLI
orders do not use the UI's paper ledger.

The kernel owns account-scoped live grants shared by the TUI, Web UI and MCP
dispatcher. Selected-account enable/disable changes only the target pair.
Web enable-all grants only the current authenticated logged-in account set
across loaded sessions, not a persistent all-account policy. New/future
accounts and sessions start blocked; re-authentication and expiry clear the
affected session's grants. Logout removes them and restart starts with none.
The Web revoke-all action and MCP R/W off clear grants globally.

`avanza_live_session_authorize` and `avanza_live_session_revoke` retain their
existing names but address one account, with `account_id` defaulting to the
selected account. Duplicate account IDs across sessions require explicit
`tenant_session_id`. The dispatcher resolves and checks the actual target
pair rather than borrowing the visible account's grant. This applies to all
live broker mutation tools, including holder-wide courtage changes requested
through one account.

Web `POST /api/mcp/live-trading` accepts `scope: "account"` with explicit tenant
and account IDs, or `scope: "all"`, plus boolean `enabled`. Enable requires
`acknowledge: true` and R/W. Successful enable commits grants and paper-mode OFF
atomically; rejected requests change neither. Inline controls use friendly
account names, enabled/total counts and mixed status without a popup. Each live
MCP mutation still requires `confirm: true`; no compatibility tool layer is
added. MCP grant controls do not govern manual UI order submission, whose
review and typed `PLACE` confirmation remain unchanged.
