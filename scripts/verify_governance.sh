#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"

# Both entry points must select the same private scope and immutable release.
governance_preflight() {
  cd "$ROOT_DIR"
  publication_root="$ROOT_DIR/output/five-role-publication"
  local expected='' target
  strict=''
  while (($#)); do
    case "$1" in
      --publication-root) publication_root="${2:?missing publication root}"; shift 2 ;;
      --expected-current-release-id) expected="${2:?missing release ID}"; shift 2 ;;
      --require-complete) strict='--require-complete'; shift ;;
      *) echo "[governance] unknown argument: $1" >&2; return 2 ;;
    esac
  done

  export PYTHONDONTWRITEBYTECODE=1
  export AVANZA_GOVERNANCE_SCOPE_FILE="${AVANZA_GOVERNANCE_SCOPE_FILE-$ROOT_DIR/.avanza_governance_scope.json}"
  if [[ -z "$AVANZA_GOVERNANCE_SCOPE_FILE" || ! -f "$AVANZA_GOVERNANCE_SCOPE_FILE" || ! -r "$AVANZA_GOVERNANCE_SCOPE_FILE" ]]; then
    echo "[governance] readable private AVANZA_GOVERNANCE_SCOPE_FILE or .avanza_governance_scope.json required before audits" >&2
    return 1
  fi
  if [[ "$AVANZA_GOVERNANCE_SCOPE_FILE" -ef "$ROOT_DIR/governance-scope.example.json" ]]; then
    echo "[governance] the synthetic example is not private trading-evidence configuration" >&2
    return 1
  fi

  python3 - <<'PY'
from scripts.governance_scope import GovernanceScopeError, load_governance_scope

try:
    scope = load_governance_scope()
except GovernanceScopeError as exc:
    raise SystemExit(f"[governance] private scope preflight failed: {exc}") from exc
if scope.account_pairs == (("primary", "100001"), ("secondary", "200002")):
    raise SystemExit("[governance] synthetic example accounts are not private trading-evidence configuration")
PY
  publication_root="$(cd -- "$publication_root" && pwd -P)"
  target="$(readlink "$publication_root/current")" || { echo '[governance] current release pointer missing or not a symlink' >&2; return 1; }
  if [[ ! "$target" =~ ^releases/([0-9a-f]{64})$ ]]; then
    echo '[governance] invalid current release pointer' >&2
    return 1
  fi
  release_id="${BASH_REMATCH[1]}"
  if [[ -n "$expected" && "$expected" != "$release_id" ]]; then
    echo '[governance] current release differs from expected release' >&2
    return 1
  fi
  pin=(--publication-root "$publication_root" --expected-current-release-id "$release_id")
  check_governance_pin
}

check_governance_pin() {
  local dir="$publication_root/releases/$release_id"
  if [[ "$(readlink "$publication_root/current")" != "releases/$release_id" || -L "$publication_root/releases" || -L "$dir" || ! -f "$dir/publication.json" || -L "$dir/publication.json" ]]; then
    echo '[governance] published release changed, is missing or is linked' >&2
    return 1
  fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  governance_preflight "$@"
  echo "[governance] verifying existing evidence; release $release_id"
  PYTEST_ADDOPTS= PYTHONWARNINGS=ignore python3 -m pytest -q -p no:cacheprovider --private-artifacts --browser-tests off -m private_artifact
  python3 scripts/verify_governance_review_streak.py ${strict:+"$strict"}
  python3 scripts/verify_buyback_ladder_artifact.py "${pin[@]}"
  python3 scripts/verify_forward_kpi_coverage_artifacts.py
  python3 scripts/verify_transaction_coverage_artifacts.py ${strict:+"$strict"}
  python3 scripts/verify_scheduler_coverage_artifacts.py
  python3 scripts/verify_catalyst_coverage_artifacts.py
  python3 scripts/verify_portfolio_scope_artifacts.py
  python3 scripts/verify_instrument_strategy_master.py
  python3 scripts/verify_portfolio_control_artifacts.py
  python3 scripts/verify_goal_completion_audit.py "${pin[@]}" ${strict:+"$strict"}
  check_governance_pin
  if [[ -n "$strict" ]]; then
    echo '[governance] strict completion gate OK; no trade authority granted'
  else
    echo '[governance] structural gate OK; not an objective completion claim; no trade authority granted'
  fi
fi
