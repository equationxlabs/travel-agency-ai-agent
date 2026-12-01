"""cs-mcp: Harbor & Pine Travel support tools (fictional agency), as a remote MCP server (streamable HTTP).

Tools:
  search_packages, check_availability   sample supplier inventory (fictional)
  get_booking_status                    demo bookings, needs ref + surname
  create_enquiry_ticket                 ticket in Firestore (demo data only)
  handoff_to_human                      flag a ticket for an adviser

Auth: every /mcp request needs `Authorization: Bearer <CS_MCP_TOKEN>`.

Config (env): CS_MCP_TOKEN, GOOGLE_CLOUD_PROJECT, FIRESTORE_DATABASE, TICKETS_COLLECTION.
Set TICKET_STORE=memory to keep tickets in memory (local testing, no Firestore).
"""
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from redact import redact

DATA = json.loads((Path(__file__).parent / "supplier_data.json").read_text())
COLLECTION = os.environ.get("TICKETS_COLLECTION", "cs_demo_tickets")
CATEGORIES = ["change_request", "cancellation", "refund", "complaint", "human_request", "unanswered_question", "other"]
ALIASES = {"uk": "united kingdom", "england": "united kingdom", "britain": "united kingdom", "scotland": "united kingdom",
           "london": "united kingdom", "rome": "italy", "venice": "italy", "paris": "france", "tokyo": "japan",
           "kyoto": "japan", "sydney": "australia", "melbourne": "australia", "delhi": "india", "kerala": "india",
           "europe": "italy france spain", "schengen": "italy france spain"}
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]

_db = None


class _MemDoc:
    """Tiny in-memory stand-in for a Firestore document (TICKET_STORE=memory)."""
    store: dict = {}

    def __init__(self, key):
        self.key = key

    def set(self, doc):
        self.store[self.key] = dict(doc)

    def get(self):
        return type("Snap", (), {"exists": self.key in self.store})()

    def update(self, fields):
        self.store[self.key].update(fields)


class _MemDB:
    def collection(self, _name):
        return type("Col", (), {"document": staticmethod(_MemDoc)})()


def db():
    global _db
    if _db is None:
        if os.environ.get("TICKET_STORE") == "memory":
            _db = _MemDB()
        else:
            from google.cloud import firestore
            _db = firestore.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT") or None,
                                   database=os.environ.get("FIRESTORE_DATABASE", "(default)"))
    return _db


mcp = MCPServer(
    name="harbor-pine-support",
    instructions="Support tools for Harbor & Pine Travel (fictional agency). Supplier data is SAMPLE DATA. Tickets are demo data.",
)


def _month_num(month: str) -> int | None:
    m = (month or "").strip().lower()
    if m[:4].isdigit() and len(m) >= 7:      # 2027-05
        return int(m[5:7])
    for i, name in enumerate(MONTHS):
        if m.startswith(name):
            return i + 1
    return None


@mcp.tool()
def search_packages(destination: str, month: str = "", max_price_per_person: float = 0, travellers: int = 1) -> dict:
    """Search the supplier's holiday packages (SAMPLE DATA). destination: country, city or region (e.g. 'Japan', 'Italy', 'Europe'). month: optional, e.g. 'May' or '2027-05'. max_price_per_person: optional budget in USD per person (0 = no limit). travellers: number of people needing seats. Returns matching packages with departures that have enough seats."""
    q = destination.lower().strip()
    q = ALIASES.get(q, q)
    mnum = _month_num(month)
    results = []
    for p in DATA["packages"]:
        hay = f"{p['country']} {p['name']} {p['places']}".lower()
        if not any(w in hay for w in q.split()):
            continue
        if max_price_per_person and p["price_per_person_usd"] > max_price_per_person:
            continue
        deps = [d for d in p["departures"] if d["seats_left"] >= max(travellers, 1)
                and (mnum is None or int(d["date"][5:7]) == mnum)]
        if not deps:
            continue
        results.append({k: p[k] for k in ("package_id", "name", "country", "places", "nights", "price_per_person_usd", "includes")}
                       | {"departures_with_seats": deps, "total_for_group_usd": p["price_per_person_usd"] * max(travellers, 1)})
    return {"sample_data": True, "supplier": DATA["supplier"], "results": results,
            "note": "" if results else "No package matches. Suggest other months, a higher budget or a different destination."}


@mcp.tool()
def check_availability(package_id: str, departure_date: str, travellers: int = 1) -> dict:
    """Check live seats for one package departure (SAMPLE DATA). departure_date: YYYY-MM-DD. Returns seats left, whether the group fits, and the price. Checking does not hold or book anything."""
    p = next((p for p in DATA["packages"] if p["package_id"].lower() == package_id.lower().strip()), None)
    if not p:
        return {"ok": False, "error": f"unknown package {package_id}"}
    d = next((d for d in p["departures"] if d["date"] == departure_date.strip()), None)
    if not d:
        return {"ok": False, "error": "no departure on that date", "departures": p["departures"]}
    fits = d["seats_left"] >= travellers
    return {"ok": True, "sample_data": True, "package_id": p["package_id"], "name": p["name"], "date": d["date"],
            "seats_left": d["seats_left"], "group_fits": fits, "price_per_person_usd": p["price_per_person_usd"],
            "total_usd": p["price_per_person_usd"] * travellers,
            "note": "Availability is not held. An adviser confirms and takes the 20% deposit to book."}


@mcp.tool()
def get_booking_status(booking_ref: str, last_name: str) -> dict:
    """Look up a DEMO booking. Needs BOTH the booking reference (HP-xxxxx) and the lead traveller's surname; if either is missing, ask the customer for it instead of calling. Returns status, departure date, payment status and documents."""
    ref, name = booking_ref.strip().upper(), last_name.strip().lower()
    b = next((b for b in DATA["bookings"] if b["booking_ref"] == ref and b["last_name"].lower() == name), None)
    if not b:
        return {"found": False, "message": "No booking matches that reference and surname. Check both, or ask for an adviser."}
    p = next(p for p in DATA["packages"] if p["package_id"] == b["package_id"])
    return {"found": True, "demo_booking": True, "booking_ref": b["booking_ref"], "package": p["name"],
            "departure_date": b["departure_date"], "travellers": b["travellers"], "status": b["status"],
            "deposit_paid": b["deposit_paid"], "balance_due": b["balance_due"], "balance_paid": b["balance_paid"],
            "documents": b["documents"]}


@mcp.tool()
def create_enquiry_ticket(category: str, summary: str, session_id: str = "", booking_ref: str = "") -> dict:
    """Open an enquiry ticket for a travel adviser. category: one of change_request, cancellation, refund, complaint, human_request, unanswered_question, other. summary: one neutral sentence about the request (no card, passport, email or phone details). booking_ref optional. Returns the ticket_id to give the customer."""
    if category not in CATEGORIES:
        category = "other"
    ticket_id = "HPT-" + secrets.token_hex(3).upper()
    doc = {
        "ticket_id": ticket_id, "agency": "Harbor & Pine Travel (fictional demo)",
        "category": category, "summary": redact(summary)[:500], "booking_ref": redact(booking_ref)[:20],
        "session_id": redact(session_id)[:64], "status": "open",
        "priority": "high" if category in ("complaint", "cancellation", "refund") else "normal",
        "handed_off": False, "demo": True, "created_at": datetime.now(timezone.utc).isoformat(),
    }
    db().collection(COLLECTION).document(ticket_id).set(doc)
    print(json.dumps({"event": "ticket_created", "ticket_id": ticket_id, "category": category}), flush=True)
    return {"ticket_id": ticket_id, "status": "open", "category": category}


@mcp.tool()
def handoff_to_human(ticket_id: str, reason: str) -> dict:
    """Hand an existing ticket to a human travel adviser. Call after create_enquiry_ticket. Returns when the customer can expect a reply."""
    ref = db().collection(COLLECTION).document(ticket_id.strip())
    if not ref.get().exists:
        return {"ok": False, "error": f"ticket {ticket_id} not found; create it first"}
    ref.update({"handed_off": True, "handoff_reason": redact(reason)[:300], "status": "waiting_for_adviser",
                "handed_off_at": datetime.now(timezone.utc).isoformat()})
    print(json.dumps({"event": "handoff", "ticket_id": ticket_id}), flush=True)
    return {"ok": True, "ticket_id": ticket_id, "expected_reply": "within 1 business day",
            "note": "Demo system: no real adviser is notified."}


# ---- HTTP app + bearer auth -------------------------------------------------
_app = mcp.streamable_http_app(
    stateless_http=True,
    json_response=True,
    # Cloud Run fronts us with its own hostname; bearer auth below is the real gate.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)
TOKEN = os.environ.get("CS_MCP_TOKEN", "")
_hits: dict[str, list[float]] = {}


async def app(scope, receive, send):
    if scope["type"] != "http":
        return await _app(scope, receive, send)
    path = scope.get("path", "")
    if path == "/health":
        body = json.dumps({"ok": True, "tools": 5}).encode()
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
        return await send({"type": "http.response.body", "body": body})
    headers = dict(scope.get("headers") or [])
    auth = headers.get(b"authorization", b"").decode()
    ok = bool(TOKEN) and hmac.compare_digest(auth, f"Bearer {TOKEN}")
    # simple abuse limit: 120 calls/minute per caller IP.
    # Cloud Run appends the real client address as the LAST entry; earlier entries can be faked.
    ip = headers.get(b"x-forwarded-for", b"").decode().split(",")[-1].strip() or "local"
    now = time.time()
    _hits[ip] = [t for t in _hits.get(ip, []) if now - t < 60] + [now]
    if not ok or len(_hits[ip]) > 120:
        status = 401 if not ok else 429
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
        return await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}' if status == 401 else b'{"error":"rate_limited"}'})
    return await _app(scope, receive, send)
