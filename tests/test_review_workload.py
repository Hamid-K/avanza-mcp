"""Compare model-bound screening payloads only, never execution or final governance checks."""

import json
from collections import Counter

import pytest

from avanza_mcp.mcp.proxy import mcp_tool_response
from avanza_mcp.review_delta import capture_summary
from tests.test_portfolio_review import START, make_review
from tests.test_position_strategy_audit import ACCOUNT, kernel, stop


def _text(results):
    return "\n".join(mcp_tool_response({"ok": True, "tool": name, "result": value})["content"][0]["text"]
                     for name, value in results.items())


@pytest.mark.parametrize("drift", [False, True], ids=["stable", "changed"])
def test_screening_coverage_and_payload(kernel, monkeypatch, tmp_path, drift):
    books = [str(1001 + i) for i in range(50)]
    broker, ctx, scope = make_review(kernel, monkeypatch, books)
    if drift:
        broker.portfolio["withOrderbook"][2]["volume"]["value"] += 1
        broker.stops[5]["trigger"]["value"] += 1
        broker.stops.append(stop(books[3], suffix="-error", status="ERROR"))
        broker.orders["orders"][4]["status"] = "FAILED"
        broker.stops = [s for s in broker.stops if s["orderbook"]["id"] != books[5]]
    pair = {"account_id": ACCOUNT, "tenant_session_id": ctx.session_id}
    read = kernel.execute_mcp_tool
    baseline = {
        "avanza_status": read("avanza_status", pair),
        "avanza_capabilities": read("avanza_capabilities", pair),
        "avanza_sessions": read("avanza_sessions", {}),
        "avanza_accounts": read("avanza_accounts", {"tenant_session_id": ctx.session_id}),
        "avanza_transactions": read("avanza_transactions", {**pair, "transactions_from": START,
            "transactions_to": "2026-03-10", "types": ["BUY", "SELL"], "include_raw": True, "max_elements": 20000}),
        "avanza_position_strategy_audit": read("avanza_position_strategy_audit", {**pair, "compact": True}),
        "avanza_ongoing_orders": read("avanza_ongoing_orders", {**pair, "compact": True, "refresh": True, "include_paper": False}),
        "avanza_stoploss_strategy_audit": read("avanza_stoploss_strategy_audit", {**pair, "compact": True}),
    }
    before = dict(broker.calls)
    broker.calls.clear()
    fresh = {"avanza_status": read("avanza_status", {**pair, "review_startup": True}),
             "avanza_portfolio_review": read("avanza_portfolio_review", scope)}
    after = dict(broker.calls)
    assert after == dict.fromkeys(("portfolio", "transactions", "stoplosses", "open_orders", "overview"), 1)
    audit = baseline["avanza_position_strategy_audit"]
    capture = fresh["avanza_portfolio_review"]
    assert capture["audit_complete"] == audit["complete"] is (not drift)
    assert capture["audit_governance_complete"] == audit["governance_complete"] is (not drift)
    current = {row["orderbook_id"]: row for row in capture["rows"]}
    assert sorted(current) == books
    for original in audit["position_strategy"]["positions"]:
        row = current[original["orderbook_id"]]
        coverage = original["broker_sell_protection"]
        assert row["holding"] == original["holding"] and row["protected_antal"] == coverage["protected_antal"]
        assert row["strategy_status"] == original["position_strategy_status"]
        assert row["protection_status"] == original["position_protection_status"]
        assert row["target_coverage"] == coverage["strategy_target_coverage_status"]
        assert row["classification"] == original["position_strategy"]["protection_classification"]
        assert row["campaign_status"] == original["position_strategy"]["campaign_status"]
    assert Counter((s["stop_loss_id"], s["side"], s["volume"], s["strategy_metadata_status"]) for row in current.values()
                   for s in row["stops"] if s["status"] == "ACTIVE") == Counter(
        (s["stop_loss_id"], s["side"], s["volume"], s["strategy_metadata_status"])
        for s in baseline["avanza_stoploss_strategy_audit"]["stoplosses"])
    assert {s["stop_loss_id"] for row in current.values() for s in row["stops"] if s["status"] == "ERROR"} == {
        s["stop_loss_id"] for s in audit["stop_errors"]}
    assert {o["order_id"] for row in current.values() for o in row["orders"] if o["status"] == "FAILED"} == {
        o["order_id"] for o in audit["order_errors"]}
    changed = read("avanza_portfolio_review", {**scope, "view": "changes",
                                                  "previous_fingerprint": capture["evidence_fingerprint"]})
    assert {r["orderbook_id"] for r in changed["rows"]} == (set(books[2:6]) if drift else set())
    brief = capture_summary(capture)
    assert brief["orderbook_ids"] == books and brief["omitted_row_count"] == len(books)
    assert brief["book_blockers"] == {b: r["blockers"] for b, r in current.items() if r["blockers"]}
    assert "rows" not in brief and "receipt_sha256" not in brief
    samples = {"baseline": _text(baseline), "fresh": _text(fresh), "repeat": _text({"avanza_portfolio_review": changed}),
               "summary": _text({**fresh, "avanza_portfolio_review": brief})}
    lengths = {name: len(payload.encode()) for name, payload in samples.items()}
    assert lengths["fresh"] < lengths["baseline"] and lengths["repeat"] < lengths["fresh"]
    assert lengths["summary"] < lengths["fresh"] / 4
    for name, payload in samples.items():
        (tmp_path / f"{name}.txt").write_text(payload, encoding="utf-8")
    print(json.dumps({"drift": drift, "bytes": lengths, "baseline_reads": before, "fresh_reads": after}, sort_keys=True))
