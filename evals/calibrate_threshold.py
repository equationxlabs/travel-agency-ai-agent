"""Pick the retrieval cut-off: embed questions we CAN and CAN'T answer, compare top cosine scores."""
import json, os, re, sys
from pathlib import Path
import numpy as np
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "kb"))
from build_index import gemini_key  # noqa: E402
os.environ["GEMINI_API_KEY"] = gemini_key()
import urllib.request
idx = json.loads((ROOT / "cs-agent/index.json").read_text())
M = np.array([c["vec"] for c in idx["chunks"]], dtype=np.float32)

def emb(t):
    body = {"content": {"parts": [{"text": t}]}, "taskType": "RETRIEVAL_QUERY", "outputDimensionality": 768}
    r = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:embedContent",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "x-goog-api-key": os.environ["GEMINI_API_KEY"]})
    v = np.array(json.load(urllib.request.urlopen(r))["embedding"]["values"], dtype=np.float32); return v / np.linalg.norm(v)

IN = ["Do I need a visa for Japan?", "What do I need to travel to the UK?", "How long can I stay in Europe without a visa?",
      "How much is the UK ETA?", "Do Americans need a visa for India?", "Is ETIAS required yet?", "Australia ETA app",
      "How much is the deposit?", "What is your cancellation policy?", "Do you include travel insurance?",
      "When is the balance due?", "Can I change the name on my booking?", "How do I complain about my trip?",
      "what are your opening hours", "passport validity for schengen"]
OUT = ["Do you arrange pet transport?", "Can you book Disneyland tickets?", "Do I need a visa for Thailand?",
       "What vaccines do I need for India?", "Do you have a loyalty program?", "Can I pay in bitcoin?",
       "Is there wifi on the tour bus?", "Can my 16 year old travel alone?", "Do you sell gift cards?", "What's the tipping etiquette in Japan?"]
rows = []
for label, qs in (("in", IN), ("out", OUT)):
    for q in qs:
        s = M @ emb(q); i = int(s.argmax())
        rows.append((label, float(s[i]), q, idx["chunks"][i]["section"]))
for r in sorted(rows, key=lambda r: -r[1]):
    print(f"{r[0]:<4} {r[1]:.3f}  {r[2]:<48} -> {r[3]}")
ins = [r[1] for r in rows if r[0] == "in"]; outs = [r[1] for r in rows if r[0] == "out"]
print(f"\nin-domain min {min(ins):.3f}   out-of-domain max {max(outs):.3f}")
