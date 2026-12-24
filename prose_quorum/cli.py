#!/usr/bin/env python3
"""prose-quorum from the command line: every feature of the viewer, on any text.

Input is a file, `-` for stdin, or --text "...". Language is detected (EN/RU) unless --lang is given.
Every command prints a readable summary; --json prints the machine-readable result instead.

  prose.py info                                   agents, templates, lenses, consensus rules
  prose.py measure page.md                        metrics, rule hits, sentence rhythm
  prose.py review page.md --agents claude,gemini-argon [--template de-ai|jargon|my-rules.md] [--lens L]
                          [--rule agreed|strict|loose] [--min-agree 2] [--save review.json]
                                                  models review the text; where they agree; what the rule would apply
  prose.py revise page.md (--agents ... | --from review.json) [--rule ...] [-o revised.md | --in-place] [--shape] [--report r.html]
                                                  auto mode: apply the agreed fixes, before/after metrics (and structure).
                                                  --in-place writes back to page.md: frontmatter kept, page.md copied to a
                                                  timestamped .bak first, nothing written if no fix applies
  prose.py shape page.md [--passes 3] [--svg DIR] structural rarity vs the pool (median of N passes, with range)
  prose.py diagnose page.md [--suggest 2]         AI-typical structural choices, optional drafted edits
  prose.py report page.md [--shape] [--diagnose] [--from review.json] -o report.html
                                                  one HTML page: rhythm, metrics, violins, dimensions, flags
  prose.py open FILE|-|--text "..." [--title T] [--no-browser] [--port 8765]
                                                  open any text in the browser editor (starts serve.py if needed)
  prose.py docs [--cleanup DAYS [--yes]] [--json] list opened documents; delete the stale ones
  prose.py usage [--since YYYY-MM-DD] [--by agent|purpose|model|day]
                                                  tokens and cost of every model call so far (usage/usage.jsonl)

Every model call is logged with its tokens and cost; each command ends with what it cost.
"""
if __package__ in (None, ""):  # run as a script (python prose_quorum/x.py): make the package importable
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # the checkout

from prose_quorum import charts  # noqa: E402
from prose_quorum import consensus  # noqa: E402
from prose_quorum.metrics import analyse, split_frontmatter, split_paragraphs, strip_frontmatter  # noqa: E402

TTY = sys.stdout.isatty()
c = lambda code, s: f"\033[{code}m{s}\033[0m" if TTY else s
dim, bold, red, green = (lambda s: c("2", s)), (lambda s: c("1", s)), (lambda s: c("31", s)), (lambda s: c("32", s))
err = lambda *a: print(*a, file=sys.stderr)


# ---------- input
def read_input(a):
    if a.text is not None:
        raw, name = a.text, "text"
    elif a.src in (None, "-"):
        raw, name = sys.stdin.read(), "stdin"
    else:
        raw, name = Path(a.src).read_text(encoding="utf-8"), Path(a.src).name.split(".")[0]
    body = strip_frontmatter(raw)
    lang = a.lang or ("ru" if len(re.findall(r"[а-яё]", body, re.I)) > len(re.findall(r"[a-z]", body, re.I)) else "en")
    return body, lang, (getattr(a, "doc", None) or "cli")


def paragraphs(body):
    return split_paragraphs(body)


def join(pars):
    return "\n\n".join(p for p in pars if p.strip()) + "\n"


def measure_text(body, lang):
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / f"page.{lang}.md"
        f.write_text(body)
        return analyse(f)


def sentence_lengths(m):
    return [s["words"] for p in m["paragraphs"] if p["kind"] != "heading" for s in p["sentences"]]


def out(a, data, text_fn):
    if a.json:
        print(json.dumps(data, ensure_ascii=False, indent=1))
    else:
        text_fn()


def write(path, content):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(content)
    err(dim(f"wrote {path}"))


# ---------- printing helpers
def print_metrics(versions):
    labels = [l for l, _ in versions]
    print(bold(f'{"Measure (per 1,000 words)":40}' + "".join(f"{l:>12}" for l in labels)))
    base = versions[0][1]
    for k, label, better in charts.METRIC_ROWS:
        row = f"{label:40}"
        for i, (_, d) in enumerate(versions):
            v, s = d.get(k), f"{d.get(k)!s:>12}"
            if i and better and v is not None and abs(v - base[k]) >= 0.01:
                s = green(s) if (v < base[k]) == (better == "down") else red(s)
            row += s
        print(row)


def print_rhythm(m, label=""):
    L = sentence_lengths(m)
    if L:
        print(f"{label}rhythm  {charts.spark(L)}  {dim(f'{len(L)} sentences, {min(L)}–{max(L)} words')}")


# ---------- commands
def cmd_usage(a):
    from prose_quorum import usage as U
    rows = U.load(a.since)
    s = U.summarize(rows, a.by)
    def show():
        print(bold(f"{a.by:28} {'calls':>6} {'failed':>6} {'tokens':>12} {'spent $':>10} {'subscr. eq $':>13}"))
        for k, g in sorted(s.items(), key=lambda x: -(x[1]["spent"] + x[1]["equivalent"])):
            notes = ", ".join(x for x in (f"{g['estimated']} estimated" if g["estimated"] else "", f"{g['unpriced']} unpriced" if g["unpriced"] else "") if x)
            print(f"{k[:28]:28} {g['calls']:6} {g['failed']:6} {g['tokens']:12,} {g['spent']:10.4f} {g['equivalent']:13.4f}  {dim(notes)}")
        print(bold(f"{'total':28} {sum(g['calls'] for g in s.values()):6} {'':6} {sum(g['tokens'] for g in s.values()):12,} "
                   f"{sum(g['spent'] for g in s.values()):10.4f} {sum(g['equivalent'] for g in s.values()):13.4f}"))
        print(dim("spent = pay-per-use API money; subscr. eq = what calls covered by Claude Pro / ChatGPT would cost at API prices."))
    out(a, s, show)


def cmd_info(a):
    from prose_quorum.acp import agents
    from prose_quorum.review import lenses, templates
    data = {"agents": {k: v["label"] for k, v in agents().items()},
            "templates": {k: {"label": v["label"], "categories": v["meta"].get("categories"), "agent": v["meta"].get("agent")} for k, v in templates().items()},
            "lenses": {k: {"label": v["label"], "lang": v["lang"]} for k, v in lenses().items()},
            "rules": consensus.RULES}
    def show():
        for sec, items in data.items():
            print(bold(sec))
            for k, v in items.items():
                print(f"  {k:16} {v if isinstance(v, str) else v.get('label')}" + (f"  {dim(', '.join(v['categories']))}" if isinstance(v, dict) and v.get("categories") else ""))
        print(dim("\nYour own rules: --template path/to/rules.md (frontmatter: label, categories: [...]; body: instructions)."))
    out(a, data, show)


def cmd_measure(a):
    body, lang, _ = read_input(a)
    m = measure_text(body, lang)
    def show():
        d = m["doc"]
        print(bold(f"{lang.upper()} · {d['words']} words · {d['sentences']} sentences"))
        print_rhythm(m)
        print()
        print_metrics([("value", d)])
        hits = {}
        for p in m["paragraphs"]:
            for s in p["sentences"]:
                for f in s["flags"]:
                    hits.setdefault(f["rule"], []).append((p["i"] + 1, s["text"][f["start"]:f["end"]]))
        if hits:
            print(bold("\nRule hits (candidates, not verdicts)"))
            for r, xs in sorted(hits.items(), key=lambda x: -len(x[1])):
                ex = "; ".join(f"¶{p} “{t[:40]}”" for p, t in xs[:3] if t.strip() and len(t) > 1) or f"¶{', ¶'.join(str(p) for p, _ in xs[:5])}"
                print(f"  {r:22} {len(xs):3}  {dim(ex)}")
    out(a, m, show)


def load_template_arg(a):
    """--template accepts a built-in id or a path to your own rules file."""
    from prose_quorum.review import EXTRA_TEMPLATES, load_template
    t = a.template
    if t.endswith(".md") or "/" in t:
        tid = "file-" + Path(t).stem
        EXTRA_TEMPLATES[tid] = load_template(t)
        return tid
    return t


def run_review(a, pars, lang, doc):
    from prose_quorum.review import consortium, review, templates
    tid = load_template_arg(a)
    if tid not in templates():
        raise SystemExit(f"unknown template {tid!r}; see `prose.py info`")
    ids = [x.strip() for x in (a.agents or "").split(",") if x.strip()]
    if not ids:
        ids = [templates()[tid]["meta"].get("agent") or "claude"]
    err(dim(f"reviewing with {', '.join(ids)} · template {tid}{' · lens ' + a.lens if a.lens else ''} …"))
    if len(ids) == 1:
        runs, errors = [review(ids[0], tid, doc, lang, pars, lens_id=a.lens)], []
    else:
        res = consortium(ids, tid, doc, lang, pars, lens_id=a.lens)
        runs, errors = res["runs"], res["errors"]
    for e in errors:
        err(red(f"{e['agent']}: failed: {e['error'][:200]}"))
    if not runs:
        raise SystemExit("no review succeeded")
    return {"lang": lang, "template": tid, "lens": a.lens, "paragraphs": pars, "runs": runs, "errors": errors}


def load_or_review(a, pars, lang, doc):
    if getattr(a, "from_", None):
        rv = json.loads(Path(a.from_).read_text())
        if rv["paragraphs"] != pars:
            err(red("warning: the text differs from the one reviewed; quotes that moved are skipped"))
        return rv
    return run_review(a, pars, lang, doc)


LEVEL = {"all": "all agree", "some": "several agree", "single": "one model", "contested": "contested"}


def cmd_review(a):
    body, lang, doc = read_input(a)
    pars = paragraphs(body)
    rv = load_or_review(a, pars, lang, doc)
    if a.save:
        write(a.save, json.dumps(rv, ensure_ascii=False, indent=1))
    cl = consensus.clusters(rv["runs"], pars)
    picks, left = consensus.pick(cl, pars, a.rule, a.min_agree)
    pk = {(p["p"], p["quote"], p["fix"]) for p in picks}
    data = {"clusters": cl, "picks": picks, "left": left, "rule": a.rule, "min_agree": a.min_agree,
            "runs": [{"agent": r["agent"], "items": len(r["items"]), "rejected": len(r["rejected"]), "seconds": r["seconds"]} for r in rv["runs"]]}
    def show():
        for r in data["runs"]:
            print(dim(f"{r['agent']}: {r['items']} suggestions, {r['rejected']} rejected, {r['seconds']}s"))
        counts = {lv: sum(1 for x in cl if x["level"] == lv) for lv in LEVEL}
        print(bold(f"\n{len(cl)} flagged spans: " + ", ".join(f"{n} {LEVEL[lv]}" for lv, n in counts.items() if n)))
        for x in sorted(cl, key=lambda x: ["all", "some", "contested", "single"].index(x["level"])):
            chosen = next((i for i in x["items"] if (i["p"], i["quote"], i.get("fix")) in pk), None)
            mark = green("✓ apply") if chosen else dim("· left ")
            print(f"\n{mark} ¶{x['p'] + 1} [{LEVEL[x['level']]}: {', '.join(x['flag'])}" + (f"; keep: {', '.join(x['keep'])}" if x["keep"] else "") + f"] “{x['text']}”")
            seen = set()
            for i in x["items"]:
                key = (i["quote"], i.get("fix"))
                if key in seen:
                    continue
                seen.add(key)
                fx = "keep" if i["cat"] == "keep" else ("(no wording)" if i.get("fix") is None else f"→ “{i['fix']}”" if i["fix"] else "→ (delete)")
                warn = red(" self-check: adds a pattern") if i.get("adds") else red(" self-check: keeps a pattern") if i.get("keeps") else ""
                print(f"    {', '.join(i['who'])}: {i['cat']} {fx}{warn}")
        print(bold(f"\nRule “{a.rule}” would apply {len(picks)}.") + dim(" Left: " + ", ".join(f"{v} {k}" for k, v in left.items() if v)))
    out(a, data, show)


def score_versions(texts, passes):
    from prose_quorum.shape import score_text
    return [score_text(t, n=passes, name=l) for l, t in texts]


def cmd_revise(a):
    body, lang, doc = read_input(a)
    pars = paragraphs(body)
    rv = load_or_review(a, pars, lang, doc)
    if a.save:
        write(a.save, json.dumps(rv, ensure_ascii=False, indent=1))
    cl = consensus.clusters(rv["runs"], pars)
    picks, left = consensus.pick(cl, pars, a.rule, a.min_agree)
    new, done, skipped = consensus.apply_picks(pars, picks)
    before, after = measure_text(body, lang), measure_text(join(new), lang)
    shapes = score_versions([("Before", join(pars)), ("After", join(new))], a.passes) if a.shape and lang == "en" else None
    target = a.output or (str(Path(a.src).with_suffix("")) + ".revised.md" if a.src not in (None, "-") else None)
    backup = None
    if a.in_place:
        if a.src in (None, "-") or a.text is not None:
            err("--in-place needs a file: not stdin and not --text")
            sys.exit(2)
        p = Path(a.src).expanduser().resolve()
        if not p.is_file():
            err(f"--in-place: no such file {p}")
            sys.exit(2)
        if done:
            raw = p.read_text(encoding="utf-8")
            front, _ = split_frontmatter(raw)
            b = p.with_name(f"{p.stem}.{time.strftime('%Y%m%d-%H%M%S')}.bak{p.suffix}")
            shutil.copy2(p, b)
            p.write_text(front + join(new), encoding="utf-8")
            backup, target = str(b), str(p)
            err(dim(f"saved {target} (previous version: {backup})"))
        else:
            target = None
            err(dim(f"nothing written: no fix applies under rule “{a.rule}”"))
    elif target:
        write(target, join(new))
    data = {"rule": a.rule, "applied": [{"p": d["p"] + 1, "quote": d["quote"], "fix": d["fix"], "who": d["who"], "level": d["level"]} for d in done],
            "skipped": len(skipped), "left": left, "before": before["doc"], "after": after["doc"],
            "shape": shapes, "text": join(new) if not target else None, "output": target, "backup": backup}
    def show():
        print(bold(f"Applied {len(done)} fix{'es' if len(done) != 1 else ''} under rule “{a.rule}”") + dim(f"  (left for you: " + ", ".join(f"{v} {k}" for k, v in left.items() if v) + ")"))
        for d in done:
            print(f"  ¶{d['p'] + 1} {red(d['quote'])} → {green(d['fix'] or '(deleted)')}  {dim(', '.join(d['who']))}")
        print()
        print_metrics([("before", before["doc"]), ("after", after["doc"])])
        print_rhythm(before, "before ")
        print_rhythm(after, "after  ")
        if shapes:
            sa, sb = shapes
            dir_ = 1 if sb["lo"] > sa["hi"] else -1 if sb["hi"] < sa["lo"] else 0
            print(bold("\nStructural rarity") + f"  before {sa['pct']:.0f} ({sa['lo']:.0f}–{sa['hi']:.0f})  after {sb['pct']:.0f} ({sb['lo']:.0f}–{sb['hi']:.0f})  "
                  + (green("→ more human-like") if dir_ > 0 else red("→ more AI-typical") if dir_ < 0 else dim("no clear change (ranges overlap)")))
        if not target:
            print(bold("\nRevised text\n") + join(new))
    out(a, data, show)
    if a.report:
        sections = [("What changed", "<table>" + "".join(
            f"<tr><td class=n>¶{d['p'] + 1}</td><td><del>{charts.esc(d['quote'])}</del> → <ins>{charts.esc(d['fix'] or '(deleted)')}</ins><br><small>{charts.esc(', '.join(d['who']))}</small></td></tr>" for d in done) + "</table>",
            f"Rule “{a.rule}”. Left for the author: " + ", ".join(f"{v} {k}" for k, v in left.items() if v) + "."),
            ("Metrics", charts.metrics_table_html([("Before", before["doc"]), ("After", after["doc"])]), None),
            ("Rhythm", charts.rhythm_svg([("Before", sentence_lengths(before)), ("After", sentence_lengths(after))]), None)]
        if shapes:
            sections += shape_sections(shapes)
        write(a.report, charts.report_html("Revision report", sections))


def pool_groups():
    """Rarity percentile of every pool page against the pool, by source (the violins)."""
    from prose_quorum import shape
    qs = shape.questions()
    docs, _ = shape.load_pool(ROOT / "data/pool")
    X, _, _ = shape.encode([d[2] for d in docs], qs)
    pool_p, _, _ = shape.rarity_scores(X, X[:1], min(15, len(docs) - 1))
    groups = {}
    for d, p in zip(docs, pool_p):
        groups.setdefault(d[1], []).append(round(p, 2))
    return groups


def shape_sections(scores):
    groups = pool_groups()
    targets = [{"label": s["file"], "pct": s["pct"], "lo": s.get("lo"), "hi": s.get("hi")} for s in scores]
    return [("Structural rarity", charts.violins_svg(groups, targets),
             "Average distance to the 15 most similar pool pages, ranked against the pool; the band is the range over the scoring passes."),
            ("By dimension", charts.dims_svg([(s["file"], s["per_dimension"]) for s in scores]), None)]


def cmd_shape(a):
    body, lang, _ = read_input(a)
    if lang != "en":
        raise SystemExit("structure scoring is English-only for now (the pool is English)")
    s = score_versions([("This page", body)], a.passes)[0]
    groups = pool_groups()
    data = {**s, "groups": {g: sorted(v) for g, v in groups.items()}}
    def show():
        import statistics
        print(bold(f"Structural rarity {s['pct']:.0f}") + dim(f"  (range {s['lo']:.0f}–{s['hi']:.0f} over {len(s['passes'])} passes; 100 = rarest)"))
        for g, v in sorted(groups.items(), key=lambda g: g[0] != "human"):
            md = statistics.median(v)
            print(f"  {charts.GROUP_NAME.get(g, g):16} median {md:5.1f}  {charts.tbar(md, 30, 100)}  {dim(str(len(v)) + ' pages')}")
        print(f"  {'This page':16} {s['pct']:12.1f}  {charts.tbar(s['pct'], 30, 100)}")
        print(bold("\nBy dimension") + dim(" (most AI-typical first)"))
        for d, v in sorted(s["per_dimension"].items(), key=lambda x: x[1]):
            print(f"  {charts.DIM_NAME.get(d, d):20} {v:5.1f}  {charts.tbar(v, 30, 100)}")
        print(bold("\nMost similar pool pages"))
        for n in s["nearest"]:
            print(f"  {charts.GROUP_NAME.get(n['group'], n['group']):16} {Path(n['file']).name}  {dim(str(n['dist']))}")
    out(a, data, show)
    if a.svg:
        sv = shape_sections([{**s, "file": "This page"}])
        write(Path(a.svg) / "violins.svg", sv[0][1])
        write(Path(a.svg) / "dimensions.svg", sv[1][1])


def cmd_diagnose(a):
    from prose_quorum.shape import diagnose_text, suggest_structural_edit
    body, lang, _ = read_input(a)
    if lang != "en":
        raise SystemExit("structure diagnosis is English-only for now (the pool is English)")
    d = diagnose_text(body, n=a.passes)
    pars = paragraphs(body)
    if a.suggest:
        for f in [f for f in d["flags"] if f["stable"] and not f["length_linked"]][:a.suggest]:
            err(dim(f"drafting an edit for {f['qid']} …"))
            try:
                f["suggestion"] = suggest_structural_edit(pars, f)
            except Exception as e:  # noqa: BLE001
                f["suggestion"] = {"error": str(e)[:200]}
    def show():
        print(bold(f"{len(d['flags'])} AI-typical structural choice{'s' if len(d['flags']) != 1 else ''}")
              + dim(f"  (vs {d['n_human']} human and {d['n_ai']} AI pool pages; {d['passes']} reading passes)"))
        for f in d["flags"]:
            tags = (" " + red("[unsure]") if not f["stable"] else "") + (" " + dim("[partly length]") if f["length_linked"] else "")
            print(f"\n{bold(f['question'])}{tags}\n  this page: {f['value']}")
            print(f"  human {charts.tbar(f['human'], 20)} {f['human'] * 100:3.0f}%   AI {charts.tbar(f['ai'], 20)} {f['ai'] * 100:3.0f}%")
            print(dim(f"  {f['near_human']} of {f['n_near']} most similar human pages do the same; AI rewrites made this choice {f['pairs_turned']}/{f['pairs_open']} times when the human page had not"))
            if f["alternatives"]:
                print(dim("  human pages more often: " + "; ".join(f"{x['value']} ({x['human'] * 100:.0f}% vs {x['ai'] * 100:.0f}%)" for x in f["alternatives"])))
            sg = f.get("suggestion")
            if sg and sg.get("error"):
                print(red(f"  suggestion failed: {sg['error']}"))
            elif sg:
                print(green("  suggestion: ") + sg["plan"])
                for e in sg["edits"]:
                    print(dim(f"    ¶{e['p']}: ") + (e["after"][:300] + ("…" if len(e["after"]) > 300 else "") if e["after"] else red("(remove)")))
                if sg["needs"]:
                    print(dim("    only you can supply: " + sg["needs"]))
    out(a, d, show)
    return d


def cmd_report(a):
    body, lang, doc = read_input(a)
    m = measure_text(body, lang)
    sections = [("Metrics", charts.metrics_table_html([("This page", m["doc"])]), f"{m['doc']['words']} words, {m['doc']['sentences']} sentences."),
                ("Rhythm", charts.rhythm_svg([("This page", sentence_lengths(m))]), "Uniform bar heights read as machine-like; human prose usually varies more.")]
    if a.from_:
        rv = json.loads(Path(a.from_).read_text())
        pars = paragraphs(body)
        cl = consensus.clusters(rv["runs"], pars)
        picks, left = consensus.pick(cl, pars, a.rule, a.min_agree)
        rows = "".join(f"<tr><td class=n>¶{x['p'] + 1}</td><td>{charts.esc(LEVEL[x['level']])}<br><small>{charts.esc(', '.join(x['flag']))}</small></td><td>“{charts.esc(x['text'])}”</td></tr>" for x in cl)
        sections.append(("Model agreement", f"<table><tr><th>¶</th><th>Agreement</th><th>Flagged words</th></tr>{rows}</table>",
                         f"Rule “{a.rule}” would apply {len(picks)} of {len(cl)}."))
    if (a.shape or a.diagnose) and lang == "en":
        if a.shape:
            s = score_versions([("This page", body)], a.passes)[0]
            sections += shape_sections([{**s, "file": "This page"}])
        if a.diagnose:
            from prose_quorum.shape import diagnose_text
            d = diagnose_text(body, n=a.passes)
            sections.append(("Structure diagnosis", charts.flags_svg(d["flags"]),
                             f"Choices AI pages in the pool make at least 25 points more often than the {d['n_human']} human pages. 'Unsure': the reading passes disagreed. 'Partly length': tracks page length, and the pool's AI pages are shorter."))
    target = a.output or "report.html"
    write(target, charts.report_html(f"Prose report · {Path(a.src).name if a.src not in (None, '-') else 'text'}", sections))
    if a.svg:
        for h, content, _ in sections:
            if content.startswith("<svg"):
                write(Path(a.svg) / (re.sub(r"\W+", "-", h.lower()).strip("-") + ".svg"), content)


# ---------- document store (HTTP API of serve.py)
import os  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402


def base_url(port):
    return f"http://127.0.0.1:{port}"


def api(port, path, body=None, timeout=30):
    """GET (body None) or POST JSON to the local server; returns parsed JSON. HTTP errors raise RuntimeError."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base_url(port) + path, data=data, headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode() or "null")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            detail = json.loads(raw).get("error") or raw
        except Exception:
            detail = raw
        raise RuntimeError(f"{detail[:300]} (HTTP {e.code})") from None


def server_root(port):
    """The checkout the server on this port runs from; None when nothing answers, "" when it does not say
    (something else, or a server from before /api/health)."""
    try:
        return str(api(port, "/api/health", timeout=2)["root"])
    except (urllib.error.URLError, OSError) as e:
        return "" if isinstance(getattr(e, "reason", e), TimeoutError) else None
    except Exception:  # noqa: BLE001 - it answered, but not as our server
        return ""


def other_checkout(port):
    """The path of another prose-quorum copy serving this port, else None. Its documents are not ours."""
    r = server_root(port)
    return r if r and Path(r).resolve() != ROOT else None


def server_up(port):
    r = server_root(port)
    if r:
        return True
    if r is None:
        return False
    try:
        if isinstance(api(port, "/api/docs", timeout=2), list):     # an older serve.py
            return True
    except Exception:  # noqa: BLE001
        pass
    raise RuntimeError(f"port {port} is in use by another program; stop it or choose another port")


def ensure_server(port, wait=15):
    """Start `serve.py <port>` detached if nothing answers on the port. Raises if it does not come up."""
    if server_up(port):
        return
    log = ROOT / "out" / f"serve-{port}.log"
    log.parent.mkdir(exist_ok=True)
    with open(log, "ab") as lf:
        subprocess.Popen([sys.executable, str(ROOT / "prose_quorum" / "serve.py"), str(port)], cwd=ROOT, stdout=lf, stderr=lf,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    end = time.time() + wait
    while time.time() < end:
        if server_up(port):
            return
        time.sleep(0.3)
    raise RuntimeError(f"server did not start on port {port} within {wait} s (log: {log})")


def guess_title(text, fallback="Untitled"):
    for line in split_frontmatter(text)[1].splitlines():
        s = line.strip().lstrip("#").strip()
        if s:
            return s if len(s) <= 60 else " ".join(s.split()[:8])
    return fallback


def open_doc(port, text, title=None, origin="cli", path=None):
    """Create a document on the server; returns {id, url (full), meta}."""
    ensure_server(port)
    r = api(port, "/api/doc", {"text": text, "title": title or guess_title(text), "origin": origin, "path": path})
    r["url"] = base_url(port) + r["url"]
    return r


def cmd_open(a):
    if a.text is not None:
        text, origin, path, stem = a.text, "cli", None, None
    elif a.src in (None, "-"):
        text, origin, path, stem = sys.stdin.read(), "cli", None, None
    else:
        f = Path(a.src).expanduser().resolve()
        text, origin, path, stem = f.read_text(encoding="utf-8"), "file", str(f), f.stem.split(".")[0]
    if not text.strip():
        err("nothing to open: the text is empty")
        sys.exit(2)
    try:
        r = open_doc(a.port, text, a.title or stem, origin, path)
    except RuntimeError as e:
        err(f"cannot open: {e}")
        sys.exit(1)
    print(r["url"])
    if not a.no_browser and sys.platform == "darwin":
        subprocess.run(["open", r["url"]], check=False)


def cmd_docs(a):
    try:
        ensure_server(a.port)
    except RuntimeError as e:
        err(e)
        sys.exit(1)
    if a.cleanup is not None:
        r = api(a.port, "/api/docs/cleanup", {"days": a.cleanup, "dry_run": not a.yes})
        if a.json:
            print(json.dumps(r, ensure_ascii=False, indent=2))
            return
        key = "deleted" if a.yes else "would_delete"
        rows = r.get(key, [])
        print(f"{'deleted' if a.yes else 'dry run, would delete'} {len(rows)} document(s) not opened for {a.cleanup}+ days")
        for m in rows:
            print(f"  {m['id']}  {m.get('title','')}  opened {m.get('opened','')}")
        if not a.yes and rows:
            print(dim("add --yes to delete (files go to the Trash)"))
        return
    docs = api(a.port, "/api/docs")
    if a.json:
        print(json.dumps(docs, ensure_ascii=False, indent=2))
        return
    if not docs:
        print("no documents")
    for m in docs:
        print(f"{m['id']}  {m.get('lang','')}  {m.get('words','')}w  opened {m.get('opened','')}  {m.get('title','')}  {m.get('path') or ''}")


def _model_table(rows):
    for m in rows:
        t = m["test"] or {}
        st = "off" if not m["enabled"] else "not tested" if not t else f'ready {t["seconds"]}s' if t.get("ok") else "FAILED " + (t.get("error") or "")[:50]
        flags = ("*" if m["default"] else " ") + ("P" if m["panel"] else " ")
        print(f'{flags} {m["id"]:<20} {m["label"]:<24} {m["runner"]:<11} {st}')
    print(dim("* default  P panel (default reviewers).  Edit: prose.py models add|on|off|panel|default|rm|test, or /models in the browser."))


def cmd_models(a):
    from prose_quorum import models
    from prose_quorum.acp import ACPError
    x = a.args
    def need(n):
        if len(x) < n:
            raise SystemExit(f"models {a.action}: needs {n} argument(s); see prose.py models -h")
    try:
        if a.action == "available":
            need(1)
            rows = models.available(x[0])
            print(json.dumps(rows, ensure_ascii=False, indent=2) if a.json else
                  "\n".join(f"{r['id']}  {r['label']}" for r in rows))
            return
        if a.action == "add":
            need(2)
            runner, model = x[0], x[1]
            prefix = {"claude-acp": "claude", "antigravity-cli": "antigravity"}.get(runner, runner)
            mid = a.id or prefix + "-" + re.sub(r"[^a-z0-9]+", "-", model.split("/")[-1].lower().replace("-latest", "")).strip("-")
            models.add(mid, runner, model, a.label)
            print(f"added {mid}. Test it: prose.py models test {mid}")
        elif a.action in ("on", "off"):
            need(1); [models.update(i, enabled=a.action == "on") for i in x]
        elif a.action == "rm":
            need(1); [models.remove(i) for i in x]
        elif a.action == "default":
            need(1); models.update(x[0], default=True)
        elif a.action == "panel":
            need(1); models.set_panel(x)
        elif a.action == "test":
            ids = [m["id"] for m in models.listing() if m["enabled"]] if a.all or not x else x
            for i in ids:
                r = models.test(i)
                print(f'{i:<20} ' + (f'ok {r["seconds"]}s' + (f' ${r["cost"]:.4f}' if r.get("cost") is not None else "") if r["ok"] else "FAILED " + r.get("error", "")))
            return
    except (ValueError, ACPError) as e:
        raise SystemExit(str(e))
    rows = models.listing()
    print(json.dumps(rows, indent=2)) if a.json else _model_table(rows)


def cmd_setup(a):
    """The /models setup in the terminal. A key typed here goes straight to `sops set`; nothing is echoed or saved elsewhere."""
    import getpass
    from prose_quorum import models
    s = models.setup_status()
    print("1. Tools")
    for k, t in s["tools"].items():
        print(f'   {"ok " if t["found"] else "-- "} {k:<11} {t["version"] or ""}' + ("" if t["found"] else f'   install: {t["install"]}'))
    print("2. Sign-ins and keys")
    for k, t in s["keys"].items():
        print(f'   {"ok " if t["present"] else "-- "} {k:<19} {("in " + t["where"]) if t.get("where") else ""}')
        if t["present"]:
            continue
        if k == "codex login":
            print("       run: codex login"); continue
        if k == "GEMINI_API_KEY":
            print("       Gemini has no prepaid credit; skipped."); continue
        if not sys.stdin.isatty() or not s["tools"]["sops"]["found"]:
            print(f'       run: {t["how"]}'); continue
        v = getpass.getpass(f"       paste {k} (Enter to skip): ").strip()
        if v:
            env = {**os.environ, "SOPS_AGE_KEY_FILE": str(Path.home() / ".config/sops/age/keys.txt")}
            r = subprocess.run([__import__("prose_quorum.clipath", fromlist=["which"]).which("sops") or "sops", "set", str(models.SOPS_FILE), f'["{k}"]', json.dumps(v)], env=env, capture_output=True, text=True)
            print("       saved to SOPS." if r.returncode == 0 else "       sops failed: " + r.stderr.strip()[-200:])
    print("3. Test the models that are on")
    for m in models.listing():
        if m["enabled"]:
            r = models.test(m["id"])
            print(f'   {"ok " if r["ok"] else "-- "} {m["id"]:<20} ' + (f'{r["seconds"]}s' if r["ok"] else r.get("error", "")[:80]))
    print()
    _model_table(models.listing())


def main():
    ap = argparse.ArgumentParser(prog="prose.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    def common(p, review=False):
        p.add_argument("src", nargs="?", help="file, or - for stdin")
        p.add_argument("--text", help="the text itself instead of a file")
        p.add_argument("--lang", choices=["en", "ru"])
        p.add_argument("--json", action="store_true", help="machine-readable output")
        if review:
            p.add_argument("--agents", help="comma-separated, e.g. claude,gemini-argon (see `info`)")
            p.add_argument("--template", default="de-ai", help="built-in id (see `info`) or a path to your own rules .md")
            p.add_argument("--lens", help="reader lens, e.g. medical-ru")
            p.add_argument("--rule", default="agreed", choices=list(consensus.RULES))
            p.add_argument("--min-agree", type=int, default=2)
            p.add_argument("--from", dest="from_", help="reuse a saved review (--save) instead of asking the models again")
            p.add_argument("--save", help="save the raw review to this JSON file")
            p.add_argument("--doc", help="name for the review log in reviews/ (default: cli)")
        return p
    common(sp.add_parser("info", help="agents, templates, lenses, rules")).set_defaults(f=cmd_info)
    u = sp.add_parser("usage", help="tokens and cost of every model call")
    u.add_argument("--since"); u.add_argument("--by", default="agent", choices=["agent", "purpose", "day", "model"])
    u.add_argument("--json", action="store_true"); u.set_defaults(f=cmd_usage)
    common(sp.add_parser("measure", help="metrics and rule hits")).set_defaults(f=cmd_measure)
    common(sp.add_parser("review", help="model review and agreement"), True).set_defaults(f=cmd_review)
    r = common(sp.add_parser("revise", help="apply the agreed fixes (auto mode)"), True)
    r.add_argument("-o", "--output"); r.add_argument("--shape", action="store_true", help="also score structure before/after (EN)")
    r.add_argument("--in-place", action="store_true", help="write back to SRC (frontmatter kept, SRC copied to a .bak first)")
    r.add_argument("--passes", type=int, default=3); r.add_argument("--report", help="write an HTML report here")
    r.set_defaults(f=cmd_revise)
    s = common(sp.add_parser("shape", help="structural rarity vs the pool"))
    s.add_argument("--passes", type=int, default=3); s.add_argument("--svg", help="write violins.svg and dimensions.svg here")
    s.set_defaults(f=cmd_shape)
    d = common(sp.add_parser("diagnose", help="AI-typical structural choices"))
    d.add_argument("--passes", type=int, default=3); d.add_argument("--suggest", type=int, default=0, help="draft edits for the top N solid flags")
    d.set_defaults(f=cmd_diagnose)
    rp = common(sp.add_parser("report", help="one HTML page with all charts"), True)
    rp.add_argument("-o", "--output"); rp.add_argument("--shape", action="store_true"); rp.add_argument("--diagnose", action="store_true")
    rp.add_argument("--passes", type=int, default=3); rp.add_argument("--svg", help="also write each chart as an SVG here")
    rp.set_defaults(f=cmd_report)
    o = sp.add_parser("open", help="open FILE, - (stdin) or --text in the browser editor (starts the server)")
    o.add_argument("src", nargs="?", help="file, or - for stdin"); o.add_argument("--text"); o.add_argument("--title")
    o.add_argument("--no-browser", action="store_true"); o.add_argument("--port", type=int, default=8765)
    o.set_defaults(f=cmd_open)
    dc = sp.add_parser("docs", help="list opened documents; --cleanup DAYS for stale ones")
    dc.add_argument("--cleanup", type=int, metavar="DAYS", help="documents not opened for DAYS days (dry run unless --yes)")
    dc.add_argument("--yes", action="store_true", help="really delete (files go to the Trash)")
    dc.add_argument("--json", action="store_true"); dc.add_argument("--port", type=int, default=8765)
    dc.set_defaults(f=cmd_docs)
    md = sp.add_parser("models", help="list, add, turn on/off, set the panel or default, test (edits agents.json)")
    md.add_argument("action", nargs="?", default="list", choices=["list", "available", "add", "on", "off", "panel", "default", "rm", "test"])
    md.add_argument("args", nargs="*", help="add: RUNNER MODEL [--id ID] [--label L]; on/off/rm/default: ID; panel: ID...; test: ID... or --all")
    md.add_argument("--id"); md.add_argument("--label"); md.add_argument("--all", action="store_true")
    md.add_argument("--json", action="store_true"); md.set_defaults(f=cmd_models)
    sp.add_parser("setup", help="check CLIs and keys, add a missing key (hidden input), test the models").set_defaults(f=cmd_setup)
    a = ap.parse_args()
    if a.cmd == "info":
        a.text = a.src = None
    from prose_quorum import usage as U
    try:
        a.f(a)
    finally:
        if U.SESSION:
            err(dim("cost: " + U.line(U.SESSION)))


if __name__ == "__main__":
    main()
