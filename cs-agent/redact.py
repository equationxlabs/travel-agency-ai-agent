"""PII redaction. Used before anything is logged or written to Firestore.

Deliberately simple regexes: good enough for a demo, easy to explain in a class.
"""
import re

_PATTERNS = [
    ("EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("CARD", re.compile(r"\b(?:\d[ -]?){13,19}\b")),
    ("PHONE", re.compile(r"(?<!\w)(?!\d{4}-\d{2}-\d{2})\+?\d[\d\s().-]{7,}\d(?!\w)")),
    ("ADDRESS", re.compile(r"\b\d{1,5}\s+(?:[A-Z][a-z]+\s){1,3}(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Lane|Ln|Dr|Drive|Way|Court|Ct)\b\.?")),
    ("PASSPORT", re.compile(r"\bpassport\s*(?:no\.?|number|#)?\s*(?:is\s+)?:?\s*(?=[A-Z]*\d)[A-Z0-9]{6,9}\b", re.I)),
    ("ORDER_ID", re.compile(r"\b(?:order|invoice|receipt)\s*#?\s*[A-Z0-9-]{5,}\b", re.I)),
]


def redact(text: str) -> str:
    if not text:
        return text
    for label, pat in _PATTERNS:
        text = pat.sub(f"[{label}]", text)
    return text
