#!/usr/bin/env python3
"""Structural-rarity pipeline (own question set, own implementation).

  shape.py extract <file.md ...> [--agent claude]
  shape.py mirror <file.md> --agents claude,gemini-argon --n 6
  shape.py rarity --pool data/pool --k 15 --target data/mentoring.en.md --out out/shape.json
  shape.py manifest [--pool data/pool]     # record sha1 + word count of every pool page
  shape.py selftest
"""
if __package__ in (None, ""):  # run as a script (python prose_quorum/x.py): make the package importable
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import argparse
import hashlib
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent  # the checkout
QFILE = ROOT / "data" / "shape-questions.json"
FEAT_DIR = ROOT / "data" / "pool" / "features"          # Claude's answers (the original reader)
EXTRACTOR_FILE = ROOT / "data" / "pool" / "extractor.json"


def default_extractor():
    """Which agent reads structure. Answers from different readers are never mixed: each has its own folder."""
    import os
    if os.environ.get("SHAPE_EXTRACTOR"):
        return os.environ["SHAPE_EXTRACTOR"]
    return json.loads(EXTRACTOR_FILE.read_text())["agent"] if EXTRACTOR_FILE.exists() else "claude"


def feat_dir(agent=None):
    agent = agent or default_extractor()
    return FEAT_DIR if agent == "claude" else ROOT / "data" / "pool" / f"features-{agent}"


def strip_frontmatter(text):
    from prose_quorum.metrics import strip_frontmatter as sf
    return sf(text)


def questions():
    return json.loads(QFILE.read_text())


def page_text(path):
    return strip_frontmatter(Path(path).read_text(encoding="utf-8"))


def text_hash(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


# ---------- LLM helpers ----------
def parse_json_obj(text):
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S) or re.search(r"(\{.*\})", text, re.S)
    if not m:
        raise ValueError("no JSON object in the agent's answer")
    return json.loads(m.group(1))


def ask(agent, prompt, timeout=600, purpose="shape"):
    from prose_quorum.acp import ask_agent
    return ask_agent(agent, prompt, purpose=purpose, timeout=timeout)


def validate_answers(raw, qs):
    """Return (clean, problems). Every question must be answered with allowed options."""
    clean, bad = {}, []
    for q in qs:
        v = raw.get(q["id"])
        opts = q["options"]
        if q["type"] == "multi":
            if isinstance(v, str):
                v = [v]
            if isinstance(v, list) and v and all(x in opts for x in v):
                clean[q["id"]] = list(dict.fromkeys(v))
            else:
                bad.append(q["id"])
        elif q["type"] == "binary":
            if isinstance(v, bool):
                v = "yes" if v else "no"
            if v in opts:
                clean[q["id"]] = v
            else:
                bad.append(q["id"])
        else:
            if v in opts:
                clean[q["id"]] = v
            else:
                bad.append(q["id"])
    return clean, bad


def build_extract_prompt(text, qs):
    lines = []
    for q in qs:
        kind = {"multi": "choose one or more (JSON list)", "binary": "yes or no"}.get(q["type"], "choose exactly one")
        lines.append(f'- {q["id"]} ({kind}): {q["question"]} Options: {", ".join(q["options"])}')
    return ("You are annotating the STRUCTURE of a web page. Answer every question about the page below, "
            "choosing only from the listed options (exact strings). Judge structure, not quality.\n\n"
            "Questions:\n" + "\n".join(lines) +
            "\n\nReply with ONE JSON object in a ```json fence mapping every question id to its answer "
            "(a string; a list of strings for multi-choice questions). No other text.\n\n"
            "<page>\n" + text + "\n</page>")


def extract_one(path, agent=None, rep=0):
    """rep 0 is the pool's canonical extraction; rep>0 are extra independent passes (for noise estimates)."""
    text = page_text(path)
    agent = agent or default_extractor()
    fd = feat_dir(agent)
    out = fd / (f"{text_hash(text)}.json" if rep == 0 else f"{text_hash(text)}-r{rep}.json")
    if out.exists():
        return out, "cached", 0
    qs = questions()
    prompt = build_extract_prompt(text, qs)
    last = None
    for attempt in range(2):
        try:
            raw = parse_json_obj(ask(agent, prompt, purpose="shape:extract"))
        except Exception as e:
            last = f"bad JSON/call: {e}"
            continue
        clean, bad = validate_answers(raw, qs)
        if not bad:
            fd.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps({"file": str(path), "agent": agent, "answers": clean}, indent=1, ensure_ascii=False))
            return out, "ok", len(clean)
        last = f"invalid answers: {bad}"
    raise RuntimeError(f"{path}: {last}")


def cmd_extract(a):
    for f in a.files:
        out, status, n = extract_one(f, a.agent)
        print(f"{f}: {status} -> {out.name} ({n or 'n/a'} answers)")


# ---------- mirror ----------
def slug(path):
    return re.sub(r"\.(en|ru)?\.?md$", "", Path(path).name).replace(".", "-")


def make_brief(path, agent):
    prompt = ("Read the page below and write a NEUTRAL brief of it, as notes for someone who must write a new page "
              "for the same service without seeing this one. Include: who the author is (background, credentials), what "
              "service is offered, the intended audience, key facts (prices, formats, durations, process, results, "
              "named people or projects). Do NOT describe the page's structure, order, headings, tone or wording, "
              "and do not quote it.\n\nReply with a ```json fence containing an object with keys: author, service, "
              "audience, key_facts (list of strings), other (list of strings).\n\n<page>\n" + page_text(path) + "\n</page>")
    for _ in range(2):
        try:
            return parse_json_obj(ask(agent, prompt, purpose="shape:brief"))
        except Exception as e:
            err = e
    raise RuntimeError(f"brief failed: {err}")


SEEDS = ["Write it plainly and directly.", "Write it as you naturally would, with a distinctive angle.",
         "Take an unexpected approach to organising the page.", "Be warm and personal.",
         "Be concise and no-nonsense.", "Be thorough and generous with detail.",
         "Write like a thoughtful practitioner, not a marketer.", "Make it feel freshly written, avoid templates."]


def gen_page(agent, brief, i):
    prompt = ("Write the service page for this practitioner, in English, as Markdown. Use only the brief below "
              "for facts; invent no prices or results that are not in it. " + SEEDS[i % len(SEEDS)] +
              f" (variation {i + 1}). Output only the page.\n\nBrief:\n" + json.dumps(brief, indent=1, ensure_ascii=False))
    text = ask(agent, prompt, purpose="shape:mirror").strip()
    text = re.sub(r"^```(?:markdown|md)?\s*\n|\n```\s*$", "", text)
    return text


def cmd_mirror(a):
    s = slug(a.file)
    briefs = ROOT / "data" / "pool" / "briefs"
    briefs.mkdir(parents=True, exist_ok=True)
    agents = a.agents.split(",")
    bf = briefs / f"{s}.json"
    if bf.exists():
        brief = json.loads(bf.read_text())
    else:
        brief = make_brief(a.file, agents[0])
        bf.write_text(json.dumps(brief, indent=1, ensure_ascii=False))
    print(f"brief: {bf}")
    jobs = [(ag, i) for ag in agents for i in range(a.n)]

    def run(job):
        ag, i = job
        out = ROOT / "data" / "pool" / "ai" / ag / f"{s}-{i + 1}.en.md"
        if out.exists():
            return f"{out} exists"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(gen_page(ag, brief, i) + "\n")
        return f"wrote {out}"

    with ThreadPoolExecutor(max_workers=3) as ex:
        for r in ex.map(run, jobs):
            print(r)


# ---------- math ----------
def encode(answers_list, qs):
    """answers -> (matrix, column names, column dimension, column question). Style questions excluded."""
    cols, names, dims = [], [], []
    for q in qs:
        if q.get("style"):
            continue
        opts = q["options"]
        for ans in answers_list:
            pass
        if q["type"] == "ordinal":
            col = [opts.index(ans[q["id"]]) / max(len(opts) - 1, 1) for ans in answers_list]
            cols.append(col); names.append(q["id"]); dims.append(q["dimension"])
        elif q["type"] == "binary":
            cols.append([1.0 if ans[q["id"]] == "yes" else 0.0 for ans in answers_list])
            names.append(q["id"]); dims.append(q["dimension"])
        elif q["type"] == "choice":
            for o in opts:
                cols.append([1.0 if ans[q["id"]] == o else 0.0 for ans in answers_list])
                names.append(f'{q["id"]}={o}'); dims.append(q["dimension"])
        else:  # multi
            for o in opts:
                cols.append([1.0 if o in ans[q["id"]] else 0.0 for ans in answers_list])
                names.append(f'{q["id"]}={o}'); dims.append(q["dimension"])
    return np.array(cols, dtype=float).T, names, dims


def zscore(X):
    mu, sd = X.mean(0), X.std(0)
    sd = np.where(sd < 1e-9, 1.0, sd)  # constant columns carry no information
    return (X - mu) / sd, mu, sd


def knn_mean(D, k):
    """D: (m, n) distance rows; mean of k smallest per row."""
    return np.sort(D, axis=1)[:, :k].mean(1)


def pairwise(A, B):
    return np.sqrt(np.maximum(((A[:, None, :] - B[None, :, :]) ** 2).sum(-1), 0))


def pool_rarity(Z, k):
    """Leave-one-out mean distance to k NN for each pool row."""
    D = pairwise(Z, Z)
    np.fill_diagonal(D, np.inf)
    return knn_mean(D, min(k, len(Z) - 1))


def percentile(value, dist):
    return float(100.0 * (np.asarray(dist) <= value).mean())


def target_rarity(zt, Z, k):
    D = pairwise(zt[None, :], Z)
    return float(knn_mean(D, min(k, len(Z)))[0]), D[0]


def rarity_scores(Xpool, Xtargets, k, cols=None):
    """Returns (pool_pcts, target_pcts, target_dists_to_pool). cols limits to a subspace."""
    if cols is not None:
        Xpool, Xtargets = Xpool[:, cols], Xtargets[:, cols]
    Z, mu, sd = zscore(Xpool)
    kk = min(k, len(Z) - 1)
    pr = pool_rarity(Z, kk)
    pool_p = [percentile(v, pr) for v in pr]
    tp, td = [], []
    for t in Xtargets:
        r, d = target_rarity((t - mu) / sd, Z, kk)
        tp.append(percentile(r, pr)); td.append(d)
    return pool_p, tp, td


# ---------- rarity command ----------
MANIFEST_HEADER = ("# Pool manifest: one row per pool page. Features are looked up by sha1, so scoring works\n"
                   "# without the page texts (the human pages are third-party and not in the repo; see\n"
                   "# skills/pool-fetch). Rebuild with: python3 -m prose_quorum.shape manifest\n")


def read_manifest(pool):
    """{relative path: (group, sha1, words)} from <pool>/manifest.tsv, or {} when there is none."""
    mf = Path(pool) / "manifest.tsv"
    if not mf.exists():
        return {}
    rows = [l.split("\t") for l in mf.read_text(encoding="utf-8").splitlines() if l and not l.startswith("#")]
    return {r[0]: (r[1], r[2], int(r[3])) for r in rows[1:] if len(r) >= 4}


def pool_words(path):
    """Word count of a pool page: from the text when it is on disk, else from the manifest."""
    path = Path(path)
    if path.exists():
        return len(page_text(path).split())
    for pool in (path.parent.parent, path.parent.parent.parent):
        row = read_manifest(pool).get(str(path.relative_to(pool)) if path.is_relative_to(pool) else "")
        if row:
            return row[2]
    return 1


def load_pool(pool, agent=None, exclude=()):
    """Pool docs with features from one reader. `exclude`: slugs (a human page and its rewrites) left out,
    so a test text is never scored against its own original or siblings.

    Pages listed in manifest.tsv are found by the sha1 recorded there, so they count even when the text
    is absent or was re-fetched with small differences. Pages on disk that the manifest does not list
    (your own additions) are found by the hash of their text."""
    pool = Path(pool)
    fd = feat_dir(agent)
    manifest = read_manifest(pool)
    docs = [(pool / rel, g, h) for rel, (g, h, _) in manifest.items()]
    listed = set(manifest)
    docs += [(f, "human", None) for f in sorted((pool / "human").glob("*.md"))
             if str(f.relative_to(pool)) not in listed]
    docs += [(f, f.parent.name, None) for f in sorted((pool / "ai").glob("*/*.md"))
             if str(f.relative_to(pool)) not in listed]
    out, missing = [], []
    for f, g, h in docs:
        if exclude and family(f) in exclude:
            continue
        fp = fd / f"{h or text_hash(page_text(f))}.json"
        if fp.exists():
            out.append((f, g, json.loads(fp.read_text())["answers"]))
        else:
            missing.append(str(f))
    return out, missing


def cmd_manifest(a):
    """Write <pool>/manifest.tsv from the pool pages on disk."""
    pool = Path(a.pool)
    docs = [(f, "human") for f in sorted((pool / "human").glob("*.md"))]
    docs += [(f, f.parent.name) for f in sorted((pool / "ai").glob("*/*.md"))]
    if not docs:
        sys.exit(f"no pool pages under {pool}: fetch them first (skills/pool-fetch)")
    rows = [f"{f.relative_to(pool)}\t{g}\t{text_hash(page_text(f))}\t{len(page_text(f).split())}" for f, g in docs]
    (pool / "manifest.tsv").write_text(MANIFEST_HEADER + "path\tgroup\tsha1\twords\n" + "\n".join(rows) + "\n",
                                       encoding="utf-8")
    print(f"wrote {pool / 'manifest.tsv'} ({len(rows)} pages)")


def family(path):
    """data/pool/human/<slug>.en.md and data/pool/ai/<agent>/<slug>-<i>.en.md share the family <slug>."""
    name = Path(path).name.split(".")[0]
    return name if Path(path).parent.name == "human" else name.rsplit("-", 1)[0]


def pool_summary(k=15, pool="data/pool", agent=None):
    """What the viewer's rarity panel needs before any text is scored: where the pool pages themselves fall.
    The same shape as out/shape.json, with no targets. Uses only the features shipped with the repo."""
    docs, _ = load_pool(ROOT / pool, agent)
    if len(docs) < 3:
        raise ValueError("pool too small: run mirror + extract first")
    X, names, _ = encode([d[2] for d in docs], questions())
    kk = min(k, len(docs) - 1)
    groups = {}
    for (_, g, _), p in zip(docs, rarity_scores(X, X[:0], kk)[0]):
        groups.setdefault(g, []).append(round(p, 2))
    return {"k": kk, "n_features": len(names), "n_pool": len(docs), "groups": groups, "targets": [], "per_dimension": {}}


def cmd_rarity(a):
    qs = questions()
    docs, missing = load_pool(a.pool, a.agent)
    if missing:
        print(f"warning: {len(missing)} pool docs lack features (run extract): {missing[:3]}...", file=sys.stderr)
    if len(docs) < 3:
        sys.exit("pool too small (need >=3 docs with features)")
    targets = []
    for t in a.target:
        fp = feat_dir(a.agent) / f"{text_hash(page_text(t))}.json"
        if not fp.exists():
            sys.exit(f"no features for target {t}; run extract first")
        targets.append((t, json.loads(fp.read_text())["answers"]))
    X, names, dims = encode([d[2] for d in docs], qs)
    XT, _, _ = encode([t[1] for t in targets], qs)
    k = min(a.k, len(docs) - 1)
    pool_p, tp, td = rarity_scores(X, XT, k)
    groups = {}
    for (f, g, _), p in zip(docs, pool_p):
        groups.setdefault(g, []).append(round(p, 2))
    tl = []
    for (t, _), p, d in zip(targets, tp, td):
        order = np.argsort(d)[:5]
        tl.append({"file": str(t), "pct": round(p, 2),
                   "nearest": [{"file": str(docs[i][0]), "group": docs[i][1], "dist": round(float(d[i]), 3)} for i in order]})
    per_dim = {}
    for ti, (t, _) in enumerate(targets):
        per_dim[str(t)] = {}
        for dim in dict.fromkeys(dims):
            cols = [j for j, dd in enumerate(dims) if dd == dim]
            _, p, _ = rarity_scores(X, XT[ti:ti + 1], k, cols)
            per_dim[str(t)][dim] = round(p[0], 2)
    res = {"k": k, "n_features": len(names), "n_pool": len(docs), "groups": groups, "targets": tl, "per_dimension": per_dim}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(res, indent=1, ensure_ascii=False))
    for t in tl:
        print(f'{t["file"]}: rarity percentile {t["pct"]}')
    print(f"wrote {a.out}")


# ---------- selftest ----------
def page_answers(text, agent=None, n=3, start=0):
    """n independent extraction passes over one text (each cached by text hash + pass number).
    `start` picks other pass numbers, so a re-score is fresh instead of reusing cached answers."""
    import tempfile
    from prose_quorum.acp import carry_job, check_job
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "page.en.md"
        f.write_text(text)
        def one(r):
            try:
                return json.loads(Path(extract_one(f, agent, rep=r)[0]).read_text())["answers"]
            except Exception:  # noqa: BLE001 - a failed pass narrows the sample, it does not fail the score
                return None
        with ThreadPoolExecutor(n) as ex:
            answers = [a for a in ex.map(carry_job(one), range(start, start + n)) if a is not None]
    check_job()          # cancelled: say so, instead of "every pass failed"
    if not answers:
        raise RuntimeError("every extraction pass failed")
    return answers


def score_text(text, agent=None, k=15, pool="data/pool", name="working copy", n=3, exclude=()):
    """Rarity of an arbitrary text against the pool, from n independent extractions (each cached by text hash).
    One extraction is noisy: a few word swaps can move the percentile by 15+ points. pct is the median of the n
    passes; lo/hi is their range, so callers can tell a real move from noise. Used by serve.py /api/shape."""
    qs = questions()
    docs, _ = load_pool(ROOT / pool, agent, exclude)
    if len(docs) < 3:
        raise ValueError("pool too small: run mirror + extract first")
    answers = page_answers(text, agent, n)
    X, names, dims = encode([x[2] for x in docs], qs)
    XT, _, _ = encode(answers, qs)
    kk = min(k, len(docs) - 1)
    _, tp, td = rarity_scores(X, XT, kk)
    mid = int(np.argsort(tp)[len(tp) // 2])          # the median pass supplies neighbours
    order = np.argsort(td[mid])[:5]
    per = {}
    for dim in dict.fromkeys(dims):
        cols = [j for j, dd in enumerate(dims) if dd == dim]
        per[dim] = round(float(np.median(rarity_scores(X, XT, kk, cols)[1])), 2)
    return {"file": name, "pct": round(float(np.median(tp)), 2), "lo": round(float(min(tp)), 2), "hi": round(float(max(tp)), 2),
            "passes": [round(float(t), 2) for t in tp], "per_dimension": per,
            "nearest": [{"file": str(docs[i][0]), "group": docs[i][1], "dist": round(float(td[mid][i]), 3)} for i in order]}


# ---------- diagnosis: which structural choices make this page look like the AI pages ----------
def facets(q):
    """A question as yes/no facets: choice/ordinal/binary -> one facet per option ("q = o");
    multi -> one facet per option ("q includes o"), so a missing evidence kind can be flagged too."""
    return [(q["id"], o) for o in q["options"]]


def has(answers, qid, o, qtype):
    v = answers[qid]
    return o in v if qtype == "multi" else v == o


def ai_typical(h, a, n_h, n_a):
    """Is a structural choice shared by the page AI-typical? h, a: share of human / AI pool pages making
    the same choice. Flags a choice that AI pages make clearly more often than human pages and that is
    not the human norm. Thresholds are deliberately loose-but-not-noisy for a pool of ~25 human pages."""
    if n_h < 10 or n_a < 10:
        return False
    return a - h >= 0.25 and h <= 0.4


def diagnose_text(text, agent=None, pool="data/pool", n=3, k_near=7, exclude=()):
    """For every structural choice the page makes, compare how often human vs AI pool pages make it.
    Returns the AI-typical choices, each with the human-typical alternative and evidence from
    the page's nearest human neighbours and from the paired rewrites (human page -> AI mirror)."""
    # format_length is not a choice to diagnose, and the mirrors run about half the length of the human pages
    qs = [q for q in questions() if not q.get("style") and q["id"] != "format_length"]
    docs, _ = load_pool(ROOT / pool, agent, exclude)
    passes = page_answers(text, agent, n)
    logw = np.log([max(pool_words(d[0]), 1) for d in docs])
    human = [d for d in docs if d[1] == "human"]
    ai = [d for d in docs if d[1] != "human"]
    if len(human) < 10 or len(ai) < 10:
        raise ValueError("pool too small: run mirror + extract first")
    # nearest human pages to the page, in the same feature space rarity uses (median pass)
    Xh, _, _ = encode([d[2] for d in human], qs)
    XT, _, _ = encode(passes, qs)
    Z, mu, sd = zscore(Xh)
    zt = (XT - mu) / sd
    dist = np.sqrt(((Z[None, :, :] - zt[:, None, :]) ** 2).sum(-1)).mean(0)
    near = [human[i] for i in np.argsort(dist)[:k_near]]
    # paired rewrites: data/pool/ai/<agent>/<slug>-<i>.en.md mirrors data/pool/human/<slug>.en.md
    hs = {d[0].name.split(".")[0]: d[2] for d in human}
    pairs = [(hs[d[0].name.split(".")[0].rsplit("-", 1)[0]], d[2]) for d in ai if d[0].name.split(".")[0].rsplit("-", 1)[0] in hs]
    flags = []
    for q in qs:
        for qid, o in facets(q):
            votes = sum(has(a, qid, o, q["type"]) for a in passes)
            if votes * 2 <= len(passes):          # the page does not make this choice (majority of passes)
                continue
            h = sum(has(d[2], qid, o, q["type"]) for d in human) / len(human)
            a = sum(has(d[2], qid, o, q["type"]) for d in ai) / len(ai)
            if not ai_typical(h, a, len(human), len(ai)):
                continue
            alt = []
            if q["type"] != "multi":   # human-typical alternatives to this answer
                for o2 in q["options"]:
                    if o2 == o:
                        continue
                    h2 = sum(d[2][qid] == o2 for d in human) / len(human)
                    a2 = sum(d[2][qid] == o2 for d in ai) / len(ai)
                    if h2 >= 0.2 and h2 > a2:
                        alt.append({"value": o2, "human": round(h2, 2), "ai": round(a2, 2)})
                alt.sort(key=lambda x: x["ai"] - x["human"])
            fv = np.array([float(has(d[2], qid, o, q["type"])) for d in docs])
            r = float(np.corrcoef(fv, logw)[0, 1]) if fv.std() > 0 else 0.0
            changed = [(hp, mp) for hp, mp in pairs if not has(hp, qid, o, q["type"])]
            flags.append({
                "qid": qid, "dimension": q["dimension"], "question": q["question"], "type": q["type"], "value": o,
                "stable": votes == len(passes), "votes": votes, "passes": len(passes),
                "human": round(h, 2), "ai": round(a, 2), "gap": round(a - h, 2), "alternatives": alt[:3],
                "near_human": sum(has(d[2], qid, o, q["type"]) for d in near), "n_near": len(near),
                "length_r": round(r, 2), "length_linked": abs(r) >= 0.35,
                "pairs_turned": sum(has(mp, qid, o, q["type"]) for _, mp in changed), "pairs_open": len(changed)})
    flags.sort(key=lambda f: (f["length_linked"], -f["stable"], -f["gap"]))
    return {"flags": flags, "n_human": len(human), "n_ai": len(ai), "passes": len(passes),
            "near": [str(d[0]) for d in near]}


def suggest_structural_edit(paragraphs, flag, agent="claude"):
    """Draft ONE structural edit that moves the page off an AI-typical choice, reusing the author's sentences."""
    alts = ", ".join(a["value"] for a in flag.get("alternatives", [])) or "whatever a human writer would more often do"
    numbered = "\n\n".join(f"[{i + 1}] {t}" for i, t in enumerate(paragraphs) if t.strip())
    want = (f'the page answers "{flag["value"]}" ' + ("(it includes this)" if flag["type"] == "multi" else "")
            + f'; human pages more often answer: {alts}')
    prompt = ("You are a structural editor. A structure question about this page:\n"
              f'  {flag["question"]}\n  Currently {want}.\n'
              f'  In our pool, {round(flag["ai"] * 100)}% of AI-written pages make the current choice vs {round(flag["human"] * 100)}% of human-written ones.\n\n'
              "Propose ONE structural edit that changes this answer. Rules:\n"
              "- Structure only: order, grouping, what opens or closes the page, what is cut, where an example sits. Do not polish wording.\n"
              "- Reuse the author's own sentences; you may cut, move, merge or split them. Add at most one short bridging sentence, and only if the edit breaks without it.\n"
              "- Never invent facts, examples, people or claims. If the change needs content only the author has, say so in `needs` and leave that part out.\n"
              "- Touch as few paragraphs as possible.\n\n"
              "Reply with ONE JSON object in a ```json fence: "
              '{"plan": "<one or two sentences: what to change and why>", '
              '"edits": [{"p": <paragraph number>, "after": "<full new text of that paragraph; empty string to remove it>"}], '
              '"needs": "<what only the author can supply, or empty>"}\n\n'
              "<page>\n" + numbered + "\n</page>")
    out = parse_json_obj(ask(agent, prompt, purpose="structure:suggest"))
    n = len(paragraphs)
    edits = [{"p": int(e["p"]), "after": str(e.get("after", ""))} for e in out.get("edits", [])
             if isinstance(e, dict) and str(e.get("p", "")).isdigit() and 1 <= int(e["p"]) <= n]
    return {"plan": str(out.get("plan", ""))[:600], "edits": edits, "needs": str(out.get("needs", ""))[:400]}


def cmd_selftest(_):
    rng = np.random.default_rng(0)
    # encoder check on a tiny hand-made question set
    qs = [{"id": "c", "dimension": "d1", "type": "choice", "options": ["a", "b", "c"]},
          {"id": "b", "dimension": "d1", "type": "binary", "options": ["yes", "no"]},
          {"id": "o", "dimension": "d2", "type": "ordinal", "options": ["lo", "mid", "hi"]},
          {"id": "m", "dimension": "d2", "type": "multi", "options": ["x", "y"]},
          {"id": "s", "dimension": "writing_style", "type": "choice", "options": ["p", "q"], "style": True}]
    ans = [{"c": "b", "b": "yes", "o": "hi", "m": ["x", "y"], "s": "p"}]
    M, names, dims = encode(ans, qs)
    assert M.shape == (1, 3 + 1 + 1 + 2) and list(M[0]) == [0, 1, 0, 1, 1, 1, 1], M
    assert not any(n.startswith("s") for n in names), "style must be excluded"
    # dense cluster + scattered points
    n_feat = 30
    center = rng.integers(0, 2, n_feat).astype(float)
    dense = np.array([np.where(rng.random(n_feat) < 0.05, 1 - center, center) for _ in range(60)])
    scattered = rng.integers(0, 2, (10, n_feat)).astype(float)
    pool = np.vstack([dense, scattered])
    pp, _, _ = rarity_scores(pool, dense[:1], k=10)
    dense_p, scat_p = np.mean(pp[:60]), np.mean(pp[60:])
    assert scat_p > dense_p + 30, (dense_p, scat_p)
    # held-out targets vs the dense pool
    new_dense = np.array([np.where(rng.random(n_feat) < 0.05, 1 - center, center) for _ in range(5)])
    new_scat = rng.integers(0, 2, (5, n_feat)).astype(float)
    _, tp, _ = rarity_scores(dense, np.vstack([new_dense, new_scat]), k=10)
    assert np.mean(tp[5:]) > 90 and np.mean(tp[:5]) < 80, tp
    # k clamps to pool size
    pp2, _, _ = rarity_scores(dense[:4], new_scat[:1], k=15)
    assert len(pp2) == 4
    assert percentile(1.0, [0, 1, 2, 3]) == 50.0
    print(f"selftest ok: dense mean pct {dense_p:.1f}, scattered mean pct {scat_p:.1f}, "
          f"held-out dense {np.mean(tp[:5]):.1f}, held-out scattered {np.mean(tp[5:]):.1f}")


def main():
    p = argparse.ArgumentParser()
    sp = p.add_subparsers(dest="cmd", required=True)
    e = sp.add_parser("extract"); e.add_argument("files", nargs="+"); e.add_argument("--agent"); e.set_defaults(f=cmd_extract)
    m = sp.add_parser("mirror"); m.add_argument("file"); m.add_argument("--agents", default="claude")
    m.add_argument("--n", type=int, default=6); m.set_defaults(f=cmd_mirror)
    r = sp.add_parser("rarity"); r.add_argument("--pool", default="data/pool"); r.add_argument("--k", type=int, default=15)
    r.add_argument("--target", action="append", default=[]); r.add_argument("--out", default="out/shape.json"); r.add_argument("--agent")
    r.set_defaults(f=cmd_rarity)
    mf = sp.add_parser("manifest"); mf.add_argument("--pool", default="data/pool"); mf.set_defaults(f=cmd_manifest)
    t = sp.add_parser("selftest"); t.set_defaults(f=cmd_selftest)
    a = p.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
