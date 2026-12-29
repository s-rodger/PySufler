import tempfile
import unittest
from pathlib import Path

from pysufler.pronunciation import prepare, validate, number, answer_style
from pysufler.pronunciation_store import PronunciationStore


class PronunciationTest(unittest.TestCase):
    def test_numeric_date_time_units_version(self):
        source = "**Встреча 14.02.2027 в 09:05. Свободно 1,5 ГБ VRAM. Версия 2.4.0.**"
        result = prepare(source, {"enabled": True}, "windows")
        for expected in ("четырнадцатого февраля две тысячи двадцать седьмого года",
                         "девять часов пять минут", "одна целая пять десятых гигабайта видеопамяти",
                         "два точка четыре точка ноль"):
            self.assertIn(expected, result)
        self.assertIn("14.02.2027", source)
        self.assertIn("**", source)

    def test_number_inflections(self):
        self.assertEqual(number(21002, True), "двадцать одна тысяча две")
        self.assertEqual(number(-185), "минус сто восемьдесят пять")

    def test_engine_capabilities(self):
        source = "В старинный замок. В дверной замок вставили ключ."
        opts = {"enabled": True, "accents": True, "ipa": True}
        self.assertIn("[[ zˈamək ]]", prepare(source, opts, "piper"))
        self.assertIn("[[ zamˈok ]]", prepare(source, opts, "piper"))
        self.assertNotIn("[[", prepare(source, opts, "windows"))
        self.assertNotIn("[[", prepare("Скажи [[ вмешательство ]]", opts, "piper"))

    def test_homographs_in_the_same_sentence_use_their_own_clause(self):
        opts = {"enabled": True, "accents": True, "ipa": True}
        result = prepare("Древний замок виден с холма, а замок на двери нужно заменить.", opts, "piper")
        self.assertIn("Древний [[ zˈamək ]]", result)
        self.assertIn("а [[ zamˈok ]] на двери", result)

    def test_rules_are_literal_contextual_and_can_be_disabled(self):
        rules = [dict(term="API", reading="интерфейс"), dict(term="API", context="тест", reading="эй пи ай"),
                 dict(term="JSON", reading="объект", enabled=False)]
        result = prepare("Тест API. Документация API и JSON.", {"enabled": True, "rules": rules}, "windows")
        self.assertEqual(result, "Тест эй пи ай. Документация интерфейс и джейсон.")
        with self.assertRaises(ValueError):
            validate({"rules": [rules[0], rules[0]]})
        with self.assertRaises(ValueError):
            validate({"rules": [{"term": "X", "reading": "[[ invalid ]]", "stress": 1}]})

    def test_local_accentuator_hook_converts_marker(self):
        opts = dict(enabled=True, accents=True, ipa=True)
        out = prepare("Был замок.", opts, "piper", accentuator=lambda _: "Б+ыл з+амок.")
        self.assertIn("[[ zˈamək ]]", out)
        self.assertNotIn("плюс", out)

    def test_silero_markers_and_deliberate_pauses_are_opt_in(self):
        opts = dict(enabled=True, accents=True, silero_marks=True, pause_style="deliberate")
        source = "Старинный замок; проверьте API."
        self.assertIn("з+амок. проверьте", prepare(source, opts, "silero"))
        self.assertIn("замок. проверьте", prepare(source, opts, "http"))
        self.assertIn("замок;", prepare(source, {"enabled": True}, "silero"))

    def test_profile_and_scope_isolation(self):
        with tempfile.TemporaryDirectory() as folder:
            local = PronunciationStore(Path(folder), "profile", "personal")
            work = PronunciationStore(Path(folder), "profile", "work")
            other = PronunciationStore(Path(folder), "other-profile", "personal")
            local.save(dict(enabled=True, rules=[dict(term="CI", reading="си ай")]))
            self.assertEqual(local.read()["rules"][0]["reading"], "си ай")
            self.assertEqual(work.read()["rules"], [])
            self.assertEqual(other.read()["rules"], [])

    def test_llm_style_uses_separate_preference(self):
        self.assertEqual(answer_style({"style": "business"}), "")
        self.assertIn("деловым", answer_style({"_spoken_style": "business"}))
