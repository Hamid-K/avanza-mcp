# Web UI

`python avanza_cli.py web` serves a local single-page trading console with
feature parity to the TUI: portfolio, order/stop-loss tickets with dry-run
and typed confirmation, cancel flows, multi-tenant Avanza sessions with
re-authentication, MCP bridge management, paper trading (including a
dedicated Paper workspace), TradingView lists, source-ranked research
candidates, orders/transactions history, and a selected-asset chart preview.

The Web UI and the TUI are **mutually exclusive**: both acquire
`.avanza_ui.lock` at startup and refuse to start while the other is
running (stale locks from dead processes are reclaimed automatically).

Broker orders and stops belong to the selected account, not every account
under that login. A failed order refresh is shown as unavailable. Do not
interpret it as zero working orders. Paper stops are separate from regular
paper orders and live orders.

## Running

```bash
python avanza_cli.py web                 # default port 8787, opens the browser
python avanza_cli.py web --port 9000 --no-browser
```

At startup the server prints a one-time access token (also written to
`.avanza_web_session.json`, chmod 600). Pair a new browser with it once.
`Remember this browser for 30 days` is selected by default. Remembered browsers
restore web access and a fresh CSRF/session token after a server restart without
copying the terminal token again. Use `Forget Browser` in the toolbar to revoke
that trust; your current web session remains open until logout or restart.
The server only ever binds `127.0.0.1`; reach it from another machine
with an SSH tunnel (`ssh -L 8787:127.0.0.1:8787 host`).

## Dashboard layout

The dashboard uses a two-row top toolbar: account/session state and metrics
on the first row, then workspace tabs plus Orders, Transactions,
TradingView lists, Research candidates, Order, and Stop-Loss actions on the second row. Ongoing
Orders is followed by the chart row, then Activity and MCP Live in a separate
bounded log row. Activity follows new entries while you are near the bottom.
The main/side, portfolio/order, chart-width, log-height, and Activity/MCP Live
splits are drag-resizable and persisted in the browser's local storage.

**MCP Live** on the dashboard and **MCP Log** on the MCP tab share two
browser preferences. Turn on **Newest first** to put new events at the top
instead of the bottom. **Auto-scroll** is on by default and follows the newest
event in either order. Turn it off to read earlier entries without losing
your place as new events arrive. The buffer keeps the last 500 events.
Re-enable auto-scroll to jump to the latest one.

The chart row contains account Performance and a resizable Asset preview.
Click an asset name in portfolio holdings, TradingView lists, or Research
candidates to open its preview. Native Avanza candles/line, period, resolution,
price-change percentage, volume, and sourced earnings markers share a separate
event timeline. Future dates never create future price bars. Private fills,
dividend payments, and absolute stop levels are opt-in and use the exact selected
account/tenant; private data is never sent to TradingView.
The public TradingView view and symbol/full-chart links use an exchange-qualified
symbol. Symbol-only previews do not guess an Avanza order book. Calendar coverage
is best effort, with TradingView estimates labeled as estimates. See
[chart bundle details](operations.md#asset-preview-and-chart-bundles).

The native chart reports the resolution Avanza actually returns and its available
resolutions for the selected period. Explicit resize controls and maximize/restore
support inspecting a larger chart without log growth moving it off-screen.

## Saved 1Password Logins

The browser remembers only profile labels, item references and optional vaults,
never passwords or TOTP codes. In the 1Password login tab, `All Saved` is the
default choice; one click queues up to 32 saved profiles sequentially. The modal reports
per-profile results and staged progress. Existing authenticated profile sessions
are skipped, expired exact-profile sessions can be refreshed, and partial failures
do not hide successful logins or change an already selected account. A blocked
provider has a five-minute per-profile deadline; any late result is discarded and
another login is blocked until that worker exits. Single-profile login, forgetting
a profile, and exact single-session re-authentication remain available.
1Password may still ask you to unlock or approve access locally.

`Research candidates` is read-only. It calls
`/api/recommendations/stocks` and assembles a bounded candidate list from
TradingView movers/technicals and Zacks rank/analysis summaries, with
optional FMP analyst-history enrichment when `FMP_API_KEY` is configured.
The source labels above the table are client-side filters: toggle TradingView
heatmap, TradingView technicals, Zacks, or an optional returned source without
refetching the candidate list. Each source reports its loaded-row count; a small
warning count identifies failed optional enrichment checks, with row-level
details available from the warning icon. Exact failures are also recorded in
the timestamped Web session log.
Use it as research input for review; it never authorizes or places orders.

## Security model

- **Access token to cookie session.** The startup token is exchanged once
  for an HttpOnly, SameSite=Strict session cookie. Failed attempts are
  rate-delayed.
- **Optional remembered-browser trust.** A separate HttpOnly, SameSite=Strict
  30-day cookie is restricted to `/api/auth`. Only its SHA-256 hash, expiry,
  and local port are stored in ignored `.avanza_web_devices.json` (chmod 600).
  Updates are atomic and serialized with the ignored owner-only
  `.avanza_web_devices.lock` file.
  New, expired, revoked, or port-mismatched browsers must pair again. The server
  rejects unsafe/corrupt trust files. Web logout revokes the browser token as well
  as its web session, and stops further private WebSocket frames. If durable
  revocation fails, the web session still closes and a storage-repair warning is
  returned; remove or repair the trust file before restarting. The trust cookie
  alone cannot call trading APIs or connect
  a WebSocket; bootstrap first issues a new web session and CSRF token. It does
  not remember Avanza secrets, turn paper mode off, enable MCP R/W, or restore
  live authorization.
- **CSRF double-submit.** Every mutating request must echo the session
  value in the `X-Avanza-Web-Token` header; Origin and Host are validated
  against the local bind. The WebSocket handshake validates Origin too.
- **Strict CSP.** `default-src 'none'`; scripts from self plus the two
  pinned jsdelivr CDN files (Vue, lightweight-charts) with subresource
  integrity hashes. The one inline script — the import map — is
  allow-listed by its SHA-256 content hash, computed from the served file
  at startup. `'unsafe-eval'` is granted because Vue's runtime template
  compiler builds render functions with `new Function()` (the price of a
  no-build setup); inline script injection remains blocked. Offline
  fallback copies are committed under `avanza_mcp/web/static/vendor/` —
  swap the import map and script src in `index.html` to use them.
  Public chart embedding allows only the specific TradingView widget iframe
  origins; it does not relax the app's inline-script policy. The pinned chart
  library's static attribution style is allowed by its exact content hash,
  not a general inline-style allowance.
- **Trading gates mirror the TUI's human path.** Paper mode (default ON)
  routes tickets to the local paper ledger. Live placement requires paper
  mode off **and** the exact typed `PLACE` (cancel: `CANCEL`) validated
  server-side. Additionally — a web-only hardening the TUI doesn't have —
  placement is two-step: the dry-run response carries a single-use,
  120-second `review_id`, and the place call executes the **stored**
  reviewed payload, so a blind one-shot POST cannot trade and what you
  reviewed is exactly what runs.
- **MCP gates are separate.** MCP R/W and live authorization for the exact
  `(tenant_session_id, account_id)` pair gate MCP tool calls only, not manual
  order tickets. The server checks the actual request target independently of
  UI selection. Enabling requires R/W and `acknowledge: true`; successful enable
  turns paper mode off atomically. A rejected enable does not change paper mode
  or grant permission. Live mutating MCP calls still need `confirm: true` per
  call. Manual live placement still requires the exact typed `PLACE`.

## Account-scoped MCP live authorization

The MCP panel has inline enable/disable controls for the selected account,
an enable-all control for currently authenticated logged-in accounts across
all loaded sessions, and a revoke-all control. No popup is used; the enable
action supplies explicit acknowledgement to the server. Friendly account
names, enabled/total account counts, and mixed status distinguish a selected
account's permission from the state of all logged-in accounts.

Selected-account enable/disable changes only that tenant/account grant.
Enable-all takes the current authenticated account set; it is not a standing
permission for future logins or newly discovered accounts. Expired sessions
cannot be enabled. Re-authentication and expiry clear the affected session's
grants. Logout removes them, restart starts with none, and neither saved login
profiles nor remembered-browser trust restore them. Disabling MCP R/W or
using revoke-all clears grants globally. UI account/session switching does
not transfer authorization.

`avanza_live_session_authorize` and `avanza_live_session_revoke` keep their
existing MCP names but now operate on one tenant/account pair. `account_id`
defaults to the selected account; supply `tenant_session_id` explicitly when
an account ID is visible in more than one session. For the Web endpoint,
selected-account requests always carry both IDs so delayed UI actions cannot
silently target a newly selected account.

## MCP from the web

The MCP panel manages the same bridge the TUI manages: an opt-in localhost
HTTP bridge with an ephemeral token, written to `.avanza_mcp_session.json`
with the same contract, consumable by the same `python avanza_cli.py mcp`
stdio proxy. One kernel, one bridge — web-managed MCP is identical to
TUI-managed MCP.

## Endpoint overview

| Area | Endpoints |
|---|---|
| Auth | `POST /api/auth/login` (optional `remember: true`), `POST /api/auth/logout`, `GET /api/auth/me`, `POST /api/auth/remember`, `DELETE /api/auth/remember`, `GET /api/meta` |
| Sessions | `POST /api/sessions` (login / extra / re-auth), `POST /api/sessions/batch` (`profiles[]` of saved item/vault references, sequential per-profile results), `GET /api/sessions`, `POST /api/sessions/{id}/activate`, `DELETE /api/sessions/{id}`, `DELETE /api/sessions` |
| Data | `GET /api/accounts`, `POST /api/accounts/{id}/select`, `GET /api/portfolio`, `GET /api/orders/open`, `GET /api/stoplosses`, `GET /api/transactions?from_date&to_date&types`, `GET /api/search?q=`, `GET /api/quote/{order_book_id}`, `GET /api/performance?period=`, `GET /api/market/status`, `POST /api/refresh` |
| Trading | `POST /api/orders/dry-run`, `POST /api/orders/place`, `POST /api/stoplosses/dry-run`, `POST /api/stoplosses/place`, `POST /api/orders/cancel`, `POST /api/paper/mode` |
| Paper / TV | `GET /api/paper/state`, `GET /api/tv/lists?list_id=` |
| Asset preview | `GET /api/asset-chart?orderbook_id=&tv_symbol=&period=&resolution=&include_private_markers=&account_id=&tenant_session_id=`; at least one instrument identity is required, and private markers require explicit account/tenant scope |
| MCP | `GET /api/mcp/status`, `GET /api/mcp/log`, `POST /api/mcp/bridge`, `POST /api/mcp/read-write`, `POST /api/mcp/live-trading` (`scope: "account"` with explicit tenant/account, or `scope: "all"`; boolean `enabled`, and `acknowledge: true` to enable) |
| Live updates | `GET /ws` — channels: portfolio, sessions, orders, stoplosses, paper, mcp_status, mcp_log, notice, login_progress, update_check |

`POST /api/mcp/live-trading` uses `scope` (`"account"` by default) to select one
account or the current authenticated account set. `enabled` must be a boolean,
not a truthy string; `acknowledge`, when supplied, must also be a boolean.
Enabling either scope requires `acknowledge: true` and MCP R/W. Account scope
requires both IDs to match the current UI selection; a delayed request after
selection changes returns `409 account_context_changed` without changing
permission or paper mode. An account enable request is:

```json
{
  "scope": "account",
  "tenant_session_id": "TENANT_SESSION_ID",
  "account_id": "ACCOUNT_ID",
  "enabled": true,
  "acknowledge": true
}
```

Use the same exact IDs with `enabled: false` to revoke only that account.
Enable all currently authenticated logged-in accounts with:

```json
{"scope": "all", "enabled": true, "acknowledge": true}
```

`{"scope": "all", "enabled": false}` is revoke-all. Successful enable commits
the grants and paper-mode OFF together; failed validation changes neither.
No new MCP tool or compatibility layer is introduced for all-account controls.

The response uses `authorization_scope: "ACCOUNT"`, `live_trading` for the
selected account, `eligible_account_count`, `authorized_account_count`, and
`authorization_state` (`NONE`, `PARTIAL`, or `ALL`). `eligible_accounts` and
`authorized_accounts` identify exact pairs with friendly `account_name` and
`session_label`. `all_accounts_authorized` is false when no authenticated
accounts are eligible. MCP status/capability responses carry these aggregate
details under `live_authorization`; inspect the target account's grant rather
than treating a selected-account boolean as permission for every account.

## Manual smoke checklist

1. `python avanza_cli.py web --no-browser` → token printed; browser login
   with a wrong token is rejected, right token unlocks. Remember the browser,
   restart the server on the same port, and verify no terminal token is requested.
   Forget the browser, restart, and verify the pairing screen returns.
2. Add an Avanza session (credentials + TOTP or 1Password) — staged
   progress streams in the modal; portfolio, metrics, and clock populate.
   With multiple saved profiles, test All Saved and individual login. A failed
   profile must have a visible result and must not overwrite a different session.
3. Paper mode ON: place an order via the ticket (dry-run → review →
   create) — it appears in the Paper tab and Active Stop-Losses (for
   stop-losses); cancel it from the table.
4. MCP tab: enable bridge → `.avanza_mcp_session.json` appears; run
   `python avanza_cli.py mcp` in another terminal and call `avanza_status`
   from an MCP client; toggle R/W and watch the log pane.
   With mocked accounts, enable one account and verify the other accounts stay
   blocked, friendly names/counts and mixed status update, and paper mode turns
   off only on successful enable. Disable that account without revoking another
   enabled account. Enable all current authenticated accounts, then verify that
   a new login or re-authenticated/expired session stays blocked. Revoke-all and
   R/W off must clear every grant. Test actual request targeting and duplicate
   account IDs with explicit tenant scope; do not place real orders.
5. Start `python avanza_cli.py tui` while the web server runs — it must
   refuse with a message naming the web process.
6. Click a holding and verify a nonblank native chart, period/resolution changes,
   volume, event dates, and TradingView symbol/full-chart links. Switch account
   while private markers load: no previous-account markers should remain.
7. DevTools network tab: the native app uses self and cdn.jsdelivr.net; the
   optional TradingView view uses its separate public widget provider.
