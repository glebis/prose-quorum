#!/usr/bin/env python3
"""Run a review template through an ACP agent and turn the answer into lens suggestions.

    python3 -m prose_quorum.review --agent claude --template de-ai data/mentoring.en.md

Every run is appended to reviews/<doc>.jsonl:
  {run, t, agent, template, lang, items:[...], rejected:[{item, reason}]}
Items that do not quote the text exactly are rejected, not guessed at. Accepted items
get the same self-check as hand-written ones (metrics.self_check).
"""
if __package__ in (None, ""):  # run as a script (python prose_quorum/x.py): make the package importable
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import argparse
import json
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from prose_quorum.acp import agents, ask_agent, carry_job
from prose_quorum.files import append_jsonl, locked
from prose_quorum.metrics import kind_of, self_check, split_paragraphs, strip_frontmatter

root = Path(__file__).resolve().parent.parent  # the checkout
LANG_NAME = {"en": "English", "ru": "Russian"}


EXTRA_TEMPLATES = {}   # templates loaded from outside templates/ (prose.py --template path/to/rules.md)


def load_template(f):
    """A template file: frontmatter (label, agent, categories: [...], max_items) + the instructions."""
    f = Path(f)
    head, body = f.read_text().split("---", 2)[1:]
    meta = {}
    for line in head.strip().splitlines():
        k, v = line.split(":", 1)
        v = v.strip()
        meta[k.strip()] = [x.strip() for x in v.strip("[]").split(",")] if v.startswith("[") else v
    if not meta.get("categories"):
        raise ValueError(f"{f}: frontmatter needs categories: [...]")
    return {"label": meta.get("label", f.stem), "meta": meta, "body": body.strip()}


def templates():
    out = {f.stem: load_template(f) for f in sorted((root / "data" / "templates").glob("*.md"))}
    return {**out, **EXTRA_TEMPLATES}


def lenses():
    """lenses/*.md: who is reading (role, audience, standards) + optional glossary. Layered on any template."""
    out = {}
    for f in sorted((root / "data" / "lenses").glob("*.md")):
        head, body = f.read_text().split("---", 2)[1:]
        meta = dict(l.split(":", 1) for l in head.strip().splitlines())
        meta = {k.strip(): v.strip() for k, v in meta.items()}
        out[f.stem] = {"label": meta.get("label", f.stem), "lang": meta.get("lang"),
                       "glossary": meta.get("glossary"), "body": body.strip()}
    return out


def glossary(name):
    """glossaries/<name>.tsv: term<TAB>use instead<TAB>note. A trailing * matches any word ending."""
    rows = []
    for line in (root / "data" / "glossaries" / f"{name}.tsv").read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        term, use, note = (line.split("\t") + ["", ""])[:3]
        rows.append({"term": term.strip(), "use": use.strip(), "note": note.strip()})
    return rows


def glossary_items(lang, paragraphs, rows, run):
    """Deterministic pass: every glossary term found in the text, no model involved."""
    items = []
    for gi, g in enumerate(rows):
        stem = g["term"].rstrip("*")
        rx = re.compile(r"(?<![\w-])" + re.escape(stem) + (r"[\w-]*" if g["term"].endswith("*") else r"(?![\w-])"), re.I)
        for p, text in enumerate(paragraphs):
            if text.startswith("#"):
                continue
            for k, m in enumerate(rx.finditer(text)):
                exact = not g["term"].endswith("*") and g["use"] and "…" not in g["use"]
                items.append({"id": f"{run}-g{gi}-{p}-{k}", "lang": lang, "p": p, "quote": m.group(0),
                              "cat": "terminology", "sev": 2 if g["use"] else 1, "pattern": g["term"].rstrip("*"),
                              "why": g["note"] or f'House term: {g["use"]}',
                              "hint": f'Use: {g["use"]}' if g["use"] else g["note"],
                              "fix": g["use"] if exact else None})
                break  # first occurrence per paragraph is enough to learn from
    return items


def lens_block(lens, rows):
    if not lens:
        return ""
    out = "## Lens\n" + lens["body"]
    if rows:
        out += "\n\nGlossary (house standard; `term` -> preferred form; note):\n" + "\n".join(
            f'- {r["term"]} -> {r["use"] or "(no fixed replacement)"}; {r["note"]}' for r in rows)
        # "or the lens's standards" widened `terminology` to every mark the lens names, which is what
        # the lens itself forbids: `terminology` is for a broken glossary entry, nothing else.
        out += "\nUse the category `terminology` for a word that breaks this glossary. Other marks are not `terminology`."
    return out + "\n\n"


def build_prompt(tpl, lang, paragraphs, lens=None, rows=None):
    numbered = "\n\n".join(f"[{i}] {t}" for i, t in enumerate(paragraphs) if t.strip() and kind_of(t) != "code")
    cats = tpl["meta"]["categories"] + (["terminology"] if lens else [])
    return lens_block(lens, rows) + (tpl["body"].replace("{max_items}", str(tpl["meta"].get("max_items", 12)))
            .replace("{categories}", ", ".join(cats))
            .replace("{lang_name}", LANG_NAME.get(lang, lang))
            .replace("{paragraphs}", numbered)
            + "\n\nIf the words you quote occur more than once in their paragraph, make the quote longer (and the "
              "fix with it) until it occurs only once.")


def parse(text):
    """The JSON array in an agent's answer, fenced or not. An empty array is an answer: nothing to flag."""
    dec, empty, broken = json.JSONDecoder(), False, None
    for m in re.finditer(r"\[(?=\s*[{\]])", text):
        try:
            got = dec.raw_decode(text, m.start())[0]
        except ValueError as e:
            broken = broken or e
            continue
        if got:
            return got
        empty = True
    if empty:
        return []
    raise ValueError(f"the agent's answer is not valid JSON ({broken})" if broken else "no JSON array in the agent's answer")


SEVERITY = {"low": 1, "minor": 1, "medium": 2, "moderate": 2, "high": 3, "major": 3, "critical": 3}


def severity(x):
    """0-3 from whatever the model wrote: 2, "2", 2.0, "high". Anything else counts as 1."""
    if isinstance(x, str) and x.strip().lower() in SEVERITY:
        return SEVERITY[x.strip().lower()]
    try:
        return max(0, min(3, int(float(x))))
    except (TypeError, ValueError, OverflowError):
        return 1


def validate(raw, lang, paragraphs, cats, run):
    items, rejected = [], []
    for k, it in enumerate(raw):
        why_not = None
        if not isinstance(it, dict):
            rejected.append({"item": {"quote": str(it)[:200]}, "reason": "not an object"})
            continue
        p, quote = it.get("p"), it.get("quote") or ""
        if isinstance(p, str) and p.strip().isdigit():
            p = int(p)
        if not isinstance(quote, str):
            why_not = "quote is not text"
        elif not isinstance(p, int) or not 0 <= p < len(paragraphs):
            why_not = "paragraph number out of range"
        elif not quote or quote not in paragraphs[p]:
            hit = next((i for i, t in enumerate(paragraphs) if quote and quote in t), None)
            if hit is None:
                why_not = "quote not found in the text"
            else:
                p = hit  # right words, wrong paragraph number: trust the words
        if not why_not and it.get("cat") not in cats:
            why_not = f'unknown category {it.get("cat")!r}'
        if not why_not and kind_of(paragraphs[p]) == "code":
            why_not = "the quote is in a code block"
        fix = it.get("fix")
        if not why_not and fix is not None and not isinstance(fix, str):
            why_not = "fix is not text"
        if why_not:
            rejected.append({"item": it, "reason": why_not})
            continue
        out = {"id": f"{run}-{k}", "lang": lang, "p": p, "quote": quote, "cat": it["cat"],
               "sev": severity(it.get("sev", 1)), "pattern": str(it.get("pattern", ""))[:60],
               "why": str(it.get("why", "")), "hint": str(it.get("hint", "")),
               "fix": None if it["cat"] == "keep" else fix}
        if out["fix"]:
            adds, keeps = self_check(lang, paragraphs[p], quote, out["fix"])
            if adds:
                out["adds"] = adds
            if keeps:
                out["keeps"] = keeps
        items.append(out)
    return items, rejected


def overlaps(a, b, paragraphs):
    if a["p"] != b["p"]:
        return False
    s1 = paragraphs[a["p"]].find(a["quote"]); s2 = paragraphs[b["p"]].find(b["quote"])
    return s1 < s2 + len(b["quote"]) and s2 < s1 + len(a["quote"])


def review(agent_id, template_id, doc, lang, paragraphs, on_chunk=None, lens_id=None, group=None):
    agent, tpl = agents()[agent_id], templates()[template_id]
    lens = lenses()[lens_id] if lens_id else None
    rows = glossary(lens["glossary"]) if lens and lens.get("glossary") else []
    run = f"{agent_id}-{lang}-{int(time.time())}-{uuid.uuid4().hex[:4]}"
    t0 = time.time()
    answer = ask_agent(agent_id, build_prompt(tpl, lang, paragraphs, lens, rows), purpose=f"review:{template_id}", timeout=600, on_chunk=on_chunk,
                       log=root / "reviews" / "agent.log")
    cats = tpl["meta"]["categories"] + (["terminology"] if lens else [])
    items, rejected = validate(parse(answer), lang, paragraphs, cats, run)
    label = agent["label"] + (f' · {lens["label"]}' if lens else "")
    for i in items:
        i["source"] = {"agent": label, "template": template_id, "run": run}
    gl = [g for g in glossary_items(lang, paragraphs, rows, run) if not any(overlaps(g, i, paragraphs) for i in items)]
    for g in gl:
        g["source"] = {"agent": "Glossary", "template": lens["glossary"], "run": run}
    items += gl
    rec = {"run": run, "t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "agent": agent_id,
           "template": template_id, "lens": lens_id, "lang": lang, "seconds": round(time.time() - t0),
           "items": items, "rejected": rejected}
    if group:
        rec["consortium"] = group
    from prose_quorum import docstore
    rf = docstore.reviews_path(doc)
    with locked(rf):            # consortium runs append to the same file from several threads
        append_jsonl(rf, rec)
    return rec


def consortium(agent_ids, template_id, doc, lang, paragraphs, lens_id=None):
    """The same template through several agents at once. Every run is saved on its own (tagged with
    one consortium id); one agent failing does not lose the others."""
    group = f"cons-{lang}-{int(time.time())}"
    def one(a):
        try:
            return {"agent": a, "rec": review(a, template_id, doc, lang, paragraphs, lens_id=lens_id, group=group)}
        except Exception as e:  # noqa: BLE001 - report per agent, keep the rest
            return {"agent": a, "error": str(e)[:400]}
    with ThreadPoolExecutor(max_workers=len(agent_ids)) as ex:
        res = list(ex.map(carry_job(one), agent_ids))
    return {"consortium": group, "runs": [r["rec"] for r in res if "rec" in r],
            "errors": [{"agent": r["agent"], "error": r["error"]} for r in res if "error" in r]}


(root / "reviews").mkdir(exist_ok=True)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--agent", help="default: the template's agent, else claude")
    ap.add_argument("--agents", help="consortium: comma-separated agents run in parallel, e.g. claude,gemini-argon")
    ap.add_argument("--template", default="de-ai")
    ap.add_argument("--lens", help="lenses/<name>.md, e.g. medical-ru")
    a = ap.parse_args()
    f = Path(a.file)
    doc, lang = f.stem.split(".")[0], f.stem.split(".")[-1]
    pars = split_paragraphs(strip_frontmatter(f.read_text()))
    if a.agents:
        out = consortium([x.strip() for x in a.agents.split(",") if x.strip()], a.template, doc, lang, pars, lens_id=a.lens)
        for r in out["runs"]:
            print(f'{r["agent"]}: {len(r["items"])} suggestions, {len(r["rejected"])} rejected, {r["seconds"]}s')
        for e in out["errors"]:
            print(f'{e["agent"]}: FAILED {e["error"]}')
        raise SystemExit(0 if out["runs"] else 1)
    agent = a.agent or templates()[a.template]["meta"].get("agent") or "claude"
    rec = review(agent, a.template, doc, lang, pars, on_chunk=lambda t: print(".", end="", flush=True), lens_id=a.lens)
    print(f"\n{len(rec['items'])} suggestions, {len(rec['rejected'])} rejected, {rec['seconds']}s")
    for i in rec["items"]:
        flag = " +adds" if i.get("adds") else " =keeps" if i.get("keeps") else ""
        print(f'  ¶{i["p"] + 1} {i["cat"]:<14} {i["quote"][:50]!r} -> {str(i["fix"])[:50]!r}{flag}')
    for r in rec["rejected"]:
        print(f'  rejected: {r["reason"]}: {str(r["item"].get("quote"))[:60]!r}')
