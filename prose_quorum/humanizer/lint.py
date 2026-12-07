"""humanizer-ru's deterministic linter, wrapped for prose-quorum.

Upstream (`upstream/scripts/lint.py`, MIT, pinned commit recorded in README.md)
is line-oriented: it reports `(kind, line_number, rule, excerpt)` against the
whole file it was given. The editor is paragraph-oriented and needs character
offsets inside one paragraph, so this wrapper runs upstream `lint()` **once over
the whole text** and maps each finding back onto the paragraph it came from.

Running it once is not an optimisation. Several upstream rules are defined over
the whole document and are meaningless per paragraph: `38 абзацы под копирку`
needs five paragraphs before it can fire at all, `33 повтор глагола` compares
adjacent sentences, and the rhythm rules need eight sentences. Linting paragraph
by paragraph silently disabled them.

Nothing here changes a rule. The only additions are the mapping back onto
paragraphs, a `fix: None` contract (the linter finds, the author fixes), and
short verdict labels.
"""
import importlib.util
import re
import sys
import unicodedata
from bisect import bisect_left, bisect_right
from pathlib import Path

HERE = Path(__file__).parent
UPSTREAM = HERE / "upstream/scripts/lint.py"

# Paragraph splitting mirrors metrics.analyse, so a finding's `p` is the same
# paragraph index the galley and the metrics table use. Only used when the caller
# hands over one string; the editor sends its paragraph array and that array is
# authoritative, because re-splitting on blank lines can only disagree with it.
PAR_SPLIT = re.compile(r"\n\s*\n")

def _load():
    if not UPSTREAM.exists():
        raise FileNotFoundError(
            f"{UPSTREAM} missing — run `git submodule update --init` (see humanizer/README.md)")
    spec = importlib.util.spec_from_file_location("humanizer_upstream", UPSTREAM)
    mod = importlib.util.module_from_spec(spec)
    # Executing a file loader writes `scripts/__pycache__` next to upstream's source, inside the
    # submodule, which leaves the checkout dirty for anyone who runs the tests. Import it without
    # touching the submodule: it is a vendored copy, not ours to litter.
    was, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = was
    return mod


try:
    UP = _load()
    AVAILABLE = True
    REASONS = ""
except Exception as e:  # noqa: BLE001 — a missing submodule must not break the server
    UP = None
    AVAILABLE = False
    REASONS = f"{type(e).__name__}: {e}"[:200]

# What upstream masks before matching, and what this wrapper must mask identically or it anchors into
# text upstream never looked at. Taken from upstream's own patterns (not copied) so the two cannot
# drift apart. `class A` rules really do match inside URLs — upstream says so at its `raw` pass — and
# the zero-width rule reads them too, so URL masking applies only to the other rules.
CODE_MASK = UP.CODE_STRIP if UP else re.compile(r"```.*?```|`[^`\n]+`", re.S)
STRIP_ALL = UP.STRIP if UP else re.compile(r"```.*?```|`[^`\n]+`|https?://\S+", re.S)
URL_MASK = re.compile(r"https?://\S+", re.S)
# Upstream blanks a leading markdown marker before scanning a line ("маркеры не прозаические
# знаки"): without this the math-sign rule anchored the `+` or `>` of a list item instead of the
# `+` upstream found in the sentence. Blanked rather than removed, so offsets stay aligned.
# `\s` cannot be used here: this regex is applied with `(?m)` to the whole text, so `\s` matches the
# line's own newline and `"+"` on its own line swallowed the break, joining two lines upstream scans
# separately. Upstream runs it per line (via `splitlines`, so no trailing newline is present), and
# `[^\S\n]` is the only way to say "horizontal whitespace" here.
LIST_MARK = re.compile(r"(?m)^[^\S\n\r\v\f\x1c-\x1e\x85\u2028\u2029]*[>+*][^\S\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")


# --- rule families -------------------------------------------------------------------------
# Read off upstream's own tables rather than off name prefixes: `19 ` and `33 ` are easy, but a
# phrase from WARN_PHRASES («по сути», «ключев») is vocabulary and must not land in `marker`
# alongside an emoji. `test_detect.py` pins these against upstream so a rename fails loudly.
POSITIONAL_EXTRA = {"формальное открытие"}   # about shape, but measured by the rhythm rules
SIGNALS = {
    "length": {"ритм монотонный", "ритм без коротких"},
    "paragraph": {"38 абзацы под копирку"},
    "list": {"38 списки по три"},
}
POSITIONAL_RULES = set().union(*SIGNALS.values()) | POSITIONAL_EXTRA
LEXICAL_RULES = {"19 каскад смягчений", "33 повтор глагола"}


def _family(rule: str) -> str:
    """Which side of the text a finding is about: its words, its shape, or a specific mark.

    A `marker` is a local, countable sign — an emoji, a colon lead-in, a rule line. Those are the
    weakest evidence of a flattened text, which is why `_over_corrected` refuses a text carrying
    one. A phrase from upstream's WARN_PHRASES list is vocabulary, so it is `lexical`; the list is
    long and open-ended, which is why membership is the test rather than an enumerated set.
    """
    if rule in POSITIONAL_RULES or rule.startswith("ритм"):
        return "positional"
    if rule in LEXICAL_RULES or rule in _warn_phrases() or rule.startswith(("19 ", "33 ")):
        return "lexical"
    return "marker"


def _signal(rule: str):
    """The measured property behind a positional rule, or None.

    Only three properties are distinct enough to count as separate evidence: sentence length,
    paragraph shape, list shape. Anything else (an opening rule, a marker) returns None and does not
    contribute, or a single measurement would report itself as a consensus.
    """
    if rule.startswith("ритм"):
        return "length"
    for name, rules in SIGNALS.items():
        if rule in rules:
            return name
    return None


def _warn_phrases() -> set:
    return {p for p in getattr(UP, "WARN_PHRASES", ()) if p}


def verdict(errors: int, warnings: int) -> tuple:
    """Upstream's severity scale, with errors*3 + warnings, and one floor.

    Upstream's own CLI exits 1 on any ERROR but can still label a single one
    "clean" (score 3). A hard ban is never a clean text, so the floor keeps the
    label agreeing with the gate.
    """
    score = errors * 3 + warnings
    label = "clean" if score <= 3 else "review" if score <= 10 else "rewrite"
    if errors and label == "clean":
        label = "review"
    return score, label


# --- anchoring -----------------------------------------------------------------------------
# `str.splitlines()` breaks on more than "\n" — a form feed or U+2028 is a line break to upstream's
# `for i, line in enumerate(...)` and not to a `\n` counter, which shifted every line number on a
# document pasted with any of them.
LINE_BREAKS = "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"
BOM = "\ufeff"


def _rule_regex(rule: str):
    """The regex behind one upstream rule name, for anchoring when the excerpt is trimmed."""
    for name, rx in list(UP.ERRORS) + list(getattr(UP, "ARTIFACTS", ())):
        if name == rule:
            return rx
    return {"34 разделитель в теле": re.compile(UP.HR_LINE.pattern, re.M),
            "двоеточие-подводка": UP.COLON_REVEAL,
            "21 эмодзи": UP.WARN_EMOJI,
            "B символ нулевой ширины": UP.ZERO_WIDTH}.get(rule)


def _reads_raw(rule: str) -> bool:
    """Upstream's `raw` pass rules (copy-paste artifacts and zero-width marks) see links; others do not."""
    return rule.startswith(("A ", "B "))


def _apply(text: str, edits: list) -> tuple:
    """Apply (start, end, replacement) edits left to right; return the text and maps both ways.

    The map back is what makes anchoring honest: a match is found in the text upstream matched, then
    every offset of it is translated into the paragraph's own coordinates, so the span can include
    whitespace upstream synthesised (a list marker became two spaces) or skip text upstream removed
    (a code span). Recording "regions to avoid" instead — which is what this used to do — rejects
    legitimate matches that touch a rewritten character: `+ + y` has one real math sign, and the
    space before it came from the marker.

    `to_view` is the inverse, and it exists for a different reason: searching must happen *inside
    one line*, because upstream matches line by line and a line-bounded pattern handed more text
    matches across a break. Handing `finditer` paragraph offsets would seek into the wrong place
    (an earlier removal shifts everything), so the line is translated into view coordinates first.
    """
    if not edits:
        return text, (lambda i, end=False: i), (lambda i, end=False: i)
    parts, marks, at, pos = [], [], 0, 0
    for a, b, rep in edits:
        parts.append(text[pos:a])
        at += a - pos
        parts.append(rep)
        marks.append((at, at + len(rep), a, b))
        at += len(rep)
        pos = b
    parts.append(text[pos:])
    out = "".join(parts)
    starts = [m[0] for m in marks]
    orig_starts = [m[2] for m in marks]

    def to_orig(i: int, end: bool = False) -> int:
        r"""A view offset as a paragraph offset. `end` says which end of a span it is.

        Two ambiguities have to be resolved, and both are load-bearing:

        * Several removals can share one view offset — ``—`a``b`—`` loses both code spans at the same
          point, so the second dash's start is the *last* deletion's end (`b`) while its end is the
          *first* deletion's start (`a`). Answering from `bisect_left` alone gave the first one for
          both, so the second dash anchored at the start of the code span it was standing next to.
          For a start, taking every pure deletion at that offset is what "resume after the removed
          text" means; for an end it is the opposite.
        * A replacement can be shorter than what it replaced: the list marker `"   + "` becomes
          `"  "`, so a view position inside it does not correspond to the same offset from the left.
          Right-aligning (measure from the replacement's end) is what keeps `"  + + y"` on the second
          plus, the one upstream actually flagged; left-aligning selected both pluses and the space
          between them.

        `bisect_left` rather than `bisect_right`: with two adjacent edits the right-hand bisect
        answered from the *later* one, so the end of an earlier removal mapped to the far side of the
        second one.
        """
        k = bisect_left(starts, i)
        if k < len(marks) and marks[k][0] == i:
            last = k
            while last + 1 < len(marks) and marks[last + 1][0] == i:
                last += 1
            if end:
                return marks[k][2]                     # stop before the removed text
            # resume after every pure deletion at this offset, and at the start of any replacement
            return marks[last][3] if marks[last][0] == marks[last][1] else marks[k][2]
        k -= 1
        if k < 0:
            return i
        cs, ce, a, b = marks[k]
        if i < ce:
            return max(a, b - (ce - i))   # inside the replacement: measure from its end
        if i == ce:
            return b
        return i + (b - ce)               # past it: shift by the length this edit added or removed

    def to_view(j: int, end: bool = False) -> int:
        """A paragraph offset as a view offset. Used to translate a line's bounds.

        The exact inverse of `to_orig`, right alignment included, so a line whose ends touch a
        rewritten region is searched over the whole rewritten region rather than half of it.
        """
        k = bisect_left(orig_starts, j)
        if k < len(marks) and marks[k][2] == j:
            return marks[k][0]
        k -= 1
        if k < 0:
            return j
        cs, ce, a, b = marks[k]
        if j < b:
            return min(ce, max(cs, ce - (b - j)))
        if j == b:
            return ce
        return j + (ce - b)

    return out, to_orig, to_view


def _doc_view(joined: str, reads_raw: bool) -> tuple:
    r"""Upstream's transformed document, plus maps between it and the joined text.

    Upstream transforms the **whole document** before it matches, and the wrapper has to match the
    same text or it anchors into prose upstream never looked at:

    * a leading BOM is stripped — but only the document's, so a BOM in a later paragraph survives as
      the zero-width character upstream reports;
    * code spans (and, for the prose rules, URLs) are **removed**, not blanked: the replacement is
      `"\n" * count("\n")`. Blanking with spaces manufactured matches — ``x`a`+ y`` became `x   + y`,
      which the math-sign rule matches;
    * a leading markdown marker is rewritten to two spaces, on the *cleaned* lines, because upstream
      strips URLs first and so `https://x.ru + 2 + 2` reaches the marker regex as ` + 2 + 2`.

    Whole document, not paragraph by paragraph, because a code fence is a *pair* of ```` ``` ````
    delimiters and `CODE_STRIP`'s non-greedy match pairs an opening fence with a closing one across a
    blank line. Stripping per paragraph left the fence's content in place, so upstream reported a
    math sign this wrapper then had no span for.

    Computed once per rule class and cached: doing it per paragraph made the transform quadratic in
    document length, which is worse than the bug it fixed (4000 one-line paragraphs took 16x the time
    of 1000).
    """
    skip = len(joined) - len(joined.lstrip(BOM))
    text = joined[skip:]
    rx = CODE_MASK if reads_raw else STRIP_ALL
    edits = [(m.start(), m.end(), "\n" * m.group(0).count("\n")) for m in rx.finditer(text)]
    if edits:
        text, to_orig, to_view = _apply(text, edits)
    else:
        to_orig, to_view = (lambda i, end=False: i), (lambda i, end=False: i)
    if not reads_raw:
        edits, at = [], 0
        for line in text.splitlines(keepends=True):
            m = LIST_MARK.match(line)
            if m:
                edits.append((at + m.start(), at + m.end(), "  "))
            at += len(line)
        if edits:
            text, back, fwd = _apply(text, edits)
            to_orig, to_view = ((lambda i, end=False, b=back, g=to_orig: g(b(i, end), end)),
                                (lambda i, end=False, f=fwd, g=to_view: f(g(i, end), end)))
    # Paragraph offsets are `joined` offsets, so a paragraph boundary has to lose the BOM shift before
    # it can be translated into the stripped text, and gain it back on the way home.
    return text, to_orig, to_view, skip


def _para_view(doc: tuple, a: int, b: int) -> tuple:
    """One paragraph's slice of the document view, with maps to and from the paragraph's offsets."""
    text, to_orig, to_view, skip = doc
    vlo, vhi = to_view(a - skip), to_view(b - skip, True)
    vlo, vhi = max(0, min(vlo, len(text))), max(0, min(vhi, len(text)))
    if vhi < vlo:
        vlo, vhi = vhi, vlo

    def piece_to_par(i: int, end: bool = False) -> int:
        return to_orig(vlo + i, end) + skip - a

    def par_to_piece(j: int, end: bool = False) -> int:
        return max(0, min(to_view(a - skip + j, end) - vlo, vhi - vlo))

    return text[vlo:vhi], piece_to_par, par_to_piece


def _ignore_case(needle: str):
    """A regex that finds `needle` in the paragraph without changing the paragraph's length.

    Searching a lowercased copy is what this used to do, and it is wrong for exactly one reason:
    lowercasing can change length (`"İ".lower()` is `"i̇"`, two code points), so a position found in
    the copy is not a position in the original and the finding anchored one character left of the
    phrase it named. Case-insensitive matching on the original cannot drift.
    """
    return re.compile(r"(?i)" + re.escape(needle))


def _locate(par: str, view: tuple, rule: str, excerpt: str, used, lo: int, hi: int,
            dead: set, from_at: int = 0):
    """Find this finding inside its own line: (start, end) or None.

    `lo`/`hi` are the line's bounds inside the paragraph, and searching only there is not an
    optimisation — upstream matches line by line, so a rule whose pattern is line-bounded can
    match *across* a line break if given the whole paragraph («не просто курс.\nЭто сообщество.
    А тут не только…» anchored one finding to two paragraphs' worth of text, and moved the cursor
    past the real match).

    `view` is `(text, to_orig)` from `_view`: the paragraph as upstream transformed it, plus the map
    back. The rule's regex runs on that text, so it finds exactly what upstream found, and each match
    is translated into the paragraph's coordinates afterwards. `dead` records the strategies that
    already failed for this (paragraph, rule, line), so a rule with no anchor in the line does not
    rescan the whole paragraph for every one of its findings.

    Order matters, and it is not the obvious one. Upstream's `excerpt` is a
    *context window*, not the offending span: for a hard ban it is ±25 characters
    around the match, and for a marker phrase it is the first 70 characters of
    the line. Taking the excerpt first would anchor a dash in the middle of a
    sentence to the start of the paragraph, and a marker phrase deep in a long
    line to its first word. So:

    1. the rule's own regex, when it has one (hard bans, positional checks, emoji, zero-width);
    2. the rule name itself, which for marker phrases *is* the phrase to find;
    3. the excerpt, as a last resort;
    4. nothing — reported at document level, which is honest for the rules that
       describe a whole text and cannot be pointed at one paragraph.

    Each step skips spans already used by an earlier finding of the same rule.
    """
    text, to_orig, to_view = view

    def free(span):
        return span not in used

    # Searching is bounded to this line, in view coordinates. Upstream matches line by line, and a
    # line-bounded pattern handed the whole paragraph matches across a line break — and a match then
    # rejected for crossing lines has already consumed the characters a valid next-line match needed
    # (`не просто курс.\nЭто не только дом, а крепость…` lost the second finding's anchor that way).
    start = max(to_view(lo), to_view(from_at))
    stop = to_view(hi, True)
    if stop < start:
        start, stop = stop, start

    def inside(span):
        return span[0] >= lo and span[1] <= hi and span[1] > span[0] and span[0] >= from_at

    rx = _rule_regex(rule)
    if rx is not None and "rx" not in dead:
        for m in rx.finditer(text, start, stop):
            if m.end() <= m.start():
                continue
            span = (to_orig(m.start()), to_orig(m.end(), True))
            if inside(span) and free(span):
                return span
        if from_at <= lo:
            dead.add("rx")
    # Steps 2 and 3 search the view too, and translate — not the paragraph. Searching `par` re-found
    # a marker phrase inside a URL that upstream had removed, so a `ключев` hit anchored into the
    # link and the click selected text the linter never flagged.
    if len(rule) >= 4 and "name" not in dead:
        # case-insensitive on the view, not a lowercased copy: `"İ".lower()` is two code points, so a
        # position found in that copy is not a position here and the finding anchored one character
        # to the left of the phrase it named.
        for m in _ignore_case(rule).finditer(text, start, stop):
            span = (to_orig(m.start()), to_orig(m.end(), True))
            if inside(span) and free(span):
                return span
        dead.add("name")
    if excerpt and 3 <= len(excerpt) and "excerpt" not in dead:
        # the excerpt is upstream's context window, taken from the view, so it is matched in the view
        at = text.find(excerpt, start, stop)
        while 0 <= at:
            span = (to_orig(at), to_orig(at + len(excerpt), True))
            if inside(span) and free(span):
                return span
            at = text.find(excerpt, at + 1, stop)
        dead.add("excerpt")
    return None

def _word_end(par: str, at: int) -> int:
    r"""Extend a span that stopped inside a word to the end of that word.

    Upstream's negative-parallelism regex ends on a single character (`а\s+\S`), so its match stops
    mid-word — «не просто город, а с». Selecting that is technically right and reads as a bug, so
    the span is grown to the word boundary.

    Only a span whose last character is a letter or digit is grown: that is the only case where the
    match stopped *inside* a word. Growing an unconditionally-`alnum` run from any span end also
    swallowed the next word when the match ended on a space (a math sign `+ ` took the `3` after
    it), which selected prose the rule never pointed at.
    """
    def word_char(ch: str) -> bool:
        # A combining mark belongs to the word it sits on, and `unicodedata.combining` is not enough
        # to say so: it reports a combining *class*, and the class is 0 for marks that still bind —
        # the grapheme joiner U+034F, for instance. Category M is the property that actually means
        # "this character combines with the one before it".
        return ch.isalnum() or unicodedata.category(ch).startswith("M")

    # A mark at `at` only extends the word when a letter precedes it — walking back over any marks
    # already consumed. Standing at the start of a run of detached marks (`"\u0301word"`), growing
    # would swallow the following letters, none of which the rule matched, so the word is grown only
    # when the character the marks decorate is alphanumeric.
    k = at - 1
    while k >= 0 and unicodedata.category(par[k]).startswith("M"):
        k -= 1
    if k < 0 or not par[k].isalnum():
        return at
    while at < len(par) and word_char(par[at]):
        at += 1
    return at


# --- mapping a line number back onto a paragraph --------------------------------------------
def _layout(paragraphs: list) -> tuple:
    """The text upstream reads, and the character span each paragraph occupies in it.

    The spans are what makes `p` trustworthy: a finding carries a line number, and a line number is
    turned into a paragraph by finding the span that contains it — never by counting non-empty
    paragraphs, which is what silently shifted every finding when a paragraph was emptied.
    """
    text = "\n\n".join(paragraphs)
    spans, at = [], 0
    for par in paragraphs:
        spans.append((at, at + len(par)))
        at += len(par) + 2          # the "\n\n" we just joined with
    return text, spans


def _lines(text: str) -> list:
    """The (start, end) of every line of `text`, in `text`'s own coordinates.

    `str.splitlines()` breaks on more than "\n" — a form feed, U+2028, NEL and a lone "\r" are all
    line breaks to upstream, while "\r\n" is a single one. Counting only "\n" shifted every line
    number past such a character and put findings in the wrong paragraph.
    """
    out, at = [], 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip(LINE_BREAKS)
        out.append((at, at + len(body)))
        at += len(line)
    if not out:
        out.append((0, 0))
    return out


def _strip_with_map(text: str, rx) -> tuple:
    """Upstream's stripped text, plus a way to map its offsets back onto ours.

    Upstream does not lint the text it was given: it replaces code (and, for the prose rules, URLs)
    with `"\\n" * match.count("\\n")` and numbers the lines of *that*. A U+2028 inside a code span
    therefore disappears for upstream while still counting as a line break for us, so a finding's
    line number pointed one line past its paragraph. The stripped text is shorter than ours, hence
    the map: `clean` offsets are shifted by the length of every removal before them.
    """
    parts, marks, at, pos = [], [], 0, 0
    for m in rx.finditer(text):
        chunk = text[pos:m.start()]
        parts.append(chunk)
        at += len(chunk)
        keep = "\n" * m.group(0).count("\n")
        parts.append(keep)
        at += len(keep)
        # The shift starts *after* the replacement, not at the match: the `\n`s that stand in for a
        # code span are new characters with no original offset, and mapping them into the removed
        # region put a finding one paragraph back.
        marks.append((at, m.end()))
        pos = m.end()
    parts.append(text[pos:])
    clean = "".join(parts)
    starts = [k[0] for k in marks]

    def to_orig(i: int) -> int:
        # `bisect` instead of a walk: the walk made this quadratic in the number of code spans, and a
        # paragraph of 8000 one-span lines took 7.5 s (it runs twice, once per line table).
        k = bisect_right(starts, i)
        return i if k == 0 else i + marks[k - 1][1] - marks[k - 1][0]

    return clean, to_orig


def _upstream_lines(text: str, rx) -> list:
    """The line ranges upstream sees, expressed in our own offsets.

    Upstream drops a leading BOM before anything else (`text.lstrip("\\ufeff")`), and a BOM is in
    our text at offset 0. Without accounting for it, the first line starts at the BOM and a
    zero-width-symbol finding selects it instead of the invisible character the rule found.
    """
    skip = len(text) - len(text.lstrip(BOM))
    clean, to_orig = _strip_with_map(text[skip:], rx)
    return [(to_orig(a) + skip, to_orig(b) + skip) for a, b in _lines(clean)]


def _paragraph_for(lines: list, starts: list, spans: list, line: int):
    """The paragraph a 1-based upstream line number belongs to, or None.

    A line 0 means "the whole text" upstream (rhythm, verb repeat, paragraph shape). A blank line
    between paragraphs belongs to no paragraph, so it resolves to the one that just ended.

    `bisect` over the paragraph starts, not a walk over the spans: a paragraph of one line with one
    dash in it is two findings, so the walk made this quadratic in the paragraph count — 8000
    one-line paragraphs took 1.1 s and 32000 took 17.6 s, all of it inside a request.
    """
    if line <= 0 or line > len(lines):
        return None
    at = lines[line - 1][0]
    p = bisect_right(starts, at) - 1
    # `p` is the last paragraph beginning at or before `at`. It holds `at` unless `at` fell in one of
    # the "\n\n" separators or in an empty paragraph — both are gaps in `spans`, and both belong to
    # the paragraph that just ended.
    while p >= 0:
        a, b = spans[p]
        if a <= at < b or (at == b and b > a):
            return p
        if b > a:
            return p if b <= at else None
        p -= 1
    return None


def lint_text(text, lang: str = "ru") -> dict:
    """Run humanizer-ru over a text. Items are paragraph-local and never carry a fix.

    `text` is either the document as one string or the editor's paragraph array. The array is
    preferred: it is the only form in which `p` cannot disagree with the DOM.
    """
    if lang != "ru":
        return {"skipped": True}
    if not AVAILABLE:
        return {"lang": lang, "unavailable": True, "reason": REASONS,
                "errors": 0, "warnings": 0, "severity": 0, "verdict": "unavailable", "items": []}

    # No `.strip()` on either branch. Stripping the string form's paragraphs made the two forms
    # disagree: `'\u2028 İ важно отметить'` kept its U+2028 as a list element and lost it as part of a
    # joined string, so the same document got two different offsets depending on how it was sent.
    # A paragraph is passed through as given; only whitespace-only ones are dropped, because a
    # joined string cannot carry them (and the list form keeps its own indices anyway).
    paragraphs = (list(text) if isinstance(text, (list, tuple))
                  else [p for p in PAR_SPLIT.split(text) if p.strip()])
    joined, spans = _layout(paragraphs)
    # Two line tables, because upstream lints two different texts: the artifact rules read the raw
    # text minus code spans, everything else reads it minus code spans *and* URLs. Each is numbered
    # in its own coordinates by `_strip_with_map`, so a line number from either one lands on the
    # right paragraph even when a masked span contained a line break.
    tables = {"A": _upstream_lines(joined, CODE_MASK), "prose": _upstream_lines(joined, STRIP_ALL)}
    starts = [a for a, _ in spans]
    docs = {}            # reads_raw -> upstream's view of the whole document, plus maps both ways
    views = {}           # (p, reads_raw) -> that document view sliced to the paragraph
    used = {}            # (p, rule) -> spans already claimed, so duplicates do not collapse
    cursor = {}          # (p, rule) -> where to resume searching, which keeps anchoring linear
    dead = {}            # (p, rule, line) -> strategies that found nothing there
    items = []
    for kind, line, rule, excerpt in UP.lint(joined):
        lines = tables["A" if _reads_raw(rule) else "prose"]
        p = _paragraph_for(lines, starts, spans, line)
        if p is None or not paragraphs[p].strip():
            items.append({"p": None, "start": None, "end": None, "kind": kind, "rule": rule,
                          "quoted": False, "excerpt": excerpt, "cat": "slop",
                          "sev": 3 if kind == "ERROR" else 1, "fix": None})
            continue
        par = paragraphs[p]
        # Keyed on the rule class, because `A` and `B` rules see URLs and the prose rules do not.
        # Sharing one entry let the zero-width finding (reported first) fill it and the prose rules
        # then anchored inside a URL.
        cls = _reads_raw(rule)
        if cls not in docs:
            docs[cls] = _doc_view(joined, cls)
        key = (p, cls)
        if key not in views:
            views[key] = _para_view(docs[cls], spans[p][0], spans[p][1])
        taken = used.setdefault((p, rule), set())
        at = cursor.get((p, rule), 0)
        # An anchor may only be searched for on its own line: upstream matches line by line, so a
        # line-bounded pattern that is handed the whole paragraph can match across a line break.
        lo = spans[p][0]
        hi = spans[p][1]
        if 0 < line <= len(lines):
            lo = max(lo, lines[line - 1][0])
            hi = min(hi, lines[line - 1][1])
        span = _locate(par, views[key], rule, excerpt, taken, lo - spans[p][0], hi - spans[p][0],
                       dead.setdefault((p, rule, line), set()), at)
        if span:
            raw_end = span[1]
            taken.add(span)     # the span as the rule found it, which is what the next search compares
            span = (span[0], _word_end(par, raw_end))
            # The cursor moves to the RAW end, not the widened one: resuming inside the word it
            # grew into is how a real finding gets dropped («не только дом, а мне только жаль» —
            # upstream's second match starts inside «мне»).
            cursor[(p, rule)] = raw_end
        items.append({
            "p": p,
            "start": span[0] if span else None,
            "end": span[1] if span else None,
            "kind": kind,
            "rule": rule,
            # `quoted` says whether the excerpt is words from the paragraph (something to select
            # and search for) or upstream's *description* of a text-wide finding
            # ("средняя разница длин соседних предложений 0.7 слова"). They cannot be rendered
            # the same way: a description in <q> reads as a quote, and searching the text for
            # it finds nothing.
            "quoted": bool(span),
            # the paragraph's own words for the span, which for a stem rule is the whole word the
            # stem was found in (`ключев` → `ключевой`) and for a parallelism is grown to a word
            # boundary. That is a deliberate second step, not the linter's own match: `excerpt` here
            # always equals `par[start:end]`, so the UI can select it, and it is not claimed to be
            # character-identical to what upstream's regex matched.
            "excerpt": par[span[0]:span[1]] if span else excerpt,
            "cat": "slop",
            "sev": 3 if kind == "ERROR" else 1,
            "fix": None,
        })

    errors = sum(1 for i in items if i["kind"] == "ERROR")
    warnings = len(items) - errors
    score, label = verdict(errors, warnings)
    return {"lang": lang, "errors": errors, "warnings": warnings, "severity": score,
            "verdict": label, "items": items}


# --- over-correction: the one judgement call in this module -------------------------------
# A text can pass every hard ban and still read as machined, because a tool flattened it: no
# sentence is wrong, and nothing has an accent either. That is a different failure from slop and
# deserves a different name, but it is *not* a hard finding, so it stays a hint and never a gate.
#
# The rule below is a calibration, not a measurement. A flattened text is one where the gate finds
# nothing to ban and the only findings left are about shape: no vocabulary markers, no repeated
# verbs, but the rhythm is flat and the paragraphs are cut to the same length. That is the signature
# of a tool that already removed the slop — a slop text has the vocabulary marks, and a clean human
# text has a rhythm, so neither reaches the condition below.
#
# "Only shape" is meant literally: every finding must be positional. A marker (an emoji, a colon
# lead-in) or a vocabulary hit is already a sign the text was *made*, not flattened, and twelve
# emoji plus a flat rhythm scored `rewrite` while still carrying the hint — the exact contradiction
# this is supposed to be incapable of. And the findings are counted by *signal*, not by row: two
# rhythm rules and an opening rule all measure sentence lengths, so a town's encyclopedia entry
# tripped the hint on one measurement reported three times.

def _over_corrected(out: dict) -> dict:
    """A hint, never a verdict: the shape of a text a tool has already been through.

    Fires when there is no hard ban, the warnings come from at least two *different* measurements
    (sentence length / paragraph shape / list shape), and none of them is vocabulary or a marker. Two
    points that cost a rewrite each:

    * `формальное открытие` is positional but carries no signal of its own — two of its three tests
      are "no short sentence" and "no question", the same length measurement the rhythm rules already make.
      Giving it a signal let one measurement report itself twice and the hint fired on an ordinary
      encyclopedia paragraph.
    * The count is of *signals*, not of rows: `ритм монотонный` and `ритм без коротких` are one
      piece of evidence reported twice.

    The absence of lexical findings is the load-bearing part: it is what separates a flattened text
    from a sloppy one, and it is why this can never contradict the gate — a text the gate calls
    `rewrite` on lexical counts will not carry the hint.

    The `experimental` key is the honest label: this is a guess made from counts, not a rule from
    upstream, and the UI shows it as a hint for that reason.
    """
    w = [i for i in out["items"] if i["kind"] != "ERROR"]
    pos = [i for i in w if _family(i["rule"]) == "positional"]
    signals = {_signal(i["rule"]) for i in pos} - {None}
    flag = out.get("errors", 0) == 0 and len(signals) >= 2 and len(pos) == len(w)
    why = (f"{len(pos)} замечаний о {', '.join(sorted(signals))}, ни одного о словах и знаках"
           if flag else f"{len(w)} маркеров, из них {len(pos)} о ритме и форме")
    return {"flag": flag, "experimental": True, "why": why}


def detect(text, lang: str = "ru") -> dict:
    """lint_text plus an over-correction hint. Read-only: no fix, no verdict change."""
    out = lint_text(text, lang)
    if not out.get("skipped"):
        out["over_corrected"] = _over_corrected(out)
    return out


if __name__ == "__main__":
    import json
    print(json.dumps(detect(sys.stdin.read()), ensure_ascii=False, indent=1))
