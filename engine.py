import unicodedata
from typing import Any, Dict, List, Set
from features import collect_referenced_facts, resolve_fact, to_dhaka
from validator import MONEY_IN_TYPES, MONEY_TYPES

DECISION_PRIORITY = {"APPROVE": 1, "HOLD": 2, "DECLINE": 3}

NON_MONEY_ACK = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def evaluate_condition(cond: Dict[str, Any], fact_values: Dict[str, Any]) -> bool:
    if "all" in cond:
        return all(evaluate_condition(c, fact_values) for c in cond["all"])
    if "any" in cond:
        return any(evaluate_condition(c, fact_values) for c in cond["any"])
    if "not" in cond:
        return not evaluate_condition(cond["not"], fact_values)

    fact_name = cond["fact"]
    op = cond["op"]
    fact_val = fact_values.get(fact_name)

    if op == "is_missing":
        return fact_val is None

    if fact_val is None:
        return False

    target = cond.get("value")

    if op == "eq":
        return type(fact_val) is type(target) and fact_val == target

    if op == "neq":
        if type(fact_val) is not type(target):
            return False
        return fact_val != target

    if op in {"gt", "gte", "lt", "lte"}:
        if type(fact_val) is not int or type(target) is not int:
            return False
        if op == "gt":
            return fact_val > target
        if op == "gte":
            return fact_val >= target
        if op == "lt":
            return fact_val < target
        if op == "lte":
            return fact_val <= target

    if op in {"in", "not_in"}:
        if type(target) is not list:
            return False
        matched = any(type(elem) is type(fact_val) and elem == fact_val for elem in target)
        return matched if op == "in" else not matched

    if op == "contains_any":
        if type(fact_val) is not str or type(target) is not list:
            return False
        norm_fact = _nfc_lower(fact_val)
        return any(type(elem) is str and _nfc_lower(elem) in norm_fact for elem in target)

    return False


class NightSession:
    def __init__(self, config: Dict[str, Any], compiled_ruleset: Dict[str, Any]):
        self.hold_capacity_per_hour: int = config["hold_capacity_per_hour"]
        self.gap_timeout_ms: int = config["gap_timeout_ms"]
        self.accounts: Dict[str, Dict[str, Any]] = {}
        for acc in config["accounts"]:
            self.accounts[acc["account_id"]] = {
                "account_id": acc["account_id"],
                "customer_id": acc["customer_id"],
                "balance": acc["balance"],
                "frozen": False,
            }
        self.ruleset: Dict[str, Any] = compiled_ruleset
        self.history: List[Dict[str, Any]] = []
        self.events_by_seq: Dict[int, Dict[str, Any]] = {}
        self.holds_by_seq: Dict[int, Dict[str, Any]] = {}
        self.holds_used_by_hour: Dict[str, int] = {}
        self.confirmed_fraud_payees: Set[str] = set()

    def process_event(self, event: Dict[str, Any]) -> Dict[str, Any]:
        etype = event["type"]
        seq = event["seq"]

        if etype == "ANALYST_VERDICT":
            self._apply_analyst_verdict(event)
            self._record_history(event)
            return dict(NON_MONEY_ACK)

        if etype not in MONEY_TYPES:
            self._record_history(event)
            return dict(NON_MONEY_ACK)

        acc_id = event["account_id"]
        amount = event["amount"]
        acc = self.accounts[acc_id]

        # ১. টাকা জমা হওয়া (Money coming in)
        if etype in MONEY_IN_TYPES:
            acc["balance"] += amount
            self._record_history(event)
            return {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": acc["balance"],
                "explanation": f"APPROVE {etype} credit of {amount} Taka.",
            }

        # ২. অ্যাকাউন্ট ফ্রিজ যাচাই (Frozen account)
        if acc["frozen"]:
            self._record_history(event)
            return {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": acc["balance"],
                "explanation": f"DECLINE because account {acc_id} is frozen.",
            }

        # ৩. পর্যাপ্ত ব্যালেন্স যাচাই (Insufficient funds)
        if acc["balance"] < amount:
            self._record_history(event)
            return {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": acc["balance"],
                "explanation": f"DECLINE due to insufficient funds (balance={acc['balance']}, amount={amount}).",
            }

        # ৪. রুল ইঞ্জিন (Rule engine)
        referenced = collect_referenced_facts(self.ruleset)
        all_fact_values: Dict[str, Any] = {}
        echoed_facts: Dict[str, Any] = {}

        for fname in referenced:
            val = resolve_fact(
                fname,
                event,
                self.history,
                acc["balance"],
                self.confirmed_fraud_payees,
            )
            all_fact_values[fname] = val
            if not fname.startswith("event."):
                echoed_facts[fname] = val

        enabled_rules = sorted(
            [r for r in self.ruleset["rules"] if r.get("enabled")],
            key=lambda r: (r["priority"], r["id"]),
        )

        matched_rules: List[str] = []
        matched_objs: List[Dict[str, Any]] = []

        for r in enabled_rules:
            if evaluate_condition(r["when"], all_fact_values):
                matched_rules.append(r["id"])
                matched_objs.append(r)
                if r["stop"]:
                    break

        if not matched_objs:
            decision = self.ruleset["default"]["decision"]
            reason_codes = [self.ruleset["default"]["reason"]]
        else:
            decision = max(
                (m["then"]["decision"] for m in matched_objs),
                key=lambda d: DECISION_PRIORITY[d],
            )
            non_none_reasons: List[str] = []
            for m in matched_objs:
                rsn = m["then"]["reason"]
                if rsn != "NONE" and rsn not in non_none_reasons:
                    non_none_reasons.append(rsn)
            reason_codes = non_none_reasons if non_none_reasons else ["NONE"]

        # ৫. হোল্ড ক্যাপাসিটি যাচাই (Hold capacity)
        if decision == "HOLD":
            dhaka_dt = to_dhaka(event["ts"])
            hour_bucket = dhaka_dt.strftime("%Y-%m-%dT%H")
            used = self.holds_used_by_hour.get(hour_bucket, 0)
            if used >= self.hold_capacity_per_hour:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.holds_used_by_hour[hour_bucket] = used + 1

        # ৬. অ্যাকাউন্ট ফ্রিজ প্রয়োগ (Freeze)
        actions: List[Dict[str, str]] = []
        if decision == "DECLINE" and any(
            m["then"]["decision"] == "DECLINE" and m["then"].get("freeze") is True
            for m in matched_objs
        ):
            acc["frozen"] = True
            actions = [{"type": "FREEZE", "account_id": acc_id}]

        # ৭. ব্যালেন্স আপডেট ও সংরক্ষণ (Apply and store)
        if decision == "APPROVE":
            acc["balance"] -= amount
            if etype == "TRANSFER" and event.get("rail") == "INTERNAL":
                cp_acc = event["counterparty"]["account_id"]
                if cp_acc in self.accounts:
                    self.accounts[cp_acc]["balance"] += amount
        elif decision == "HOLD":
            acc["balance"] -= amount
            self.holds_by_seq[seq] = {
                "status": "OPEN",
                "account_id": acc_id,
                "amount": amount,
                "is_internal": etype == "TRANSFER" and event.get("rail") == "INTERNAL",
                "cp_account_id": event["counterparty"]["account_id"] if etype == "TRANSFER" else None,
            }

        self._record_history(event)

        fact_str = ", ".join(
            f"{k}={'true' if v is True else 'false' if v is False else 'null' if v is None else v}"
            for k, v in echoed_facts.items()
        )
        rules_label = ", ".join(matched_rules) if matched_rules else "default"
        explanation = f"{decision} by {rules_label} ({', '.join(reason_codes)}); facts: {fact_str}."

        return {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": acc["balance"],
            "facts": echoed_facts,
            "explanation": explanation,
        }

    def _record_history(self, event: Dict[str, Any]) -> None:
        self.history.append(event)
        self.events_by_seq[event["seq"]] = event

    def _apply_analyst_verdict(self, event: Dict[str, Any]) -> None:
        ref_seq = event["ref_seq"]
        verdict = event["verdict"]

        ref_event = self.events_by_seq.get(ref_seq)
        if verdict == "FRAUD" and ref_event and ref_event.get("type") == "TRANSFER":
            cp_acc = ref_event.get("counterparty", {}).get("account_id")
            if cp_acc:
                self.confirmed_fraud_payees.add(cp_acc)

        hold = self.holds_by_seq.get(ref_seq)
        if hold and hold["status"] == "OPEN":
            hold["status"] = "RESOLVED"
            if verdict == "FRAUD":
                self.accounts[hold["account_id"]]["balance"] += hold["amount"]
            elif verdict == "LEGIT":
                if hold["is_internal"] and hold["cp_account_id"] in self.accounts:
                    self.accounts[hold["cp_account_id"]]["balance"] += hold["amount"]