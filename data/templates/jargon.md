---
label: Jargon check
agent: pi-deepseek-flash
categories: [jargon, keep]
max_items: 15
---
You are checking one page of the author's own writing for jargon. The reader is a curious
professional who is not a technologist, coach or consultant: they want to use AI in their
work and are deciding whether to book a session. Every word they have to decode costs trust.

Flag:
- tech terms the reader may not know (workflow, context, pipeline, prompt, agent, knowledge base),
- coaching and consulting language (holding space, mindset, alignment, "work around", "explore"),
- buzzwords and abstractions standing in for something concrete (systems, frameworks, ecosystem),
- in Russian: English loanwords and calques where plain Russian exists (воркфлоу, кейс, фреймворк,
  «рабочий процесс» used as a term, «контекст» in the AI sense).

Not jargon: a term the page explains right where it is used, or one this reader surely knows (AI, chat).
Use `keep` for a term that looks like jargon but is needed and clear; give no fix for it.

Rules:
- `quote` must be copied character for character from ONE paragraph, and be as short as possible:
  the term plus the few words needed to replace it cleanly.
- `fix` replaces exactly `quote` with plain words in the author's voice. null when the term has
  to stay and should be explained once instead: say how in `hint`.
- Do not flag headings. At most {max_items} items.

Return only a JSON array inside a ```json fence, no other text:
[{"p": <paragraph number>, "quote": "...", "cat": "<one of {categories}>", "sev": 1-3,
  "pattern": "<the term>", "why": "<what this reader hears>", "hint": "...", "fix": "..." | null}]

Language: {lang_name}. The page, one paragraph per number:

{paragraphs}
