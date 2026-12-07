#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = ["trafilatura>=1.12"]
# ///
"""Fetch the human reference pages of the shape pool from the Wayback Machine.

The human pages are other people's writing, so the repo ships only their URL index
(data/pool/human/INDEX.tsv) and the structural features read from them. This script
rebuilds the texts locally, for re-extraction, new rewrites ("python3 -m prose_quorum.shape mirror") or reading.

  uv run skills/pool-fetch/fetch_pool.py                 # all pages, archived snapshot
  uv run skills/pool-fetch/fetch_pool.py --only gkiser   # one page (repeatable)
  uv run skills/pool-fetch/fetch_pool.py --live          # current page instead of the snapshot
  python3 skills/pool-fetch/fetch_pool.py --check        # what is on disk vs the manifest, no network

Without uv it runs on plain Python too: it uses trafilatura when installed, else a
simpler built-in HTML-to-Markdown reader.
"""
import argparse
import hashlib
import re
import sys
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

UA = "Mozilla/5.0 (compatible; prose-quorum pool-fetch)"
WAYBACK = "https://web.archive.org/web/{ts}id_/{url}"   # id_ = the archived page as served, no toolbar


def find_repo(start):
    for d in [start, *start.parents]:
        if (d / "data" / "pool" / "human" / "INDEX.tsv").exists():
            return d
    sys.exit("can't find data/pool/human/INDEX.tsv: run from the prose-quorum repo or pass --repo")


def read_index(repo):
    lines = (repo / "data/pool/human/INDEX.tsv").read_text(encoding="utf-8").splitlines()
    head = lines[0].split("\t")
    return [dict(zip(head, l.split("\t"))) for l in lines[1:] if l.strip()]


def read_manifest(repo):
    mf = repo / "data/pool/manifest.tsv"
    if not mf.exists():
        return {}
    rows = [l.split("\t") for l in mf.read_text(encoding="utf-8").splitlines() if l and not l.startswith("#")]
    return {r[0]: r[2] for r in rows[1:] if len(r) >= 3}


def body_of(text):
    """Text without front matter, stripped: the same text prose_quorum/shape.py hashes."""
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            return parts[2].strip()
    return text.strip()


def sha1(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


# ---------- fetching ----------
def fetch(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                charset = r.headers.get_content_charset() or "utf-8"
                return raw.decode(charset, errors="replace"), r.geturl()
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"{url}: {last}")


def snapshot_url(row):
    src = row.get("source", "")
    ts = src.split(":", 1)[1].replace("-", "") if src.startswith("wayback:") else ""
    return WAYBACK.format(ts=ts or "2021", url=row["url"])


def snapshot_date(final_url, fallback):
    m = re.search(r"/web/(\d{8})", final_url)
    return f"{m[1][:4]}-{m[1][4:6]}-{m[1][6:8]}" if m else fallback


# ---------- HTML -> Markdown ----------
def to_markdown(html, url):
    try:
        import trafilatura
    except ImportError:
        return simple_markdown(html)
    md = trafilatura.extract(html, url=url, output_format="markdown", include_comments=False,
                             include_tables=True, include_links=False, include_images=False,
                             include_formatting=True, favor_recall=True)
    return (md or "").strip() or simple_markdown(html)


class _Reader(HTMLParser):
    """Headings, paragraphs and list items from <main>/<article> (or <body>), nav and footers dropped."""
    SKIP = {"script", "style", "nav", "header", "footer", "aside", "form", "noscript", "svg", "button"}
    BLOCKS = {"p": "", "li": "- ", "blockquote": "> ", **{f"h{i}": "#" * i + " " for i in range(1, 7)}}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.scope = 0          # depth inside main/article
        self.saw_scope = False
        self.blocks, self.cur, self.prefix = [], [], None
        self.scoped = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        if tag in ("main", "article"):
            self.scope += 1
            self.saw_scope = True
        if tag in self.BLOCKS:
            self._flush()
            self.prefix = self.BLOCKS[tag]
        if tag == "br":
            self.cur.append(" ")

    def handle_endtag(self, tag):
        if tag in self.BLOCKS:
            self._flush()
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag in ("main", "article") and self.scope:
            self._flush()
            self.scope -= 1

    def handle_data(self, data):
        if not self.skip and self.prefix is not None:
            self.cur.append(data)

    def _flush(self):
        text = re.sub(r"\s+", " ", "".join(self.cur)).strip()
        if text and self.prefix is not None:
            self.blocks.append((self.scope > 0, self.prefix + text))
        self.cur, self.prefix = [], None


def simple_markdown(html):
    r = _Reader()
    r.feed(html)
    r._flush()
    blocks = [b for inside, b in r.blocks if inside] if r.saw_scope else [b for _, b in r.blocks]
    return "\n\n".join(blocks).strip()


# ---------- main ----------
def write_page(path, row, md, final_url, live):
    words = len(md.split())
    date = time.strftime("%Y-%m-%d") if live else snapshot_date(final_url, row.get("source", "")[8:])
    front = (f'---\nurl: "{row["url"]}"\nfetched_from: {"live" if live else "wayback"}\n'
             f"snapshot_date: {date}\nfield: {row.get('field', '')}\nwords: {words}\n---\n\n")
    path.write_text(front + md + "\n", encoding="utf-8")
    return words


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", type=Path, help="prose-quorum checkout (default: found from the current folder)")
    ap.add_argument("--only", action="append", default=[], help="slug to fetch (repeatable)")
    ap.add_argument("--force", action="store_true", help="re-fetch pages that are already on disk")
    ap.add_argument("--live", action="store_true", help="fetch the current page, not the archived snapshot")
    ap.add_argument("--check", action="store_true", help="report what is on disk vs the manifest; no network")
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between requests (be kind to archive.org)")
    a = ap.parse_args()

    repo = (a.repo or find_repo(Path.cwd())).resolve()
    rows = [r for r in read_index(repo) if not a.only or r["slug"] in a.only]
    manifest = read_manifest(repo)
    human = repo / "data/pool/human"
    counts = {"fetched": 0, "same": 0, "differs": 0, "skipped": 0, "failed": 0, "missing": 0}

    for i, row in enumerate(rows):
        path = human / f"{row['slug']}.en.md"
        rel = f"human/{path.name}"
        if a.check:
            if not path.exists():
                counts["missing"] += 1
                print(f"missing  {row['slug']}")
                continue
            same = manifest.get(rel) == sha1(body_of(path.read_text(encoding="utf-8")))
            counts["same" if same else "differs"] += 1
            print(f"{'same' if same else 'differs':8} {row['slug']}")
            continue
        if path.exists() and not a.force:
            counts["skipped"] += 1
            continue
        src = row["url"] if a.live else snapshot_url(row)
        try:
            html, final = fetch(src)
            md = to_markdown(html, row["url"])
            if len(md.split()) < 50:
                raise RuntimeError(f"only {len(md.split())} words came out of {final}")
            words = write_page(path, row, md, final, a.live)
        except Exception as e:
            counts["failed"] += 1
            print(f"FAILED   {row['slug']}: {e}", file=sys.stderr)
            continue
        counts["fetched"] += 1
        same = manifest.get(rel) == sha1(body_of(path.read_text(encoding="utf-8")))
        counts["same" if same else "differs"] += 1
        print(f"fetched  {row['slug']}  {words} words (index: {row.get('words', '?')})"
              f"{'' if same else '  [text differs from the pooled version]'}")
        if i < len(rows) - 1:
            time.sleep(a.delay)

    print(", ".join(f"{k} {v}" for k, v in counts.items() if v))
    if counts["differs"]:
        print("Scoring still uses the stored features (looked up by the manifest's sha1). To re-read a "
              "page that differs: python3 -m prose_quorum.shape extract data/pool/human/<slug>.en.md, then "
              "python3 -m prose_quorum.shape manifest.")
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
