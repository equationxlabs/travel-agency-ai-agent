"""Build the RAG index for the Harbor & Pine Travel knowledge agent.

Sources
  kb/policies.md        the (fictional) agency's own policies, one chunk per section
  kb/visa_chunks.json   entry requirements written from official government pages,
                        each chunk with its source URL and checked date

Embeddings: Gemini gemini-embedding-001, 768 dims, RETRIEVAL_DOCUMENT (queries use RETRIEVAL_QUERY).
Output: cs-agent/index.json (text + metadata + normalised vectors), shipped inside the container.

Run: python kb/build_index.py
The Gemini key comes from the environment or the repo's .env file and is never printed.
"""
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "cs-agent" / "index.json"
POLICY_URL = "/policies"  # served by cs-agent so citations link somewhere real


def gemini_key():
    if os.environ.get("GEMINI_API_KEY"):
        return os.environ["GEMINI_API_KEY"]
    for env in (ROOT / ".env",):
        if env.exists():
            for line in env.read_text().splitlines():
                m = re.match(r"^(?:export )?GEMINI_API_KEY=(.*)$", line.strip())
                if m:
                    return m.group(1).strip().strip("'\"")
    sys.exit("no GEMINI_API_KEY")


def policy_chunks():
    md = (ROOT / "kb" / "policies.md").read_text()
    out = []
    for sec in re.split(r"^## ", md, flags=re.M)[1:]:
        head, _, body = sec.partition("\n")
        out.append({"id": f"policy-{len(out)}", "kind": "policy", "source": "Harbor & Pine Travel policies (fictional demo)",
                    "section": head.strip(), "url": POLICY_URL + "#" + re.sub(r"[^a-z]+", "-", head.lower()).strip("-"),
                    "checked": "", "text": body.strip()})
    return out


def visa_chunks():
    p = ROOT / "kb" / "visa_chunks.json"
    if not p.exists():
        print("WARNING: kb/visa_chunks.json missing; index has policies only")
        return []
    out = []
    for c in json.loads(p.read_text()):
        out.append({"id": c["id"], "kind": "entry_rules", "source": c["source_title"],
                    "section": f"{c['country']}: {c['topic']}", "url": c["source_url"],
                    "checked": c.get("checked", ""), "text": c["text"]})
    return out


def embed(texts, key):
    vecs = []
    for i in range(0, len(texts), 50):
        body = {"requests": [{"model": "models/gemini-embedding-001", "content": {"parts": [{"text": t}]},
                              "taskType": "RETRIEVAL_DOCUMENT", "outputDimensionality": 768} for t in texts[i:i + 50]]}
        req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents",
            data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "x-goog-api-key": key})
        vecs += [e["values"] for e in json.load(urllib.request.urlopen(req, timeout=60))["embeddings"]]
        time.sleep(0.5)
    return vecs


def norm(v):
    s = sum(x * x for x in v) ** 0.5
    return [round(x / s, 6) for x in v]


if __name__ == "__main__":
    chunks = policy_chunks() + visa_chunks()
    vecs = embed([f"{c['source']} | {c['section']}\n{c['text']}" for c in chunks], gemini_key())
    for c, v in zip(chunks, vecs):
        c["vec"] = norm(v)
    OUT.write_text(json.dumps({"model": "gemini-embedding-001", "dims": 768, "chunks": chunks}))
    print(f"{len(chunks)} chunks -> {OUT.relative_to(ROOT)}")
    for c in chunks:
        print(f"  {c['id']:<18} {c['section'][:50]:<50} {len(c['text'])} chars")
