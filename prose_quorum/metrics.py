#!/usr/bin/env python3
"""Deterministic prose metrics for EN/RU pages.

Usage: python3 -m prose_quorum.metrics data/mentoring.en.md data/mentoring.ru.md > out/metrics.json

Each sentence gets rule flags with character offsets, so the viewer can
highlight exactly what triggered. These are *candidates*, not verdicts:
the judge layer (annotations.*.json) decides which ones matter.
"""
if __package__ in (None, ""):  # run as a script (python prose_quorum/x.py): make the package importable
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import json
import re
import statistics
import sys
from pathlib import Path

# ---------------------------------------------------------------- patterns
# Each rule: id -> {lang: [regex, ...]}. Keep them literal and auditable.
RULES = {
    "contrast": {  # "not X but Y" / "не X, а Y"
        "en": [r"\bnot\b[^.;]{0,60}?\b(?:but|rather)\b", r"\b(?:isn't|aren't|wasn't) just\b",
               r"\brather than\b", r"\bwithout (?:turning|being|forcing)\b"],
        "ru": [r"\bне\b[^.;]{0,60}?,\s*а\b", r"\bне только\b[^.;]{0,80}?\bно и\b",
               r"\bвместо того чтобы\b", r"\bне превращая\b", r"\bне загоняя\b"],
    },
    "triad": {  # three-item lists: "X, Y, and Z"
        "en": [r"\b[\w’'-]+(?: [\w’'-]+){0,3}, [\w’'-]+(?: [\w’'-]+){0,3},? (?:and|or) [\w’'-]+"],
        "ru": [r"\b[\w-]+(?: [\w-]+){0,3}, [\w-]+(?: [\w-]+){0,3},? (?:и|или) [\w-]+"],
    },
    "intensifier": {
        "en": [r"\b(?:really|truly|deeply|genuinely|actually|simply|quite|exactly|neatly)\b"],
        "ru": [r"(?<![\w-])(?:действительно|по-настоящему|реально|очень|просто|вообще|ровно|заметно|живо[йе]?|спокойно)(?![\w-])"],
    },
    "transition": {  # sentence-initial connectors
        "en": [r"^(?:Also|However|Moreover|Furthermore|Along the way|Over time|Together|Depending on|Between meetings|Here are)\b"],
        "ru": [r"^(?:При этом|Кроме того|Однако|Со временем|По ходу дела|Вместе|В зависимости от|В то же время|Между встречами|Вот)\b"],
    },
    "colon_lead": {  # "the key is: ..." style
        "en": [r"^[^:]{3,60}:\s"],
        "ru": [r"^[^:]{3,60}:\s"],
    },
}

DASH = re.compile(r"\s[—–]\s|—")


def classify_dash(lang: str, sentence: str, pos: int) -> str:
    """Decide what one dash in a sentence is doing.

    Returns "grammatical" (required by the language, never a tell),
    "parenthetical" (aside or pivot, a candidate tell), or "list" (inside
    bold list-item leads).

    Why this matters: in Russian the dash replaces the missing "is"
    ("Москва — столица") and is often mandatory, so counting every dash as
    AI tone would punish correct Russian. In English almost every spaced em
    dash is a stylistic choice.

    Default heuristic below; refine it with your own sense of Russian usage.
    """
    before = sentence[:pos].strip()
    if lang == "ru":
        # Subject — predicate: short noun phrase before the dash, no comma.
        if "," not in before and len(before.split()) <= 4:
            return "grammatical"
        # "...— это ..." / "... — главное" read as copula too.
        after = sentence[pos + 1:].lstrip()
        if after.startswith(("это ", "главное", "тяжел")):
            return "grammatical"
    return "parenthetical"


# ---------------------------------------------------------------- parsing
_YAML_KEY = re.compile(r"""["'\w][^:]*:(?:\s|$)""")
_YAML_LINE = re.compile(r"""[ \t]|\#|-\ |["'\w][^:]*:(?:\s|$)""", re.X)


def split_frontmatter(text: str):
    """(frontmatter with its fences and the blank lines after it, the rest). The two always join back to `text`.

    Only a YAML block counts. A page that opens with a `---` rule is a page: what follows it is prose, and
    cutting at the next `---` used to drop everything in between.
    """
    lines = text.split("\n")
    if lines[0].lstrip("\ufeff").rstrip() != "---":
        return "", text
    end = next((k for k in range(1, len(lines)) if lines[k].rstrip() == "---"), None)
    inside = [l for l in lines[1:end or 1] if l.strip()]
    if end is None or not all(_YAML_LINE.match(l) for l in inside) or (inside and not any(_YAML_KEY.match(l) for l in inside)):
        return "", text
    end += 1
    while end < len(lines) and not lines[end].strip():
        end += 1
    front = "\n".join(lines[:end]) + ("\n" if end < len(lines) else "")
    return front, text[len(front):]


def strip_frontmatter(text: str) -> str:
    front, body = split_frontmatter(text)
    return body.strip() if front else text


FENCE = re.compile(r" {0,3}(`{3,}|~{3,})([^`]*)$")
LIST = re.compile(r"\s*(?:[-*+]|\d{1,3}[.)])\s")


def split_paragraphs(body: str):
    """Paragraphs of a Markdown body: blank lines separate them, except inside a fenced code block.

    A fence that is never closed is ordinary text, so one stray ``` does not turn the rest into code.
    """
    out, cur, lines, i = [], [], body.split("\n"), 0

    def flush():
        text = "\n".join(cur).strip()
        if text:
            out.append(text)
        cur.clear()

    while i < len(lines):
        m = FENCE.match(lines[i])
        if m:
            mark = m.group(1)
            close = next((k for k in range(i + 1, len(lines))
                          if len(lines[k].strip()) >= len(mark) and not lines[k].strip().strip(mark[0])), None)
            if close is not None:
                flush()
                out.append("\n".join(lines[i:close + 1]).rstrip())
                i = close + 1
                continue
        if lines[i].strip():
            cur.append(lines[i])
        else:
            flush()
        i += 1
    flush()
    return out


def kind_of(par: str) -> str:
    """heading | code | list | prose. The viewer reads this from the metrics; it does not decide again."""
    return ("heading" if par.startswith("#") else "code" if "\n" in par and FENCE.match(par.split("\n", 1)[0])
            else "list" if LIST.match(par) else "prose")


def split_sentences(par: str):
    """Yield (start, end) offsets. List items and headings are one unit."""
    if par.startswith("#"):
        yield 0, len(par)
        return
    if LIST.match(par):
        pos = 0
        for line in par.split("\n"):
            yield pos, pos + len(line)
            pos += len(line) + 1
        return
    for m in re.finditer(r".+?(?:[.!?…](?=\s|$)|$)", par, flags=re.S):
        s, e = m.start(), m.end()
        while s < e and par[s].isspace():
            s += 1
        if e > s:
            yield s, e


WORD = re.compile(r"[\w’'-]+", re.U)


def mtld(tokens, threshold=0.72):
    """Measure of Textual Lexical Diversity (McCarthy & Jarvis 2010), one pass each way."""
    def one_pass(seq):
        factors, types, count = 0.0, set(), 0
        for t in seq:
            count += 1
            types.add(t)
            if len(types) / count <= threshold:
                factors += 1
                types, count = set(), 0
        if count:
            factors += (1 - len(types) / count) / (1 - threshold)
        return len(seq) / factors if factors else float(len(seq))
    return round((one_pass(tokens) + one_pass(tokens[::-1])) / 2, 1)


def sentence_flags(lang: str, text: str):
    """Every rule hit in one sentence (or fragment), with offsets."""
    flags = []
    for rule, by_lang in RULES.items():
        for rx in by_lang.get(lang, []):
            for m in re.finditer(rx, text, flags=re.I if rule != "transition" else 0):
                flags.append({"rule": rule, "start": m.start(), "end": m.end()})
    for m in DASH.finditer(text):
        p = m.start() + (1 if text[m.start()] == " " else 0)
        flags.append({"rule": "dash_" + classify_dash(lang, text, p), "start": p, "end": p + 1})
    return flags


def rule_counts(lang: str, text: str):
    """Counts per rule for a fragment. Used to check that a fix adds no patterns."""
    counts = {}
    for f in sentence_flags(lang, text):
        if f["rule"] == "dash_grammatical":
            continue  # required by grammar, never a tell
        counts[f["rule"]] = counts.get(f["rule"], 0) + 1
    return counts


def par_counts(lang: str, par: str):
    total = {}
    for s, e in split_sentences(par):
        for r, n in rule_counts(lang, par[s:e]).items():
            total[r] = total.get(r, 0) + n
    return total


def self_check(lang: str, par: str, quote: str, fix: str):
    """What one suggestion does to the measured patterns.

    adds:  a rule count rises in the paragraph once this fix is applied (checked in
           context: a shorter sentence can fall inside a rule's window).
    keeps: a pattern in the original phrase is still in the rewrite.
    """
    start = par.find(quote)
    fixed = par[:start] + fix + par[start + len(quote):]
    b, f = par_counts(lang, par), par_counts(lang, fixed)
    adds = [{"rule": r, "before": b.get(r, 0), "after": n} for r, n in f.items() if n > b.get(r, 0)]
    q, x = rule_counts(lang, quote), rule_counts(lang, fix)
    keeps = [r for r in q if x.get(r, 0) > 0 and r not in {d["rule"] for d in adds}]
    return adds, keeps


def analyse(path: Path):
    lang = path.stem.split(".")[-1]
    body = strip_frontmatter(path.read_text())
    paragraphs = split_paragraphs(body)
    out_pars, lengths, tokens = [], [], []
    totals = {k: 0 for k in RULES} | {"dash_parenthetical": 0, "dash_grammatical": 0, "bold_lead": 0}

    for pi, par in enumerate(paragraphs):
        kind = kind_of(par)
        sents = []
        if kind == "code":          # not prose: no sentences, no words, no rule hits
            out_pars.append({"i": pi, "kind": kind, "text": par, "sentences": sents})
            continue
        for s, e in split_sentences(par):
            text = par[s:e]
            words = WORD.findall(text)
            flags = sentence_flags(lang, text)
            for f in flags:
                key = "dash_grammatical" if f["rule"] == "dash_grammatical" else \
                      "dash_parenthetical" if f["rule"].startswith("dash_") else f["rule"]
                totals[key] += 1
            if text.lstrip("- ").startswith("**"):
                totals["bold_lead"] += 1
            if kind != "heading":
                lengths.append(len(words))
                tokens += [w.lower() for w in words]
            sents.append({"s": s, "text": text, "words": len(words), "flags": flags})
        out_pars.append({"i": pi, "kind": kind, "text": par, "sentences": sents})

    n_words = len(tokens)
    per_k = lambda x: round(1000 * x / n_words, 2) if n_words else 0
    mean = statistics.mean(lengths) if lengths else 0      # only headings or code: nothing to average
    sd = statistics.pstdev(lengths) if lengths else 0
    doc = {
        "words": n_words,
        "sentences": len(lengths),
        "sent_len_mean": round(mean, 1),
        "sent_len_sd": round(sd, 1),
        "burstiness_cv": round(sd / mean, 2) if mean else 0,  # low = uniform rhythm (AI-ish)
        "mtld": mtld(tokens),
        **{f"{k}_per_1k": per_k(v) for k, v in totals.items()},
        "counts": totals,
    }
    return {"lang": lang, "file": str(path), "doc": doc, "paragraphs": out_pars}


if __name__ == "__main__":
    print(json.dumps([analyse(Path(p)) for p in sys.argv[1:]], ensure_ascii=False, indent=1))
