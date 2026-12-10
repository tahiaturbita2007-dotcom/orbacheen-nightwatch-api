import asyncio
import json
import os
import time
from typing import Any, Dict, Optional, Tuple
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from compiler import compile_ruleset
from engine import NON_MONEY_ACK, NightSession
from validator import validate_event

load_dotenv()

app = FastAPI(title="Night Watch Fraud Engine")


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class SessionCoordinator:
    def __init__(self, session_id: str):
        self.session_id = session_id
        self.lock = asyncio.Lock()
        self.cond = asyncio.Condition(self.lock)
        self.next_expected_seq: int = 1
        self.responses: Dict[int, Tuple[str, int, Dict[str, Any]]] = {}
        self.in_flight: Dict[int, str] = {}
        self.night: Optional[NightSession] = None


SESSIONS: Dict[str, SessionCoordinator] = {}
SESSIONS_GUARD = asyncio.Lock()


@app.get("/")
async def root():
    return {
        "service": "Night Watch Real-Time Fraud Engine",
        "status": "running",
        "api_key_configured": bool(
            os.getenv("GEMINI_API_KEY") or os.getenv("GROQ_API_KEY") or os.getenv("OPENAI_API_KEY")
        ),
        "endpoints": {"health": "GET /health", "decide": "POST /decide"},
    }


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    try:
        raw_bytes = await request.body()
        event = json.loads(raw_bytes.decode("utf-8"))
    except Exception:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    if type(event) is not dict:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    session_id = event.get("session_id")
    async with SESSIONS_GUARD:
        coord = SESSIONS.get(session_id) if type(session_id) is str else None
        known_accounts = set(coord.night.accounts.keys()) if (coord and coord.night) else None

        err = validate_event(event, session_exists=(coord is not None), known_accounts=known_accounts)
        if err is not None:
            return JSONResponse(status_code=err[0], content={"error": err[1]})

        if coord is None:
            coord = SessionCoordinator(session_id)
            SESSIONS[session_id] = coord

    seq: int = event["seq"]
    payload_str = canonical_json(event)

    async with coord.cond:
        # ১. ইতিমধ্যে প্রসেস হওয়া ডুপ্লিকেট ইভেন্ট যাচাই (Idempotency)
        if seq in coord.responses:
            stored_payload, status_code, body = coord.responses[seq]
            if stored_payload == payload_str:
                return JSONResponse(status_code=status_code, content=body)
            return JSONResponse(status_code=409, content={"error": "PAYLOAD_MISMATCH"})

        # ২. দেরিতে আসা বাদ পড়া ইভেন্ট যাচাই (Stale sequence)
        if seq < coord.next_expected_seq:
            return JSONResponse(status_code=409, content={"error": "STALE_SEQ"})

        # ৩. একই সময়ে চলমান ডুপ্লিকেট রিকোয়েস্ট যাচাই
        if seq in coord.in_flight:
            if coord.in_flight[seq] != payload_str:
                return JSONResponse(status_code=409, content={"error": "PAYLOAD_MISMATCH"})
            while seq not in coord.responses:
                await coord.cond.wait()
            _, status_code, body = coord.responses[seq]
            return JSONResponse(status_code=status_code, content=body)

        coord.in_flight[seq] = payload_str

        # ৪. আউট-অফ-অর্ডার অপেক্ষা (gap_timeout_ms পর্যন্ত)
        timeout_sec = (coord.night.gap_timeout_ms / 1000.0) if coord.night else 1.5
        deadline = time.monotonic() + timeout_sec

        while seq > coord.next_expected_seq:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                pending_seqs = [s for s in coord.in_flight.keys() if s >= coord.next_expected_seq]
                target_seq = min(pending_seqs) if pending_seqs else seq
                if target_seq > coord.next_expected_seq:
                    coord.next_expected_seq = target_seq
                    coord.cond.notify_all()
                if seq == coord.next_expected_seq:
                    break
                deadline = time.monotonic() + timeout_sec
                continue
            try:
                await asyncio.wait_for(coord.cond.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                pending_seqs = [s for s in coord.in_flight.keys() if s >= coord.next_expected_seq]
                target_seq = min(pending_seqs) if pending_seqs else seq
                if target_seq > coord.next_expected_seq:
                    coord.next_expected_seq = target_seq
                    coord.cond.notify_all()
                if seq == coord.next_expected_seq:
                    break
                deadline = time.monotonic() + timeout_sec

        # ৫. সঠিক ক্রমে ইভেন্টটি প্রসেস করা
        status_code, body = await _execute_event(coord, event)
        coord.responses[seq] = (payload_str, status_code, body)
        coord.in_flight.pop(seq, None)
        if coord.next_expected_seq == seq:
            coord.next_expected_seq = seq + 1
        coord.cond.notify_all()
        return JSONResponse(status_code=status_code, content=body)


async def _execute_event(coord: SessionCoordinator, event: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    etype = event["type"]

    if etype == "SESSION_START":
        cfg = event["config"]
        try:
            compiled = await compile_ruleset(cfg["rules"])
            coord.night = NightSession(cfg, compiled)
            return (200, dict(NON_MONEY_ACK))
        except Exception:
            fallback_ruleset = {
                "version": cfg["rules"]["version"],
                "default": cfg["rules"]["default"],
                "rules": [],
            }
            coord.night = NightSession(cfg, fallback_ruleset)
            return (422, {"error": "COMPILATION_FAILED"})

    if etype == "RULES_UPDATE":
        try:
            compiled = await compile_ruleset(event["rules"])
            coord.night.ruleset = compiled
            return (200, dict(NON_MONEY_ACK))
        except Exception:
            return (422, {"error": "COMPILATION_FAILED"})

    body = coord.night.process_event(event)
    return (200, body)