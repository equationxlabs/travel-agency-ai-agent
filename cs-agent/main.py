"""cs-agent: Harbor & Pine Travel (fictional agency) customer service, multi-agent demo.

POST /api/chat -> guardrails -> router (Haiku) -> knowledge agent (RAG) | actions agent (MCP) | fixed reply
"""
import hashlib
import hmac
import os
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anthropic
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

import agents
from guardrails import (GREETING_REPLY, INJECTION_REPLY, OFF_TOPIC_REPLY, RateLimiter,
                        looks_like_injection, redact)

app = FastAPI(title="Harbor & Pine Travel assistant (demo)", docs_url=None, redoc_url=None)
limiter = RateLimiter()
PAGE = (Path(__file__).parent / "static" / "index.html").read_text()
MAX_LEN = 600
_t = os.environ.get("CS_MCP_TOKEN", "")
EVAL_TOKEN = hmac.new(_t.encode(), b"eval", "sha256").hexdigest() if _t else ""


class Turn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=4000)


class ChatIn(BaseModel):
    session_id: str = Field(default="anon", max_length=64, pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    message: str
    history: list[Turn] = Field(default_factory=list, max_length=20)


def log(event: dict):
    print(json.dumps(event), flush=True)  # Cloud Logging picks up stdout JSON


@app.get("/", response_class=HTMLResponse)
def page():
    return PAGE


def _policies_html() -> str:
    import html as h
    import re
    md = (Path(__file__).parent / "policies.md").read_text()
    out = []
    for line in md.splitlines():
        if line.startswith("# "):
            out.append(f"<h1>{h.escape(line[2:])}</h1>")
        elif line.startswith("## "):
            slug = re.sub(r"[^a-z]+", "-", line[3:].lower()).strip("-")
            out.append(f'<h2 id="{slug}">{h.escape(line[3:])}</h2>')
        elif line.startswith("- "):
            out.append(f"<li>{h.escape(line[2:])}</li>")
        elif line.strip():
            out.append(f"<p>{h.escape(line)}</p>")
    css = ("body{font:16px/1.6 Inter,system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 16px;color:#1d2421;background:#f5f0e6}"
           "h1,h2{font-family:Georgia,serif;color:#1f3d2b}a{color:#16324f}")
    return (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>Booking policies | Harbor & Pine Travel</title><style>{css}</style><p><a href='/'>&larr; Harbor &amp; Pine Travel</a></p>"
            + "\n".join(out))


@app.get("/policies", response_class=HTMLResponse)
def policies():
    return _policies_html()


@app.get("/health")
def healthz():
    return {"ok": True, "chunks": len(agents._CHUNKS)}


@app.post("/api/chat")
def chat(body: ChatIn, request: Request):
    t0 = time.time()
    # Cloud Run appends the real client address as the LAST entry; earlier entries can be faked by the caller.
    ip = (request.headers.get("x-forwarded-for") or request.client.host or "?").split(",")[-1].strip()
    trace, usage = [], []
    msg = body.message.strip()
    history = [t.model_dump() for t in body.history][-10:]
    out = {"route": "guardrail", "citations": [], "ticket_id": None, "handoff": False}

    # --- Guardrails before any model call ---
    # The eval runner proves it holds the MCP token (HMAC) so a test run isn't throttled like a visitor.
    eval_ok = hmac.compare_digest(request.headers.get("x-eval-token", ""), EVAL_TOKEN) if EVAL_TOKEN else False
    limited = None if eval_ok else limiter.check(ip)
    if limited:
        return JSONResponse({"reply": limited, "route": "rate_limit", "trace": [{"step": "guardrail", "detail": "rate limit"}]}, status_code=429)
    if not msg:
        return {"reply": "Type a question and I'll help.", "route": "guardrail", "trace": []}
    if len(msg) > MAX_LEN:
        msg = msg[:MAX_LEN]
        trace.append({"step": "guardrail", "detail": f"message cut to {MAX_LEN} chars"})

    try:
        if looks_like_injection(msg):
            intent = "injection"
            trace.append({"step": "guardrail", "detail": "injection pattern matched (regex) -> blocked before any model"})
        else:
            r, u = agents.route(msg, history)
            intent = r["intent"]
            usage.append(u)
            trace.append({"step": "router", "detail": f"{intent}: {r['reason'][:160]}", "model": agents.ROUTER_MODEL})

        if intent == "injection":
            out.update(reply=INJECTION_REPLY, route="guardrail")
        elif intent == "off_topic":
            out.update(reply=OFF_TOPIC_REPLY, route="guardrail")
        elif intent == "greeting":
            out.update(reply=GREETING_REPLY, route="guardrail")
        elif intent in ("visa_entry", "policy_question"):
            k = agents.knowledge(msg, history, trace)
            usage += k["usage"]
            out.update(reply=k["reply"], citations=k["citations"], route="knowledge", idk=k["idk"])
            if k["idk"]:
                # Story S9: don't know -> ticket for a human
                a = agents.actions(f"Customer question we couldn't answer: {msg}", "unanswered_question",
                                   history, body.session_id, trace)
                usage += a["usage"]
                out.update(reply=agents.IDK + " " + a["reply"], route="knowledge+actions",
                           ticket_id=a["ticket_id"], handoff=a["handoff"], tools=a["tools"])
        elif intent == "change_cancel":
            # Two agents: knowledge explains the policy (cited), actions opens the ticket + hand-off.
            # Both run in parallel: they don't depend on each other.
            with ThreadPoolExecutor(2) as pool:
                kf = pool.submit(agents.knowledge, f"{msg}\n(What is the agency's policy on changes, cancellations and refunds?)", history, trace)
                af = pool.submit(agents.actions, msg, intent, history, body.session_id, trace)
                k, a = kf.result(), af.result()
            usage += k["usage"] + a["usage"]
            policy = "" if k["idk"] else k["reply"] + "\n\n"
            out.update(reply=policy + a["reply"], citations=k["citations"], route="knowledge+actions",
                       ticket_id=a["ticket_id"], handoff=a["handoff"], tools=a["tools"])
        else:  # package_search, booking_status, complaint_or_human
            a = agents.actions(msg, intent, history, body.session_id, trace)
            usage += a["usage"]
            out.update(reply=a["reply"], route="actions", ticket_id=a["ticket_id"], handoff=a["handoff"], tools=a["tools"])
        out["intent"] = intent
    except anthropic.RateLimitError:
        out.update(reply="I'm a bit busy right now. Please try again in a minute.", route="error")
    except anthropic.APIStatusError as e:
        log({"event": "api_error", "status": e.status_code, "request_id": getattr(e, "request_id", None)})
        out.update(reply="Something went wrong on my side. Please try again.", route="error")
    except Exception as e:  # noqa: BLE001  keep the demo up, log the type only
        log({"event": "error", "type": type(e).__name__, "detail": redact(str(e))[:300]})
        out.update(reply="Something went wrong on my side. Please try again.", route="error")

    out["trace"] = trace
    out["usage"] = usage
    out["cost_usd"] = round(sum(u["usd"] for u in usage), 6)
    out["ms"] = int((time.time() - t0) * 1000)
    log({"event": "chat", "session": hashlib.sha256(body.session_id.encode()).hexdigest()[:12],
         "ip_hash": hashlib.sha256(ip.encode()).hexdigest()[:12], "message": redact(msg)[:300],
         "intent": out.get("intent"), "route": out["route"], "ticket": out["ticket_id"],
         "ms": out["ms"], "cost_usd": out["cost_usd"]})
    return out
