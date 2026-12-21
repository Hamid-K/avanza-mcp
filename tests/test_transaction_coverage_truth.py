"""Public coverage contract: synthetic sources and an independently configured account pair."""

import copy
import json

import pytest

from scripts import build_transaction_coverage_audit as tx
from scripts.governance_scope import load_governance_scope
from scripts.verify_transaction_coverage_artifacts import validate


AS_OF = "2040-04-04T17:10:00+02:00"
SALE_DATE = "2040-04-02"
SOURCE_TIME = "2040-04-04T14:00:00Z"


@pytest.fixture
def evidence(tmp_path):
    roles = [("primary", "alpha", "111", "North Team", "SUN_A", 2),
             ("secondary", "beta", "222", "South Team", "SUN_A", 3)]
    config = {"schema_version": 1, "accounts": {}, "expectations": {"manual_exits": []}}
    period = "2040-03-01 through 2040-03-31"
    clean = {"accounts": {}, "scope": [], "historical_transaction_reconciliation": {
        "period": period, "raw_values_retained": True},
        "validation": {"history_unmatched_rows": 0, "history_account_position_rows_reconciled": 2}}
    history = {"accounts": {}, "source_period": period, "generated_at": "2040-04-01T10:00:00Z",
               "identity_caveat": "Normalized summaries are not raw records.", "validation": {"account_position_rows": 2}}
    t1 = {"scope": {}, "as_of": "2040-04-03T08:00:00Z", "available_evidence": {
        "manual_exit_transactions": [], "executed_transactions": {"truncation_risk": False}}}
    overlay = {"artifact": "PORTFOLIO_TRANSACTION_LIVE_REFRESH", "generated_at": SOURCE_TIME,
               "authority": {"broker_mutation": False, "registry_mutation": False, "paper_mutation": False, "trade_authority": False},
               "window": {"from": "2040-03-01", "to": "2040-04-04", "executed_only": True, "max_elements": 50},
               "accounts": [], "manual_exit_date_checks": [], "date_groups": {}, "reconciliation": {
                   "manual_exit_rows_checked": 2, "manual_exit_rows_with_same_day_related_buy": 0,
                   "same_day_buy_attribution": "PROVEN_SCOPED_RECONCILIATION"}}
    for role, tenant, account, label, ticker, quantity in roles:
        ident = {"tenant_session_id": tenant, "account_id": account}
        config["accounts"][role] = {**ident, "display_name": label}
        config["expectations"]["manual_exits"].append({"account": role, "ticker": ticker, "quantity": quantity})
        position = {"instrument": "Synthetic Sun", "orderbook_id": "900", "account": label}
        clean["scope"].append(ident)
        clean["accounts"][label] = {"positions": [{**position, "ticker": ticker}]}
        history["accounts"][label] = {"current_position_rows": 1, "rows": [
            {**position, "raw": {"transactions": 1}, "exact_text_dedup_floor": {"transactions": 1}}]}
        t1["scope"][tenant] = ident
        t1["available_evidence"]["manual_exit_transactions"].append(f"{label} {ticker} {quantity} on {SALE_DATE}")
        t1["available_evidence"]["executed_transactions"][f"{tenant}_{account}"] = 1
        overlay["accounts"].append({**ident, "returned_count": 7, "fetched_count": 9, "truncation_risk": False})
        overlay["manual_exit_date_checks"].append({**ident, "trade_date": SALE_DATE, "ticker": ticker,
            "same_day_sell_rows": 1, "same_day_buy_rows": 0, "same_day_related_buy_rows": 0})
        overlay["date_groups"][f"{tenant}_{SALE_DATE}"] = [
            {"trade_date": SALE_DATE, "orderbook_id": "900", "type": "SELL", "volume": -quantity}]
    path = tmp_path / "scope.json"
    path.write_text(json.dumps(config))
    return dict(clean=clean, history=history, t1=t1, live_overlay=overlay, scope=load_governance_scope(path))


def test_alt_scope_uses_source_counts_and_independent_clock(evidence):
    report = tx.build_audit(**evidence, generated_at=AS_OF)
    assert validate(report, **evidence, as_of=AS_OF) == []
    assert report["status"] == tx.LIVE
    recent = report["recent_transaction_evidence"]
    assert recent["as_of"] == SOURCE_TIME
    assert recent["executed_transaction_counts"] == {"North Team": 7, "South Team": 7}
    assert recent["truncation_risk_reported_by_source"] is False
    assert {r["id"] for r in report["completion_blockers"]} == {"TX1"}
    # The replay crossed Stockholm midnight, but only the calendar date in UTC still matches.
    next_day = "2040-04-04T22:01:00Z"
    assert any("stale" in e for e in validate(report, **evidence, as_of=next_day))
    assert validate(report, **evidence, as_of="2040-04-04T10:00:00Z")
    archived = tx.build_audit(**evidence, generated_at=next_day)
    assert archived["status"] == tx.HISTORICAL
    assert archived["freshness"]["recent_overlay_as_of"] == SOURCE_TIME
    assert archived["freshness"]["requires_new_scoped_live_refresh_before_action"] is True
    assert validate(archived, **evidence, as_of=next_day) == []
    assert any("cannot clear" in e for e in validate(archived, **evidence, as_of=next_day, require_current=True))


@pytest.mark.parametrize("corrupt", [
    lambda o: o["accounts"].pop(),
    lambda o: o["accounts"].__setitem__(1, o["accounts"][0]),
    lambda o: o["accounts"][0].update(account_id="222"),
    lambda o: o["accounts"][0].update(truncation_risk=True),
    lambda o: o["accounts"][0].pop("truncation_risk"),
    lambda o: o["accounts"][0].update(returned_count=True),
    lambda o: o["accounts"][0].update(fetched_count=50),
    lambda o: o["accounts"][0].update(window={**o["window"], "from": SALE_DATE}),
    lambda o: o["window"].pop("from"),
    lambda o: o["window"].update(to=SALE_DATE),
    lambda o: o["manual_exit_date_checks"].__setitem__(1, o["manual_exit_date_checks"][0]),
    lambda o: o["manual_exit_date_checks"][0].update(trade_date="2040-04-03"),
    lambda o: o["manual_exit_date_checks"][0].update(same_day_related_buy_rows=False),
    lambda o: o["manual_exit_date_checks"][0].pop("same_day_sell_rows"),
    lambda o: o["reconciliation"].update(manual_exit_rows_checked=1),
    lambda o: o["date_groups"].pop(f"beta_{SALE_DATE}"),
    lambda o: o["date_groups"][f"beta_{SALE_DATE}"][0].update(account_id="111"),
    lambda o: o["date_groups"][f"beta_{SALE_DATE}"][0].update(volume=-2),
    lambda o: o["date_groups"][f"beta_{SALE_DATE}"][0].update(orderbook_id="901"),
    lambda o: o["date_groups"][f"beta_{SALE_DATE}"].append(o["date_groups"][f"beta_{SALE_DATE}"][0]),
    lambda o: o["date_groups"][f"beta_{SALE_DATE}"].append({"trade_date": SALE_DATE, "orderbook_id": "900", "type": "BUY", "volume": 1}),
    lambda o: o.update(generated_at="2040-04-04T19:00:00+02:00"),
    lambda o: o.update(generated_at="2040-04-04T12:00:00"),
    lambda o: o.clear(),
], ids=["missing-account", "duplicate-account", "wrong-account", "truncated", "unknown-truncation", "bool-source-count",
        "source-at-limit", "account-window", "missing-window", "wrong-end-date", "duplicate-exit", "wrong-exit-date",
        "bool-buy-count", "missing-sell-count", "source-exit-count", "missing-day-window", "foreign-booking",
        "other-quantity", "other-book", "duplicate-booking", "unreported-related-buy", "future-read", "naive-read", "empty-overlay"])
def test_source_gap_never_proves_current_and_invalidates_previous_current_claim(evidence, corrupt):
    claimed = copy.deepcopy(tx.build_audit(**evidence, generated_at=AS_OF))
    corrupt(evidence["live_overlay"])
    report = tx.build_audit(**evidence, generated_at=AS_OF)
    assert report["status"] == tx.HISTORICAL
    assert report["freshness"]["current_live_verified"] is False
    assert report["same_day_buy_fill_review"]["same_day_buy_fill_rows"] is None
    assert {r["id"] for r in report["completion_blockers"]} == {"TX1", "TX2", "TX3"}
    assert validate(claimed, **evidence, as_of=AS_OF)


@pytest.mark.parametrize("flag,expected", [(True, True), (None, None), ("false", None)])
def test_unknown_is_not_no_truncation(evidence, flag, expected):
    evidence["live_overlay"]["accounts"][0]["truncation_risk"] = flag
    report = tx.build_audit(**evidence, generated_at=AS_OF)
    assert report["recent_transaction_evidence"]["truncation_risk_reported_by_source"] is expected
    assert report["freshness"]["current_live_verified"] is False


def test_missing_or_unparseable_stamped_sale_cannot_be_substituted_by_same_length_overlay(evidence):
    sales = evidence["t1"]["available_evidence"]["manual_exit_transactions"]
    sales[1] = sales[0]
    report = tx.build_audit(**evidence, generated_at=AS_OF)
    assert report["freshness"]["current_live_verified"] is False
    assert any("manual-exit coverage mismatch" in e for e in validate(report, **evidence, as_of=AS_OF))
    sales[1] = "South Team SUN_A 3 trailing junk on " + SALE_DATE
    report = tx.build_audit(**evidence, generated_at=AS_OF)
    assert report["recent_transaction_evidence"]["manual_exit_rows"][1]["parse_status"] == "UNPARSED"
    assert report["freshness"]["current_live_verified"] is False


def test_unrelated_same_day_buy_is_counted_but_not_attributed(evidence):
    source = evidence["live_overlay"]
    source["date_groups"][f"alpha_{SALE_DATE}"].append(
        {"trade_date": SALE_DATE, "orderbook_id": "unrelated", "type": "BUY", "volume": 4})
    source["manual_exit_date_checks"][0]["same_day_buy_rows"] = 1
    report = tx.build_audit(**evidence, generated_at=AS_OF)
    assert validate(report, **evidence, as_of=AS_OF, require_current=True) == []
    row = report["same_day_buy_fill_review"]["same_day_buy_fill_rows"][0]
    assert (row["same_day_buy_rows"], row["same_day_related_buy_rows"]) == (1, 0)


def test_missing_historical_source_count_or_date_cannot_be_filled_from_live_overlay(evidence):
    evidence["history"]["validation"].pop("account_position_rows")
    evidence["t1"].pop("as_of")
    report = tx.build_audit(**evidence, generated_at=AS_OF)
    assert report["status"] == tx.INCOMPLETE
    assert report["recent_transaction_evidence"]["manual_exits_as_of"] is None
    assert report["freshness"]["requires_new_scoped_live_refresh_before_action"] is True
    assert validate(report, **evidence, as_of=AS_OF, require_current=True)


def test_validator_rejects_relabelled_history_and_invented_live_totals(evidence):
    report = tx.build_audit(**evidence, generated_at=AS_OF)
    report["historical_account_position_rows"][1] = report["historical_account_position_rows"][0]
    report["recent_transaction_evidence"]["executed_transaction_counts"]["South Team"] = 1
    errors = validate(report, **evidence, as_of=AS_OF)
    assert any("historical South Team source count mismatch" in e for e in errors)
    assert any("transaction counts" in e for e in errors)


def test_absent_overlay_preserves_stamped_counts_not_live_zeros(evidence):
    previously_current = tx.build_audit(**evidence, generated_at=AS_OF)
    evidence["live_overlay"] = None
    assert any("unavailable" in e for e in validate(previously_current, **evidence, as_of=AS_OF))
    report = tx.build_audit(**evidence, generated_at=AS_OF)
    assert report["status"] == tx.HISTORICAL
    assert report["recent_transaction_evidence"]["executed_transaction_counts"] == {"North Team": 1, "South Team": 1}
    assert report["freshness"]["live_window"] is None
    assert validate(report, **evidence, as_of=AS_OF) == []
