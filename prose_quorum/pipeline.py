#!/usr/bin/env python3
"""Headless clean and evaluate: the editor's Auto mode and measurements, without a browser.

    clean(text, preset="strict")      review -> rule -> apply, step by step; returns the cleaned text
    evaluate(text, mode="quick")      measure only; nothing is rewritten

Both are what the MCP tools clean_text / evaluate_text run (mcp_server.py). They reuse the same building
blocks as the editor and experiment.py: review.consortium for the reviews, consensus.pick / apply_picks for
the rule, shape.diagnose_text / suggest_structural_edit for structural edits, metrics.analyse for the numbers.

A clean run is a document in the store (data/docs/<id>/): the reviews land in its reviews.jsonl and every
applied change is an ordinary history event (source "auto" or "structure", one batch per step), so opening
/d/<id> in the browser shows exactly what changed, and each change can be undone there.

Presets follow the pilot experiment (skills/prose-quorum/references/pilot.md): `strict` keeps meaning (4.5/5) but applies few fixes,
`structure` keeps meaning (5/5), `agreed` loses meaning (median 2/5) and is offered only on request.
"""
import json
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from prose_quorum import consensus
from prose_quorum import docstore
from prose_quorum import usage as U

ROOT = Path(__file__).resolve().parent.parent  # the checkout
def reviewers():
    """Default reviewers: the panel set on the Models page (models.panel); no Gemini unless you add it."""
    from prose_quorum import models
    return models.panel()
PRESETS = {
    "strict": [{"op": "review", "rule": "strict"}],
    "structure": [{"op": "structure", "top": 2}],
    "structure+strict": [{"op": "structure", "top": 2}, {"op": "review", "rule": "strict"}],
    "agreed": [{"op": "review", "rule": "agreed"}],
    "quick": [{"op": "review", "agents": ["claude"], "rule": "loose"}],
}
PRESET_NOTES = {
    "strict": "all reviewers, only fixes at least two models wrote identically (keeps meaning, few changes)",
    "structure": "up to two structural edits away from AI-typical page shape (English only, keeps meaning)",
    "structure+strict": "structural edits first, then the strict review",
    "agreed": "all reviewers, fixes on words at least two models flagged (more changes; lost meaning in the pilot)",
    "quick": "one reviewer (Claude), any clean fix (cheap, least checked)",
}
DEFAULT_MAX_COST = 1.00          # USD of pay-per-use spend per run; subscription-covered calls do not count
METRIC_KEYS = ["words", "sentences", "sent_len_mean", "burstiness_cv", "mtld", "triad_per_1k", "contrast_per_1k",
               "intensifier_per_1k", "transition_per_1k", "dash_parenthetical_per_1k", "bold_lead_per_1k"]
RUN_LOCK = threading.Lock()      # one run at a time: usage accounting (U.SESSION, U.TAG) is per process


class CostCap(Exception):
    pass


# ---------- small helpers
def pars_of(text):
    from prose_quorum import shape
    return [p.strip() for p in re.split(r"\n\s*\n", shape.strip_frontmatter(text)) if p.strip()]


def join(pars):
    return "\n\n".join(p for p in pars if p.strip()) + "\n"


def measure(text, lang):
    from prose_quorum.metrics import analyse
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / f"page.{lang}.md"
        f.write_text(text)
        doc = analyse(f)["doc"]
    return {k: doc[k] for k in METRIC_KEYS if k in doc}


def metric_delta(before, after):
    return {k: round(after[k] - before[k], 3) for k in before if k in after and isinstance(before[k], (int, float))}


def lint(text, lang):
    """humanizer-ru's deterministic gate; Russian only (every rule in it is Russian-specific)."""
    if lang != "ru":
        return None
    from prose_quorum.humanizer.lint import detect
    return detect(text, lang)


def cost_of(records):
    spent = sum(r.get("cost_usd") or 0 for r in records if r.get("billing") == "api")
    equiv = sum(r.get("cost_usd") or 0 for r in records if r.get("billing") != "api")
    return {"spent_usd": round(spent, 4), "subscription_equivalent_usd": round(equiv, 4), "calls": len(records)}


def check_options(agents, template, lens, rule=None):
    from prose_quorum.acp import agents as known_agents
    from prose_quorum.review import lenses, templates
    bad = [a for a in agents if a not in known_agents()]
    if bad:
        raise ValueError(f"unknown agents {bad}; configured: {', '.join(known_agents())}")
    if template not in templates():
        raise ValueError(f"unknown template {template!r}; choose from {', '.join(templates())}")
    if lens and lens not in lenses():
        raise ValueError(f"unknown lens {lens!r}; choose from {', '.join(lenses())}")
    if rule and rule not in consensus.RULES:
        raise ValueError(f"unknown rule {rule!r}; choose from {', '.join(consensus.RULES)}")


def record_event(doc_id, lang, ev, slots, events):
    """Append one history event exactly as the browser's record() does, and keep edited.<lang>.md current."""
    ev["n"] = (events[-1]["n"] if events else 0) + 1
    ev["t"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    events.append(ev)
    hf = docstore.history_path(doc_id)
    hf.parent.mkdir(parents=True, exist_ok=True)
    with hf.open("a") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    docstore.edited_path(doc_id, lang).write_text(join(slots))


def clusters_summary(cl, limit=60):
    """Review findings for an agent to read: what was flagged, by how many models, and the proposed fixes."""
    out = []
    for c in cl[:limit]:
        fixes = {}
        for it in c["items"]:
            if it.get("fix") is not None and it["cat"] != "keep":
                fixes.setdefault(consensus.norm(it["fix"]), {"fix": it["fix"], "by": []})["by"] += it["who"]
        first = c["items"][0]
        out.append({"paragraph": c["p"] + 1, "quote": c["text"], "agreement": c["level"], "flagged_by": c["flag"],
                    "keep_votes": c["keep"], "category": first.get("cat"), "why": first.get("why", "")[:300],
                    "fixes": sorted(fixes.values(), key=lambda f: -len(f["by"]))[:4]})
    return out


# ---------- steps (each works on the paragraph slots the browser uses: index p never shifts)
def step_review(doc_id, lang, slots, st, opt, events, note):
    from prose_quorum.review import consortium
    agents = st.get("agents") or opt["agents"]
    rule, need = st.get("rule", "strict"), st.get("min_agree", 2)
    if rule != "loose" and len(agents) < need:
        raise ValueError(f"rule {rule!r} needs at least {need} reviewers; got {agents}")
    note(f"reviewing with {', '.join(agents)}")
    out = consortium(list(dict.fromkeys(agents)), opt["template"], doc_id, lang, list(slots), lens_id=opt.get("lens"))
    if not out["runs"]:
        raise RuntimeError("every reviewer failed: " + "; ".join(f'{e["agent"]}: {e["error"][:120]}' for e in out["errors"]))
    cl = consensus.clusters(out["runs"], slots)
    picks, left = consensus.pick(cl, slots, rule, need)
    new, done, skipped = consensus.apply_picks(slots, picks)
    batch, first = f"auto-{int(time.time() * 1000)}", True
    for it in done:
        record_event(doc_id, lang, {"type": "edit", "source": "auto", "batch": batch, "id": it["id"], "lang": lang,
                                    "p": it["p"], "before": it["before"], "after": it["after"],
                                    **({"left": left, "rule": rule} if first else {})}, new, events)
        first = False
    changes = [{"paragraph": it["p"] + 1, "before": it["quote"], "after": it["fix"], "category": it.get("cat"),
                "why": it.get("why", "")[:300], "agreed_by": it["who"], "votes": it.get("votes")} for it in done]
    return new, {"op": "review", "rule": rule, "reviewers_ok": [r["agent"] for r in out["runs"]],
                 "reviewers_failed": out["errors"], "applied": len(done), "left_for_author": left,
                 "changes": changes, "open_findings": clusters_summary([c for c in cl if not any(
                     d["p"] == c["p"] and c["start"] <= d.get("start", -1) < c["end"] for d in done)])}


def step_structure(doc_id, lang, slots, st, opt, events, note):
    from prose_quorum import shape
    if lang != "en":
        return slots, {"op": "structure", "skipped": "structural edits are English only (the pool is English)"}
    note("reading the page's structure")
    d = shape.diagnose_text(join(slots))
    flags = [f for f in d["flags"] if f["stable"] and not f["length_linked"]][:st.get("top", 2)]
    cur, notes, batch = list(slots), [], f"structure-{int(time.time() * 1000)}"
    for k, f in enumerate(flags):
        note(f"drafting a structural edit: {f['question'][:60]}")
        live = [i for i, t in enumerate(cur) if t.strip()]       # suggest numbers the non-empty slots from 1
        sg = shape.suggest_structural_edit([cur[i] for i in live], f, agent=st.get("agent", "claude"))
        for e in sg["edits"]:
            p = live[e["p"] - 1]
            if cur[p] == e["after"]:
                continue
            before, cur[p] = cur[p], e["after"]
            record_event(doc_id, lang, {"type": "edit", "source": "structure", "batch": batch, "id": f"structure-{k}",
                                        "lang": lang, "p": p, "before": before, "after": e["after"]}, cur, events)
        notes.append({"flag": f["question"], "page_answers": f["value"], "ai_share": f["ai"], "human_share": f["human"],
                      "plan": sg["plan"], "edits": len(sg["edits"]), "needs_author": sg["needs"]})
    return cur, {"op": "structure", "flags_found": len(d["flags"]), "edits": notes}


# ---------- public entry points
def resolve_steps(preset, steps, rounds):
    if steps:
        out = steps
    else:
        if preset not in PRESETS:
            raise ValueError(f"unknown preset {preset!r}; choose from {', '.join(PRESETS)}")
        out = PRESETS[preset]
    out = [dict(s) for s in out]
    for s in out:
        if s.get("op") not in ("review", "structure"):
            raise ValueError(f"unknown step op {s.get('op')!r}; use review or structure")
    reviews = [s for s in out if s["op"] == "review"]
    if rounds > 1 and reviews:
        out += [dict(reviews[-1]) for _ in range(rounds - 1)]
    return out


def clean(text, preset="strict", steps=None, agents=None, template="de-ai", lens=None, lang=None, rounds=1,
          max_cost_usd=DEFAULT_MAX_COST, score_shape=False, judge=None, title=None, progress=None):
    """Run the steps on `text` in a new store document and return the cleaned text with every change."""
    note = progress or (lambda m: None)
    agents = list(agents or reviewers())
    steps = resolve_steps(preset, steps, max(1, min(int(rounds), 3)))
    for s in steps:
        check_options((s.get("agents") or agents) if s["op"] == "review" else [], template, lens, s.get("rule"))
    if judge:
        check_options([judge], template, None)
    opt = {"agents": agents, "template": template, "lens": lens}
    with RUN_LOCK:
        meta = docstore.create(text, title=title, lang=lang, origin="mcp")
        doc_id, lang = meta["id"], meta["lang"]
        original = docstore.current_text(doc_id)
        slots, events, log, n0, t0 = pars_of(original), [], [], len(U.SESSION), time.time()
        U.TAG = f"mcp:clean:{doc_id}"
        stopped = None
        try:
            for i, st in enumerate(steps):
                spent = cost_of(U.SESSION[n0:])["spent_usd"]
                if spent > max_cost_usd:
                    stopped = f"cost cap reached before step {i + 1}: spent ${spent:.2f} of ${max_cost_usd:.2f}"
                    break
                note(f"step {i + 1}/{len(steps)}: {st['op']}")
                fn = step_review if st["op"] == "review" else step_structure
                slots, info = fn(doc_id, lang, slots, st, opt, events, note)
                log.append(info)
        except Exception as e:  # noqa: BLE001 - report what was done; the document keeps the applied steps
            stopped = f"step {len(log) + 1} failed: {str(e)[:300]}"
        cleaned = join(slots)
        note("measuring before and after")
        before, after = measure(original, lang), measure(cleaned, lang)
        result = {"id": doc_id, "lang": lang, "text": cleaned, "changed": cleaned != join(pars_of(original)),
                  "steps": log, "metrics": {"before": before, "after": after, "change": metric_delta(before, after)}}
        if lang == "ru":
            result["lint"] = {"before": lint(original, lang), "after": lint(cleaned, lang)}
        if score_shape and lang == "en":
            note("scoring structural rarity of both versions")
            try:
                from prose_quorum import shape
                b, a = shape.score_text(original, name="before"), shape.score_text(cleaned, name="after")
                result["shape"] = {"before_pct": b["pct"], "after_pct": a["pct"],
                                   "note": "percentile of structural rarity against the pool; higher reads less like AI. Noise is about ±15."}
            except Exception as e:  # noqa: BLE001
                result["shape"] = {"error": str(e)[:300]}
        if judge and result["changed"]:
            note(f"judging meaning with {judge}")
            try:
                from prose_quorum.acp import ask_agent
                from prose_quorum import shape
                from prose_quorum.experiment import JUDGE_PROMPT
                v = shape.parse_json_obj(ask_agent(judge, JUDGE_PROMPT.format(a=original, b=cleaned), purpose="mcp:judge", timeout=600))
                result["meaning"] = {"score": int(v.get("score", 0)), "lost": v.get("lost", [])[:8],
                                     "added": v.get("added", [])[:8], "judge": judge}
            except Exception as e:  # noqa: BLE001
                result["meaning"] = {"error": str(e)[:300]}
        U.TAG = None
        result["cost"] = cost_of(U.SESSION[n0:])
        result["seconds"] = round(time.time() - t0)
        if stopped:
            result["stopped"] = stopped
        return result


def evaluate(text, mode="quick", agents=None, template="de-ai", lens=None, lang=None, title=None,
             max_cost_usd=DEFAULT_MAX_COST, progress=None):
    """Measure a text without changing it. quick: local metrics (and the Russian lint gate), seconds, no model calls.
    full: also a consortium review (saved to a store document so the browser can show it) and structural rarity."""
    note = progress or (lambda m: None)
    if mode not in ("quick", "full"):
        raise ValueError("mode is quick or full")
    lang = lang or docstore.detect_lang(text)
    body = join(pars_of(text))
    if not body.strip():
        raise ValueError("empty text")
    result = {"lang": lang, "mode": mode, "metrics": measure(body, lang),
              "metrics_help": {"burstiness_cv": "sentence-length variation; low (<0.4) is a uniform, AI-like rhythm",
                               "mtld": "lexical diversity; higher is more varied",
                               "*_per_1k": "AI-typical patterns per 1,000 words (triads, 'not X but Y' contrasts, intensifiers, "
                                           "stock transitions, dashes); lower is better"}}
    if lang == "ru":
        result["lint"] = lint(body, lang)
    if mode == "quick":
        return result
    agents = list(agents or reviewers())
    check_options(agents, template, lens)
    with RUN_LOCK:
        n0 = len(U.SESSION)
        meta = docstore.create(text, title=title, lang=lang, origin="mcp")
        result["id"] = meta["id"]
        U.TAG = f"mcp:evaluate:{meta['id']}"
        try:
            from prose_quorum.review import consortium
            slots = pars_of(docstore.current_text(meta["id"]))
            note(f"reviewing with {', '.join(agents)}")
            out = consortium(list(dict.fromkeys(agents)), template, meta["id"], lang, slots, lens_id=lens)
            cl = consensus.clusters(out["runs"], slots)
            order = {"all": 0, "some": 1, "contested": 2, "single": 3}
            cl.sort(key=lambda c: (order.get(c["level"], 9), c["p"], c["start"]))
            result["review"] = {"reviewers_ok": [r["agent"] for r in out["runs"]], "reviewers_failed": out["errors"],
                                "findings": clusters_summary(cl),
                                "counts": {lv: sum(c["level"] == lv for c in cl) for lv in order}}
            spent = cost_of(U.SESSION[n0:])["spent_usd"]
            if lang != "en":
                result["shape"] = {"skipped": "structural rarity is English only (the pool is English)"}
            elif spent > max_cost_usd:
                result["shape"] = {"skipped": f"cost cap: spent ${spent:.2f} of ${max_cost_usd:.2f}"}
            else:
                from prose_quorum import shape
                note("reading structure (3 passes)")
                s = shape.score_text(body)
                d = shape.diagnose_text(body)
                result["shape"] = {"pct": s["pct"], "lo": s["lo"], "hi": s["hi"],
                                   "note": "percentile of structural rarity against 95 pool texts; higher reads less like AI",
                                   "ai_typical_choices": [{"question": f["question"], "page_answers": f["value"],
                                                           "ai_share": f["ai"], "human_share": f["human"],
                                                           "stable": f["stable"]} for f in d["flags"][:8]]}
        finally:
            U.TAG = None
        result["cost"] = cost_of(U.SESSION[n0:])
        return result
