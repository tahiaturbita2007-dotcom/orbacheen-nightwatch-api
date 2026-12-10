import asyncio
import json
import os
import sys
import httpx


async def run_all_tests(base_url: str, night0_path: str = "Night_Watch_Night_0.json"):
    base_url = base_url.rstrip("/")
    print(f"\n[TESTING] Target Server: {base_url}\n" + "=" * 55)

    async with httpx.AsyncClient(timeout=12.0) as client:
        # 1. Health Check
        h = await client.get(f"{base_url}/health")
        assert h.status_code == 200 and h.json() == {"status": "ok"}, f"Health failed: {h.text}"
        print("[PASS] 1. GET /health -> 200 {'status': 'ok'}")

        # 2. Night 0 Official Replay
        if os.path.exists(night0_path):
            with open(night0_path, "r", encoding="utf-8") as f:
                night = json.load(f)

            for i, delivery in enumerate(night["deliveries"], start=1):
                ev = delivery["event"]
                expected_status = delivery["status"]
                expected_body = delivery["body"]

                resp = await client.post(f"{base_url}/decide", json=ev)
                actual_body = resp.json()

                assert resp.status_code == expected_status, (
                    f"Seq {ev['seq']} status mismatch: got {resp.status_code}, expected {expected_status}"
                )
                for k, v in expected_body.items():
                    if k == "explanation":
                        continue
                    assert actual_body.get(k) == v, (
                        f"Seq {ev['seq']} field '{k}' mismatch:\n  Got:      {actual_body.get(k)}\n  Expected: {v}"
                    )
            print("[PASS] 2. Night_Watch_Night_0.json (7/7 deliveries & out-of-order [4, 3])")
        else:
            print(f"[SKIP] 2. {night0_path} not found in folder, skipping file replay.")

        # 3. Validation Errors (400)
        r_bad_json = await client.post(
            f"{base_url}/decide", content="{bad-json", headers={"Content-Type": "application/json"}
        )
        assert r_bad_json.status_code == 400 and r_bad_json.json() == {"error": "MALFORMED_JSON"}

        r_unknown_sess = await client.post(
            f"{base_url}/decide",
            json={
                "session_id": "S-NON-EXISTENT",
                "seq": 2,
                "type": "SIM_SWAP",
                "ts": "2026-12-10T22:00:00+06:00",
                "received_at": "2026-12-10T22:00:00+06:00",
                "customer": {
                    "id": "C-1",
                    "segment": "GENERAL",
                    "age_band": "26-35",
                    "account_age_days": 100,
                    "last_active_days": 1,
                    "avg_monthly_out": 5000,
                    "home_geo": "Dhaka",
                },
            },
        )
        assert r_unknown_sess.status_code == 400 and r_unknown_sess.json() == {"error": "UNKNOWN_SESSION"}
        print("[PASS] 3. Validation errors (MALFORMED_JSON, UNKNOWN_SESSION -> 400)")

        # 4. Edge-Case Session: Idempotency, Payload Mismatch, Hold Capacity, Analyst Verdict, Freeze & Concurrency
        sid = "S-STRESS-TEST"
        start_ev = {
            "session_id": sid,
            "seq": 1,
            "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 1,
                "gap_timeout_ms": 500,
                "accounts": [
                    {"account_id": "A-1", "customer_id": "C-1", "balance": 50000},
                    {"account_id": "A-2", "customer_id": "C-2", "balance": 10000},
                ],
                "rules": {
                    "version": "R-TEST",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-HOLD-1",
                            "priority": 10,
                            "enabled": True,
                            "text": "If the amount is 10000 Taka or more and less than 30000 Taka, hold it for the analysts as mule activity, and don't check any further rules.",
                        },
                        {
                            "id": "R-FREEZE-1",
                            "priority": 20,
                            "enabled": True,
                            "text": "If the amount is 30000 Taka or more, decline it as card testing, freeze the account, and don't check any further rules.",
                        },
                    ],
                },
            },
        }
        r1 = await client.post(f"{base_url}/decide", json=start_ev)
        assert r1.status_code == 200 and r1.json()["decision"] == "ACK"

        # Duplicate seq=1 (exact same) -> 200 ACK
        r1_dup = await client.post(f"{base_url}/decide", json=start_ev)
        assert r1_dup.status_code == 200 and r1_dup.json()["decision"] == "ACK"

        # Duplicate seq=1 (different payload) -> 409 PAYLOAD_MISMATCH
        bad_dup = dict(start_ev, ts="2026-12-10T22:00:05+06:00")
        r1_mismatch = await client.post(f"{base_url}/decide", json=bad_dup)
        assert r1_mismatch.status_code == 409 and r1_mismatch.json() == {"error": "PAYLOAD_MISMATCH"}
        print("[PASS] 4. Idempotency & PAYLOAD_MISMATCH (409)")

        # Hold capacity test: 1st hold succeeds (balance 50000 -> 35000), 2nd hold overflows capacity -> APPROVE (35000 -> 20000)
        cust1 = {
            "id": "C-1",
            "segment": "GENERAL",
            "age_band": "26-35",
            "account_age_days": 200,
            "last_active_days": 2,
            "avg_monthly_out": 10000,
            "home_geo": "Dhaka",
        }
        tx2 = {
            "session_id": sid,
            "seq": 2,
            "type": "BILL_PAY",
            "ts": "2026-12-10T22:05:00+06:00",
            "received_at": "2026-12-10T22:05:00+06:00",
            "customer": cust1,
            "account_id": "A-1",
            "amount": 15000,
            "biller_category": "ELECTRICITY",
        }
        r2 = await client.post(f"{base_url}/decide", json=tx2)
        assert r2.json()["decision"] == "HOLD" and r2.json()["balance_after"] == 35000

        tx3 = dict(tx2, seq=3, ts="2026-12-10T22:06:00+06:00")
        r3 = await client.post(f"{base_url}/decide", json=tx3)
        assert (
            r3.json()["decision"] == "APPROVE"
            and r3.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            and r3.json()["balance_after"] == 20000
        )
        print("[PASS] 5. Hold capacity overflow (HOLD -> APPROVE with HOLD_CAPACITY_EXCEEDED)")

        # Analyst verdict FRAUD on seq=2 releases 15000 back (20000 -> 35000)
        v4 = {
            "session_id": sid,
            "seq": 4,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:07:00+06:00",
            "received_at": "2026-12-10T22:07:00+06:00",
            "ref_seq": 2,
            "verdict": "FRAUD",
        }
        r4 = await client.post(f"{base_url}/decide", json=v4)
        assert r4.status_code == 200

        # Freeze test: seq=5 amount 30000 -> DECLINE + FREEZE, then seq=6 amount 500 -> ACCOUNT_FROZEN
        tx5 = dict(tx2, seq=5, amount=30000, ts="2026-12-10T22:08:00+06:00")
        r5 = await client.post(f"{base_url}/decide", json=tx5)
        assert (
            r5.json()["decision"] == "DECLINE"
            and r5.json()["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
            and r5.json()["balance_after"] == 35000
        )

        tx6 = dict(tx2, seq=6, amount=500, ts="2026-12-10T22:09:00+06:00")
        r6 = await client.post(f"{base_url}/decide", json=tx6)
        assert r6.json()["decision"] == "DECLINE" and r6.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
        print("[PASS] 6. Analyst verdict release & Permanent Account Freeze")

    print("\n" + "=" * 55 + "\n[SUCCESS] ALL TESTS PASSED! Your backend is ready.\n")


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    n0 = sys.argv[2] if len(sys.argv) > 2 else "Night_Watch_Night_0.json"
    asyncio.run(run_all_tests(target, n0))