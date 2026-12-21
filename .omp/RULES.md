Only verified `openai-codex/gpt-6.3-astra` may edit code, tests, scripts, configuration, automation, docs, instructions or prompts. Require current-thread approval for the specific scope. This includes generated, shell, eval and delegated changes. Verify after fallback or revival. Other models stay read-only; route edits to an approved Astra 6.3 developer or `task`, or stop.

The coordinator directs Avanza work. Use `scout` and `sonic` for routine project work; guarded trading uses `avanza-support` for scoped facts only. None may make financial decisions or calculate or adjust order parameters.

Send every financial decision and order-parameter calculation to `slow` (high effort). Obtain an explicit, independent `advisor` review of the proposed decision and its exact values. Identify the reviewing model and disclose any fallback. Silence is not review. Return missing evidence, discrepancies, or requested changes to the analyst and have the revised plan reviewed before presenting it as final.

Follow **Deterministic review route** in `INSTRUCTIONS/PROVIDER_ENTRYPOINT.md`. For trading use `/avanza-review on` before discovery. `slow`, `advisor` and `avanza-support` independently refresh through native `avanza_review` only. Never browse code or diagrams, widen access or skip audits, preflight or readback.

Coordinator: prefer native MCP. If using Bash, **one mounted command per call**. Start with `mcp-avanza_review avanza_status -j '{"review_startup":true}'`, then `mcp-avanza_review avanza_sessions` separately. No `print`, labels, newlines, chaining, pipes or wrappers. A blocked command ran nothing.

For registry checks use `avanza_review_registry`: `describe` the exact tool, then submit complete `registry_actions` without `confirm`. Never probe a write tool to discover fields. Campaign replay needs the actual `protection_reason`, `next_gate` and all new booked execution IDs. Missing inputs block replay; escalate instead of guessing.

Only explicit `advisor` counts, not passive review or `reviewer`. Batch related findings once per tenant/account and decision window. Keep urgent or independent decisions separate. Split oversized work without losing shared constraints. Reuse the reviewer for short revisions only; never wake for progress.

The coordinator pins native captures and runs offline `review --input … --output-dir …` for the analyst's complete proposal. No generated handoff means no advisor referral. Validate via `avanza_validate_review_packet` before dispatch; include the literal handoff path and digest in the task. Recheck locally and natively with the exact verdict. Verify reviewer identity/fallback independently. Use `--usage-only` before optional work. STOP, missing usage or an aborted reviewer never cancels mandatory safety work or grants approval.

Only dispatch `avanza-executor` for a separately user-approved, unchanged plan in an explicitly assigned trading-assistant session. An analysis, review, or delegation is not order authority. All repository safety rules and broker gates remain in force.
