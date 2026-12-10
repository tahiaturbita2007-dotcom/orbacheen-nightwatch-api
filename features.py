from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Set
from validator import MONEY_OUT_TYPES

DHAKA_TZ = timezone(timedelta(hours=6))
OUTGOING_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}


def to_dhaka(ts_str: str) -> datetime:
    return datetime.fromisoformat(ts_str).astimezone(DHAKA_TZ)


def get_nested(obj: Any, dotted_path: str) -> Any:
    curr = obj
    for part in dotted_path.split("."):
        if type(curr) is not dict or part not in curr:
            return None
        curr = curr[part]
    return curr


def collect_referenced_facts(compiled_ruleset: Dict[str, Any]) -> Set[str]:
    refs: Set[str] = set()

    def walk(cond: Dict[str, Any]) -> None:
        if "all" in cond:
            for c in cond["all"]:
                walk(c)
        elif "any" in cond:
            for c in cond["any"]:
                walk(c)
        elif "not" in cond:
            walk(cond["not"])
        elif "fact" in cond:
            refs.add(cond["fact"])

    for r in compiled_ruleset.get("rules", []):
        if r.get("enabled"):
            walk(r["when"])
    return refs


def resolve_fact(
    fact_name: str,
    event: Dict[str, Any],
    history: List[Dict[str, Any]],
    available_balance: int,
    confirmed_fraud_payees: Set[str],
) -> Any:
    if fact_name.startswith("event."):
        return get_nested(event, fact_name[6:])

    etype = event.get("type")
    curr_ts = to_dhaka(event["ts"])

    if fact_name == "account.balance":
        return available_balance if etype in MONEY_OUT_TYPES else None

    if fact_name == "txn.hour":
        return curr_ts.hour if etype in MONEY_OUT_TYPES else None

    if fact_name == "txn.geo_is_home":
        if etype in MONEY_OUT_TYPES and event.get("geo") is not None:
            home_geo = get_nested(event, "customer.home_geo")
            if home_geo is not None:
                return event["geo"] == home_geo
        return None

    if fact_name == "txn.amount_pct_of_monthly_avg":
        if etype in MONEY_OUT_TYPES and event.get("amount") is not None:
            avg_out = get_nested(event, "customer.avg_monthly_out")
            if type(avg_out) is int:
                return (event["amount"] * 100) // max(1, avg_out)
        return None

    if fact_name == "counterparty.is_new":
        if etype != "TRANSFER":
            return None
        return get_nested(event, "counterparty.first_seen") is None

    if fact_name == "counterparty.first_seen_days":
        if etype != "TRANSFER":
            return None
        fs = get_nested(event, "counterparty.first_seen")
        if fs is None:
            return None
        fs_date = datetime.strptime(fs, "%Y-%m-%d").date()
        return (curr_ts.date() - fs_date).days

    if fact_name == "counterparty.confirmed_fraud":
        if etype != "TRANSFER":
            return None
        cp_acc = get_nested(event, "counterparty.account_id")
        return cp_acc in confirmed_fraud_payees if cp_acc is not None else False

    if fact_name == "counterparty.mins_since_beneficiary_add":
        if etype != "TRANSFER":
            return None
        cust_id = get_nested(event, "customer.id")
        cp_acc = get_nested(event, "counterparty.account_id")
        if cust_id is None or cp_acc is None:
            return None
        for past in reversed(history):
            if (
                past.get("type") == "BENEFICIARY_ADD"
                and get_nested(past, "customer.id") == cust_id
                and get_nested(past, "beneficiary.account_id") == cp_acc
            ):
                past_ts = to_dhaka(past["ts"])
                return int((curr_ts - past_ts).total_seconds()) // 60
        return None

    if fact_name.startswith("f."):
        return _compute_feature(fact_name, event, curr_ts, history)

    return None


def _in_window(past_ts: datetime, curr_ts: datetime, window_mins: int) -> bool:
    diff = (curr_ts - past_ts).total_seconds()
    return 0 <= diff <= window_mins * 60


def _typed_key(val: Any) -> tuple:
    return (type(val).__name__, val)


def _compute_feature(
    name: str,
    event: Dict[str, Any],
    curr_ts: datetime,
    history: List[Dict[str, Any]],
) -> Any:
    acc_id = event.get("account_id")
    cust_id = get_nested(event, "customer.id")
    card_id = event.get("card_id")
    dev_id = event.get("device_id")
    cp_acc = get_nested(event, "counterparty.account_id")

    def iter_events(include_current: bool):
        for p in history:
            yield p
        if include_current:
            yield event

    if name == "f.agents_90m":
        if acc_id is None:
            return None
        seen = set()
        for e in iter_events(True):
            if e.get("type") == "MFS_CASHOUT" and e.get("account_id") == acc_id and e.get("agent_id") is not None:
                if _in_window(to_dhaka(e["ts"]), curr_ts, 90):
                    seen.add(_typed_key(e["agent_id"]))
        return len(seen)

    if name == "f.cp_senders_30m":
        if cp_acc is None:
            return None
        seen = set()
        for e in iter_events(True):
            if (
                e.get("type") == "TRANSFER"
                and get_nested(e, "counterparty.account_id") == cp_acc
                and e.get("account_id") is not None
            ):
                if _in_window(to_dhaka(e["ts"]), curr_ts, 30):
                    seen.add(_typed_key(e["account_id"]))
        return len(seen)

    if name == "f.payers_60m":
        if cp_acc is None:
            return None
        seen = set()
        for e in iter_events(False):
            if (
                e.get("type") == "TRANSFER"
                and get_nested(e, "counterparty.account_id") == cp_acc
                and e.get("account_id") is not None
            ):
                if _in_window(to_dhaka(e["ts"]), curr_ts, 60):
                    seen.add(_typed_key(e["account_id"]))
        return len(seen)

    if name == "f.senders_15m":
        if cp_acc is None:
            return None
        seen = set()
        for e in iter_events(True):
            if (
                e.get("type") == "TRANSFER"
                and get_nested(e, "counterparty.account_id") == cp_acc
                and e.get("account_id") is not None
            ):
                if _in_window(to_dhaka(e["ts"]), curr_ts, 15):
                    seen.add(_typed_key(e["account_id"]))
        return len(seen)

    if name == "f.senders_to_cp_60m":
        if cp_acc is None:
            return None
        seen = set()
        for e in iter_events(True):
            if (
                e.get("type") == "TRANSFER"
                and get_nested(e, "counterparty.account_id") == cp_acc
                and e.get("account_id") is not None
            ):
                if _in_window(to_dhaka(e["ts"]), curr_ts, 60):
                    seen.add(_typed_key(e["account_id"]))
        return len(seen)

    if name == "f.dev_people_60m":
        if dev_id is None:
            return None
        seen = set()
        for e in iter_events(False):
            if e.get("type") in {"LOGIN", "TRANSFER"} and e.get("device_id") == dev_id:
                cid = get_nested(e, "customer.id")
                if cid is not None and _in_window(to_dhaka(e["ts"]), curr_ts, 60):
                    seen.add(_typed_key(cid))
        return len(seen)

    if name == "f.devices_60m":
        if cust_id is None:
            return None
        seen = set()
        for e in iter_events(False):
            if e.get("type") == "LOGIN" and get_nested(e, "customer.id") == cust_id and e.get("device_id") is not None:
                if _in_window(to_dhaka(e["ts"]), curr_ts, 60):
                    seen.add(_typed_key(e["device_id"]))
        return len(seen)

    if name == "f.bills_20m":
        if acc_id is None:
            return None
        return sum(
            1
            for e in history
            if e.get("type") == "BILL_PAY" and e.get("account_id") == acc_id and _in_window(to_dhaka(e["ts"]), curr_ts, 20)
        )

    card_count_windows = {
        "f.card_cnt_5m": 5,
        "f.card_count_10m": 10,
        "f.card_txn_15m": 15,
        "f.card_30m": 30,
    }
    if name in card_count_windows:
        if card_id is None:
            return None
        w = card_count_windows[name]
        return sum(
            1
            for e in history
            if e.get("type") == "CARD_TXN" and e.get("card_id") == card_id and _in_window(to_dhaka(e["ts"]), curr_ts, w)
        )

    if name == "f.small_card_10m":
        if card_id is None:
            return None
        return sum(
            1
            for e in history
            if e.get("type") == "CARD_TXN"
            and e.get("card_id") == card_id
            and type(e.get("amount")) is int
            and e["amount"] <= 100
            and _in_window(to_dhaka(e["ts"]), curr_ts, 10)
        )

    if name == "f.cash_count_60m":
        if cust_id is None:
            return None
        return sum(
            1
            for e in history
            if e.get("type") == "MFS_CASHOUT"
            and get_nested(e, "customer.id") == cust_id
            and _in_window(to_dhaka(e["ts"]), curr_ts, 60)
        )

    if name == "f.cashouts_10m":
        if acc_id is None:
            return None
        return sum(
            1
            for e in history
            if e.get("type") == "MFS_CASHOUT" and e.get("account_id") == acc_id and _in_window(to_dhaka(e["ts"]), curr_ts, 10)
        )

    if name == "f.dev_big_60m":
        if dev_id is None:
            return None
        return sum(
            1
            for e in history
            if e.get("type") in {"TRANSFER", "MFS_CASHOUT"}
            and e.get("device_id") == dev_id
            and type(e.get("amount")) is int
            and e["amount"] >= 10000
            and _in_window(to_dhaka(e["ts"]), curr_ts, 60)
        )

    if name == "f.dev_fail_30m":
        if dev_id is None:
            return None
        return sum(
            1
            for e in history
            if e.get("type") == "LOGIN"
            and e.get("device_id") == dev_id
            and e.get("success") is False
            and _in_window(to_dhaka(e["ts"]), curr_ts, 30)
        )

    failed_login_windows = {
        "f.failed_logins_20m": 20,
        "f.failed_25m": 25,
        "f.failed_logins_30m": 30,
        "f.failed_logins_45m": 45,
        "f.failed_logins_60m": 60,
    }
    if name in failed_login_windows:
        if cust_id is None:
            return None
        w = failed_login_windows[name]
        return sum(
            1
            for e in history
            if e.get("type") == "LOGIN"
            and get_nested(e, "customer.id") == cust_id
            and e.get("success") is False
            and _in_window(to_dhaka(e["ts"]), curr_ts, w)
        )

    out_count_windows = {
        "f.out_count_10m": 10,
        "f.out_count_15m": 15,
        "f.out_count_20m": 20,
        "f.out_count_25m": 25,
        "f.out_count_30m": 30,
        "f.out_cnt_60m": 60,
    }
    if name in out_count_windows:
        if acc_id is None:
            return None
        w = out_count_windows[name]
        return sum(
            1
            for e in history
            if e.get("type") in OUTGOING_TYPES and e.get("account_id") == acc_id and _in_window(to_dhaka(e["ts"]), curr_ts, w)
        )

    if name == "f.cust_amt_60m":
        if cust_id is None:
            return None
        return sum(
            e["amount"]
            for e in history
            if e.get("type") in {"TRANSFER", "LOGIN"}
            and get_nested(e, "customer.id") == cust_id
            and type(e.get("amount")) is int
            and _in_window(to_dhaka(e["ts"]), curr_ts, 60)
        )

    if name == "f.out_new_sum_90m":
        if acc_id is None:
            return None
        return sum(
            e["amount"]
            for e in history
            if e.get("type") == "TRANSFER"
            and e.get("account_id") == acc_id
            and get_nested(e, "counterparty.first_seen") is None
            and type(e.get("amount")) is int
            and _in_window(to_dhaka(e["ts"]), curr_ts, 90)
        )

    if name == "f.out_sum_30m_inc":
        if acc_id is None:
            return None
        return sum(
            e["amount"]
            for e in iter_events(True)
            if e.get("type") in OUTGOING_TYPES
            and e.get("account_id") == acc_id
            and type(e.get("amount")) is int
            and _in_window(to_dhaka(e["ts"]), curr_ts, 30)
        )

    out_sum_windows = {
        "f.out_sum_15m": 15,
        "f.out_sum_30m": 30,
        "f.out_sum_60m": 60,
        "f.out_sum_90m": 90,
    }
    if name in out_sum_windows:
        if acc_id is None:
            return None
        w = out_sum_windows[name]
        return sum(
            e["amount"]
            for e in history
            if e.get("type") in OUTGOING_TYPES
            and e.get("account_id") == acc_id
            and type(e.get("amount")) is int
            and _in_window(to_dhaka(e["ts"]), curr_ts, w)
        )

    if name == "f.card_max_120m":
        if card_id is None:
            return None
        vals = [
            e["amount"]
            for e in iter_events(True)
            if e.get("type") == "CARD_TXN"
            and e.get("card_id") == card_id
            and type(e.get("amount")) is int
            and _in_window(to_dhaka(e["ts"]), curr_ts, 120)
        ]
        return max(vals) if vals else None

    if name == "f.card_max_30m":
        if card_id is None:
            return None
        vals = [
            e["amount"]
            for e in history
            if e.get("type") == "CARD_TXN"
            and e.get("card_id") == card_id
            and type(e.get("amount")) is int
            and _in_window(to_dhaka(e["ts"]), curr_ts, 30)
        ]
        return max(vals) if vals else None

    if name == "f.cash_max_45m":
        if acc_id is None:
            return None
        vals = [
            e["amount"]
            for e in history
            if e.get("type") == "MFS_CASHOUT"
            and e.get("account_id") == acc_id
            and type(e.get("amount")) is int
            and _in_window(to_dhaka(e["ts"]), curr_ts, 45)
        ]
        return max(vals) if vals else None

    if name == "f.tr_max_60m":
        if acc_id is None:
            return None
        vals = [
            e["amount"]
            for e in history
            if e.get("type") == "TRANSFER"
            and e.get("account_id") == acc_id
            and type(e.get("amount")) is int
            and _in_window(to_dhaka(e["ts"]), curr_ts, 60)
        ]
        return max(vals) if vals else None

    if name == "f.last_memo":
        if acc_id is None:
            return None
        for e in reversed(history):
            if e.get("type") == "TRANSFER" and e.get("account_id") == acc_id:
                return e.get("memo")
        return None

    if name == "f.last_out_memo":
        if acc_id is None:
            return None
        for e in reversed(history):
            if e.get("type") in {"TRANSFER", "MFS_CASHOUT"} and e.get("account_id") == acc_id:
                return e.get("memo")
        return None

    if name == "f.last_reset_method":
        if cust_id is None:
            return None
        for e in reversed(history):
            if e.get("type") == "PASSWORD_RESET" and get_nested(e, "customer.id") == cust_id:
                return e.get("method")
        return None

    if name == "f.new_device":
        if cust_id is None:
            return None
        for e in reversed(history):
            if e.get("type") == "DEVICE_CHANGE" and get_nested(e, "customer.id") == cust_id:
                return e.get("new_device_id")
        return None

    if name == "f.mins_since_device_change":
        if cust_id is None:
            return None
        for e in reversed(history):
            if e.get("type") == "DEVICE_CHANGE" and get_nested(e, "customer.id") == cust_id:
                return int((curr_ts - to_dhaka(e["ts"])).total_seconds()) // 60
        return None

    if name == "f.mins_since_fail":
        if cust_id is None:
            return None
        for e in reversed(history):
            if e.get("type") == "LOGIN" and get_nested(e, "customer.id") == cust_id and e.get("success") is False:
                return int((curr_ts - to_dhaka(e["ts"])).total_seconds()) // 60
        return None

    if name == "f.mins_since_login":
        if cust_id is None:
            return None
        for e in reversed(history):
            if e.get("type") == "LOGIN" and get_nested(e, "customer.id") == cust_id and e.get("success") is True:
                return int((curr_ts - to_dhaka(e["ts"])).total_seconds()) // 60
        return None

    if name == "f.mins_since_out":
        if acc_id is None:
            return None
        for e in reversed(history):
            if e.get("type") in OUTGOING_TYPES and e.get("account_id") == acc_id:
                return int((curr_ts - to_dhaka(e["ts"])).total_seconds()) // 60
        return None

    if name == "f.mins_since_reset":
        if cust_id is None:
            return None
        for e in reversed(history):
            if e.get("type") == "PASSWORD_RESET" and get_nested(e, "customer.id") == cust_id:
                return int((curr_ts - to_dhaka(e["ts"])).total_seconds()) // 60
        return None

    if name == "f.mins_since_sim_swap":
        if cust_id is None:
            return None
        for e in reversed(history):
            if e.get("type") == "SIM_SWAP" and get_nested(e, "customer.id") == cust_id:
                return int((curr_ts - to_dhaka(e["ts"])).total_seconds()) // 60
        return None

    return None