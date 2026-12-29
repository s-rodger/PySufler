import unittest
from xml.etree import ElementTree

from pysufler import expressive, pronunciation


class ExpressiveContracts(unittest.TestCase):
    def test_bad_metadata_keeps_neutral_controls(self):
        baseline = expressive.SpeechStyle()
        for value in (None, {}, {"pitch": "loud"}, {**baseline.__dict__, "accents": [], "pace": float("nan")}):
            with self.subTest(value=value):
                self.assertEqual(expressive.parse_style(value, "Ответ."), baseline)

    def test_optional_controls_and_unique_safe_emphasis(self):
        text = "Звук <проверен>. Показ готов!"
        raw = {
            "intent": "react", "emotion": "joyful", "intensity": .5, "pace": 1.04,
            "pitch": 2, "pause_ms": 180, "accents": ["Звук", "чужие слова"],
        }
        style = expressive.parse_style(raw, text)
        markup = ElementTree.fromstring(expressive.sapi_markup(text, style))
        self.assertEqual(style.accents, ("Звук",))
        self.assertEqual(markup.find("emph").text, "Звук")
        self.assertEqual(markup.find("silence").get("msec"), "180")
        self.assertIn("<проверен>", "".join(markup.itertext()))
        self.assertNotIn("чужие слова", "".join(markup.itertext()))
        self.assertEqual(expressive.with_strength(style, 0), expressive.SpeechStyle())

    def test_question_and_plain_statement_are_treated_differently(self):
        self.assertEqual(expressive.infer_style("Документ подготовлен."), expressive.SpeechStyle())
        self.assertGreater(expressive.infer_style("Когда отправить?").pitch, 0)
        self.assertFalse(pronunciation.validate({})["expressive"])
        with self.assertRaises(ValueError):
            pronunciation.validate({"expressive_strength": 102})
