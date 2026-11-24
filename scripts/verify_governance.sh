#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

export AVANZA_GOVERNANCE_SCOPE_FILE="${AVANZA_GOVERNANCE_SCOPE_FILE-$ROOT_DIR/.avanza_governance_scope.json}"
if [[ -z "${AVANZA_GOVERNANCE_SCOPE_FILE:-}" || ! -f "$AVANZA_GOVERNANCE_SCOPE_FILE" || ! -r "$AVANZA_GOVERNANCE_SCOPE_FILE" ]]; then
  echo "[governance] readable private AVANZA_GOVERNANCE_SCOPE_FILE or .avanza_governance_scope.json required before audits" >&2
  exit 1
fi
if [[ "$AVANZA_GOVERNANCE_SCOPE_FILE" -ef "$ROOT_DIR/governance-scope.example.json" ]]; then
  echo "[governance] the synthetic example is not private trading-evidence configuration" >&2
  exit 1
fi

echo "[governance] private scope preflight"
python3 - <<'PY'
from scripts.governance_scope import GovernanceScopeError, load_governance_scope

try:
    scope = load_governance_scope()
except GovernanceScopeError as exc:
    raise SystemExit(f"[governance] private scope preflight failed: {exc}") from exc
if scope.account_pairs == (("primary", "100001"), ("secondary", "200002")):
    raise SystemExit("[governance] synthetic example accounts are not private trading-evidence configuration")
PY

echo "[governance] private artifact pytest"
PYTEST_ADDOPTS= PYTHONWARNINGS=ignore python3 -m pytest -q --private-artifacts --browser-tests off -m private_artifact

echo "[governance] buyback ladder artifacts"
python3 scripts/verify_governance_review_streak.py
python3 scripts/build_buyback_daily_coverage_json.py
python3 scripts/verify_buyback_ladder_artifact.py
python3 scripts/build_forward_kpi_coverage_audit.py
python3 scripts/verify_forward_kpi_coverage_artifacts.py
python3 scripts/build_transaction_coverage_audit.py
python3 scripts/verify_transaction_coverage_artifacts.py
python3 scripts/build_scheduler_coverage_audit.py
python3 scripts/verify_scheduler_coverage_artifacts.py
python3 scripts/build_catalyst_coverage_audit.py
python3 scripts/verify_catalyst_coverage_artifacts.py
python3 scripts/enrich_instrument_strategy_scope.py
python3 scripts/enrich_portfolio_artifact_scope.py
python3 scripts/enrich_goal_completion_transaction_gate.py
python3 scripts/verify_portfolio_scope_artifacts.py
python3 scripts/verify_instrument_strategy_master.py
python3 scripts/verify_portfolio_control_artifacts.py
python3 scripts/verify_goal_completion_audit.py

echo "[governance] mandatory trading-evidence gate OK; no trade authority granted"
