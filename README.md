# prose-quorum

**A panel of AI models reviews your writing. Only the edits enough of them agree on get applied.**

By [Gleb Kalinin](https://glebkalinin.com/) — Berlin-based technologist, AI educator, solopreneur, artist. [Support this work on Ko-fi](https://ko-fi.com/kalinin).

prose-quorum is a local writing reviewer for English and Russian. It catches AI slop, translationese, jargon and flat rhythm. Several LLMs (Claude, Codex, DeepSeek, Gemini) read the same text and flag spans independently. prose-quorum then clusters what they flagged and applies a fix only when a consensus rule allows it. Everything else stays a suggestion, so the tool proposes and you decide.

![Highlights: flagged spans in the text, with a finding open](docs/screens/highlights.png)

## What it does

- **Multi-model review with a consensus rule.** Run any mix of models as reviewers. `strict` applies a fix only when at least two models propose the identical rewrite. `agreed` and `loose` go further, with the trade-offs measured below.
- **Mechanical metrics, no model needed.** These cover sentence rhythm (burstiness), triads, intensifiers, contrast frames, transitions, dashes and repetition. A Russian linter built on [humanizer-ru](https://github.com/smixs/humanizer-ru) is included.
- **Structural "AI shape" score.** It answers 48 questions about how a page is built (purpose, audience, flow, voices, calls to action) and places the page among human-written and AI-written reference pages with a k-nearest-neighbour rarity percentile. It also names the structural choices that are typical of AI pages and rare in human ones.
- **Browser editor.** Open any text to see highlights, diffs, an agreement view and a focus mode. Edit inline, accept or undo every fix, and switch between EN and RU side by side.
- **MCP server.** Any agent can send text and get back an evaluation or a cleaned version (`clean_text`, `evaluate_text`, `open_text`, model management).
- **Agent skill** for Claude Code, Codex, Cursor and Pi.
- **Mac app** (`app/`, Rust): a menu-bar front door with a hotkey on selected text.
- **Cost tracking.** Every model call is logged with tokens and cost (`prose.py usage`), and clean runs have a spending cap.

## Screens

The browser editor works on one document at a time, in one language or two side by side.

**Changes** shows every suggested rewrite inline, struck out and replaced. Arrows step through the versions when models disagree.

![Changes view](docs/screens/changes.png)

**Result** shows the text with the picked rewrites applied, so you read it as a reader would.

![Result view](docs/screens/result.png)

**Compare models** groups the findings by how many reviewers agree and lets you run a consortium from the page.

![Compare models](docs/screens/agree.png)

**Auto-revise** runs the panel, applies only what the consensus rule allows as one undoable batch, and compares the metrics before and after.

![Auto-revise with before/after metrics](docs/screens/auto.png)

**Stats** has the sentence-rhythm skyline, the mechanical tells, metrics before and after your edits, and the structural rarity score.

![Stats panel](docs/screens/stats.png)

**Focus** goes through the text one paragraph at a time, with every model's version of a phrase listed and keyboard shortcuts to apply, dismiss or compare against the original.

![Focus mode](docs/screens/focus.png)

## Why a quorum

One model asked to "make this less AI" rewrites everything and quietly changes what you meant. A pilot run on 4 texts × 8 strategies, with meaning scored 1–5 by a separate judge, showed the gap:

| Strategy | Meaning kept (median) | Fixes applied per text |
|---|---|---|
| `strict` (≥2 models, identical rewrite) | 4.5 | 0–4 |
| `structure` (structural edits only) | 5.0 | – |
| `agreed` (models agree on the span) | 2.0 | 9–13 |
| single model, loose | 2.0 | 7–12 |

`strict` is the default. Details are in [`skills/prose-quorum/references/pilot.md`](skills/prose-quorum/references/pilot.md). The sample is small, so treat the table as a direction and not a benchmark.

## Install

You need Python 3.12+ and `numpy`. Use [uv](https://docs.astral.sh/uv/) for the MCP server and the pool fetcher. You also need at least one model CLI you're signed in to.

```bash
git clone --recursive https://github.com/glebis/prose-quorum
cd prose-quorum
pip install numpy          # or: uv pip install numpy
python3 prose.py setup     # pick models, check CLIs, store API keys (hidden input)
python3 prose.py models test claude
```

### Mac app

Download `Prose-<version>-macos-arm64.dmg` (Apple Silicon) from [Releases](https://github.com/glebis/prose-quorum/releases/latest) and drag Prose to Applications. The app carries its own Python 3.12, numpy and a copy of this repo, so it needs no clone. On first launch it installs the code to `~/Library/Application Support/Prose/prose-quorum`, where your documents and `agents.json` live too. You still need a model CLI you're signed in to, such as `claude`.

Release builds are signed with a Developer ID and notarized by Apple, so they open without a Gatekeeper warning. Only Apple Silicon builds are published; on an Intel Mac, build from source.

To build it yourself, see [`app/README.md`](app/README.md).

Reviewers are CLI agents defined in `agents.json`: `claude -p` (Claude Code), `codex exec`, [`pi`](https://github.com/badlogic/pi-mono) (DeepSeek and others via OpenRouter) Gemini CLI over ACP, and [Antigravity CLI](https://antigravity.google/docs/cli/acp/) (`agy acp`). Edit the list in the browser at `/models` or with `prose.py models`. Already cloned without `--recursive`? Run `git submodule update --init`.

## Use it

```bash
python3 prose.py measure draft.md                       # metrics only, free
python3 prose.py review draft.md --agents claude,pi-deepseek --rule strict
python3 prose.py revise draft.md --from review.json -o revised.md
python3 prose.py shape draft.md                         # structural rarity vs the pool
python3 prose.py diagnose draft.md --suggest 2          # AI-typical structure, with drafted edits
python3 prose.py open draft.md                          # the browser editor
```

`python3 prose.py` with no arguments prints every command.

### Antigravity CLI reviewer

Install Antigravity CLI with ACP support (1.5.0 or later) and run `agy login` once. The included
`antigravity-helium` reviewer uses your Antigravity account quota, not the Gemini CLI API-key setup.
Pick it explicitly in the editor or CLI; it is not in the default panel.

```bash
python3 prose.py review draft.md --agents antigravity-helium
python3 prose.py models available antigravity-cli
python3 prose.py models add antigravity-cli gemini-4-neon --id antigravity-neon
```

In the browser, open **Models → Add model → Antigravity CLI → Load available models** to pick
from your signed-in account. Discovery does not send a prompt. Both base IDs and advertised
effort variants (such as `gemini-4-neon-low`) can be saved as separate reviewers. If a model or
effort is no longer available, the review stops instead of switching models. The reviewer sends
your draft to Antigravity in a fresh, sandboxed plan-mode session; use it only for text you can share with Google.

### As an MCP server

`.mcp.json` registers the server for Claude Code in this folder. For other clients:

```json
{ "command": "uv", "args": ["run", "--with", "mcp>=2,<3", "--with", "numpy", "python", "/path/to/prose-quorum/prose_quorum/mcp_server.py"] }
```

### As an agent skill

```bash
npx skills add glebis/prose-quorum -g -a claude-code -a codex -a cursor -a pi -y
```

This uses the [open skills CLI](https://github.com/vercel-labs/skills) (Node 22.20+). `-g` installs for all projects. Use one `-a` per agent.

## The reference pool

The structural score compares your page with 28 human-written service pages (coaches, writers and consultants) and with AI rewrites of the same pages. The human pages belong to their authors, so this repo ships only their URL index (`data/pool/human/INDEX.tsv`), a hash manifest and the structural features extracted from them. Scoring works without the texts. To fetch the texts locally (for re-extraction, new rewrites or experiments):

```bash
uv run skills/pool-fetch/fetch_pool.py
```

The sample document is the author's own mentoring page (`data/mentoring.en.md`, `data/mentoring.ru.md`).

## Layout

| path | what |
|---|---|
| `prose.py` | CLI entry point (`python3 prose.py`) |
| `agents.json` | the models you review with (edit at `/models` or with `prose.py models`) |
| `prose_quorum/` | the Python package |
| `prose_quorum/metrics.py` | mechanical measures: rhythm, triads, intensifiers, repetition |
| `prose_quorum/consensus.py` | consensus rules and clustering |
| `prose_quorum/review.py`, `acp.py`, `models.py` | model fan-out, prompts, parsing, model settings |
| `prose_quorum/shape.py` | structural questions, rarity and diagnosis |
| `prose_quorum/pipeline.py`, `mcp_server.py` | clean/evaluate pipeline and MCP tools |
| `prose_quorum/serve.py`, `docstore.py`, `build.py` | browser editor server and document store |
| `prose_quorum/humanizer/` | Russian linter (humanizer-ru submodule) |
| `web/` | editor, models and experiments pages |
| `data/templates/`, `data/lenses/`, `data/glossaries/` | review templates (de-AI, jargon), lenses, glossaries |
| `data/pool/`, `data/shape-questions.*` | reference pool index, features and the structural questions |
| `app/` | Mac app (Rust) |
| `skills/` | agent skills: `prose-quorum`, `pool-fetch` |
| `docs/brief-editor.md` | document store, editor, CLI and MCP internals |

Modules also run on their own, for example `python3 -m prose_quorum.shape selftest`. Run the tests with `python3 -m unittest discover -s tests -t .`.

## Credits

The structural-rarity method follows the idea in *SlopShape* (arXiv 2609.15369, Fig. 1b). The questions, the pool and the code are this project's own, and no SlopShape data is used, so the numbers aren't comparable with the paper's. The Russian rules come from [humanizer-ru](https://github.com/smixs/humanizer-ru) by Serge Shima (MIT).

## Support

If prose-quorum saves you some rewriting, you can [buy me a coffee on Ko-fi](https://ko-fi.com/kalinin). More of my work is at [glebkalinin.com](https://glebkalinin.com/).

## License

MIT, see [LICENSE](LICENSE).
