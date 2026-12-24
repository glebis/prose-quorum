#!/usr/bin/env python3
"""prose-quorum MCP server (stdio, MCP 2.0 / protocol 2026-07-28, official Python SDK v2).

Run: uv run --with "mcp>=2,<3" python -m prose_quorum.mcp_server      (port: env PROSE_EVAL_PORT, default 8765)
Every tool talks to the local serve.py over HTTP, starting it if needed, so the browser and agents share one store.
"""
if __package__ in (None, ""):  # run as a script (python prose_quorum/x.py): make the package importable
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import asyncio
import functools
import os
import sys
import threading
import time
import uuid
from urllib.parse import quote
from pathlib import Path
from typing import Any


from mcp.server.mcpserver import Context, MCPServer  # noqa: E402

from prose_quorum import cli as prose  # noqa: E402  (HTTP helpers: api, ensure_server, open_doc)

PORT = int(os.environ.get("PROSE_EVAL_PORT", "8765"))
mcp = MCPServer("prose-quorum")


def reported(fn):
    """Return failures as {"error": ...} so the agent sees the server's reason, not a generic tool error."""
    @functools.wraps(fn)
    def wrap(*a, **k):
        try:
            return fn(*a, **k)
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)}
    return wrap


@mcp.tool()
@reported
def open_text(text: str, title: str | None = None) -> dict[str, Any]:
    """Open a piece of text in the prose-quorum browser editor (measure, review, structure, auto-fix).
    Returns {id, url, meta}: give `url` to the user to open. The text has no source file, so it cannot be saved
    back (the user can download it); use get_text(id) to read the edited version later."""
    try:
        r = prose.open_doc(PORT, text, title, origin="mcp")
    except RuntimeError as e:
        return {"error": str(e)}
    return {"id": r["id"], "url": r["url"], "meta": r["meta"]}


@mcp.tool()
@reported
def open_file(path: str) -> dict[str, Any]:
    """Open a text or markdown file in the prose-quorum browser editor. Returns {id, url, meta}: give `url` to the user.
    The document remembers the file path, so save_doc(id) can write the edits back to it (with a backup)."""
    f = Path(path).expanduser().resolve()
    try:
        r = prose.open_doc(PORT, f.read_text(encoding="utf-8"), f.stem.split(".")[0], origin="file", path=str(f))
    except (RuntimeError, OSError) as e:
        return {"error": str(e)}
    return {"id": r["id"], "url": r["url"], "meta": r["meta"]}


@mcp.tool()
@reported
def get_text(id: str) -> dict[str, Any]:
    """Return the current text of a document, including edits made in the browser. Result: {meta, text}."""
    try:
        prose.ensure_server(PORT)
        return prose.api(PORT, "/api/doc?id=" + quote(id))
    except RuntimeError as e:
        return {"error": str(e)}


@mcp.tool()
@reported
def list_docs() -> dict[str, Any]:
    """List all documents in the store, newest first. Result: {docs: [{id, title, lang, words, opened, path, origin}]}."""
    prose.ensure_server(PORT)
    return {"docs": prose.api(PORT, "/api/docs")}


@mcp.tool()
@reported
def save_doc(id: str, overwrite_changed: bool = False) -> dict[str, Any]:
    """OVERWRITES the document's source file with its current edited text, after copying the file as it is on disk
    to a timestamped backup under data/docs/<id>/backups/. Only works for documents opened with open_file; others
    return an error. If the file changed on disk since it was opened, the call is refused with {error, changed: true}:
    tell the user, and pass overwrite_changed=true only if they say so. Ask the user before calling.
    Result: {path, backup}."""
    try:
        prose.ensure_server(PORT)
        meta = prose.api(PORT, "/api/doc?id=" + quote(id))["meta"]
        if not meta.get("path"):
            return {"error": "this document has no source file; only documents opened with open_file can be saved"}
        return prose.api(PORT, "/api/doc/save", {"id": id, "path": meta["path"], "force": overwrite_changed is True})
    except RuntimeError as e:
        return {"error": str(e), **({"changed": True} if "on disk" in str(e) or "no longer there" in str(e) else {})}


@mcp.tool()
@reported
def cleanup_docs(days: int, dry_run: bool = True) -> dict[str, Any]:
    """Find documents not opened for `days` days. With dry_run=true (default) only lists them as {would_delete: [...]}.
    With dry_run=false deletes them (their store files go to the Trash; source files are never touched) and returns
    {deleted: [...]}. Run the dry run first and confirm with the user."""
    prose.ensure_server(PORT)
    return prose.api(PORT, "/api/docs/cleanup", {"days": days, "dry_run": dry_run})


# ---------- clean and evaluate (pipeline.py): run in-process, results land in the same document store
JOBS: dict[str, dict[str, Any]] = {}


def doc_url(doc_id):
    return f"http://127.0.0.1:{PORT}/d/{quote(doc_id)}"


def finish(result):
    if isinstance(result, dict) and result.get("id"):
        other = prose.other_checkout(PORT)     # its server reads its own data/docs: this id would be a 404 there
        if other:
            result["url_note"] = (f"no link: the server on port {PORT} belongs to another copy of prose-quorum ({other}), which "
                                  f"does not have this document. Stop it, or set PROSE_EVAL_PORT to a free port.")
        else:
            result["url"] = doc_url(result["id"])
            result["url_note"] = "open in the browser editor to see every change (each can be undone) and the reviews; needs serve.py running"
    return result


async def run_job(kind, fn, wait, ctx):
    """Run a pipeline call in a worker thread. wait=True: stream progress notes and return the result.
    wait=False: return {job_id} at once; the caller polls get_job(job_id)."""
    job_id = uuid.uuid4().hex[:12]
    job = JOBS[job_id] = {"job_id": job_id, "kind": kind, "status": "running", "started": time.time(), "notes": []}
    loop = asyncio.get_running_loop()
    step = [0]

    def note(msg):
        job["notes"].append(msg)
        if wait and ctx is not None:
            step[0] += 1
            asyncio.run_coroutine_threadsafe(ctx.report_progress(step[0], None, msg), loop)

    def body():
        try:
            job["result"] = finish(fn(note))
            job["status"] = "done"
        except Exception as e:  # noqa: BLE001
            job["result"], job["status"] = {"error": str(e)[:500]}, "failed"
        job["seconds"] = round(time.time() - job["started"])

    if not wait:
        threading.Thread(target=body, daemon=True).start()
        return {"job_id": job_id, "status": "running", "note": "poll get_job(job_id); a review with several models takes 1-5 minutes"}
    await asyncio.to_thread(body)
    return job["result"]


@mcp.tool()
async def clean_text(text: str, preset: str = "strict", agents: list[str] | None = None, template: str = "de-ai",
                     lens: str | None = None, lang: str | None = None, rounds: int = 1, max_cost_usd: float = 1.0,
                     score_shape: bool = False, judge: str | None = None, title: str | None = None,
                     steps: list[dict[str, Any]] | None = None, wait: bool = True,
                     ctx: Context | None = None) -> dict[str, Any]:
    """Clean a text of AI-typical writing and return the full cleaned text. Several models review it; only the
    fixes that pass the preset's agreement rule are applied, so meaning is kept. Takes 1-5 minutes.

    Every option is optional:
    - preset: "strict" (default; all reviewers, only fixes two models wrote identically; keeps meaning, few changes),
      "structure" (up to two structural edits away from AI-typical page shape; English only),
      "structure+strict", "agreed" (more changes, but lost meaning in our tests), "quick" (one reviewer, cheap).
    - steps: instead of a preset, e.g. [{"op": "structure", "top": 1}, {"op": "review", "rule": "agreed", "agents": [...]}]
    - agents: reviewers (default claude, pi-deepseek, codex-sol, codex-astra; see list_options). template: review
      instructions ("de-ai" or "jargon"). lens: domain lens with a glossary (e.g. "medical-ru"). lang: auto-detected.
    - rounds: repeat the last review step (1-3). max_cost_usd: stop between steps once pay-per-use spend passes this.
    - score_shape: also score structural rarity before/after (English; ~6 extra model reads).
    - judge: an agent id that scores meaning preservation 1-5 and lists anything lost or added.
    - wait: false returns {job_id} at once; poll get_job.

    Returns {text, changed, steps: [{applied, changes: [{paragraph, before, after, why, agreed_by}],
    left_for_author, open_findings}], metrics: {before, after, change}, cost, url, id}. Give the user `url` to
    review the changes in the editor; `open_findings` are issues the models raised but did not agree to fix."""
    from prose_quorum import pipeline
    return await run_job("clean", lambda note: pipeline.clean(
        text, preset=preset, steps=steps, agents=agents, template=template, lens=lens, lang=lang, rounds=rounds,
        max_cost_usd=max_cost_usd, score_shape=score_shape, judge=judge, title=title, progress=note), wait, ctx)


@mcp.tool()
async def evaluate_text(text: str, mode: str = "quick", agents: list[str] | None = None, template: str = "de-ai",
                        lens: str | None = None, lang: str | None = None, title: str | None = None,
                        max_cost_usd: float = 1.0, wait: bool = True, ctx: Context | None = None) -> dict[str, Any]:
    """Evaluate how AI-like a text reads, without changing it.

    - mode "quick" (default): local metrics only, in seconds, no model calls: sentence rhythm (burstiness),
      lexical diversity, AI-typical patterns per 1,000 words; for Russian also the humanizer lint gate.
    - mode "full": also a multi-model review (findings ranked by how many models agree, with proposed fixes) and
      the structural rarity percentile against 95 human and AI pool texts (English). Takes 1-5 minutes, and
      creates a store document whose `url` shows the review in the browser editor.
    Other options as in clean_text. wait=false returns {job_id}; poll get_job."""
    from prose_quorum import pipeline
    return await run_job("evaluate", lambda note: pipeline.evaluate(
        text, mode=mode, agents=agents, template=template, lens=lens, lang=lang, title=title,
        max_cost_usd=max_cost_usd, progress=note), wait, ctx)


@mcp.tool()
@reported
def get_job(job_id: str) -> dict[str, Any]:
    """Status of a clean_text / evaluate_text call started with wait=false: {status: running|done|failed, notes,
    result}. Jobs live in this server process only."""
    job = JOBS.get(job_id)
    if not job:
        return {"error": "no such job (jobs are kept only while this MCP server runs)"}
    return {k: v for k, v in job.items() if k != "started"}


@mcp.tool()
@reported
def list_options() -> dict[str, Any]:
    """What clean_text / evaluate_text accept: presets, agents (billing: api = money spent, subscription =
    covered by a plan), review templates, lenses, and the default reviewers."""
    from prose_quorum import pipeline
    from prose_quorum.acp import agents
    from prose_quorum.review import lenses, templates
    return {"presets": pipeline.PRESET_NOTES, "default_agents": pipeline.reviewers(),
            "agents": {k: {"label": v.get("label"), "billing": v.get("billing")} for k, v in agents().items()},
            "templates": sorted(templates()), "lenses": sorted(lenses()), "rules": consensus_rules()}


# ---------- the model list (agents.json), through models.py: validated, backed up before each write.
# No tool here takes or returns a key: setup_status says which are missing and gives the command for the person to run.

@mcp.tool()
@reported
def setup_status() -> dict[str, Any]:
    """What this machine has: CLIs (claude-agent-acp, codex, pi, gemini, agy, sops) with versions and install commands,
    which keys are present (never their values) with the command to add one, and each model's last test."""
    from prose_quorum import models
    return models.setup_status()


@mcp.tool()
@reported
def list_models() -> dict[str, Any]:
    """Every model in agents.json: id, label, runner, model id, billing, enabled, panel (default reviewers), default, last test."""
    from prose_quorum import models
    return {"models": models.listing(), "runners": list(models.RUNNERS)}


@mcp.tool()
@reported
def available_models(runner: str = "antigravity-cli") -> dict[str, Any]:
    """Discover the signed-in Antigravity account's available model IDs. No review or quota use."""
    from prose_quorum import models
    return {"models": models.available(runner)}


@mcp.tool()
@reported
def add_model(id: str, runner: str, model: str | None = None, label: str | None = None) -> dict[str, Any]:
    """Add a model. runner: claude | claude-acp | codex | pi | gemini | antigravity-cli. model: the runner's model id
    (codex: gpt-6.2-sol; pi: an OpenRouter id such as deepseek/deepseek-flash-latest). A custom command can only be
    added by the person, in agents.json.
    The command, billing and parser are filled in. Gemini models start off (no prepaid credit). Test it with test_model."""
    from prose_quorum import models
    models.add(id, runner, model, label)
    return {"models": models.listing()}


@mcp.tool()
@reported
def update_model(id: str, enabled: bool | None = None, panel: bool | None = None, default: bool | None = None,
                 label: str | None = None, model: str | None = None) -> dict[str, Any]:
    """Change one model: turn it on or off, add it to or drop it from the panel (the default reviewers),
    make it the default (default=true), rename it, or point it at another model id (the command is rebuilt)."""
    from prose_quorum import models
    models.update(id, enabled=enabled, panel=panel, default=default, label=label, model=model)
    return {"models": models.listing()}


@mcp.tool()
@reported
def remove_model(id: str) -> dict[str, Any]:
    """Delete a model from agents.json (the previous file is backed up as agents.json.bak-<time>)."""
    from prose_quorum import models
    models.remove(id)
    return {"models": models.listing()}


@mcp.tool()
@reported
def test_model(id: str) -> dict[str, Any]:
    """Send one short prompt to a model: {ok, seconds, cost?, error?}. Logged to usage like any call; costs a fraction of a cent on API models."""
    from prose_quorum import models
    return models.test(id)


def consensus_rules():
    from prose_quorum import consensus
    return consensus.RULES


if __name__ == "__main__":
    mcp.run("stdio")
