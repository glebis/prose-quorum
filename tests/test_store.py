"""The document store: what a reload shows, what a save writes, and what must never be lost.

Run: python3 -m unittest tests.test_store -v
"""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from prose_quorum import docstore, files
from prose_quorum.metrics import analyse, kind_of, split_frontmatter, split_paragraphs, strip_frontmatter

PARS = ["One is the first paragraph here.", "Two is the second paragraph here.",
        "Three is the third paragraph here.", "Four is the fourth paragraph here."]
TEXT = "\n\n".join(PARS) + "\n"


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.patches = [mock.patch.object(docstore, "DOCS", self.dir / "docs"),
                        mock.patch.object(files, "LOCKS", self.dir / "locks")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def edit(self, doc, p, after, pars, **kw):
        """One edit as the page sends it: the event, and the whole text it leads to."""
        ev = {"type": "edit", "lang": "en", "p": p, "before": pars[p], "after": after, **kw}
        pars[p] = after
        return docstore.append_event(doc, "en", ev, "\n\n".join(x for x in pars if x.strip()) + "\n")

    def shown(self, doc):
        """What the viewer shows after a load: the rendered paragraphs with the history replayed."""
        base = split_paragraphs(strip_frontmatter(docstore.page_state(doc)))
        return docstore.replay(base, files.read_jsonl(docstore.history_path(doc)), "en")

    # ---- reload
    def test_a_deleted_paragraph_takes_no_other_with_it_after_a_reload(self):
        doc, pars = docstore.create(TEXT)["id"], list(PARS)
        self.edit(doc, 1, "", pars)
        self.assertEqual(self.shown(doc), [PARS[0], "", PARS[2], PARS[3]])
        pars = self.shown(doc)                      # reloaded; the next edit writes the text back
        self.edit(doc, 3, "Four, edited after the reload.", pars)
        self.assertEqual(split_paragraphs(docstore.current_text(doc)), [PARS[0], PARS[2], "Four, edited after the reload."])

    def test_undo_works_after_a_reload(self):
        doc, pars = docstore.create(TEXT)["id"], list(PARS)
        n = self.edit(doc, 0, "One, changed.", pars)["n"]
        self.assertEqual(self.shown(doc)[0], "One, changed.")
        docstore.append_event(doc, "en", {"type": "undo", "of": n, "lang": "en", "p": 0}, TEXT)
        self.assertEqual(self.shown(doc), PARS)

    def test_a_history_from_before_the_fix_keeps_the_text_the_person_last_saw(self):
        doc = docstore.create(TEXT)["id"]
        seen = "\n\n".join([PARS[0], PARS[2], "Four, edited."]) + "\n"
        # paragraph 2 deleted, page reloaded, then "paragraph 3 of what is left" edited: p=2 now means Four
        for ev in ({"n": 1, "type": "dismiss", "id": "x", "lang": "en", "p": 0},
                   {"n": 2, "type": "edit", "lang": "en", "p": 1, "before": PARS[1], "after": ""},
                   {"n": 3, "type": "edit", "lang": "en", "p": 2, "before": PARS[3], "after": "Four, edited."}):
            files.append_jsonl(docstore.history_path(doc), ev)
        docstore.edited_path(doc, "en").write_text(seen)
        self.assertEqual(self.shown(doc), split_paragraphs(seen))
        self.assertEqual(self.shown(doc), split_paragraphs(seen))        # and again: the rebase happens once
        kept = list((docstore.DOCS / doc).glob("history-*.jsonl"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(files.read_jsonl(kept[0])), 3)
        self.assertEqual([e["type"] for e in files.read_jsonl(docstore.history_path(doc))], ["dismiss"])
        self.edit(doc, 0, "One, after.", self.shown(doc))
        self.assertEqual(self.shown(doc)[0], "One, after.")

    # ---- two writers
    def test_an_event_that_does_not_follow_the_last_one_is_refused(self):
        doc = docstore.create(TEXT)["id"]
        self.edit(doc, 0, "Tab A.", list(PARS), n=1)
        with self.assertRaises(docstore.Conflict):
            self.edit(doc, 1, "Tab B.", list(PARS), n=1)
        self.assertEqual(len(files.read_jsonl(docstore.history_path(doc))), 1)
        self.assertIn("Tab A.", docstore.current_text(doc))

    def test_concurrent_appends_all_land(self):
        f = self.dir / "x.jsonl"

        def add(k):
            for i in range(20):
                with files.locked(f):
                    n = len(files.read_jsonl(f))
                    files.append_jsonl(f, {"n": n, "k": k, "i": i})
        ts = [threading.Thread(target=add, args=(k,)) for k in range(6)]
        [t.start() for t in ts], [t.join() for t in ts]
        self.assertEqual([r["n"] for r in files.read_jsonl(f)], list(range(120)))

    def test_line_separators_inside_a_text_do_not_break_the_history(self):
        doc = docstore.create(TEXT)["id"]
        odd = "Pasted\u2028from\u0085somewhere\x0codd."
        self.edit(doc, 0, odd, list(PARS))
        self.assertEqual(files.read_jsonl(docstore.history_path(doc))[0]["after"], odd)
        with docstore.history_path(doc).open("a") as f:
            f.write('{"n": 2, "type": "ed')                       # cut short by a crash
        self.assertEqual(len(files.read_jsonl(docstore.history_path(doc))), 1)

    # ---- saving to the source file
    def opened(self, content, name="post.md"):
        f = self.dir / name
        f.write_bytes(content.encode())
        return f, docstore.create(f.read_text(), path=str(f), origin="file")["id"]

    def test_save_keeps_the_frontmatter(self):
        front = "---\ntitle: My post\ntags:\n  - a\n---\n\n"
        f, doc = self.opened(front + TEXT)
        pars = list(PARS)
        self.edit(doc, 0, "One, changed.", pars)
        docstore.save(doc)
        self.assertEqual(f.read_text(), front + "\n\n".join(pars) + "\n")

    def test_save_does_not_overwrite_a_file_changed_elsewhere(self):
        f, doc = self.opened(TEXT)
        self.edit(doc, 0, "One, changed here.", list(PARS))
        f.write_text("Changed in another editor.\n")
        with self.assertRaises(docstore.Conflict):
            docstore.save(doc)
        self.assertEqual(f.read_text(), "Changed in another editor.\n")
        r = docstore.save(doc, force=True)
        self.assertIn("One, changed here.", f.read_text())
        self.assertEqual(Path(r["backup"]).read_text(), "Changed in another editor.\n")
        docstore.save(doc)                                          # our own save is not "changed elsewhere"

    def test_a_missing_file_is_not_recreated_unasked(self):
        f, doc = self.opened(TEXT)
        f.unlink()
        with self.assertRaises(docstore.Conflict):
            docstore.save(doc)
        self.assertFalse(f.exists())

    def test_two_saves_in_one_second_keep_both_backups(self):
        f, doc = self.opened(TEXT)
        a = docstore.save(doc)["backup"]
        self.edit(doc, 0, "One, changed.", list(PARS))
        b = docstore.save(doc)["backup"]
        self.assertNotEqual(a, b)
        self.assertEqual(Path(a).read_text(), TEXT)

    def test_windows_line_endings_survive(self):
        f, doc = self.opened(TEXT.replace("\n", "\r\n"))
        self.edit(doc, 0, "One, changed.", list(PARS))
        docstore.save(doc)
        self.assertNotIn(b"\n", f.read_bytes().replace(b"\r\n", b""))

    def test_a_link_is_judged_by_the_file_it_points_to(self):
        (self.dir / "config.toml").write_text("a = 1\n")
        link = self.dir / "note.md"
        os.symlink(self.dir / "config.toml", link)
        with self.assertRaises(ValueError):
            docstore.create(TEXT, path=str(link), origin="file")

    def test_delete_without_a_trash_command_still_only_moves(self):
        doc = docstore.create(TEXT)["id"]
        with mock.patch("shutil.which", return_value=None), mock.patch.object(docstore.sys, "platform", "linux"):
            docstore.delete(doc)
        self.assertIsNone(docstore.get(doc))
        self.assertEqual(docstore.list_docs(), [])
        self.assertTrue((docstore.DOCS / ".trash" / doc / "source.en.md").exists())


class Markdown(unittest.TestCase):
    def test_a_rule_is_not_frontmatter(self):
        for text in ("---\n\nFirst part of the page.\n\n---\n\nSecond part.", "---\nabc", "---"):
            self.assertEqual(strip_frontmatter(text), text)

    def test_frontmatter_round_trips(self):
        for text in ("---\ntitle: x\n---\n\nBody.\n", "---\na: 1\n# note\nb:\n  - c\n---\nBody", "\ufeff---\na: 1\n---\n\nBody",
                     "---\r\na: 1\r\n---\r\n\r\nBody", "No front.\n\n---\n\nEnd."):
            front, body = split_frontmatter(text)
            self.assertEqual(front + body, text)
        self.assertEqual(strip_frontmatter("---\ntitle: a --- b\n---\n\nBody.\n"), "Body.")

    def test_a_code_block_is_one_paragraph_and_not_prose(self):
        code = "```python\na = 1\n\n\nb = 2\n```"
        self.assertEqual(split_paragraphs(f"Before.\n\n{code}\n\nAfter."), ["Before.", code, "After."])
        self.assertEqual(split_paragraphs("Stray ``` here.\n\n```\n\nstill prose"), ["Stray ``` here.", "```", "still prose"])
        self.assertEqual([kind_of(p) for p in ("# H", code, "- a", "2. b", "* c", "**bold** text", "3.5 percent")],
                         ["heading", "code", "list", "list", "list", "prose", "prose"])

    def test_texts_without_a_sentence_can_be_measured(self):
        with tempfile.TemporaryDirectory() as d:
            for body in ("", "# Only a heading\n", "```\nx\n```\n"):
                f = Path(d) / "x.en.md"
                f.write_text(body)
                self.assertEqual(analyse(f)["doc"]["words"], 0)


if __name__ == "__main__":
    unittest.main()
