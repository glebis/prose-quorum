# Pilot: what each rule does to meaning

4 pool rewrites × 8 arms = 32 cells, run locally with `python3 -m prose_quorum.experiment` (the cells are not shipped: they edit third-party pages). Each cell rewrote one page under one arm and kept the text; `meanings` holds per-judge 1–5 scores. Codex Sol re-judged every cell and is the stricter judge (lower on 13 of 21 shared cells, never higher), so its score is the one quoted here.

| Arm | Meaning (median of 4) | Scores | Fixes applied per text |
|---|---|---|---|
| `control` | 5.0 | 5, 5, 5, 5 | — (no rewrite) |
| `structure` | 5.0 | 3, 5, 5, 5 | — (structure only, no span edits) |
| `strict` | 4.5 | 4, 4, 5, 5 | 0–4 |
| `naive` | 3.0 | 3, 3, 3, 4 | — |
| `structure+agreed` | 2.5 | 4, 2, 3, 2 | 8–11 |
| `agreed` | 2.0 | 2, 4, 2, 2 | 9–13 |
| `agreed-x2` | 2.0 | 2, 2, 2, 2 | 9–13 |
| `single-loose` | 2.0 | 2, 2, 5, 2 | 7–12 |

Reading it:

- **`strict` is the only span-editing arm that keeps meaning.** It applies 0–4 fixes per text and is the right default for anything being published.
- **`agreed`, `agreed-x2` and `single-loose` are statistically the same on meaning (2.0).** Raising the agreement requirement does not buy fidelity once the panel is large enough to agree on a lot. Do not reach for `agreed-x2` expecting `strict`-like safety.
- **`structure` never touches a span, so it cannot lose wording** — but it also cannot fix a bad sentence, and one of its four cells scored 3.
- **Variance is real.** `single-loose` has a 5 in it; a single text can land anywhere in its arm's range. Judge one text by its own read, not by these medians.

The 3 `structure+agreed` cells ran with 4 reviewers because Gemini failed.

Cost and token totals per cell live in the same JSON files (`cost_spent`, `cost_equiv`, `tokens`, `cost_judge`). Aggregate spend per agent: `python3 prose.py usage --by agent`.
