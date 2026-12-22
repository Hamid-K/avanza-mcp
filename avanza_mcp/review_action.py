"""Order-specific independent review, not a portfolio checkpoint or an execution path."""

from datetime import datetime, timedelta
import re

from .review_contract import digest, exact_scope, instant, require, review_mode, text
from .review_delta import packet_evidence, verify_capture
from .review_feedback import ReviewIssue
from .review_packet import assemble_review_packet, validate_review_packet

# Bind the actual rulebook and current ledgers, not invented structured mandates,
# lots or no-action decisions. The analyst and reviewer still have to read them.
ACTION_POLICIES = ("INSTRUCTIONS", "MANDATES", "MEMORY", "TRACKER_STATE", "PRIORITY_ACTION_PLAN", "SCHEDULER")
ACTION_MAX_AGE = 300
_HASH = re.compile(r"[0-9a-f]{64}")


def action_evidence(capture: dict, context: dict) -> dict:
    """Use the same full account and scoped decision set offline and on fresh native readback."""
    require(review_mode(capture) == "operational", "Action review requires operational evidence.")
    require(isinstance(context, dict) and context.keys() == {
        "request", "orderbook_ids", "capture_sha256", "policy_sha256",
    }, "Invalid action review context.")
    text(context["request"], "request")
    books = context["orderbook_ids"]
    require(isinstance(books, list) and books and all(isinstance(book, str) and book.strip() == book
            and book and not re.search(r"[\s*]", book) for book in books) and len(books) == len(set(books)),
            "Expected distinct exact action orderbooks.")
    hashes = context["policy_sha256"]
    require(isinstance(hashes, dict) and hashes.keys() == set(ACTION_POLICIES)
            and all(isinstance(value, str) and _HASH.fullmatch(value)
                    for value in (context["capture_sha256"], *hashes.values())), "Invalid action evidence bindings.")
    blockers = [] if capture["audit_complete"] is True else ["ACCOUNT_AUDIT_INCOMPLETE"]
    dependency = digest({"action_review": context})
    # packet_evidence keeps *all* account and per-book blockers, stop/order identities,
    # cash, grants and the full capture fingerprint, including non-target positions.
    evidence = packet_evidence(capture, dependency, blockers=blockers, books=books)
    return {**evidence, "action_review": context, "dependency_fingerprint": dependency}


def prepare_action(capture: dict, context: dict, proposal: dict, *, as_of: datetime,
                   previous: dict | None = None) -> dict:
    """Only mechanical envelope fields are generated. Never supply or change order terms."""
    if verify_capture(capture, as_of=as_of, max_age_seconds=ACTION_MAX_AGE):
        raise ReviewIssue("STALE_ACTION_CAPTURE", "capture_ref", "Pin a new full operational capture and refresh the analyst.")
    evidence = action_evidence(capture, context)
    require(isinstance(proposal, dict), "Expected the analyst proposal.")
    if proposal.keys() & {"packet_id", "source_ids", "registry_actions"}:
        raise ReviewIssue("ACTION_PROPOSAL_FIELDS", "proposal",
                          "Supply only analyst_model, constraints, preconditions, unresolved_risks, decisions and optional valid_until.")
    # Do not let a slow handoff or a late verdict extend the original source window.
    expiry = min(instant(source["as_of"], "as_of") for source in capture["sources"].values()) + timedelta(seconds=ACTION_MAX_AGE)
    if "valid_until" in proposal:
        expiry = min(expiry, instant(proposal["valid_until"], "valid_until"))
    if expiry <= as_of:
        raise ReviewIssue("ACTION_EXPIRED", "valid_until", "Obtain a fresh analyst proposal and capture.")
    packet_id = previous["packet_id"] if previous is not None else "action-" + digest([
        exact_scope(capture), capture["receipt_sha256"], context["request"], context["orderbook_ids"],
    ])[:24]
    draft = {**proposal, "packet_id": packet_id, "valid_until": expiry.isoformat(),
             "source_ids": ["request", "capture", *ACTION_POLICIES]}
    packet = assemble_review_packet(draft, evidence, as_of=as_of, previous=previous)
    check = validate_review_packet(packet, evidence, as_of=as_of, previous=previous)
    if not check["ready_for_review"]:
        raise ReviewIssue("ACTION_NOT_READY", "proposal", "Return unresolved terms and risks to the analyst before referral.")
    tenant, account = exact_scope(capture)
    binding = {"tenant_session_id": tenant, "account_id": account, "review_mode": "operational",
               "transactions_from": capture["transaction_window"][0], "receipt_sha256": capture["receipt_sha256"],
               "dependency_fingerprint": evidence["dependency_fingerprint"], "packet": packet}
    if previous is not None:
        binding["previous"] = previous
    return binding
