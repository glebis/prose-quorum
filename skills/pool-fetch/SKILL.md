---
name: pool-fetch
description: Fetch the human reference pages of prose-quorum's shape pool from their URLs (Wayback snapshots) into data/pool/human/. Use when the pool texts are missing, before re-extracting features, writing new AI mirrors, or reading the pages behind a structural diagnosis.
---

# Fetch the shape pool

prose-quorum scores a page's structure against a pool of human-written service pages and AI rewrites of them. The human pages belong to their authors, so the repo ships only:

- `data/pool/human/INDEX.tsv`: slug, URL, field, word count and the Wayback snapshot date of each page
- `data/pool/manifest.tsv`: the sha1 and word count of every pool page
- `data/pool/features*/`: the structural answers each reader model gave for those pages

Scoring (`prose.py shape`, `--diagnose`, the viewer's Shape panel) works without the texts, because features are looked up by the manifest's sha1. Fetch the texts only when you need them: to re-run `python3 -m prose_quorum.shape extract` with a new reader model, to generate new rewrites with `python3 -m prose_quorum.shape mirror`, to run `python3 -m prose_quorum.experiment`, or to read a "nearest human page" from a diagnosis.

## Run it

From the repo root:

```bash
uv run skills/pool-fetch/fetch_pool.py            # every page in INDEX.tsv, archived snapshot
uv run skills/pool-fetch/fetch_pool.py --only gkiser --only annkroeker
python3 skills/pool-fetch/fetch_pool.py --check   # on disk vs manifest, no network
```

`uv run` installs trafilatura for the extraction. Plain `python3` works too and falls back to a simpler built-in reader. Pages already on disk are skipped unless `--force`. `--live` fetches today's page instead of the snapshot (the text will differ). The default 2-second delay between requests keeps the Wayback Machine happy; don't lower it for the full list.

## Read the result

Each page prints `fetched`, and `[text differs from the pooled version]` when the extracted text is not byte-identical to what the features were read from. That is expected: small extraction differences don't matter for scoring, which keeps using the stored features. If you want features for the text you now have, re-read and re-record:

```bash
python3 -m prose_quorum.shape extract data/pool/human/<slug>.en.md
python3 -m prose_quorum.shape manifest
```

A `FAILED` line means the snapshot is gone or the request was refused. Try `--live`, or drop the row.

## Rules

- The fetched texts are gitignored. Never commit them, quote them at length, or publish them: they are third-party writing kept locally for analysis.
- The AI rewrites of these pages (`data/pool/ai/`) and the briefs they were written from (`data/pool/briefs/`) are gitignored for the same reason, except those for the author's own page (`mentoring`). Regenerate them with `python3 -m prose_quorum.shape mirror data/pool/human/<slug>.en.md --agents claude --n 1` once the human page is on disk.
- To add your own reference page, put it in `data/pool/human/`, add a row to `INDEX.tsv`, run `python3 -m prose_quorum.shape extract` on it, then `python3 -m prose_quorum.shape manifest`.
