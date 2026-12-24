#!/usr/bin/env python3
"""Model agreement and the auto-apply rules, in Python (the viewer's Agree/Auto logic, for the CLI).

    from prose_quorum.consensus import clusters, pick, apply_picks
    cl = clusters(runs, paragraphs)            # overlapping flags from several models, per paragraph
    picks, left = pick(cl, paragraphs, rule="agreed")
    new_paragraphs = apply_picks(paragraphs, picks)

Mirrors agreeClusters() / autoPicks() in template.html. If you change the rule here, change it there.

Rules (what may be applied without asking):
  agreed  (default; the viewer's Auto rule) at least `min_agree` models flag overlapping words,
          none says keep them, the fix has wording, the self-check does not object, the quote is
          still in the text and occurs there once (a repeated phrase does not say which one was meant).
          The fix proposed by the most models wins, then the most severe.
  strict  as agreed, and at least `min_agree` models proposed the identical change (same quote, same
          wording), so applying it gives exactly the text they agreed on.
  loose   one model is enough; still no "keep", wording required, self-check clean.
"""
if __package__ in (None, ""):  # run as a script (python prose_quorum/x.py): make the package importable
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import re

RULES = {
    "agreed": "≥N models flag the same words, none says keep, the fix has wording, the self-check is clean",
    "strict": "as agreed, and ≥N models proposed the identical rewrite",
    "loose": "any single model's fix, if nobody says keep and the self-check is clean",
}


def norm(x):
    return re.sub(r"\s+", " ", str(x)).strip()


def tidy(s):
    s = re.sub(r" {2,}", " ", s)
    return re.sub(r" ([.,;:!?])", r"\1", s).strip()


def merge_items(runs):
    """All items of all runs; identical proposals (same paragraph, quote and fix) from several models
    become one item whose `who` lists every model that proposed it."""
    out, twins = [], {}
    for r in runs:
        for it in r.get("items", []):
            who = (it.get("source") or {}).get("agent") or r.get("agent")
            key = None if it.get("fix") is None else (it["p"], norm(it["quote"]), norm(it["fix"]))
            if key and key in twins:
                if who not in twins[key]["who"]:       # one model proposing a fix twice is still one model
                    twins[key]["who"].append(who)
                continue
            it = {**it, "who": [who]}
            out.append(it)
            if key:
                twins[key] = it
    return out


def clusters(runs, paragraphs):
    """Overlapping flags per paragraph -> clusters with an agreement level: all / some / single / contested.
    A cluster where every model only says "keep" is dropped (everyone thinks it is fine)."""
    items = merge_items(runs)
    total = len({w for it in items for w in it["who"]})
    out = []
    for p, text in enumerate(paragraphs):
        here = []
        for it in items:
            if it["p"] != p:
                continue
            s = text.find(it["quote"])
            if s >= 0:
                here.append({**it, "start": s, "end": s + len(it["quote"])})
        here.sort(key=lambda i: (i["start"], -i["end"]))
        groups = []
        for it in here:
            if groups and it["start"] < groups[-1]["end"]:
                groups[-1]["items"].append(it)
                groups[-1]["end"] = max(groups[-1]["end"], it["end"])
            else:
                groups.append({"p": p, "start": it["start"], "end": it["end"], "items": [it]})
        for g in groups:
            flag, keep, fixes = set(), set(), {}
            for it in g["items"]:
                for w in it["who"]:
                    (keep if it["cat"] == "keep" else flag).add(w)
                    if it.get("fix"):
                        fixes.setdefault(norm(it["fix"]), set()).add(w)
            if not flag:
                continue
            same = max((v for v in fixes.values() if len(v) > 1), key=len, default=None)
            level = ("contested" if keep and flag else "all" if len(flag) >= total > 1
                     else "some" if len(flag) >= 2 else "single")
            out.append({**g, "text": paragraphs[p][g["start"]:g["end"]], "flag": sorted(flag), "keep": sorted(keep),
                        "same": sorted(same) if same else None, "total": total, "level": level})
    return out


# Repetition guard. Mirrors repConflicts() in template.html: same stopwords, same rule.
# "on", "up", "out" are deliberately not stopwords, so "draw on" counts as a phrase.
STOPWORDS = set((
    "a an the and or but if of to in at by for from with as is are was were be been being it its this that these those "
    "i you he she we they me my our your their his her them us not no so than then there here which who whom what when "
    "where do does did have has had will would can could should may might must also very just about into over "
    "и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по только ее её мне было вот от меня еще ещё "
    "нет о из ему теперь когда даже ну вдруг ли если уже или ни быть был него до вас нибудь опять уж вам ведь там потом себя "
    "ничего ей может они тут где есть надо ней для мы тебя их чем была сам чтоб без будто чего раз тоже себе под будет ж "
    "тогда кто этот того потому этого какой совсем ним здесь этом один почти мой тем чтобы нее неё сейчас были куда зачем "
    "всех никогда можно при два об другой хоть после над больше тот через эти нас про них какая много разве три эту моя "
    "впрочем свою этой перед иногда лучше чуть том нельзя такой им более всегда конечно всю между").split())


def _words(s):
    return re.findall(r"[^\W\d_]+", s.lower())


def _terms(s):
    """Counts of content bigrams (neither word a stopword) and content words of 5+ letters."""
    w, c = _words(s), {}
    for i, x in enumerate(w):
        if x not in STOPWORDS and len(x) >= 5:
            c[x] = c.get(x, 0) + 1
        if i and x not in STOPWORDS and w[i - 1] not in STOPWORDS:
            k = w[i - 1] + " " + x
            c[k] = c.get(k, 0) + 1
    return c


def _swap(text, it):
    i = text.find(it["quote"])
    if i < 0:
        return text
    t = text[:i] + it["fix"] + text[i + len(it["quote"]):]
    return tidy(t) if it["fix"] == "" else t


def repetition_conflicts(paragraphs, picks):
    """(kept, dropped). A pick is dropped when applying it (after the better picks of its paragraph) makes some
    phrase or content word of its own fix occur more often than before and more than once. Priority: votes, then
    severity, then the order given. Each pick is also checked alone against its paragraph."""
    kept, dropped = [], []
    order = sorted(range(len(picks)), key=lambda k: (-picks[k].get("votes", 0), -picks[k].get("sev", 1), k))
    chosen = {}
    for k in order:
        it, p = picks[k], picks[k]["p"]
        if it.get("fix") is None:
            chosen.setdefault(p, []).append(k)
            continue
        before, mine = _terms(paragraphs[p]), _terms(it["fix"])
        text = paragraphs[p]
        for j in sorted(chosen.get(p, []) + [k]):
            if picks[j].get("fix") is not None:
                text = _swap(text, picks[j])
        after = _terms(text)
        if any(after.get(t, 0) > before.get(t, 0) and after.get(t, 0) > 1 for t in mine):
            dropped.append(it)
        else:
            chosen.setdefault(p, []).append(k)
    ok = {k for v in chosen.values() for k in v}
    return [picks[k] for k in range(len(picks)) if k in ok], dropped


def pick(cl, paragraphs, rule="agreed", min_agree=2):
    """Which fixes the rule lets through, one per cluster, and why the rest were left for the author."""
    if rule not in RULES:
        raise ValueError(f"unknown rule {rule!r}; choose from {', '.join(RULES)}")
    need = 1 if rule == "loose" else min_agree
    picks, left = [], {"single": 0, "contested": 0, "noFix": 0, "selfCheck": 0, "gone": 0, "notSame": 0, "repeat": 0, "ambiguous": 0}
    for c in cl:
        if c["keep"]:
            left["contested"] += 1
            continue
        if len(c["flag"]) < need:
            left["single"] += 1
            continue
        with_fix = [i for i in c["items"] if i["cat"] != "keep" and i.get("fix") is not None]
        if not with_fix:
            left["noFix"] += 1
            continue
        clean = [i for i in with_fix if not i.get("adds") and not i.get("keeps")]
        if not clean:
            left["selfCheck"] += 1
            continue
        here = [i for i in clean if i["quote"] in paragraphs[c["p"]]]
        if not here:
            left["gone"] += 1
            continue
        here = [i for i in here if paragraphs[c["p"]].count(i["quote"]) == 1]
        if not here:                       # the phrase occurs twice: the fix could land on the wrong one
            left["ambiguous"] += 1
            continue
        votes = lambda f: len({w for i in c["items"] if i.get("fix") and norm(i["fix"]) == norm(f) for w in i["who"]})
        if rule == "strict":   # identical quote AND wording, so the models would produce the same text
            here = [i for i in here if len(i["who"]) >= min_agree]
            if not here:
                left["notSame"] += 1
                continue
        here.sort(key=lambda i: (-votes(i["fix"]), -i.get("sev", 1)))
        picks.append({**here[0], "votes": votes(here[0]["fix"]), "level": c["level"]})
    picks, dropped = repetition_conflicts(paragraphs, picks)
    left["repeat"] = len(dropped)
    return picks, left


def apply_picks(paragraphs, picks):
    """Apply picked fixes in order; a fix whose quote is no longer there is skipped (returned as skipped)."""
    pars, done, skipped = list(paragraphs), [], []
    for it in picks:
        cur = pars[it["p"]]
        i = cur.find(it["quote"])
        if i < 0:
            skipped.append(it)
            continue
        after = cur[:i] + it["fix"] + cur[i + len(it["quote"]):]
        pars[it["p"]] = tidy(after) if it["fix"] == "" else after
        done.append({**it, "before": cur, "after": pars[it["p"]]})
    return pars, done, skipped


def selftest():
    pars = ["We leverage synergy to empower teams.", "Plain sentence here."]
    mk = lambda who, q, fix, cat="ai_tone", **kw: {"p": 0, "quote": q, "fix": fix, "cat": cat, "sev": 2, "source": {"agent": who}, **kw}
    runs = [{"agent": "A", "items": [mk("A", "leverage synergy", "use")]},
            {"agent": "B", "items": [mk("B", "leverage synergy to", "use"), mk("B", "empower", "help")]},
            {"agent": "C", "items": [mk("C", "empower", None, cat="keep")]}]
    cl = clusters(runs, pars)
    lv = {c["text"]: c["level"] for c in cl}
    assert lv == {"leverage synergy to": "some", "empower": "contested"}, lv
    p, left = pick(cl, pars)
    assert len(p) == 1 and p[0]["fix"] == "use" and left["contested"] == 1, (p, left)
    assert pick(cl, pars, "strict")[1]["notSame"] == 1        # A and B quote different spans -> not the same rewrite
    new, done, _ = apply_picks(pars, p)
    assert new[0] in ("We use synergy to empower teams.", "We use empower teams."), new
    lo, _ = pick(cl, pars, "loose")
    assert len(lo) == 1
    # two fixes in one paragraph that both introduce "draw on": the higher-voted one stays
    dp = ["We lean on these ideas and rely on those methods when we write."]
    a = {"p": 0, "quote": "lean on", "fix": "also draw on", "cat": "ai_tone", "sev": 2, "votes": 2}
    b = {"p": 0, "quote": "rely on", "fix": "draw on", "cat": "ai_tone", "sev": 2, "votes": 1}
    kept, dr = repetition_conflicts(dp, [b, a])
    assert kept == [a] and dr == [b], (kept, dr)
    assert repetition_conflicts(dp, [a])[1] == [] and repetition_conflicts(dp, [b])[1] == []
    # a fix that repeats a phrase already in its paragraph is dropped alone
    own = ["Teams draw on habits. We rely on tools."]
    assert repetition_conflicts(own, [{"p": 0, "quote": "rely on", "fix": "draw on", "votes": 1}])[1]
    # a fix that only swaps one occurrence for another is fine
    assert not repetition_conflicts(own, [{"p": 0, "quote": "draw on", "fix": "draw on", "votes": 1}])[1]
    print("consensus selftest ok")


if __name__ == "__main__":
    selftest()
