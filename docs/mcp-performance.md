# MCP Performance And Response Size

Broker/provider request cost, local reconciliation and LLM response cost are
separate. Smaller JSON byte counts are not model-token counts or guaranteed
billing savings.

## Review improvement milestones

**86.38% fewer MCP input tokens in a two-screen benchmark**: 533,746 before,
72,705 after. This compares the original catalog and response format with
the review profile and deterministic screening. It is not a measurement of
total session tokens, model output or the bill.

| Milestone | What changed | What still has to happen |
|---|---|---|
| Project routing · `8586d8d` | Removed automatic advisors and completion probes. Neon analyzes; Carbon reviews an explicit, bounded packet. | Verify the actual reviewer and any fallback. A 25-request soft budget does not count as a verdict. |
| MCP profile · `8586d8d` | Added the read-only profile, compact JSON, scoped responses and an exception index. | Refresh the underlying sources. A smaller response does not imply a smaller broker query. |
| Review core · `366dd18` | Combined startup and account reconciliation. Compare per-instrument fingerprints and validate exact proposal revisions. | Keep blockers visible. Missing receipts need fresh evidence; a change list is not a full audit. |
| Evidence · `366dd18` | Check recorded price stages, bookings, mandate scope, deadlines and order lifecycle against dated sources. | Owners must resolve ambiguous mandates. The model still owns judgment, not the calculator. |
| Reports and usage · `366dd18` | Render six private artifacts from one record; flag duplicate observations and stop optional work when usage is unknown or over budget. | Complete mandatory reviews, independent checks and readbacks even when optional work stops. |
| Review v2 · `6d2ebc9` | Screen summaries, check registry proposals and generate pinned handoffs. The OMP guard enforces the advisor request limit. | Inspect blockers, retain full evidence and verify the current verdict independently. A limit is not approval. |

The first profile at `8586d8d` exposed **19 of 92 tools**. In the same
revision, its serialized definitions were 16,174 bytes versus 78,536 for
the standard catalog (**79.4% smaller**). The later review core added three
tools to both profiles. This earlier result compares **bytes**, not tokens.
It is not a multiplier for the end-to-end screening comparison below.

### Agent context footprint

The [shared entry point](../INSTRUCTIONS/PROVIDER_ENTRYPOINT.md#deterministic-review-route)
routes agents to the relevant instructions, not the full catalog, diagram
exports or unrelated history. This historical comparison counts each source
file once with the offline Gemini 4 tokenizer at `366dd18` and `5f47f81`,
before the v2 trading guard:

| Instruction text | Before | After | Reduction |
|---|---:|---:|---:|
| Shared entry point and OMP rules | 2,843 | 2,278 | 19.87% |
| Analyst, advisor and executor prompts | 920 | 722 | 21.52% |
| **Five distinct files** | **3,763** | **3,000** | **20.28%** |

`AGENTS.md`, `CLAUDE.md` and `GEMINI.md` point to the same file. Do not
count it three times. The role files are `.omp/agents/slow.md`, `advisor.md`
and `avanza-executor.md`. These are source sizes, including front matter,
not the number of times a client sends or caches them. They are **not**
included in the MCP comparison and their percentages cannot be added to it.

### What moved from prompts to Python

[Open the interactive before/after comparison](diagrams/review-shift.html)
or [view the static diagram](diagrams/review-shift.svg). Each row contains
two comparisons. Read each from left to right: the former manual step, the
new code, then the responsibility that remains. The dashed boxes describe
work a reviewer no longer has to repeat, not deleted APIs.

All **10 proposed tasks** have code support. This counts responsibilities,
not time, model calls or complete automation. The original implementation
already had scoped audits, market data, order controls and specialized
artifact validators. The change connects these capabilities and makes
recurring checks explicit:

| Task | Earlier review work | What the code now does | What it cannot decide |
|---|---|---|---|
| Startup | Compare separate capability and session reads | [Project one status observation](../avanza_mcp/core/portfolio_review.py) | Which accounts the owner intended |
| Inventory | Join audit, booking and order outputs | [Reconcile inventory and later fill allocations](../avanza_mcp/review_inventory.py) | Whether the exposure is desirable |
| Changes | Reread every position | [Queue differences, removals and unresolved items](../avanza_mcp/review_delta.py) | Whether a changed thesis warrants action |
| Mandates | Find applicable instructions in prose | [Resolve typed scope, conflicts and supersession](../avanza_mcp/review_policy.py) | Meaning of ambiguous instructions |
| Price paths | Reconstruct crossings from individual bars | [Compare recorded stages with completed sessions](../avanza_mcp/review_path.py) | Which threshold to choose |
| Schedule | Compare deadlines across sources and time zones | [Evaluate bound windows at one instant](../avanza_mcp/review_policy.py) | What happened between observations |
| Lifecycle | Reconstruct state from scattered events | [Order supplied events and check cumulative fills](../avanza_mcp/review_lifecycle.py) | Missing or ambiguous broker outcomes |
| Review packet | Compare revisions and evidence manually | [Check scope, lineage, expiry and verdict binding](../avanza_mcp/review_packet.py) | Soundness of the proposal or reviewer identity |
| Reports | Copy totals and findings between formats | [Render six files from one record](../avanza_mcp/review_io.py) | Whether governance requirements are met |
| Usage | Investigate repeated work after the fact | [Attribute OMP counters, flag repeats and limit optional work](../avanza_mcp/review_usage.py) | Whether a mandatory check can be skipped. It cannot. |

Five MCP tools expose the review path: `avanza_review_evidence`,
`avanza_portfolio_review`, `avanza_review_price_path`, `avanza_review_registry`
and `avanza_validate_review_packet`. The `review` CLI processes private inputs
offline. Neither path replaces a financial decision, independent challenge,
separate owner approval or broker-side verification.

### Combined screening benchmark

Two independent runs of a 50-instrument synthetic account represent a clean
case and a case with holding drift, changed or missing stops, a stop error
and a failed order. Each starts once, receives a full screen and repeats
against the **same** state. The second case tests persistent issues, not
new trades between screens. The figures below sum both cases.

| Input counted | Original `5a940b3` | Review `366dd18` | Reduction |
|---|---:|---:|---:|
| Tool definitions, once per case | 37,226 | 9,196 | 75.30% |
| Startup and first account screen | 252,998 | 59,452 | 76.50% |
| Repeat without startup | 243,522 | 4,057 | 98.33% |
| **Total** | **533,746** | **72,705** | **86.38%** |

The clean case went from 266,081 to 35,237 tokens; the case with issues
went from 267,665 to 37,468. The combined saving is **461,041 tokens**:
`100 × (1 − sum(after) / sum(before))`. More first screens and fewer
repeats will reduce this percentage.

**Method.** Use the synthetic setup and drift cases from
[`test_review_workload.py`](../tests/test_review_workload.py) and the
serializer from each revision. Count compact `{"tools":[...]}` once for
each case (original 91-tool catalog vs the 22-tool review subset of the
95-tool catalog at `366dd18`), not on every model request. Count the
newline-joined MCP `content[0].text` values using `omp toks FILE --json`,
encoding `gemini4`. Do not count structured copies twice. Timings and
generated IDs can change counts slightly.

- Original: the fixture's eight calls on the first screen. Reuse just the
  five account results for the same-state repeat, excluding `avanza_status`,
  `avanza_capabilities` and `avanza_sessions`.
- Review: profile-scoped `avanza_status` with `review_startup: true` and
  `avanza_portfolio_review`, then a fresh `view: "changes"` using its
  fingerprint. The clean repeat returned no books; the other retained four.
  The initial synthetic broker reads fell from eight to five. Holdings,
  protection quantities and classifications, campaign and audit status,
  active stop identities and failed order/stop findings were compared.

### Why the earlier screen-only result differs

The original acceptance test used the **already minified** eight-call
baseline for every screen and excluded tool definitions. Its offline token
measurements were:

| Result text only | Baseline | Full review | Repeat review |
|---|---:|---:|---:|
| Clean | 90,432 | 29,672 | 907 |
| Persistent issues | 90,916 | 29,662 | 3,146 |

That is **67.28%** less for fresh screens and **97.77%** less for repeats,
or **82.52%** across those four screens (362,696 → 63,387). Fresh screening
alone beat the 50% target. This is a different baseline, not an additional
saving to apply to the combined result.

To repeat the screen-only measurement with Bash, `uv`, OMP and `jq`,
keep the synthetic text in a fresh temporary directory. The test checks
coverage and relative byte sizes; the loop measures tokens.

```bash
samples="$(mktemp -d)"
uv run --locked --extra dev --group dev python -m pytest -q -s \
  tests/test_review_workload.py --basetemp="$samples/run"
for file in "$samples"/run/test_screening*[0-9]/*.txt; do
  printf '%s: ' "$file"
  omp toks "$file" --json | jq '.encodings[] | select(.name == "gemini4") | .tokens'
done
```

This does not recreate the old transport. The two-revision comparison above
also needs the earlier serializer and catalog, and excludes duplicate startup
from the original repeat.

### Review v2 summary size

In the v2 integration run, the same two 50-instrument fixtures produced
**59,449 tokens for full first screens versus 4,016 for summaries** (93.24%
less). This compares the two `fresh.txt` files with the two `summary.txt`
files from the command above, using `gemini4`. Both include compact startup.
Neither includes catalog discovery or repeat screens. Do not combine this
percentage with the earlier 86.38% result.

Summaries retain the book IDs and per-book blockers, not the underlying
rows or a full-capture receipt. The source reads still run. Use a summary
to direct further checks, not as the input to a packet or full audit.

### Measuring a whole review

No matched post-change trading session was available for these milestones.
Catalog text is not necessarily the prompt a client sends. The benchmark
excludes user prompts, other tools, instructions, prior conversation,
analysis, independent review, output and cache effects. Neither serialized
bytes nor a historical share of advisor spend can be added to a token ratio.

For a real comparison, match the account universe, booking window, number
of screens, exceptions, required checks and verdicts. Include the coordinator
and all workers once per run. Use [review usage](#review-usage-and-duplicate-work)
to compare uncached input, cache reads and writes, and output separately;
apply the same ratio to their totals. Report estimated cost separately.
Reject comparisons that omit required evidence, failures or safety checks.

## Deterministic review workflow

This is a screening and validation path, not a way to execute a plan, bypass
a full governance checkpoint, or start a second broker client. Use the existing
operator-controlled MCP. Do not copy credentials, account data or review
files into Git. All examples below are synthetic.

1. Call `avanza_status` with `review_startup: true`. Inspect the combined
   session inventory, actual paper mode, read/write flags, grants and supported
   review tools. `avanza_capabilities` returns the same observation. If a
   separate check is mandated, still do it. Require `review_version: 2`
   and `avanza_review_registry`. Check `tools/list` on the actual client too.
2. Call `avanza_portfolio_review` with explicit `tenant_session_id`, `account_id`
   and `transactions_from` (Stockholm date, covering all required bookings).
   Set `review_mode` to `governance` (default) or explicitly `operational`.
   On the standard stdio profile use `pin_capture: true` with `view: "full"`
   to store the original under `output/review-captures/` and receive just a
   summary and `capture_ref` (`file`, `sha256`). Put that reference in the
   manifest's `sources` map. No caller path is accepted for capture writes.
   Review-only workers cannot export; use `view: "summary"` for an independent
   refresh with all book IDs, counts, changes and per-book blockers.
   This performs a new overview, booking window, portfolio, stop and order
   read. Missing identities, partial history or the 20,000-row cap cannot
   establish coverage. Fund availability, booked and provisional observations,
   actual protection and unresolved orders remain distinct. Reads are not atomic.
3. For repeat screening, pass `view: "changes"` and `previous_fingerprint`
   from the previous full result or delta. Every source is still refreshed.
   The account's eight recent in-memory indexes retain fingerprints, not
   inventories. Unknown or evicted keys return a full capture. Changes in
   buying power, fund commitments, safety state or the booking window invalidate
   the shared comparison. Review removals, due items and blockers even when
   other books are unchanged. A delta or summary is **not** valid report
   input and does not issue a full-capture receipt.
4. For a booked sale, `avanza_review_price_path` takes the same scope and
   booking start, `orderbook_id`, `sale_id`, `market` (NYSE or NASDAQ),
   aware `through`, optional chart `period`, and existing `stages` with
   `stage_id` and decimal-string `threshold_drop_percent`. Optional
   `allocation_id`, `fill_id` and `allocated_quantity` must refer to an
   explicitly allocated later booking. Daily OHLC can establish a crossing
   window, not the intraday clock. Session ambiguity, missing bars, unsupported
   years, unverified currency, adjustment, timestamp basis or completeness
   remain blocked. The offline exchange calendar covers 2026 only. The 8%
   alarm is not an order stage. A rebound or later fill never erases a missed
   crossing; current orders cannot prove continuous historical coverage.
5. Assemble the local review below. Supply the short queue, evidence references
   and complete constraints to the analyst. Do not substitute cached quotes for
   fresh independent reads. Re-run local validation with the packet and then
   with the actual independent verdict. Recheck the same native receipt using
   `avanza_validate_review_packet` at each gate. A failed gate returns to the
   analyst, not to an order tool.

### On-demand order review

An order, edit, cancellation or linked replacement is **not** a request to
publish a portfolio checkpoint. The owner gives the instruction in ordinary
language. The trading coordinator handles the following steps. No owner-made
files, `/advisor on`, manual broker workaround or review command is required.

1. Complete discovery and load the binding private context. Check
   `action_review_supported: true` and `action_review` on the standard
   `avanza_validate_review_packet` schema. Pin a fresh full
   `avanza_portfolio_review` with explicit tenant, account, booking start,
   `review_mode: "operational"` and `pin_capture: true`.
2. Assign `slow` the original request, exact books, capture path and shared
   constraints. It refreshes independently. Require a complete broker
   `proposal` for **each requested book**, not invented decisions for other
   holdings. Use the actual analyst model. Include `constraints`,
   `preconditions`, `unresolved_risks` and `decisions`; optionally provide
   an earlier timezone-aware `valid_until`. Each decision needs `orderbook_id`,
   `disposition: "ACTION_PREPARED"`, `reason`, `next_gate` and ordered
   `actions` with `id`, `tool` and complete scoped native `arguments` without
   `confirm`. No registry changes. Only the analyst determines financial terms.
3. On **standard stdio**, call `avanza_validate_review_packet` with the same
   `tenant_session_id`, `account_id`, `transactions_from`, `review_mode:
   "operational"` and one `action_review` object. Its fields are `capture_ref`
   (the unchanged pin), `request` (the owner's actual instruction),
   `orderbook_ids` (the exact requested list) and `proposal` (from step 2).
   For a revision include `previous_handoff` inside `action_review`. Do not
   mix in a verdict, packet, calculated hashes or a report manifest.
4. The proxy runs the offline action builder in-process, then validates
   the generated handoff locally and against a fresh native read. **Dispatch
   the returned `advisor_task` via `task` immediately**. Do not ask the
   owner to invoke it. The advisor reads the assigned packet, compares it
   to the request and actual policy, independently refreshes the exact scope
   through `avanza_review` and rechecks the handoff. An observed audit gap
   can be challenged as `READY_FOR_CONSULTATION`; it cannot be approved.
5. Check the actual reviewer identity and fallback, then call the same
   validator with the returned `validation_arguments` plus the exact
   `verdict`. This rechecks the local bindings and native evidence again.
   Require `local_rechecked`, `native_rechecked_at`, the same packet digest,
   `APPROVED`, `review_accepted: true` and no blockers. Return changes or
   incomplete evidence to the analyst. Never retry a failed input unchanged.
   No verdict grants trading authority. Require separate current-session
   approval of the unchanged ticket, fresh preflight, exact grants and
   post-action readback. Ask only for a material decision or missing authority.

The handoff binds the full account fingerprint, not just the requested
holdings. All native blockers remain visible, including problems elsewhere
in the account. A new instrument needs an exact native order-book identity.
The coordinator and reviewer check relevant history, restrictions and shared
capacity. The builder pins the six private context files listed in the
[review context index](../INSTRUCTIONS/PROVIDER_ENTRYPOINT.md#review-context-index);
it does not turn Markdown into synthetic mandates or claim a sale was
restored. A changed pin, missing source, wrong scope, expired evidence or
unverified receipt blocks the check. The packet expires within five minutes
of its oldest native source. A changed order needs a new revision and review.

For offline reproduction only, the same standard request object is the
input to `review --input … --output-dir …`. This produces validation arguments,
not a native check. `review --input …` with those arguments and a verdict
rechecks only the local binding. Never use an offline result alone. The
full portfolio workflow below still requires master, history and structured
policy; this order-specific check cannot certify governance or completion.

### Operational review versus governance

Use the same mode for capture, local account entry, packet and native checks.
Live grants block governance with `LIVE_AUTHORIZATION_PRESENT`. Operational
mode keeps that fact in `governance_blockers` and always adds
`OPERATIONAL_REVIEW_ONLY`; the presence of a grant alone does not invalidate
operational analysis. Other safety, freshness, coverage and policy checks
still apply. Changing mode, grant revision or observed evidence invalidates
reuse. A disarmed audit, actual reviewer identity and execution preflight
must be checked separately. Do not change grants to make a review pass.

### Registry and campaign checks

Use `avanza_review_registry` on either profile. To see the required fields
and nested constraints for one operation, send for example:

```json
{
  "tenant_session_id": "demo-tenant",
  "account_id": "demo-account",
  "describe": "avanza_position_strategy_reconcile_campaign"
}
```

`SCHEMA` describes the contract; it does not replay a campaign. Check
`schema.required`, `schema.constraints`, `schema.disallowed` and
`schema.guidance` before requesting validation. For a tool availability or
schema check, stop here.

To validate an evidenced proposal, call **`avanza_review_registry` again**
with `registry_actions` instead of `describe`. Each action has exactly `id`,
`tool`, `arguments`. Repeat the two exact scope IDs in `arguments`. Up to
20 actions and 20 distinct books, one change per book:

| Supported operation | Input specific to the operation |
|---|---|
| `avanza_position_strategy_register_batch` | `items` with `order_book_id`, instrument, live quantities and counts, classification, evidence and reviewed plan fields |
| `avanza_position_strategy_reconcile_campaign` | `orderbook_id`, every new `execution_ids` entry, `protection_reason`, `next_gate` |
| `avanza_position_campaign_baseline_register` | `items` with `orderbook_id`, `frozen_core_floor_pct`, `approval_source_id`, optional `pending_review_fingerprint` |

For example, these **synthetic arguments** describe a frozen campaign
with one new booked execution. The nested tool name selects the check;
do not call that tool directly for a read-only review.

```json
{
  "tenant_session_id": "demo-tenant",
  "account_id": "demo-account",
  "registry_actions": [{
    "id": "replay-1",
    "tool": "avanza_position_strategy_reconcile_campaign",
    "arguments": {
      "tenant_session_id": "demo-tenant",
      "account_id": "demo-account",
      "orderbook_id": "demo-book",
      "execution_ids": ["demo-fill"],
      "protection_reason": "The booked fill changed the reviewed holding.",
      "next_gate": "Recheck the remaining holding against both stop sides after the fill."
    }
  }]
}
```

Use every new booked BUY and SELL execution ID. `[]` is valid only for
verified exposure-only drift, not unknown history. `protection_reason`
explains the discrepancy; `next_gate` is the actual next review condition.
If either is unknown, request evidence instead of supplying filler.
A missing `next_gate` stops argument validation **before** replay. It says
nothing about chronology. Even `VALIDATED` only verifies this proposal
against the observed state; it neither records a repair nor clears a
protection requirement.

Never include `confirm`, `prune_stale`, `session_id` or `expected_fingerprint`.
These are checks against live facts, not a way to invoke a write. Retain the
`VALIDATED` result as `registry_review` with the exact proposal. A `BLOCKED`
result identifies the action, field and next step. Do not infer native terms
or read implementation files. The native packet check repeats validation;
a changed binding requires a new review. Separate sequential steps that
depend on an earlier change require fresh evidence and a new packet.

### Offline report and evidence

Run at repository root, against a private JSON input. No Avanza session,
registry, configuration secret or broker interface is opened by this command.

```bash
uv run python avanza_cli.py review --input output/run.json --output-dir output/run-review
```

Omit `--output-dir` to print only the operator summary. With an output
directory, the command publishes a new owner-only directory containing
`review.json`, `review.md`, `coverage.json`, `scheduler.json`, `governance.json`
and `operator.json` bound by the same review digest. It refuses to overwrite a
prior review. Only ready accounts also get a pinned handoff. A successful
render is **not** a passed review. For example, an
unavailable account produces a blocked record, not an empty portfolio:

```json
{
  "schema_version": 1,
  "review_id": "example",
  "as_of": "2026-03-10T20:30:00Z",
  "max_age_seconds": 300,
  "accounts": [{"tenant_session_id": "demo", "account_id": "example"}]
}
```

Use a frozen, timezone-aware `as_of` per evaluation, never a backdated
timestamp to renew evidence. List every assigned account. Add `capture` for
a full native result, `master` for the instrument master (`instruments[].accounts`),
`path` for the pinned path role (`generated_at`, `lots`, both current lot ID
sets), and `policy` for structured obligations. These fields, `price_paths[]`,
`previous_index`, `packet`, `previous_packet` and `verdict` accept decoded
objects or source references. In the top-level `sources` map each reference
to `{"file":"output/evidence.json","sha256":"..."}` with the actual file's
lowercase SHA-256. Only unlinked Markdown and JSON under `output/` or
`INSTRUCTIONS/` are supported. The previous index may be the previous
`review.json` reference. Supply `schedule_ref` for an active scheduler ledger.

- `policy.mandates` and `policy.schedule` are arrays. Each record has `id`,
  `source_ref`, `source_sha256`, `observed_at`, `expires_at`, and either
  `scope: "global"` or the exact tenant/account pair with optional
  `orderbook_id`. List mandatory refs in `policy.required_source_refs`.
  Mandates add `effective_at`, structured `rule` and `restriction` tokens,
  and optional `supersedes` IDs. Schedule records add `status`, `due_at`
  and optional `due_until`, IANA `timezone` and market. Supersession gaps,
  cycles, conflicts, failed source checks and ambiguous prose require review.
  Existing free-text mandates must be mapped and verified by their owner,
  never inferred by this tool. The index is not permission to trade.
- `allocations` require the exact scope and book, unique `allocation_id`,
  `sale_id`, `fill_id`, decimal `quantity` and `source_id`. Only explicit,
  unambiguous later posted fills beyond the publication day count. Prior
  reservations are historical, never restored shares. Missing master or
  history is a blocker. `price_paths` contains the exact scoped MCP results.
- `events` are observations, not broker commands. Each includes the exact
  tenant/account/book, `intent_id`, `event_id`, `observed_at`, `state`,
  `ordered_volume`, cumulative `filled_volume`, and `broker_id` when known.
  Include `valid_until` for active orders. The reducer preserves partial fills,
  rejection without a broker ID, unknown states and contradictory transitions.
- No review file updates a standing strategy, scheduler, streak, permission
  or publication. Verify all real identities, evidence and approvals separately.

### Versioned analyst packet and verdict

The analyst supplies an account's `proposal`, not the generated packet.
For example, for an inventory with exactly one book and a pinned `rules`
source, the analyst portion of a historical synthetic manifest could be:

```json
{
  "packet_id": "example-review",
  "analyst_model": "google-vertex/gemini-4-neon:high",
  "valid_until": "2026-03-10T20:34:00Z",
  "source_ids": ["rules"],
  "constraints": ["Review only"],
  "preconditions": ["Current evidence"],
  "unresolved_risks": [],
  "decisions": [{
    "orderbook_id": "1001", "disposition": "NO_ACTION_DECISION",
    "reason": "No action proposed in this fixture", "next_gate": "Next review",
    "actions": []
  }]
}
```

- Supply one explicit decision per book, including unchanged books. No missing
  decision or financial term is filled in. Use either `proposal` or `packet`,
  never both. Give every cited source a verified binding. For a revision
  reference the previous handoff under `sources` as `previous_packet`.
- For metadata only, add `proposal.registry_actions` and the matching
  `accounts[].registry_review` result from after the capture. Keep all
  broker `actions` empty. The CLI derives the registry binding separately.
- Run `review` with `--output-dir`. It derives scope, original timestamp,
  combined fingerprint, revision, predecessor and packet digest. Check
  `handoffs` in the operator summary. Only `READY_FOR_REVIEW` can emit one.
  `account_index` addresses the sorted report accounts. The filename hashes
  the exact request file bytes, **not** the canonical packet alone.
- Pass `handoff` (the returned `{file, sha256}` object), the exact two scope
  IDs, `transactions_from` and original `review_mode` to
  `avanza_validate_review_packet`. The local stdio proxy checks the owner-only
  `output/…/handoff-<sha256>.json` and forwards the request, never a path.
  Do not mix inline packet fields with a handoff. Check the returned digest.
  Include exactly one handoff path and hash in the advisor's task text.
  The reviewer must read the actual assigned values and independently
  revalidate; a `READY_FOR_REVIEW` result is not approval.
- Recheck the same handoff with the actual `verdict` and rerun the offline
  report with `packet` referencing the handoff and the same inputs. Return
  `BLOCKED` or `REVISE` to the analyst. Follow `issues`, `findings` and
  `next_steps` rather than guessing fields. `RECEIPT_UNAVAILABLE` or
  `NATIVE_EVIDENCE_CHANGED` requires a new full capture and rebuilt packet.
  Never derive a dependency hash from the receipt, combined or native hash.

The generated packet retains `schema_version: 1` independently of the
bridge review version. It has `packet_id`, `revision` (starts at 1),
`tenant_session_id`, `account_id`, combined `evidence_fingerprint` from the
offline report, original `evidence_as_of` (capture time), `valid_until`,
`analyst_model`, string lists `source_ids`, `constraints`, `preconditions`,
`unresolved_risks` and one `decisions` row per book. Each row has `orderbook_id`,
`disposition` (`ACTION_PREPARED`, `NO_ACTION_DECISION` or `EVIDENCE_BLOCKED`),
`reason`, `next_gate` and `actions`. Each proposed action has `id`, `tool`
and complete scoped `arguments`, without `confirm`. No quantity or price
is inferred. A revision supplies `predecessor_digest` and requires the actual
immediate predecessor. No supplied predecessor proves that none was omitted.

The verdict binds `packet_id`, `revision`, `packet_digest`, both scope keys,
`evidence_fingerprint`, `reviewer_model`, `fallback_used`, `fallback_reason`
(null without fallback), `reviewed_at`, `valid_until`, `result` (`APPROVE`,
`REVISE` or `BLOCKED`) and `findings` (empty only on approval). Provide the
original scope, `transactions_from`, `receipt_sha256`, `dependency_fingerprint`,
`packet`, original mode, and optionally `previous` and `verdict` only for
trusted inline validation clients. OMP reviewers must use a pinned handoff.
The bridge requires a remembered original receipt and matching fresh native
evidence. The coordinator must verify the model route, external dependencies
and latest revision. Neither hashes nor supplied model names authenticate a
reviewer. An expired or missing receipt requires a new capture.

### Review usage and duplicate work

Supply a `usage` object with the canonical OMP `session_id`, aware `started_at`,
decimal strings `warn_usd` and `budget_usd`, and optional `max_age_seconds`.
Give `--stats-db` explicitly. `--usage-only` checks the optional-work budget
without account inputs. It reads OMP counters, not message bodies or credentials.
Use an up-to-date OMP stats export. Missing, stale, ambiguous or unpriced data
stops optional work. Required verification, readback and safety cleanup continue.

For duplicate detection append each capture's `observation` to
`usage.observations` with an `actor` and `purpose` (`optional`, `required`,
`independent_refresh` or `readback`). Only equal scope, argument and result
fingerprints count as repeats. Size alone proves nothing. Costs are local
estimates, not invoices. The offline screening comparison is exercised by
`tests/test_review_workload.py`; its fixture inputs are synthetic.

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
