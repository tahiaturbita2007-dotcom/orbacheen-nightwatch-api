from datetime import datetime
from typing import Any, Dict, Optional, Tuple

VALID_EVENT_TYPES = {
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "BILL_PAY",
    "CARD_TXN",
    "DEVICE_CHANGE",
    "LOGIN",
    "MFS_CASHOUT",
    "PASSWORD_RESET",
    "REMITTANCE_IN",
    "RULES_UPDATE",
    "SALARY_CREDIT",
    "SESSION_END",
    "SESSION_START",
    "SIM_SWAP",
    "TRANSFER",
}

VALID_RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
VALID_ENTRY_MODES = {"ONLINE", "POS"}
VALID_VERDICTS = {"FRAUD", "LEGIT"}
VALID_SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
VALID_AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
VALID_DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
VALID_REASONS = {
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
}

MONEY_IN_TYPES = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES


def is_strict_int(val: Any) -> bool:
    return type(val) is int


def is_strict_bool(val: Any) -> bool:
    return type(val) is bool


def is_non_empty_str(val: Any) -> bool:
    return type(val) is str and len(val) > 0


def parse_timestamp(val: Any) -> Optional[datetime]:
    if type(val) is not str:
        return None
    try:
        dt = datetime.fromisoformat(val)
        if dt.tzinfo is None:
            return None
        return dt
    except ValueError:
        return None


def parse_date(val: Any) -> bool:
    if type(val) is not str or len(val) != 10:
        return False
    try:
        datetime.strptime(val, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _require_fields(obj: Dict[str, Any], fields: list[str]) -> Optional[Tuple[int, str]]:
    for f in fields:
        if f not in obj or obj[f] is None:
            return (400, "MISSING_FIELD")
    return None


def _validate_customer(cust: Any) -> Optional[Tuple[int, str]]:
    if type(cust) is not dict:
        return (400, "INVALID_FIELD")
    err = _require_fields(
        cust,
        ["id", "segment", "age_band", "account_age_days", "last_active_days", "avg_monthly_out", "home_geo"],
    )
    if err:
        return err
    if not is_non_empty_str(cust["id"]) or not is_non_empty_str(cust["home_geo"]):
        return (400, "INVALID_FIELD")
    if cust["segment"] not in VALID_SEGMENTS or cust["age_band"] not in VALID_AGE_BANDS:
        return (400, "INVALID_FIELD")
    if (
        not is_strict_int(cust["account_age_days"])
        or cust["account_age_days"] < 0
        or not is_strict_int(cust["last_active_days"])
        or cust["last_active_days"] < 0
        or not is_strict_int(cust["avg_monthly_out"])
        or cust["avg_monthly_out"] < 0
    ):
        return (400, "INVALID_FIELD")
    return None


def _validate_ruleset_structure(rules_obj: Any) -> Optional[Tuple[int, str]]:
    if type(rules_obj) is not dict:
        return (400, "INVALID_FIELD")
    err = _require_fields(rules_obj, ["version", "default", "rules"])
    if err:
        return err
    if type(rules_obj["version"]) is not str or type(rules_obj["default"]) is not dict or type(rules_obj["rules"]) is not list:
        return (400, "INVALID_FIELD")
    default = rules_obj["default"]
    err = _require_fields(default, ["decision", "reason"])
    if err:
        return err
    if default["decision"] not in VALID_DECISIONS or default["reason"] not in VALID_REASONS:
        return (400, "INVALID_FIELD")
    for r in rules_obj["rules"]:
        if type(r) is not dict:
            return (400, "INVALID_FIELD")
        err = _require_fields(r, ["id", "priority", "enabled", "text"])
        if err:
            return err
        if (
            not is_non_empty_str(r["id"])
            or not is_strict_int(r["priority"])
            or not is_strict_bool(r["enabled"])
            or not is_non_empty_str(r["text"])
        ):
            return (400, "INVALID_FIELD")
    return None


def validate_event(event: Any, session_exists: bool, known_accounts: Optional[set[str]] = None) -> Optional[Tuple[int, str]]:
    if type(event) is not dict:
        return (400, "MALFORMED_JSON")

    err = _require_fields(event, ["session_id", "seq", "type", "ts", "received_at"])
    if err:
        return err

    if not is_non_empty_str(event["session_id"]):
        return (400, "INVALID_FIELD")
    if not is_strict_int(event["seq"]) or event["seq"] < 1:
        return (400, "INVALID_FIELD")
    if type(event["type"]) is not str:
        return (400, "INVALID_FIELD")

    etype = event["type"]
    if etype not in VALID_EVENT_TYPES:
        return (400, "UNKNOWN_TYPE")

    if parse_timestamp(event["ts"]) is None or parse_timestamp(event["received_at"]) is None:
        return (400, "INVALID_FIELD")

    if etype == "SESSION_START" and event["seq"] != 1:
        return (400, "INVALID_FIELD")
    if etype != "SESSION_START" and event["seq"] == 1:
        return (400, "INVALID_FIELD")

    if etype != "SESSION_START" and not session_exists:
        return (400, "UNKNOWN_SESSION")

    if etype == "SESSION_START":
        err = _require_fields(event, ["config"])
        if err:
            return err
        cfg = event["config"]
        if type(cfg) is not dict:
            return (400, "INVALID_FIELD")
        err = _require_fields(
            cfg, ["night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"]
        )
        if err:
            return err
        if parse_timestamp(cfg["night_start"]) is None or parse_timestamp(cfg["night_end"]) is None:
            return (400, "INVALID_FIELD")
        if (
            not is_strict_int(cfg["hold_capacity_per_hour"])
            or cfg["hold_capacity_per_hour"] < 0
            or not is_strict_int(cfg["gap_timeout_ms"])
            or cfg["gap_timeout_ms"] < 0
            or type(cfg["accounts"]) is not list
        ):
            return (400, "INVALID_FIELD")
        for acc in cfg["accounts"]:
            if type(acc) is not dict:
                return (400, "INVALID_FIELD")
            err = _require_fields(acc, ["account_id", "customer_id", "balance"])
            if err:
                return err
            if (
                not is_non_empty_str(acc["account_id"])
                or not is_non_empty_str(acc["customer_id"])
                or not is_strict_int(acc["balance"])
                or acc["balance"] < 0
            ):
                return (400, "INVALID_FIELD")
        return _validate_ruleset_structure(cfg["rules"])

    if etype == "RULES_UPDATE":
        err = _require_fields(event, ["rules"])
        if err:
            return err
        return _validate_ruleset_structure(event["rules"])

    if etype == "SESSION_END":
        return None

    if etype == "ANALYST_VERDICT":
        err = _require_fields(event, ["ref_seq", "verdict"])
        if err:
            return err
        if not is_strict_int(event["ref_seq"]) or event["ref_seq"] < 1:
            return (400, "INVALID_FIELD")
        if event["verdict"] not in VALID_VERDICTS:
            return (400, "INVALID_FIELD")
        return None

    err = _require_fields(event, ["customer"])
    if err:
        return err
    err = _validate_customer(event["customer"])
    if err:
        return err

    if etype == "SIM_SWAP":
        return None

    if etype == "LOGIN":
        err = _require_fields(event, ["device_id", "geo", "success"])
        if err:
            return err
        if not is_non_empty_str(event["device_id"]) or not is_non_empty_str(event["geo"]) or not is_strict_bool(event["success"]):
            return (400, "INVALID_FIELD")
        return None

    if etype == "DEVICE_CHANGE":
        err = _require_fields(event, ["old_device_id", "new_device_id"])
        if err:
            return err
        if not is_non_empty_str(event["old_device_id"]) or not is_non_empty_str(event["new_device_id"]):
            return (400, "INVALID_FIELD")
        return None

    if etype == "PASSWORD_RESET":
        err = _require_fields(event, ["device_id", "method"])
        if err:
            return err
        if not is_non_empty_str(event["device_id"]) or not is_non_empty_str(event["method"]):
            return (400, "INVALID_FIELD")
        return None

    if etype == "BENEFICIARY_ADD":
        err = _require_fields(event, ["beneficiary"])
        if err:
            return err
        ben = event["beneficiary"]
        if type(ben) is not dict:
            return (400, "INVALID_FIELD")
        err = _require_fields(ben, ["account_id", "bank", "name"])
        if err:
            return err
        if not is_non_empty_str(ben["account_id"]) or not is_non_empty_str(ben["bank"]) or not is_non_empty_str(ben["name"]):
            return (400, "INVALID_FIELD")
        return None

    if etype in MONEY_TYPES:
        err = _require_fields(event, ["account_id", "amount"])
        if err:
            return err
        if not is_non_empty_str(event["account_id"]):
            return (400, "INVALID_FIELD")
        if not is_strict_int(event["amount"]) or event["amount"] <= 0:
            return (400, "INVALID_FIELD")
        if known_accounts is not None and event["account_id"] not in known_accounts:
            return (400, "UNKNOWN_ACCOUNT")

    if etype == "TRANSFER":
        err = _require_fields(event, ["rail", "device_id", "geo", "counterparty"])
        if err:
            return err
        if event["rail"] not in VALID_RAILS or not is_non_empty_str(event["device_id"]) or not is_non_empty_str(event["geo"]):
            return (400, "INVALID_FIELD")
        if "memo" in event and event["memo"] is not None and type(event["memo"]) is not str:
            return (400, "INVALID_FIELD")
        cp = event["counterparty"]
        if type(cp) is not dict:
            return (400, "INVALID_FIELD")
        err = _require_fields(cp, ["account_id", "bank", "name"])
        if err:
            return err
        if "first_seen" not in cp:
            return (400, "MISSING_FIELD")
        if not is_non_empty_str(cp["account_id"]) or not is_non_empty_str(cp["bank"]) or not is_non_empty_str(cp["name"]):
            return (400, "INVALID_FIELD")
        if cp["first_seen"] is not None and not parse_date(cp["first_seen"]):
            return (400, "INVALID_FIELD")
        if event["rail"] == "INTERNAL" and known_accounts is not None and cp["account_id"] not in known_accounts:
            return (400, "UNKNOWN_ACCOUNT")
        return None

    if etype == "MFS_CASHOUT":
        err = _require_fields(event, ["agent_id", "geo"])
        if err:
            return err
        if not is_non_empty_str(event["agent_id"]) or not is_non_empty_str(event["geo"]):
            return (400, "INVALID_FIELD")
        if "memo" in event and event["memo"] is not None and type(event["memo"]) is not str:
            return (400, "INVALID_FIELD")
        return None

    if etype == "CARD_TXN":
        err = _require_fields(event, ["card_id", "merchant", "entry_mode"])
        if err:
            return err
        if not is_non_empty_str(event["card_id"]) or event["entry_mode"] not in VALID_ENTRY_MODES:
            return (400, "INVALID_FIELD")
        m = event["merchant"]
        if type(m) is not dict:
            return (400, "INVALID_FIELD")
        err = _require_fields(m, ["id", "category", "country"])
        if err:
            return err
        if not is_non_empty_str(m["id"]) or not is_non_empty_str(m["category"]) or not is_non_empty_str(m["country"]):
            return (400, "INVALID_FIELD")
        return None

    if etype == "BILL_PAY":
        err = _require_fields(event, ["biller_category"])
        if err:
            return err
        if not is_non_empty_str(event["biller_category"]):
            return (400, "INVALID_FIELD")
        return None

    if etype == "SALARY_CREDIT":
        err = _require_fields(event, ["source"])
        if err:
            return err
        if not is_non_empty_str(event["source"]):
            return (400, "INVALID_FIELD")
        return None

    if etype == "REMITTANCE_IN":
        err = _require_fields(event, ["source_country"])
        if err:
            return err
        if not is_non_empty_str(event["source_country"]):
            return (400, "INVALID_FIELD")
        return None

    return None