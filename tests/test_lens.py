"""The humanizer-ru lens and the review prompt it produces.

Run: python3 -m unittest tests.test_lens -v
"""
import unittest
from pathlib import Path

from prose_quorum.review import build_prompt, lenses, load_template

ROOT = Path(__file__).resolve().parent.parent


class HumanizerLens(unittest.TestCase):
    def test_lens_loads_for_russian(self):
        lens = lenses()["humanizer-ru"]
        self.assertEqual(lens["lang"], "ru")
        self.assertIsNone(lens["glossary"])

    def test_prompt_carries_the_hard_bans(self):
        p = build_prompt(load_template(ROOT / "data/templates/de-ai.md"), "ru", ["Абзац — один."],
                         lens=lenses()["humanizer-ru"])
        for phrase in ("не просто", "длинное тире", "правило трёх"):
            self.assertIn(phrase, p)

    def test_categories_still_come_from_the_template(self):
        # The lens adds the terminology category; everything else is the template's, not the lens's.
        p = build_prompt(load_template(ROOT / "data/templates/de-ai.md"), "ru", ["Абзац."],
                         lens=lenses()["humanizer-ru"])
        self.assertIn("terminology", p)
        self.assertIn("ai_tone", p)

    def test_lens_does_not_invent_its_own_output_contract(self):
        # The lens is layered *on* a template; a JSON schema or a category list in the lens would
        # compete with the template's and change what validate() accepts.
        body = lenses()["humanizer-ru"]["body"].lower()
        for forbidden in ("```", "\"cat\"", "- lang:", "severity:"):
            self.assertNotIn(forbidden, body)

    def test_all_thirty_eight_patterns_are_named(self):
        body = lenses()["humanizer-ru"]["body"]
        for n in ("38. машинный скелет текста", "1. отглагольные существительные", "23. мат-знаки в прозе"):
            self.assertIn(n, body)

    def test_lens_does_not_duplicate_the_catalogue_examples(self):
        # references/patterns.md carries «до/после» pairs; copying them into a lens turns them into
        # templates the model can paste verbatim, which the upstream skill warns against.
        body = lenses()["humanizer-ru"]["body"]
        self.assertNotIn("**До:**", body)
        self.assertNotIn("**После:**", body)


class ConsensusContract(unittest.TestCase):
    def test_a_lens_adds_no_template(self):
        from prose_quorum.review import templates
        self.assertEqual(sorted(templates()), ["de-ai", "jargon"])

    def test_every_lens_has_a_language_and_a_label(self):
        for name, lens in lenses().items():
            self.assertTrue(lens["label"], name)
            self.assertIn(lens["lang"], ("ru", "en"), name)


if __name__ == "__main__":
    unittest.main()
