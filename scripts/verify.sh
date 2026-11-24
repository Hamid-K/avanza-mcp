#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "[verify] py_compile"
python3 -m py_compile avanza_cli.py tests/test_cli.py tests/test_tui_helpers.py

echo "[verify] compileall"
python3 -m compileall -q avanza_cli.py avanza_mcp scripts tests

echo "[verify] pytest"
set +e
PYTEST_ADDOPTS= PYTHONWARNINGS=ignore python3 -m pytest -q --browser-tests required -m 'not private_artifact'
pytest_status=$?
set -e

if (( pytest_status != 0 )); then
  echo "[verify] pytest failed with status ${pytest_status}" >&2
  exit "$pytest_status"
fi

echo "[verify] code gate OK; mandatory trading-evidence audits are separate (scripts/verify_governance.sh)"
