#!/usr/bin/env bash
# Explicitly rebuild local derived evidence. This does not publish a release or verify completion.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/verify_governance.sh"
governance_preflight "$@"
if [[ -n "$strict" ]]; then
  echo '[governance] --require-complete belongs to verification, not regeneration' >&2
  exit 2
fi
python3 - "$publication_root" "$release_id" <<'PY'
from pathlib import Path
import sys
from scripts.enrich_r17_economic_classification import read_pinned_five_role_governance_release
from scripts.verify_buyback_ladder_artifact import validate_five_role_governance_publication

root, expected = sys.argv[1:]
release = read_pinned_five_role_governance_release(Path(root), expected_release_id=expected)
errors = validate_five_role_governance_publication(release, expected_release_id=expected)
if errors:
    raise SystemExit("; ".join(errors))
PY
for builder in build_buyback_daily_coverage_json build_forward_kpi_coverage_audit \
    build_transaction_coverage_audit build_scheduler_coverage_audit build_catalyst_coverage_audit \
    enrich_instrument_strategy_scope enrich_portfolio_artifact_scope; do
  check_governance_pin
  python3 "scripts/$builder.py"
done
check_governance_pin
python3 scripts/enrich_goal_completion_transaction_gate.py "${pin[@]}"
check_governance_pin
echo "[governance] regenerated derived evidence against $release_id; verification is separate"
