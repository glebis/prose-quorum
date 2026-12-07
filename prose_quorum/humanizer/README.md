# humanizer-ru, vendored

- Source: <https://github.com/smixs/humanizer-ru>
- Pinned commit: `ff990df` (v1.7, 2026-08-30)
- Licence: MIT, © 2026 Serge Shima — `upstream/LICENSE` is authoritative
- Checkout: `git submodule update --init humanizer/upstream`

The submodule is the engine. Nothing here edits it.

## What the wrapper adds (`lint.py`)

Upstream `scripts/lint.py` is line-oriented: it takes a whole file and reports
`(kind, line_number, rule, excerpt)`. The editor is paragraph-oriented and needs
character offsets inside one paragraph. So the wrapper:

1. runs upstream `lint()` **once over the whole text**, because several rules
   only fire on a whole text (paragraph-shape needs five paragraphs, the rhythm
   rules need every sentence). Per-paragraph linting silently disabled them;
2. maps each finding's line number back onto the paragraph the editor uses — by
   offset, not by counting non-empty paragraphs, so an emptied paragraph cannot
   shift the rest — and clips the search to that line, because upstream matches
   line by line;
3. re-anchors each finding to `(start, end)` inside that paragraph: that rule's
   own regex first, then the literal rule name, then upstream's excerpt (a
   context window, so last). A candidate is rejected when it touches a region
   upstream never read — a code span, a URL, a leading list marker — which are
   recorded as ranges rather than blanked, because upstream *removes* them and
   blanking with spaces manufactures matches upstream never sees;
4. sets `excerpt` to `par[start:end]`, the paragraph's own words for the span.
   That can be wider than upstream's own match on purpose: a stem rule matches
   `ключев` and the span covers `ключевой`, a parallelism stops mid-word and the
   span is grown to the word boundary. `quoted: false` marks the findings that
   describe a whole text and have no span;
5. sets `fix` to `None` on every item, because the linter finds and the author
   fixes;
6. adds four `verdict` labels of its own (`clean` / `review` / `rewrite` /
   `unavailable`), with a floor: a text with any hard-ban error is never called
   clean, even when upstream's own scale would say so for a single error.

No rule, threshold, phrase list or regex is modified or added here. If a rule
should change, it changes upstream.

## How we differ from upstream on purpose

- **Dashes.** Upstream ERRORs on every «—». `metrics.py:46` `classify_dash`
  treats «Москва — столица» as required Russian grammar and never a tell. Both
  numbers stay visible in the editor; neither is reconciled. That is a house
  style decision, not a technical one.
- **Scope.** Russian only. Wrapper returns `{"skipped": true}` for any other
  language.
- **No auto-apply.** Upstream's skill rewrites text in three phases. The editor
  never applies a lint finding; it shows them.
