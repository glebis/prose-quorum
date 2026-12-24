# prose-quorum

**A panel of AI models reviews your writing. Only the edits enough of them agree on get applied.**

By [Gleb Kalinin](https://glebkalinin.com/) — Berlin-based technologist, AI educator, solopreneur, artist. [Support this work on Ko-fi](https://ko-fi.com/kalinin).

![Highlights: flagged spans in the text, with a finding open](docs/screens/highlights.png)

## Install

Antigravity CLI support is available as a [source preview](https://github.com/glebis/prose-quorum/tree/release/slim-app#antigravity-cli-reviewer). It isn’t included in the v0.1.2 macOS download.

**Mac app.** Download [`Prose-0.1.2-macos-arm64.dmg`](https://github.com/glebis/prose-quorum/releases/latest) from Releases and drag Prose to Applications. It's signed and notarized, and it bundles Python 3.12, numpy and the code, so there's nothing else to install. It needs Apple Silicon; on an Intel Mac, use the command line below. To build it yourself, see [`app/README.md`](app/README.md).

**Command line.** You need Python 3.12+ with numpy and [uv](https://docs.astral.sh/uv/).

```bash
git clone --recursive https://github.com/glebis/prose-quorum
cd prose-quorum
pip install numpy
python3 prose.py setup                   # checks the model CLIs and sign-ins, adds missing API keys
python3 prose.py measure data/mentoring.en.md   # works with no model at all
python3 prose.py models test claude      # one real review call
```

Cloned without `--recursive`? Run `git submodule update --init` for the Russian linter.

**Model CLIs.** Reviewers are the agent CLIs you already use, signed in the usual way. You need at least one: [Claude Code](https://claude.com/claude-code) (`curl -fsSL https://claude.ai/install.sh | bash`), Codex (`npm install -g @openai/codex`, then `codex login`), [pi](https://github.com/badlogic/pi-mono) for DeepSeek and other OpenRouter models (`npm install -g @mariozechner/pi-coding-agent`), or Gemini (`npm install -g @google/gemini-cli`). Pick which ones review at `/models` in the browser or with `prose.py models`. Codex runs without its tools and without your `~/.codex/config.toml`, so it needs a recent version and does not use a custom provider set there.

**MCP server.** In the repo folder, `.mcp.json` already registers it for Claude Code. To add it everywhere:

```bash
claude mcp add prose-quorum -s user -- uv run --with "mcp>=2,<3" --with numpy python "$PWD/prose_quorum/mcp_server.py"
```

Other clients take the same command: `uv run --with "mcp>=2,<3" --with numpy python /path/to/prose-quorum/prose_quorum/mcp_server.py`.

**Agent skill.** `npx skills add glebis/prose-quorum -g -a claude-code -a codex -a cursor -a pi -y` (the [open skills CLI](https://github.com/vercel-labs/skills), Node 22.20+).

### Let your agent set it up

Paste this into Claude Code, Codex or another coding agent:

```text
Install prose-quorum (https://github.com/glebis/prose-quorum), a multi-model prose reviewer, on this machine.
1. Clone it with submodules into ~/tools/prose-quorum (or a folder I already use for tools). Check that
   python3 is 3.12 or newer and that numpy and uv are installed; install what is missing.
2. Run `python3 prose.py setup` in the repo and tell me which model CLIs (claude, codex, pi, gemini) are found
   and signed in. Do not type or store API keys yourself: if one is missing, show me the command to add it.
3. Register the MCP server for all my projects:
   claude mcp add prose-quorum -s user -- uv run --with "mcp>=2,<3" --with numpy python <repo>/prose_quorum/mcp_server.py
   (for another agent, add the same command to its MCP config).
4. Install the skill: npx skills add glebis/prose-quorum -g -a <this agent> -y
5. Verify: `python3 prose.py measure data/mentoring.en.md` prints metrics, `python3 prose.py models test <one found CLI>`
   passes, and `python3 -m unittest discover -s tests -t .` is green. Report what works and anything left for me to do.
```

## What it does

prose-quorum is a local writing reviewer for English and Russian. It catches AI slop, translationese, jargon and flat rhythm. Several LLMs (Claude, Codex, DeepSeek, Gemini) read the same text and flag spans independently. prose-quorum then clusters what they flagged and applies a fix only when a consensus rule allows it. Everything else stays a suggestion, so the tool proposes and you decide.

- **Multi-model review with a consensus rule.** Run any mix of models as reviewers. `strict` applies a fix only when at least two models propose the identical rewrite. `agreed` and `loose` go further, with the trade-offs measured below.
- **Mechanical metrics, no model needed.** These cover sentence rhythm (burstiness), triads, intensifiers, contrast frames, transitions, dashes and repetition. A Russian linter built on [humanizer-ru](https://github.com/smixs/humanizer-ru) is included.
- **Structural "AI shape" score.** It answers 48 questions about how a page is built (purpose, audience, flow, voices, calls to action) and places the page among human-written and AI-written reference pages with a k-nearest-neighbour rarity percentile. It also names the structural choices that are typical of AI pages and rare in human ones.
- **Browser editor.** Open any text to see highlights, diffs, an agreement view and a focus mode. Edit inline, accept or undo every fix, and switch between EN and RU side by side. A running review can be cancelled.
- **MCP server.** Any agent can send text and get back an evaluation or a cleaned version (`clean_text`, `evaluate_text`, `open_text`, model management).
- **Agent skill** for Claude Code, Codex, Cursor and Pi.
- **Mac app** (`app/`, Rust): a menu-bar front door with a hotkey on selected text.
- **Cost tracking.** Every model call is logged with tokens and cost (`prose.py usage`), and clean runs have a spending cap.

## Screens

The start page (`python3 prose_quorum/serve.py`, then http://127.0.0.1:8765) takes a pasted text and lists recent documents. The editor works on one document at a time, in one language or two side by side. For a document opened from a file, **Save to file** keeps the frontmatter, makes a backup, and asks first if the file has changed since you opened it. Code blocks are left alone: they are neither measured nor reviewed.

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
| `agents.json` | the models you review with (edit at `/models` or with `prose.py models`; a custom command can only be added by editing this file) |
| `prose_quorum/` | the Python package |
| `prose_quorum/metrics.py` | mechanical measures: rhythm, triads, intensifiers, repetition |
| `prose_quorum/consensus.py` | consensus rules and clustering |
| `prose_quorum/review.py`, `acp.py`, `models.py` | model fan-out, prompts, parsing, model settings |
| `prose_quorum/shape.py` | structural questions, rarity and diagnosis |
| `prose_quorum/pipeline.py`, `mcp_server.py` | clean/evaluate pipeline and MCP tools |
| `prose_quorum/serve.py`, `docstore.py`, `build.py` | browser editor server and document store |
| `prose_quorum/humanizer/` | Russian linter (humanizer-ru submodule) |
| `web/` | start, editor, models and experiments pages |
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
