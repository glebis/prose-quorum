#!/usr/bin/env python3
"""Charts for the CLI: standalone SVG (light/dark aware), a one-file HTML report, and terminal bars.

Same visual language as the viewer: human pages in the accent blue, AI pages in neutral grey (named
by label, never by colour alone), "this page" in one highlight colour. Every mark has a <title> tooltip.
"""
import html
import math
import statistics

GROUP_NAME = {"human": "Human pages", "claude": "Claude", "gemini-argon": "Gemini 4 Argon", "gemini": "Gemini",
              "pi-deepseek": "DeepSeek V4 Pro (pi)", "codex-sol": "Codex Sol", "codex-astra": "Codex Astra", "gemini-neon": "Gemini 4 Neon"}
DIM_NAME = {"purpose": "Purpose", "audience": "Audience", "structure_flow": "Structure and flow",
            "explanation": "Explanation", "evidence": "Evidence", "voices": "Voices", "actionability": "Actionability",
            "commercial_integration": "Sales pitch", "timeliness": "Timeliness", "page_format": "Page format"}
METRIC_ROWS = [  # key, label, better direction (None = no direction)
    ("sent_len_mean", "Mean sentence length (words)", None),
    ("burstiness_cv", "Rhythm variation (CV; low = uniform)", "up"),
    ("mtld", "Vocabulary range (MTLD)", None),
    ("triad_per_1k", "Three-item lists", "down"),
    ("contrast_per_1k", "“Not X but Y” contrasts", "down"),
    ("intensifier_per_1k", "Intensifiers", "down"),
    ("transition_per_1k", "Sentence-initial connectors", "down"),
    ("dash_parenthetical_per_1k", "Dashes as asides", "down"),
    ("bold_lead_per_1k", "Bold-led list items", None),
]

STYLE = """
:root { --paper:#f7f8f6; --sheet:#fff; --ink:#1c2330; --muted:#5d6675; --rule:#dde1e4; --accent:#2c56c9;
  --hi:#c2362f; --good:#1d7a3e; --bad:#c2362f; --f-ui: system-ui, -apple-system, "Segoe UI", sans-serif;
  --f-mono: ui-monospace, Menlo, monospace }
@media (prefers-color-scheme: dark) { :root { --paper:#14171c; --sheet:#1b1f26; --ink:#e6e8ec; --muted:#9aa3b1;
  --rule:#2d333d; --accent:#8aa8ff; --hi:#f08a83; --good:#7fd69a; --bad:#f08a83 } }
svg text { font: 12px var(--f-ui); fill: var(--muted) } svg text.v { font: 12px var(--f-mono); fill: var(--ink) }
svg text.t { font: 600 13px var(--f-ui); fill: var(--ink) }
"""
esc = lambda s: html.escape(str(s), quote=True)


def _svg(w, h, body, label):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" role="img" aria-label="{esc(label)}">'
            f"<style>{STYLE}</style>{body}</svg>")


# ---------- rhythm: sentence lengths in reading order (small multiples share one y scale)
def rhythm_svg(versions, title="Sentence length in reading order"):
    """versions: [(label, [words per sentence, ...]), ...]"""
    W, rowH, top, left, gut = 640, 120, 26, 34, 84
    ymax = max(max(v) for _, v in versions if v) or 1
    ymax = int(math.ceil(ymax / 10.0) * 10)
    H = top + rowH * len(versions) + 8
    b = f'<text class="t" x="0" y="15">{esc(title)}</text>'
    for r, (label, lens) in enumerate(versions):
        y0, ph = top + r * rowH, rowH - 34
        y = lambda v: y0 + 16 + ph * (1 - v / ymax)
        b += f'<text x="{left}" y="{y0 + 10}">{esc(label)} · {len(lens)} sentences</text>'
        for t in (0, ymax // 2, ymax):
            b += f'<line x1="{left}" x2="{W - gut}" y1="{y(t):.1f}" y2="{y(t):.1f}" stroke="var(--rule)"/><text x="{left - 6}" y="{y(t) + 4:.1f}" text-anchor="end">{t}</text>'
        n = max(len(lens), 1)
        bw = (W - gut - left) / n
        for i, v in enumerate(lens):
            x, top_y = left + i * bw, y(v)
            b += (f'<rect x="{x + 1:.1f}" y="{top_y:.1f}" width="{max(bw - 2, 1):.1f}" height="{y(0) - top_y:.1f}" rx="{min(2, bw / 4):.1f}" fill="var(--accent)" fill-opacity="0.75">'
                  f"<title>Sentence {i + 1}: {v} words</title></rect>")
        if lens:
            m = statistics.mean(lens)
            b += (f'<line x1="{left}" x2="{W - gut}" y1="{y(m):.1f}" y2="{y(m):.1f}" stroke="var(--ink)" stroke-dasharray="4 3"/>'
                  f'<text class="v" x="{W - gut + 6}" y="{y(m) + 4:.1f}">mean {m:.1f}</text>')
    return _svg(W, H, b, title)


# ---------- structural rarity: violins per source, this page (and versions) as lines with their range
def kde(vals, bw=7):
    xs = [i * 2 for i in range(51)]
    return [(x, sum(math.exp(-0.5 * ((x - v) / bw) ** 2) for v in vals) / (len(vals) * bw * math.sqrt(2 * math.pi))) for x in xs]


def violins_svg(groups, targets, title="Structural rarity percentile by source"):
    """groups: {name: [pct...]}; targets: [{label, pct, lo?, hi?}]"""
    G = sorted(groups.items(), key=lambda g: g[0] != "human")
    W, H, top, bot, left = 600, 300, 40, 30, 40
    colW = (W - 150 - left) / len(G)
    y = lambda v: top + (H - top - bot) * (1 - v / 100)
    dens = [kde(v) for _, v in G]
    maxd = max(d for ds in dens for _, d in ds) or 1
    b = f'<text class="t" x="0" y="15">{esc(title)}</text>'
    for t in (0, 25, 50, 75, 100):
        b += (f'<line x1="{left}" x2="{W - 150}" y1="{y(t):.1f}" y2="{y(t):.1f}" stroke="var(--rule)"{" stroke-dasharray=\"4 4\"" if t == 50 else ""}/>'
              f'<text x="{left - 6}" y="{y(t) + 4:.1f}" text-anchor="end">{t}</text>')
    for i, ((g, vals), ds) in enumerate(zip(G, dens)):
        cx, half, human = left + colW * (i + 0.5), colW * 0.4, g == "human"
        pts = [(cx + half * d / maxd, y(v)) for v, d in ds] + [(cx - half * d / maxd, y(v)) for v, d in reversed(ds)]
        md = statistics.median(vals)
        b += (f'<path d="M{"L".join(f"{a:.1f},{c:.1f}" for a, c in pts)}Z" fill="{"var(--accent)" if human else "var(--rule)"}" '
              f'fill-opacity="{0.8 if human else 1}" stroke="var(--muted)" stroke-width="0.8"><title>{esc(GROUP_NAME.get(g, g))}: {len(vals)} pages, median {md:.0f}</title></path>'
              f'<line x1="{cx - half * 0.6:.1f}" x2="{cx + half * 0.6:.1f}" y1="{y(md):.1f}" y2="{y(md):.1f}" stroke="{"var(--sheet)" if human else "var(--ink)"}" stroke-width="2"/>'
              f'<text class="v" x="{cx:.1f}" y="{top - 8}" text-anchor="middle">{md:.0f}</text>'
              f'<text x="{cx:.1f}" y="{H - 8}" text-anchor="middle">{esc(GROUP_NAME.get(g, g))} · {len(vals)}</text>')
    for k, t in enumerate(targets):
        yy = y(t["pct"])
        if t.get("lo") is not None:
            b += f'<rect x="{left}" y="{y(t["hi"]):.1f}" width="{W - 150 - left}" height="{max(y(t["lo"]) - y(t["hi"]), 1):.1f}" fill="var(--hi)" fill-opacity="0.10"/>'
        rng = f' (range {t["lo"]:.0f}–{t["hi"]:.0f})' if t.get("lo") is not None else ""
        b += (f'<line x1="{left}" x2="{W - 150}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="var(--hi)" stroke-width="2"{" stroke-dasharray=\"5 3\"" if k else ""}>'
              f'<title>{esc(t["label"])}: {t["pct"]:.0f}{rng}</title></line>'
              f'<text class="v" x="{W - 144}" y="{yy + 4:.1f}">{esc(t["label"])} · {t["pct"]:.0f}</text>')
    return _svg(W, H, b, title)


# ---------- per-dimension rarity: horizontal bars 0-100 (two versions -> paired bars)
def dims_svg(versions, title="Rarity by structural dimension (100 = rarest, most human-like)"):
    """versions: [(label, {dim: pct}), ...]; first version sets the order (most AI-typical first)."""
    order = sorted(versions[0][1], key=lambda d: versions[0][1][d])
    n, rowH, left, W = len(versions), 14 * len(versions) + 10, 150, 600
    H = 30 + rowH * len(order) + (22 if n > 1 else 0)
    x = lambda v: left + (W - left - 40) * v / 100
    b = f'<text class="t" x="0" y="15">{esc(title)}</text>'
    for t in (0, 50, 100):
        b += f'<line x1="{x(t):.1f}" x2="{x(t):.1f}" y1="24" y2="{30 + rowH * len(order)}" stroke="var(--rule)"/>'
    for r, d in enumerate(order):
        y0 = 30 + r * rowH
        b += f'<text x="{left - 8}" y="{y0 + 7 + 7 * n:.1f}" text-anchor="end">{esc(DIM_NAME.get(d, d))}</text>'
        for k, (label, vals) in enumerate(versions):
            v = vals.get(d, 0)
            b += (f'<rect x="{left}" y="{y0 + k * 14:.1f}" width="{max(x(v) - left, 2):.1f}" height="10" rx="3" '
                  f'fill="{"var(--accent)" if k == 0 else "var(--muted)"}"><title>{esc(label)} · {esc(DIM_NAME.get(d, d))}: {v:.0f}</title></rect>'
                  f'<text class="v" x="{x(v) + 6:.1f}" y="{y0 + k * 14 + 9:.1f}">{v:.0f}</text>')
    if n > 1:
        yl = 30 + rowH * len(order) + 14
        b += "".join(f'<rect x="{left + k * 150}" y="{yl - 9}" width="10" height="10" rx="2" fill="{"var(--accent)" if k == 0 else "var(--muted)"}"/>'
                     f'<text x="{left + k * 150 + 16}" y="{yl}">{esc(label)}</text>' for k, (label, _) in enumerate(versions))
    return _svg(W, H, b, title)


# ---------- structure diagnosis: share of human vs AI pages making each flagged choice
def flags_svg(flags, title="AI-typical structural choices of this page"):
    left, W, rowH = 300, 640, 40
    H = 46 + rowH * max(len(flags), 1)
    x = lambda v: left + (W - left - 50) * v
    b = (f'<text class="t" x="0" y="15">{esc(title)}</text>'
         f'<rect x="{left}" y="24" width="10" height="10" rx="2" fill="var(--accent)"/><text x="{left + 16}" y="33">Human pages</text>'
         f'<rect x="{left + 120}" y="24" width="10" height="10" rx="2" fill="var(--muted)"/><text x="{left + 136}" y="33">AI pages</text>')
    if not flags:
        return _svg(W, H, b + '<text x="0" y="60">No structural choice is clearly more common in the AI pages.</text>', title)
    for r, f in enumerate(flags):
        y0 = 46 + r * rowH
        lab = f'{f["qid"].split("_", 1)[1].replace("_", " ")}: {f["value"].replace("_", " ")}' + (" · unsure" if not f["stable"] else "") + (" · partly length" if f.get("length_linked") else "")
        b += f'<text x="{left - 8}" y="{y0 + 15}" text-anchor="end">{esc(lab[:44])}<title>{esc(f["question"])}</title></text>'
        for k, (key, col) in enumerate((("human", "var(--accent)"), ("ai", "var(--muted)"))):
            v = f[key]
            b += (f'<rect x="{left}" y="{y0 + k * 14}" width="{max(x(v) - left, 2):.1f}" height="10" rx="3" fill="{col}">'
                  f'<title>{"Human" if k == 0 else "AI"} pages making this choice: {v * 100:.0f}%</title></rect>'
                  f'<text class="v" x="{x(v) + 6:.1f}" y="{y0 + k * 14 + 9}">{v * 100:.0f}%</text>')
    return _svg(W, H, b, title)


# ---------- tables and the report
def metrics_table_html(versions):
    """versions: [(label, doc_metrics), ...]; colours the last column against the first by direction."""
    head = "".join(f"<th class=n>{esc(l)}</th>" for l, _ in versions)
    rows = ""
    for k, label, better in METRIC_ROWS:
        cells = ""
        for i, (_, d) in enumerate(versions):
            v, cls = d.get(k), ""
            if i and better and v is not None and abs(v - versions[0][1][k]) >= 0.01:
                cls = "good" if (v < versions[0][1][k]) == (better == "down") else "bad"
            cells += f'<td class="n {cls}">{v}</td>'
        rows += f"<tr><td>{esc(label)}</td>{cells}</tr>"
    return f"<table><tr><th>Measure (per 1,000 words)</th>{head}</tr>{rows}</table>"


def report_html(title, sections):
    """sections: [(heading, html_or_svg, note), ...] -> one self-contained page."""
    body = "".join(f"<section><h2>{esc(h)}</h2>{c}{f'<p class=note>{esc(n)}</p>' if n else ''}</section>" for h, c, n in sections)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title><style>{STYLE}
body {{ margin:0; background:var(--paper); color:var(--ink); font: 15px/1.5 var(--f-ui) }}
main {{ max-width: 760px; margin: 0 auto; padding: 32px 18px 64px; display:grid; gap:22px }}
h1 {{ font-size: 1.4rem; margin: 0 }} h2 {{ font-size: 1rem; margin: 0 0 10px }}
section {{ background:var(--sheet); border:1px solid var(--rule); border-radius:10px; padding:16px 18px }}
svg {{ max-width:100%; height:auto; display:block }}
table {{ border-collapse: collapse; width:100%; font-size: 0.88rem }} td, th {{ padding: 4px 8px; border-bottom:1px solid var(--rule); text-align:left; vertical-align: top }}
th {{ color:var(--muted); font-weight:500 }} td.n, th.n {{ text-align:right; font-family: var(--f-mono); white-space:nowrap }}
td.good {{ color:var(--good) }} td.bad {{ color:var(--bad) }} .note {{ color:var(--muted); font-size:0.85rem; margin:10px 0 0 }}
del {{ color:var(--bad) }} ins {{ color:var(--good); text-decoration:none; background: color-mix(in srgb, var(--good) 14%, transparent) }}
</style></head><body><main><h1>{esc(title)}</h1>{body}</main></body></html>"""


# ---------- terminal
BLOCKS = "▁▂▃▄▅▆▇█"


def tbar(v, width=24, full=1.0):
    n = max(0, min(width, round(width * v / full)))
    return "█" * n + "·" * (width - n)


def spark(vals):
    if not vals:
        return ""
    m = max(vals) or 1
    return "".join(BLOCKS[min(7, int(7 * v / m))] for v in vals)
