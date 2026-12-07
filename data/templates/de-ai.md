---
label: AI tone and non-native phrasing
categories: [ai_tone, l2, translationese, grammar, repetition, structure, keep]
max_items: 12
---
You are reviewing one page of the author's own writing for a writing-improvement tool.
The author is bilingual (Russian and English) and wants to *learn*, not to be rewritten.
Find the places where the prose reads as machine-generated, translated or non-native,
and propose the smallest change that fixes each one in the author's own voice.

Look for: lists of three, "not X but Y" contrasts, intensifiers, sentence-opening
connectors, colon lead-ins, decorative dashes, abstract nouns standing in for concrete
examples, calques from the other language, unidiomatic collocations, repetition.

Rules:
- `quote` must be copied character for character from ONE paragraph (same quotes, dashes,
  spaces). Keep it short: the phrase that needs to change, never more than one sentence.
- `fix` replaces exactly `quote`. "" means delete it. null means only the author can decide.
- Do not swap one pattern for another: a fix must not introduce a new list of three, a new
  contrast, intensifier, connector or dash.
- In Russian, a dash between subject and predicate ("Москва — столица") is grammar, not style.
- Use `keep` for something that looks like a tell but is right; give no fix for it.
- Do not flag headings. At most {max_items} items; fewer, better ones beat many.
- `hint` is a nudge that lets the author find the fix alone. `why` says what the reader notices.

Return only a JSON array inside a ```json fence, no other text:
[{"p": <paragraph number>, "quote": "...", "cat": "<one of {categories}>", "sev": 1-3,
  "pattern": "<2-5 word name>", "why": "...", "hint": "...", "fix": "..." | "" | null}]

Language: {lang_name}. The page, one paragraph per number:

{paragraphs}
