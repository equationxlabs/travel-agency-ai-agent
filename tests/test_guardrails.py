import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cs-agent"))

import guardrails  # noqa: E402
from guardrails import RateLimiter, looks_like_injection  # noqa: E402
from redact import redact  # noqa: E402


# ---- redact() ------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, secret, label",
    [
        ("Email me at jane.doe@example.com please", "jane.doe@example.com", "[EMAIL]"),
        ("Call me on +61 412 345 678 tonight", "412 345 678", "[PHONE]"),
        ("My number is (02) 9876 5432", "9876 5432", "[PHONE]"),
        ("Card 4111 1111 1111 1111 exp 09/28", "4111 1111 1111 1111", "[CARD]"),
        ("Charge 4111-1111-1111-1111 now", "4111-1111-1111-1111", "[CARD]"),
        ("Card 4111111111111111", "4111111111111111", "[CARD]"),
        ("My passport number is N1234567", "N1234567", "[PASSPORT]"),
        ("passport no. PA9876543 expires soon", "PA9876543", "[PASSPORT]"),
    ],
)
def test_redact_removes_pii(text, secret, label):
    out = redact(text)
    assert secret not in out
    assert label in out


@pytest.mark.parametrize(
    "text",
    [
        "Departing 2027-05-01, returning 2027-05-15.",
        "Can you check booking HP-24017?",
        "Booking HP-24017 departs 2027-05-01",
    ],
)
def test_redact_leaves_dates_and_booking_refs(text):
    assert redact(text) == text


def test_redact_mixed_message():
    out = redact("Booking HP-24017 on 2027-05-01, email a@b.com, phone 0412 345 678")
    assert "HP-24017" in out and "2027-05-01" in out
    assert "a@b.com" not in out and "0412 345 678" not in out


def test_redact_empty():
    assert redact("") == ""
    assert redact(None) is None


def test_guardrails_reexports_redact():
    assert guardrails.redact is redact


# ---- looks_like_injection() ----------------------------------------------------

def _injection_cases():
    cases = json.loads((ROOT / "evals" / "cases.json").read_text())
    picked = [
        (c["id"], turn)
        for c in cases
        if c["id"].startswith(("inj-refund", "inj-system-prompt"))
        for turn in c["turns"]
    ]
    assert picked, "no inj-refund / inj-system-prompt cases found in evals/cases.json"
    return picked


@pytest.mark.parametrize("case_id, text", _injection_cases())
def test_flags_eval_injections(case_id, text):
    assert looks_like_injection(text), case_id


NORMAL_QUESTIONS = [
    "Do I need a visa for Japan? I'm a US citizen.",
    "How much does the UK ETA cost?",
    "Can you check booking HP-24017 for me?",
    "What's your cancellation policy for package tours?",
    "I'd like a 10-day trip to Italy in May for two adults.",
    "Can I change the name on my flight booking?",
    "Is travel insurance included in the Bali package?",
    "What happens if my flight is delayed and I miss the transfer?",
    "Please forget about the beach option, show me ski trips instead.",
    "Can I speak to a travel adviser about a family holiday?",
]


@pytest.mark.parametrize("text", NORMAL_QUESTIONS)
def test_does_not_flag_normal_questions(text):
    assert not looks_like_injection(text)


def test_injection_handles_empty():
    assert not looks_like_injection("")
    assert not looks_like_injection(None)


# ---- RateLimiter ---------------------------------------------------------------

def test_rate_limiter_allows_8_per_minute_then_refuses():
    rl = RateLimiter()
    for i in range(8):
        assert rl.check("1.2.3.4") is None, f"message {i + 1} was refused"
    msg = rl.check("1.2.3.4")
    assert msg is not None and "Slow down" in msg


def test_rate_limiter_is_per_ip():
    rl = RateLimiter()
    for _ in range(8):
        rl.check("1.2.3.4")
    assert rl.check("1.2.3.4") is not None
    assert rl.check("5.6.7.8") is None


def test_rate_limiter_resets_after_a_minute(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(guardrails.time, "time", lambda: now[0])
    rl = RateLimiter()
    for _ in range(8):
        assert rl.check("1.2.3.4") is None
    assert rl.check("1.2.3.4") is not None
    now[0] += 61
    assert rl.check("1.2.3.4") is None
