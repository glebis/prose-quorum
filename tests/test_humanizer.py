"""humanizer-ru wrapper: anchoring findings back onto paragraph offsets.

Run: python3 -m unittest tests.test_humanizer -v
"""
import re
import unittest

from prose_quorum.humanizer.lint import _doc_view, _word_end, lint_text, verdict


class Anchoring(unittest.TestCase):
    def test_empty_text_is_clean(self):
        out = lint_text("")
        self.assertEqual((out["errors"], out["warnings"], out["verdict"], out["items"]), (0, 0, "clean", []))

    def test_em_dash_is_a_hard_ban_at_its_own_offset(self):
        text = "Москва — столица России."
        item = next(i for i in lint_text(text)["items"] if i["kind"] == "ERROR")
        self.assertIn("23", item["rule"])
        self.assertEqual(item["p"], 0)
        self.assertEqual(text[item["start"]:item["end"]], "—")

    def test_negative_parallelism_anchors_on_the_phrase(self):
        text = "Это не просто инструмент, а новый взгляд на работу."
        item = next(i for i in lint_text(text)["items"] if i["kind"] == "ERROR")
        self.assertEqual(item["start"], text.index("не просто"))

    def test_marker_phrase_anchors_at_its_first_character(self):
        text = "Важно отметить, что результат зависит от контекста и настроек."
        item = next(i for i in lint_text(text)["items"] if i["rule"] == "важно отметить")
        self.assertEqual(item["start"], 0)

    def test_marker_phrase_deep_in_a_long_line_anchors_where_it_is(self):
        # Upstream's excerpt for a marker is the first 70 characters of the line,
        # so anchoring on the excerpt would point at the paragraph's first word.
        prefix = "Совершенно нейтральное вступление без единой находки, просто слова. "
        text = prefix + "Важно отметить, что вывод напрашивается сам собой."
        item = next(i for i in lint_text(text)["items"] if i["rule"] == "важно отметить")
        self.assertEqual(item["start"], text.index("Важно отметить"))

    def test_chat_artifact_is_an_error(self):
        out = lint_text("Источник:contentReference[oaicite:3]{index=3}")
        self.assertEqual(out["errors"], 1)
        self.assertNotEqual(out["verdict"], "clean")

    def test_every_item_carries_no_fix(self):
        out = lint_text("Москва — столица. Важно отметить, что это не просто так, а закон.")
        self.assertTrue(out["items"])
        self.assertTrue(all(i["fix"] is None for i in out["items"]))

    def test_paragraph_index_and_offset_are_local_to_that_paragraph(self):
        text = "Первый абзац без находок.\n\nВторой абзац — с тире."
        item = next(i for i in lint_text(text)["items"] if i["kind"] == "ERROR")
        self.assertEqual(item["p"], 1)
        self.assertEqual(text.split("\n\n")[1][item["start"]:item["end"]], "—")

    def test_every_error_anchors_somewhere(self):
        # A hard ban the author cannot click is a bug: the fallbacks must cover it.
        text = "Скорость > идеальности. Без кода. Без настроек. Итог ≈ 5+ часов."
        for item in lint_text(text)["items"]:
            if item["kind"] == "ERROR":
                self.assertIsNotNone(item["start"], item["rule"])

    def test_negative_parallelism_is_not_cut_mid_word(self):
        # Upstream's regex ends on `а\s+\S`, one character into the last word. A selection that
        # stops mid-word looks like a bug even when the offset is right.
        text = "Это не просто инструмент, а новый взгляд на работу."
        item = next(i for i in lint_text(text)["items"] if i["kind"] == "ERROR")
        self.assertEqual(item["excerpt"], "не просто инструмент, а новый")
        self.assertEqual(text[item["end"]], " ")

    def test_a_finished_span_is_left_alone(self):
        # The dash already ends on punctuation: growing it would swallow the word after it.
        text = "Москва — столица."
        item = next(i for i in lint_text(text)["items"] if i["kind"] == "ERROR")
        self.assertEqual(item["excerpt"], "—")

    def test_a_quoted_item_carries_words_from_the_text(self):
        # `quoted` is what lets the editor tell a span it can select from a paragraph-wide
        # description it must not print in <q>.
        text = "Москва — столица. Важно отметить, что это так."
        out = lint_text(text)
        for item in out["items"]:
            self.assertTrue(item["quoted"], item["rule"])
            self.assertIn(item["excerpt"], text)

    def test_a_paragraph_wide_item_is_not_quoted(self):
        # «средняя разница длин соседних предложений 0.7 слова» is a description, not a quote:
        # printing it as one reads as a quotation that appears nowhere in the text.
        text = "\n\n".join(["Он шёл домой по улице. Она смотрела в окно. Птицы летели на юг. "
                             "Дети играли во дворе. Ветер гнул деревья. Свет гас медленно. "
                             "Дождь стучал по крыше. Собака спала у двери."])
        item = next(i for i in lint_text(text)["items"] if i["rule"].startswith("ритм"))
        self.assertFalse(item["quoted"])
        self.assertNotIn(item["excerpt"], text)


class WholeText(unittest.TestCase):
    """Rules defined over the document, which paragraph-at-a-time linting silently disabled."""

    DUP = "\n\n".join(["Одинаковый абзац про одно и то же. Он говорит то же самое."] * 6)

    def test_paragraph_shape_is_reported(self):
        rules = {i["rule"] for i in lint_text(self.DUP)["items"]}
        self.assertIn("38 абзацы под копирку", rules)      # needs five paragraphs: never fired before
        self.assertIn("ритм монотонный", rules)

    def test_a_whole_text_finding_has_no_paragraph(self):
        for item in lint_text(self.DUP)["items"]:
            if item["rule"].startswith(("ритм", "38", "33")):
                self.assertIsNone(item["p"], item["rule"])
                self.assertFalse(item["quoted"])

    def test_the_warnings_are_counted_even_when_the_scale_still_says_clean(self):
        # The tell that linting used to be per paragraph: this text came back with zero findings.
        # Upstream's scale calls two warnings `clean`, which is upstream's calibration and not
        # ours to change; what matters is that the findings are there to read.
        out = lint_text(self.DUP)
        self.assertEqual((out["errors"], out["warnings"]), (0, 2))


class ParagraphList(unittest.TestCase):
    """The editor sends its own array, because a blank-line join cannot carry an empty paragraph."""

    def test_an_empty_paragraph_does_not_shift_the_rest(self):
        out = lint_text(["Первый абзац.", "", "Это не просто курс, а школа."])
        self.assertEqual([i["p"] for i in out["items"]], [2])
        self.assertEqual(out["items"][0]["start"], 4)

    def test_a_leading_empty_paragraph_shifts_nothing_either(self):
        self.assertEqual([i["p"] for i in lint_text(["", "Это не просто курс, а школа."])["items"]], [1])

    def test_paragraphs_with_their_own_newlines_stay_one_paragraph(self):
        par = ["Первая строка.\n\nВторая — с тире."]
        item = lint_text(par)["items"][0]
        self.assertEqual((item["p"], item["start"]), (0, 23))

    def test_an_empty_document_is_clean(self):
        for text in ([], ["", "  "], ""):
            self.assertEqual(lint_text(text)["verdict"], "clean")


class Duplicates(unittest.TestCase):
    def test_two_dashes_anchor_to_their_own_offsets(self):
        # Both rows used to carry span (5, 6): the second jumped to the first one's dash.
        text = "Один — два — три."
        spans = [(i["start"], i["end"]) for i in lint_text(text)["items"]]
        self.assertEqual(spans, [(5, 6), (11, 12)])

    def test_two_identical_phrases_anchor_to_their_own_offsets(self):
        text = "Это не просто курс, а школа. Это не просто кофе, а ритуал."
        spans = [(i["start"], i["end"]) for i in lint_text(text)["items"]]
        self.assertEqual(spans, [(4, 27), (33, 57)])


class Masking(unittest.TestCase):
    """Upstream blanks code and URLs before matching; anchoring must read the same text it read."""

    def test_a_math_sign_on_a_list_line_is_not_the_list_marker(self):
        # upstream blanks a leading `^\s*[>+*]\s` before scanning ("маркеры не прозаические
        # знаки"); without the same masking the `+` of a list item anchored the finding and the
        # `2 + 2` upstream reported was marked as the bullet.
        # The offset, not just the text: the marker and the real sign are both ` + `, so comparing the
        # selected characters alone passed on the un-masked code. The last case is why URLs are blanked
        # before the marker — upstream strips the link first, so its first ` + ` is the list marker.
        for text, expected in [("Пункты:\n  + пункт 2 + 2 равно", 19), ("  > a > b тут", 5),
                               ("+ 2 + 2", 3), ("https://x.ru + 2 + 2", 16)]:
            item = next(i for i in lint_text([text])["items"] if i["rule"] == "23 мат-знаки")
            self.assertEqual(item["start"], expected, text)


    def test_a_dash_inside_backticks_is_not_the_finding(self):
        text = "Символ `—` запрещён, а здесь — настоящий."
        item = next(i for i in lint_text(text)["items"] if i["kind"] == "ERROR")
        self.assertEqual(text[item["start"]], "—")
        self.assertEqual(item["start"], 29)

    def test_a_word_inside_a_url_is_not_the_finding(self):
        # the paragraph has the stem three times: twice in the link (removed by upstream) and twice
        # in prose. Any prose one is a fair anchor; a link one is not, and the anchor must lie past
        # the link's end.
        text = "См. https://ex.com/kluchevoe?q=ключевой и далее ключевой момент."
        item = next(i for i in lint_text(text)["items"] if i["rule"] == "ключев")
        self.assertEqual(text[item["start"]:item["end"]], "ключевой")
        self.assertGreaterEqual(item["start"], text.index(" и далее"))

    def test_a_zero_width_character_does_not_hand_the_prose_rules_a_raw_paragraph(self):
        # The mask cache was keyed `(p, rule.startswith("A "))`, so the zero-width rule (reported
        # first, reads raw) filled the entry and the dash rule then found the dash inside the URL.
        doc = ["Смотри https://ex.com/a—b и\u200bвсё — да."]
        items = {i["rule"]: i for i in lint_text(doc)["items"]}
        dash = items["23 длинное тире"]
        self.assertEqual(doc[0][dash["start"]:dash["end"]], "—")
        self.assertEqual(doc[0].index("— ", 30), dash["start"])
        zero = items["B символ нулевой ширины"]
        self.assertEqual(doc[0][zero["start"]:zero["end"]], "\u200b")


class Languages(unittest.TestCase):
    def test_english_is_skipped(self):
        self.assertEqual(lint_text("Moscow — the capital.", "en"), {"skipped": True})


class Verdict(unittest.TestCase):
    def test_scale(self):
        self.assertEqual(verdict(0, 3), (3, "clean"))
        self.assertEqual(verdict(1, 1), (4, "review"))
        self.assertEqual(verdict(3, 2), (11, "rewrite"))

    def test_one_hard_ban_is_never_clean(self):
        # Upstream's raw scale says score 3 = clean; a hard ban is not clean.
        self.assertEqual(verdict(1, 0), (3, "review"))

    def test_a_clean_text_stays_clean(self):
        self.assertEqual(verdict(0, 0), (0, "clean"))


if __name__ == "__main__":
    unittest.main()


class LineEndings(unittest.TestCase):
    """Upstream numbers lines with `str.splitlines()`, which breaks on more than "\n"."""

    def test_a_unicode_line_separator_does_not_shift_the_lines(self):
        # Counting only "\n" here put paragraph 2's dash on paragraph 3 and left the real one unanchored.
        doc = ["А\u2028б\u2028в.", "Тут — тире.", "Чисто без ничего, но тоже — тире."]
        found = [(i["p"], doc[i["p"]][i["start"]:i["end"]]) for i in lint_text(doc)["items"]]
        self.assertEqual(found, [(1, "—"), (2, "—")])

    def test_a_form_feed_is_the_same_kind_of_break(self):
        doc = ["А\x0cб.", "Тут — тире."]
        item = next(i for i in lint_text(doc)["items"] if i["rule"] == "23 длинное тире")
        self.assertEqual(doc[item["p"]][item["start"]:item["end"]], "—")


class OneLineAtATime(unittest.TestCase):
    """Upstream matches line by line, so an anchor may not be searched for across a break."""

    def test_a_parallelism_does_not_span_two_lines(self):
        par = "Это не просто курс.\nЭто сообщество. А тут не только деньги, но и время."
        items = [i for i in lint_text([par])["items"] if i["rule"].startswith("13 ")]
        self.assertEqual([par[i["start"]:i["end"]] for i in items], ["не только деньги, но и"])

    def test_a_list_marker_is_not_the_math_sign(self):
        par = "Список:\n+ пункт\nИтог 5 + 3 штуки."
        item = next(i for i in lint_text([par])["items"] if i["rule"] == "23 мат-знаки")
        # " + " is what upstream matched. Growing the span to the word after it pulled the `3` in,
        # which is prose the rule never pointed at.
        self.assertEqual(par[item["start"]:item["end"]], " + ")

    def test_two_findings_on_two_lines_keep_their_own_anchors(self):
        par = "Первая — с тире\nВторая — тоже"
        self.assertEqual([(i["start"], i["end"]) for i in lint_text([par])["items"]], [(7, 8), (23, 24)])


class UpstreamLineNumbers(unittest.TestCase):
    """A finding's line number is upstream's, so the paragraph it maps to must be downstream of that."""

    def test_a_line_break_inside_code_does_not_shift_the_line(self):
        # upstream replaces a code span with "\n" * count("\n"), so the U+2028 inside it vanishes
        # for upstream while still being a line break for us: the finding's line 2 landed on our
        # line 3, which is the paragraph after the one it belongs to.
        doc = ["Пример `a\u2028b` тут.\nВторая строка — с тире."]
        items = [i for i in lint_text(doc)["items"] if i["rule"] == "23 длинное тире"]
        self.assertEqual(len(items), 1)
        self.assertEqual(doc[0][items[0]["start"]:items[0]["end"]], "—")

    def test_a_line_break_inside_a_fence_does_not_shift_the_paragraph(self):
        doc = ["```\nx\ry\n```\nСтрока — с тире."]
        items = [i for i in lint_text(doc)["items"] if i["rule"] == "23 длинное тире"]
        self.assertEqual(len(items), 1)
        self.assertEqual(doc[0][items[0]["start"]:items[0]["end"]], "—")

    def test_a_zero_width_character_inside_a_link_is_found(self):
        # upstream reads the raw text for this rule (a CMS writes these into links), so masking the
        # URL hid the character from us and the finding arrived with no span at all.
        doc = ["Смотри https://ex.com/a\u200bb и всё."]
        item = next(i for i in lint_text(doc)["items"] if i["rule"].startswith("B "))
        self.assertEqual(doc[0][item["start"]:item["end"]], "\u200b")

    def test_a_code_span_does_not_manufacture_a_math_sign(self):
        # Upstream REMOVES code spans; blanking them with spaces instead created `x   + y`, which
        # matches `\s[+ ]\s` where upstream's own `x+ y` does not. The finding upstream reported is
        # the later ` + `, and anchoring selected the backtick-adjacent one.
        text = "x`a`+ y и x + z"
        item = next(i for i in lint_text([text])["items"] if i["rule"] == "23 мат-знаки")
        self.assertEqual((item["start"], item["end"]), (11, 14))
        self.assertEqual(text[item["start"]:item["end"]], " + ")

    def test_a_line_break_upstream_honours_starts_a_new_line_for_the_marker(self):
        # U+2028 and a leading BOM are line starts/artifacts to upstream but not to `re.M`, so the
        # list marker was found where upstream had none and the arithmetic sign went unmarked.
        for text, expected in [("a\u2028 + 2 + 3", 6), ("\ufeff + 2 + 3", 5)]:
            item = next(i for i in lint_text([text])["items"] if i["rule"] == "23 мат-знаки")
            self.assertEqual(item["start"], expected, repr(text))

    def test_a_dotted_capital_does_not_shift_the_phrase(self):
        # `"İ".lower()` is two code points, so a position found in a lowercased copy is not a
        # position in the original: the phrase anchored one character to the left of itself.
        text = "İ важно отметить тут"
        item = next(i for i in lint_text([text])["items"] if i["rule"] == "важно отметить")
        self.assertEqual((item["start"], item["end"]), (2, 16))
        self.assertEqual(text[item["start"]:item["end"]], "важно отметить")

    def test_a_match_that_touches_a_rewritten_marker_is_still_a_match(self):
        # A list marker becomes two spaces upstream, it is not deleted: `+ + y` has one real math
        # sign and the space before it is the marker. Rejecting every candidate that touched a
        # rewritten region lost that finding; the view is searched instead and mapped back.
        for text, expected in [("+ + y", (1, 4)), ("x + y", (1, 4))]:
            item = next(i for i in lint_text([text])["items"] if i["rule"] == "23 мат-знаки")
            self.assertEqual((item["start"], item["end"]), expected, text)
            self.assertEqual(text[item["start"]:item["end"]], " + ")

    def test_a_marker_phrase_is_not_found_inside_a_url(self):
        # Steps 2 and 3 searched the raw paragraph while step 1 searched upstream's view, so a rule
        # with no regex in the line could anchor a hit inside a link upstream had removed. The link
        # here ends at the only occurrence in it, so an anchor before the link's end is a link hit.
        text = "ключевой https://ex.com/kluchevoe?q=ключевой момент."
        url = re.search(r"https?://\S+", text)
        items = [i for i in lint_text([text])["items"] if i["rule"] == "ключев"]
        self.assertTrue(items)
        for item in items:
            self.assertFalse(url.start() <= item["start"], item)
            self.assertEqual(text[item["start"]:item["end"]], "ключевой")

    def test_an_end_at_a_removed_code_span_does_not_swallow_it(self):
        # A deletion puts two paragraph offsets at one view offset: the start of the removed text and
        # the end of it. Sharing one answer for both ends made the second dash of "—`x`—" report a
        # span covering the code span, and `—`a`` report four characters where the rule pointed at
        # one. The end flag is what separates them.
        for text, expected in [("—`a`", "—"), ("—https://x.ru", "—"), ("—`a``b`", "—")]:
            item = lint_text([text])["items"][0]
            self.assertEqual(text[item["start"]:item["end"]], expected, text)
        text = "—`x`—"
        items = [i for i in lint_text([text])["items"] if i["rule"] == "23 длинное тире"]
        self.assertEqual([text[i["start"]:i["end"]] for i in items], ["—", "—"])
        self.assertEqual([i["start"] for i in items], [0, 4])

    def test_a_cross_line_match_does_not_eat_the_next_lines_finding(self):
        # Upstream matches line by line. Matching the whole view and then rejecting a cross-line span
        # still consumed the characters a valid next-line match needed: the second parallelism lost
        # its anchor and the first jumped to the second occurrence.
        text = "не просто курс.\nЭто не только дом, а крепость и не только сад, а лес"
        items = [i for i in lint_text([text])["items"] if i["rule"] == "13 негативный параллелизм"]
        self.assertEqual(len(items), 2, items)
        self.assertEqual([text[i["start"]:i["end"]] for i in items],
                         ["не только дом, а крепость", "не только сад, а лес"])
        self.assertTrue(all(i["quoted"] for i in items), items)

    def test_adjacent_removals_keep_each_dash_where_it_is(self):
        # Two removals can share one view offset, so `bisect_left` alone answered from the first one
        # for both ends: the second dash of "—`a``b`—" anchored at the start of the code span next to
        # it, and "`a``b`— " lost its anchor entirely.
        for text, expected in [("—`a``b`—", [0, 7]), ("`a``b`— ", [6])]:
            items = [i for i in lint_text([text])["items"] if i["rule"] == "23 длинное тире"]
            self.assertEqual([i["start"] for i in items], expected, text)
            for i in items:
                self.assertEqual(text[i["start"]:i["end"]], "—", text)

    def test_a_marker_that_shrinks_right_aligns(self):
        # The marker `"   + "` becomes `"  "`, which is shorter than what it replaced, so a view
        # position inside it does not correspond to the same offset from the left. Measuring from the
        # replacement's end is what keeps the finding on the second plus — the one upstream flagged.
        text = "  + + y"
        item = next(i for i in lint_text([text])["items"] if i["rule"] == "23 мат-знаки")
        self.assertEqual(text[item["start"]:item["end"]], " + ")
        self.assertEqual(item["start"], 3)

    def test_a_marker_alone_on_its_line_does_not_swallow_the_line_break(self):
        # `LIST_MARK` is applied with `(?m)` to a whole document, so a `\s` in it matches the line's
        # own newline: a `+` alone on its line joined that line to the next, which upstream scans
        # separately. Asserted on the view itself, because the line tables are built independently
        # and would hide the join from a `p`-level assertion.
        # Upstream rewrites a marker only when a space follows it, so a bare "+" line is unchanged
        # and the next line keeps its own start. The old regex turned this into "  — тире", erasing
        # both the marker and the line break. Every separator `splitlines` honours has to be excluded
        # from the whitespace class, not just "\n": U+2028 is a line break to upstream too.
        for text in ("+\n— тире", "+\u2028— тире", "+\x85— тире"):
            self.assertEqual(_doc_view(text, False)[0], text)
        self.assertEqual(_doc_view("  + x\n— y", False)[0], "  x\n— y")

    def test_a_combining_mark_stays_inside_its_word(self):
        # `_word_end` grew the span over alphanumerics only, so a word written with a combining accent
        # was selected up to the accent and stopped: "ключево\u0301й" selected "ключево".
        # Both the combining-class marks and the class-0 marks that still bind: `unicodedata.combining`
        # reports a class, and U+034F has class 0 while still joining the cluster.
        for text in ("ключево\u0301й момент", "ключево\u034fй момент"):
            item = next(i for i in lint_text([text])["items"] if i["rule"] == "ключев")
            self.assertEqual(text[item["start"]:item["end"]], text[:9])
        # A detached leading mark must not reach into the following letters
        self.assertEqual(_word_end("\u0301word", 1), 1)

    def test_a_code_fence_is_stripped_across_paragraph_boundaries(self):
        # A fence is a *pair* of delimiters, and upstream strips the whole document, so an opening
        # fence pairs with a closing one across a blank line. Stripping paragraph by paragraph left
        # the fence's content in place: upstream reported a math sign and this wrapper had no span.
        items = lint_text(["```", "`````` + "])["items"]
        self.assertEqual([(i["p"], i["start"], i["end"]) for i in items], [(1, 6, 9)])

    def test_a_bom_in_a_later_paragraph_is_the_zero_width_character_upstream_sees(self):
        # Only the document's own BOM is stripped by upstream. Stripping a paragraph's leading BOM
        # too hid the zero-width finding it reports, and shifted the math signs after it.
        out = lint_text(["plain", "\ufeff + 2 + 3"])
        rules = [(i["p"], i["rule"], i["start"]) for i in out["items"]]
        self.assertIn((1, "B символ нулевой ширины", 0), rules, out["items"])
        self.assertEqual([r for r in rules if r[1] == "23 мат-знаки"], [(1, "23 мат-знаки", 1),
                                                                      (1, "23 мат-знаки", 5)])

    def test_a_leading_bom_is_not_the_zero_width_symbol(self):
        # upstream strips a leading BOM before it looks at anything
        doc = ["\ufeffТекст с невидимым\u200bсимволом."]
        item = next(i for i in lint_text(doc)["items"] if i["rule"].startswith("B "))
        # the span is the invisible character alone; widening it into the next word selected prose
        # the rule never pointed at
        self.assertEqual(doc[0][item["start"]:item["end"]], "\u200b")


class CursorIsTheRawEnd(unittest.TestCase):
    def test_a_second_match_starting_inside_the_first_word_is_found(self):
        # The parallelism span is widened to the end of the word it stopped in; resuming the search
        # from the widened end skipped a real second finding that starts inside that word.
        par = "Это не только дом, а мне только жаль, а не обидно."
        items = [i for i in lint_text([par])["items"] if i["rule"].startswith("13 ")]
        self.assertEqual([par[i["start"]:i["end"]] for i in items],
                         ["не только дом, а мне", "не только жаль, а не"])


class ARegexMatchStaysOnItsLine(unittest.TestCase):
    def test_a_negative_parallelism_does_not_span_a_newline(self):
        # `[.!?]\s+Это` matched across the break because only the match's start was bounded by the
        # line; upstream never shows the pattern a newline at all.
        par = "Это не просто нет денег, нет времени.\nЭто жизнь."
        item = next(i for i in lint_text([par])["items"] if i["rule"].startswith("13 "))
        self.assertNotIn("\n", par[item["start"]:item["end"]])

    def test_the_string_form_and_the_list_form_agree(self):
        # The string branch used to `.strip()` each paragraph, so `\u2028 İ важно отметить` kept its
        # U+2028 as a list element and lost it as part of a joined string: the same document got two
        # different offsets depending on how it was sent, and the editor sends whichever it has.
        for paras in (["\u2028 İ важно отметить"], ["İ важно отметить", "ключевой момент"],
                      ["\u2028 не просто дом, а крепость", "и — да"]):
            a = [(i["rule"], i["start"], i["end"]) for i in lint_text(paras)["items"]]
            b = [(i["rule"], i["start"], i["end"]) for i in lint_text("\n\n".join(paras))["items"]]
            self.assertEqual(a, b, paras)

class Scale(unittest.TestCase):
    """The mapping has to stay linear: the work happens inside a request, on user text."""

    def test_one_paragraph_with_many_findings_is_linear(self):
        # The other half of the same problem: with the cursor filtering but not bounding the scan,
        # every finding restarted `finditer` at the line's start. 8000 dashes in ONE paragraph took
        # 6 s, and the cost was quadratic in findings per line, which one hostile paragraph reaches.
        import time
        def run(n):
            t = time.perf_counter()
            lint_text(["—" * n])
            return time.perf_counter() - t
        small, big = run(2000), run(8000)
        self.assertLess(big / small, 8, f"8000 took {big / small:.1f}x the time of 2000")

    def test_a_document_of_many_one_line_paragraphs_is_linear(self):
        # `_paragraph_for` walked the paragraph list for every finding, so a paragraph of one line
        # with one dash is two findings → quadratic. 32000 such paragraphs took 17.6 s.
        import time
        def run(n):
            t = time.perf_counter()
            lint_text(["--- текст — с тире " + str(i) for i in range(n)])
            return time.perf_counter() - t
        small, big = run(1000), run(4000)
        # linear would be 4x; quadratic 16x. The bound is loose enough for a loaded machine and
        # far below the quadratic curve it is there to catch.
        self.assertLess(big / small, 8, f"4000 took {big / small:.1f}x the time of 1000")

