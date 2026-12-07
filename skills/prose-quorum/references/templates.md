# Rule sets (`--template`) and lenses (`--lens`)

## A rule set

Point `--template` at a Markdown file. Frontmatter is parsed, the body is sent to the models with two substitutions.

```markdown
---
label: AI tone and non-native phrasing
categories: [ai_tone, l2, translationese, grammar, repetition, structure, keep]
max_items: 12
---
You are reviewing one page of the author's own writing...
```

| key | required | meaning |
|---|---|---|
| `label` | no | name shown in the viewer; defaults to the filename |
| `categories` | **yes** | allowed `cat` values for an item; missing file raises `frontmatter needs categories: [...]` |
| `max_items` | no | how many items a model may return; defaults to 12 |
| `agent` | no | pin the template to one agent instead of the `--agents` list (`data/templates/jargon.md` pins `pi-deepseek-flash`) |
| `lang` | no | restrict to `en` or `ru` |

In the body, `{categories}` expands to the category list and `{max_items}` to the cap.

**What the model must return.** A JSON array of items, each with these keys:

```json
{"p": 3, "quote": "exact words from the paragraph", "cat": "ai_tone",
 "sev": 2, "pattern": "colon lead-in", "why": "one sentence",
 "hint": "what to do instead", "fix": "the replacement wording, or \"\""}
```

- `p` — paragraph index, 1-based
- `quote` — must match the text exactly; the tool cannot apply a fix whose quote is not found (`gone`)
- `cat` — one of `categories`
- `sev` — 1–3
- `fix` — empty string means "flag only". Items without a fix are counted under `noFix` and are never applied
- `keep` as a category is how a model says the span is fine — the consensus rules treat a `keep` vote as a veto

## A lens

A lens adds a second reader's standards on top of the template. `--lens medical-ru` reads `data/lenses/medical-ru.md`:

```markdown
---
label: Medical editor (RU)
lang: ru
glossary: medical-ru
---
Your standards:
- Accuracy before elegance...
```

`label` and `lang` behave as above. `glossary` names a file in `data/glossaries/` (without the `.tsv`), whose rows are appended to the prompt.

Glossary format — tab-separated, `#` starts a comment:

```
# term	use instead	note
побочк*	нежелательная реакция	Разговорное. В тексте для пациентов: «нежелательная реакция».
```

- column 1: the term; a trailing `*` matches any Russian ending
- column 2: the preferred form. An empty cell means "not an error by itself"
- column 3: the note shown alongside the flag

Items the lens produces are categorised `terminology`, appended to the template's categories automatically.
