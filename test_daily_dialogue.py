import json
import tempfile
import unittest
from pathlib import Path

from pysufler.dialogue import DialogueContext, ReplySpeech, Utterance, intent, last_sentence
from pysufler.history import HistoryStore
from pysufler.stt_corrections import compile_rules, correct


class DailyDialogueTests(unittest.TestCase):
    def test_project_context_and_document_grant_are_checked_in_prompt(self):
        context = DialogueContext()
        context.add("user", "Проект «Маяк» ведёт Анна.")
        context.add("user", "Срок Маяка перенесён на пятницу.")
        context.add("user", "Проект «Вектор» ведёт Борис.")
        context.add("assistant", "Код из вложения: BLUE-CEDAR.", private=True, access=("vector", 1))
        self.assertIn("Борис", context.prompt())
        self.assertNotIn("Анна", context.prompt())
        self.assertIn("BLUE-CEDAR", context.prompt(access=("vector", 1)))
        self.assertNotIn("BLUE-CEDAR", context.prompt(access=("vector", 2)))
        earlier = context.prompt(question="Вернёмся к проекту «Маяк». Какой срок?")
        self.assertIn("пятницу", earlier)
        self.assertNotIn("Борис", earlier)
        self.assertNotIn("BLUE-CEDAR", earlier)

    def test_repeat_last_keeps_abbreviations_and_dates_intact(self):
        self.assertEqual(intent("Повтори последнее предложение."), "repeat-last")
        self.assertEqual(last_sentence("Первый этап завершён. Начнём 11.02.2027, т. е. в четверг."),
                         "Начнём 11.02.2027, т. е. в четверг.")
        self.assertEqual(last_sentence("Можно начинать. Готово."), "Готово.")
    def test_long_dialogue_retains_dated_user_evidence_within_budget(self):
        context = DialogueContext()
        context.add("user", "Ответственная за Вектор Марина. Срок в среду в 10:15.")
        context.add("user", "По Вектору новое условие: до приёмки нужен отчёт.")
        for index in range(37):
            context.add("user", f"Другая тема {index}. " + "Обсуждаем тестовую доставку. " * 8)
        context.add("user", "Кто ответственный за Вектор?")
        result = context.prompt()
        self.assertLessEqual(len(result), 3100)
        self.assertIn("10:15", result)
        self.assertIn("до приёмки нужен отчёт", result)
        self.assertGreater(result.index("Кто ответственный"), result.index("Марина"))
        context.clear()
        self.assertEqual(context.prompt(), "[]")

    def test_independent_stt_terms_are_literal(self):
        pairs = (("докер", "Docker"), ("постгрес кью эл", "PostgreSQL"),
                 ("систем ди", "systemd"), ("кубернетис", "Kubernetes"),
                 ("эй пи ай", "API"), ("джира", "Jira"), ("конфлюенс", "Confluence"),
                 ("е эс пэ пэ", "ЕСПП"), ("тэст", "TEST"), ("стади", "STUDY"), ("прод", "PROD"))
        rules = "\n".join(f"{before} = {after} | проверь" for before, after in pairs)
        original = "Проверь: " + ", ".join(before for before, _ in pairs) + ". Продажи."
        expected = "Проверь: " + ", ".join(after for _, after in pairs) + ". Продажи."
        self.assertEqual(correct(original, rules), expected)

    def test_dictionary_abstains_without_context_or_with_conflicting_context(self):
        rules = "прод = PROD\nмир = МИР | платёж\nмир = API | сервис\nпостгрис кьюэлл = PostgreSQL"
        self.assertEqual(correct("В мире мир, а в записи прод.", rules), "В мире мир, а в записи прод.")
        self.assertEqual(correct("Проверь платёж Мир.", rules), "Проверь платёж МИР.")
        self.assertEqual(correct("Сервис проверяет платёж Мир.", rules), "Сервис проверяет платёж Мир.")
        self.assertEqual(correct("Подними постгрис Кьюэлл.", rules), "Подними PostgreSQL.")

    def test_reply_plays_sentences_once_and_drops_cancelled_fragments(self):
        reply = ReplySpeech()
        reply.start((8, 1))
        reply.feed((8, 1), "Посмотрим документацию. Следующий шаг")
        self.assertEqual(reply.take(), "Посмотрим документацию.")
        self.assertEqual(reply.take(), "")
        reply.cancel()
        reply.feed((8, 1), "Посмотрим документацию. Следующий шаг отменён.", final=True)
        self.assertEqual(reply.take(), "")
        reply.start((8, 3))
        reply.feed((8, 3), "Ответ готов. Проверьте дату.", final=True)
        self.assertEqual([reply.take(), reply.take(), reply.take()], ["Ответ готов.", "Проверьте дату.", ""])

    def test_reply_does_not_split_dates_or_abbreviations(self):
        reply = ReplySpeech()
        reply.start((1, 1))
        reply.feed((1, 1), "Срок 11.02.2027, т. е. четверг. Открываю")
        self.assertEqual(reply.take(), "Срок 11.02.2027, т. е. четверг.")
        self.assertEqual(reply.take(), "")

    def test_explicit_name_correction_reaches_prompt_without_rewriting_history(self):
        context = DialogueContext()
        context.add("user", "Проект ведёт Марина Лескова.")
        context.add("assistant", "Ответственная Марина Лескова.")
        turn = Utterance()
        correction = "Поправка распознавания: её имя Марина Лискова, фамилия через и."
        self.assertEqual(turn.accept(correction, 1.), correction)
        context.add("user", correction)
        self.assertIn("Марина Лескова", context.turns[0][1])
        sent = json.loads(context.prompt())
        self.assertIn("Марина Лискова", sent[0]["text"])
        self.assertNotIn("Марина Лескова", context.prompt())
        context.clear()
        context.add("user", "Марина Лескова и Марина Ласкова согласовали встречу.")
        context.add("user", "Поправка: её имя Марина Лискова.")
        self.assertIn("Лескова и Марина Ласкова", context.prompt())

    def test_incomplete_utterance_continues_or_expires(self):
        turn = Utterance()
        self.assertEqual(turn.accept("Подскажи, как…", 1.), "")
        complete = turn.accept("поднять PostgreSQL?", 4.)
        self.assertEqual(complete, "Подскажи, как поднять PostgreSQL?")
        self.assertEqual(intent(complete), "question")
        self.assertEqual(turn.accept("И если…", 5.), "")
        self.assertEqual(turn.accept("Уже всё работает.", 18.), "Уже всё работает.")
        self.assertEqual(turn.accept("А если…", 19.), "")
        self.assertEqual(turn.accept("Стоп, помощник", 20.), "Стоп, помощник")
        self.assertEqual(turn.accept("Подскажи, что делать, если.", 21.), "")
        self.assertEqual(turn.accept("сеть снова недоступна?", 22.), "Подскажи, что делать, если сеть снова недоступна?")

    def test_correction_is_bounded_and_non_cascading(self):
        rules = "докер = Docker | контейнер\nгит лаб = GitLab\nгит = другой термин\nсистем ди = systemd"
        text = "Открой докер без контейнеров. Контейнер докер готов. Гит лаб и систем ди, докеризация."
        self.assertEqual(correct(text, rules),
                         "Открой докер без контейнеров. Контейнер Docker готов. GitLab и systemd, докеризация.")
        self.assertEqual(correct("Джира", "джира = Jira\nJira = проект"), "Jira")
        for rule in ("не работает = работает", "в 11:15 = в 12:15", "имя = имя\nИмя = другое"):
            with self.assertRaises(ValueError):
                compile_rules(rule)

    def test_original_and_corrected_forms_survive_opt_in_history(self):
        with tempfile.TemporaryDirectory() as root:
            profiles = HistoryStore(Path(root))
            settings = {"save_history": True, "active_profile_id": "1"*32,
                        "_stt_corrected_question": "Как запустить Docker?"}
            self.assertTrue(profiles.append(settings, "transcript.txt", "Как запустить докер?"))
            row = profiles.list(settings["active_profile_id"])[0]
            self.assertEqual(row["rawQuestion"], "Как запустить докер?")
            self.assertEqual(row["question"], "Как запустить Docker?")
            self.assertEqual(row["text"], "Как запустить докер?")
            self.assertFalse(profiles.append({**settings, "save_history": False}, "transcript.txt", "Секрет"))
