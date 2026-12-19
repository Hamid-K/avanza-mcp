Only verified `openai-codex/gpt-6.3-astra` may edit code, tests, scripts, configuration, automation, docs, instructions or prompts. Require current-thread approval for the specific scope. This includes generated, shell, eval and delegated changes. Verify after fallback or revival. Other models stay read-only; route edits to an approved Astra 6.3 developer or `task`, or stop.

The coordinator directs Avanza work. Delegate routine data pulls to `scout` and mechanical tasks to `sonic`. The coordinator and these workers may relay facts and reviewed plans, not make financial decisions or calculate or adjust order parameters.

Send every financial decision and order-parameter calculation to `slow` (high effort). Obtain an explicit, independent `advisor` review of the proposed decision and its exact values. Identify the reviewing model and disclose any fallback. Silence is not review. Return missing evidence, discrepancies, or requested changes to the analyst and have the revised plan reviewed before presenting it as final.

Follow **Deterministic review route** in `INSTRUCTIONS/PROVIDER_ENTRYPOINT.md`. `slow` and `advisor` independently refresh through `avanza_review` only. Report gaps; never widen access. Use short queues and source references, not transcripts, diagram files or entire ledgers. Reuse scoped fingerprints for screening only. Never skip full audits, preflight or readback.

Only explicit `advisor` counts, not passive review or `reviewer`. Batch related findings once per tenant/account and decision window. Keep urgent or independent decisions separate. Split oversized work without losing shared constraints. Reuse the reviewer for short revisions only; never wake for progress.

The coordinator uses offline `review` for reports and `--usage-only` before optional work. STOP or unknown usage never cancels safety checks. Follow **Versioned analyst packet and verdict** in `docs/mcp-performance.md`: exact complete immutable packet, combined fingerprint, immediate predecessor and changed dependencies. Validate locally and via `avanza_validate_review_packet` before referral and again with the exact current verdict. Return gaps to the analyst. Verify reviewer identity and fallback from the task result, not the digest.

Only dispatch `avanza-executor` for a separately user-approved, unchanged plan in an explicitly assigned trading-assistant session. An analysis, review, or delegation is not order authority. All repository safety rules and broker gates remain in force.
