"""detect() — the gate plus the over-correction hint.

Run: python3 -m unittest tests.test_detect -v
"""
import unittest

from prose_quorum.humanizer.lint import _family, detect, lint_text

# A text a tool has been through: sentences of one length, paragraphs cut to one size, no vocabulary
# markers and no ban anywhere. Two *different* signals fire (rhythm and paragraph shape) and nothing
# lexical does, which is the signature this hint is for. Written as five paragraphs on purpose:
# `38 абзацы под копирку` needs five before it can fire, and without it the hint has only one signal.
FLATTENED = "\n\n".join([
    ("Компания развивает продукты для среднего бизнеса уже двенадцать лет подряд. Команда строит "
     "платформу для анализа данных и отчётности."),
    ("Клиенты получают доступ к панели с метриками в удобное время суток. Инженеры поддерживают "
     "стабильность сервисов и качество релизов."),
    ("Менеджеры собирают обратную связь и превращают её в задачи для разработки. Аналитики считают "
     "воронки и готовят отчёты для руководителей."),
    ("Дизайнеры рисуют интерфейсы и проверяют их на фокус-группах разного размера. Поддержка "
     "отвечает на вопросы и ведёт базу типовых решений."),
    ("Юристы проверяют договоры и следят за изменениями в законодательстве. Финансисты планируют "
     "бюджет и контролируют расходы по направлениям."),
])

# Same shape, plus the vocabulary of slop: this is a sloppy text, not a flattened one.
SLOPPY = "\n\n".join([
    ("Процесс обучения представляет собой важный этап в жизни каждого человека и требует времени. "
     "Важно отметить, что он требует внимания к деталям и ясной постановки целей на старте. "
     "Кроме того, он требует привычки к рутине и готовности повторять одно и то же каждый день."),
] * 3)

CLEAN = "Вчера мы ходили в парк и ели мороженое. Потом вернулись домой. Дождь начался к вечеру, и мы успели."


class DetectShape(unittest.TestCase):
    def test_every_payload_carries_the_hint(self):
        for text in (FLATTENED, CLEAN, "", "Москва — столица."):
            out = detect(text, "ru")
            self.assertIn("over_corrected", out)
            hint = out["over_corrected"]
            self.assertEqual(set(hint), {"flag", "experimental", "why"})
            self.assertIsInstance(hint["flag"], bool)
            self.assertTrue(hint["experimental"])

    def test_detect_is_lint_plus_the_hint_and_nothing_else(self):
        # The gate is the contract the editor already reads: a hint must not touch errors, verdict or items.
        for text in (FLATTENED, SLOPPY, CLEAN, "Москва — столица."):
            gate, both = lint_text(text, "ru"), detect(text, "ru")
            del both["over_corrected"]
            self.assertEqual(gate, both)


class DetectFlags(unittest.TestCase):
    def test_flattened_text_is_flagged(self):
        out = detect(FLATTENED, "ru")
        self.assertEqual(out["errors"], 0)          # nothing banned — which is the point
        self.assertTrue(out["over_corrected"]["flag"])

    def test_clean_text_is_not(self):
        self.assertFalse(detect(CLEAN, "ru")["over_corrected"]["flag"])

    def test_a_hard_ban_silences_the_hint(self):
        # Over-correction is a story about a text with no bans. With one, the gate is the finding,
        # and a hint saying "a tool flattened this" would be answering a question nobody asked.
        out = detect(FLATTENED + "\n\nМосква — столица.", "ru")
        self.assertGreater(out["errors"], 0)
        self.assertFalse(out["over_corrected"]["flag"])

    def test_vocabulary_markers_silence_the_hint(self):
        # «важно отметить», «кроме того», a repeated verb: slop, not a flattening. A tool that
        # flattened a text had already removed those, so their presence is evidence against the hint.
        out = detect(SLOPPY, "ru")
        self.assertGreater(out["warnings"], 2)
        self.assertEqual(out["errors"], 0)
        self.assertFalse(out["over_corrected"]["flag"])

    def test_few_findings_do_not_flag(self):
        self.assertFalse(detect("Важно отметить, что работа идёт своим чередом.", "ru")["over_corrected"]["flag"])


class Families(unittest.TestCase):
    """`_family` decides the hint, so its split is pinned against upstream's own tables."""

    def test_every_upstream_rule_lands_in_its_own_family(self):
        # Pinned one by one, not "in some family": `_family` defaults to `marker`, so a renamed or
        # new upstream rule would land there silently and the hint would stop firing, with no test
        # failing. The default is exactly why this table has to be explicit.
        from prose_quorum.humanizer.lint import UP
        want = {
            "23 длинное тире": "marker", "23 мат-знаки": "marker",
            "13 негативный параллелизм": "marker", "27 рубленый драматизм": "marker",
            "A oaicite-сноска": "marker", "A turn-метка": "marker",
            "A utm/referrer чат-бота": "marker", "A grok-карточка": "marker",
            "A gemini-цитата": "marker", "A внутренняя сноска": "marker",
            "A остаток размышлений": "marker", "A perplexity-upload": "marker",
            "A placeholder": "marker", "A PUA-метка": "marker",
            "19 каскад смягчений": "lexical", "33 повтор глагола": "lexical",
            "21 эмодзи": "marker", "двоеточие-подводка": "marker",
            "B символ нулевой ширины": "marker", "34 разделитель в теле": "marker",
            "жирный перебор": "marker", "формальное открытие": "positional",
            "ритм монотонный": "positional", "ритм без коротких": "positional",
            "38 абзацы под копирку": "positional", "38 списки по три": "positional",
        }
        for name, family in want.items():
            self.assertEqual(_family(name), family, name)
        # every rule upstream can emit must be in the table above, or this test says nothing
        emitted = ([r for r, _ in UP.ERRORS] + [r for r, _ in UP.ARTIFACTS]
                   + ["21 эмодзи", "двоеточие-подводка", "B символ нулевой ширины",
                      "34 разделитель в теле", "жирный перебор", "формальное открытие",
                      "19 каскад смягчений", "33 повтор глагола", "ритм монотонный",
                      "ритм без коротких", "38 абзацы под копирку", "38 списки по три"])
        for name in emitted:
            self.assertIn(name, want, f"{name} is not pinned to a family")
        # WARN_PHRASES is open-ended vocabulary, so it is checked by rule, not enumerated
        for phrase in UP.WARN_PHRASES:
            self.assertNotIn(phrase, want, f"{phrase} is vocabulary; do not pin it as a mark")
        # and every WARN_PHRASES entry is vocabulary, not a mark
        for phrase in UP.WARN_PHRASES:
            self.assertEqual(_family(phrase), "lexical", phrase)

    def test_a_vocabulary_phrase_is_lexical_not_a_marker(self):
        # The bug this pins: every WARN_PHRASES word counted as `marker`, so a text made of nothing
        # but «по сути» / «ключев» passed the "no vocabulary findings" test and was called flattened.
        self.assertEqual(_family("по сути"), "lexical")
        self.assertEqual(_family("ключев"), "lexical")
        self.assertEqual(_family("ритм без коротких"), "positional")
        self.assertEqual(_family("38 абзацы под копирку"), "positional")
        self.assertEqual(_family("21 эмодзи"), "marker")


class DetectSkips(unittest.TestCase):
    def test_english_is_skipped_without_a_hint(self):
        self.assertEqual(detect("Moscow — the capital.", "en"), {"skipped": True})

    def test_empty_text_still_reports(self):
        out = detect("", "ru")
        self.assertEqual((out["errors"], out["warnings"]), (0, 0))
        self.assertFalse(out["over_corrected"]["flag"])


if __name__ == "__main__":
    unittest.main()


class TheHintCannotContradictTheGate(unittest.TestCase):
    """`over_corrected` is a hint for a text the gate has nothing to say about — not a second verdict."""

    def test_a_text_the_gate_calls_rewrite_never_carries_the_hint(self):
        # 12 emoji, one per line, even rhythm: 13 warnings, no bans. Every finding is a marker, so
        # the text was *made*, not flattened, and the hint used to fire on it anyway.
        emoji = "\n\n".join(["Одинаковый текст на одной строке тут \U0001F642"] * 12)
        out = detect(emoji, "ru")
        self.assertEqual(out["errors"], 0)
        self.assertEqual(out["verdict"], "rewrite")
        self.assertFalse(out["over_corrected"]["flag"])

    def test_a_marker_finding_disqualifies_the_hint(self):
        out = detect(FLATTENED + "\n\nИ вот итог 🙂", "ru")
        self.assertFalse(out["over_corrected"]["flag"])

    def test_the_reason_names_what_it_counted(self):
        flagged = detect(FLATTENED, "ru")["over_corrected"]["why"]
        self.assertIn("ни одного о словах", flagged)
        self.assertIn("length", flagged)     # the signals behind it, not rule names
        self.assertIn("paragraph", flagged)

    def test_one_measurement_reported_twice_is_not_a_consensus(self):
        # Ordinary formal prose about a town: `ритм монотонный` and `формальное открытие` both measure
        # sentence lengths, so counting findings instead of signals carried the hint on one
        # measurement reported twice. Nine sentences, no bans, no vocabulary.
        town = " ".join([
            "Кассель является административным центром одноимённого района в земле Гессен.",
            "Город расположен на берегах реки Фульда в северной части федеральной земли.",
            "Население города составляет около двухсот тысяч человек по данным переписи.",
            "Первое упоминание о поселении относится к девятьсот тринадцатому году нашей эры.",
            "В городе находится штаб-квартира нескольких крупных промышленных предприятий региона.",
            "Через Кассель проходят важные железнодорожные и автомобильные транспортные магистрали.",
            "Исторический центр города был значительно перестроен после Второй мировой войны.",
            "Парк Вильхельмсхёэ является одной из главных достопримечательностей города и региона.",
            "В городе работают несколько высших учебных заведений и исследовательских институтов.",
        ])
        out = detect(town, "ru")
        self.assertEqual(out["errors"], 0)
        self.assertEqual({i["rule"] for i in out["items"]},
                         {"ритм монотонный", "формальное открытие"})
        self.assertFalse(out["over_corrected"]["flag"])
