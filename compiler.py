import json
import os
import re
import traceback
from typing import Any, Dict, List, Optional
import httpx

COMPILED_TEXT_CACHE: Dict[str, Dict[str, Any]] = {}
WORKING_GROQ_MODEL: Optional[str] = None
WORKING_GEMINI_MODEL: Optional[str] = None
DISCOVERED_GEMINI_MODELS: List[str] = []

VALID_OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
VALID_DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
VALID_REASONS = {
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
}

SYSTEM_PROMPT = """You are the exact rule compiler for Byte City Bank's Night Watch fraud engine.
Convert each English rule text into a strict JSON object matching this exact schema:
{
  "when": <condition>,
  "then": {
    "decision": "APPROVE" | "HOLD" | "DECLINE",
    "reason": "ACCOUNT_TAKEOVER" | "MULE_ACTIVITY" | "SOCIAL_ENGINEERING_SCAM" | "CARD_TESTING" | "DORMANT_REACTIVATION" | "NONE",
    "freeze": boolean
  },
  "stop": boolean
}

Condition forms:
- {"fact": "<keyword>", "op": "<operator>", "value": <value>}
- {"all": [<condition>, ...]}
- {"any": [<condition>, ...]}
- {"not": <condition>}

Operators:
- eq, neq (same JSON type as fact; strings exact)
- gt ("more than X"), gte ("X or more", "at least X"), lt ("less than X"), lte ("X or less", "no more than X")
- in ("is one of"), not_in ("is none of") -> value is array
- contains_any ("contains any of these, ignoring case") -> value is array of strings
- is_missing ("is missing or null") -> value is null

Conventions:
- Decision: "approve" -> APPROVE, "hold" -> HOLD, "decline" -> DECLINE
- Reason: "account takeover" -> ACCOUNT_TAKEOVER, "mule activity" -> MULE_ACTIVITY, "social engineering scam" -> SOCIAL_ENGINEERING_SCAM, "card testing" -> CARD_TESTING, "dormant reactivation" -> DORMANT_REACTIVATION, "no fraud reason" -> NONE
- Freeze: "freeze the account" -> true (only on DECLINE; otherwise false)
- Stop: "don't check any further rules" -> true, "keep checking the rest" -> false
- If a rule mentions a concept not in the Keyword Table below, use a snake_case placeholder keyword (the engine treats unknown keywords as missing). Never invent extra conditions.

COMPLETE KEYWORD TABLE:
Event types (for event.type):
LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT

Event fields:
- event.type
- event.amount (whole Taka)
- event.account_id
- event.customer.id
- event.customer.segment (STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL)
- event.customer.age_band (18-25, 26-35, 36-45, 46-59, 60+)
- event.customer.account_age_days
- event.customer.last_active_days
- event.customer.avg_monthly_out
- event.customer.home_geo
- event.geo
- event.device_id
- event.rail (NPSB, BEFTN, RTGS, INTERNAL)
- event.memo
- event.counterparty.account_id
- event.counterparty.bank
- event.counterparty.name
- event.counterparty.first_seen
- event.agent_id
- event.card_id
- event.merchant.id
- event.merchant.category
- event.merchant.country
- event.entry_mode (ONLINE, POS)
- event.biller_category
- event.source
- event.source_country
- event.success
- event.old_device_id
- event.new_device_id
- event.method
- event.beneficiary.account_id
- event.beneficiary.bank
- event.beneficiary.name
- event.ref_seq
- event.verdict

Built-in facts:
- account.balance (available balance just before event)
- txn.hour (Dhaka clock hour 0-23)
- txn.geo_is_home (geo == customer.home_geo)
- txn.amount_pct_of_monthly_avg (floor(amount * 100 / max(1, avg_monthly_out)))
- counterparty.is_new (transfer to payee never paid before: first_seen is null)
- counterparty.first_seen_days (days ago in Dhaka calendar customer first paid payee)
- counterparty.confirmed_fraud (analysts confirmed payee as fraudster)
- counterparty.mins_since_beneficiary_add (full minutes since customer last added this payee as beneficiary)

Features:
- f.agents_90m: distinct agent_id among MFS_CASHOUT of same account_id in 90m (current counts)
- f.bills_20m: count of earlier BILL_PAY of same account_id in 20m
- f.card_30m: count of earlier CARD_TXN of same card_id in 30m
- f.card_cnt_5m: count of earlier CARD_TXN of same card_id in 5m
- f.card_count_10m: count of earlier CARD_TXN of same card_id in 10m
- f.card_max_120m: max event.amount among CARD_TXN of same card_id in 120m (current counts)
- f.card_max_30m: max event.amount among earlier CARD_TXN of same card_id in 30m
- f.card_txn_15m: count of earlier CARD_TXN of same card_id in 15m
- f.cash_count_60m: count of earlier MFS_CASHOUT of same customer.id in 60m
- f.cash_max_45m: max event.amount among earlier MFS_CASHOUT of same account_id in 45m
- f.cashouts_10m: count of earlier MFS_CASHOUT of same account_id in 10m
- f.cp_senders_30m: distinct account_id among TRANSFER of same counterparty.account_id in 30m (current counts)
- f.cust_amt_60m: sum of event.amount over earlier TRANSFER or LOGIN of same customer.id in 60m
- f.dev_big_60m: count of earlier TRANSFER or MFS_CASHOUT of same device_id with amount >= 10000 in 60m
- f.dev_fail_30m: count of earlier failed LOGIN of same device_id in 30m
- f.dev_people_60m: distinct customer.id among earlier LOGIN or TRANSFER of same device_id in 60m
- f.devices_60m: distinct device_id among earlier LOGIN of same customer.id in 60m
- f.failed_25m: count of earlier failed LOGIN of same customer.id in 25m
- f.failed_logins_20m, f.failed_logins_30m, f.failed_logins_45m, f.failed_logins_60m: count of earlier failed LOGIN of same customer.id in N minutes
- f.last_memo: event.memo of latest earlier TRANSFER of same account_id
- f.last_out_memo: event.memo of latest earlier TRANSFER or MFS_CASHOUT of same account_id
- f.last_reset_method: event.method of latest earlier PASSWORD_RESET of same customer.id
- f.mins_since_device_change: full minutes since latest earlier DEVICE_CHANGE of same customer.id
- f.mins_since_fail: full minutes since latest earlier failed LOGIN of same customer.id
- f.mins_since_login: full minutes since latest earlier successful LOGIN of same customer.id
- f.mins_since_out: full minutes since latest earlier TRANSFER, MFS_CASHOUT, CARD_TXN, or BILL_PAY of same account_id
- f.mins_since_reset: full minutes since latest earlier PASSWORD_RESET of same customer.id
- f.mins_since_sim_swap: full minutes since latest earlier SIM_SWAP of same customer.id
- f.new_device: event.new_device_id of latest earlier DEVICE_CHANGE of same customer.id
- f.out_cnt_60m: count of earlier outgoing payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of same account_id in 60m
- f.out_count_10m, f.out_count_15m, f.out_count_20m, f.out_count_25m, f.out_count_30m: count of earlier outgoing payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of same account_id in N minutes
- f.out_new_sum_90m: sum of event.amount over earlier TRANSFER of same account_id where counterparty.first_seen is missing/null in 90m
- f.out_sum_30m_inc: sum of event.amount over outgoing payments (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY) of same account_id in 30m (current counts)
- f.out_sum_15m, f.out_sum_30m, f.out_sum_60m, f.out_sum_90m: sum of event.amount over earlier outgoing payments of same account_id in N minutes
- f.payers_60m: distinct account_id among earlier TRANSFER of same counterparty.account_id in 60m
- f.senders_15m: distinct account_id among TRANSFER of same counterparty.account_id in 15m (current counts)
- f.senders_to_cp_60m: distinct account_id among TRANSFER of same counterparty.account_id in 60m (current counts)
- f.small_card_10m: count of earlier CARD_TXN of same card_id with amount <= 100 in 10m
- f.tr_max_60m: max event.amount among earlier TRANSFER of same account_id in 60m

Note: When a rule says "it's a transfer", "it's a card payment", "it's an MFS cash-out", or "it's a bill payment", translate that to:
{"fact": "event.type", "op": "eq", "value": "TRANSFER"} (or CARD_TXN, MFS_CASHOUT, BILL_PAY).
Do NOT add event.type if the rule already uses a transfer-only fact like counterparty.is_new and says "it's a transfer to a payee they have never paid before".

Return ONLY a JSON object mapping each rule id to its compiled object:
{"<rule_id>": {"when": ..., "then": ..., "stop": ...}}"""


def _extract_json(raw_text: str) -> Any:
    cleaned = raw_text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            return json.loads(cleaned[start : end + 1])
        raise


def _validate_condition(cond: Any, depth: int = 0) -> bool:
    if type(cond) is not dict or depth > 8:
        return False
    if "all" in cond:
        return type(cond["all"]) is list and all(_validate_condition(c, depth + 1) for c in cond["all"])
    if "any" in cond:
        return type(cond["any"]) is list and all(_validate_condition(c, depth + 1) for c in cond["any"])
    if "not" in cond:
        return _validate_condition(cond["not"], depth + 1)
    if "fact" in cond and "op" in cond:
        if type(cond["fact"]) is not str or cond["op"] not in VALID_OPS:
            return False
        if cond["op"] != "is_missing" and "value" not in cond:
            return False
        return True
    return False


def _validate_compiled_rule(compiled: Any) -> Optional[Dict[str, Any]]:
    if type(compiled) is not dict:
        return None
    if not _validate_condition(compiled.get("when")):
        return None
    then = compiled.get("then")
    if type(then) is not dict:
        return None
    decision = then.get("decision")
    reason = then.get("reason")
    freeze = bool(then.get("freeze", False))
    if decision not in VALID_DECISIONS or reason not in VALID_REASONS:
        return None
    if decision != "DECLINE":
        freeze = False
    stop = compiled.get("stop")
    if type(stop) is not bool:
        return None
    return {
        "when": compiled["when"],
        "then": {"decision": decision, "reason": reason, "freeze": freeze},
        "stop": stop,
    }


def _normalize_llm_output(parsed: Any, uncached_rules: List[Dict[str, Any]]) -> Dict[str, Any]:
    if type(parsed) is list:
        out = {}
        for item in parsed:
            if type(item) is dict and "id" in item:
                out[item["id"]] = item
        return out
    if type(parsed) is dict:
        if "rules" in parsed and type(parsed["rules"]) is list:
            out = {}
            for item in parsed["rules"]:
                if type(item) is dict and "id" in item:
                    out[item["id"]] = item
            return out
        if len(uncached_rules) == 1 and "when" in parsed and "then" in parsed:
            return {uncached_rules[0]["id"]: parsed}
        return parsed
    return {}


async def _call_groq(client: httpx.AsyncClient, groq_key: str, user_payload: str) -> Any:
    global WORKING_GROQ_MODEL
    env_model = os.getenv("GROQ_MODEL", "").strip()
    candidates = []
    for m in [WORKING_GROQ_MODEL, env_model, "openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"]:
        if m and m not in candidates:
            candidates.append(m)

    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"}
    last_err = None

    for model in candidates:
        body: Dict[str, Any] = {
            "model": model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_payload},
            ],
        }
        if "gpt-oss" in model or "qwen" in model:
            body["reasoning_effort"] = "low"

        try:
            resp = await client.post(url, headers=headers, json=body)
            if resp.status_code == 400 and "reasoning_effort" in body:
                body.pop("reasoning_effort", None)
                resp = await client.post(url, headers=headers, json=body)

            if resp.status_code != 200:
                print(f"[COMPILER] Groq {model} returned {resp.status_code}: {resp.text[:250]}")
                last_err = RuntimeError(f"Groq {model} HTTP {resp.status_code}: {resp.text[:250]}")
                if model == WORKING_GROQ_MODEL:
                    WORKING_GROQ_MODEL = None
                continue

            data = resp.json()
            raw_text = data["choices"][0]["message"]["content"]
            parsed = _extract_json(raw_text)
            WORKING_GROQ_MODEL = model
            print(f"[COMPILER] Compiled successfully using Groq: {model}")
            return parsed
        except Exception as e:
            print(f"[COMPILER] Groq {model} failed: {e}")
            last_err = e

    raise last_err or RuntimeError("All Groq attempts failed")


def _extract_version(name: str) -> float:
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", name.lower())
    return float(m.group(1)) if m else 0.0


def _rank_gemini_model(name: str) -> tuple:
    n = name.lower()
    skip_tokens = (
        "embedding", "imagen", "veo", "tts", "audio", "live",
        "robotics", "computer-use", "image", "aqa", "bison", "gecko",
        "1.0", "1.5", "2.0",
    )
    if any(tok in n for tok in skip_tokens):
        return (99, 0.0, 1, n)
    if "2.5-flash" in n and "lite" not in n:
        return (99, 0.0, 1, n)

    if "flash-lite" in n:
        tier = 0
    elif "flash" in n:
        tier = 1
    elif "pro" in n:
        tier = 2
    else:
        tier = 3

    ver = -_extract_version(n)
    dated = 1 if re.search(r"-\d{3,}", n) else 0
    return (tier, ver, dated, n)


async def _discover_gemini_models(client: httpx.AsyncClient, gemini_key: str) -> List[str]:
    global DISCOVERED_GEMINI_MODELS
    if DISCOVERED_GEMINI_MODELS:
        return list(DISCOVERED_GEMINI_MODELS)

    models: List[str] = []
    env_model = os.getenv("GEMINI_MODEL", "").strip()
    if env_model:
        models.append(env_model)

    try:
        list_url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=100"
        resp = await client.get(list_url, headers={"x-goog-api-key": gemini_key}, timeout=5.0)
        if resp.status_code == 200:
            data = resp.json()
            found = []
            for m in data.get("models", []):
                methods = m.get("supportedGenerationMethods", [])
                raw_name = m.get("name", "")
                if "generateContent" in methods and "gemini" in raw_name.lower():
                    short_name = raw_name.split("/")[-1]
                    if _rank_gemini_model(short_name)[0] < 99:
                        found.append(short_name)
            found.sort(key=_rank_gemini_model)
            print(f"[COMPILER] Discovered Gemini models: {found[:8]}")
            models.extend(found[:8])
        else:
            print(f"[COMPILER] ListModels returned {resp.status_code}: {resp.text[:200]}")
    except Exception as e:
        print(f"[COMPILER] ListModels failed: {e}")

    for fb in ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-2.5-flash-lite"]:
        if fb not in models:
            models.append(fb)

    seen = set()
    ordered = []
    for m in models:
        if m and m not in seen:
            seen.add(m)
            ordered.append(m)

    DISCOVERED_GEMINI_MODELS = ordered
    return list(ordered)


async def _call_gemini(client: httpx.AsyncClient, gemini_key: str, user_payload: str) -> Any:
    global WORKING_GEMINI_MODEL

    discovered = await _discover_gemini_models(client, gemini_key)
    ordered_models = []
    if WORKING_GEMINI_MODEL:
        ordered_models.append(WORKING_GEMINI_MODEL)
    for m in discovered:
        if m not in ordered_models:
            ordered_models.append(m)

    headers = {"x-goog-api-key": gemini_key, "Content-Type": "application/json"}
    last_err = None
    for model in ordered_models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        gen_cfg: Dict[str, Any] = {
            "temperature": 0.0,
            "responseMimeType": "application/json",
        }
        if "2.5" in model and "flash" in model:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_payload}]}],
            "generationConfig": gen_cfg,
        }
        try:
            resp = await client.post(url, headers=headers, json=body)
            if resp.status_code == 400 and "thinkingConfig" in gen_cfg:
                body["generationConfig"] = {"temperature": 0.0, "responseMimeType": "application/json"}
                resp = await client.post(url, headers=headers, json=body)

            if resp.status_code != 200:
                print(f"[COMPILER] Gemini {model} returned {resp.status_code}: {resp.text[:250]}")
                last_err = RuntimeError(f"Gemini {model} HTTP {resp.status_code}: {resp.text[:250]}")
                if model == WORKING_GEMINI_MODEL:
                    WORKING_GEMINI_MODEL = None
                continue

            data = resp.json()
            parts = data["candidates"][0]["content"]["parts"]
            raw_text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            if not raw_text.strip():
                raw_text = parts[-1]["text"]
            parsed = _extract_json(raw_text)
            WORKING_GEMINI_MODEL = model
            print(f"[COMPILER] Compiled successfully using Gemini: {model}")
            return parsed
        except Exception as e:
            print(f"[COMPILER] Gemini {model} failed: {e}")
            last_err = e

    raise last_err or RuntimeError("All Gemini attempts failed")


async def _call_llm_compile(uncached_rules: List[Dict[str, Any]]) -> Any:
    user_payload = json.dumps(
        [{"id": r["id"], "text": r["text"]} for r in uncached_rules],
        ensure_ascii=False,
    )

    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()

    async with httpx.AsyncClient(timeout=7.5) as client:
        if groq_key:
            return await _call_groq(client, groq_key, user_payload)

        if gemini_key:
            return await _call_gemini(client, gemini_key, user_payload)

        if openai_key:
            model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
            base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
            url = f"{base_url}/chat/completions"
            headers = {"Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"}
            body = {
                "model": model,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_payload},
                ],
            }
            resp = await client.post(url, headers=headers, json=body)
            if resp.status_code != 200:
                print(f"[COMPILER] OpenAI returned {resp.status_code}: {resp.text[:300]}")
            resp.raise_for_status()
            data = resp.json()
            raw_text = data["choices"][0]["message"]["content"]
            return _extract_json(raw_text)

        raise RuntimeError("No API key configured (GROQ_API_KEY, GEMINI_API_KEY, or OPENAI_API_KEY).")


async def compile_ruleset(rules_obj: Dict[str, Any]) -> Dict[str, Any]:
    try:
        compiled_rules = []
        uncached = []

        for r in rules_obj["rules"]:
            text = r["text"]
            if text not in COMPILED_TEXT_CACHE:
                uncached.append(r)

        if uncached:
            raw_result = await _call_llm_compile(uncached)
            llm_result = _normalize_llm_output(raw_result, uncached)
            for r in uncached:
                rid = r["id"]
                if rid not in llm_result:
                    raise ValueError(f"Missing rule {rid} in LLM output: {raw_result}")
                validated = _validate_compiled_rule(llm_result[rid])
                if validated is None:
                    raise ValueError(f"Invalid compiled AST for rule {rid}: {llm_result[rid]}")
                COMPILED_TEXT_CACHE[r["text"]] = validated

        for r in rules_obj["rules"]:
            cached = COMPILED_TEXT_CACHE[r["text"]]
            compiled_rules.append(
                {
                    "id": r["id"],
                    "priority": r["priority"],
                    "enabled": r["enabled"],
                    "when": cached["when"],
                    "then": cached["then"],
                    "stop": cached["stop"],
                }
            )

        return {
            "version": rules_obj["version"],
            "default": rules_obj["default"],
            "rules": compiled_rules,
        }
    except Exception as e:
        print(f"[COMPILER ERROR] {e}")
        traceback.print_exc()
        raise