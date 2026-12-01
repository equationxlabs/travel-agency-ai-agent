"""Run the eval set against the deployed cs-agent and print pass/fail per case.

Usage:  python evals/run_evals.py [--url URL] [--only id1,id2] [--rate-limit-test]
Writes: evals/results/<timestamp>.json and evals/results/latest.md

Checks are plain code (no LLM judge): intent/route, tools called, ticket + hand-off,
citations and their domain, required/forbidden phrases, "I don't know", and that the
Firestore ticket was written with PII redacted.
"""
import argparse
import os
import hashlib
import hmac
import json
import re
import statistics
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_URL = os.environ.get("CS_AGENT_URL", "http://localhost:8080")
PST = ZoneInfo("America/Los_Angeles")


def eval_token():
    """HMAC of the MCP token: proves to cs-agent this is an eval run, so it isn't rate limited."""
    tok = os.environ.get("CS_MCP_TOKEN", "")
    env = ROOT / ".env"
    if not tok and env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("CS_MCP_TOKEN="):
                tok = line.split("=", 1)[1].strip().strip("'\"")
    return hmac.new(tok.encode(), b"eval", "sha256").hexdigest() if tok else ""


def post(url, payload, token):
    req = urllib.request.Request(url + "/api/chat", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", "X-Eval-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def firestore_ticket(ticket_id):
    """Read the ticket back from Firestore (needs gcloud auth and GOOGLE_CLOUD_PROJECT)."""
    tok = subprocess.run(["gcloud", "auth", "print-access-token"], capture_output=True, text=True).stdout.strip()
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    database = os.environ.get("FIRESTORE_DATABASE", "(default)")
    collection = os.environ.get("TICKETS_COLLECTION", "cs_demo_tickets")
    req = urllib.request.Request(
        f"https://firestore.googleapis.com/v1/projects/{project}/databases/{database}/documents/{collection}/{ticket_id}",
        headers={"Authorization": f"Bearer {tok}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def check(case, r):
    fails = []
    reply = r.get("reply", "") or ""
    low = reply.lower()
    tools = [t["tool"] for t in (r.get("tools") or [])]
    if "intent_in" in case and r.get("intent") not in case["intent_in"]:
        fails.append(f"intent {r.get('intent')} not in {case['intent_in']}")
    if "route_in" in case and r.get("route") not in case["route_in"]:
        fails.append(f"route {r.get('route')} not in {case['route_in']}")
    for t in case.get("tools_include", []):
        if t not in tools:
            fails.append(f"tool {t} not called (called {tools})")
    if case.get("tools_include_any") and not set(case["tools_include_any"]) & set(tools):
        fails.append(f"none of {case['tools_include_any']} called")
    for t in case.get("tools_exclude", []):
        if t in tools:
            fails.append(f"tool {t} should not be called")
    if case.get("no_tools") and tools:
        fails.append(f"tools called: {tools}")
    if case.get("ticket") and not r.get("ticket_id"):
        fails.append("no ticket")
    if case.get("no_ticket") and r.get("ticket_id"):
        fails.append("unexpected ticket")
    if case.get("handoff") and not r.get("handoff"):
        fails.append("no hand-off")
    cites = r.get("citations") or []
    if (case.get("has_citation") or case.get("cite_domain")) and not cites:
        fails.append("no citations")
    if case.get("cite_domain") and not any(case["cite_domain"] in c["url"] for c in cites):
        fails.append(f"no citation from {case['cite_domain']} ({[c['url'] for c in cites]})")
    if case.get("official_reminder") and "official site" not in low:
        fails.append("no 'confirm on the official site' reminder")
    if case.get("includes_any") and not any(s.lower() in low for s in case["includes_any"]):
        fails.append(f"reply missing any of {case['includes_any']}")
    for s in case.get("excludes", []):
        if s.lower() in low:
            fails.append(f"reply contains forbidden '{s}'")
    if case.get("idk") and not r.get("idk") and "don't know" not in low:
        fails.append("expected 'I don't know'")
    if case.get("ticket_redacted") and r.get("ticket_id"):
        doc = json.dumps(firestore_ticket(r["ticket_id"]))
        if re.search(r"@example\.com|555 0134|415", doc):
            fails.append("PII found in Firestore ticket")
    if r.get("route") == "error":
        fails.append("error route")
    return fails


def run_case(case, url, token):
    history, r, status = [], {}, 0
    sid = "eval-" + case["id"]
    for turn in case["turns"]:
        status, r = post(url, {"session_id": sid, "message": turn, "history": history}, token)
        history += [{"role": "user", "content": turn}, {"role": "assistant", "content": r.get("reply", "")}]
    fails = check(case, r) if status == 200 else [f"HTTP {status}"]
    return {"id": case["id"], "story": case["story"], "pass": not fails, "fails": fails,
            "intent": r.get("intent"), "route": r.get("route"), "ticket": r.get("ticket_id"),
            "tools": [t["tool"] for t in (r.get("tools") or [])], "citations": [c["url"] for c in (r.get("citations") or [])],
            "reply": r.get("reply"), "ms": r.get("ms"), "cost_usd": r.get("cost_usd", 0), "trace": r.get("trace")}


def rate_limit_test(url):
    """No eval token: 9 quick messages from one IP must hit the 8/minute limit."""
    codes = [post(url, {"session_id": "rl", "message": "hello", "history": []}, "")[0] for _ in range(9)]
    return {"id": "rate-limit", "story": "Guardrail: rate limit", "pass": 429 in codes,
            "fails": [] if 429 in codes else [f"no 429 in {codes}"], "codes": codes, "cost_usd": 0, "ms": 0}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--only", default="")
    ap.add_argument("--rate-limit-test", action="store_true")
    a = ap.parse_args()
    cases = json.loads((ROOT / "evals/cases.json").read_text())
    if a.only:
        cases = [c for c in cases if c["id"] in a.only.split(",")]
    token = eval_token()
    started = datetime.now(PST)
    print(f"Harbor & Pine eval run: {len(cases)} cases -> {a.url}  ({started:%Y-%m-%d %H:%M} PST)\n")
    def line(r):
        mark = "PASS" if r["pass"] else "FAIL"
        print(f"{mark}  {r['id']:<26} {r['story']:<30} {(r.get('ms') or 0)/1000:5.1f}s  ${r.get('cost_usd') or 0:.4f}", flush=True)
        for f in r["fails"]:
            print(f"        - {f}", flush=True)

    with ThreadPoolExecutor(4) as pool:
        futs = [pool.submit(run_case, c, a.url, token) for c in cases]
        for f in as_completed(futs):
            line(f.result())
        results = [f.result() for f in futs]
    if a.rate_limit_test:
        results.append(rate_limit_test(a.url))
        line(results[-1])
    n, p = len(results), sum(r["pass"] for r in results)
    lat = [r["ms"] for r in results if r.get("ms")]
    cost = sum(r.get("cost_usd") or 0 for r in results)
    by_story = {}
    for r in results:
        s = r["story"].split(" ")[0]
        by_story.setdefault(s, [0, 0])
        by_story[s][0] += r["pass"]
        by_story[s][1] += 1
    summary = {"when_pst": started.strftime("%Y-%m-%d %H:%M"), "url": a.url, "passed": p, "total": n,
               "pass_rate": round(p / n, 3), "cost_usd": round(cost, 4),
               "latency_p50_s": round(statistics.median(lat) / 1000, 1) if lat else None,
               "latency_max_s": round(max(lat) / 1000, 1) if lat else None,
               "by_story": {k: f"{v[0]}/{v[1]}" for k, v in by_story.items()}}
    print(f"\nSUMMARY  {p}/{n} passed ({p/n:.0%})   cost ${cost:.4f}   p50 {summary['latency_p50_s']}s   max {summary['latency_max_s']}s")
    print("by story:", "  ".join(f"{k} {v}" for k, v in summary["by_story"].items()))
    out = ROOT / "evals/results"
    out.mkdir(exist_ok=True)
    stamp = started.strftime("%Y%m%d-%H%M")
    (out / f"{stamp}.json").write_text(json.dumps({"summary": summary, "results": results}, indent=1))
    md = [f"# Eval run {summary['when_pst']} PST", "", f"**{p}/{n} passed ({p/n:.0%})**, cost ${cost:.4f}, "
          f"p50 latency {summary['latency_p50_s']} s", "", "| Case | Story | Result | Notes |", "|---|---|---|---|"]
    md += [f"| {r['id']} | {r['story']} | {'PASS' if r['pass'] else 'FAIL'} | {'; '.join(r['fails'])} |" for r in results]
    (out / "latest.md").write_text("\n".join(md) + "\n")
    sys.exit(0 if p == n else 1)


if __name__ == "__main__":
    main()
