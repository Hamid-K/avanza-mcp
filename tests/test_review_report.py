"""One fixed review clock, offline inputs only. No account files or real usage DB."""

from datetime import timedelta
import hashlib
import json

import pytest

from avanza_mcp import review_io
from avanza_mcp.cli import build_parser
from avanza_mcp.review_contract import digest
from avanza_mcp.review_inventory import reconcile_inventory
from avanza_mcp.review_lifecycle import lifecycle
from avanza_mcp.review_report import build_review
from tests.test_portfolio_review import START, NOW, capture, make_review, trade
from tests.test_position_strategy_audit import ACCOUNT, kernel


SCOPE = {"tenant_session_id": "synthetic-tenant", "account_id": ACCOUNT}
HASHES = {"rules": hashlib.sha256(b"Synthetic policy").hexdigest()}


def history(*lots):
    return {"generated_at": START + "T20:00:00Z", "lots": list(lots),
            "current_accounting_open_lot_ids": [lot["sale_lot_id"] for lot in lots if lot["accounting_open_path"]],
            "current_economically_unrestored_lot_ids": [lot["sale_lot_id"] for lot in lots if lot["economically_unrestored_path"]]}


def lot(book="flat"):
    return {**SCOPE, "orderbook_id": book, "sale_transaction_id": "old", "sale_lot_id": "old-lot",
            "sale_timestamp": "2026-03-03", "normalized_sold_quantity_exact": "4",
            "qualifying_filled_quantity_exact": "1", "economic_unrestored_quantity_exact": "3",
            "accounting_unreserved_quantity_exact": "0", "active_unfilled_reservation_quantity_exact": "3",
            "economically_unrestored_path": True, "accounting_open_path": False}


def scope_input(snapshot):
    source = {**SCOPE, "source_ref": "rules", "source_sha256": HASHES["rules"],
              "observed_at": "2026-03-09T12:00Z", "expires_at": "2026-03-19T15:00Z"}
    policy = {"mandates": [{**source, "id": "m1", "effective_at": source["observed_at"],
                              "rule": "review", "restriction": "independent"}],
              "schedule": [{**source, "id": "s1", "status": "PENDING", "due_at": "2026-03-11T15:00Z"}]}
    master = {"instruments": [{"accounts": [{**SCOPE, "orderbook_id": "1001", "holding": "10"}]}]}
    return {**SCOPE, "capture": snapshot, "master": master, "path": history(), "policy": policy}


def manifest(account):
    return {"schema_version": 1, "as_of": NOW.isoformat(), "review_id": "offline", "accounts": [account]}


def evaluate(account, when=NOW):
    return build_review(manifest(account), source_hashes=HASHES, as_of=when)["accounts"][0]


def test_freshness_and_dependencies_prevent_false_unchanged(kernel, monkeypatch):
    _, _, scope = make_review(kernel, monkeypatch)
    record = scope_input(capture(kernel, scope))
    first = evaluate(record)
    assert first["coverage"]["material_with_sell"] == 2 and first["coverage"]["active_sell_rows"] == 2
    assert first["coverage"]["dispositions"] == {"UNREVIEWED": 2}
    assert first["status"] == "AWAITING_ANALYSIS" and first["blockers"] == ["ANALYST_PACKET_MISSING"]
    record["previous_index"] = first["comparison"]
    repeated = evaluate(record, NOW + timedelta(seconds=1))
    assert repeated["changes"]["unchanged_count"] == 2
    assert repeated["evidence_fingerprint"] == first["evidence_fingerprint"]
    record["policy"]["schedule"].append({**record["policy"]["schedule"][0], "id": "only-1", "orderbook_id": "1001",
                                          "due_at": "2026-03-10T20:30Z"})
    due = evaluate(record)
    assert due["changes"]["reasons"] == {"1001": ["DEPENDENCY_CHANGED", "REVIEW_REQUIRED"]}
    assert due["policy"]["due"][0]["id"] == "only-1"
    expired = evaluate(record, NOW + timedelta(seconds=300))
    assert {"STALE_OVERVIEW", "STALE_TRANSACTIONS", "STALE_OPEN_ORDERS"} <= set(expired["blockers"])
    assert expired["changes"]["unchanged_count"] == 0
    record["capture"]["rows"][0]["holding"] += 1
    with pytest.raises(ValueError, match="fingerprint"):
        evaluate(record)


def test_native_and_offline_review_same_exact_packet_no_implicit_authority(kernel, monkeypatch):
    _, _, scope = make_review(kernel, monkeypatch, ("1001",))
    entry = scope_input(capture(kernel, scope))
    facts = evaluate(entry)
    packet = {**SCOPE, "schema_version": 1, "packet_id": "p", "revision": 1,
              "analyst_model": "google-vertex/gemini-4-neon:high", "source_ids": ["rules"],
              "evidence_fingerprint": facts["evidence_fingerprint"], "evidence_as_of": facts["captured_at"],
              "constraints": ["Fixture only"], "preconditions": ["Fresh evidence"], "unresolved_risks": [],
              "valid_until": "2026-03-10T20:34Z", "decisions": [{"orderbook_id": "1001", "actions": [],
              "reason": "Observed", "next_gate": "New facts", "disposition": "NO_ACTION_DECISION"}]}
    entry["packet"] = packet
    ready = evaluate(entry)
    assert ready["assessment"]["ready_for_review"] and not ready["assessment"]["review_accepted"]
    verdict = {**SCOPE, "packet_id": "p", "packet_digest": ready["assessment"]["packet_digest"], "revision": 1,
               "evidence_fingerprint": facts["evidence_fingerprint"], "reviewer_model": "google-vertex/gemini-4-carbon:high",
               "fallback_used": False, "fallback_reason": None, "result": "APPROVE", "findings": [],
               "reviewed_at": NOW.isoformat(), "valid_until": packet["valid_until"]}
    entry["verdict"] = verdict
    reviewed = evaluate(entry)
    checked = kernel.execute_mcp_tool("avanza_validate_review_packet", {
        **scope, "packet": packet, "verdict": verdict, "receipt_sha256": facts["receipt_sha256"],
        "dependency_fingerprint": facts["dependency_fingerprint"],
    })
    assert checked["review_accepted"] == reviewed["assessment"]["review_accepted"] is True
    assert not reviewed["objective_complete"] and not reviewed["trade_authority"] and not checked["trade_authority"]
    entry["policy"]["mandates"][0]["restriction"] = "changed"
    with pytest.raises(ValueError, match="fingerprint"):
        evaluate(entry)


def test_review_preserves_all_lots_markers_unknown_instruments_and_cross_scope_gaps(kernel, monkeypatch):
    broker, _, scope = make_review(kernel, monkeypatch, ("1001",))
    broker.tx.update(transactions=[trade("new", "SELL", book="1002"),
                                   trade("fill", "BUY", "2026-03-06T15:00Z", book="1002")], transactionsAfterFiltering=2)
    account = scope_input(capture(kernel, scope))
    account["path"] = history(lot())
    report = evaluate(account)
    books = {r["orderbook_id"]: r for r in report["rows"]}
    assert set(books) == {"1001", "1002", "flat"} and books["flat"]["holding"] == 0
    assert books["flat"]["sales"][0]["economically_unrestored"] == "3"
    assert books["flat"]["sales"][0]["order_execution_credit"] == "0"
    assert books["1002"]["sales"][0]["economically_unrestored"] == "1"
    assert "UNRESOLVED_SALE_PATH" in books["1002"]["blockers"]
    account["path"] = history(lot(None))
    unknown = evaluate(account)
    assert unknown["unkeyed_sales"][0]["sale_id"] == "old" and "SALE_IDENTITY_UNRESOLVED" in unknown["blockers"]
    account["path"]["current_economically_unrestored_lot_ids"] = []
    with pytest.raises(ValueError, match="coverage"):
        evaluate(account)
    with pytest.raises(ValueError, match="Wrong account"):
        evaluate({**account, "account_id": "another"})
    assert evaluate(SCOPE)["coverage"] is None


def test_only_unique_later_booked_allocations_reduce_unrestored_quantities(kernel, monkeypatch):
    broker, _, scope = make_review(kernel, monkeypatch, ("1001",))
    broker.tx.update(transactions=[trade("fill", "BUY", "2026-03-06T18:00Z", volume=2)], transactionsAfterFiltering=1)
    current = capture(kernel, scope)
    link = {**SCOPE, "allocation_id": "link", "orderbook_id": "1001", "sale_id": "old", "fill_id": "fill",
            "quantity": "2", "source_id": "pinned"}
    def reconcile(*links):
        return reconcile_inventory(current, master={"instruments": []}, path=history(lot("1001")),
                                   allocations=list(links), as_of=NOW)
    sale, = reconcile(link)["by_book"]["1001"]["sales"]
    assert sale["economically_unrestored"] == "1" and sale["allocations"][0]["fill_id"] == "fill"
    for invalid in ([link, link], [{**link, "quantity": "2.1"}], [{**link, "account_id": "foreign"}],
                    [{**link, "orderbook_id": "wrong"}], [{**link, "fill_id": "unknown"}]):
        with pytest.raises(ValueError):
            reconcile(*invalid)
    current["rows"][0]["trades"][0]["executed_at"] = "2026-03-05T22:00Z"
    with pytest.raises(ValueError, match="published"):
        reconcile(link)


def event(number, state, filled=0):
    return {**SCOPE, "intent_id": "intent", "orderbook_id": "book", "event_id": str(number),
            "observed_at": f"2026-03-10T19:0{number}:00Z", "state": state, "ordered_volume": 3,
            "filled_volume": filled, **({"broker_id": "order"} if number >= 3 else {})}


def test_lifecycle_replay_idempotence_and_partial_cancellation():
    rows = [event(i, s) for i, s in enumerate(("DRAFT", "VALIDATED", "SUBMITTED", "ACCEPTED"))]
    rows += [event(4, "PARTIALLY_FILLED", 1), event(5, "CANCELLED", 1)]
    def replay(history):
        return lifecycle(history, tuple(SCOPE.values()), as_of=NOW)
    result = replay(rows)
    assert replay([*reversed(rows), rows[1]]) == result
    assert result["intents"][0]["filled_volume"] == "1" and result["intents"][0]["state"] == "CANCELLED"
    assert result["blockers"] == [] and not result["trade_authority"]
    assert "READBACK_REQUIRED" in replay(rows[:3])["blockers"]
    assert "REJECTED" in replay([event(0, "REJECTED")])["blockers"]
    assert "UNKNOWN" in replay([*rows[:3], event(3, "UNKNOWN")])["blockers"]
    assert "CONTRADICTORY_TRANSITION" in replay([*rows, event(6, "FILLED", 3)])["blockers"]
    for invalid in ([*rows, event(4, "PARTIALLY_FILLED", 2)], [*rows[:5], event(5, "CANCELLED")],
                    [{**rows[0], "observed_at": "2026-03-11T19:00Z"}], [{**rows[0], "tenant_session_id": "other"}]):
        with pytest.raises(ValueError):
            replay(invalid)


def test_cli_pinned_evidence_private_atomic_reports_and_usage_fail_closed(kernel, monkeypatch, tmp_path, capsys):
    _, _, scope = make_review(kernel, monkeypatch)
    account = scope_input(capture(kernel, scope))
    root = tmp_path.resolve()
    monkeypatch.setattr(review_io, "ROOT", root)
    out = root / "output"
    out.mkdir()
    (out / "rules.md").write_text("Synthetic policy")
    raw = json.dumps({"ok": True, "tool": "avanza_portfolio_review", "result": account["capture"]}).encode()
    (out / "native.json").write_bytes(raw)
    account["capture"] = "native"
    data = manifest(account)
    data["sources"] = {"rules": {"file": "output/rules.md", "sha256": HASHES["rules"]},
                       "native": {"file": "output/native.json", "sha256": hashlib.sha256(raw).hexdigest()}}
    input_path = out / "run.json"
    input_path.write_text(json.dumps(data))
    def run(*options):
        args = build_parser().parse_args(["review", "--input", str(input_path), *options])
        args.func(args)
        return json.loads(capsys.readouterr().out)
    first = run("--output-dir", "output/one")
    assert first == run("--output-dir", "output/two")
    assert first["optional_work"] == "STOP" and not first["objective_complete"]
    assert ACCOUNT not in json.dumps(first)
    for path in (out / "one").iterdir():
        assert path.stat().st_mode & 0o077 == 0
        assert path.read_bytes() == (out / "two" / path.name).read_bytes()
        if path.suffix == ".json":
            obj = json.loads(path.read_text())
            assert obj["review_digest"] == first["review_digest"] and not obj["trade_authority"]
    report = json.loads((out / "one/review.json").read_text())
    report_id = report.pop("review_digest")
    assert report_id == digest(report)
    assert "synthetic-stop" in (out / "one/review.md").read_text()
    assert json.loads((out / "one/coverage.json").read_text())["accounts"][0]["coverage"]["book_count"] == 2
    with pytest.raises(ValueError, match="already exists"):
        run("--output-dir", "output/one")
    with pytest.raises(ValueError, match="unlinked"):
        run("--output-dir", "public")
    (out / "rules.md").write_text("changed")
    with pytest.raises(ValueError, match="Pinned"):
        run("--output-dir", "output/stale")
    assert not (out / "stale").exists()
    input_path.write_text(json.dumps({"as_of": NOW.isoformat(), "usage": {
        "session_id": "deadbeef-0000-4000-8000-0123456789ab", "started_at": "2026-03-10T20:00Z",
        "warn_usd": "1", "budget_usd": "2"}}))
    counters = run("--usage-only", "--stats-db", str(root / "missing.db"))
    assert counters["optional_work"] == "STOP" and counters["required_safety_continues"]
    assert not (root / "missing.db").exists()
    input_path.write_text('{"as_of": 1, "as_of": 2}')
    with pytest.raises(ValueError, match="Duplicate"):
        run()
