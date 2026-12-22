# Avanza-MCP

Monitor an Avanza portfolio, reconcile orders and stop-losses, and review changes from a **local web app, terminal UI, CLI or MCP client**. The authenticated UI owns the Avanza sessions. Agents can inspect the same accounts through a local proxy without receiving your login credentials.

[Quick start](#quick-start) · [Workflow map](#how-a-review-works) · [Connect an agent](#mcp-server-registration--run) · [Example prompts](#example-prompts) · [96 MCP tools](#available-mcp-tools) · [Safety](#safety) · [Development](#development)

> [!WARNING]
> Experimental software using an unofficial API. Start with **paper mode on** and **MCP writes off**. The standard MCP profile can still change local paper state. For analysis without even order previews, use `--review-only`. A confirmed direct CLI order goes to Avanza, not the UI's paper ledger.

## Quick start

From the repository root, use Python 3.11+ and [uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
uv sync --locked
uv run python avanza_cli.py --version
uv run python avanza_cli.py web
```

1. Open the local page at `127.0.0.1:8787` if it did not open automatically. Pair the browser with the token printed in the terminal. Keep it private.
2. Sign in to Avanza using the runtime prompts or 1Password. Browser pairing and broker login are separate.
3. Check the selected login and account. Start by comparing the holdings and open orders with Avanza. Keep **Paper** on. No agent or model subscription is required for the UI.

Prefer another interface? Run **one UI at a time** per checkout. Direct account commands sign in separately; the offline report command never signs in.

| Goal | Command | What it uses |
|---|---|---|
| Terminal workspace | `uv run python avanza_cli.py tui` | Interactive session, paper trading, optional MCP |
| Browser without auto-open | `uv run python avanza_cli.py web --port 9000 --no-browser` | Loopback web app on another port |
| One-off holdings summary | `uv run python avanza_cli.py portfolio summary` | Direct Avanza read |
| Connect a read-only reviewer | `uv run python avanza_cli.py mcp --review-only` | Stdio, launched by the client against the running UI |
| Inspect the offline report options | `uv run python avanza_cli.py review --help` | Local evidence, no broker session |

## How a review works

**Follow the green path from the request to the evidence.** The analyst proposes a plan, an independent reviewer challenges it, and the owner decides whether to authorize anything. A read-only review ends with a report.

[![Avanza workflow from user prompt through role selection, MCP profiles, fresh evidence, independent review, separate owner approval and exact readback](docs/diagrams/avanza.svg)](docs/diagrams/avanza.html)

[Interactive operating map](docs/diagrams/avanza.html) · [Full-size SVG](docs/diagrams/avanza.svg) · [Editable Archify source](docs/diagrams/avanza.json)

Open the HTML locally in a browser. On GitHub, download the file first. Select a step and choose **Explain** for example prompts, rules and source locations. The diagrams are snapshots of the first deterministic workflow at `366dd18`. Review v2 adds [read-only registry checks and pinned handoffs](docs/mcp-performance.md#registry-and-campaign-checks). Use the current [tool table](#available-mcp-tools) for access.

### What moved from prompts to Python

The original system already audited positions and stops. Reviewers still had to join several outputs, identify changes, compare revisions and assemble reports. Python now supports **10 recurring review tasks**. The model still interprets risk and proposes decisions. The owner resolves unclear instructions and controls authorization.

| Synthetic workload | Earlier workflow | Review workflow |
|---|---:|---:|
| MCP calls for startup and the first screen | 8 | 2 |
| Source reads on the first screen | 8 | 5 |
| MCP calls for a repeat without startup | 5 | 1 |
| Combined MCP input tokens, both cases | 533,746 | 72,705 |

**86.38% fewer MCP input tokens** in the original two synthetic 50-instrument cases, each with one catalog, a first screen and a repeat. One case was clean; the other retained four instruments requiring attention. A [separate v2 measurement](docs/mcp-performance.md#review-v2-summary-size) compares summaries with full first screens. Neither measures whole-session tokens or billing.

[Before/after diagram](docs/diagrams/review-shift.html) · [Milestones, method and limitations](docs/mcp-performance.md#review-improvement-milestones) · [Editable source](docs/diagrams/review-shift.json)

<details>
<summary>Compare all ten tasks: earlier manual work → Python check → remaining judgment</summary>

![Five paired rows comparing startup and inventory, changes and mandates, price paths and schedules, execution state and packet review, reports and usage budgets](docs/diagrams/review-shift.svg)

The dashed boxes mark manual steps the workflow replaces, not removed APIs or optional safety checks. [Open the image at full size](docs/diagrams/review-shift.svg).

</details>

## MCP server registration & run

1. Start **Web or TUI**, log in and enable **MCP**. Keep the UI running. Check that R/W is off and paper mode is on.
2. Register the local stdio proxy. [OMP](docs/clients.md#omp) already defines both profiles in [`.omp/mcp.json`](.omp/mcp.json). For [Codex](docs/clients.md#codex), [Claude Code](docs/clients.md#claude-code) or [Gemini CLI](docs/clients.md#gemini-cli), use the client-specific instructions and substitute the absolute checkout path:

   ```bash
   uv run --project /ABSOLUTE/PATH/TO/avanza-mcp \
     python /ABSOLUTE/PATH/TO/avanza-mcp/avanza_cli.py mcp --review-only
   ```

3. Reload the client. Check `tools/list`, then call `avanza_status` with `{"review_startup":true}`. Inspect the sessions, active account, grants, mode, `mcp_contract_revision` and `review_version`. The compact status lists review features, **not** the full tool catalog. `avanza_capabilities` observes the same state.
4. Verify the intended login and account. Call `avanza_sessions` and `avanza_accounts` when required. Use explicit `tenant_session_id` **and** `account_id` on scoped requests. Never guess from UI selection or reuse identifiers from another login. Paper `session_id` groups ledger activity; it is not the tenant ID.

The proxy forwards calls to the UI's token-protected localhost bridge. It cannot authenticate to Avanza on its own. Remote-only HTTP clients cannot register this stdio command directly. Check for **`review_version: 2`** in compact status and `avanza_review_registry` in both profiles. The dashboard package version is separate. If either check fails, the operator should reload the UI when safe and open a fresh client session. Do not bypass MCP.

**Quick check in OMP:** compact startup on `avanza_review` activates the trading guard. Use [one command per Bash call](docs/clients.md#guarded-startup-in-omp) and check the response before continuing. To check installation, stop at discovery. To test a campaign with authorized evidence, use the [read-only registry example](docs/mcp-performance.md#registry-and-campaign-checks). A missing argument means the check did not run.

| Profile | Who uses it | Boundary |
|---|---|---|
| `avanza_review` · `mcp --review-only` | Analyst, evidence support and independent advisor | 23 allowlisted reads. Metadata validation cannot commit changes. No order previews, writes, grants, account switching or credential management. |
| `avanza_cli` · `mcp` | Standard client; separately authorized execution worker | All 96 tools. Availability is not permission. Live calls still need every [safety check](#safety). |

<details>
<summary>First read: example MCP tool names and arguments</summary>

These are tool calls, not shell commands. Start with discovery and use only a verified scope. The identifiers and booking date below are synthetic.

```json
{
  "name": "avanza_status",
  "arguments": {"review_startup": true}
}
```

```json
{
  "name": "avanza_portfolio_review",
  "arguments": {
    "tenant_session_id": "demo-tenant",
    "account_id": "demo-account",
    "transactions_from": "2026-03-05",
    "view": "full"
  }
}
```

Check `sources`, `book_count`, `returned_count`, `blockers` and per-instrument findings. A missing booking window, unknown identity or incomplete response blocks an all-clear. Keep the receipt and full result private.

</details>

### Example prompts

The [OMP trading guard](docs/clients.md#omp) activates on compact review startup or dispatch of a named trading worker. `/avanza-review status` checks it. This is separate from the automatic advisor, which stays off. Start a separate developer session for code changes.

**Developer session** — the default role, with no trading authority:

> Explain how repeat reviews handle expired evidence. Cite the implementation and tests. Do not edit files or access accounts.

**Read-only trading session** — only with the required private context installed:

> Act as my trading assistant for this session. Review only the account scope I supplied privately. Verify the login, safety flags and booking window. Report changed holdings, failed orders, protection gaps, stale evidence and the next check. Do not authorize, preview, place or change orders, including paper orders.

**On-demand order review** — in an assigned trading-assistant session:

> Check the replacement order we discussed against my current orders and limits. Get an independent review. Don’t place anything yet.

The coordinator handles [the review](docs/mcp-performance.md#on-demand-order-review) from a plain-language request. You do not need to prepare files, start an advisor or run commands. A subsequent “place that order” can approve the exact unchanged, reviewed ticket. A changed or ambiguous ticket needs clarification and renewed review.

**Repeat review** — after a full capture:

> Refresh the same scope using the previous fingerprint. Show changes, removals and unresolved items, including shared cash or deadline changes. If the prior evidence is unavailable, obtain a full capture. Return a report only.

The [provider entry point](INSTRUCTIONS/PROVIDER_ENTRYPOINT.md) is shared by `AGENTS.md`, `CLAUDE.md` and `GEMINI.md`. The active handoff and private rulebook, mandates, memory, tracker, priority plan and scheduler are local. Missing private files block the relevant work; [templates](INSTRUCTIONS/WARMUP.template.md) are examples, not current instructions or account state. Never paste passwords, TOTP codes, cookies or access tokens into a prompt.

### From capture to verdict

1. **Choose the purpose.** `governance` is the default. Live grants block a disarmed checkpoint. For observation during an authorized live session, explicitly use `review_mode: "operational"` throughout. It preserves safety flags and all other blockers, cannot certify governance and never changes permissions.
2. **Capture once per scope.** The coordinator uses `avanza_portfolio_review` with explicit login, account and booking start. On the standard stdio profile, `pin_capture: true` privately saves the full result and returns a small `capture_ref`. Workers refresh independently with `view: "summary"`. For repeats use `view: "changes"` plus `previous_fingerprint`; inspect blockers, removals and shared changes. Neither projection is a report input.
3. **Check the details.** Use `avanza_review_evidence` for exceptions and `avanza_review_price_path` for recorded stages. For registry maintenance, use `avanza_review_registry` with `describe`, then check the exact `registry_actions`. Never put metadata operations in a broker order list.
4. **Build the handoff.** For a requested order, the coordinator uses `avanza_validate_review_packet` with `action_review` on standard stdio. It prepares the private handoff and checks fresh evidence. For a portfolio checkpoint, the offline `review` command still needs the complete historical and policy inputs. A consultation about audit findings cannot approve an order.
5. **Challenge independently.** Use `avanza_validate_review_packet` with the handoff reference before referral, during independent review and again with the exact verdict. Revalidate offline too. Any change requires a new revision and fresh review. The reviewer never grants authorization; full audits, preflight and readback remain separate.

[Review inputs and complete examples](docs/mcp-performance.md#deterministic-review-workflow) · [Packet and verdict fields](docs/mcp-performance.md#versioned-analyst-packet-and-verdict) · [Strategy governance](docs/strategy-governance.md)

### Project roles and cost limits

| Project role | Configured model | Responsibility |
|---|---|---|
| Coordinator | Neon medium | Scope and route work. Relay facts and reviewed plans without changing terms. |
| `avanza-support` | Flash Lite low | Retrieve scoped facts only; no decisions, verdicts or actions. |
| `slow` | Neon high | Make financial judgments and calculate all proposed parameters. Never execute. |
| `advisor` | Carbon high | Independently refresh evidence and check every value. Return `APPROVE`, `REVISE` or `BLOCKED`. |
| `avanza-executor` | Hydrogen low | Act only on a separately approved, unchanged plan. Stop on discrepancies and verify each result. |
| Developer | Astra 6.3 | Only this model may edit code, tests, configuration, docs or prompts, with current-thread approval for that change. |

These are [project settings](.omp/config.yml), not global defaults. Verify the actual reviewer and any fallback. Automatic advisors and progress probes are off; `/advisor off` does not disable explicit review. The OMP guard caps each advisor at **25 model requests**, including revisions in that worker. An incomplete or aborted review is blocked, never approved. Missing usage data stops **optional** work only. See [project rules](.omp/RULES.md) and [usage accounting](docs/mcp-performance.md#review-usage-and-duplicate-work).

## Commands

Run from the checkout. The direct console prints human-readable summaries and prompts for login when needed. `--onepassword-item ITEM` and optional `--onepassword-vault VAULT` use the local `op` CLI on supported commands.

```bash
uv run python avanza_cli.py accounts
uv run python avanza_cli.py portfolio positions
uv run python avanza_cli.py search-stock "VOLV B"
uv run python avanza_cli.py transactions list --all --max-elements 5000
uv run python avanza_cli.py orders list
uv run python avanza_cli.py stoploss list
```

To inspect a ticket without submitting it, start with `uv run python avanza_cli.py orders set --help` or `uv run python avanza_cli.py stoploss set --help`. **Direct CLI `--confirm` can submit a real change**. See [regular orders](docs/operations.md#regular-orders), [stop-loss previews](docs/operations.md#stop-loss) and [transaction filters](docs/operations.md#transactions-history).

### Offline reports

With a [private input manifest](docs/mcp-performance.md#offline-report-and-evidence) prepared under `output/`:

```bash
uv run python avanza_cli.py review --input output/run.json
uv run python avanza_cli.py review --input output/run.json --output-dir output/run-review
```

The first command prints an operator summary. The second requires a **new** directory and writes `review.json`, `review.md`, `coverage.json`, `scheduler.json`, `governance.json` and `operator.json` with a common digest, plus a pinned handoff for each ready account. Supply `--stats-db` only with a matching `usage` request. The command does not log in, trade, publish governance evidence or update standing instructions.

### Textual TUI

Run `uv run python avanza_cli.py tui`. **Login extra account** adds a tenant; confirm the selected account before using a ticket. **Review Only** validates a request without creating an order. The holdings and order panes refresh periodically; a delayed quote is not proof of tradability. **Reload TUI** restarts the process. Set `AVANZA_UPDATE_CHECK_ENABLED=0` to disable the release check.

<details>
<summary>Terminal workspace screenshot</summary>

![Terminal workspace with portfolio, orders and stop-loss tickets](https://github.com/user-attachments/assets/c905313c-d719-4c42-b546-78d116cfda2d)

</details>

### Web UI

The [web console](docs/web.md) includes portfolio and performance views, tickets, a paper workspace, research candidates and the MCP activity log. **Remember this browser** restores local web access for up to 30 days, not broker credentials or live authorization. Use **Forget Browser** to revoke remembered access. [Pairing and security](docs/web.md#security-model) · [Account controls](docs/web.md#account-scoped-mcp-live-authorization)

### Asset preview

Native price bars come from Avanza. TradingView is a separate optional view. Estimated events, future dates and missing coverage remain distinct. Private trade or dividend markers require a verified instrument and exact account scope. A price chart is not account P&L or total return. See [chart bundles](docs/operations.md#asset-preview-and-chart-bundles) and [frozen-holdings attribution](docs/frozen-holdings-attribution.md).

## Safety

| Operation | Required boundary |
|---|---|
| Analysis | No authorization changes or orders. Use the existing UI-owned bridge. An unavailable source is not an empty portfolio. |
| Paper | Local simulator only, with distinct paper tools. An agent still needs explicit trading-assistant assignment and approval. A paper fill is not a broker fill. |
| Manual UI placement | Review the ticket and mode. Live placement requires typed `PLACE`; MCP grants do not govern manual tickets. |
| Live MCP | Exact current-session user approval, unchanged independently reviewed plan, fresh preconditions, **R/W on**, **paper off**, an in-memory grant for the requested tenant/account, and **`confirm: true`**. |
| After any action | Read back the exact account, order, fills, failures and applicable protection. Stop on a rejection, partial success or unknown outcome. Never retry a mutation blindly. Revoke and verify authorization as required. |

- **Account grants do not follow the UI selection.** Web enable can cover all currently authenticated accounts and turns paper off on success. MCP authorization does not change paper mode. Re-authentication or expiry clears affected grants; restart or R/W off clears all. [Authorization contract](docs/operations.md#account-scoped-live-authorization)
- **A stop is not a guaranteed fill.** Treat `ERROR` as unprotected. Gaps, halts and extended hours can defeat a trigger. Monetary stops need verified broker currency. Non-SEK live stops require triggered-order validity of at most one day. Stop editing deletes and replaces the order. [Gap risk](docs/operations.md#gap-and-catalyst-limits) · [US venue limits](docs/operations.md#avanza-us-extended-hours-boundary)
- **Metadata is not protection.** The stop and position registries record intent and reviewed exposure, never authority. Do not silently rebaseline drift. A holding-only exception cannot explain stop or order changes. Scope, active SELL quantity, retained core and any repair shortfall must be checked separately. [Protection evidence](docs/operations.md#typed-position-protection-evidence) · [Campaign reconciliation](docs/operations.md#frozen-campaign-reconciliation) · [Post-fill rules](docs/operations.md#post-fill-campaign-transitions)
- **Keep private data local.** Bridge and TradingView sessions prefer macOS Keychain when available and can fall back to local files. Protect `.avanza_*`, private instructions, `output/`, `tmp/` and [logs](docs/operations.md#logs). Logs, remembered profiles and prior reports are not live evidence. Never publish account identifiers or secrets.

Contract `2026-12-14.scoped-evidence-v1` separates `paper_supported` from
`paper_trading_enabled` on status, capabilities and live snapshots. Use the
latter for actual mode; do not infer mode from tool availability. Brokers
with missing or contradictory evidence require a fresh read. Always supply
both session and account for reviewed actions and verify that exact pair.

A recorded campaign is not evidence that the holding still meets its floor.
Check `campaign_compliance` for actual inventory, all outstanding sales and
the original gross allowance. Target comparison includes positions with no
active SELL. A review flag neither creates a stop nor authorizes a rebuy.

## Available MCP Tools

The [standard catalog](avanza_mcp/mcp/catalog.py) has **96 tools**. The first group is also available through the [23-tool review profile](avanza_mcp/mcp/server.py). All other groups require the standard profile. Expand a group for exact call names. Use `tools/list` for current argument schemas; availability never overrides the controls above.

<details open>
<summary><strong>Both profiles · 23</strong> — startup, screening, evidence and checks</summary>

| Tool | Purpose |
|---|---|
| `avanza_status` | Inspect runtime, sessions, grants and mode. Use `review_startup: true` for compact discovery. |
| `avanza_capabilities` | Observe the same capability and safety state as status. |
| `avanza_sessions` | List authenticated tenant sessions. |
| `avanza_accounts` | List accounts for the specified login. |
| `avanza_portfolio_review` | Refresh one account and booking window; return the full inventory, summary or changes. |
| `avanza_review_registry` | Describe or validate position-plan registration, campaign reconciliation or baseline registration. Never writes or authorizes. |
| `avanza_review_evidence` | Return the account exception index or fresh details for up to 20 instruments. |
| `avanza_review_price_path` | Check recorded sale stages against verified completed daily bars. |
| `avanza_validate_review_packet` | Recheck a packet and optional verdict. Standard stdio can also prepare an on-demand order handoff using `action_review`; reviewers cannot. |
| `avanza_position_strategy_audit` | Check plans against holdings, stops and orders. Cached or scoped results cannot certify an account. |
| `avanza_stoploss_strategy_audit` | Check live stop identities against durable local intent. |
| `avanza_live_snapshot` | Monitor selected sections of account, order, quote and paper state. |
| `avanza_transactions` | Read scoped bookings and optional native evidence. |
| `avanza_instrument_transactions` | Inspect one instrument's history. |
| `avanza_instrument_stoplosses` | Read the scoped instrument's stops. |
| `avanza_instrument_open_orders` | Read scoped open orders without the login-wide raw envelope in review mode. |
| `avanza_instrument_chart` | Fetch native price history. Omit points when only a summary is needed. |
| `avanza_instrument_chart_bundle` | Combine prices, events, coverage warnings and optional private markers. |
| `avanza_orderbook_quotes` | Request quotes and selected fields for specific order books. |
| `avanza_venue_state` | Read-only U.S. instrument and side review. Checks the official 2026 calendar and listing directories using exact broker identity, including the native order book when the quote or guide lacks listing fields. A verified listing is not trading permission. Missing account/side status or complete active-halt evidence keeps `ready_for_regular_order=false`; Nasdaq’s daily RSS cannot rule out multi-day halts. |
| `avanza_fee_estimate` | Model fees, FX and break-even cost; distinguish estimates from exact evidence. |
| `avanza_recovery_reachability` | Separate practical BUY participation from remote or explained residuals. |
| `avanza_verify_no_raw_failed_orders` | Check for failed or rejected regular orders. Absence alone does not prove success. |

</details>

<details>
<summary><strong>Standard only · 6</strong> — session controls, grants and courtage</summary>

| Tool | Purpose |
|---|---|
| `avanza_select_session` | Switch the UI's active tenant. |
| `avanza_select_account` | Change the selected account, not its authorization. |
| `avanza_live_session_authorize` | Grant one tenant/account pair access with acknowledgement and R/W enabled. |
| `avanza_live_session_revoke` | Revoke just that pair, not every account. |
| `avanza_courtage_class_get` | Read the account holder's class and eligible alternatives. |
| `avanza_courtage_class_set` | Preview or confirm a [holder-wide class change](docs/operations.md#courtage-class) and read it back. |

</details>

<details>
<summary><strong>Standard only · 14</strong> — holdings, attribution, exposure and recovery</summary>

| Tool | Purpose |
|---|---|
| `avanza_portfolio` | List positions, optionally filtered or compact. |
| `avanza_position` | Read one account position by order book. |
| `avanza_instrument_state` | Combine quote, position, stops, orders, history and mechanical diagnostics. |
| `avanza_stoplosses` | List stops and their local strategy metadata status. |
| `avanza_open_orders` | List regular open and pending orders. |
| `avanza_open_orders_raw` | Inspect normalized orders and optional raw broker data. Treat as sensitive. |
| `avanza_ongoing_orders` | List scoped stops, regular and fund orders, plus optional paper orders. Check `fund_orders_available` before treating a zero as evidence. |
| `avanza_account_performance` | Read account performance for a period. |
| `avanza_account_cost_attribution` | Replay scoped trades using native execution IDs. Only verified SEK amounts enter cost scenarios; unconverted turnover and missing commissions remain explicit. |
| `avanza_frozen_holdings_attribution` | Reconstruct the starting portfolio path; missing price or FX evidence blocks the comparison. |
| `avanza_protection_gaps` | Check exact SELL targets, failed stops and overcoverage. |
| `avanza_recent_fills_needing_protection` | Compare recent BUY fills with supplied protection targets. |
| `avanza_sold_today_buyback_state` | Report individual sales and observed same-day BUYs. A matching ticker or date does not allocate a fill. Attributed BUY stops reserve coverage but never restore units. |
| `avanza_verify_protection` | Check specified SELL targets; without them, check failures and overcoverage. |

</details>

<details>
<summary><strong>Standard only · 7</strong> — private strategy records, not broker orders</summary>

| Tool | Purpose |
|---|---|
| `avanza_stoploss_strategy_register_batch` | Record reviewed intent for exact active stop rows. |
| `avanza_position_strategy_register_batch` | Record reviewed plans against verified exposure. |
| `avanza_position_campaign_baseline_register` | Anchor a campaign's original floor and sale allowance. |
| `avanza_position_strategy_reconcile_campaign` | Replay a frozen campaign and retain unresolved repair requirements. |
| `avanza_position_strategy_reconcile_pending` | Reconcile executions and remaining SELL protection to the pending target. |
| `avanza_position_strategy_complete_pending` | Verify a later stop-only repair against the existing target. |
| `avanza_position_strategy_retire` | Archive a closed plan after verified final sale and zero exposure. |

</details>

<details>
<summary><strong>Standard only · 11</strong> — local paper trading and watchlists</summary>

| Tool | Purpose |
|---|---|
| `avanza_paper_risk_state` | Check paper-session limits before a new entry. |
| `avanza_paper_order_set` | Create a simulated regular order. |
| `avanza_paper_stoploss_set` | Create a simulated stop. |
| `avanza_paper_order_exit` | Close a paper position and record a completed trade. |
| `avanza_paper_cancel` | Cancel a paper order. |
| `avanza_paper_orders` | Inspect paper orders and events. |
| `avanza_paper_positions` | List simulated positions. |
| `avanza_paper_trades` | List completed paper trades. |
| `avanza_paper_session_summary` | Summarize paper results by account or session. |
| `avanza_scalp_watchlist_set` | Save a named list to local paper state. |
| `avanza_scalp_watchlist_get` | Read a saved list with optional quotes. |

</details>

<details>
<summary><strong>Standard only · 9</strong> — guarded regular orders and stop-losses</summary>

| Tool | Purpose |
|---|---|
| `avanza_order_set` | Preview or place a regular order. |
| `avanza_order_edit` | Preview or change an order's price, volume or validity. |
| `avanza_open_order_edit` | Edit an existing open or pending order. |
| `avanza_order_delete` | Preview or cancel a regular order. |
| `avanza_open_order_cancel` | Cancel an open or pending regular order. |
| `avanza_stoploss_set` | Preview or place a stop with the required strategy intent and reason. |
| `avanza_stoploss_set_batch` | Process several stops with per-item checks and readback. |
| `avanza_stoploss_edit` | Replace a stop by deleting it and placing a new one. |
| `avanza_stoploss_delete` | Delete a stop only with matching durable intent and reason. |

</details>

<details>
<summary><strong>Standard only · 19</strong> — instrument discovery, quotes and TradingView</summary>

| Tool | Purpose |
|---|---|
| `avanza_search_stock` | Find order books by name, ticker or ISIN. |
| `avanza_realtime_quotes` | Read quotes for account holdings. |
| `avanza_market_movers` | Inspect gainers and losers with market filters. |
| `avanza_index_constituents` | Read an index basket with optional quotes and spreads. |
| `tv_scrape_symbol_analytics` | Read public TradingView scanner indicators. |
| `tv_scrape_symbol_full` | Include the public instrument profile. |
| `tv_scrape_heatmap` | Filter scanner rows by exchange, liquidity, capitalization and price. |
| `tv_auth_session_start` | Open the TradingView sign-in flow. |
| `tv_auth_session_login_auto` | Start browser-assisted sign-in for a local TradingView session. |
| `tv_auth_session_status` | Check saved session status. |
| `tv_auth_session_set` | Save local TradingView session data. Keep credentials out of prompts. |
| `tv_auth_session_clear` | Remove the saved session. |
| `tv_auth_symbol_analytics` | Read scanner indicators with authenticated entitlements. |
| `tv_auth_symbol_full` | Read the authenticated profile and analytics. |
| `tv_auth_watchlist` | Monitor a signed-in watchlist when available. |
| `tv_auth_custom_lists` | Read private TradingView lists and entries. |
| `tv_preopen_symbol_snapshot` | Read one pre-open or extended-hours snapshot. |
| `tv_preopen_batch_snapshot` | Request a basket with per-symbol warnings. |
| `avanza_tv_preopen_portfolio_bundle` | Combine account facts and TradingView context without inventing SELL targets. |

</details>

<details>
<summary><strong>Standard only · 7</strong> — research and source health</summary>

| Tool | Purpose |
|---|---|
| `data_source_status` | Inspect enabled sources, availability and freshness. |
| `signal_context_bundle` | Request technicals, filings and selected optional sources together. |
| `zacks_scrape_symbol` | Read best-effort rank, earnings and analysis data. |
| `fmp_analyst_recommendations` | Read Financial Modeling Prep recommendation history. |
| `polygon_analyst_insights` | Read Polygon/Benzinga analyst insights. |
| `sec_filings_recent` | Read recent SEC EDGAR filings by ticker or CIK. |
| `fred_series` | Retrieve FRED macroeconomic observations. |

</details>

### Research and history notes

- **Transactions:** `avanza_transactions` defaults to executed orders. For native evidence, check `transactions_include_raw` under `contract_features` in the bridge status. Request `include_raw: true` and check `raw_payload`, scope and truncation. [Examples](docs/operations.md#mcp-transaction-history-examples)
- **TradingView and Zacks:** experimental, subject to permissions and partial data. Public scanners do not prove real-time access. Use [the pre-open workflow](docs/operations.md#tradingview-pre-open-workflow) and [browser safety guidance](docs/operations.md#instrumented-browser-launch-safety). The optional `AVANZA_TV_SESSION_BACKEND` selects `auto`, `keychain` or `file`.
- **Provider setup:** configure `FMP_API_KEY`, `POLYGON_API_KEY` and `FRED_API_KEY` privately as needed. For SEC requests, set `AVANZA_SEC_CONTACT_EMAIL` or `AVANZA_SEC_HTTP_USER_AGENT` before starting the bridge; the default contact uses local Git email. Never put real values in documentation or commits.

## Development

```bash
uv sync --locked --extra dev --group dev
uv run playwright install chromium
git config core.hooksPath .githooks
uv run --locked --extra dev --group dev scripts/verify.sh
```

The [public release gate](docs/development.md#mandatory-quality-gates) compiles and runs synthetic tests with required browser coverage. It does not certify any account. The separate [private governance gate](docs/development.md#private-governance-verification), `scripts/verify_governance.sh`, requires explicit local scope and current evidence. Synthetic examples never substitute.

This reads an existing release; it does not refresh, rewrite or publish private
evidence. Use `--require-complete` for the additional completion checks. A
failed or stale source remains a blocker. Updating derived evidence is a
separate, explicit operation (`scripts/regenerate_governance.sh`), not a
prerequisite that the verifier runs on your behalf.

Buy-back governance has two separate evidence layers: the archived daily
ledger remains a fixed historical snapshot, while
the published release selected by `output/five-role-publication/current`
binds the dynamic universe and has no fixed candidate count. Loose dated
copies are diagnostic only. The live validator derives account,
one-share, low-exposure, full-exit, state, and percentage-coverage totals from
its rows and rejects copied percentage vectors across different instruments.

For private strategy records, `avanza-strategy-audit` compares the master, clean sheet and registry. `avanza-strategy-sync` previews corrections to the two analysis files only. It requires a reason and matching exposure; it cannot change the registry or broker. A passing structural check is not [objective completion](docs/development.md#current-objective-audit).

| Reference | Use it for |
|---|---|
| [Architecture](docs/architecture.md) | Kernel, UI ownership, proxy, protocols and trust boundaries |
| [Operations](docs/operations.md) | Orders, stop validity, exact grants, registries and reconciliation |
| [Clients](docs/clients.md) | Setup, context boundaries and switching providers |
| [Performance](docs/mcp-performance.md) | Measurements, report inputs, coverage and response controls |
| [Development](docs/development.md) · [Changelog](CHANGELOG.md) | Testing, release policy and change history |

## Credits

Created by **Hamid Kashfi** and **Codex (OpenAI)**. Built on the unofficial [avanza-api](https://pypi.org/project/avanza-api/) library by fama93. The [pinned dependency](pyproject.toml) includes the regular-order route fix; see [dependency notes](docs/operations.md#avanza-api-pin).
