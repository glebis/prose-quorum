"""The shape pool scores without the third-party page texts: features are found through manifest.tsv."""
import shutil
import tempfile
import unittest
from pathlib import Path

from prose_quorum import shape

ROOT = Path(__file__).resolve().parent.parent


class PoolWithoutTexts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        shutil.copy(ROOT / "data/pool/manifest.tsv", self.tmp / "manifest.tsv")   # no page texts at all

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_every_manifest_page_loads_from_the_shipped_features(self):
        rows = shape.read_manifest(self.tmp)
        docs, missing = shape.load_pool(self.tmp, "pi-deepseek-flash")
        self.assertEqual(len(docs) + len(missing), len(rows))
        self.assertGreater(len(docs), 0.9 * len(rows))
        self.assertTrue({"human", "claude"} <= {g for _, g, _ in docs})

    def test_word_counts_come_from_the_manifest_when_the_text_is_absent(self):
        rel, (_, _, words) = next(iter(shape.read_manifest(self.tmp).items()))
        self.assertEqual(shape.pool_words(self.tmp / rel), words)

    def test_exclude_drops_a_page_and_its_rewrites(self):
        docs, _ = shape.load_pool(self.tmp, "pi-deepseek-flash", exclude={"mentoring"})
        self.assertFalse(any(shape.family(f) == "mentoring" for f, _, _ in docs))


if __name__ == "__main__":
    unittest.main()
