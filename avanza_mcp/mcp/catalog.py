"""Static MCP tool catalog and tool-set constants."""

from avanza_mcp.config import (
    ACCOUNT_PERFORMANCE_PERIOD_CHOICES,
    INSTRUMENT_CHART_RESOLUTION_CHOICES,
    STOPLOSS_ORDER_VALID_DAYS_DEFAULT,
    TRADINGVIEW_DEFAULT_EXCHANGE,
    TRADINGVIEW_DEFAULT_MARKET,
    TRADINGVIEW_WATCHLIST_ROW_LIMIT,
    TRANSACTION_TYPE_CHOICES,
)
from avanza_mcp.position_strategy_registry import (
    NO_STOP_PROTECTION_CHOICES,
    POSITION_PROTECTION_CLASSIFICATIONS,
)
from avanza_mcp.review_contract import REGISTRY_TOOLS, REVIEW_MODES
from avanza_mcp.strategy_intent import (
    SELL_STOPLOSS_STRATEGY_INTENTS,
    STOPLOSS_STRATEGY_INTENTS,
)

MCP_COMPACT_FILTER_PROPERTIES = {
    "account_id": {"type": "string"},
    "orderbook_id": {"type": ["string", "integer"]},
    "order_book_id": {"type": ["string", "integer"]},
    "instrument_name": {"type": "string"},
    "side": {"type": "string", "enum": ["BUY", "SELL", "buy", "sell"]},
    "status": {"type": "string"},
    "compact": {"type": "boolean", "default": False},
    "refresh": {"type": "boolean", "default": False},
}

LIVE_SNAPSHOT_SECTIONS = (
    "capabilities", "portfolio", "stoplosses", "open_orders", "realtime_quotes",
    "paper_orders", "paper_positions", "paper_trades",
)
REVIEW_BOOK_LIMIT = 20
_INCLUDE_POINTS = {
    "type": "boolean", "default": True,
    "description": "False omits the series, retaining its count, period and coverage metadata.",
}
_INCLUDE_ROWS = {
    "type": "boolean", "default": True,
    "description": "False omits the detail rows, retaining counts, warnings and coverage.",
}

MCP_DATE_FILTER_PROPERTIES = {
    "transactions_from": {"type": "string"},
    "transactions_to": {"type": "string"},
    "changed_since": {"type": "string"},
    "date": {"type": "string"},
    "from": {"type": "string"},
    "to": {"type": "string"},
}

MCP_SELL_COVERAGE_PROPERTIES = {
    "coverage_target_percent": {
        "type": "number",
        "minimum": 0,
        "maximum": 100,
        "description": (
            "Explicit mechanical percentage target. Omit unless a full/partial holding "
            "coverage audit is intentionally requested."
        ),
    },
    "coverage_targets": {
        "type": "array",
        "description": (
            "Exact strategy-classified SELL targets. Non-zero targets require intent and reason."
        ),
        "items": {
            "type": "object",
            "properties": {
                "orderbook_id": {"type": ["string", "integer"]},
                "target_sell_volume": {"type": "number", "minimum": 0},
                "strategy_intent": {
                    "type": "string",
                    "enum": sorted(SELL_STOPLOSS_STRATEGY_INTENTS),
                },
                "strategy_reason": {"type": "string"},
            },
            "required": ["orderbook_id", "target_sell_volume"],
            "additionalProperties": False,
        },
    },
}

MCP_NO_STOP_EXCEPTION_EVIDENCE_SCHEMA = {
    "type": "object",
    "description": (
        "Closed, instrument-specific decision evidence for a material no-stop "
        "CORE_HOLD_EXCEPTION or NAMED_EXCEPTION. It records review evidence only; "
        "it never creates broker SELL coverage. valid_until is decision expiry, "
        "not broker-order validity."
    ),
    "properties": {
        "decision_at": {"type": "string", "format": "date-time"},
        "evidence_as_of": {"type": "string", "format": "date-time"},
        "next_review_at": {"type": "string", "format": "date-time"},
        "valid_until": {
            "type": "string",
            "format": "date-time",
            "description": "Decision expiry; not broker-order validity.",
        },
        "gap_risk_statement": {"type": "string", "minLength": 1},
        "evidence_source_ids": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 1,
            "uniqueItems": True,
        },
        "protection_choice": {
            "type": "string",
            "enum": sorted(NO_STOP_PROTECTION_CHOICES),
        },
    },
    "required": [
        "decision_at",
        "evidence_as_of",
        "next_review_at",
        "valid_until",
        "gap_risk_statement",
        "evidence_source_ids",
        "protection_choice",
    ],
    "additionalProperties": False,
}

MCP_NON_STOP_ELIGIBLE_EVIDENCE_SCHEMA = {
    "type": "object",
    "description": (
        "Dated, sourced broker-capability evidence required before a position can "
        "be excluded as NON_STOP_ELIGIBLE."
    ),
    "properties": {
        "evidence_as_of": {"type": "string", "format": "date-time"},
        "valid_until": {"type": "string", "format": "date-time"},
        "capability_statement": {"type": "string", "minLength": 1},
        "evidence_source_ids": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 1,
            "uniqueItems": True,
        },
    },
    "required": [
        "evidence_as_of",
        "valid_until",
        "capability_statement",
        "evidence_source_ids",
    ],
    "additionalProperties": False,
}

MCP_CAMPAIGN_TRANSITION_SCHEMA = {
    "type": "object",
    "description": (
        "Opt-in, append-only review of one or more exact durable same-account SELL executions. "
        "The server independently verifies the broker source and exact pre/post "
        "fingerprints; this is registry metadata, never a broker mutation."
    ),
    "properties": {
        "transition_id": {"type": "string", "minLength": 1},
        "source_transaction_id": {"type": "string", "minLength": 1},
        "source_transaction_at": {"type": "string", "minLength": 1},
        "source_antal": {"type": "number", "exclusiveMinimum": 0},
        "source_transactions": {
            "type": "array", "minItems": 2, "uniqueItems": True,
            "description": "All split executions, instead of singular source ID/date. The outer source_antal is their total.",
            "items": {"type": "object", "properties": {
                "source_transaction_id": {"type": "string", "minLength": 1},
                "source_transaction_at": {"type": "string", "minLength": 1},
                "source_antal": {"type": "number", "exclusiveMinimum": 0},
            }, "required": ["source_transaction_id", "source_transaction_at", "source_antal"], "additionalProperties": False},
        },
        "pre_fingerprint": {"type": "object"},
        "post_fingerprint": {"type": "object"},
        "stop_terminal_cause": {"type": "string", "enum": ["UNKNOWN"]},
        "evidence_source_ids": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 1,
            "uniqueItems": True,
        },
    },
    "required": [
        "transition_id",
        "source_antal",
        "pre_fingerprint",
        "post_fingerprint",
        "stop_terminal_cause",
        "evidence_source_ids",
    ],
    "oneOf": [
        {"required": ["source_transaction_id", "source_transaction_at"], "not": {"required": ["source_transactions"]}},
        {"required": ["source_transactions"], "not": {"anyOf": [
            {"required": ["source_transaction_id"]}, {"required": ["source_transaction_at"]},
        ]}},
    ],
    "additionalProperties": False,
}

MCP_POSITION_STRATEGY_ITEM_PROPERTIES = {
    "order_book_id": {"type": ["string", "integer"]},
    "instrument": {"type": "string"},
    "ticker": {"type": ["string", "null"]},
    "venue": {"type": ["string", "null"]},
    "holding": {"type": "number", "minimum": 0},
    "active_buy_volume": {"type": "number", "minimum": 0},
    "active_sell_volume": {"type": "number", "minimum": 0},
    "active_buy_count": {"type": "integer", "minimum": 0},
    "active_sell_count": {"type": "integer", "minimum": 0},
    "open_buy_volume": {"type": "number", "minimum": 0},
    "open_sell_volume": {"type": "number", "minimum": 0},
    "open_buy_count": {"type": "integer", "minimum": 0},
    "open_sell_count": {"type": "integer", "minimum": 0},
    "strategy_class": {"type": "string"},
    "horizon": {"type": "string"},
    "thesis": {"type": "string"},
    "gate": {"type": "string"},
    "audit_status": {"type": "string"},
    "recommendation": {"type": "string"},
    "priority": {"type": "string", "enum": ["A", "B", "C", "D", "E"]},
    "bucket": {"type": "string"},
    "stance": {"type": "string"},
    "next_gate": {"type": "string"},
    "protection_classification": {
        "type": "string",
        "enum": sorted(POSITION_PROTECTION_CLASSIFICATIONS),
        "description": (
            "Explicit reviewed protection state for this exact live account-position row."
        ),
    },
    "protection_reason": {
        "type": "string",
        "minLength": 1,
        "description": (
            "Instrument-specific reason the current stop/profit state is appropriate "
            "or requires repair; next_gate supplies the promotion/review condition."
        ),
    },
    "no_stop_exception_evidence": MCP_NO_STOP_EXCEPTION_EVIDENCE_SCHEMA,
    "non_stop_eligible_evidence": MCP_NON_STOP_ELIGIBLE_EVIDENCE_SCHEMA,
    "pending_protection": {
        "type": "object",
        "description": "Reviewed shortfall only: exact target and retained core, never implemented coverage. Requires explicit tenant_session_id and REPAIR_REQUIRED.",
        "properties": {
            "target_sell_antal": {"type": "number", "exclusiveMinimum": 0},
            "retained_core_antal": {"type": "number", "minimum": 0},
            "evidence_source_ids": {"type": "array", "minItems": 1, "uniqueItems": True,
                                    "items": {"type": "string", "minLength": 1}},
            "decision_at": {"type": "string", "format": "date-time"},
            "next_review_at": {"type": "string", "format": "date-time"},
        },
        "required": ["target_sell_antal", "retained_core_antal", "evidence_source_ids", "decision_at", "next_review_at"],
        "additionalProperties": False,
    },
    "protection_target_antal": {
        "type": "number",
        "exclusiveMinimum": 0,
        "description": (
            "Exact reviewed aggregate SELL Antal for an active "
            "CALIBRATED_STOP_PROFIT_LADDER; metadata never creates the broker rows."
        ),
    },
    "retained_core_antal": {
        "type": "number",
        "minimum": 0,
        "description": (
            "Exact reviewed holding Antal retained outside the active calibrated SELL target."
        ),
    },
    "proposed_correction": {"type": ["string", "null"]},
    "audit_exception": {
        "type": ["object", "null"],
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["USER_CONTROLLED_ALLOCATION", "POST_MANUAL_EXIT_DRIFT"],
            },
            "reason": {"type": "string"},
            "owner": {"type": "string"},
            "review_due": {"type": "string"},
            "allowed_mismatches": {
                "type": "array",
                "items": {"type": "string", "enum": ["holding"]},
                "minItems": 1,
            },
            "rebaseline_authorized": {"const": False},
        },
        "required": ["kind", "reason", "owner", "review_due", "allowed_mismatches"],
        "additionalProperties": False,
    },
    "preserve_audit_exception_fingerprint": {
        "type": "boolean",
        "default": False,
        "description": (
            "Update semantic plan fields while preserving an existing reviewed "
            "fingerprint and holding-only audit exception. Refuses missing or "
            "changed exception metadata and any non-holding live drift."
        ),
    },
    "source_snapshot_at": {"type": "string"},
    "campaign_transition": MCP_CAMPAIGN_TRANSITION_SCHEMA,
}
MCP_POSITION_STRATEGY_REQUIRED_FIELDS = [
    "order_book_id",
    "instrument",
    "ticker",
    "venue",
    "holding",
    "active_buy_volume",
    "active_sell_volume",
    "active_buy_count",
    "active_sell_count",
    "open_buy_volume",
    "open_sell_volume",
    "open_buy_count",
    "open_sell_count",
    "strategy_class",
    "horizon",
    "thesis",
    "gate",
    "audit_status",
    "recommendation",
    "priority",
    "bucket",
    "stance",
    "next_gate",
    "protection_classification",
    "protection_reason",
]

MCP_POSITION_STRATEGY_ITEM_CONDITIONS = [
    {
        "if": {
            "anyOf": [
                {
                    "properties": {
                        "active_sell_volume": {"exclusiveMinimum": 0}
                    },
                    "required": ["active_sell_volume"],
                },
                {
                    "properties": {"active_sell_count": {"minimum": 1}},
                    "required": ["active_sell_count"],
                },
            ]
        },
        "then": {
            "anyOf": [
                {"properties": {"protection_classification": {"const": "CALIBRATED_STOP_PROFIT_LADDER"}}},
                {"properties": {"protection_classification": {"const": "REPAIR_REQUIRED"}},
                 "required": ["pending_protection"]},
            ],
        },
    },
    {
        "if": {
            "properties": {
                "protection_classification": {
                    "const": "CALIBRATED_STOP_PROFIT_LADDER"
                }
            },
            "required": ["protection_classification"],
        },
        "then": {
            "required": ["protection_target_antal", "retained_core_antal"]
        },
    },
    {
        "if": {"required": ["pending_protection"]},
        "then": {
            "properties": {"protection_classification": {"const": "REPAIR_REQUIRED"}},
            "not": {"anyOf": [{"required": ["protection_target_antal"]}, {"required": ["retained_core_antal"]},
                              {"required": ["audit_exception"]}]},
        },
    },
    {
        "if": {
            "properties": {
                "protection_classification": {"const": "NON_STOP_ELIGIBLE"}
            },
            "required": ["protection_classification"],
        },
        "then": {"required": ["non_stop_eligible_evidence"]},
    },
    {
        "if": {
            "properties": {
                "protection_classification": {
                    "enum": ["CORE_HOLD_EXCEPTION", "NAMED_EXCEPTION"]
                },
                "holding": {"exclusiveMinimum": 1},
                "active_sell_volume": {"maximum": 0},
                "active_sell_count": {"maximum": 0},
            },
            "required": [
                "protection_classification",
                "holding",
                "active_sell_volume",
                "active_sell_count",
            ],
        },
        "then": {"required": ["no_stop_exception_evidence"]},
    },
]

MCP_LIVE_STOP_METADATA_CONDITION = {
    "if": {
        "properties": {"confirm": {"const": True}},
        "required": ["confirm"],
    },
    "then": {"required": ["strategy_intent", "strategy_reason"]},
}

MCP_LIVE_BATCH_STOP_METADATA_CONDITION = {
    "if": {
        "properties": {"confirm": {"const": True}},
        "required": ["confirm"],
    },
    "then": {
        "properties": {
            "items": {
                "items": {
                    "required": ["strategy_intent", "strategy_reason"],
                }
            }
        }
    },
}


_REVIEW_SCOPE = {
    "tenant_session_id": {"type": "string", "minLength": 1},
    "account_id": {"type": "string", "minLength": 1},
    "transactions_from": {"type": "string", "format": "date", "description": "First required native booking date."},
}
_REVIEW_DIGEST = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
_REVIEW_FILE = {
    "type": "object", "additionalProperties": False, "required": ["file", "sha256"],
    "properties": {"file": {"type": "string"}, "sha256": _REVIEW_DIGEST},
}
_ACTION_REVIEW = {
    "type": "object", "additionalProperties": False,
    "description": (
        "Coordinator only: prepare and natively check a private advisor handoff. Use review_mode=operational, "
        "the original request, explicit target books and slow's complete broker proposal. No governance JSON or confirm."
    ),
    "required": ["capture_ref", "request", "orderbook_ids", "proposal"],
    "properties": {
        "capture_ref": _REVIEW_FILE, "previous_handoff": _REVIEW_FILE,
        "request": {"type": "string", "minLength": 1},
        "orderbook_ids": {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"type": "string"}},
        "proposal": {
            "type": "object", "additionalProperties": False,
            "required": ["analyst_model", "constraints", "preconditions", "unresolved_risks", "decisions"],
            "properties": {
                "analyst_model": {"type": "string"},
                "constraints": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "preconditions": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "unresolved_risks": {"type": "array", "items": {"type": "string"}},
                "valid_until": {"type": "string", "format": "date-time"},
                "decisions": {"type": "array", "minItems": 1, "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["orderbook_id", "disposition", "reason", "next_gate", "actions"],
                    "properties": {
                        "orderbook_id": {"type": "string"}, "disposition": {"type": "string", "enum": ["ACTION_PREPARED"]},
                        "reason": {"type": "string"}, "next_gate": {"type": "string"},
                        "actions": {"type": "array", "minItems": 1, "items": {
                            "type": "object", "additionalProperties": False, "required": ["id", "tool", "arguments"],
                            "properties": {"id": {"type": "string"}, "tool": {"type": "string"},
                                           "arguments": {"type": "object", "description": "Complete native order/stop terms including exact tenant and account. No confirm."}},
                        }},
                    },
                }},
            },
        },
    },
}
_REVIEW_MODE = {
    "type": "string", "enum": list(REVIEW_MODES), "default": "governance",
    "description": "Explicit operational review may observe live grants; never certifies governance or authorizes a trade.",
}
_REVIEW_STARTUP = {
    "account_id": {"type": "string"},
    "review_startup": {
        "type": "boolean", "default": False,
        "description": "One compact status, capabilities and session inventory for review startup.",
    },
}


MCP_TOOLS = [
    {
        "name": "avanza_status",
        "description": "Show UI-owned MCP status, account, sessions and safety mode.",
        "inputSchema": {"type": "object", "properties": _REVIEW_STARTUP, "additionalProperties": False},
    },
    {
        "name": "avanza_capabilities",
        "description": "Same status and capability evidence as avanza_status; do not duplicate within a checkpoint.",
        "inputSchema": {"type": "object", "properties": _REVIEW_STARTUP, "additionalProperties": False},
    },
    {
        "name": "avanza_live_session_authorize",
        "description": "Authorize one exact account in its login session, defaulting to the selected account. Requires R/W and acknowledge=true; live mutations still require paper mode off and confirm=true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "acknowledge": {"type": "boolean", "default": False},
                "reason": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_live_session_revoke",
        "description": "Revoke live mutation permission for one exact account in its login session, defaulting to the selected account; other accounts are unchanged.",
        "inputSchema": {"type": "object", "properties": {"account_id": {"type": "string"}}, "additionalProperties": False},
    },
    {
        "name": "avanza_accounts",
        "description": "List Avanza accounts currently visible to the authenticated TUI session.",
        "inputSchema": {
            "type": "object",
            "properties": {"session_id": {"type": "string"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_sessions",
        "description": "List authenticated Avanza tenant sessions currently loaded in TUI.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "avanza_select_session",
        "description": "Switch active MCP/TUI session context to a loaded tenant session (read-only context switch).",
        "inputSchema": {
            "type": "object",
            "properties": {"session_id": {"type": "string"}},
            "required": ["session_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_select_account",
        "description": "Safely switch MCP/TUI selected account context. Read-only context switch; no order mutations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "account_id": {"type": "string"},
            },
            "required": ["account_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_courtage_class_get",
        "description": "Read the selected account holder's current Avanza courtage class and available choices. The class applies to all accounts owned by that holder.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string"},
                "account_id": {"type": "string"},
            },
            "required": ["account_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_courtage_class_set",
        "description": "Preview or change the selected account holder's courtage class. A confirmed change affects all owned accounts; requires MCP R/W, live-session authorization, and paper mode off.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string"},
                "account_id": {"type": "string"},
                "target_class": {"type": "string"},
                "confirm": {"type": "boolean", "default": False},
                "acknowledge_start_exit": {"type": "boolean", "default": False},
            },
            "required": ["account_id", "target_class"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_account_performance",
        "description": "Read Avanza account performance/development for the selected or supplied account_id over a chosen period.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "period": {"type": "string", "enum": ACCOUNT_PERFORMANCE_PERIOD_CHOICES, "default": "SINCE_START"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_instrument_chart",
        "description": "Read authenticated Avanza OHLC history for one order book and period. Read-only; intended for auditable performance and counterfactual analysis.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "orderbook_id": {"type": ["string", "integer"]},
                "period": {"type": "string", "enum": ACCOUNT_PERFORMANCE_PERIOD_CHOICES, "default": "THREE_MONTHS"},
                "resolution": {"type": "string", "enum": INSTRUMENT_CHART_RESOLUTION_CHOICES, "default": "DAY"},
                "include_points": _INCLUDE_POINTS,
            },
            "required": ["orderbook_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_instrument_chart_bundle",
        "description": "Read an asset preview bundle: normalized Avanza prices, sourced earnings events, TradingView links, coverage and warnings. Private trade/stop markers require explicit account and tenant scope; read-only.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "orderbook_id": {"type": ["string", "integer"]},
                "tv_symbol": {"type": "string", "description": "Exchange-qualified TradingView symbol, e.g. NASDAQ:AAPL."},
                "period": {"type": "string", "enum": ACCOUNT_PERFORMANCE_PERIOD_CHOICES, "default": "ONE_MONTH"},
                "resolution": {"type": "string", "enum": INSTRUMENT_CHART_RESOLUTION_CHOICES, "default": "DAY"},
                "include_points": _INCLUDE_POINTS,
                "include_private_markers": {"type": "boolean", "default": False},
                "account_id": {"type": "string"},
                "tenant_session_id": {"type": "string"},
            },
            "anyOf": [{"required": ["orderbook_id"]}, {"required": ["tv_symbol"]}],
            "allOf": [{
                "if": {"properties": {"include_private_markers": {"const": True}}, "required": ["include_private_markers"]},
                "then": {"required": ["orderbook_id", "account_id", "tenant_session_id"]},
            }],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_account_cost_attribution",
        "description": "Replay one account's cash-flow-adjusted return using scoped trade identities and posted SEK costs. Unconverted amounts cannot establish SEK turnover or FX costs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "period": {"type": "string", "enum": ACCOUNT_PERFORMANCE_PERIOD_CHOICES, "default": "THREE_MONTHS"},
                "start_date": {"type": "string"},
                "fx_fee_rate": {"type": "number", "minimum": 0, "maximum": 0.02, "default": 0.0025},
                "include_daily": {"type": "boolean", "default": False},
                "top_cost_days": {"type": "integer", "minimum": 0, "maximum": 100, "default": 10},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_frozen_holdings_attribution",
        "description": "Reconstruct an account's frozen starting-holdings path using authenticated Avanza daily prices, transactions, and cash events. Read-only and fail-closed on missing history or unsupported cash events.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "period": {"type": "string", "enum": ACCOUNT_PERFORMANCE_PERIOD_CHOICES, "default": "THREE_MONTHS"},
                "start_date": {"type": "string"},
                "include_daily": {"type": "boolean", "default": False},
            },
            "required": ["start_date"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_scrape_symbol_analytics",
        "description": "Fetch TradingView symbol analytics and technical recommendation barometers from public scanner data.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "exchange": {"type": "string", "default": TRADINGVIEW_DEFAULT_EXCHANGE},
                "market": {"type": "string", "default": TRADINGVIEW_DEFAULT_MARKET},
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_scrape_symbol_full",
        "description": "Fetch rich TradingView symbol payload (scanner analytics + technical labels + symbol profile metadata) in LLM-friendly JSON.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "exchange": {"type": "string", "default": TRADINGVIEW_DEFAULT_EXCHANGE},
                "market": {"type": "string", "default": TRADINGVIEW_DEFAULT_MARKET},
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_auth_session_start",
        "description": "Open TradingView login page in browser and show session setup instructions for authenticated MCP usage.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "open_browser": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_auth_session_set",
        "description": "Persist TradingView session cookie for authenticated tv_auth_* MCP tools.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cookie": {"type": "string"},
                "sessionid": {"type": "string"},
                "sessionid_sign": {"type": "string"},
                "source": {"type": "string", "default": "manual"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_auth_session_login_auto",
        "description": "Open instrumented browser, let user log in normally, and automatically capture/save TradingView session cookies.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "timeout_seconds": {"type": "integer", "minimum": 30, "maximum": 1800, "default": 300},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_auth_session_status",
        "description": "Show saved TradingView authenticated session status used by tv_auth_* tools.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_auth_session_clear",
        "description": "Delete saved TradingView authenticated session cookie.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_auth_symbol_analytics",
        "description": "Fetch TradingView symbol analytics in authenticated mode (inherits account entitlements from supplied TradingView cookie/session).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "exchange": {"type": "string", "default": TRADINGVIEW_DEFAULT_EXCHANGE},
                "market": {"type": "string", "default": TRADINGVIEW_DEFAULT_MARKET},
                "cookie": {"type": "string"},
                "sessionid": {"type": "string"},
                "sessionid_sign": {"type": "string"},
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_auth_symbol_full",
        "description": "Fetch rich TradingView symbol payload in authenticated mode (scanner analytics + technical labels + profile metadata + entitlement context).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "exchange": {"type": "string", "default": TRADINGVIEW_DEFAULT_EXCHANGE},
                "market": {"type": "string", "default": TRADINGVIEW_DEFAULT_MARKET},
                "cookie": {"type": "string"},
                "sessionid": {"type": "string"},
                "sessionid_sign": {"type": "string"},
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_preopen_symbol_snapshot",
        "description": "Return a compact TradingView pre-open/extended-hours review snapshot for one symbol.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "exchange": {"type": "string", "default": TRADINGVIEW_DEFAULT_EXCHANGE},
                "market": {"type": "string", "default": TRADINGVIEW_DEFAULT_MARKET},
                "authenticated": {"type": "boolean", "default": True},
                "cookie": {"type": "string"},
                "sessionid": {"type": "string"},
                "sessionid_sign": {"type": "string"},
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_preopen_batch_snapshot",
        "description": "Return TradingView pre-open snapshots for a symbol list with per-symbol error isolation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbols": {
                    "type": "array",
                    "items": {
                        "oneOf": [
                            {"type": "string"},
                            {
                                "type": "object",
                                "properties": {
                                    "symbol": {"type": "string"},
                                    "exchange": {"type": "string"},
                                },
                                "required": ["symbol"],
                                "additionalProperties": True,
                            },
                        ]
                    },
                },
                "exchange": {"type": "string", "default": TRADINGVIEW_DEFAULT_EXCHANGE},
                "market": {"type": "string", "default": TRADINGVIEW_DEFAULT_MARKET},
                "authenticated": {"type": "boolean", "default": True},
                "compact": {"type": "boolean", "default": True},
                "max_concurrency": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4},
                "cookie": {"type": "string"},
                "sessionid": {"type": "string"},
                "sessionid_sign": {"type": "string"},
            },
            "required": ["symbols"],
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_scrape_heatmap",
        "description": "Fetch TradingView market heatmap rows (top movers) using free scanner data.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "market": {"type": "string", "default": TRADINGVIEW_DEFAULT_MARKET},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                "exchanges": {"type": "array", "items": {"type": "string"}},
                "min_market_cap": {"type": "number"},
                "min_price": {"type": "number"},
                "min_volume": {"type": "number"},
                "sector": {"type": "string"},
                "industry": {"type": "string"},
                "sort_by": {"type": "string", "default": "change"},
                "include_premarket": {"type": "boolean", "default": True},
                "exclude_otc": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_tv_preopen_portfolio_bundle",
        "description": "Read-only Avanza portfolio protection state merged with TradingView pre-open market/technical snapshots.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "include_symbols": {
                    "type": "array",
                    "items": {
                        "oneOf": [
                            {"type": "string"},
                            {
                                "type": "object",
                                "properties": {
                                    "symbol": {"type": "string"},
                                    "exchange": {"type": "string"},
                                },
                                "required": ["symbol"],
                                "additionalProperties": True,
                            },
                        ]
                    },
                },
                "market": {"type": "string", "default": TRADINGVIEW_DEFAULT_MARKET},
                "authenticated": {"type": "boolean", "default": True},
                "compact": {"type": "boolean", "default": True},
                "cookie": {"type": "string"},
                "sessionid": {"type": "string"},
                "sessionid_sign": {"type": "string"},
                **MCP_SELL_COVERAGE_PROPERTIES,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_auth_watchlist",
        "description": "Best-effort TradingView watchlist monitor in authenticated mode (cookie/session required for private list context).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "reference_symbol": {"type": "string", "default": "AAPL"},
                "exchange": {"type": "string", "default": TRADINGVIEW_DEFAULT_EXCHANGE},
                "market": {"type": "string", "default": TRADINGVIEW_DEFAULT_MARKET},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
                "cookie": {"type": "string"},
                "sessionid": {"type": "string"},
                "sessionid_sign": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "tv_auth_custom_lists",
        "description": "Load authenticated TradingView custom tracking lists and rows from your TradingView profile session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "list_id": {"type": "string"},
                "list_name": {"type": "string"},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": TRADINGVIEW_WATCHLIST_ROW_LIMIT,
                    "default": TRADINGVIEW_WATCHLIST_ROW_LIMIT,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "zacks_scrape_symbol",
        "description": "Fetch Zacks rank via quote-feed and scrape symbol/report pages for Earnings ESP plus visible analysis text (best effort; HTML may be blocked without valid browser session/cookies).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "cookie": {"type": "string"},
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "fmp_analyst_recommendations",
        "description": "Fetch analyst recommendation history for a symbol from Financial Modeling Prep (requires FMP API key).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 52},
                "api_key": {"type": "string"},
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "polygon_analyst_insights",
        "description": "Fetch analyst insights/ratings for a symbol from Polygon Benzinga feed (requires Polygon API key).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 50},
                "date": {"type": "string"},
                "api_key": {"type": "string"},
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "sec_filings_recent",
        "description": "Fetch recent SEC EDGAR filings by ticker or CIK (official SEC data).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "cik": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "fred_series",
        "description": "Fetch FRED macro observations (requires a free FRED API key via FRED_API_KEY or api_key input).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "series_id": {"type": "string"},
                "api_key": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 120},
                "sort_order": {"type": "string", "enum": ["asc", "desc"], "default": "desc"},
            },
            "required": ["series_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "data_source_status",
        "description": "Return current health, freshness, and safety flags for Avanza, TradingView, Zacks, FMP, Polygon, SEC, and FRED source integrations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "default": "AAPL"},
                "exchange": {"type": "string", "default": TRADINGVIEW_DEFAULT_EXCHANGE},
                "market": {"type": "string", "default": TRADINGVIEW_DEFAULT_MARKET},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "signal_context_bundle",
        "description": "Build a compact cross-source signal bundle (TradingView technicals + SEC filings + optional Zacks/FMP/Polygon + optional FRED macro).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "symbols": {
                    "type": "array",
                    "items": {
                        "oneOf": [
                            {"type": "string"},
                            {
                                "type": "object",
                                "properties": {
                                    "symbol": {"type": "string"},
                                    "exchange": {"type": "string"},
                                },
                                "required": ["symbol"],
                                "additionalProperties": True,
                            },
                        ]
                    },
                },
                "exchange": {"type": "string", "default": TRADINGVIEW_DEFAULT_EXCHANGE},
                "market": {"type": "string", "default": TRADINGVIEW_DEFAULT_MARKET},
                "include_tradingview": {"type": "boolean", "default": True},
                "include_zacks": {"type": "boolean", "default": True},
                "include_fmp": {"type": "boolean", "default": False},
                "include_polygon": {"type": "boolean", "default": False},
                "include_sec": {"type": "boolean", "default": True},
                "compact": {"type": "boolean", "default": False},
                "fred_series_id": {"type": "string"},
                "fred_api_key": {"type": "string"},
                "fmp_api_key": {"type": "string"},
                "polygon_api_key": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_portfolio",
        "description": "List portfolio positions for the selected account, optionally filtered by one instrument.",
        "inputSchema": {
            "type": "object",
            "properties": MCP_COMPACT_FILTER_PROPERTIES,
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_stoplosses",
        "description": "List stop-loss orders with durable strategy intent and missing/mismatch metadata audit, optionally filtered by instrument, side, or status.",
        "inputSchema": {
            "type": "object",
            "properties": MCP_COMPACT_FILTER_PROPERTIES,
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_stoploss_strategy_audit",
        "description": "Refresh active broker stop-losses and audit whether every exact row has matching durable local strategy metadata. Read-only at Avanza.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "compact": {"type": "boolean", "default": True},
            },
            "required": ["account_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_stoploss_strategy_register_batch",
        "description": "Dry-run or atomically register strategy metadata for exact active broker stop rows. This changes only the local registry, never Avanza; confirm=true requires MCP R/W but not live-trading authorization.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string"},
                "session_id": {"type": "string"},
                "account_id": {"type": "string"},
                "confirm": {"type": "boolean", "default": False},
                "prune_stale": {"type": "boolean", "default": False},
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "stop_loss_id": {"type": "string"},
                            "order_book_id": {"type": "string"},
                            "side": {"type": "string", "enum": ["BUY", "SELL"]},
                            "volume": {"type": "number"},
                            "strategy_intent": {
                                "type": "string",
                                "enum": list(STOPLOSS_STRATEGY_INTENTS),
                            },
                            "strategy_reason": {"type": "string"},
                        },
                        "required": [
                            "stop_loss_id",
                            "order_book_id",
                            "side",
                            "volume",
                            "strategy_intent",
                            "strategy_reason",
                        ],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["account_id", "items"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_portfolio_review",
        "description": (
            "Fresh account and booking review. Use summary for a compact blocker index; full for offline reports. "
            "changes refreshes every source; a lost baseline returns full. Never grants authority."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "inputSchema": {
            "type": "object", "required": list(_REVIEW_SCOPE), "additionalProperties": False,
            "properties": {**_REVIEW_SCOPE, "review_mode": _REVIEW_MODE,
                           "view": {"enum": ["full", "changes", "summary"], "type": "string", "default": "full"},
                           "previous_fingerprint": _REVIEW_DIGEST,
                           "pin_capture": {"type": "boolean", "description": "Standard stdio only. Save full evidence privately under output/ and return a small summary + capture_ref."}},
        },
    },
    {
        "name": "avanza_review_registry",
        "description": (
            "Describe one metadata operation or validate exact proposed registry/campaign actions against fresh sources. "
            "Use instead of reading source. No confirm, pruning, expected_fingerprint, trade or registry write."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "inputSchema": {
            "type": "object", "additionalProperties": False, "required": ["tenant_session_id", "account_id"],
            "oneOf": [{"required": ["describe"]}, {"required": ["registry_actions"]}],
            "properties": {
                "tenant_session_id": _REVIEW_SCOPE["tenant_session_id"], "account_id": _REVIEW_SCOPE["account_id"],
                "describe": {"type": "string", "enum": list(REGISTRY_TOOLS)},
                "registry_actions": {"type": "array", "minItems": 1, "maxItems": REVIEW_BOOK_LIMIT, "items": {
                    "type": "object", "additionalProperties": False, "required": ["id", "tool", "arguments"],
                    "properties": {"id": {"type": "string"}, "tool": {"type": "string", "enum": list(REGISTRY_TOOLS)},
                                   "arguments": {"type": "object", "description": "Exact scoped fields from describe."}},
                }},
            },
        },
    },
    {
        "name": "avanza_validate_review_packet",
        "description": (
            "Recheck the original receipt against fresh native evidence. Prefer the pinned handoff from the offline "
            "review command. Never infer hashes. A verdict check verifies binding, not reviewer identity or authority."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "properties": {**_REVIEW_SCOPE, "review_mode": _REVIEW_MODE,
                           "handoff": _REVIEW_FILE, "action_review": _ACTION_REVIEW,
                           "packet": {"type": "object"}, "previous": {"type": "object"},
                           "verdict": {"type": "object"}, "receipt_sha256": _REVIEW_DIGEST,
                           "dependency_fingerprint": _REVIEW_DIGEST},
            "required": list(_REVIEW_SCOPE),
            "oneOf": [{"required": ["handoff"]}, {"required": ["packet", "receipt_sha256", "dependency_fingerprint"]},
                      {"required": ["action_review", "review_mode"]}],
        },
    },
    {
        "name": "avanza_review_price_path",
        "description": (
            "Summarize completed daily bars since an exact booked sale against recorded stages. "
            "Unverified adjustments, sessions, chronology and coverage stay blocked."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "properties": {
                **_REVIEW_SCOPE, "orderbook_id": {"type": "string"}, "sale_id": {"type": "string"},
                "market": {"type": "string", "enum": ["NYSE", "NASDAQ"]},
                "through": {"type": "string", "format": "date-time"},
                "period": {"type": "string", "enum": ACCOUNT_PERFORMANCE_PERIOD_CHOICES, "default": "ONE_YEAR"},
                "stages": {"type": "array", "minItems": 1, "maxItems": 100, "items": {
                    "type": "object", "required": ["stage_id", "threshold_drop_percent"],
                    "properties": {"stage_id": {"type": "string"}, "threshold_drop_percent": {"type": "string"},
                                   "allocation_id": {"type": "string"}, "fill_id": {"type": "string"},
                                   "allocated_quantity": {"type": "string"}}, "additionalProperties": False,
                }},
            },
            "required": [*_REVIEW_SCOPE, "orderbook_id", "sale_id", "through", "market", "stages"],
        },
    },
    {
        "name": "avanza_review_evidence",
        "description": (
            "Fresh, read-only exposure and protection review. Omit books for an account "
            "exception index, or request up to 20 books for compact rows. A matching "
            "previous_fingerprint suppresses unchanged clean rows, never issues or refresh. "
            "Not a full audit, quote, order preview or trade authority."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string"},
                "account_id": {"type": "string"},
                "orderbook_id": {"type": ["string", "integer"]},
                "orderbook_ids": {
                    "type": "array", "minItems": 1, "maxItems": REVIEW_BOOK_LIMIT,
                    "items": {"type": ["string", "integer"]},
                },
                "previous_fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            },
            "required": ["tenant_session_id", "account_id"],
            "not": {"required": ["orderbook_id", "orderbook_ids"]},
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_position_strategy_audit",
        "description": (
            "Refresh exact holdings, active stop exposure, regular open orders, "
            "and stop-intent metadata for one account, then fail closed on any "
            "missing or stale reviewed position plan, missing/contradictory "
            "protection classification, or REPAIR_REQUIRED row. Optional orderbook_id(s) "
            "restrict reconciliation; compact avoids repeated position projections. "
            "refresh=false permits short-lived monitoring cache, never an account-wide "
            "fresh governance checkpoint. Read-only at Avanza."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string"},
                "session_id": {"type": "string"},
                "account_id": {"type": "string"},
                "orderbook_id": {"type": ["string", "integer"], "description": "Audit one exact instrument; mutually exclusive with orderbook_ids."},
                "orderbook_ids": {
                    "type": "array", "minItems": 1, "maxItems": 100,
                    "items": {"type": ["string", "integer"]},
                    "description": "Audit only this bounded instrument basket, not whole-account completeness.",
                },
                "compact": {"type": "boolean", "default": False},
                "refresh": {"type": "boolean", "default": True, "description": "Fresh broker reads by default. False allows monitoring cache with per-source ages."},
            },
            "required": ["account_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_position_strategy_register_batch",
        "description": (
            "Dry-run or atomically register reviewed strategy plans for exact "
            "live account-position states. Changes only the private local "
            "registry, never Avanza; confirm=true requires MCP R/W but not "
            "live-trading authorization. An explicit per-row preservation flag "
            "can update semantics without rebaselining a reviewed holding-only "
            "exception, but refuses every stop/order or other mismatch. Every row "
            "requires an explicit protection classification and instrument-specific reason."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string"},
                "session_id": {"type": "string"},
                "account_id": {"type": "string"},
                "confirm": {"type": "boolean", "default": False},
                "prune_stale": {"type": "boolean", "default": False},
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": MCP_POSITION_STRATEGY_ITEM_PROPERTIES,
                        "required": MCP_POSITION_STRATEGY_REQUIRED_FIELDS,
                        "allOf": MCP_POSITION_STRATEGY_ITEM_CONDITIONS,
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["account_id", "items"],
            "allOf": [{
                "if": {"properties": {"items": {"contains": {"required": ["pending_protection"]}}}},
                "then": {"required": ["tenant_session_id"], "properties": {"prune_stale": {"const": False}}},
            }],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_position_strategy_reconcile_pending",
        "description": (
            "Preview or record one stale zero-prior-order position as REPAIR_REQUIRED, using complete native "
            "mixed BUY/SELL inventory proof, exact current SELL stop metadata and independently reviewed pending "
            "target/core. Confirm requires MCP R/W and the preview fingerprint. No broker mutation, trade "
            "authority, sale-lot credit, or implied stop terminal cause."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string", "minLength": 1},
                "account_id": {"type": "string", "minLength": 1},
                "orderbook_id": {"type": ["string", "integer"]},
                "pending_protection": MCP_POSITION_STRATEGY_ITEM_PROPERTIES["pending_protection"],
                "protection_reason": {"type": "string", "minLength": 1},
                "next_gate": {"type": "string", "minLength": 1},
                "absent_stop_ids": {"type": "array", "uniqueItems": True,
                                    "items": {"type": "string", "minLength": 1},
                                    "description": "Optional previously reviewed IDs absent after documented validity, not proof of cause."},
                "confirm": {"type": "boolean", "default": False},
                "expected_fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            },
            "required": ["tenant_session_id", "account_id", "orderbook_id", "pending_protection", "protection_reason", "next_gate"],
            "allOf": [{
                "if": {"required": ["confirm"], "properties": {"confirm": {"const": True}}},
                "then": {"required": ["expected_fingerprint"]},
            }],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_position_strategy_complete_pending",
        "description": (
            "Review a stop-only repair of one mixed-history pending plan. Binds unchanged native executions, "
            "the original stop rows and exactly named additional active SELL stops to the original target/core. "
            "Confirm requires MCP R/W and the preview fingerprint; changes only private metadata, never Avanza."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string", "minLength": 1},
                "account_id": {"type": "string", "minLength": 1},
                "orderbook_id": {"type": ["string", "integer"]},
                "added_stop_ids": {"type": "array", "uniqueItems": True, "minItems": 1,
                                   "items": {"type": "string", "minLength": 1}},
                "source_snapshot_at": {"type": "string", "format": "date-time",
                                       "description": "Time of the independent post-repair review; reuse it for confirmation."},
                "protection_reason": {"type": "string", "minLength": 1},
                "next_gate": {"type": "string", "minLength": 1},
                "confirm": {"type": "boolean", "default": False},
                "expected_fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            },
            "required": ["tenant_session_id", "account_id", "orderbook_id", "added_stop_ids", "source_snapshot_at",
                         "protection_reason", "next_gate"],
            "allOf": [{
                "if": {"required": ["confirm"], "properties": {"confirm": {"const": True}}},
                "then": {"required": ["expected_fingerprint"]},
            }],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_position_strategy_reconcile_campaign",
        "description": (
            "Replay booked native executions from an existing frozen campaign's baseline and verify current BUY/SELL "
            "stops. Charge new gross sales once, without increasing the allowance after a BUY. Records only "
            "REPAIR_REQUIRED. Confirmation requires MCP R/W and the preview fingerprint; no broker mutation or trade authority."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string", "minLength": 1},
                "account_id": {"type": "string", "minLength": 1},
                "orderbook_id": {"type": ["string", "integer"]},
                "execution_ids": {"type": "array", "uniqueItems": True,
                                  "items": {"type": "string", "minLength": 1},
                                  "description": "All new booked BUY and SELL execution IDs; [] for exposure-only drift."},
                "protection_reason": {"type": "string", "minLength": 1},
                "next_gate": {"type": "string", "minLength": 1},
                "confirm": {"type": "boolean", "default": False},
                "expected_fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            },
            "required": ["tenant_session_id", "account_id", "orderbook_id", "execution_ids", "protection_reason", "next_gate"],
            "allOf": [{
                "if": {"required": ["confirm"], "properties": {"confirm": {"const": True}}},
                "then": {"required": ["expected_fingerprint"]},
            }],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_position_campaign_baseline_register",
        "description": (
            "Preview or atomically initialize one immutable local sale campaign per existing exact reviewed "
            "position. Freezes 50% or 75% of each fresh holding, rounded up, or replays an original pending "
            "baseline and charges its subsequent verified native SELLs. Requires explicit approval "
            "sources; confirmation needs MCP R/W and the preview fingerprint, never live authorization. "
            "Does not trade, refresh plan fingerprints, or change broker orders."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string", "minLength": 1},
                "account_id": {"type": "string", "minLength": 1},
                "items": {"type": "array", "minItems": 1, "uniqueItems": True, "items": {
                    "type": "object", "properties": {
                        "orderbook_id": {"type": ["string", "integer"]},
                        "frozen_core_floor_pct": {"type": "number", "enum": [0.50, 0.75]},
                        "approval_source_id": {"type": "string", "minLength": 1},
                        "pending_review_fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$",
                            "description": "Optional original_pending_review_fingerprint from the exact position audit. "
                                           "Use the pre-sale holding and charge gross verified sales. Later ordered rebuys raise holdings, not allowance."},
                    },
                    "required": ["orderbook_id", "frozen_core_floor_pct", "approval_source_id"],
                    "additionalProperties": False,
                }},
                "confirm": {"type": "boolean", "default": False},
                "expected_fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            },
            "required": ["tenant_session_id", "account_id", "items"],
            "allOf": [{
                "if": {"required": ["confirm"], "properties": {"confirm": {"const": True}}},
                "then": {"required": ["expected_fingerprint"]},
            }],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_position_strategy_retire",
        "description": (
            "Preview or archive one private reviewed position plan after all final native SELL fills and zero "
            "remaining broker exposure are proven for the named tenant/account/book. Confirmation requires MCP R/W "
            "and the preview fingerprint; all evidence is refreshed. Never prunes other records or changes Avanza."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string", "minLength": 1},
                "account_id": {"type": "string", "minLength": 1},
                "orderbook_id": {"type": ["string", "integer"]},
                "final_sells": {
                    "type": "array", "minItems": 1, "uniqueItems": True,
                    "items": {
                        "type": "object",
                        "properties": {
                            "source_transaction_id": {"type": "string", "minLength": 1},
                            "source_transaction_at": {"type": "string", "minLength": 1,
                                                      "description": "Exact native trade date or aware timestamp."},
                            "source_antal": {"type": "number", "exclusiveMinimum": 0},
                        },
                        "required": ["source_transaction_id", "source_transaction_at", "source_antal"],
                        "additionalProperties": False,
                    },
                },
                "expected_fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": ["tenant_session_id", "account_id", "orderbook_id", "final_sells"],
            "allOf": [{
                "if": {"required": ["confirm"], "properties": {"confirm": {"const": True}}},
                "then": {"required": ["expected_fingerprint"]},
            }],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_open_orders",
        "description": "List live open/pending regular orders, optionally filtered by instrument, side, or status, with stable IDs for edit/cancel flows.",
        "inputSchema": {
            "type": "object",
            "properties": MCP_COMPACT_FILTER_PROPERTIES,
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_open_orders_raw",
        "description": "Debug tool: return normalized open orders plus raw Avanza order payload for schema diagnostics.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MCP_COMPACT_FILTER_PROPERTIES,
                "include_raw": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_ongoing_orders",
        "description": "List scoped broker stops, regular and fund orders, plus optional active paper orders. A missing fund collection is unavailable, not zero.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MCP_COMPACT_FILTER_PROPERTIES,
                "include_paper": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_transactions",
        "description": "List executed orders/history (BUY/SELL by default) with optional account/date/type filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MCP_COMPACT_FILTER_PROPERTIES,
                **MCP_DATE_FILTER_PROPERTIES,
                "types": {
                    "type": "array",
                    "items": {"type": "string", "enum": TRANSACTION_TYPE_CHOICES},
                },
                "isin": {"type": "string"},
                "max_elements": {"type": "integer", "minimum": 1, "maximum": 20000, "default": 1000},
                "executed_only": {"type": "boolean", "default": True},
                "include_rows": _INCLUDE_ROWS,
                "include_raw": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include the unnormalized broker transaction payload for read-only evidence preservation.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_live_snapshot",
        "description": "Read account or instrument state. Select sections to omit unrelated reads; omitted sections are not empty evidence.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MCP_COMPACT_FILTER_PROPERTIES,
                "sections": {
                    "type": "array", "minItems": 1, "uniqueItems": True,
                    "items": {"type": "string", "enum": list(LIVE_SNAPSHOT_SECTIONS)},
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_position",
        "description": "Read one account position by orderbook_id without dumping the full portfolio.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "orderbook_id": {"type": ["string", "integer"]},
            },
            "required": ["account_id", "orderbook_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_instrument_stoplosses",
        "description": "Read stop-loss rows for one instrument/account with optional side/status filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MCP_COMPACT_FILTER_PROPERTIES,
                "account_id": {"type": "string"},
                "orderbook_id": {"type": ["string", "integer"]},
            },
            "required": ["account_id", "orderbook_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_instrument_open_orders",
        "description": "Read open/pending regular orders for one instrument/account, with optional raw payload diagnostics.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MCP_COMPACT_FILTER_PROPERTIES,
                "account_id": {"type": "string"},
                "orderbook_id": {"type": ["string", "integer"]},
                "include_raw": {"type": "boolean", "default": False},
            },
            "required": ["account_id", "orderbook_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_instrument_transactions",
        "description": "Read recent transactions for one instrument/account without dumping unrelated history.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MCP_COMPACT_FILTER_PROPERTIES,
                **MCP_DATE_FILTER_PROPERTIES,
                "account_id": {"type": "string"},
                "orderbook_id": {"type": ["string", "integer"]},
                "max_elements": {"type": "integer", "minimum": 1, "maximum": 20000, "default": 1000},
                "executed_only": {"type": "boolean", "default": True},
                "include_rows": _INCLUDE_ROWS,
                "include_raw": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include the unnormalized broker transaction payload for read-only evidence preservation.",
                },
            },
            "required": ["account_id", "orderbook_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_instrument_state",
        "description": "Read one instrument's quote, position, active/error stops, open orders, recent transactions, and protection summary.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **MCP_DATE_FILTER_PROPERTIES,
                "account_id": {"type": "string"},
                "orderbook_id": {"type": ["string", "integer"]},
                "include_raw": {"type": "boolean", "default": True},
            },
            "required": ["account_id", "orderbook_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_venue_state",
        "description": (
            "Read-only exact-account U.S. venue evidence for one orderbook. "
            "Exact broker listing fields identify the exchange, not account or side eligibility. "
            "Fetches bounded official 2026 calendar, exact listing-directory, "
            "and Nasdaq initiated-today halt RSS diagnostics separately from "
            "authenticated broker instrument status. RSS no-match cannot "
            "prove no multi-day halt; missing or contradictory evidence is "
            "UNKNOWN and cannot certify a regular-session order."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string"},
                "session_id": {"type": "string"},
                "account_id": {"type": "string"},
                "orderbook_id": {"type": ["string", "integer"]},
                "side": {"type": "string", "enum": ["BUY", "SELL"]},
                "refresh": {"type": "boolean", "default": True},
                "official_sources": {"type": "boolean", "default": True,
                                     "description": "Fetch read-only allowlisted official calendar, listing, and halt RSS evidence. Disabling leaves official evidence unknown."},
            },
            "required": ["tenant_session_id", "account_id", "orderbook_id", "side"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_protection_gaps",
        "description": (
            "Audit exact strategy-classified SELL targets, failed SELL stops, and overcoverage. "
            "By default it preserves current active SELL volume as the baseline and does not "
            "infer full-holding protection for core positions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "exclude_orderbook_ids": {"type": "array", "items": {"type": ["string", "integer"]}},
                "exclude_eth": {"type": "boolean", "default": False},
                "exclude_non_stop_eligible": {"type": "boolean", "default": True},
                **MCP_SELL_COVERAGE_PROPERTIES,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_sold_today_buyback_state",
        "description": (
            "Report sales by lot. Same-day BUYs alone do not prove recovery. Only a uniquely "
            "attributed active BUY stop can reserve coverage; unfilled orders never restore exposure."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "date": {"type": "string"},
                "tight_trigger_percent_max": {"type": "number", "default": 8.0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_recovery_reachability",
        "description": (
            "Read-only fail-closed audit of active BUY reachability. Flags fixed rows beyond "
            "the review-distance limit, overly wide reversal gliders, and deep-only recovery "
            "designs without treating the thresholds as placement advice."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "include_rows": _INCLUDE_ROWS,
                "max_fixed_distance_percent": {"type": "number", "default": 15.0},
                "max_practical_fixed_distance_percent": {"type": "number", "default": 8.0},
                "max_reversal_trigger_percent": {"type": "number", "default": 4.0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_recent_fills_needing_protection",
        "description": (
            "Review recent BUY fills without assuming they require full-holding SELL stops. "
            "Missing SELL coverage is reported only against an explicit percentage or exact "
            "strategy-classified target."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "since": {"type": "string"},
                "exclude_eth": {"type": "boolean", "default": True},
                **MCP_SELL_COVERAGE_PROPERTIES,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_verify_no_raw_failed_orders",
        "description": "Compact post-mutation check for failed/rejected open regular orders.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "orderbook_ids": {"type": "array", "items": {"type": ["string", "integer"]}},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_verify_protection",
        "description": (
            "Compact post-mutation check against exact strategy SELL targets. Without explicit "
            "targets, it checks failed SELL rows and overcoverage without inferring a full-holding exit."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "orderbook_ids": {"type": "array", "items": {"type": ["string", "integer"]}},
                "full_holding": {"type": "boolean", "default": True},
                "exclude_eth": {"type": "boolean", "default": True},
                "exclude_orderbook_ids": {
                    "type": "array",
                    "items": {"type": ["string", "integer"]},
                },
                "exclude_non_stop_eligible": {"type": "boolean", "default": True},
                **MCP_SELL_COVERAGE_PROPERTIES,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_realtime_quotes",
        "description": "Fetch real-time quote snapshot for selected account holdings (best with a 5s polling loop).",
        "inputSchema": {
            "type": "object",
            "properties": {"account_id": {"type": "string"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_orderbook_quotes",
        "description": "Fetch arbitrary quote snapshots for supplied orderbook IDs (supports 5s polling loops for 20-50 symbols).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "orderbook_ids": {
                    "type": "array",
                    "items": {"type": ["string", "integer"]},
                },
                "fields": {"type": "array", "items": {"type": "string"}},
                "refresh": {"type": "boolean", "default": True},
            },
            "required": ["orderbook_ids"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_market_movers",
        "description": "Fetch Avanza market movers (gainers/losers) with optional country/market/turnover filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "countryCodes": {"type": "array", "items": {"type": "string"}, "default": ["SE"]},
                "marketPlaces": {"type": "array", "items": {"type": "string"}},
                "min_price": {"type": "number"},
                "min_total_value_traded": {"type": "number"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 30},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_index_constituents",
        "description": "Fetch index constituents (default OMXS30) with optional quote/spread enrichment for building a liquid scalp universe.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "index_id": {"type": ["string", "integer"], "default": "19002"},
                "index_name": {"type": "string", "default": "OMXS30"},
                "include_quotes": {"type": "boolean", "default": False},
                "include_spread": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_fee_estimate",
        "description": "Estimate modeled courtage/FX costs and break-even move for a planned trade; reports exactness and provenance and can fail closed when exact fees are required.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "orderbook_id": {"type": "string"},
                "side": {"type": "string"},
                "price": {"type": "number"},
                "quantity": {"type": "integer"},
                "currency": {"type": "string"},
                "market": {"type": "string"},
                "brokerage_class": {"type": "string"},
                "require_exact": {
                    "type": "boolean",
                    "default": False,
                    "description": "Reject the request unless the result is backed by an exact broker fee preview or tariff readback.",
                },
            },
            "required": ["account_id", "orderbook_id", "side", "price", "quantity"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_search_stock",
        "description": "Search Avanza stock/order book data by name, ticker, or ISIN.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_paper_stoploss_set",
        "description": "Create a local paper stop-loss order. This never places an Avanza order and is allowed in MCP read-only mode.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "order_book_id": {"type": "string"},
                "instrument": {"type": "string"},
                "trigger_type": {"type": "string"},
                "trigger_value": {"type": "number"},
                "trigger_value_type": {"type": "string", "default": "%"},
                "valid_until": {"type": "string"},
                "order_type": {"type": "string", "default": "sell"},
                "order_price": {"type": "number"},
                "order_price_type": {"type": "string", "default": "%"},
                "volume": {"type": "number"},
                "order_valid_days": {"type": "integer", "default": STOPLOSS_ORDER_VALID_DAYS_DEFAULT},
                "trigger_on_market_maker_quote": {"type": "boolean", "default": False},
                "short_selling_allowed": {"type": "boolean", "default": False},
                "strategy_intent": {"type": "string", "enum": list(STOPLOSS_STRATEGY_INTENTS)},
                "strategy_reason": {"type": "string"},
            },
            "required": [
                "account_id",
                "order_book_id",
                "trigger_value",
                "order_price",
                "volume",
                "strategy_intent",
                "strategy_reason",
            ],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_paper_orders",
        "description": "List local paper-trading orders and events for the selected account, or a supplied account_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "active_only": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_paper_positions",
        "description": "List paper positions for a selected account/session, with optional active-only filter.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "session_id": {"type": "string"},
                "tenant_session_id": {"type": "string"},
                "active_only": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_paper_trades",
        "description": "List completed paper trades (entry+exit ledger rows) for account/session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "session_id": {"type": "string"},
                "tenant_session_id": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_paper_session_summary",
        "description": "Return P/L summary for a paper trading session/account.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "session_id": {"type": "string"},
                "tenant_session_id": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_paper_order_set",
        "description": "Create a local paper buy/sell order. This never places an Avanza order and is allowed in MCP read-only mode.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "order_book_id": {"type": "string"},
                "instrument": {"type": "string"},
                "order_type": {"type": "string", "default": "buy"},
                "price": {"type": "number"},
                "valid_until": {"type": "string"},
                "volume": {"type": "integer"},
                "condition": {"type": "string", "default": "normal"},
                "session_id": {"type": "string"},
                "tenant_session_id": {"type": "string"},
                "fill_immediately": {"type": "boolean", "default": False},
                "entry_reason": {"type": "string"},
                "stop_price": {"type": "number"},
                "target_price": {"type": "number"},
            },
            "required": ["account_id", "order_book_id", "price", "valid_until", "volume"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_paper_order_exit",
        "description": "Close an open paper position by position_id or orderbook_id and create a completed paper trade entry.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "position_id": {"type": "string"},
                "orderbook_id": {"type": "string"},
                "exit_price": {"type": "number"},
                "exit_reason": {"type": "string"},
                "session_id": {"type": "string"},
                "tenant_session_id": {"type": "string"},
            },
            "required": ["account_id", "exit_price"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_paper_risk_state",
        "description": "Evaluate paper-session guardrails before allowing a new trade entry.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "tenant_session_id": {"type": "string"},
                "account_id": {"type": "string"},
                "max_open_trades": {"type": "integer", "default": 3},
                "max_trade_notional_sek": {"type": "number", "default": 5000},
                "max_loss_per_trade_sek": {"type": "number", "default": 250},
                "max_session_loss_sek": {"type": "number", "default": 800},
                "stop_after_consecutive_losses": {"type": "integer", "default": 3},
            },
            "required": ["account_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_scalp_watchlist_set",
        "description": "Store/update a named scalp watchlist (orderbook IDs + optional labels) in local paper session state.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "watchlist_id": {"type": "string"},
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "orderbook_id": {"type": ["string", "integer"]},
                            "label": {"type": "string"},
                        },
                        "required": ["orderbook_id"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["watchlist_id", "items"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_scalp_watchlist_get",
        "description": "Load a named scalp watchlist and optionally include current quotes for all members.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "watchlist_id": {"type": "string"},
                "include_quotes": {"type": "boolean", "default": True},
            },
            "required": ["watchlist_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_paper_cancel",
        "description": "Cancel a local paper order. This never changes Avanza and is allowed in MCP read-only mode.",
        "inputSchema": {
            "type": "object",
            "properties": {"paper_order_id": {"type": "string"}},
            "required": ["paper_order_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_stoploss_set",
        "description": "Dry-run or place a stop-loss order. Live placement requires TUI R/W mode, confirm=true, strategy_intent, and strategy_reason.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "order_book_id": {"type": "string"},
                "trigger_type": {"type": "string"},
                "trigger_value": {"type": "number"},
                "trigger_value_type": {"type": "string", "default": "%"},
                "valid_until": {"type": "string"},
                "order_type": {"type": "string", "default": "sell"},
                "order_price": {"type": "number"},
                "order_price_type": {"type": "string", "default": "%"},
                "volume": {"type": "number"},
                "order_valid_days": {"type": "integer", "default": STOPLOSS_ORDER_VALID_DAYS_DEFAULT},
                "trigger_on_market_maker_quote": {"type": "boolean", "default": False},
                "short_selling_allowed": {"type": "boolean", "default": False},
                "strategy_intent": {"type": "string", "enum": list(STOPLOSS_STRATEGY_INTENTS)},
                "strategy_reason": {"type": "string"},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": [
                "account_id",
                "order_book_id",
                "trigger_value",
                "order_price",
                "volume",
            ],
            "allOf": [MCP_LIVE_STOP_METADATA_CONDITION],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_stoploss_set_batch",
        "description": "Place multiple stop-loss orders with per-item validation/readback. Every live item requires strategy_intent and strategy_reason in addition to TUI R/W mode, live authorization, and confirm=true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_session_id": {"type": "string"},
                "session_id": {"type": "string"},
                "account_id": {"type": "string"},
                "confirm": {"type": "boolean", "default": False},
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "order_book_id": {"type": "string"},
                            "trigger_type": {"type": "string"},
                            "trigger_value": {"type": "number"},
                            "trigger_value_type": {"type": "string", "default": "%"},
                            "valid_until": {"type": "string"},
                            "order_type": {"type": "string", "default": "sell"},
                            "order_price": {"type": "number"},
                            "order_price_type": {"type": "string", "default": "%"},
                            "volume": {"type": "number"},
                            "order_valid_days": {"type": "integer", "default": STOPLOSS_ORDER_VALID_DAYS_DEFAULT},
                            "trigger_on_market_maker_quote": {"type": "boolean", "default": False},
                            "short_selling_allowed": {"type": "boolean", "default": False},
                            "strategy_intent": {"type": "string", "enum": list(STOPLOSS_STRATEGY_INTENTS)},
                            "strategy_reason": {"type": "string"},
                        },
                        "required": ["order_book_id", "trigger_value", "order_price", "volume"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["account_id", "items"],
            "allOf": [MCP_LIVE_BATCH_STOP_METADATA_CONDITION],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_order_set",
        "description": "Dry-run or place a regular buy/sell order. Live placement requires TUI R/W mode and confirm=true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "order_book_id": {"type": "string"},
                "order_type": {"type": "string", "default": "buy"},
                "price": {"type": "number"},
                "valid_until": {"type": "string"},
                "volume": {"type": "integer"},
                "condition": {"type": "string", "default": "normal"},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": ["account_id", "order_book_id", "price", "valid_until", "volume"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_order_edit",
        "description": "Dry-run or update an existing open order (price/volume/valid_until). Live update requires TUI R/W mode and confirm=true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "order_id": {"type": "string"},
                "price": {"type": "number"},
                "valid_until": {"type": "string"},
                "volume": {"type": "integer"},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": ["account_id", "order_id", "price", "valid_until", "volume"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_open_order_edit",
        "description": "Dry-run or update an existing open/pending regular order (alias of avanza_order_edit). Live update requires TUI R/W mode and confirm=true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "order_id": {"type": "string"},
                "price": {"type": "number"},
                "valid_until": {"type": "string"},
                "volume": {"type": "integer"},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": ["account_id", "order_id", "price", "valid_until", "volume"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_order_delete",
        "description": "Dry-run or delete a regular open order. Live deletion requires TUI R/W mode and confirm=true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "order_id": {"type": "string"},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": ["account_id", "order_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_open_order_cancel",
        "description": "Dry-run or cancel an existing open/pending regular order (alias of avanza_order_delete). Live cancellation requires TUI R/W mode and confirm=true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "order_id": {"type": "string"},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": ["account_id", "order_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_stoploss_delete",
        "description": "Dry-run or delete a stop-loss order. Live deletion requires TUI R/W mode, confirm=true, strategy_intent, strategy_reason, and an exact match to durable stop metadata.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "stop_loss_id": {"type": "string"},
                "strategy_intent": {"type": "string", "enum": list(STOPLOSS_STRATEGY_INTENTS)},
                "strategy_reason": {"type": "string"},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": ["account_id", "stop_loss_id"],
            "allOf": [MCP_LIVE_STOP_METADATA_CONDITION],
            "additionalProperties": False,
        },
    },
    {
        "name": "avanza_stoploss_edit",
        "description": "Dry-run or edit an existing stop-loss (place new + delete old). Live MCP placement requires strategy_intent and strategy_reason.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "stop_loss_id": {"type": "string"},
                "order_book_id": {"type": "string"},
                "trigger_type": {"type": "string"},
                "trigger_value": {"type": "number"},
                "trigger_value_type": {"type": "string", "default": "%"},
                "valid_until": {"type": "string"},
                "order_type": {"type": "string", "default": "sell"},
                "order_price": {"type": "number"},
                "order_price_type": {"type": "string", "default": "%"},
                "volume": {"type": "number"},
                "order_valid_days": {"type": "integer", "default": STOPLOSS_ORDER_VALID_DAYS_DEFAULT},
                "trigger_on_market_maker_quote": {"type": "boolean", "default": False},
                "short_selling_allowed": {"type": "boolean", "default": False},
                "strategy_intent": {"type": "string", "enum": list(STOPLOSS_STRATEGY_INTENTS)},
                "strategy_reason": {"type": "string"},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": [
                "account_id",
                "stop_loss_id",
                "order_book_id",
                "trigger_value",
                "order_price",
                "volume",
            ],
            "allOf": [MCP_LIVE_STOP_METADATA_CONDITION],
            "additionalProperties": False,
        },
    },
]

PAPER_SESSION_ID_TOOLS = {
    "avanza_paper_order_set",
    "avanza_paper_order_exit",
    "avanza_paper_positions",
    "avanza_paper_trades",
    "avanza_paper_session_summary",
    "avanza_paper_risk_state",
}
TENANT_SESSION_CONTROL_TOOLS = {"avanza_select_session"}
TENANT_SESSION_SCOPED_TOOLS = {
    "avanza_status",
    "avanza_capabilities",
    "avanza_live_session_authorize",
    "avanza_live_session_revoke",
    "avanza_accounts",
    "avanza_select_account",
    "avanza_courtage_class_get",
    "avanza_courtage_class_set",
    "avanza_account_performance",
    "avanza_instrument_chart",
    "avanza_account_cost_attribution",
    "avanza_frozen_holdings_attribution",
    "avanza_portfolio",
    "avanza_stoplosses",
    "avanza_stoploss_strategy_audit",
    "avanza_stoploss_strategy_register_batch",
    "avanza_portfolio_review",
    "avanza_review_registry",
    "avanza_validate_review_packet",
    "avanza_review_price_path",
    "avanza_review_evidence",
    "avanza_position_strategy_audit",
    "avanza_position_strategy_register_batch",
    "avanza_position_strategy_reconcile_pending",
    "avanza_position_strategy_complete_pending",
    "avanza_position_strategy_reconcile_campaign",
    "avanza_position_strategy_retire",
    "avanza_position_campaign_baseline_register",
    "avanza_open_orders",
    "avanza_open_orders_raw",
    "avanza_ongoing_orders",
    "avanza_transactions",
    "avanza_live_snapshot",
    "avanza_position",
    "avanza_instrument_stoplosses",
    "avanza_instrument_open_orders",
    "avanza_instrument_transactions",
    "avanza_instrument_state",
    "avanza_venue_state",
    "avanza_protection_gaps",
    "avanza_sold_today_buyback_state",
    "avanza_recovery_reachability",
    "avanza_recent_fills_needing_protection",
    "avanza_verify_no_raw_failed_orders",
    "avanza_verify_protection",
    "avanza_realtime_quotes",
    "avanza_tv_preopen_portfolio_bundle",
    "avanza_fee_estimate",
    "avanza_stoploss_set",
    "avanza_stoploss_set_batch",
    "avanza_order_set",
    "avanza_order_edit",
    "avanza_open_order_edit",
    "avanza_order_delete",
    "avanza_open_order_cancel",
    "avanza_stoploss_delete",
    "avanza_stoploss_edit",
    *PAPER_SESSION_ID_TOOLS,
}
