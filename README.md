# Night Watch — Byte City Bank Real-Time Fraud Decision Engine

A low-latency, stateful fraud detection and transaction decisioning API built with **FastAPI** for the **Byte City AI Hackathon**. Night Watch compiles natural-language bank fraud policies into validated JSON Abstract Syntax Trees (ASTs) via LLM, maintains per-session sliding-window behavioral features, handles out-of-order event streams, and executes a deterministic 7-step decision pipeline (`APPROVE`, `HOLD`, `DECLINE`).

- **Live API Base URL:** `https://orbacheen-nightwatch-api.onrender.com`
- **Health Check:** `GET /health` → `{"status": "ok"}`
- **Decision Endpoint:** `POST /decide`

---

## Key Capabilities

- **Natural-Language Rule Compilation & Caching (`compiler.py`):** Translates plain-English fraud policies into strict, schema-validated JSON AST rules (`when`, `then`, `stop`) using Groq (`openai/gpt-oss-120b` with fallback support for Gemini and OpenAI). Compiled rules are deduplicated and cached in memory by rule text (`COMPILED_TEXT_CACHE`) to keep decision latency well under the 8-second SLA.
- **Out-of-Order Event Buffering & Replay (`main.py`):** Tracks monotonic sequence numbers (`seq`) per session, buffering out-of-order deliveries and replaying events deterministically once missing sequence gaps arrive.
- **Idempotency & Conflict Detection (`main.py`, `validator.py`):** Returns cached decisions for duplicate `(session_id, seq)` requests with identical payloads and raises `409 PAYLOAD_MISMATCH` if a sequence number is reused with conflicting event data.
- **Sliding-Window Temporal Feature Engine (`features.py`):** Computes real-time rolling velocity, aggregation, and recency features (`f.*`, `txn.*`, `counterparty.*`) anchored to `Asia/Dhaka` time (e.g., distinct senders, card velocity bursts, device sharing, minutes since SIM swap/password reset/beneficiary addition).
- **Deterministic 7-Step Decision Pipeline (`engine.py`):** Evaluates active compiled rules in priority order, enforces permanent account freezes, manages hold queue capacity (`HOLD_CAPACITY_EXCEEDED` fallback to `APPROVE`), and processes `ANALYST_VERDICT` events to release or permanently freeze held accounts.

---

## Project Structure

| File | Responsibility |
| :--- | :--- |
| `main.py` | FastAPI server (`/health`, `/decide`), session lifecycle management, idempotency cache, and out-of-order sequence buffering. |
| `validator.py` | Request payload validation and structured HTTP error responses (`400`, `409`, `422`). |
| `compiler.py` | LLM-powered English-to-JSON-AST rule compiler, AST schema validator, and in-memory rule cache. |
| `features.py` | Stateful account/customer/device/card history tracker and sliding-window temporal feature extractor. |
| `engine.py` | Rule AST evaluator, priority execution loop, hold capacity manager, account freeze state, and analyst verdict handler. |
| `start.py` | Interactive CLI to run the local server, execute local verification tests, or test a deployed HTTPS endpoint. |
| `test_suite.py` | Automated verification suite covering Night 0 replay, out-of-order sequences, validation errors, idempotency, capacity overflow, and analyst verdicts. |
| `requirements.txt` | Python runtime dependencies (`fastapi`, `uvicorn`, `httpx`, `python-dotenv`, `pydantic`). |

---

## API Reference

### `GET /health`
Returns service readiness status.
```json
{
  "status": "ok"
}

## 👥 Team Orbacheen
- **Maksud Jahan** — AI Prompting
- **Tahiat Tarannum Urbita** — Backend Architecture, Rule Engine & State Management
