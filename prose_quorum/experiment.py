#!/usr/bin/env python3
"""Experiments: which combination of interventions moves AI-written text toward how a human wrote it.

Test texts are AI rewrites from the pool (data/pool/ai/<agent>/<slug>-<i>.en.md); each has the human
original it was written from (data/pool/human/<slug>.en.md), so every arm can be measured against it.

    python3 -m prose_quorum.experiment new pilot --texts 4 --seed 1          writes experiments/pilot/spec.json (8 default arms)
    python3 -m prose_quorum.experiment run pilot [--jobs 4]                  runs every (text, arm) cell; resumable
    python3 -m prose_quorum.experiment rejudge pilot --judge codex-sol      re-scores meaning with another judge; keeps earlier scores
    python3 -m prose_quorum.experiment summary pilot [--json]                arms x outcomes, median change + 90% bootstrap CI

Layout: experiments/<name>/spec.json, cells/<text>__<arm>.json, cache/ (shared steps), judgments.jsonl.
Every model call is tagged in usage/usage.jsonl with exp:<name>:<text>:<step>.

Outcomes per cell (before = the AI rewrite, after = the arm's output; human = the original):
  d_human     change in structural distance to the human original (negative = closer)       main outcome
  rarity      change in structural rarity percentile (median of passes)
  meaning     1-5 from a judge model: are the original's claims kept, nothing invented?
  length      words after / words before
  burstiness, triad, contrast, intensifier, transition: change in the wording metrics
  cost_spent, cost_equiv: money (pay-per-use) and subscription-equivalent cost of producing the arm
Scores use fresh reading passes for every version, and the text's own family (its human original and
sibling rewrites) is left out of the pool, so nothing is scored against itself.
"""
if __package__ in (None, ""):  # run as a script (python prose_quorum/x.py): make the package importable
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import argparse
import hashlib
import json
import random
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # the checkout
from prose_quorum import consensus  # noqa: E402
from prose_quorum import shape  # noqa: E402
from prose_quorum import usage as U  # noqa: E402

EXP = ROOT / "experiments"
REVIEWERS = ["claude", "pi-deepseek", "codex-sol", "codex-astra"]   # no Gemini: prepaid credits are not refilled
DEFAULT_ARMS = [
    {"id": "control", "label": "No change (re-scored)", "steps": []},
    {"id": "naive", "label": "One-shot rewrite", "steps": [{"op": "rewrite", "agent": "claude"}]},
    {"id": "single-loose", "label": "1 reviewer, loose", "steps": [{"op": "review", "agents": ["claude"], "rule": "loose"}]},
    {"id": "agreed", "label": "All reviewers, agreed", "steps": [{"op": "review", "rule": "agreed"}]},
    {"id": "strict", "label": "All reviewers, strict", "steps": [{"op": "review", "rule": "strict"}]},
    {"id": "agreed-x2", "label": "All reviewers, agreed, 2 rounds", "steps": [{"op": "review", "rule": "agreed"}, {"op": "review", "rule": "agreed"}]},
    {"id": "structure", "label": "Structural edits only", "steps": [{"op": "structure", "top": 2}]},
    {"id": "structure+agreed", "label": "Structure, then all reviewers agreed", "steps": [{"op": "structure", "top": 2}, {"op": "review", "rule": "agreed"}]},
]
REWRITE_PROMPT = ("Rewrite the page below so it reads as if a person wrote it, not an AI. Keep every claim, fact, "
                  "offer and example; do not add new ones. Keep the markdown headings and lists if they help. "
                  "Reply with the rewritten page only, no commentary.\n\n<page>\n{text}\n</page>")
JUDGE_PROMPT = ("Compare an ORIGINAL page with a REVISED version. Judge only meaning, not style.\n"
                "List claims, facts, offers or examples of the original that the revision lost, and claims the revision "
                "added that the original does not support. Then score meaning preservation: 5 = everything kept, nothing "
                "invented; 4 = a minor detail lost; 3 = a noticeable point lost or added; 2 = several; 1 = substantially "
                "different.\nReply with ONE JSON object in a ```json fence: {{\"score\": <1-5>, \"lost\": [\"...\"], \"added\": [\"...\"]}}\n\n"
                "<original>\n{a}\n</original>\n\n<revised>\n{b}\n</revised>")
METRIC_KEYS = ["burstiness_cv", "triad_per_1k", "contrast_per_1k", "intensifier_per_1k", "transition_per_1k", "dash_parenthetical_per_1k"]


# ---------- helpers
def h(s):
    return hashlib.sha1(s.encode()).hexdigest()[:16]


def pars_of(text):
    return [p.strip() for p in re.split(r"\n\s*\n", shape.strip_frontmatter(text)) if p.strip()]


def join(pars):
    return "\n\n".join(p for p in pars if p.strip()) + "\n"


def human_of(path):
    return ROOT / "data" / "pool" / "human" / f"{shape.family(path)}.en.md"


def text_id(path):
    p = Path(path)
    return f"{p.parent.name}--{p.name.split('.')[0]}"


class Cache:
    """Shared steps (a review of a text, a reading, a judgement) computed once, with the usage they cost."""
    def __init__(self, d):
        self.d = d
        d.mkdir(parents=True, exist_ok=True)

    def get(self, key, fn, tag):
        f = self.d / f"{key}.json"
        if f.exists():
            return json.loads(f.read_text())
        U.TAG, n0 = tag, len(U.SESSION)
        try:
            val = fn()
        finally:
            U.TAG = None
        rec = {"value": val, "usage": U.SESSION[n0:]}
        f.write_text(json.dumps(rec, ensure_ascii=False))
        return rec


# ---------- steps
def step_review(cache, pars, st, spec, tag):
    from prose_quorum.review import consortium, review
    agents = st.get("agents") or spec["reviewers"]
    tpl = st.get("template", spec.get("template", "de-ai"))
    used, runs = [], []
    for a in agents:   # one cached review per (text, agent, template): arms with different rules share it
        key = f"review-{h(join(pars))}-{a}-{tpl}"
        def run(a=a):
            try:
                return review(a, tpl, "experiments", "en", pars)
            except Exception as e:  # noqa: BLE001
                return {"error": str(e)[:300], "agent": a}
        rec = cache.get(key, run, f"{tag}:review:{a}")
        used += rec["usage"]
        if "error" not in rec["value"]:
            runs.append(rec["value"])
    cl = consensus.clusters(runs, pars)
    picks, left = consensus.pick(cl, pars, st.get("rule", "agreed"), st.get("min_agree", 2))
    new, done, _ = consensus.apply_picks(pars, picks)
    return new, used, {"op": "review", "rule": st.get("rule", "agreed"), "agents_ok": [r["agent"] for r in runs],
                       "applied": len(done), "left": left}


def step_rewrite(cache, pars, st, spec, tag):
    from prose_quorum.acp import ask_agent
    a = st.get("agent", "claude")
    key = f"rewrite-{h(join(pars))}-{a}"
    rec = cache.get(key, lambda: ask_agent(a, REWRITE_PROMPT.format(text=join(pars)), purpose="exp:rewrite", timeout=600), f"{tag}:rewrite:{a}")
    out = re.sub(r"^```\w*\n|\n```$", "", rec["value"].strip())
    return pars_of(out), rec["usage"], {"op": "rewrite", "agent": a}


def step_structure(cache, pars, st, spec, tag, exclude):
    ex = spec["extractor"]
    key = f"diagnose-{h(join(pars))}-{ex}"
    d = cache.get(key, lambda: shape.diagnose_text(join(pars), agent=ex, n=spec["passes"], exclude=exclude), f"{tag}:diagnose")
    used = list(d["usage"])
    flags = [f for f in d["value"]["flags"] if f["stable"] and not f["length_linked"]][:st.get("top", 2)]
    cur, notes = list(pars), []
    for f in flags:
        key = f"suggest-{h(join(cur))}-{f['qid']}-{f['value']}"
        sg = cache.get(key, lambda: shape.suggest_structural_edit(cur, f, agent=st.get("agent", "claude")), f"{tag}:suggest")
        used += sg["usage"]
        for e in sg["value"]["edits"]:
            if 1 <= e["p"] <= len(cur):
                cur[e["p"] - 1] = e["after"]
        cur = pars_of(join(cur))
        notes.append({"flag": f"{f['qid']}={f['value']}", "plan": sg["value"]["plan"], "edits": len(sg["value"]["edits"])})
    return cur, used, {"op": "structure", "flags": notes}


# ---------- measuring
def measure(text):
    import tempfile
    from prose_quorum.metrics import analyse
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "page.en.md"
        f.write_text(text)
        return analyse(f)["doc"]


def struct_vector(cache, text, spec, exclude, start, tag):
    """Mean z-scored feature vector of the text over `passes` readings, plus its rarity."""
    import numpy as np
    ex, n = spec["extractor"], spec["passes"]
    key = f"read-{h(text)}-{ex}-{start}-{n}"
    rec = cache.get(key, lambda: shape.page_answers(text, ex, n, start=start), f"{tag}:read")
    qs = shape.questions()
    docs, _ = shape.load_pool(ROOT / "data/pool", ex, exclude)
    X, _, _ = shape.encode([d[2] for d in docs], qs)
    XT, _, _ = shape.encode(rec["value"], qs)
    Z, mu, sd = shape.zscore(X)
    _, tp, _ = shape.rarity_scores(X, XT, min(15, len(docs) - 1))
    return ((XT - mu) / sd).mean(0), float(np.median(tp)), [round(float(t), 1) for t in tp], rec["usage"]


def judge(cache, a, b, spec, tag, agent=None):
    from prose_quorum.acp import ask_agent
    j = agent or spec["judge"]
    key = f"judge-{h(a)}-{h(b)}-{j}"
    def run():
        return shape.parse_json_obj(ask_agent(j, JUDGE_PROMPT.format(a=a, b=b), purpose="exp:judge", timeout=600))
    rec = cache.get(key, run, f"{tag}:judge")
    v = rec["value"]
    return {"score": int(v.get("score", 0)), "lost": v.get("lost", [])[:8], "added": v.get("added", [])[:8]}, rec["usage"]


# ---------- running
def run_text(name, path):
    import numpy as np
    spec = json.loads((EXP / name / "spec.json").read_text())
    cache, tid = Cache(EXP / name / "cache"), text_id(path)
    exclude = {shape.family(path)}
    original = join(pars_of(Path(path).read_text()))
    human = join(pars_of(human_of(path).read_text()))
    tag = f"exp:{name}:{tid}"
    hv, _, _, hu = struct_vector(cache, human, spec, exclude, 0, tag + ":human")
    bv, br, bp, bu = struct_vector(cache, original, spec, exclude, 0, tag + ":before")
    bm = measure(original)
    nf = len(hv)
    d_before = float(np.linalg.norm(bv - hv) / np.sqrt(nf))
    for arm in spec["arms"]:
        out = EXP / name / "cells" / f"{tid}__{arm['id']}.json"
        if out.exists():
            continue
        t0, pars, used, log = time.time(), pars_of(original), [], []
        try:
            for i, st in enumerate(arm["steps"]):
                stag = f"{tag}:{arm['id']}:{i}"
                fn = {"review": step_review, "rewrite": step_rewrite}.get(st["op"])
                pars, u, note = fn(cache, pars, st, spec, stag) if fn else step_structure(cache, pars, st, spec, stag, exclude)
                used += u
                log.append(note)
            after = join(pars)
            av, ar, ap, au = struct_vector(cache, after, spec, exclude, spec["passes"], f"{tag}:{arm['id']}:after")  # fresh passes
            am = measure(after)
            jerr = None
            try:   # a failed judge leaves the meaning score empty; distance, rarity and metrics still count
                jm, ju = judge(cache, original, after, spec, f"{tag}:{arm['id']}") if arm["steps"] else ({"score": 5, "lost": [], "added": []}, [])
            except Exception as e:  # noqa: BLE001
                jm, ju, jerr = {"score": None, "lost": [], "added": []}, [], str(e)[:200]
            d_after = float(np.linalg.norm(av - hv) / np.sqrt(nf))
            cell = {"text": tid, "arm": arm["id"], "ok": True, "seconds": round(time.time() - t0),
                    "after": after, "steps": log,
                    "d_human_before": round(d_before, 4), "d_human_after": round(d_after, 4), "d_human": round(d_after - d_before, 4),
                    "rarity_before": round(br, 1), "rarity_after": round(ar, 1), "rarity": round(ar - br, 1),
                    "rarity_passes": {"before": bp, "after": ap},
                    "meaning": jm["score"], "lost": jm["lost"], "added": jm["added"], "judge": spec["judge"],
                    "meanings": {spec["judge"]: jm["score"]} if jm["score"] is not None else {},
                    "length": round(am["words"] / max(bm["words"], 1), 3),
                    **{k: round(am[k] - bm[k], 3) for k in METRIC_KEYS},
                    "cost_spent": round(sum(r.get("cost_usd") or 0 for r in used if r["billing"] == "api"), 5),
                    "cost_equiv": round(sum(r.get("cost_usd") or 0 for r in used if r["billing"] != "api"), 5),
                    "cost_judge": round(sum(r.get("cost_usd") or 0 for r in ju), 5),
                    "tokens": sum(r["tokens"]["total"] for r in used), **({"judge_error": jerr} if jerr else {})}
        except Exception as e:  # noqa: BLE001 - one broken arm must not stop the text
            cell = {"text": tid, "arm": arm["id"], "ok": False, "error": str(e)[:400], "steps": log}
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(cell, ensure_ascii=False, indent=1))
        print(f"{tid} {arm['id']}: {'ok' if cell['ok'] else 'FAILED ' + cell['error'][:120]}", flush=True)


def cmd_new(a):
    d = EXP / a.name
    if (d / "spec.json").exists() and not a.force:
        sys.exit(f"{d}/spec.json exists (use --force)")
    rng = random.Random(a.seed)
    fams = sorted({shape.family(f) for f in (ROOT / "data/pool/human").glob("*.en.md")})
    rng.shuffle(fams)
    texts = []
    for i, fam in enumerate(fams):
        src = ["claude", "gemini-argon"][i % 2]
        f = ROOT / "data/pool/ai" / src / f"{fam}-1.en.md"
        if f.exists() and len(pars_of(f.read_text())) >= 3:
            texts.append(str(f.relative_to(ROOT)))
        if len(texts) == a.texts:
            break
    spec = {"name": a.name, "created": time.strftime("%Y-%m-%d"), "texts": texts, "reviewers": REVIEWERS,
            "template": "de-ai", "extractor": a.extractor, "passes": 3, "judge": a.judge, "arms": DEFAULT_ARMS}
    d.mkdir(parents=True, exist_ok=True)
    (d / "spec.json").write_text(json.dumps(spec, indent=1, ensure_ascii=False))
    print(f"wrote {d / 'spec.json'}: {len(texts)} texts x {len(DEFAULT_ARMS)} arms")


def cmd_run(a):
    spec = json.loads((EXP / a.name / "spec.json").read_text())
    if a.text:
        return run_text(a.name, ROOT / a.text)
    procs = []
    for t in spec["texts"]:   # one process per text: parallel, and each process's usage tag is its own
        while len([p for p in procs if p.poll() is None]) >= a.jobs:
            time.sleep(2)
        procs.append(subprocess.Popen([sys.executable, __file__, "run", a.name, "--text", t]))
    for p in procs:
        p.wait()
    print(f"done: {len(list((EXP / a.name / 'cells').glob('*.json')))} cells")


def cmd_rejudge(a):
    """Score meaning for every finished cell with another judge. The new judge becomes the cell's `meaning`;
    earlier judges' scores stay in `meanings`, so the two can be compared. Judgements are cached per judge."""
    d = EXP / a.name
    spec = json.loads((d / "spec.json").read_text())
    cache = Cache(d / "cache")
    for f in sorted((d / "cells").glob("*.json")):
        c = json.loads(f.read_text())
        if not c.get("ok"):
            print(f"{f.stem}: skipped (failed cell)")
            continue
        ms = c.get("meanings") or ({c.get("judge") or a.previous: c["meaning"]} if c.get("meaning") is not None and not c.get("judge_error") else {})
        if not c["steps"]:   # control: the text is unchanged, nothing to judge
            ms[a.judge] = 5
            c.update(meaning=5, judge=a.judge, meanings=ms)
        else:
            src = next(t for t in spec["texts"] if text_id(ROOT / t) == c["text"])
            original = join(pars_of((ROOT / src).read_text()))
            try:
                jm, ju = judge(cache, original, c["after"], spec, f"exp:{a.name}:{c['text']}:{c['arm']}:rejudge", agent=a.judge)
            except Exception as e:  # noqa: BLE001
                print(f"{f.stem}: judge failed: {str(e)[:120]}")
                continue
            ms[a.judge] = jm["score"]
            c.update(meaning=jm["score"], lost=jm["lost"], added=jm["added"], judge=a.judge, meanings=ms,
                     cost_judge=round(sum(r.get("cost_usd") or 0 for r in ju), 5))
            c.pop("judge_error", None)
        f.write_text(json.dumps(c, ensure_ascii=False, indent=1))
        print(f"{f.stem}: {ms}", flush=True)
    if spec.get("judge") != a.judge:
        spec.setdefault("judges_before", []).append(spec["judge"])
        spec["judge"] = a.judge
        (d / "spec.json").write_text(json.dumps(spec, indent=1, ensure_ascii=False))


# ---------- summary
OUTCOMES = [("d_human", "Distance to human original", "down"), ("rarity", "Structural rarity", "up"),
            ("meaning", "Meaning kept (1-5)", None), ("length", "Length ratio", None),
            ("burstiness_cv", "Rhythm variation", "up"), ("triad_per_1k", "Three-item lists /1k", "down"),
            ("intensifier_per_1k", "Intensifiers /1k", "down"), ("transition_per_1k", "Connectors /1k", "down"),
            ("cost_spent", "Spent $", None), ("cost_equiv", "Subscription eq. $", None)]


PAIRED = {"d_human", "rarity", "burstiness_cv", "triad_per_1k", "intensifier_per_1k", "transition_per_1k"}


def boot_ci(xs, n=2000, seed=0):
    if len(xs) < 2:
        return (xs[0], xs[0]) if xs else (None, None)
    rng = random.Random(seed)
    meds = sorted(statistics.median(rng.choices(xs, k=len(xs))) for _ in range(n))
    return meds[int(0.05 * n)], meds[int(0.95 * n)]


def judgments(name):
    f = EXP / name / "judgments.jsonl"
    return [json.loads(l) for l in f.read_text().splitlines() if l.strip()] if f.exists() else []


def summary(name):
    spec = json.loads((EXP / name / "spec.json").read_text())
    cells = [json.loads(f.read_text()) for f in sorted((EXP / name / "cells").glob("*.json"))] if (EXP / name / "cells").exists() else []
    ok = [c for c in cells if c.get("ok")]
    wins = {}
    for j in judgments(name):
        for side in ("a", "b"):
            w = wins.setdefault(j[side], [0, 0])
            w[1] += 1
            w[0] += 1 if j["winner"] == side else 0.5 if j["winner"] == "tie" else 0
    ctl = {c["text"]: c for c in ok if c["arm"] == "control"}
    rows = []
    for arm in spec["arms"]:
        cs = [c for c in ok if c["arm"] == arm["id"]]
        r = {"arm": arm["id"], "label": arm["label"], "n": len(cs), "failed": sum(1 for c in cells if c["arm"] == arm["id"] and not c.get("ok"))}
        for k, _, better in OUTCOMES:
            xs = [c[k] for c in cs if c.get(k) is not None]
            if not xs:
                continue
            lo, hi = boot_ci(xs)
            # significance: paired difference from the control arm on the same text (re-scoring drifts too)
            paired = [c[k] - ctl[c["text"]][k] for c in cs if c["text"] in ctl and ctl[c["text"]].get(k) is not None] \
                if k in PAIRED and arm["id"] != "control" else []
            plo, phi = boot_ci(paired) if len(paired) >= 2 else (None, None)
            sig = None if better is None or plo is None else ("good" if (plo > 0 if better == "up" else phi < 0)
                                                                 else "bad" if (phi < 0 if better == "up" else plo > 0) else None)
            r[k] = {"median": round(statistics.median(xs), 4), "lo": round(lo, 4), "hi": round(hi, 4),
                    "sum": round(sum(xs), 4) if k.startswith("cost") else None, "sig": sig, "values": xs,
                    "vs_control": {"median": round(statistics.median(paired), 4), "lo": round(plo, 4), "hi": round(phi, 4)} if plo is not None else None}
        w = wins.get(arm["id"])
        r["win_rate"] = {"rate": round(w[0] / w[1], 3), "n": w[1]} if w else None
        rows.append(r)
    hw = wins.get("human")
    return {"name": name, "spec": spec, "rows": rows, "outcomes": [{"key": k, "label": l, "better": b} for k, l, b in OUTCOMES],
            "human_win_rate": {"rate": round(hw[0] / hw[1], 3), "n": hw[1]} if hw else None,
            "cells": len(cells), "expected": len(spec["texts"]) * len(spec["arms"])}


def cmd_summary(a):
    s = summary(a.name)
    if a.json:
        print(json.dumps(s, indent=1, ensure_ascii=False))
        return
    print(f"{a.name}: {s['cells']}/{s['expected']} cells")
    keys = ["d_human", "rarity", "meaning", "length", "burstiness_cv", "cost_spent", "cost_equiv"]
    print(f"{'arm':22} {'n':>2} " + " ".join(f"{k[:14]:>20}" for k in keys) + "   human picks")
    for r in s["rows"]:
        cells = []
        for k in keys:
            v = r.get(k)
            cells.append(f"{'':>20}" if not v else f"{v['median']:>8.3g} [{v['lo']:.3g},{v['hi']:.3g}]{'*' if v['sig'] else ' '}".rjust(20))
        wr = r["win_rate"]
        print(f"{r['arm']:22} {r['n']:>2} " + " ".join(cells) + (f"   {wr['rate']:.0%} of {wr['n']}" if wr else ""))
    print("median [90% bootstrap CI]; * = the paired difference from the control arm (same text, re-scored unchanged)")
    print("excludes zero. d_human < 0 = closer to the human original. Costs are the intervention only; judging is separate.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    n = sp.add_parser("new"); n.add_argument("name"); n.add_argument("--texts", type=int, default=4); n.add_argument("--seed", type=int, default=1)
    n.add_argument("--extractor", default="pi-deepseek-flash"); n.add_argument("--judge", default="pi-deepseek-flash"); n.add_argument("--force", action="store_true")
    n.set_defaults(f=cmd_new)
    r = sp.add_parser("run"); r.add_argument("name"); r.add_argument("--jobs", type=int, default=4); r.add_argument("--text"); r.set_defaults(f=cmd_run)
    j = sp.add_parser("rejudge", help="re-score meaning of every finished cell with another judge")
    j.add_argument("name"); j.add_argument("--judge", required=True); j.add_argument("--previous", default="gemini-neon",
                   help="judge of cells written before cells recorded their judge"); j.set_defaults(f=cmd_rejudge)
    s = sp.add_parser("summary"); s.add_argument("name"); s.add_argument("--json", action="store_true"); s.set_defaults(f=cmd_summary)
    a = ap.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
