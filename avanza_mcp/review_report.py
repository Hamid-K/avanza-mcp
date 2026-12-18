"""Join validated observations for offline review. This is not a publication or execution runner."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

from .review_contract import digest, exact_scope, instant, require, text
from .review_delta import changes, comparison_index, packet_evidence, verify_capture
from .review_inventory import reconcile_inventory
from .review_lifecycle import lifecycle, quantity
from .review_packet import validate_review_packet
from .review_policy import review_policy


_NO_AUTHORITY = {"trade_authority": False, "broker_mutation": False, "paper_mutation": False,
                 "registry_mutation": False, "governance_review_eligible": False, "objective_complete": False}


def _paths(rows: list, scope: tuple[str, str], capture: dict, now: datetime, age: timedelta) -> dict:
    require(isinstance(rows, list), "price_paths must be an array.")
    sales = {(r["orderbook_id"], tx["transaction_id"]): tx for r in capture["rows"] for tx in r["trades"]
             if tx["booked"] and tx["side"] == "SELL"}
    result = {}
    for row in rows:
        require(exact_scope(row) == scope and row.get("trade_authority") is False
                and row.get("broker_mutation") is False, "Invalid price path scope or authority.")
        identity = (text(row.get("orderbook_id"), "orderbook_id"), text(row.get("sale_id"), "sale_id"))
        require(identity in sales and identity not in result and row.get("sale_source_hash") == sales[identity]["source_hash"],
                "Duplicate or unmatched native sale path.")
        observation = {k: v for k, v in row.items() if k != "digest"}
        require(row.get("digest") == digest(observation), "Path digest mismatch.")
        blockers = set(row["blockers"])
        if row.get("observations_verified") is not True or row.get("status") != "OBSERVED":
            blockers.add("PRICE_PATH_UNVERIFIED")
        provenance = row["provenance"]
        if not provenance.get("through") or not provenance.get("observed_at"):
            blockers.add("PATH_TIME_UNKNOWN")
        else:
            through = instant(provenance["through"], "through")
            observed = instant(provenance["observed_at"], "observed_at")
            require(through <= observed <= now, "Future or conflicting price path horizon.")
            if now - through >= age:
                blockers.add("PATH_STALE")
        result[identity] = {**row, "review_blockers": sorted(blockers)}
    return result


def _coverage(rows: list[dict]) -> dict:
    active = [r for r in rows if r["active_sells"]]
    material = [r for r in rows if r["material_stop_eligible"] is True]
    return {"book_count": len(rows), "active_sell_rows": sum(len(r["active_sells"]) for r in active),
            "material_eligible": len(material), "material_with_sell": sum(bool(r["active_sells"]) for r in material),
            "material_without_sell": sum(not r["active_sells"] for r in material),
            "review_required": sum(bool(r["blockers"]) for r in rows),
            "dispositions": dict(sorted(Counter(r["disposition"] for r in rows).items())),
            "cross_instrument_antal_aggregated": False}


def _account(account: dict, *, source_hashes: dict[str, str], as_of: datetime, age_seconds: int) -> dict:
    tenant, owner = scope = exact_scope(account)
    identity = {"tenant_session_id": tenant, "account_id": owner}
    capture = account.get("capture")
    if capture is None:
        require(not account.get("packet") and not account.get("verdict"), "No packet without native evidence.")
        return {**identity, "status": "UNAVAILABLE", "coverage": None, "rows": None,
                "blockers": ["CAPTURE_UNAVAILABLE"], **_NO_AUTHORITY}
    require(exact_scope(capture) == scope, "Wrong account capture.")
    gaps = set(verify_capture(capture, as_of=as_of, max_age_seconds=age_seconds))
    inventory = reconcile_inventory(capture, master=account.get("master"), path=account.get("path"),
                                    allocations=account.get("allocations", []), as_of=as_of)
    gaps.update(inventory["blockers"])
    intents = lifecycle(account.get("events", []), scope, as_of=as_of)
    by_intent = defaultdict(list)
    for intent in intents["intents"]:
        by_intent[intent["orderbook_id"]].append(intent)
    paths = _paths(account.get("price_paths", []), scope, capture, as_of, timedelta(seconds=age_seconds))
    native = {r["orderbook_id"]: r for r in capture["rows"]}
    books = sorted(set(inventory["by_book"]) | set(by_intent))
    if not books:
        return {**identity, "status": "FLAT" if not gaps and not capture["blockers"] else "BLOCKED",
                "rows": [], "coverage": _coverage([]), "unkeyed_sales": inventory["unkeyed_sales"],
                "blockers": sorted(gaps | set(capture["blockers"]) | {"NO_REVIEW_BOOKS"}), **_NO_AUTHORITY}
    policy_input = account.get("policy", {})
    require(isinstance(policy_input, dict), "Invalid policy.")
    require(exact_scope({**identity, **policy_input}) == scope, "Policy account mismatch.")
    if "orderbook_ids" in policy_input:
        require(sorted(policy_input["orderbook_ids"]) == books, "Policy scope does not cover the inventory.")
    policy = review_policy({**identity, **policy_input, "orderbook_ids": books}, as_of=as_of)
    if any(source_hashes.get(row["source_ref"]) != row["source_sha256"] for row in policy["sources"]):
        gaps.add("POLICY_SOURCE_UNVERIFIED")
    gaps.update(policy["blockers"])
    gaps.update(intents["blockers"])
    rows, dependencies, deadlines = [], {}, []
    for book in books:
        current = native.get(book, {})
        prior = inventory["by_book"].get(book, {"holding_status": "ABSENT", "sales": []})
        rules = policy["by_book"][book]
        problems = set(current.get("blockers", [])) | set(rules["blockers"])
        scheduled = [instant(s, "next_review_at") for s in (rules["next_review_at"], current.get("next_review_at")) if s]
        if scheduled:
            deadlines.append(min(scheduled))
            if min(scheduled) <= as_of:
                problems.add("REVIEW_DUE")
        else:
            problems.add("REVIEW_DEADLINE_MISSING")
        if not current:
            problems.add("HISTORICAL_ONLY")
        active = [{"stop_loss_id": s["stop_loss_id"], "antal": s["volume"]} for s in current.get("stops", [])
                  if s["status"].upper() == "ACTIVE" and s["side"] == "SELL"]
        observations = []
        for sale in prior["sales"]:
            problems.update(sale["blockers"])
            observed = paths.get((book, sale["sale_id"]))
            if observed:
                problems.update(observed["review_blockers"])
                allocations = {a["allocation_id"]: a for a in sale["allocations"]}
                for stage in observed["stages"]:
                    if stage["coverage"] == "FILLED_BEFORE_WINDOW":
                        link = allocations.get(stage.get("allocation_id"))
                        if (not link or link["fill_id"] != stage["evidence_id"]
                                or quantity(link["quantity"]) != quantity(stage.get("allocated_quantity"))):
                            problems.add("STAGE_ALLOCATION_UNVERIFIED")
                observations.append(observed)
            elif quantity(sale["economically_unrestored"]):
                problems.add("UNRESOLVED_SALE_PATH")
        for intent in by_intent[book]:
            problems.update(intent["blockers"])
            if intent["state"] in {"PARTIALLY_FILLED", "ACCEPTED"}:
                matches = [o for o in current.get("orders", []) if o["order_id"] == intent["broker_id"]]
                if (len(matches) != 1 or not matches[0]["remaining"] or matches[0]["filled"] is None
                        or quantity(matches[0]["filled"]) != quantity(intent["filled_volume"])):
                    problems.add("LIFECYCLE_READBACK_REQUIRED")
        dependencies[book] = digest([rules["dependency_fingerprint"], prior, by_intent[book],
                                     [row["digest"] for row in observations], sorted(problems)])
        rows.append({**current, **prior, "orderbook_id": book, "holding": current.get("holding", 0),
                     "protected_antal": current.get("protected_antal", 0), "active_sells": active,
                     "material_stop_eligible": current.get("material_stop_eligible"),
                     "next_review_at": min(scheduled).isoformat() if scheduled else None,
                     "price_paths": observations, "intents": by_intent[book], "blockers": sorted(problems)})
    if any(r["blockers"] for r in rows):
        gaps.add("BOOK_REVIEW_REQUIRED")
    dep = digest([identity, dependencies, sorted(gaps)])
    evidence = packet_evidence(capture, dep, blockers=sorted(gaps), books=books)
    index = comparison_index(capture, dependencies=dependencies)
    # Historical-only obligations remain in the comparison even without a live holding.
    for book in set(books) - native.keys():
        index["books"][book] = digest([book, "NO_LIVE_ROW"])
    previous = account.get("previous_index")
    if previous is not None:
        require(isinstance(previous, dict) and previous.get("index_digest") == digest(previous.get("index"))
                and isinstance(previous.get("index"), dict), "Invalid comparison index.")
        previous = previous["index"]
    due = {r["orderbook_id"] for r in rows if r["blockers"]}
    if gaps - {"BOOK_REVIEW_REQUIRED", *policy["blockers"], *intents["blockers"]}:
        due.update(books)
    delta = changes(index, previous, due)
    if delta["removed_orderbook_ids"]:
        evidence["blockers"] = sorted(set(evidence["blockers"]) | {"REMOVED_BOOKS_REQUIRE_RECONCILIATION"})
    packet = account.get("packet")
    verdict = account.get("verdict")
    decisions = {}
    if packet is None:
        require(verdict is None and account.get("previous_packet") is None, "No verdict without current packet.")
        assessment = {"status": "AWAITING_ANALYSIS", "review_accepted": False, "ready_for_review": False,
                      "blockers": sorted(set(evidence["blockers"]) | {"ANALYST_PACKET_MISSING"})}
    else:
        assessment = validate_review_packet(packet, evidence, as_of=as_of,
                                            previous=account.get("previous_packet"), verdict=verdict)
        if deadlines:
            require(instant(packet["valid_until"], "valid_until") <= min(deadlines),
                    "Packet extends past a dependency deadline.")
        decisions = {r["orderbook_id"]: r for r in packet["decisions"]}
    for row in rows:
        decision = decisions.get(row["orderbook_id"], {})
        row.update(disposition=decision.get("disposition", "UNREVIEWED"), reason=decision.get("reason"),
                   next_gate=decision.get("next_gate"), proposals=decision.get("actions", []))
    return {**identity, **_NO_AUTHORITY, "status": assessment["status"], "assessment": assessment,
            "blockers": assessment["blockers"], "captured_at": capture["captured_at"], "sources": capture["sources"],
            "safety": capture["safety"], "buying_power_sek": capture["buying_power_sek"],
            "fund_orders": capture["fund_orders"], "transaction_window": capture["transaction_window"],
            "receipt_sha256": capture["receipt_sha256"], "portfolio_fingerprint": capture["evidence_fingerprint"],
            "dependency_fingerprint": dep, "evidence_fingerprint": evidence["evidence_fingerprint"],
            "changes": delta, "comparison": {"index": index, "index_digest": digest(index)},
            "coverage": _coverage(rows), "policy": policy, "unkeyed_sales": inventory["unkeyed_sales"], "rows": rows}


def build_review(manifest: dict, *, source_hashes: dict[str, str], as_of: datetime, usage: dict | None = None) -> dict:
    require(as_of.utcoffset() is not None and type(manifest.get("schema_version")) is int
            and manifest["schema_version"] == 1, "Invalid review clock or version.")
    review_id = text(manifest.get("review_id"), "review_id")
    accounts = manifest.get("accounts")
    require(isinstance(accounts, list) and accounts and len({exact_scope(a) for a in accounts}) == len(accounts),
            "Expected nonempty, unique tenant/account scopes.")
    rows = [_account(a, source_hashes=source_hashes, as_of=as_of, age_seconds=manifest.get("max_age_seconds", 300))
            for a in sorted(accounts, key=exact_scope)]
    blockers = sorted(set().union(*(row["blockers"] for row in rows)))
    operator = {"accounts": len(rows), "books": sum(len(row["rows"] or []) for row in rows),
                "queue": sum(len(row.get("changes", {}).get("reasons", {})) for row in rows),
                "reviews": dict(sorted(Counter(row["status"] for row in rows).items())),
                "blockers": blockers, "optional_work": usage["optional_work"] if usage else "STOP",
                "required_safety_continues": True, **_NO_AUTHORITY}
    record = {**_NO_AUTHORITY, "schema_version": 1, "review_id": review_id, "as_of": as_of.isoformat(),
              "accounts": rows, "usage": usage, "operator": operator, "sources": source_hashes}
    return {**record, "review_digest": digest(record)}
