"""Bounded review diagnostics. Never echo packets, source rows or provider exceptions."""

from .review_contract import exact_scope, review_mode


class ReviewIssue(ValueError):
    def __init__(self, code: str, field: str, next_step: str):
        super().__init__(f"{field}: {next_step}")
        self.code = code
        self.field = field
        self.next_step = next_step

    def finding(self) -> dict:
        return {"code": self.code, "field": self.field, "next_step": self.next_step}


def require_packet_inputs(request: dict) -> None:
    """Reject guessed or incomplete requests before spending any broker reads."""
    required = ("tenant_session_id", "account_id", "transactions_from", "packet", "receipt_sha256", "dependency_fingerprint")
    for key in required:
        if key not in request:
            raise ReviewIssue("PACKET_INPUT_MISSING", key, "Use the complete pinned handoff from the coordinator's review command.")
    if request.keys() - {*required, "review_mode", "previous", "verdict"}:
        raise ReviewIssue("PACKET_INPUT_UNEXPECTED", "request", "Supply only the validation request and optional independent verdict.")
    packet = request["packet"]
    if not isinstance(packet, dict) or exact_scope(packet) != exact_scope(request):
        raise ReviewIssue("PACKET_SCOPE_MISMATCH", "packet", "Use the original packet for this exact tenant and account.")
    if review_mode(request) != review_mode(packet):
        raise ReviewIssue("REVIEW_MODE_MISMATCH", "review_mode", "Use the original capture mode. Never relabel operational evidence.")
    if not isinstance(packet.get("decisions"), list) or not packet["decisions"]:
        raise ReviewIssue("PACKET_DECISIONS_MISSING", "decisions", "Return the proposal to the analyst for every instrument decision.")
    for key in ("receipt_sha256", "dependency_fingerprint"):
        value = request[key]
        if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise ReviewIssue("PACKET_BINDING_INVALID", key, "Supply the coordinator's generated handoff, not a placeholder.")
    if request["dependency_fingerprint"] in (request["receipt_sha256"], packet.get("evidence_fingerprint")):
        raise ReviewIssue("DEPENDENCY_FINGERPRINT_REUSED", "dependency_fingerprint",
                          "Use the report's dependency fingerprint, not its combined fingerprint or receipt.")
    if "verdict" in request and not isinstance(request["verdict"], dict):
        raise ReviewIssue("VERDICT_INVALID", "verdict", "Obtain the independent verdict on this exact revision.")
    if "previous" in request and not isinstance(request["previous"], dict):
        raise ReviewIssue("PREDECESSOR_INVALID", "previous", "Supply the immediately preceding packet, not its description.")


def blocked_review(error: Exception) -> dict:
    if isinstance(error, ReviewIssue):
        issue = error
    elif isinstance(error, PermissionError):
        issue = ReviewIssue("REVIEW_ACCESS_DENIED", "profile", "Report the unavailable capability. Do not widen access.")
    elif isinstance(error, OSError):
        issue = ReviewIssue("REVIEW_SOURCE_UNAVAILABLE", "source", "Request a fresh, readable authorized source from the coordinator.")
    elif isinstance(error, ValueError):
        issue = ReviewIssue("REVIEW_INPUT_INVALID", "request", "Check the scoped inputs, source bindings and documented required fields.")
    else:
        issue = ReviewIssue("REVIEW_UNAVAILABLE", "review", "Stop and report the unavailable check; no review credit.")
    return {"status": "BLOCKED", "blockers": [issue.code], "issues": [issue.finding()],
            "ready_for_review": False, "review_accepted": False, "governance_review_eligible": False,
            "trade_authority": False, "broker_mutation": False, "paper_mutation": False, "registry_mutation": False}


def review_steps(blockers: list[str]) -> list[dict]:
    """Give one recovery instruction per kind of gap, even if many books are affected."""
    steps = {}
    for code in blockers:
        if code == "LIVE_AUTHORIZATION_PRESENT":
            steps["authorization"] = "Governance requires disarmed evidence. For observation only start a separate operational review."
        elif code == "OPERATIONAL_REVIEW_ONLY":
            steps["review_mode"] = "Operational evidence is not a governance checkpoint. Never relabel it."
        elif code == "ANALYST_PACKET_MISSING":
            steps["proposal"] = "Supply the analyst's complete proposal; run review with --output-dir for the pinned handoff."
        elif code.startswith("STALE_") or code in {"CAPTURE_UNAVAILABLE", "REMOVED_BOOKS_REQUIRE_RECONCILIATION"}:
            steps["capture"] = "Collect a fresh full capture and reconcile removed books before referral."
        elif code.startswith("REVIEW_") or code in {"UNRESOLVED_RISKS", "DECISION_EVIDENCE_BLOCKED"}:
            steps["decision"] = "Return the findings to the analyst. Require the exact new revision and independent review."
        elif code in {"ACCOUNT_AUDIT_INCOMPLETE", "BOOK_REVIEW_REQUIRED"}:
            steps["books"] = "Use avanza_review_evidence on flagged books and avanza_review_registry for metadata checks."
        else:
            steps["evidence"] = "Resolve the named source or policy gap with the coordinator. Do not infer missing facts."
    return [{"field": field, "next_step": step} for field, step in steps.items()]
