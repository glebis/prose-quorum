#!/usr/bin/env python3
"""Merge metrics + judge annotations into one self-contained HTML viewer.

python3 -m prose_quorum.build [file.lang.md ...]  ->  out/mentoring-lens.html

Also builds the "after" state: every suggested fix applied (same selection
rule as Clean mode), written to out/clean/*.md and measured with the same
metrics.analyse(), so before/after numbers come from identical code.
"""
if __package__ in (None, ""):  # run as a script (python prose_quorum/x.py): make the package importable
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import json
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent  # the checkout
from prose_quorum.metrics import analyse, self_check  # noqa: E402


def apply_fixes(text, items):
    """Same rule as the viewer: by start, longest first, skip overlaps."""
    fixes = sorted((i for i in items if i.get("fix") is not None),
                   key=lambda i: (i["_start"], -len(i["quote"])))
    out, pos = [], 0
    for f in fixes:
        if f["_start"] < pos:
            continue
        out += [text[pos:f["_start"]], f["fix"]]
        pos = f["_start"] + len(f["quote"])
    out.append(text[pos:])
    return "".join(out)


def payload(files, doc_id, with_annotations=True, write=True):
    """Everything the viewer needs for one document (one file per language).

    with_annotations=True is the mentoring build: hand-written annotations, out/metrics.json and out/clean/*.md
    are written. False is a store document: the annotation categories with no items, nothing written to out/;
    "after" equals the text because no fixes apply. write=False renders the same payload without touching
    out/ (serve.py uses it for `/`, which must not rewrite build artifacts on a page load).
    """
    files = [Path(f) for f in files]
    metrics = [analyse(f) for f in files]
    by_lang = {d["lang"]: d for d in metrics}
    ann = json.loads((root / "data/annotations.json").read_text())
    if with_annotations:
        if write:
            (root / "out").mkdir(exist_ok=True)
            (root / "out/metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=1))
        skipped = [a for a in ann["items"] if a["lang"] not in by_lang]
        ann["items"] = [a for a in ann["items"] if a["lang"] in by_lang]
        if skipped and write:
            print(f"  ({len(skipped)} annotation(s) for other languages left out)")
    else:
        ann["items"] = []

    # ---- locate every quote; fail loudly if the text moved
    missing = []
    for a in ann["items"]:
        par = by_lang[a["lang"]]["paragraphs"][a["p"]]["text"]
        a["_start"] = par.find(a["quote"])
        if a["_start"] < 0:
            missing.append(f'{a["id"]}: quote not found in {a["lang"]} paragraph {a["p"]}')
    if missing:
        sys.exit("\n".join(missing))

    # ---- after state
    after = {}
    with tempfile.TemporaryDirectory() as tmp:
        clean_dir = root / "out/clean" if with_annotations and write else Path(tmp)
        clean_dir.mkdir(parents=True, exist_ok=True)
        for lang, doc in by_lang.items():
            pars = []
            for p in doc["paragraphs"]:
                items = [a for a in ann["items"] if a["lang"] == lang and a["p"] == p["i"]]
                pars.append(apply_fixes(p["text"], items).strip())
            path = clean_dir / f"{doc_id}.{lang}.md"
            path.write_text("\n\n".join(x for x in pars if x) + "\n")
            after[lang] = analyse(path)["doc"]

    # ---- self-check: what does each suggestion do to the patterns we measure? (metrics.self_check)
    adds_n = keeps_n = 0
    for a in ann["items"]:
        a.pop("_start", None)
        if not a.get("fix"):
            continue
        adds, keeps = self_check(a["lang"], by_lang[a["lang"]]["paragraphs"][a["p"]]["text"], a["quote"], a["fix"])
        if adds:
            a["adds"] = adds
            adds_n += 1
            if write:
                print(f'  ! {a["id"]} adds ' + ", ".join(f'{d["rule"]} {d["before"]}->{d["after"]}' for d in adds))
        if keeps:
            a["keeps"] = keeps
            keeps_n += 1
            if write:
                print(f'  ~ {a["id"]} keeps ' + ", ".join(keeps))
    if with_annotations and write:
        print(f"  {adds_n} suggestion(s) add a pattern, {keeps_n} keep one")
    return {"doc": doc_id, "metrics": metrics, "after": after, "annotations": ann, "meta": None}


def render(data):
    """The viewer HTML with the payload baked in.

    `<` is written as \\u003c: the payload sits inside a <script> element, and the text may contain `</script>`."""
    blob = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return (root / "web/template.html").read_text().replace("/*__UI__*/", (root / "web/ui.css").read_text()).replace("/*__DATA__*/null", blob)


if __name__ == "__main__":
    # Any set of languages: python3 -m prose_quorum.build data/mentoring.en.md  (one)
    #                      python3 -m prose_quorum.build                        (default pair)
    files = [Path(a) for a in sys.argv[1:]] or [root / "data/mentoring.en.md", root / "data/mentoring.ru.md"]
    data = payload(files, files[0].stem.split(".")[0])  # mentoring.en.md -> mentoring
    (root / "out/mentoring-lens.html").write_text(render(data))
    print("wrote out/mentoring-lens.html,", len(data["annotations"]["items"]), "annotations")
    for lang in data["after"]:
        b, a = next(m for m in data["metrics"] if m["lang"] == lang)["doc"], data["after"][lang]
        print(f"  {lang}: triads {b['triad_per_1k']} -> {a['triad_per_1k']}, "
              f"intensifiers {b['intensifier_per_1k']} -> {a['intensifier_per_1k']}, "
              f"cv {b['burstiness_cv']} -> {a['burstiness_cv']}")
