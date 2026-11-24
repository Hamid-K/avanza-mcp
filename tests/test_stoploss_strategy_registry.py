import json
import stat

import pytest

from avanza_mcp.stoploss_strategy_registry import StopLossStrategyRegistry


def stop_row(
    *,
    stop_loss_id: str = "sl-1",
    volume: float = 5,
    trigger_type: str = "LESS_OR_EQUAL",
    trigger_value: float = 90,
    trigger_value_type: str = "MONETARY",
    side: str = "BUY",
    order_price: float = 90.5,
    order_price_type: str = "MONETARY",
) -> dict:
    return {
        "account_id": "acc-1",
        "stop_loss_id": stop_loss_id,
        "orderbook_id": "ob-1",
        "stock": "Test",
        "status": "ACTIVE",
        "side": side,
        "volume": volume,
        "trigger_type": trigger_type,
        "trigger_value": trigger_value,
        "trigger_value_type": trigger_value_type,
        "order_price": order_price,
        "order_price_type": order_price_type,
        "valid_until": "2026-09-30",
    }


def test_registry_persists_exact_metadata_and_detects_row_drift(tmp_path):
    path = tmp_path / "strategies.json"
    registry = StopLossStrategyRegistry(path)
    registry.register_existing(
        stop_row(),
        strategy_intent="DEEP_RESIDUAL",
        strategy_reason="Exact fixed residual from a reviewed sold slice.",
        tenant_session_id="personal",
        source="unit_test",
    )

    assert path.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    reloaded = StopLossStrategyRegistry(path)
    enriched = reloaded.enrich(stop_row())
    assert enriched["strategy_metadata_status"] == "RECORDED"
    assert enriched["strategy_intent"] == "DEEP_RESIDUAL"
    assert enriched["strategy_source"] == "UNIT_TEST"

    drifted = reloaded.enrich(stop_row(volume=4))
    assert drifted["strategy_metadata_status"] == "STALE_MISMATCH"
    assert drifted["strategy_metadata_mismatches"] == ["volume"]


def test_registry_batch_is_atomic_when_any_candidate_is_invalid(tmp_path):
    path = tmp_path / "strategies.json"
    registry = StopLossStrategyRegistry(path)
    with pytest.raises(ValueError, match="incompatible"):
        registry.register_many_existing(
            [
                {
                    "row": stop_row(stop_loss_id="sl-good"),
                    "strategy_intent": "CORE_RESTORATION",
                    "strategy_reason": "Reviewed core restoration.",
                },
                {
                    "row": stop_row(stop_loss_id="sl-bad"),
                    "strategy_intent": "TACTICAL_HARVEST",
                    "strategy_reason": "Wrong side on purpose.",
                },
            ],
            tenant_session_id="personal",
            source="unit_test",
        )

    assert registry.health()["entry_count"] == 0
    assert not path.exists()


def test_registry_reconcile_prunes_only_missing_exact_ids(tmp_path):
    registry = StopLossStrategyRegistry(tmp_path / "strategies.json")
    for stop_loss_id in ("sl-live", "sl-stale"):
        registry.register_existing(
            stop_row(stop_loss_id=stop_loss_id),
            strategy_intent="CORE_RESTORATION",
            strategy_reason="Reviewed core restoration.",
            tenant_session_id="personal",
            source="unit_test",
        )

    summary = registry.reconcile_account(
        "acc-1",
        [stop_row(stop_loss_id="sl-live")],
        prune_missing=True,
    )
    assert summary["complete"] is True
    assert summary["pruned_stop_loss_ids"] == ["sl-stale"]
    assert registry.lookup("acc-1", "sl-live") is not None
    assert registry.lookup("acc-1", "sl-stale") is None
    assert summary["registry"]["entry_count"] == 1


def test_corrupt_registry_is_read_only_until_repaired(tmp_path):
    path = tmp_path / "strategies.json"
    path.write_text("{not-json", encoding="utf-8")
    registry = StopLossStrategyRegistry(path)

    assert registry.health()["available"] is False
    enriched = registry.enrich(stop_row())
    assert enriched["strategy_metadata_status"] == "REGISTRY_UNAVAILABLE"
    with pytest.raises(RuntimeError, match="refusing to overwrite"):
        registry.register_existing(
            stop_row(),
            strategy_intent="CORE_RESTORATION",
            strategy_reason="Should not overwrite corrupt data.",
            tenant_session_id="personal",
            source="unit_test",
        )
    assert path.read_text(encoding="utf-8") == "{not-json"


def test_registry_json_is_versioned_and_account_scoped(tmp_path):
    path = tmp_path / "strategies.json"
    registry = StopLossStrategyRegistry(path)
    registry.register_existing(
        stop_row(),
        strategy_intent="CORE_RESTORATION",
        strategy_reason="Reviewed core restoration.",
        tenant_session_id="personal",
        source="unit_test",
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert set(payload["accounts"]) == {"acc-1"}
    assert set(payload["accounts"]["acc-1"]["stops"]) == {"sl-1"}


def register_test_stop(registry, row):
    return registry.register_existing(
        row,
        strategy_intent="CORE_RESTORATION",
        strategy_reason="Reviewed core restoration.",
        tenant_session_id="test",
        source="unit_test",
    )


def test_scoped_stop_audit_excludes_unrelated_stale_metadata(tmp_path):
    path = tmp_path / "strategies.json"
    registry = StopLossStrategyRegistry(path)
    selected = stop_row()
    other = {**stop_row(stop_loss_id="sl-other"), "orderbook_id": "ob-other"}
    register_test_stop(registry, selected)
    register_test_stop(registry, other)
    before = path.read_bytes()
    full = registry.reconcile_account("acc-1", [selected])
    scoped = registry.reconcile_account("acc-1", [selected], orderbook_ids=["ob-1"])
    assert scoped["complete"] is True
    assert scoped["account_complete"] is None
    assert scoped["recorded_count"] == scoped["row_count"] == 1
    assert full == registry.reconcile_account("acc-1", [selected], orderbook_ids=None)
    assert path.read_bytes() == before

    closed = registry.reconcile_account("acc-1", [selected], orderbook_ids=["ob-other"])
    assert closed["complete"] is True
    assert closed["row_count"] == 0
    assert "stale_stop_loss_ids" not in closed
    assert "not_found_orderbook_ids" not in closed
    assert registry.lookup("acc-1", "sl-other") is not None
    assert path.read_bytes() == before


def test_scoped_empty_stop_audit_does_not_borrow_foreign_rows(tmp_path):
    path = tmp_path / "strategies.json"
    registry = StopLossStrategyRegistry(path)
    foreign = {**stop_row(), "account_id": "foreign-account"}
    register_test_stop(registry, foreign)
    before = path.read_bytes()
    audit = registry.reconcile_account("acc-1", [foreign], orderbook_ids=["ob-1"])
    assert audit["complete"] is True
    assert audit["row_count"] == 0
    assert audit["recorded_count"] == 0
    assert "not_found_orderbook_ids" not in audit
    assert path.read_bytes() == before


@pytest.mark.parametrize("scope", [None, ["ob-1"]])
def test_stop_registry_unavailable_empty_audit_never_passes(tmp_path, scope):
    path = tmp_path / "strategies.json"
    path.write_text("{not-json", encoding="utf-8")
    registry = StopLossStrategyRegistry(path)
    before = path.read_bytes()
    audit = registry.reconcile_account("acc-1", [], orderbook_ids=scope)
    assert audit["row_count"] == 0
    assert audit["registry"]["available"] is False
    assert audit["complete"] is False
    assert audit["scoped_complete"] is False
    assert path.read_bytes() == before


@pytest.mark.parametrize("scope", [[], [""], ["   "], "ob-1", {"ob-1": True}, [None], [1]])
def test_scoped_stop_audit_rejects_empty_or_malformed_scope(tmp_path, scope):
    registry = StopLossStrategyRegistry(tmp_path / "strategies.json")
    with pytest.raises(ValueError, match="orderbook_ids"):
        registry.reconcile_account("acc-1", [], orderbook_ids=scope)


def test_scoped_stop_audit_rejects_pruning_without_changing_bytes(tmp_path):
    path = tmp_path / "strategies.json"
    registry = StopLossStrategyRegistry(path)
    register_test_stop(registry, stop_row())
    before = path.read_bytes()
    with pytest.raises(ValueError, match="cannot prune"):
        registry.reconcile_account("acc-1", [], orderbook_ids=["ob-1"], prune_missing=True)
    assert path.read_bytes() == before


@pytest.mark.parametrize("changed", ["trigger_value", "trigger_type", "order_price", "volume", "orderbook_id"])
def test_scoped_stop_audit_preserves_exact_fingerprint_checks(tmp_path, changed):
    path = tmp_path / "strategies.json"
    registry = StopLossStrategyRegistry(path)
    row = stop_row()
    register_test_stop(registry, row)
    values = {"trigger_value": 89, "trigger_type": "MORE_OR_EQUAL", "order_price": 89.5, "volume": 4, "orderbook_id": "ob-reassigned"}
    drifted = {**row, changed: values[changed]}
    before = path.read_bytes()
    full = registry.reconcile_account("acc-1", [drifted])
    scoped = registry.reconcile_account("acc-1", [drifted], orderbook_ids=["ob-1"])
    assert scoped["complete"] == full["complete"] is False
    assert scoped["mismatch_count"] == 1
    assert scoped["mismatched_stop_loss_ids"] == full["mismatched_stop_loss_ids"] == ["sl-1"]
    assert path.read_bytes() == before


def test_scoped_stop_audit_keeps_unregistered_selected_rows(tmp_path):
    registry = StopLossStrategyRegistry(tmp_path / "strategies.json")
    audit = registry.reconcile_account(
        "acc-1",
        [stop_row(), {**stop_row(stop_loss_id="sl-other"), "orderbook_id": "ob-other"}],
        orderbook_ids=(value for value in ["ob-1", " ob-1 "]),
    )
    assert audit["row_count"] == audit["missing_count"] == 1
    assert audit["missing_stop_loss_ids"] == ["sl-1"]
    assert audit["requested_orderbook_ids"] == ["ob-1"]
    assert audit["complete"] is False


def test_scoped_stop_audit_accepts_healthy_zero_stop_instrument(tmp_path):
    path = tmp_path / "strategies.json"
    registry = StopLossStrategyRegistry(path)
    full = registry.reconcile_account("acc-1", [])
    scoped = registry.reconcile_account("acc-1", [], orderbook_ids=["core-marker"])
    assert scoped["complete"] == full["complete"] is True
    assert scoped["row_count"] == scoped["missing_count"] == 0
    assert scoped["registry"]["available"] is True
    assert not path.exists()


def test_core_stop_strategy_summary_forwards_instrument_scope(tmp_path):
    from avanza_mcp.core.stoploss_strategy import CoreStopLossStrategyMixin

    core = CoreStopLossStrategyMixin()
    core.stoploss_strategy_registry = StopLossStrategyRegistry(tmp_path / "strategies.json")
    audit = core.stoploss_strategy_summary("acc-1", [stop_row()], orderbook_ids=["ob-1"])
    assert audit["audit_scope"] == "INSTRUMENT"
    assert audit["requested_orderbook_ids"] == ["ob-1"]


@pytest.mark.parametrize("account", [None, {}, {"stops": []}, {"stops": {"sl-1": "invalid"}}])
def test_malformed_stop_registry_structure_never_passes_empty_audit(tmp_path, account):
    path = tmp_path / "strategies.json"
    path.write_text(json.dumps({"version": 1, "accounts": {"acc-1": account}}), encoding="utf-8")
    before = path.read_bytes()
    registry = StopLossStrategyRegistry(path)
    for scope in (None, ["ob-1"]):
        audit = registry.reconcile_account("acc-1", [], orderbook_ids=scope)
        assert audit["registry"]["available"] is False
        assert audit["complete"] is False
    assert path.read_bytes() == before
