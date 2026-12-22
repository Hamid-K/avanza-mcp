# Operations

All commands below may be run with `uv run` when using the `uv` workflow.
Example: `uv run python avanza_cli.py tui`.

## avanza-api Pin

The runtime pins `avanza-api` to reviewed upstream commit `16b6e260`
(reporting package version 16.2.0), replacing the former `>=16.1,<17` range.
The required part corrects regular-order placement and cancellation to
`/_api/trading/order-entry/order/new` and
`/_api/trading/order-entry/order/delete`. The same upstream commit also
adds insider-transactions support and changes `get_insights_report` to accept
multiple account IDs through POST with a revised response model. This
repository currently calls neither collateral API; re-audit those changes
before adopting either surface.

## Agent Boundary

- The active **developer agent**, regardless of provider, is code-focused.
- If a request is about live/paper trade execution, order placement, or stop-loss mutation, the developer agent must refuse and redirect to the dedicated **Trader agent**.
- Use this agent for implementation, debugging, testing, and documentation updates only.
- Repository edits require explicit current-thread user approval for the
  specific change. Monitoring, diagnosis, testing, committing, or a standing
  task objective is not edit approval; state the intended files and scope
  before editing.

## Shared Agent Context

Codex, Claude Code, and Gemini CLI resolve their repository entry points to
`INSTRUCTIONS/PROVIDER_ENTRYPOINT.md`. Use the ignored local
`INSTRUCTIONS/SESSION_HANDOFF.md` to transfer explicit work state between
clients. Full registration and switching steps are in `docs/clients.md`.

## Trading Assistant Context

For explicitly assigned trading-assistant sessions, follow the
[private context index](../INSTRUCTIONS/PROVIDER_ENTRYPOINT.md#review-context-index)
before analysis, including current mandates and the active schedule.
`INSTRUCTIONS/WARMUP.md` is a startup prompt, not a substitute for that
context. In OMP use [guarded startup](clients.md#guarded-startup-in-omp).

The `INSTRUCTIONS/` folder is kept visible in git, but its private contents are ignored. `INSTRUCTIONS/MEMORY.md` is historical context only. It must not be used as current account state. Always verify Avanza MCP health, selected account, live holdings, open orders, active stop-losses, and transactions before drawing account-specific conclusions.

## Login

The tools prompt for:

- Avanza username
- Avanza password
- current TOTP code

The password and TOTP prompts are masked. The TUI clears secret fields after a successful login.

TradingView authenticated session cookies are stored in macOS Keychain by default when available (`security` CLI), with metadata in `.avanza_tradingview_session.json`. Set `AVANZA_TV_SESSION_BACKEND=file` to force dotfile-only storage.

As an alternative, use 1Password CLI integration:

```bash
python avanza_cli.py portfolio summary --onepassword-item Avanza --onepassword-vault Private
```

The item must contain username and password fields and a one-time password field. The script runs `op item get ITEM --format json` for username/password and `op item get ITEM --otp` for the current TOTP code. 1Password authorization is handled by the local 1Password app/CLI; the tool does not persist the returned secrets.

## Portfolio

Use the CLI for human-readable terminal output:

```bash
python avanza_cli.py portfolio summary
python avanza_cli.py portfolio positions
```

Use the TUI for a table view:

```bash
python avanza_cli.py tui
```

After login, the TUI hides the credential screen and loads the trading workspace. Use the account selector in the top bar to switch accounts. The position and stop-loss/open-order tables are filtered to the selected account and refresh live every 5 seconds. Use `Reload TUI` in the top control bar to hard-restart the app process with the same CLI arguments so local code changes are reloaded without manual quit/relaunch.
Use `Login extra account` to add additional authenticated Avanza sessions. Switch sessions from the session selector; account list and table data follow the active session. Inactive sessions refresh their cached positions, stop-losses, and open orders in the background, so the visible TUI should not flicker through other accounts just to keep them fresh.

An unavailable order view is not an empty book. On Web `GET /api/orders/open`,
`available: false` means `items: null`. `last_success_at` is historical or
null if no read succeeded. Only `available: true` with `items: []` reports
no regular orders for that account. Check `fund_orders_available` separately.
Switching logins does not turn a failed refresh into a successful one.

The top-left app label includes the running version (`Avanza vX.Y.Z`) so the active build is always visible during trading sessions.
The bottom status bar includes an automatic GitHub release check; if your build is outdated it flashes an update warning. Set `AVANZA_UPDATE_CHECK_ENABLED=0` to disable, or `AVANZA_GITHUB_REPO=owner/repo` to change the repository source.

## Stop-Loss

List open stop-loss orders:

```bash
python avanza_cli.py stoploss list
```

Dry-run a trailing stop-loss before placing it:

```bash
python avanza_cli.py stoploss set \
  --account-id ACCOUNT_ID \
  --order-book-id ORDER_BOOK_ID \
  --trigger-type follow-upwards \
  --trigger-value 5 \
  --trigger-value-type % \
  --order-type sell \
  --order-price 1 \
  --order-price-type % \
  --volume 10
```

Add `--confirm` only after reviewing the request.
If `--valid-until` is omitted, `avanza_cli` auto-fills the longest currently allowed date (today + 90 days).
If `--order-valid-days` is omitted, `avanza_cli` uses the current Avanza-safe default (`1`).
Stop-loss previews now show trigger validity, triggered-order valid days, and derived triggered-order expiry (`if triggered today`).
For live non-SEK/foreign instruments, `order_valid_days > 1` is blocked to prevent Avanza `Ogiltigt giltighetsdatum` trigger failures.

### Gap and Catalyst Limits

Stop-losses are trigger-based controls, not guaranteed exits. A `FOLLOW_UPWARDS` sell stop with `Kurs 99%` can be useful in normal trading because it avoids accepting a price far below the trigger, but the same tight `Kurs` can fail, remain unfilled, or show `ERROR` when price gaps through the trigger after hours, before open, during a halt, or in a fast market.

For holdings with earnings or another binary catalyst before the next tradable session, review event risk separately from ordinary stop coverage:

- exact report or catalyst timing,
- current quote freshness,
- current exposure and `Antal`,
- active sell-stop `Antal`,
- every `Max ned / Kurs` pair,
- stop status and any `ERROR` rows,
- whether to reduce before the event, hold and accept gap risk, or avoid new exposure.

Treat stop-loss rows with status `ERROR` as unprotected until they are verified and replaced or deleted after explicit authorization. Lower `Kurs` values may improve fill probability but accept worse execution and still do not guarantee a fill.
If `ERROR` shows `Ogiltigt giltighetsdatum`, the generated triggered-order validity was invalid. Replace with `order_valid_days=1`.

In the TUI, the largest account by total value is selected after login. The account panel shows total value, buying power, status, and profit in colored metric cards. The P/L metric cycles through `1D P/L`, `1W P/L`, `1M P/L`, `1Y P/L`, and `Total P/L` when clicked, with SEK and % values colored separately. The top-right panel shows current time with seconds and a weekday OMXS open/close countdown. The stocks table has a distinct header row and includes a real-time quote indicator: green dot for real-time, yellow dot for delayed or unresolved status. If the position payload does not include that flag, the TUI resolves it from Avanza market/orderbook/instrument details and caches it per order book for five minutes. The order ticket searches as you type by stock name, ticker, or ISIN, and searched symbols stay selected during live portfolio refreshes. `Review Only` validates and logs the request without creating a paper or live order; the submit button follows the `Paper` tick box. Buy/sell side cells are color-coded green/red. The stop-loss/open-orders list and Active Trades panel include a cancel column; paper cancellation is local, while live Avanza cancellation opens a confirmation ticket that requires typing `CANCEL`. Click any table column header to sort by that column; click the same header again to reverse the order. Stop-loss trigger and order price values are labeled with `SEK` or `%`, and the positions/activity divider, Active Trades divider, and order/stop-loss ticket edge can be dragged to resize panes. Selected table rows are restored after live refreshes when the row still exists.

## Regular Orders

List open orders:

```bash
python avanza_cli.py orders list
```

Dry-run a regular buy/sell order:

```bash
python avanza_cli.py orders set \
  --account-id ACCOUNT_ID \
  --order-book-id ORDER_BOOK_ID \
  --order-type buy \
  --price 100 \
  --valid-until 2026-05-28 \
  --volume 10 \
  --condition normal
```

Delete an order:

```bash
python avanza_cli.py orders delete \
  --account-id ACCOUNT_ID \
  --order-id ORDER_ID
```

## Transactions History

List executed orders history (BUY/SELL default):

```bash
python avanza_cli.py transactions list
```

Pull broader history:

```bash
python avanza_cli.py transactions list --all --max-elements 5000
```

Filter by account/date/types:

```bash
python avanza_cli.py transactions list \
  --account-id ACCOUNT_ID \
  --from 2026-01-01 \
  --to 2026-05-01 \
  --types BUY,SELL,DIVIDEND
```

When an exact `--account-id` is supplied, both normalized output and any
`include_raw` evidence payload are scoped to that account. The raw envelope
retains its broker structure, but unrelated or unidentified transaction rows
are removed and the MCP response reports the source, returned, foreign, and
unidentified row counts under `raw_scope`. Do not treat a raw response without
an exact account scope as account-specific audit evidence.

## Web UI

`python avanza_cli.py web` serves the browser trading console on
`127.0.0.1:8787` (`--port` to change, `--no-browser` to skip auto-open).
Pair a new browser using the access token printed at startup (also in
`.avanza_web_session.json`). Remembered browsers skip that prompt across restarts
on the same port for 30 days. `Forget Browser` revokes trust; hashes only are stored
in ignored `.avanza_web_devices.json` with owner-only permissions. Then add Avanza sessions
from the browser. The Web UI and the TUI are mutually exclusive per
checkout — `.avanza_ui.lock` enforces one at a time. Both manage the same
MCP bridge and `.avanza_mcp_session.json` contract, so MCP clients work
identically against either. Full details: `docs/web.md`.

The Web UI includes a `Research candidates` section next to `TradingView
lists`. It calls `/api/recommendations/stocks` and assembles a bounded,
read-only candidate list from TradingView movers/technicals and Zacks
rank/analysis summaries, with optional FMP enrichment when `FMP_API_KEY` is
configured. Treat it as research input only; it never authorizes or places
orders.

The Web UI also has a full-page `Stop-Losses` view next to Orders and
Transactions. It lists configured live and paper stop-losses with account,
stock, trigger, order, validity, edit, and guarded cancellation actions. The
login modal can remember 1Password CLI profiles for primary and extra-session
logins; it stores only the 1Password item name, optional vault, and display
label in browser local storage, never the Avanza password or TOTP. `All Saved`
is the default 1Password saved-profile choice and logs in profiles sequentially,
with separate results and no visible account switching. A single profile or exact
expired session can still be logged in independently. Browser trust is separate
from broker login and never persists live trading authorization.

### Asset preview and chart bundles

The Web UI `Asset preview` and MCP `avanza_instrument_chart_bundle` share a
read-only instrument view. Inspect native Avanza OHLC prices with available
date markers, review the separate event timeline, or choose the optional
TradingView embedded view. Click the TradingView symbol or full-chart link
to open the corresponding external page. Neither surface creates, edits, or
cancels broker or paper orders, or grants trading authority.

The bundle accepts:

| Input | Default / meaning |
|---|---|
| `orderbook_id` | Optional Avanza order-book ID; supply this or `tv_symbol`. |
| `tv_symbol` | Optional exchange-qualified TradingView symbol, for example `NASDAQ:AAPL`; supply this or `orderbook_id`. |
| `period` | `ONE_MONTH`, using the supported chart period choices. |
| `resolution` | `DAY`, using the supported chart resolution choices. |
| `include_private_markers` | `false`; opt in only with explicit valid account/tenant scope. |
| `account_id` | Optional for the instrument-only view; exact account scope for requested private markers. |
| `tenant_session_id` | Optional explicit authenticated-tenant routing; must match the account when supplied. |

Example instrument-only MCP arguments:

```json
{
  "tv_symbol": "NASDAQ:AAPL",
  "period": "ONE_MONTH",
  "resolution": "DAY",
  "include_private_markers": false
}
```

The response separates `instrument`, `chart`, `events`, `levels`, `sources`,
`coverage`, and `warnings`. Instrument metadata includes TradingView symbol
and full-chart URLs when an exchange-qualified symbol is available. `chart`
contains native Avanza OHLC history when a verified Avanza order book is
available; `events` retains event dates, provenance, and confirmed/estimated
status; `levels` holds available absolute stop levels. Source failures,
missing mappings, partial history, and unavailable event coverage remain
visible in `sources`, `coverage`, and `warnings`, not implied complete data.

`chart.resolution` is the effective provider interval, while
`chart.requested_resolution` preserves the request and
`chart.available_resolutions` lists canonical provider choices (empty when
unknown). A provider fallback is reported rather than presenting daily bars
as intraday data. The Web UI keeps period/interval and layout sizes locally,
provides graph-width/height resizing and maximize/restore, and places bounded
Activity/MCP logs below the graphs.

Private overlays are opt-in and require an explicit valid exact-account scope
within the authenticated tenant and a verified Avanza instrument identity.
Executed BUY/SELL markers are fills, not pending orders. Dividend-payment
markers are posted account cash events, not an inferred ex-dividend date or
future entitlement. Absolute stop levels are read-only configured prices,
not guaranteed execution prices; percent-only trailing triggers do not become
absolute levels without an authoritative price. Never mix another account's
events or borrow a selected account to complete an unspecified scope.

Public event coverage is best effort, not a complete earnings, dividend, or
corporate-action calendar. The public fetch currently supplies TradingView's
last and next earnings dates when available. An estimated date remains estimated; a sourced
date does not by itself prove issuer confirmation. Future events appear on
the separate timeline instead of fabricated future price bars. Price change
is not account P&L or dividend-inclusive total return.

Native chart bars use Avanza data; local event markers retain their own source
provenance. The optional TradingView widget is a separate provider view: it
uses TradingView data, not Avanza OHLC or private account overlays.
The embed requires a browser supporting credentialless iframes; other browsers
retain the native chart and external TradingView links rather than passing cookies.
TradingView-only symbols may embed without an
Avanza map; no cross-mapping is fabricated from ticker similarity. Widget
availability and delays depend on TradingView's supported symbols and data
permissions. A paid plan does not upgrade widget entitlements or provide a
paid market-data API. See TradingView's [data FAQ](https://www.tradingview.com/widget-docs/faq/data/).
Private custom Pine indicators and saved personal layouts are not inherited
by the widget; the full-chart link opens the separate TradingView site with
its own browser session. See the [widget FAQ](https://www.tradingview.com/widget-docs/faq/general/).


## MCP Mode

### Register and run the MCP server

1. Start the TUI and log in:

```bash
python avanza_cli.py tui
```

2. Enable the `MCP` tick box in the TUI. This starts a localhost bridge that reuses the authenticated Avanza client and writes `.avanza_mcp_session.json`. By default, the ephemeral bridge token is stored in macOS Keychain (`security` CLI) and the dotfile stores metadata/connection details; if keychain is unavailable it falls back to file storage. Set `AVANZA_MCP_SESSION_BACKEND=file` to force dotfile-only storage.

3. Register the provider-neutral stdio command with Codex, Claude Code, or
   Gemini CLI:

```bash
uv run --project /ABSOLUTE/PATH/TO/avanza-mcp \
  python /ABSOLUTE/PATH/TO/avanza-mcp/avanza_cli.py mcp
```

   Use the client-specific registration commands in `docs/clients.md`.

4. Start or reload the selected MCP client. It should run:

```bash
python avanza_cli.py mcp
```

The MCP proxy exposes account, portfolio, regular buy/sell order, stop-loss,
paper-trading, and stock-search tools. MCP starts read-only. Live mutations
require MCP `R/W`, paper mode off, authorization for the request's exact
`(tenant_session_id, account_id)` pair, and `confirm: true` on each call.
Monetary stop-losses require an explicit broker-derived currency with
`currency_verified=true`; market/country inference remains review-only.
Dry-run previews do not require R/W or a live grant. MCP tool activity is logged
in the UI's MCP console.

Multi-session MCP behavior:
- `avanza_sessions` lists loaded tenant sessions.
- `avanza_select_session` switches active tenant context.
- Account/session-context `avanza_*` tools accept optional `tenant_session_id` for explicit tenant routing.
- `account_id` auto-routes only when one tenant session owns that account. If an account ID appears in multiple sessions, provide `tenant_session_id` explicitly; an ambiguous target is rejected.
- Paper-ledger tools reserve `session_id` for paper strategy sessions; use `tenant_session_id` there for explicit tenant scoping.

### Account-scoped live authorization

Live grants are keyed by `(tenant_session_id, account_id)` and held only in
memory. The selected-account control enables or disables only that pair, not
every account owned by the tenant. The Web enable-all control enables all
currently authenticated logged-in accounts across loaded sessions. It does
not authorize future sessions, newly discovered accounts, or expired logins.
The UI shows friendly account names, enabled/total counts, and mixed status
when only some accounts have grants.

Web enable requires R/W and explicit `acknowledge: true`, with no UI popup.
Successful Web enable turns paper mode off atomically with granting permission;
failed validation changes neither. The MCP authorize tool does not change
paper mode. `avanza_live_session_authorize` and `avanza_live_session_revoke`
retain their tool names but operate on one account.
Their optional `account_id` defaults to the selected account. Supply exact
tenant/account IDs for unattended calls, especially when duplicate account IDs
exist across sessions. Authorization is checked against the actual request
target even if a different account is selected in the UI.

Revoking one account leaves other grants intact. The Web revoke-all control
and MCP R/W off clear all grants globally. Re-authentication or expiry clears
all grants belonging to the affected session; logout removes them, and restart
starts blocked. Selection changes, saved profiles and browser trust cannot
inherit or restore a grant. Read `avanza_status` or `avanza_capabilities` for
the exact account before and after changing its permission.

The Web `POST /api/mcp/live-trading` request uses `scope: "account"`, explicit
`tenant_session_id` and `account_id`, boolean `enabled`, and
`acknowledge: true` to enable. `scope: "all"` with boolean `enabled` enables the
current authenticated set or revokes all; enabling also requires
`acknowledge: true`. See [Web endpoint examples](web.md#endpoint-overview).
These toggles govern MCP mutations only. Manual UI live placement retains
typed `PLACE` and its existing review flow; the account-grant toggle does not
replace or govern that path.

Status, capabilities and live snapshots distinguish support (`paper_supported`)
from the actual mode (`paper_trading_enabled`). The ambiguous `paper_trading`
field is no longer used on these surfaces. An account grant is separate
from both. A reviewed runner must preflight, revoke and verify the same
tenant/account pair for every attempted action, including unsuccessful ones.

`refresh: true` on ongoing orders and live snapshots rereads the account
collections. A missing fund collection is unavailable, not an empty list.
Regular orders expose `ordered_volume`, `filled_volume` and `remaining_volume`;
unknown is not zero. Raw order envelopes are login-wide diagnostics only:
opt in explicitly with `include_raw`, and never count the envelope as the
selected account's normalized inventory.

### Available MCP tools

| Tool | Purpose |
|---|---|
| `avanza_status` | Show UI-managed MCP bridge status, selected account, account-scoped live grants/counts, and current safety mode. |
| `avanza_capabilities` | Return consolidated MCP safety/capability status for automation loops (paper/live guards, exact account context and grants, and tool availability). |
| `avanza_live_session_authorize` | Grant live MCP permission for one tenant/account pair; `account_id` defaults to the selected account. Requires R/W and `acknowledge: true`; live mutations still require paper mode off and `confirm: true`. |
| `avanza_live_session_revoke` | Revoke only one tenant/account pair's live MCP grant; `account_id` defaults to the selected account. Other account grants remain unchanged; use the Web revoke-all control or R/W off for global revocation. |
| `avanza_accounts` | List Avanza accounts currently visible to the authenticated TUI session. |
| `avanza_sessions` | List loaded authenticated Avanza tenant sessions in the running TUI. |
| `avanza_select_session` | Switch active MCP/TUI tenant session context. |
| `avanza_select_account` | Safely switch MCP or TUI selected account context. |
| `avanza_courtage_class_get` | Read the logged-in account holder's current courtage class and available choices for an explicit account. |
| `avanza_courtage_class_set` | Preview or explicitly confirm an account-holder-wide courtage-class change, with post-change readback. |
| `avanza_venue_state` | Read-only U.S. venue-state evidence for one exact account, instrument and side, with separate calendar, broker and halt findings, provenance and a fail-closed regular-order readiness result. |
| `avanza_account_performance` | Read Avanza account performance/development for the selected or supplied account_id over a chosen period. |
| `avanza_instrument_chart` | Read authenticated daily or intraday Avanza OHLC history for one order book; read-only analysis input. |
| `avanza_instrument_chart_bundle` | Read-only asset-preview bundle: native Avanza OHLC, available dated events, coverage/warnings, TradingView symbol/chart URLs, and opt-in exact-account execution/dividend markers and absolute stop levels. |
| `avanza_account_cost_attribution` | Replay scoped trades using native execution IDs. Only verified SEK amounts enter cost scenarios; unconverted turnover and missing commissions remain explicit. |
| `avanza_frozen_holdings_attribution` | Reconstruct a frozen starting-holdings path from authenticated daily prices and account history; read-only and fail-closed on missing identity, prices, cash events, or truncated history. |
| `tv_scrape_symbol_analytics` | Fetch TradingView symbol analytics and technical recommendation barometers from public scanner data. |
| `tv_scrape_symbol_full` | Fetch rich TradingView symbol payload (scanner analytics + technical labels + symbol profile metadata) in LLM-friendly JSON. |
| `tv_auth_session_start` | Open TradingView login page in browser and show session setup instructions for authenticated MCP usage. |
| `tv_auth_session_set` | Persist TradingView session cookie for authenticated tv_auth_* MCP tools. |
| `tv_auth_session_login_auto` | Open instrumented browser, let user log in normally, and automatically capture/save TradingView session cookies. |
| `tv_auth_session_status` | Show saved TradingView authenticated session status used by tv_auth_* tools. |
| `tv_auth_session_clear` | Delete saved TradingView authenticated session cookie. |
| `tv_auth_symbol_analytics` | Fetch TradingView symbol analytics in authenticated mode (inherits account entitlements from supplied TradingView cookie/session). |
| `tv_auth_symbol_full` | Fetch rich TradingView symbol payload in authenticated mode (scanner analytics + technical labels + profile metadata + entitlement context). |
| `tv_preopen_symbol_snapshot` | Return a compact TradingView pre-open/extended-hours snapshot for one symbol. |
| `tv_preopen_batch_snapshot` | Return TradingView pre-open snapshots for a symbol list with per-symbol error isolation. |
| `tv_scrape_heatmap` | Fetch TradingView market heatmap rows with exchange, OTC, liquidity, market-cap, price, and sort filters. |
| `avanza_tv_preopen_portfolio_bundle` | Read-only bundle that merges Avanza portfolio state with TradingView context; exact SELL targets are optional and never inferred from full holdings. |
| `tv_auth_watchlist` | Best-effort TradingView watchlist monitor in authenticated mode (cookie/session required for private list context). |
| `tv_auth_custom_lists` | Load authenticated TradingView custom tracking lists and rows from your TradingView profile session. |
| `zacks_scrape_symbol` | Fetch Zacks rank via quote-feed and scrape symbol/report pages for Earnings ESP plus visible analysis text (best effort; HTML may be blocked). |
| `fmp_analyst_recommendations` | Fetch analyst recommendation history for a symbol from Financial Modeling Prep (requires FMP API key). |
| `polygon_analyst_insights` | Fetch analyst insights/ratings for a symbol from Polygon Benzinga feed (requires Polygon API key). |
| `sec_filings_recent` | Fetch recent SEC EDGAR filings by ticker or CIK (official SEC data). |
| `fred_series` | Fetch FRED macro observations (requires a free FRED API key via FRED_API_KEY or api_key input). |
| `data_source_status` | Return current health, freshness, and safety flags for Avanza, TradingView, Zacks, FMP, Polygon, SEC, and FRED source integrations. |
| `signal_context_bundle` | Build a compact cross-source signal bundle (TradingView technicals + SEC filings + optional Zacks/FMP/Polygon + optional FRED macro). |
| `avanza_portfolio` | List portfolio positions, optionally filtered by one instrument and compact mode. |
| `avanza_stoplosses` | List stop-loss orders with durable strategy intent and missing/mismatch metadata audit, optionally filtered by instrument, side, status, and compact mode. |
| `avanza_stoploss_strategy_audit` | Refresh active broker stops and verify that each exact row reloads with matching durable local strategy metadata. |
| `avanza_stoploss_strategy_register_batch` | Dry-run or atomically register reviewed intent for exact active broker rows; changes only the local registry, never Avanza. |
| `avanza_portfolio_review` | Capture a fresh scoped booking window. Use `view=summary` for workers, `view=changes` for repeats or `pin_capture=true` on the standard proxy for a private full capture. |
| `avanza_review_registry` | Describe or check exact registry and campaign proposals without confirmation or writes. See [registry checks](mcp-performance.md#registry-and-campaign-checks). |
| `avanza_review_price_path` | Observe completed daily price paths against recorded stages. Unknown provenance, service or chronology blocks conclusions. |
| `avanza_validate_review_packet` | Recheck a packet and optional verdict against fresh observations and a remembered receipt. Standard stdio also [prepares scoped order handoffs](mcp-performance.md#on-demand-order-review). Never submits, authenticates the reviewer or authorizes trading. |
| `avanza_review_evidence` | Fresh exception index or compact details for up to 20 books. Use the exact tenant/account pair. Not a governance checkpoint. |
| `avanza_position_strategy_audit` | Audit exact holdings/stop/order exposure and reviewed plans, optionally restricted with `orderbook_id(s)` and `compact`; source ages and cached-monitoring status are explicit, and scoped success is never account-wide governance authority. |
| `avanza_position_strategy_register_batch` | Register reviewed plans against exact holdings and orders. A campaign refresh may verify order changes or BUY-only fills; a charged campaign sale needs a verified `campaign_transition`. Neither path resets sale limits. |
| `avanza_position_strategy_reconcile_pending` | Reconcile a stale position or an existing pending plan against native fills and current stops. Record an uncovered residual as pending, or an exactly covered post-sale residual as calibrated. Confirm with the preview fingerprint; private metadata only. |
| `avanza_position_strategy_complete_pending` | Record an independently verified stop-only repair for one mixed-history pending position. Does not place or authorize any order or certify the account. |
| `avanza_position_strategy_reconcile_campaign` | Standard profile: preview or record frozen-campaign reconciliation. A confirmed record remains `REPAIR_REQUIRED`. For read-only replay use [the registry check](mcp-performance.md#registry-and-campaign-checks), not this tool. |
| `avanza_position_strategy_retire` | Preview or archive one exact closed-book plan and preserve its complete preimage and history. Requires independent final SELL and zero-exposure evidence. Private metadata only. |
| `avanza_position_campaign_baseline_register` | Initialize immutable campaign limits from a fresh holding, or use `pending_review_fingerprint` to replay the original pre-sale holding and charge subsequent gross sales. Confirm atomically against fresh evidence. |
| `avanza_open_orders` | List live open/pending regular orders, optionally filtered by instrument, side, or status. |
| `avanza_open_orders_raw` | Debug tool for normalized open orders plus optional raw Avanza order payload. |
| `avanza_ongoing_orders` | List scoped stops, regular and fund orders, plus optional paper orders. Check `fund_orders_available` before treating a zero as evidence. |
| `avanza_transactions` | List executed orders/history with optional account/date/type/instrument filters; `include_raw` opt-in preserves the unnormalized broker payload for read-only evidence. |
| `avanza_live_snapshot` | Select a nonempty `sections` list to skip unrelated work. Omitted sections do not certify empty collections. |
| `avanza_position` | Read one account position by orderbook ID. |
| `avanza_instrument_stoplosses` | Read stop-loss rows for one instrument/account. |
| `avanza_instrument_open_orders` | Read open/pending regular orders for one instrument/account. |
| `avanza_instrument_transactions` | Read transactions for one instrument/account. |
| `avanza_instrument_state` | Read one instrument's quote, position, stops, orders, transactions, and mechanical full-holding diagnostic. |
| `avanza_protection_gaps` | Audit exact strategy SELL targets, failed SELL stops, and overcoverage without inferring a full-core exit. |
| `avanza_sold_today_buyback_state` | Report individual sales and observed same-day BUYs. A matching ticker or date does not allocate a fill. Attributed BUY stops reserve coverage but never restore units. |
| `avanza_recovery_reachability` | Audit active BUY rows for practical fixed-price distance, secondary/deep residuals, reversal-trigger width, and recovery coverage, then separately reconcile explicit governed exceptions without granting trade authority. |
| `avanza_recent_fills_needing_protection` | Review recent BUY fills; report a SELL gap only against an explicit percentage or exact strategy target. |
| `avanza_verify_no_raw_failed_orders` | Compact post-mutation check for failed/rejected open orders. |
| `avanza_verify_protection` | Verify exact strategy SELL targets; default mode checks failed SELL rows and overcoverage only. |
| `avanza_realtime_quotes` | Fetch real-time quote snapshot for selected account holdings (best with a 5s polling loop). |
| `avanza_orderbook_quotes` | Fetch arbitrary quote snapshots for supplied orderbook IDs (supports 5s polling loops for 20-50 symbols). |
| `avanza_market_movers` | Fetch Avanza market movers (gainers/losers) with optional country/market/turnover filters. |
| `avanza_index_constituents` | Fetch index constituents (default OMXS30) with optional quote/spread enrichment for building a liquid scalp universe. |
| `avanza_fee_estimate` | Estimate courtage/FX costs and break-even move, with explicit `exact=false`, modeled basis/provenance, and optional `require_exact=true` fail-closed behavior while no broker tariff preview is available. |
| `avanza_search_stock` | Search Avanza stock/order book data by name, ticker, or ISIN. |
| `avanza_paper_stoploss_set` | Create a local paper stop-loss order. |
| `avanza_paper_orders` | List local paper-trading orders and events for the selected account, or a supplied account_id. |
| `avanza_paper_positions` | List paper positions for a selected account/session, with optional active-only filter. |
| `avanza_paper_trades` | List completed paper trades (entry+exit ledger rows) for account/session. |
| `avanza_paper_session_summary` | Return P/L summary for a paper trading session/account. |
| `avanza_paper_order_set` | Create a local paper buy/sell order. |
| `avanza_paper_order_exit` | Close an open paper position by position_id or orderbook_id and create a completed paper trade entry. |
| `avanza_paper_risk_state` | Evaluate paper-session guardrails before allowing a new trade entry. |
| `avanza_scalp_watchlist_set` | Store/update a named scalp watchlist (orderbook IDs + optional labels) in local paper session state. |
| `avanza_scalp_watchlist_get` | Load a named scalp watchlist and optionally include current quotes for all members. |
| `avanza_paper_cancel` | Cancel a local paper order. |
| `avanza_stoploss_set` | Dry-run or place a stop-loss order; live MCP placement requires an auditable strategy intent and reason. |
| `avanza_stoploss_set_batch` | Place multiple stop-loss orders with per-item strategy-intent validation and final readback. |
| `avanza_order_set` | Dry-run or place a regular buy/sell order. |
| `avanza_order_edit` | Dry-run or update an existing open order (price/volume/valid_until). |
| `avanza_open_order_edit` | Dry-run or update an existing open/pending regular order. |
| `avanza_order_delete` | Dry-run or delete a regular open order. |
| `avanza_open_order_cancel` | Dry-run or cancel an existing open/pending regular order. |
| `avanza_stoploss_delete` | Dry-run or delete a stop-loss order; live deletion requires intent/reason matching the exact durable stop metadata. |
| `avanza_stoploss_edit` | Dry-run or edit an existing stop-loss (delete old + place new). |

Canonical naming note:
- use `avanza_open_orders`
- use `avanza_stoplosses`

### Courtage class

`avanza_courtage_class_get` requires `account_id` and accepts optional
`tenant_session_id`. It returns the logged-in holder's current class, eligible
choices derived from Avanza's current web-client customer-group mapping, and
whether a derivative order blocks switching. An account ID selects and verifies
the tenant; courtage is **not** independently configurable per account. Avanza
states a change affects all accounts owned by that holder, excluding joint and
power-of-attorney accounts. If the same account is visible in multiple sessions,
pass `tenant_session_id` explicitly. A joint or differently priced account is
not eligible for the mutation tool.

`avanza_courtage_class_set` requires `account_id` and `target_class` (use a
`code` returned by the read tool). Without `confirm: true` it only previews the
holder-wide change. A confirmed request requires MCP R/W, live authorization
for the requested tenant/account pair, and paper mode off. The authorization
grant is account-scoped even though the broker setting is holder-wide. Leaving
Start also requires `acknowledge_start_exit: true`; Avanza says Start cannot be reselected after
leaving it. The tool posts once, then reads the class back; if the response or
readback is ambiguous, do **not** blindly retry. Avanza can block changes when
there is a pending derivative order or a derivative fill that day. Changes
apply immediately to **new** orders; previously placed orders retain their
original class. The setting persists until changed again and is not
automatically restored after a trade. This uses Avanza's undocumented web
endpoints, so a frontend/API change must fail closed until revalidated.

Avanza's [courtage-class guidance](https://blogg.avanza.se/sa-enkelt-kan-du-vaxla-mellan-olika-courtageklasser/)
documents immediate effect, order-level class retention, and derivative
restrictions.

The private `.avanza_stoploss_strategy.json` registry persists the strategy
intent that Avanza does not retain. It is written atomically with mode `0600`,
scoped by account plus stop ID, and bound to the exact broker-row fingerprint.
Treat `MISSING`, `STALE_MISMATCH`, or `REGISTRY_UNAVAILABLE` as an audit failure:
do not infer the old intent and do not mutate that row until it is reconciled.
The registry is operational metadata only and is never trade authorization.

The private `.avanza_position_strategy.json` registry persists the reviewed
plan for every tracked account/orderbook. It records thesis, horizon, priority,
gate, and the exact aggregate holding, active-stop, and regular-open-order
exposure. `MISSING`, `STALE_MISMATCH`, or `REGISTRY_UNAVAILABLE` blocks a clean
result and mutation until reviewed. Fills and intentional order changes create
drift by design; do not silently rebaseline them. This registry is also audit
metadata only and never trade authorization.

Run `avanza-strategy-audit` after the live position/stop audits to prove that
the instrument master, account clean sheet, and private registry have complete
and identical reviewed semantics. Supply an explicit label-to-account mapping
for every account. The JSON result records exact coverage, field-level issues,
source SHA-256 hashes, `broker_mutation=false`, and `trade_authority=false`; any
nonzero exit blocks a clean result.

Use `avanza-strategy-sync` only after reviewing the reported contradictions and
choosing the later authoritative account plan. It is dry-run by default,
requires `--reason`, and verifies matching holdings plus active BUY/SELL volume
and row counts before it can write. `--confirm` atomically updates only the
clean sheet and master with account-specific semantic plans. It does not mutate
the broker or registry, and it must not be used to hide expected fill/order
drift or turn reviewed metadata into trade instructions.

After the exact position and stop audits, run
`avanza_recovery_reachability` per account. The default `8%` fixed-price band
is practical participation; `8-15%` is secondary review only, `15%+` is deep
review, and `4%` is the maximum default reversal trigger. These are review
boundaries, not universal entry settings. A deep- or secondary-only row or
unpaired `DEEP_RESIDUAL` blocks practical recovery coverage. Either design
instrument-specific reachable participation that passes every
event/risk/friction gate, or record an explicit dormant gate and leave no
misleading crash-only row as implemented recovery.

Read the mechanical and governance results separately. Raw `complete`,
`review_required`, `issue_count`, and instrument `issues` always preserve the
distance/shape finding. `governance_complete` may explain those raw issues only
through a current exact-account plan with a matching active-BUY fingerprint
that explicitly records a named exception, locked residual, secondary review,
or dormant review plus its next gate. It does not relabel the row as reachable.
Missing, stale, or contradictory plans,
`REPAIR_REQUIRED`, unclassifiable rows, and plans that still require broker
cleanup remain blocked. Neither result is placement, edit, or cancellation
authority.

### Sales, commissions and incomplete evidence

Use `sale_lots` and `same_day_buy_fills` to check chronology and exact execution
identities. `same_day_buy_fill_volume` is observational. The daily tool cannot
prove a durable allocation from a ticker, date or matching size alone.
`missing_buyback_volume` is unreserved planning volume; `economically_unrestored_volume`
does not credit pending orders. Unknown outstanding BUYs require another
read. Preserve partially filled, cancelled and missing-parent histories.

Cost replay counts distinct broker IDs even when display text matches. One
repeated ID counts once; conflicting identities block the replay. Only a
confirmed SEK amount enters SEK turnover. Check `unresolved_turnover_by_native_currency`,
`total_turnover_sek`, `total_commission_sek` and the missing-fee counts before
using a cost scenario. A fee rate is not a currency conversion. Repeated
observations of a chart day do not repeat its posted charges.

### Typed position-protection evidence

Contract revision `2026-09-12.position-protection-v2` records three exact
machine controls in the account-scoped position registry without changing its
version or touching broker state:

1. Material zero-SELL core/named exceptions require a closed, current
   `no_stop_exception_evidence` object: timezone-aware `decision_at`,
   `evidence_as_of`, `next_review_at`, and `valid_until`; a nonblank
   `gap_risk_statement`; nonempty unique `evidence_source_ids`; and one closed
   `protection_choice`. The choice is either an exact tactical slice, a wider
   calibrated core row, or a deliberate unprotected core. A protective choice
   remains `REPAIR_REQUIRED` until the required active SELL row exists.
2. Every active calibrated SELL plan requires exact
   `protection_target_antal` and `retained_core_antal`. Target plus retained
   must equal the live holding, and exact same-orderbook active SELL Antal must
   equal the target. A missing target, token SELL, undercoverage, or
   overcoverage is review-required even when some SELL volume is present.
3. `NON_STOP_ELIGIBLE` requires a closed, current capability statement with
   timezone-aware evidence/expiry and unique source IDs. Missing or elapsed
   evidence returns the position to material protection scope.

The MCP dry-run echoes these fields and confirmed registry writes persist them
for restart readback. They are review metadata only: do not count them as an
order, authorization, protected Antal, or portfolio repair. After deploying
the code, verify capability discovery reports the new contract revision before
using the fields operationally; an older running TUI remains authoritative
until the operator reloads it.

#### Pending protection is not broker protection

For an underprotected position, `avanza_position_strategy_register_batch`
accepts an opt-in `pending_protection` object only with `REPAIR_REQUIRED`.
Supply the explicit authenticated tenant and account, exact live fingerprint,
and `target_sell_antal`, `retained_core_antal`, unique `evidence_source_ids`,
timezone-aware `decision_at` and future `next_review_at`. For example, a
10-share holding with 2 active SELL shares, a reviewed SELL target of 4 and
6 retained shares has 2 shares still missing; only the 2 active shares are
broker coverage. Active plus regular-open SELLs must not exceed the target.
Do not also submit the calibrated top-level target/core or a holding exception.
An existing plan's live fingerprint and campaign constraints still apply. A
pending decision is not evidence that a broker fill or order change occurred;
use the applicable native replay path below to establish the change.

Neither elapsed review time nor a later stop placement clears `REPAIR_REQUIRED`.
Only a separate review against refreshed state can record a calibrated plan;
its normal active SELL equality rule is unchanged. Check the discovered
`position_strategy_pending_protection` feature before submitting. Read
`registry_write_committed` separately from `ok`: an honest repair record is
persisted while the account audit remains blocked. Never place an order on
the strength of pending metadata.

#### Frozen campaign reconciliation

The campaign baseline and `campaign_compliance` are separate results.
Review present holdings, projected holdings after independent regular and
conditional SELLs, and lifetime gross sale consumption. Rebuys do not restore
allowance. `target_coverage_state_counts` distinguishes absent protection
from incomplete targets. An unchanged total cannot prove that the same
reviewed regular order is still outstanding. Changing its ID, price or
validity requires a new review. Never use these findings to infer a trade.


Preview `avanza_position_strategy_reconcile_campaign` with `tenant_session_id`,
`account_id`, `orderbook_id`, `execution_ids` (every **new** booked BUY or SELL
ID exactly once, or `[]` for exposure-only drift), `protection_reason` and `next_gate`.
Do not supply fingerprints of hypothetical intermediate holdings or order rows.
The preview returns the verified fills, source hashes and current stop terms.
Already recorded fills are checked against the baseline replay, not charged
again. The remaining sale allowance is before outstanding SELL stops; those
stops must also fit the allowance and preserve the absolute floor.
An equal-sized later BUY can restore the holding but not the sale allowance.
Reconcile that round trip even if the current fingerprint is unchanged.
After a review of both stop sides, use `execution_ids: []` for a verified
same-volume stop replacement. The audit checks both sides against recorded
stop identities and execution terms. Updating a metadata timestamp alone
does not change exposure or justify another write.

A plan-text edit does not advance the native execution checkpoint. Incremental
refreshes must cover the interval since the last native transaction request;
processing time is not evidence that a later fill was absent. Once both stop
sides have been reviewed, an incremental BUY refresh checks both again.
If no precise checkpoint survives, use the full reconciliation instead.

A legacy receipt with only a reporting day cannot order a new fill on that
day. For a singular sale with no read window, a new fill must provably follow
the recorded sale review, not merely its trade date. An anchored baseline
with a registration timestamp uses that timestamp, not end of day. A date-only
baseline-day fill must match the earlier inventory proof by side, durable ID
and native row hash. Overlapping cash receipts must replay unchanged, and an
old cash ID cannot become an execution ID even outside the replay window.

The position must remain held. Fund orders, missing or changed stop metadata,
a pending target decision, a holding exception, incomplete history and
ambiguous opposite-side ordering block this path. A dated, booked SEK
`WITHDRAW/RISK_COST` debit can be excluded as cash; a provisional risk-premium
posting cannot. Wait for booking rather than omitting the row.

Regular orders also block reconciliation, with one no-fill migration: a
legacy BUY-only campaign receipt lacks its capture time, the only fingerprint
change is one newly open regular BUY, and `execution_ids` is empty. The
entire baseline history must replay, including **every** earlier fill, with
no new executions. Current stops must match every previously attested row.
The preview identifies the native order, quantity, price, validity and raw
row hash. Partial, ambiguous, unsupported or multiple orders are not migrated.
Confirm the exact preview to record the exposure as `REPAIR_REQUIRED`; this
neither places the BUY nor counts it as a fill.

Confirm in MCP R/W with `confirm: true` and the preview's `fingerprint` as
`expected_fingerprint`. Check both `registry_write_committed` and
`metadata_readback_confirmed`: the latter requires the stored plan and a
fresh broker read to match. A committed entry remains `REPAIR_REQUIRED`;
this operation does not authorize or modify orders, prove a stop's terminal
cause, or credit a sale lot as recovered.

#### Reconciling fills to a pending or covered target

For an **initial** pending review, `avanza_position_strategy_reconcile_pending`
requires a prior authenticated plan for a positive holding with zero stop and
regular-order exposure, no frozen campaign or sale history, and no holding
exception. The bridge refreshes holdings, complete native transaction history,
and current stop, regular and fund orders for that tenant/account/book. It checks signed BUY/SELL
Antal against the new holding; the reviewed position must remain open even if
all same-day SELLs preceded BUYs. A date-only fill must be strictly after
the prior review day; native booking midnight does not establish an execution
time. Only SELL stops matching durable exact-account strategy metadata may
remain; unresolved, failed, regular or fund exposure is not rebaselined.

For reconciliation, completion and retirement, a normalized portfolio listing
does not prove an exact holding. Both native holding collections must be
present, and a same-account holding without an identifiable orderbook blocks
the review. Display currency, typed monetary totals and request/version
annotations are not counted as positions. If the MCP log reports a `Native
portfolio:` shape error, use its field, type and collection count to diagnose
the source; unknown fields, partial responses and provider errors are not
evidence of zero holdings. No raw payload or account values are needed.

Provide `pending_protection`, `protection_reason` and `next_gate` from the
independent review, plus explicit `tenant_session_id`, `account_id` and
`orderbook_id`. Preview shows the prior plan, verified fills, current stops,
remaining gap and `fingerprint`. Confirm with `expected_fingerprint`; MCP R/W
is required and all evidence is refreshed. Changed evidence invalidates the
preview. The local record preserves the prior plan and proof, and reports
post-write metadata and broker readback separately. A failed readback after
`registry_write_committed=true` is not a rollback.

No evidence of undocumented intermediate manual stops is required or inferred.
Optional `absent_stop_ids` bind independently recorded validity dates to
current absence, **not** to cancellation, expiry cause, execution or sale-lot
credit. A pending quantity is never counted as a broker stop.

For an **existing mixed-history pending plan** without a campaign, use the
same tool and arguments after a verified sale, optionally followed by
verified rebuys. Submit `pending_protection` with the **remaining** target
and updated core: `old target − gross SELL Antal` and `old core + BUY Antal`.
Native fills must explain the entire live holding. Every SELL must provably
precede every rebuy: distinct Stockholm trade dates can establish order even
when the review is later. On the same trade date, overlapping date-only
evidence is insufficient. A native `tradeDate` clock without an offset is
Stockholm-local; an ambiguous or nonexistent daylight-saving time needs an
explicit offset. Provider row order and booking midnight are not execution times.

For example, start with 13 held, target 3 and core 10. After a sale of 2 and
a later rebuy of 1, the holding is 12, the target is **1** (not 2), and
the retained core is **11**. A positive residual above the active SELLs
remains `REPAIR_REQUIRED`. If verified active SELLs exactly equal that
residual, the tool can record `CALIBRATED_STOP_PROFIT_LADDER` with no pending
gap. Overcoverage, excess sales or a lowered core are rejected. This records
existing broker coverage; it places no order, settles no recovery lot and
does not certify account-wide governance.

#### Recording a completed stop-only repair

After an independently authorized broker action and stop-intent readback,
preview `avanza_position_strategy_complete_pending` for the same exact scope.
Supply all `added_stop_ids`, `source_snapshot_at` (the aware time of this new
review), `protection_reason` and `next_gate`. The tool does not accept a new
target or retained core. The previous mixed-history review may be current or
past its review deadline. Every original stop must survive with the same identity and terms.
Only additional reviewed active SELL stops can close the gap, and their
combined quantity with the survivors must equal the exact reviewed target.
Moving quotes or observation timestamps on trailing stops are not changes to
order terms; amendments to the reviewed trigger, order or validity are.
Open or failed orders, holding changes, substitutions, and contradictory or
invalid pending decisions are not eligible. Completion preserves whether the
pending decision had expired; expiry alone never counts as a repair.

The bridge replays the **original** bounded mixed-fill chronology through
today and compares every durable execution with the stored proof. A change,
extra fill, or unresolved source blocks completion even if the holding
remains equal. A date-only event is never placed before or after a review by
guessing an intraday timestamp. Confirm with the same inputs and the preview
fingerprint. The confirmed local record appends the completion proof, retains
the original mixed-history step and reports registry and broker readback
separately. Check the subsequent position audit for `MATCHED`; a scoped
completion does not certify the account. Neither tool can place stops, grant
trade authority, or prove the history of unobserved, unexecuted manual orders.

#### Retiring one closed plan

`avanza_position_strategy_retire` requires `tenant_session_id`, `account_id`,
`orderbook_id` and `final_sells`, an array naming each durable broker
`source_transaction_id`, exact native `source_transaction_at` and positive
`source_antal`. Preview in read-only mode first. The proof scans the prior
review's complete native transaction window, including the preceding
Stockholm day; unrelated same-book trades, ambiguous ordering, provisional
fills, absent source dates, and incomplete history block the operation. The
final SELLs must account for the entire previous holding. The bridge checks
fresh holdings, both stop sides and regular and fund order collections.
Missing or contradictory account/book identity, a nonzero holding, an
outstanding target-book order, or an unresolved or failed same-account order
blocks archival. A response without explicit regular and fund collections
cannot certify retirement.

Inspect the preview's `prior_plan`, `closure_state`, `verified_sell_sources`
and `fingerprint`. Resubmit the same scope and final SELLs with
`confirm=true` and `expected_fingerprint` set to that fingerprint. This
requires MCP R/W, not live authorization. Changes to the plan, archive
history or evidence invalidate the preview. Only that private plan moves
to immutable archive history; a reopened position requires its own new
plan. The tool neither prunes the account nor registers another plan, and
does not grant trading authority, credit a sale allowance, or cancel orders.
If the write committed but subsequent non-atomic broker readback disagrees,
`ok=false` is not a rollback: resolve the discrepancy, do not blindly retry.
Discover the `position_strategy_retire` feature on the running TUI before use.

#### Registering a position campaign baseline

`avanza_position_campaign_baseline_register` takes an exact `tenant_session_id`,
`account_id` and nonempty `items`. Each item names one `orderbook_id`, a
`frozen_core_floor_pct` (`0.50` or `0.75`), and the decision's `approval_source_id`.
By default the baseline is the fresh live holding, the floor is the approved
fraction rounded up, and the allowance is the baseline minus the floor.
Earlier sales are already reflected in that holding and do not consume the
new allowance. Use this default only for a genuinely new campaign.

**Do not use the post-sale holding to rebase a partially sold campaign.**
That can lower the floor and replenish spent allowance. For an eligible
pending-plan lineage, read `original_pending_review_fingerprint` from the exact
book's `position_strategy.positions` row in a fresh, non-compact
`avanza_position_strategy_audit`. Pass that value as the item's
`pending_review_fingerprint`, together with the approved fraction and genuine
approval source. It identifies the original pending review, not a later
review, arbitrary date or current live fingerprint.

The bridge replays the complete native window from that review through
today and compares the fills and current SELL terms to the stored evidence.
In the 13-share example above, a 75% baseline freezes **10**, permits **3**
sales in total, and charges **2**, leaving **1**. The later BUY raises the
holding, not the allowance. Inspect `sale_consumed_before_history_antal` in
the campaign and `remaining_sale_allowance_antal` on the preview item.
Missing or changed executions, ambiguous ordering, a lower floor, or active
plus open SELLs (or a pending target) exceeding the remainder block registration.

Preview first. Inspect the computed `items` and any `rejections`; a rejected
batch has no confirmation fingerprint and writes nothing. To accept a clean
preview, resubmit its items in the same order with `confirm=true` and its
`fingerprint` as `expected_fingerprint`. Confirmation refreshes holdings, stops
and orders; a changed plan, changed exposure or new Stockholm date requires a
new preview. Do not use the item's pending-review fingerprint as the batch
confirmation fingerprint. For a fresh baseline `baseline_at` is the write time;
for an anchored one it is the original checkpoint and `registered_at` is the
write time. A failed readback after `registry_write_committed=true` is not a
rollback. A registered baseline
cannot be replaced; an unreviewed or stale book needs a position review first.
Campaign status becomes `CURRENT`; all protection and other audit checks remain.
Only private metadata changes. MCP R/W is required, not live authorization.

### Post-fill campaign transitions

A SELL fill can leave a saved position plan's prior holding and active-SELL
fingerprint in honest contradiction with the broker. Use the opt-in
`campaign_transition` on `avanza_position_strategy_register_batch` only after
each same-account SELL has a durable native source ID and the
live holding, stop and open-order state has been refreshed. Supply `transition_id`,
`pre_fingerprint`, `post_fingerprint`, `stop_terminal_cause: "UNKNOWN"`,
`evidence_source_ids` and total `source_antal`. For one SELL keep the existing
`source_transaction_id` and `source_transaction_at`. For a split sale, replace
those two fields with `source_transactions`: a list of at least two objects,
each with its own `source_transaction_id`, `source_transaction_at`, and positive
`source_antal`. The sum must equal both the outer total and the holding reduction.
List each fill's exact ID in `evidence_source_ids`, either raw or prefixed with `native:`.
Supply `source_transaction_at`
as the exact native trade date (`YYYY-MM-DD`) or a timezone-aware execution
timestamp. Do not send a naive timestamp or turn a date into midnight.
Stockholm-local clock interpretation applies to native replay, not this request
field. Dry-run verifies the source and both fingerprints before any write.

The bridge obtains the source itself from a full, nontruncated raw transaction
history for the exact authenticated tenant, account and orderbook. The
existing reviewed plan must belong to that tenant and have a system-recorded
`updated_at` anchor; an earlier `source_snapshot_at` can widen the scan but
cannot narrow it. For legacy plans the scan also includes at least the full
preceding Stockholm date to cover a capture/write midnight crossing. The
single-source path requires one durable SELL. The split path requires every
intervening execution to be a declared SELL; it rejects a BUY, missing or extra
ID, duplicate, provisional or changed posting, or incomplete native window.
Multiple SELLs can carry the same date without establishing their intraday order.
Only the split path may classify a date-only SELL on the checkpoint day by
inventory parity: all same-book rows on that day must be the declared SELLs,
and their quantities together with any later declared SELLs must account for
the entire drop from the verified holding. No booking time is invented.
The proof binds `chronology_complete`, the exact `chronology_anchor`, and
the full set of `intervening_source_ids`.
The caller cannot supply those proof fields.

For a completed mixed-history plan, a newly approved campaign may record a
later independent SELL without crediting any pre-baseline mixed fill. The
sale must be provably after both the position review and the new baseline
(`baseline_at`); an ambiguous same-day date cannot establish this. Surviving
SELL stops must retain their identities, amounts and terms. The original
mixed history survives alongside the charged sale.

For **non-sale campaign drift**, use plain `register_batch` with an explicit
tenant and account and a complete reviewed item matching current exposure.
If a stop disappeared without a fill, the holding must be unchanged and the
verified execution window empty. If BUYs filled, the window must contain only
durable BUYs and their summed Antal must equal the holding increase. Either
way the campaign baseline, absolute floor, cumulative sale allowance and
consumption remain unchanged. Current active plus open SELLs must fit the
remaining allowance; any intervening SELL rejects this refresh, even if a BUY
offsets it. Inspect the preview's `non_sale_refresh` and, after confirmation,
`non_sale_refresh_readback_confirmed`.

For a BUY-only campaign refresh, a posted execution can have just a date on
the checkpoint’s Stockholm day. It counts only if **all** same-book executions
that day are date-only BUYs and the full native window proves that the verified
checkpoint holding plus every such BUY and every later BUY equals the live
holding exactly. No subset may be selected. A SELL, a mixture of dated and
timed rows on the checkpoint day, or an unexplained difference blocks the
refresh. The proof preserves the date; it does not invent an execution time
or use the booking timestamp or provider row order.

Without a campaign, plain registration also supports a historical plan with
verified no-sale drift. For a plan with prior sale history but no campaign,
mixed-history decision, or pending target, a complete signed SELL/BUY replay
can support a fresh calibrated target: inventory must reconcile without
possible closure/reopening and active SELL rows must match reviewed terms.
This is `mixed_inventory_refresh`, **not** a new sale transition or sale-lot
credit. Both refresh types retain the evidence in `exposure_review_history`.

After a confirmed local registry write, the bridge fetches the same exact
native chronology again from the saved prior anchor. A new or changed source,
or an unavailable readback, returns `registry_write_committed=true` with
`campaign_transition_readback_confirmed=false` and `ok=false` even when the
net holding still matches. Resolve the committed state and broker chronology
before any retry; a second submission must not assume the first was rolled back.

The confirmed transition appends the previous plan and both full fingerprints
to `campaign_history`. It carries forward the same immutable campaign ID,
approved baseline, absolute core floor and cumulative tactical-sale allowance;
a fill never lowers the floor or resets spent allowance. Approved exposure
targets already stored with the campaign are carried forward; a missing target
is neither inferred nor approved by this transition. The tool
rejects provisional `intra-day-` IDs, duplicate transitions or sale sources,
wrong account/instrument/quantity, a stale pre- or post-state, mismatched
holding delta, changed frozen terms, and attempts to prune history. When the
prior campaign baseline was never approved, `campaign_status=BASELINE_UNSET`
remains explicit rather than assigning a new one. A `REPAIR_REQUIRED` plan
remains governance-blocking after a structurally valid transition.
The current MCP transition requires `stop_terminal_cause=UNKNOWN`: the exact
sale and a vanished stop row do not prove which parent generated the sale.
Provisional sales remain blocked from this path
until durable broker posting and exact intervening chronology are available.

This is a local strategy-registry repair. It neither changes broker orders or
positions nor settles a sale lot, restores economic exposure, refreshes an
expired decision, or grants trading authority. Independently reconcile the
sale's durable lot and any later BUY fill in the buy-back ledger before
claiming recovery.

### Economic exposure and net-exposure drift

Apply [Strategy Governance](strategy-governance.md), version
`STRATEGY-GOVERNANCE-20260911`, with the private rulebook. Report accounting
integrity, decision freshness, execution lifecycle and economic exposure
independently. A valid exception, funded plan, dormant ladder, accepted order
or timed wait does not restore exposure. Desired-growth markers remain
underweight until actual fills reach the approved target or an explicit target
change resolves the revised allocation; retain original targets and history.
Review below-SEK-25,000 rows, including the 20,000-25,000 borderline band,
without forcing a minimum purchase or changing the existing below-20,000
structural validator gate.

Treat the sale price as an attribution and performance reference, not an
automatic re-entry ceiling. An intact-thesis recovery may use a hard-capped
near-current tranche at or above the sale when current structure/momentum,
event, liquidity, risk-at-invalidation, factor, concentration, capacity, and
full-friction gates pass. Quantify the percentage premium and keep any
pullback/deeper residual separately attributed so quantities do not overlap.

Before an optional intact-thesis harvest is ready, require an absolute campaign
core floor, remaining cumulative sale allowance and funded disposition or an
explicit target-reduction decision. Do not recalculate floors from shrinking
holdings. Risk-critical exits do not wait for a recovery plan, but retain all
authorization and safety gates. An independent pre-sale BUY must be funded
and risk-tested alongside the unsold holding without assumed sale proceeds:
a SELL stop-limit can remain unfilled while the lower BUY fills. Price spacing
is not fill dependency.

Track same-account/same-instrument unfilled recovery Antal separately from
allocated capital-disposition debt in SEK. A completed rotation needs an
explicit source-target disposition; never subtract unlike share quantities or
cross-account fills. Preserve FX/cost basis, retained cash and mark-to-market
target drift separately. Active orders can reserve lot accounting coverage,
but do not reduce unfilled recovery or prove economic restoration. Pause
optional harvesting while prior disposition debt grows or remains stranded.

Check semantic evidence deadlines independently of `stale_plan_count`. Distinguish
preview, submission, acceptance and fill; journal synchronous rejections even
without a broker ID, and resolve ambiguous results by readback without blind
resubmission. An active price-only trigger cannot be called an unplaced dormant
plan or assumed to wait for analytical catalyst/volume conditions.

The current buyback artifact validators model stages only as positive
percentages below a sale marker. Until a separately approved source/schema
change represents signed or above-sale participation explicitly, record such a
tranche as a policy-compliant proposal and a machine-enforcement gap. Never
encode it as a false below-sale percentage or claim that the validator enforces
this policy.

### Avanza U.S. extended-hours boundary

From 2026-09-08, Avanza supports U.S. securities trading in three separate
Stockholm-local windows: pre-market `11:00-15:30`, regular
`15:30-22:00`, and after-hours `22:00-22:30`. Always verify current MCP
venue state, calendar exceptions, and Sweden/U.S. DST alignment; do not label
the entire interval regular.

Use `avanza_venue_state` as a separate read-only check with exact tenant,
account, orderbook and BUY/SELL side. Inspect `calendar_state`,
`exchange_session`, `broker_state`, `halt_state`, `provenance`, `blockers`, and
`ready_for_regular_order` independently. A scheduled U.S. session, a changing
quote, a prior fill or silence from a public halt feed does not establish that
the exact instrument is currently tradable. A public Nasdaq RSS no-hit is not
an affirmative, complete `CLEAR` halt record. Missing broker trading status,
unresolved halt evidence, stale source time or contradictory fields remain
`UNKNOWN` and keep readiness false; record the reason and next check. The
encoded 2026 exchange calendar also needs current official source evidence;
an unsupported year fails closed. This tool provides review evidence only. It
checks the 2026 holiday and early-close schedules against the official
[Nasdaq](https://www.nasdaq.com/market-activity/stock-market-holiday-schedule)
and [NYSE](https://www.nyse.com/trade/hours-calendars) pages. In the calendar
entry under `official_sources`, `error` reports a retrieval failure and
`validation_error` reports a downloaded schedule that could not be verified.
Redirects are rejected. The tool also checks both Nasdaq Trader symbol
directories, recording exact listing identity and source digests. The Nasdaq
halt RSS covers halts initiated today and cannot exclude an older active halt;
`HALT_EVIDENCE_MISSING` therefore remains a blocker even when the RSS has no
matching item. A missing
broker `trading_status` or unproved side eligibility is an additional
independent blocker. The bridge checks the quote, market guide and native
order book for the requested ID. Only matching responses supply ticker and
exchange; conflicting IDs or listings prevent the lookup. The order book's
`used_for_listing_identity` flag does not make its unscoped trading status
valid for an account or side. `EXCHANGE_SESSION_UNVERIFIED` means the session
is unknown, not that the market is closed. `BROKER_STATUS_MISSING` and
`BROKER_SIDE_ELIGIBILITY_UNPROVEN` can apply independently.
When the guide cannot verify the currency, quotes and monetary stop checks
can use the explicit currency of the matching native order book. Inferred
currencies and contradictory evidence still cannot verify monetary units.
Missing market identity and a non-U.S. market are reported separately
from an unsupported calendar year. The tool
does not select extended hours, preflight an order, grant live authorization,
or change broker state. A live ticket still needs the current exact execution
session and all separate account, fee, capacity, strategy, authorization and
post-readback gates.

Pre-market orders that remain unfilled roll into regular trading. Unfilled
after-hours orders are cancelled at `22:30`. Stop-loss and Limit-on-Close are
not available in pre-market or after-hours trading. The order ticket can show
realtime extended-hours prices while the portfolio overview remains valued at
the official close. Lower liquidity, wider spreads, and faster moves require a
hard limit, exact session opt-in, current quote/spread/depth, conservative
sizing, and full-friction review.

The current MCP regular-order schema does not expose an explicit
pre-market/after-hours selector. Do not infer extended-hours participation from
`avanza_order_set`, `condition`, or a regular-session approval. Until discovery,
preview, submission, and readback preserve the selector exactly, live and paper
extended-hours mutations are unsupported and must fail closed. See Avanza's
[official announcement](https://investors.avanza.se/media/press/2026/avanza-lanserar-for-och-efterhandel-i-amerikanska-vardepapper/)
and [order mechanics](https://blogg.avanza.se/nu-utokar-vi-handeln-i-usa-sa-nyttjar-du-de-nya-oppettiderna/).

### TradingView pre-open workflow

For U.S. pre-open reviews, keep Avanza as source of truth for account state, holdings, stops, orders, fills, and mutations. Use TradingView only for market context, extended-hours tape, scanner/heatmap data, and technical labels.

Recommended flow:

1. Start and authenticate the TUI, then enable MCP.
2. Run `tv_auth_session_status` when authenticated TradingView entitlement/session data is needed.
3. Use `tv_preopen_batch_snapshot` for watchlists/candidates or `avanza_tv_preopen_portfolio_bundle` for a read-only account review.
4. Use `tv_scrape_heatmap` with `exchanges`, `exclude_otc=true`, `min_market_cap`, `min_price`, and `min_volume` to avoid OTC/microcap outliers.
5. Use the Web UI `Research candidates` section for a compact source-ranked candidate list when you want TradingView and Zacks context in one table.

Zacks integration is best effort. `zacks_scrape_symbol` uses Zacks quote-feed data for rank when available, then attempts the public quote/report HTML pages for visible analysis text. The rank can still be present when the HTML pages are blocked by bot protection; row-level warnings identify symbols where only partial Zacks data was available.

Performance behavior:

- `tv_preopen_batch_snapshot` performs bounded TradingView scanner requests for normal multi-symbol batches, then falls back per symbol only when a row is missing. This prevents a large mixed-exchange review from collapsing into one failed request while preserving input order and per-symbol errors.
- TradingView unsupported scanner fields are cached per market after the first rejection.
- Avanza MCP read tools keep a short in-process account cache for portfolio, stop-loss, and open-order lists; pass `refresh=true` on read tools when a fresh pull is required after an external change.
- `avanza_orderbook_quotes` deduplicates repeated orderbook IDs and skips remote metadata enrichment when `fields` asks only for price fields.

If Codex or another agent does not expose `tv_*` tools as direct native calls, use the configured local stdio bridge instead. The bridge command remains `python avanza_cli.py mcp`; it forwards tool calls to the authenticated TUI localhost bridge.

TradingView fields such as `premarket_close`, `postmarket_close`, and `update_mode` depend on scanner availability, login state, and account entitlement. Missing/delayed extended-hours fields are returned as `null` plus a freshness warning; do not infer them from Avanza.

### MCP transaction history examples

Most recent 15 executed rows:

```json
{"tool":"avanza_transactions","arguments":{"max_elements":15}}
```

Include additional transaction types:

```json
{"tool":"avanza_transactions","arguments":{"types":["BUY","SELL","DIVIDEND","INTEREST"],"max_elements":200}}
```

Longer period export:

```json
{"tool":"avanza_transactions","arguments":{"transactions_from":"2026-01-01","transactions_to":"2026-12-31","executed_only":false,"max_elements":5000}}
```

`avanza_transactions` is read-only and can run with MCP `read_only=true`.

For evidence preservation, pass `include_raw: true` and require a returned
`raw_payload`. Check `avanza_capabilities.contract_features` before relying on
the feature; a false or missing `transactions_include_raw` flag means the
loaded runtime is stale and historical raw-source proof remains open.
Verify `mcp_contract_revision` as well, because the package version may remain
unchanged across a contract reload.

Codex, Claude Code, and Gemini CLI can all run this local stdio MCP command.
They share one MCP catalog and repository context layout; no provider-specific
broker bridge is used. ChatGPT developer mode supports remote MCP
apps/connectors over SSE or streaming HTTP and does not currently connect
directly to this local stdio proxy. A remote client requires a separately
authenticated streaming HTTP/SSE deployment.

For live monitoring loops, poll `avanza_live_snapshot` no faster than the TUI refresh interval. The snapshot includes positions, stop-losses, open orders, paper orders, safety mode, and `poll_interval_seconds`. MCP does not push unsolicited events to Codex; polling keeps sequencing explicit and auditable.

Paper trading tools are available even while MCP is read-only:

- `avanza_paper_stoploss_set` creates a local paper stop-loss.
- `avanza_paper_order_set` creates a local paper buy/sell order.
- `avanza_paper_orders` lists the local paper session.
- `avanza_paper_cancel` cancels a local paper order.

Paper tools never call Avanza mutation endpoints. State is stored in `.avanza_paper_session.json`, which is ignored by git.

Regular live order tools are `avanza_order_set` and `avanza_order_delete`. They
follow the same safety model as stop-losses: dry-run by default, and live
mutation only with MCP R/W, paper mode off, authorization for the actual
tenant/account target, and `confirm: true`.

## Logs

Every TUI run creates a timestamped JSONL session log under `avanza-cli/logs/`. Persistent category logs are kept next to it:

- `app.jsonl` for TUI and console activity.
- `mcp.jsonl` for MCP tool calls and results.
- `trading.jsonl` for live and paper stop-loss/order changes.

The lower-right MCP console also shows timestamped MCP activity while the TUI is running.

## Instrumented Browser Launch Safety

TradingView instrumented login and authenticated watchlist scraping share one
exclusive profile lock across threads and processes. A concurrent login/refresh
returns a busy diagnostic without starting another browser. The lock contains no
credentials and stays in the existing local TradingView profile directory.
Normal login and its interactive/2FA wait remain available from a permitted
terminal; broker sessions and trading authorization are unaffected.

Known restricted Codex macOS execution is rejected before driver startup.
Chrome's macOS application-registration code requires LaunchServices even in
headless mode; a denied lookup can abort Chrome. Do not repeatedly retry under
that restriction. Use an approved external execution instead; no system
permission changes or sandbox-disabling flags are needed.

Chromium launch is bounded to 30 seconds. A launch failure activates a
five-minute process-local/profile-scoped cooldown, allowing existing data
fallbacks without new launches. A recorded LaunchServices/application-ASN
startup failure blocks all further instrumented launches in that process until
it is restarted in a permitted environment. This is not a general detector for
every possible third-party sandbox. No browser is launched to probe permissions.

TradingView Lists coalesces overlapping updates and does not display stale
results after context/selection changes or panel closure. It retains previously
loaded rows on refresh errors. The public heatmap fallback remains available;
a fallback is not an authenticated custom-watchlist snapshot. Watchlist
navigation/extraction retains its existing operation limits, separate from the
startup timeout and interactive login budget.
