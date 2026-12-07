#!/usr/bin/env python3
"""Tokens and money for every model call, logged by default to usage/usage.jsonl.

One line per call:
  {t, agent, model, purpose, seconds, ok, error?, billing,
   tokens: {input, cached, cache_write, output, reasoning, total}, tokens_source,
   cost_usd, cost_source}

tokens_source  reported   the agent returned token counts
               estimated  it did not; ~4 characters per token from prompt and answer
cost_source    reported   the provider/agent returned a price (Claude via ACP, OpenRouter via pi)
               computed   reported tokens x prices.json
               estimated  estimated tokens x prices.json
               unknown    no price for this model
billing        api            pay-per-use: the cost is money spent
               subscription   covered by a plan (Claude Pro, ChatGPT): the cost is the API-equivalent price

    python3 -m prose_quorum.usage [--since 2026-11-25] [--by agent|purpose|day|model]
"""
if __package__ in (None, ""):  # run as a script (python prose_quorum/x.py): make the package importable
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import argparse
import json
import threading
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # the checkout
LOG = ROOT / "usage" / "usage.jsonl"
PRICES = ROOT / "data/prices.json"
_lock = threading.Lock()
SESSION = []   # calls made by this process (prose.py prints their total)
TAG = None     # set by a caller (experiment.py) to attribute calls; one operation at a time per process


def price_for(model, day=None):
    if not model or not PRICES.exists():
        return None
    table = json.loads(PRICES.read_text())
    periods = table.get(model)
    if not periods:
        return None
    day = (day or date.today()).isoformat()
    ok = [p for p in periods if p["from"] <= day]
    return max(ok, key=lambda p: p["from"]) if ok else None


def cost_of(tokens, model, day=None):
    """Tokens are input (incl. cached), cached, output (incl. reasoning)."""
    p = price_for(model, day)
    if not p:
        return None
    fresh = max(tokens.get("input", 0) - tokens.get("cached", 0), 0)
    return round((fresh * p["in"] + tokens.get("cached", 0) * p.get("cached", p["in"]) + tokens.get("output", 0) * p["out"]) / 1e6, 6)


def record(agent, model, purpose, seconds, billing, tokens=None, cost=None, ok=True, error=None,
           prompt_chars=0, answer_chars=0):
    """Log one call. tokens/cost as reported by the agent, or None to estimate/compute."""
    tsrc = "reported" if tokens else "estimated"
    if not tokens:
        tokens = {"input": prompt_chars // 4, "cached": 0, "output": answer_chars // 4}
    tokens = {k: int(tokens.get(k) or 0) for k in ("input", "cached", "cache_write", "output", "reasoning")}
    tokens["total"] = tokens["input"] + tokens["cache_write"] + tokens["output"]
    if cost is not None:
        csrc = "reported"
    else:
        cost = cost_of(tokens, model)
        csrc = "unknown" if cost is None else ("computed" if tsrc == "reported" else "estimated")
    if not ok and tsrc == "estimated":       # a failed call that never ran costs nothing we can see
        tokens = {k: 0 for k in tokens}
        cost, csrc = 0.0, "none"
    rec = {"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "agent": agent, "model": model,
           "purpose": purpose, "seconds": round(seconds, 1), "ok": ok, "billing": billing,
           "tokens": tokens, "tokens_source": tsrc, "cost_usd": None if cost is None else round(cost, 6), "cost_source": csrc}
    if error:
        rec["error"] = str(error)[:300]
    if TAG:
        rec["tag"] = TAG
    with _lock:
        LOG.parent.mkdir(exist_ok=True)
        with LOG.open("a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        SESSION.append(rec)
    return rec


def load(since=None):
    if not LOG.exists():
        return []
    rows = [json.loads(l) for l in LOG.read_text().splitlines() if l.strip()]
    return [r for r in rows if not since or r["t"][:10] >= since]


def summarize(rows, by="agent"):
    key = {"agent": lambda r: r["agent"], "purpose": lambda r: r["purpose"], "model": lambda r: r.get("model") or "?",
           "day": lambda r: r["t"][:10]}[by]
    out = defaultdict(lambda: {"calls": 0, "failed": 0, "tokens": 0, "spent": 0.0, "equivalent": 0.0, "estimated": 0, "unpriced": 0})
    for r in rows:
        g = out[key(r)]
        g["calls"] += 1
        g["failed"] += 0 if r["ok"] else 1
        g["tokens"] += r["tokens"]["total"]
        c = r.get("cost_usd") or 0.0
        g["spent" if r["billing"] == "api" else "equivalent"] += c
        g["estimated"] += r["cost_source"] == "estimated" or r["tokens_source"] == "estimated" and r["ok"]
        g["unpriced"] += r["cost_source"] == "unknown"
    return dict(out)


def line(recs):
    """One-line total for a set of calls (what a prose.py command cost)."""
    spent = sum(r.get("cost_usd") or 0 for r in recs if r["billing"] == "api")
    eq = sum(r.get("cost_usd") or 0 for r in recs if r["billing"] != "api")
    tok = sum(r["tokens"]["total"] for r in recs)
    est = any(r["cost_source"] in ("estimated", "unknown") for r in recs)
    return (f"{len(recs)} model call{'s' if len(recs) != 1 else ''} · {tok:,} tokens · ${spent:.4f} spent"
            + (f" + ${eq:.4f} on subscriptions (API-equivalent)" if eq else "") + (" · partly estimated" if est else ""))


def main():
    ap = argparse.ArgumentParser(description="Token and cost log of every model call")
    ap.add_argument("--since", help="YYYY-MM-DD")
    ap.add_argument("--by", default="agent", choices=["agent", "purpose", "day", "model"])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    rows = load(a.since)
    s = summarize(rows, a.by)
    if a.json:
        print(json.dumps(s, indent=1))
        return
    print(f"{a.by:28} {'calls':>6} {'failed':>6} {'tokens':>12} {'spent $':>10} {'subscr. eq $':>12}  notes")
    for k, g in sorted(s.items(), key=lambda x: -(x[1]["spent"] + x[1]["equivalent"])):
        notes = ", ".join(x for x in (f"{g['estimated']} estimated" if g["estimated"] else "", f"{g['unpriced']} unpriced" if g["unpriced"] else "") if x)
        print(f"{k[:28]:28} {g['calls']:6} {g['failed']:6} {g['tokens']:12,} {g['spent']:10.4f} {g['equivalent']:12.4f}  {notes}")
    print(f"{'total':28} {sum(g['calls'] for g in s.values()):6} {'':6} {sum(g['tokens'] for g in s.values()):12,} "
          f"{sum(g['spent'] for g in s.values()):10.4f} {sum(g['equivalent'] for g in s.values()):12.4f}")


if __name__ == "__main__":
    main()
