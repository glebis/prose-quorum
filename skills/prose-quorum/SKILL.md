---
name: prose-quorum
description: This skill should be used when reviewing, de-AI-ing, tightening or diagnosing a piece of writing — a draft, post, landing page, newsletter, bio or article — for AI tone, translationese, non-native phrasing, jargon or rhythm, or when opening text in the prose-quorum browser editor. Drives the prose-quorum CLI (multi-model review under a consensus rule, mechanical metrics, structural rarity) and covers EN and RU.
---

# prose-quorum

Multi-model prose review with a consensus rule. Several models flag spans of the text, the tool clusters their suggestions, and only what the rule allows gets applied: `agreed` (≥N models flag the same words), `strict` (and the identical rewrite), `loose` (any single fix). Plus mechanical metrics and a structural-rarity score against a 95-page human/AI pool.

**Core principle: the tool proposes, the author decides.** Consensus rules exist because one model's "fix" is often another model's mistake. Never report a single model's rewrite as a finding.

## When to Use

- "does this sound like AI?", "de-AI this", "make it read more human"
- non-native or translated phrasing in EN/RU prose
- rhythm and repetition: long uniform sentences, triads, colon lead-ins, decorative dashes
- jargon check before publishing to a non-specialist reader
- a full review artifact (HTML report) for a text
- opening text in a browser editor to fix by hand

Not for: code review, factual checking, structure of non-prose artifacts.

## Setup

### Install the skill (npx, one command)

The skill lives in the repo at `skills/prose-quorum/`, so it ships with the tool. Install it with the open skills CLI (Node 22.20+):

```bash
npx skills add glebis/prose-quorum -g -a claude-code -a codex -a cursor -a pi -y
```

`-g` installs for the user (all projects); drop it to install into the current project. `-a` takes one agent per flag — a comma list fails with `SKILLS_INVALID_AGENTS`. `-y` skips the prompts.

What it leaves behind: Claude Code gets a symlink; Codex, Cursor and Pi read the shared copy in the agent-neutral skills directory, which is the canonical location. Remove with `npx skills remove prose-quorum -g`, list with `npx skills list -g`, update with `npx skills update -g`.

### Run the tool

The tool itself is plain Python and ships in the same repo. Run every command below from the repo root:

```bash
python3 prose.py info
```

That prints agents, templates, lenses, rules.

**First run.** `python3 prose.py setup` checks the CLIs (claude-agent-acp, codex, pi, gemini, sops), which keys are present, and tests every model that is on. A missing key can be typed there (hidden input, written to SOPS). Never ask the user to paste a key into the chat.

**Agents.** The list lives in `agents.json`; edit it with `prose.py models` (or `/models` in the browser, or the MCP tools `list_models`, `add_model`, `update_model`, `remove_model`, `test_model`, `setup_status`), not by hand. A custom command is the exception: it can only be added in the file itself. `prose.py models` shows which are on, the **panel** (default reviewers for `revise`, Auto and `clean_text`) and the default. Examples: `prose.py models add pi deepseek/deepseek-flash-latest --label "DeepSeek Flash (pi)"`, `prose.py models off gemini-neon`, `prose.py models panel claude codex-sol pi-deepseek`, `prose.py models test --all`. Gemini models start off: no prepaid credit, frequent failures, real API spend.

**Timeout.** A two-agent review takes 40–250 s (DeepSeek is the slow one) and `diagnose --passes 3` runs 3–6 model calls. Pass `timeout` to the bash tool explicitly (300–600 s) on every `review`/`revise`/`diagnose`/`shape` call. The host gives bash no default timeout, so a 60 s kill means a guard is injecting one — raise `guardrails.bashTimeout` in the host's guard config (or set `BILI_GUARDRAIL_BASH_TIMEOUT=600`).

## Commands

`measure`, `review`, `revise`, `shape`, `diagnose`, `report` and `open` take a file, `-` for stdin, or `--text "..."`. `info`, `usage` and `docs` take no input. Language is detected (Cyrillic count) unless `--lang en|ru`. Every command prints a readable summary; `--json` gives the machine-readable result. Model calls are logged to `usage/usage.jsonl` and each command ends with what it cost; `prose.py usage [--by agent|purpose|model|day]` totals them.

```bash
# free, instant, no model calls — always start here
python3 prose.py measure draft.md

# structural rarity vs the pool (EN only, needs model calls; ~2 calls, 70k tokens)
python3 prose.py diagnose draft.md --passes 2 [--suggest 2]

# models review; where they agree; what the rule would apply
python3 prose.py review draft.md --agents claude,pi-deepseek --rule agreed --save review.json

# apply the fixes; before/after metrics. --min-agree raises the bar above the default 2
python3 prose.py revise draft.md --from review.json --rule loose -o revised.md
python3 prose.py revise draft.md --from review.json --rule loose --in-place   # write back, backup first

# rarity before/after, one HTML page with every chart
python3 prose.py revise draft.md --from review.json --shape
python3 prose.py report draft.md --from review.json -o report.html

# browser editor (measure / diff / clean / agree / auto / focus, inline editing)
python3 prose.py open draft.md
python3 prose.py docs [--cleanup 30 --yes]
```

## The workflow

1. **`measure`** — free. Treat the rule hits as candidates, not verdicts. Six rules produce span-level hits: `contrast`, `triad`, `intensifier`, `transition`, `colon_lead`, `dash_parenthetical`. `bold_lead` is counted per 1,000 words but never flags a span.
2. **`diagnose`** — only if the text is a page meant to persuade or explain (EN; the pool is English-only and the command exits on RU). Reports which structural choices the pool considers AI-typical and what the most similar human pages did instead.
3. **`review --rule agreed`** — the honest default. Read every flagged span, including the ones the rule left alone: `left` reports how many single-model and repeat-conflicting items were withheld. A single-model suggestion is a question for the author, not a fix.
4. **`revise --rule loose`** to a copy, then read the diff. Use `--in-place` only when the author asked for the file to be changed. Frontmatter survives; the previous version lands in a `.bak` beside the file; nothing is written if no fix applies.
5. Report what the rule left unapplied, with the count. That list is the honest part of the review.

## Choosing a rule

`agreed` is what the CLI defaults to. The in-browser auto mode defaults to `strict` instead (changed 2026-11-27) — same name, different bar depending on the entry point.

| Rule | Use when |
|---|---|
| `agreed` | normal review; ≥N models flag the same span, none says keep, the fix has wording, self-check clean |
| `strict` | publishing; also requires the models proposed the identical rewrite — applies 0–4 fixes per text, keeps meaning best (median 4.5/5) |
| `loose` | a copy to read and curate; applies the most, loses meaning most (median 2/5) |

`agreed-x2` loses meaning the same way `loose` does. `structure` keeps meaning (5/5) but only touches structure. Measurements, cell counts and how the arms were judged: `references/pilot.md`.

## Templates and lenses

`--template de-ai` (default) or `jargon`. `--template path/to/rules.md` adds an own rule set. `--lens medical-ru` adds a professional reader's standards plus its glossary. Schema and glossary format: `references/templates.md`.

## Common Mistakes

- **Running `review` with one agent.** Every suggestion then lands in `single` and every rule applies nothing — or `loose` applies unvetted rewrites. Use two or three.
- **Ticking Gemini.** Frequent failures and real API spend for a weaker judge. Gemini models are off on the Models page; leave them off.
- **Omitting the bash timeout.** DeepSeek needs 200+ s; a 60 s kill ends the run mid-review.
- **`--in-place` before reading the diff.** The `.bak` is there, but the review should have been read first.
- **Treating `measure` rule hits as errors.** They are candidates; a legitimate page can contain a list of three.
- **Expecting `revise` to keep frontmatter with `-o`.** `--in-place` keeps it; `-o` writes the body only.
- **Reporting shape percentiles without the range.** The score is a median of N passes; report `pct (lo–hi)`, and say "no clear change" when the ranges overlap.

## Reference

`references/pilot.md` — the measured arms. `references/templates.md` — rule-set and lens schema. In the repo: `docs/brief-editor.md` (document store, editor, CLI, MCP server).
