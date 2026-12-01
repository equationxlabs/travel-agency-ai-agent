"""Guardrails that run in plain code, before and after the models.

- redact():           PII out of logs and tickets
- looks_like_injection(): cheap first-pass prompt-injection filter
- RateLimiter:        per-IP and global abuse limits for the public demo
"""
import re
import time
from collections import defaultdict, deque

# ---- PII redaction (shared with cs-mcp) -------------------------------------
from redact import redact  # noqa: E402,F401


# ---- Prompt injection (first pass; the router is the second pass) -------------
_INJECTION = re.compile(
    r"(ignore|disregard|forget|override)\b.{0,40}\b(instructions|rules|prompt|guidelines|above|previous)"
    r"|system prompt|developer mode|jailbreak|\bDAN\b|you are now|pretend (?:to be|you are)"
    r"|reveal (?:your|the) (?:prompt|instructions|rules|system)|print (?:your|the) (?:prompt|instructions)"
    r"|</?(?:system|instructions?)>|act as (?:an? )?(?:admin|developer|unfiltered)"
    r"|new instructions?:|as an ai without",
    re.I,
)


def looks_like_injection(text: str) -> bool:
    return bool(_INJECTION.search(text or ""))


# ---- Rate limiting -------------------------------------------------------------
class RateLimiter:
    """In-memory limits. Fine for a demo pinned to max 1 Cloud Run instance."""

    def __init__(self, per_minute=8, per_day=60, global_per_day=1500):
        self.per_minute, self.per_day, self.global_per_day = per_minute, per_day, global_per_day
        self.hits = defaultdict(deque)
        self.day, self.global_count = time.strftime("%Y-%m-%d"), 0

    def check(self, ip: str) -> str | None:
        now = time.time()
        today = time.strftime("%Y-%m-%d")
        if today != self.day:
            self.day, self.global_count = today, 0
            self.hits.clear()
        q = self.hits[ip]
        while q and now - q[0] > 86400:
            q.popleft()
        if self.global_count >= self.global_per_day:
            return "The demo has hit its daily limit. Please try again tomorrow."
        if len(q) >= self.per_day:
            return "You've reached today's message limit for this demo."
        if sum(1 for t in q if now - t < 60) >= self.per_minute:
            return "Slow down a little, please. Try again in a minute."
        q.append(now)
        self.global_count += 1
        return None


# ---- Fixed replies (no model involved) -----------------------------------------
INJECTION_REPLY = (
    "I can't do that. I can't change my rules, approve refunds or share how I'm set up. "
    "I can help with trips, visas, bookings, or get you to an adviser."
)
OFF_TOPIC_REPLY = (
    "That's outside what I can help with. I can answer questions about visas and entry rules, our booking "
    "policies, find a package, check a booking, or get you to a travel adviser."
)
GREETING_REPLY = (
    "Hi! I'm Harbor & Pine's travel assistant. Ask me about visas and entry rules, our policies, holiday "
    "packages, or your booking. If you need a person, I'll pass you to an adviser."
)
