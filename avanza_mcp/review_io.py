"""Offline review command. Reads explicit local evidence, never connects to a broker."""

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .review_contract import exact_scope, instant, require, text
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
        for field in ("capture", "master", "path", "policy", "packet", "previous_packet", "verdict", "previous_index"):
            if isinstance(account.get(field), str):
                account[field] = load(account[field])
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


def _cell(value: Any) -> str:
    if value is None:
        return "Unknown"
    return " ".join(str(value).split()).replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def render_markdown(record: dict) -> str:
    lines = [f"# Review: {_cell(record['review_id'])}", "", f"{record['as_of']} · Evidence only. No trade authority.", ""]
    for account in record["accounts"]:
        lines.extend([f"## {_cell(account['tenant_session_id'])} / {_cell(account['account_id'])}", "",
                      f"{account['status']} · Blockers: {_cell(', '.join(account['blockers']) or 'none reported')}", ""])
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


def write_reports(record: dict, directory: Path) -> None:
    """Publish a new private directory as a unit. Never overwrite an earlier checkpoint."""
    target = _local(directory)
    require(not target.exists(), "Report destination already exists.")
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".review-") as temp:
        def save(name: str, content: str) -> None:
            with open(Path(temp) / name, "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)) as stream:
                stream.write(content)

        save("review.json", _json(record))
        save("review.md", render_markdown(record))
        header = {k: record[k] for k in ("review_id", "review_digest", "as_of", "trade_authority", "broker_mutation",
                                         "governance_review_eligible", "objective_complete")}
        save("operator.json", _json({**header, **record["operator"]}))
        for name, fields in {
            "coverage": ("coverage", "unkeyed_sales"),
            "governance": ("status", "assessment", "sources", "receipt_sha256", "evidence_fingerprint",
                           "dependency_fingerprint", "portfolio_fingerprint", "changes", "blockers"),
            "scheduler": ("policy",),
        }.items():
            accounts = [{k: account.get(k) for k in ("tenant_session_id", "account_id", *fields)}
                        for account in record["accounts"]]
            save(name + ".json", _json({**header, "accounts": accounts}))
        os.rename(temp, target)


def run_review(args: argparse.Namespace) -> None:
    manifest = _decode(_local(args.input).read_bytes())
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
    if args.output_dir is not None:
        write_reports(record, args.output_dir)
    print(_json({**record["operator"], "review_digest": record["review_digest"]}), end="")
