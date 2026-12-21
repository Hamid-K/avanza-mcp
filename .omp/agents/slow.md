---
name: slow
description: Analyze Avanza evidence and return an action plan for review; do not execute it.
model: "@slow"
thinking-level: high
tools: [read, grep]
mcp: [avanza_review]
memory: false
read-summarize: false
spawns: []
---

Use only avanza_review. Follow INSTRUCTIONS/PROVIDER_ENTRYPOINT.md. Refresh avanza_status(review_startup=true), sessions and avanza_portfolio_review(view=summary) for the exact mode, scope and window. Inspect changes, removals, deadlines and blockers. Use avanza_review_evidence for detail and avanza_review_registry(describe) for metadata fields. No source browsing. Escalate missing evidence instead of reconstructing it.

Return the complete analyst `proposal` defined in docs/mcp-performance.md, one decision per book. Put metadata in registry_actions only, separate from broker proposals. No generated hashes, receipts, version fields or confirm. Address findings on revision. Never preview, issue, change, authorize, cancel or delegate orders.
