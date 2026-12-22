"""Offline review command. Reads explicit local evidence, never connects to a broker."""

import argparse
import hashlib
import json
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .review_action import ACTION_MAX_AGE, ACTION_POLICIES, action_evidence, prepare_action
from .review_contract import digest, exact_scope, instant, require, review_mode, text
from .review_delta import capture_summary, verify_capture
from .review_feedback import ReviewIssue, require_packet_inputs
from .review_packet import validate_review_packet
from .review_report import build_review
from .review_usage import review_usage

ROOT = Path(__file__).resolve().parents[1]


def _pairs(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON field in review evidence.")
        result[key] = value
    return result


def _invalid_number(_value: str):
    raise ValueError("Invalid JSON number in review evidence.")


def _decode(raw: bytes) -> dict:
    obj = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_invalid_number)
    require(isinstance(obj, dict), "Review input must be an object.")
    return obj


def _local(path: Path, *, source: bool = False) -> Path:
    path = path if path.is_absolute() else ROOT / path
    resolved = path.resolve()
    allowed = ("output", "INSTRUCTIONS") if source else ("output",)
    require(any(resolved.is_relative_to(ROOT / directory) and resolved != ROOT / directory for directory in allowed)
            and path == resolved, "Use an unlinked path under the project's private output directory.")
    return resolved


def _sources(manifest: dict) -> dict[str, str]:
    """Resolve only explicit, hash-bound local inputs. Never open a registry or MCP session."""
    pins = manifest.get("sources", {})
    require(isinstance(pins, dict), "sources must map references to file and SHA-256.")
    fingerprints, paths, decoded = {}, {}, {}
    for name, binding in pins.items():
        text(name, "source_ref")
        require(isinstance(binding, dict) and binding.keys() == {"file", "sha256"}, "Invalid source binding.")
        path = _local(Path(text(binding["file"], "file")), source=True)
        require(path.suffix in {".md", ".json"} and path.is_file(), "Expected local Markdown or JSON evidence.")
        with path.open("rb") as stream:
            fingerprints[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        require(fingerprints[name] == binding["sha256"], "Pinned review source changed.")
        paths[name] = path

    def load(ref: str, *, markdown=False):
        require(ref in paths and paths[ref].suffix == (".md" if markdown else ".json"), "Unknown or mistyped source.")
        if ref not in decoded:
            raw = paths[ref].read_bytes()
            require(hashlib.sha256(raw).hexdigest() == fingerprints[ref], "Review source changed during read.")
            value = raw.decode("utf-8") if markdown else _decode(raw)
            if not markdown and "tool" in value:
                require(value.get("ok") is True and value.get("verification_ok") is not False,
                        "MCP error is not evidence.")
                value = value["result"]
            decoded[ref] = value
        return decoded[ref]

    for account in manifest["accounts"]:
        exact_scope(account)
        for field in ("capture", "master", "path", "policy", "proposal", "packet", "previous_packet", "verdict",
                      "previous_index", "registry_review"):
            if isinstance(account.get(field), str):
                ref = account[field]
                value = load(ref)
                if field in {"packet", "previous_packet"} and "packet" in value:
                    require(paths[ref].name == f"handoff-{fingerprints[ref]}.json",
                            "Use a pinned packet or generated handoff.")
                    require_packet_inputs(value)
                    require(exact_scope(value) == exact_scope(account) and review_mode(value) == review_mode(account),
                            "Mismatched handoff for this account or mode.")
                    if field == "packet" and "previous" in value:
                        require("previous_packet" not in account, "A handoff already supplies the predecessor.")
                        account["previous_packet"] = value["previous"]
                    value = value["packet"]
                account[field] = value
        if "previous_index" in account and "accounts" in account["previous_index"]:
            matched = [row for row in account["previous_index"]["accounts"] if exact_scope(row) == exact_scope(account)]
            require(len(matched) == 1, "Missing or ambiguous prior scope.")
            account["previous_index"] = matched[0]["comparison"]
        if "schedule_ref" in account:
            account["policy"] = {**account.get("policy", {}), "schedule_markdown": load(account["schedule_ref"], markdown=True)}
        if "price_paths" in account:
            require(isinstance(account["price_paths"], list), "Expected a list of price path references.")
            account["price_paths"] = [load(row) if isinstance(row, str) else row for row in account["price_paths"]]
    return fingerprints


def _json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n"


def _private_bytes(path: Path) -> bytes:
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not info.st_mode & 0o077,
            "Expected an owner-only regular review file.")
    with path.open("rb") as stream:
        require(os.path.samestat(info, os.fstat(stream.fileno())), "Review file changed while opening.")
        return stream.read()


def pin_capture(capture: dict, request: dict) -> dict:
    """Explicit standard-proxy export. No caller-supplied path, no registry or broker writes."""
    require(isinstance(capture, dict) and exact_scope(capture) == exact_scope(request)
            and review_mode(capture) == review_mode(request) and capture["view"] == "full"
            and capture["transaction_window"][0] == request["transactions_from"], "Capture request mismatch.")
    require(not verify_capture(capture, as_of=instant(capture["captured_at"], "captured_at"), max_age_seconds=86400),
            "Capture sources exceed the maximum review window.")
    ref = _publish(_json(capture).encode(), Path("output/review-captures"))
    return {"capture_ref": ref, **capture_summary(capture)}


def _publish(data: bytes, directory: Path, prefix: str = "") -> dict:
    sha = hashlib.sha256(data).hexdigest()
    path = _local(directory / f"{prefix}{sha}.json")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Publish complete bytes under their digest without replacing an earlier artifact.
    with tempfile.NamedTemporaryFile(dir=path.parent) as temp:
        temp.write(data)
        temp.flush()
        try:
            os.link(temp.name, path)
        except FileExistsError:
            require(_private_bytes(path) == data, "Existing review artifact differs from the requested evidence.")
    return {"file": path.relative_to(ROOT).as_posix(), "sha256": sha}


def expand_handoff(arguments: dict) -> dict:
    """Hydrate a content-addressed validation request locally, never a generic file read."""
    allowed = {"tenant_session_id", "account_id", "transactions_from", "review_mode", "handoff", "verdict"}
    if arguments.keys() - allowed:
        raise ReviewIssue("HANDOFF_OVERRIDE", "handoff", "Do not mix inline packet fields with a pinned handoff.")
    ref = arguments["handoff"]
    try:
        require(isinstance(ref, dict) and ref.keys() == {"file", "sha256"}, "Missing handoff reference.")
        sha = text(ref["sha256"], "sha256")
        file = Path(text(ref["file"], "file"))
        require(re.fullmatch(r"[a-f0-9]{64}", sha) and file.parts and file.parts[0] == "output"
                and file.name == f"handoff-{sha}.json", "Expected a generated handoff path.")
        data = _private_bytes(_local(file))
        require(hashlib.sha256(data).hexdigest() == sha, "Handoff digest mismatch.")
        request = _decode(data)
        require("verdict" not in request and exact_scope(request) == exact_scope(arguments)
                and request.get("transactions_from") == arguments.get("transactions_from")
                and review_mode(request) == review_mode(arguments), "Handoff scope or mode mismatch.")
    except (OSError, ValueError) as exc:
        raise ReviewIssue("HANDOFF_UNVERIFIED", "handoff",
                          "Use the original owner-only handoff, file hash, scope, mode and booking date.") from exc
    if "verdict" in arguments:
        request["verdict"] = arguments["verdict"]
    require_packet_inputs(request)
    return request


def _action_policy_hashes() -> dict[str, str]:
    """Bind the required private context without interpreting prose or accepting caller-selected files."""
    pins = {}
    for name in ACTION_POLICIES:
        try:
            path = _local(Path("INSTRUCTIONS") / f"{name}.md", source=True)
            info = path.stat()
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size > 0, "Invalid policy file.")
            with path.open("rb") as stream:
                require(os.path.samestat(info, os.fstat(stream.fileno())), "Policy file changed while opening.")
                pins[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        except (OSError, ValueError) as exc:
            raise ReviewIssue("ACTION_POLICY_UNAVAILABLE", name,
                              "Restore the missing private trading context; never substitute a template.") from exc
    return pins


def _action_capture(ref: dict, scope: dict) -> dict:
    try:
        require(isinstance(ref, dict) and ref.keys() == {"file", "sha256"}, "Expected a capture_ref.")
        sha = text(ref["sha256"], "sha256")
        require(re.fullmatch(r"[a-f0-9]{64}", sha) and ref["file"] == f"output/review-captures/{sha}.json",
                "Expected a content-addressed capture.")
        raw = _private_bytes(_local(Path(ref["file"])))
        require(hashlib.sha256(raw).hexdigest() == sha, "Capture changed.")
        capture = _decode(raw)
        require(exact_scope(capture) == exact_scope(scope) and capture["transaction_window"][0] == scope["transactions_from"]
                and review_mode(capture) == review_mode(scope) == "operational", "Wrong capture scope, window or mode.")
        return capture
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise ReviewIssue("ACTION_CAPTURE_MISMATCH", "capture_ref",
                          "Pin a full operational capture for this exact login, account and booking window.") from exc


def build_action_handoff(manifest: dict, directory: Path) -> dict:
    """Offline action branch of review --input … --output-dir …, also called in-process by standard stdio."""
    if manifest.keys() != {"tenant_session_id", "account_id", "transactions_from", "review_mode", "action_review"}:
        raise ReviewIssue("ACTION_SCOPE_REQUIRED", "action_review",
                          "Use only tenant_session_id, account_id, transactions_from, review_mode=operational and action_review.")
    action = manifest["action_review"]
    required = {"capture_ref", "request", "orderbook_ids", "proposal"}
    if not isinstance(action, dict) or action.keys() not in (required, required | {"previous_handoff"}):
        raise ReviewIssue("ACTION_FIELDS_REQUIRED", "action_review",
                          "Use capture_ref, request, orderbook_ids, proposal and optionally previous_handoff.")
    scope = {k: v for k, v in manifest.items() if k != "action_review"}
    capture = _action_capture(action["capture_ref"], scope)
    previous = None
    if "previous_handoff" in action:
        previous = expand_handoff({**scope, "handoff": action["previous_handoff"]})["packet"]
    context = {"request": action["request"], "orderbook_ids": action["orderbook_ids"],
               "capture_sha256": action["capture_ref"]["sha256"], "policy_sha256": _action_policy_hashes()}
    request = prepare_action(capture, context, action["proposal"], as_of=datetime.now(timezone.utc), previous=previous)
    require_packet_inputs(request)
    ref = _publish(_json(request).encode(), directory, "handoff-")
    return {**scope, "handoff": ref}


def check_action_handoff(request: dict) -> dict:
    """Re-open, rebind and validate the original local inputs before each native check, including the verdict."""
    packet = request["packet"]
    context = packet["action_review"]
    require(isinstance(context, dict), "Missing action context.")
    sha = context.get("capture_sha256")
    capture = _action_capture({"file": f"output/review-captures/{sha}.json", "sha256": sha}, request)
    now = datetime.now(timezone.utc)
    if verify_capture(capture, as_of=now, max_age_seconds=ACTION_MAX_AGE):
        raise ReviewIssue("STALE_ACTION_CAPTURE", "capture_ref", "Obtain fresh evidence and rebuild the action handoff.")
    if context.get("policy_sha256") != _action_policy_hashes():
        raise ReviewIssue("ACTION_POLICY_CHANGED", "policy_sha256", "Refresh the changed policy and obtain a new review.")
    evidence = action_evidence(capture, context)
    require(request["receipt_sha256"] == capture["receipt_sha256"]
            and request["dependency_fingerprint"] == evidence["dependency_fingerprint"],
            "Action review bindings changed.")
    return validate_review_packet(packet, evidence, as_of=now, previous=request.get("previous"), verdict=request.get("verdict"))


def _cell(value: Any) -> str:
    if value is None:
        return "Unknown"
    return " ".join(str(value).split()).replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def render_markdown(record: dict) -> str:
    lines = [f"# Review: {_cell(record['review_id'])}", "", f"{record['as_of']} · Evidence only. No trade authority.", ""]
    for account in record["accounts"]:
        lines.extend([f"## {_cell(account['tenant_session_id'])} / {_cell(account['account_id'])}", "",
                      f"{account['status']} · Blockers: {_cell(', '.join(account['blockers']) or 'none reported')}", "",
                      f"Review: {account.get('review_mode', 'unavailable')} · Governance exclusions: "
                      f"{_cell(', '.join(account.get('governance_blockers', ())) or 'none reported')} · Not a checkpoint.", ""])
        if account["rows"] is None:
            lines.extend(["Inventory unavailable; no zero holdings inferred.", ""])
            continue
        coverage = account["coverage"]
        lines.extend([f"Active SELL rows: {coverage['active_sell_rows']}; material eligible: {coverage['material_eligible']}; "
                      f"with SELL: {coverage['material_with_sell']}; without SELL: {coverage['material_without_sell']}.", "",
                      "| Book | Instrument | Held | Protected | SELL ID: Antal | Plan | Protection | Sales: unrestored | Decision | Reason | Next gate | Blockers |",
                      "|---|---|---:|---:|---|---|---|---|---|---|---|---|"])
        for row in account["rows"]:
            sells = ", ".join(f"{s['stop_loss_id']}: {s['antal']}" for s in row["active_sells"])
            lots = ", ".join(f"{s['sale_id']}: {s['economically_unrestored']}" for s in row["sales"])
            cells = (row["orderbook_id"], row.get("stock"), row["holding"], row["protected_antal"], sells,
                     row.get("strategy_status"), row.get("protection_status"), lots, row["disposition"], row["reason"],
                     row["next_gate"] or row["next_review_at"], ", ".join(row["blockers"]))
            lines.append("| " + " | ".join(map(_cell, cells)) + " |")
        lines.append("")
    return "\n".join(lines)


def write_reports(record: dict, directory: Path) -> list[dict]:
    """Publish a new private directory as a unit. Never overwrite an earlier checkpoint."""
    target = _local(directory)
    require(not target.exists(), "Report destination already exists.")
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".review-") as temp:
        def save(name: str, content: str) -> None:
            with open(Path(temp) / name, "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)) as stream:
                stream.write(content)

        handoffs = []
        for index, account in enumerate(record["accounts"]):
            if "validation_request" not in account:
                continue
            request = account["validation_request"]
            require_packet_inputs(request)
            packet = request["packet"]
            require(account["status"] == "READY_FOR_REVIEW" and not account["blockers"]
                    and digest(packet) == account["assessment"]["packet_digest"], "Cannot publish a blocked or changed packet.")
            content = _json(request)
            sha = hashlib.sha256(content.encode()).hexdigest()
            filename = f"handoff-{sha}.json"
            save(filename, content)
            handoffs.append({"account_index": index, "packet_digest": account["assessment"]["packet_digest"],
                             "revision": packet["revision"], "action_category": account["assessment"]["action_category"],
                             "handoff": {"file": (target / filename).relative_to(ROOT).as_posix(), "sha256": sha}})
        save("review.json", _json(record))
        save("review.md", render_markdown(record))
        header = {k: record[k] for k in ("review_id", "review_digest", "as_of", "trade_authority", "broker_mutation",
                                         "governance_review_eligible", "objective_complete")}
        save("operator.json", _json({**header, **record["operator"], "handoffs": handoffs}))
        for name, fields in {
            "coverage": ("coverage", "unkeyed_sales"),
            "governance": ("status", "review_mode", "governance_blockers", "safety",
                           "assessment", "sources", "receipt_sha256", "evidence_fingerprint",
                           "dependency_fingerprint", "portfolio_fingerprint", "changes", "blockers"),
            "scheduler": ("policy",),
        }.items():
            accounts = [{k: account.get(k) for k in ("tenant_session_id", "account_id", *fields)}
                        for account in record["accounts"]]
            save(name + ".json", _json({**header, "accounts": accounts}))
        os.rename(temp, target)
    return handoffs


def run_review(args: argparse.Namespace) -> None:
    manifest = _decode(_local(args.input).read_bytes())
    if "action_review" in manifest or "handoff" in manifest:
        require(not args.usage_only and not args.stats_db, "Use a separate usage check.")
        if "action_review" in manifest:
            require(args.output_dir and not _local(args.output_dir).exists(), "Use a new action review output directory.")
            validation = build_action_handoff(manifest, args.output_dir)
            print(_json({"validation_arguments": validation, "native_check_required": True, "trade_authority": False}), end="")
        else:
            require(args.output_dir is None, "A recheck does not publish a new handoff.")
            print(_json(check_action_handoff(expand_handoff(manifest))), end="")
        return
    as_of = instant(manifest.get("as_of"), "as_of")
    require((args.stats_db is not None) == ("usage" in manifest), "Provide both usage and --stats-db, or neither.")
    usage = review_usage(args.stats_db, manifest["usage"], as_of=as_of) if args.stats_db else None
    if args.usage_only:
        require(usage is not None and args.output_dir is None, "Usage-only requires counters and no output directory.")
        print(_json(usage), end="")
        return
    require(isinstance(manifest.get("accounts"), list), "Missing account scopes.")
    hashes = _sources(manifest)
    record = build_review(manifest, source_hashes=hashes, as_of=as_of, usage=usage)
    handoffs = write_reports(record, args.output_dir) if args.output_dir is not None else []
    print(_json({**record["operator"], "review_digest": record["review_digest"], "handoffs": handoffs}), end="")
