"""Synthetic meeting facts. Tests use an intentionally fallible extractor."""
import json
from unittest import TestCase
from unittest.mock import Mock

from pysufler.agent import meeting_question
from pysufler.meeting_export import _lines, public_document
from pysufler.minutes import _notes, _sections, analyze
from pysufler.streaming import CancellationToken, GenerationEvent


def notes(sentences, **proposed):
    batch = [dict(ref=i, text=s, speaker="Ведущий") for i, s in enumerate(sentences, 1)]
    return _notes(json.dumps(proposed), batch)


def minutes(sentences, answers, detail="standard"):
    registry = Mock()
    registry.create.return_value.generate.side_effect = [
        [GenerationEvent("text", json.dumps(data)), GenerationEvent("completed")]
        for data in answers
    ]
    rows = [dict(text=s, speaker="", at=i, start=None, end=None) for i, s in enumerate(sentences)]
    return analyze({"llm_model": "test"}, rows, detail, CancellationToken(), lambda _: None, registry)


class EvidenceTests(TestCase):
    def test_unresolved_question_and_explicit_calendar_deadline(self):
        result = notes(["Уже выяснили, кто проверит стенд.",
                        "Вопрос о нагрузке пока открыт.",
                        "Анна подготовит отчёт до 17-го марта.",
                        "Павел передаст файл к концу мая."],
                       actions=[1, 2, 3, 4], questions=[1, 2])
        self.assertEqual([row["ref"] for row in result["questions"]], [2])
        self.assertEqual([(row["owner"], row["due"]) for row in result["actions"]],
                         [("Анна", "до 17-го марта"), ("Павел", "к концу мая")])

    def test_generic_confirmation_retains_the_actual_open_question(self):
        sentences = ["Сколько участников придёт на испытания?", "Вопрос пока открыт."]
        for selected in ([1, 2], [2]):
            result = notes(sentences, questions=selected)
            self.assertEqual(result["questions"], [{"ref": 1, "text": sentences[0], "refs": [1, 2]}])

    def test_explicit_open_marker_survives_model_omission_without_guessing_other_questions(self):
        sentences = ["Сколько сред потребуется.", "Вопрос пока открыт.", "Какая версия уже установлена?",
                     "На стенде установлена версия 2.1.0."]
        result = notes(sentences, summary=[4], details=[2, 4], questions=[])
        self.assertEqual(result["questions"], [{"ref": 1, "text": sentences[0], "refs": [1, 2]}])
        self.assertNotIn(sentences[1], [row["text"] for row in result["details"]])

    def test_literal_mentions_are_not_assignments(self):
        for phrase in ("Нужно переслать письмо для Анны до пятницы.",
                       "Нужно проверить отчёт, его прислал Павел вчера.",
                       "Уточнить у Анны данные за 12 февраля."):
            result = notes([phrase], actions=[{"ref": 1, "owner": "Анны" if "Анны" in phrase else "Павел",
                                                "due": "12 февраля" if "за" in phrase else "вчера"}])
            self.assertEqual(len(result["actions"]), 1)
            item = result["actions"][0]
            self.assertEqual(item["owner"], "")
            self.assertEqual(item["due"], "до пятницы" if "до пятницы" in phrase else "")

    def test_no_owner_on_incomplete_tentative_or_ambiguous_info(self):
        for sentence in ("Нужно проверить доступ, исполнитель пока не назначен.",
                         "Нужно обновить DEMO-8, ответственный не определён.",
                         "Нужно доработать заявку, срок не установлен.",
                         "Нужно уточнить готовность у Алексея, без срока."):
            item = notes([sentence], actions=[{"ref": 1, "owner": "Алексея", "due": "без срока"}])["actions"][0]
            self.assertFalse(item["owner"] or item["due"])

    def test_only_assigned_name_and_literal_deadline(self):
        for s, owner, due in (
            ("Вера передаст сборку Сергею до 17 мая 2027 года.", "Вера", "до 17 мая 2027 года"),
            ("Олег пришлет отчёт к пятнице.", "Олег", "к пятнице"),
            ("Анна Петрова подготовит релиз до 16:30 17.02.2027.", "Анна Петрова", "до 16:30 17.02.2027"),
            ("Нужно проверить интеграцию, ответственный — Илья, срок — 08.03.2027.", "Илья", "08.03.2027"),
            ("Сервис проверит сертификат до пятницы.", "", "до пятницы"),
        ):
            item = notes([s], actions=[{"ref": 1, "owner": "Сергею", "due": "февраль"}])["actions"][0]
            self.assertEqual((item["owner"], item["due"]), (owner, due), s)

    def test_questions_decisions_and_assignments_are_disjoint(self):
        sentences = ["Утвердили план DEMO-21.", "Лев подготовит смету.", "Какая версия потребуется?"]
        result = notes(sentences, actions=[1, 2, 2, 3], decisions=[1, 2, 3], questions=[1, 2, 3, 3])
        for number, name in enumerate(("decisions", "actions", "questions"), 1):
            self.assertEqual([x["ref"] for x in result[name]], [number])

    def test_no_assignment_from_status_or_plans(self):
        for sentence in ("В отчёте упомянута Анна.", "Анна уже подготовила отчёт.",
                         "Возможно, Ольга пришлёт схему.", "Если согласуют, Павел обновит стенд.",
                         "Согласование ещё обсуждают.", "Анна не будет готовить отчёт.",
                         "Обсудили дату 17.03.2027.", "Выгрузка завершена."):
            result = notes([sentence], decisions=[1], actions=[1], questions=[1])
            self.assertFalse(result["decisions"] or result["actions"] or result["questions"], sentence)

    def test_completed_work_does_not_prove_a_decision(self):
        result = notes(["Приняли к сведению комментарий.", "Обсудили, но решение не приняли."],
                       decisions=[1, 2], actions=[1, 2])
        self.assertFalse(result["decisions"] or result["actions"])

    def test_duplicate_sentences_and_highlights(self):
        result = minutes(["Решили оставить TEST.", "Решили оставить TEST!", "Кто проверит PROD?"],
                         [dict(summary=[1, 2, 1], details=[1, 2, 3, 3],
                               decisions=[1, 1, 2], actions=[2], questions=[3, 3])])
        self.assertEqual(len(result["decisions"]), 1)
        self.assertEqual(len(result["questions"]), 1)
        self.assertFalse(result["actions"])
        self.assertFalse(result["details"])
        self.assertEqual(result["summary"].casefold().count("оставить test"), 1)

    def test_brief_preserves_decision_and_deadline_ahead_of_preface(self):
        result = minutes(["Начинаем планёрку.", "Итоги показали на схеме.",
                          "Решили оставить TEST на v2.1.0 до 11.02.2027.",
                          "Анна подготовит DEMO-456 для PROD до четверга."],
                         [dict(summary=[1, 2], decisions=[3], actions=[4])], "brief")
        for value in ("TEST", "v2.1.0", "11.02.2027", "DEMO-456", "PROD", "до четверга"):
            self.assertIn(value, result["summary"])
        self.assertEqual(result["jira"], [{"text": "DEMO-456", "ref": 4}])

    def test_distinct_versions_are_not_duplicates(self):
        result = minutes(["Утвердили v2.1.0 для TEST.", "Утвердили v2.1.1 для PROD."],
                         [dict(decisions=[1, 2])])
        self.assertEqual(len(result["decisions"]), 2)

    def test_date_in_one_utterance_cannot_be_used_in_another(self):
        result = notes(["Игорь пришлёт файл.", "Марина уточнит итог до 12 марта."],
                       actions=[{"ref": 1, "owner": "Марина", "due": "до 12 марта"}, 2])
        self.assertEqual(result["actions"][0]["due"], "")
        self.assertEqual(result["actions"][0]["owner"], "Игорь")

    def test_export_only_uses_manual_participants(self):
        text = "Нужно передать акт для Анны."
        result = minutes([text], [dict(actions=[{"ref": 1, "owner": "Анны"}])])
        item = dict(title="Сценарий", date="2026-02-01", duration=4, participants=[],
                    segments=[dict(speaker="", text=text, start=None)], minutes=result)
        self.assertEqual(public_document(item, "minutes")["participants"], [])
        output = "\n".join(line for _, line in _lines(item, "minutes"))
        self.assertNotIn("Участники встречи", output)
        self.assertIn("Ответственный не определён", output)
        self.assertIn("Срок не установлен", output)
        item["participants"] = ["Софья"]
        self.assertIn(("Normal", "Участники встречи — Софья"), list(_lines(item, "minutes")))

    def test_keep_version_date_and_initials(self):
        text = "А. В. Иванов передаст DEMO-206 до 08.02.2027. Версия v2.1.0-rc.2 для TEST."
        parts = next(_sections([dict(text=text)]))
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[0]["text"], text.split(". Версия")[0] + ".")

    def test_quick_mode_anchors_only_available_dates(self):
        cfg = {"_quick_answers": True, "_meeting_context": "Тест до 14 февраля. Релиз в пятницу."}
        prompt = meeting_question(cfg, "Когда релиз и до какого дня тестируем?")
        self.assertIn("14 февраля", prompt)
        self.assertIn("пятницу", prompt)
        self.assertIn("1–3", prompt)
        self.assertNotIn("14 февраля", meeting_question({"_quick_answers": True}, "Когда релиз?"))
        self.assertEqual(meeting_question({}, "Когда?"), "Когда?")

    def test_details_retain_unselected_technical_identifiers(self):
        rows = ["Решили открыть набор в пятницу.", "Ольга подготовит анкету до среды.",
                "Проверили форму.", "Задача DEMO-42 на TEST, версия v2.1.0.",
                "Контур PROD будет доступен 08.03.2027."]
        for level in ("brief", "standard", "detailed"):
            n = minutes(rows, [dict(decisions=[1], actions=[2], summary=[3], details=[3])], level)
            meta = dict(title="Тест", date="2026-03-01", duration=12, participants=[],
                        segments=[dict(start=None, text=text) for text in rows], minutes=n)
            doc = "\n".join(line for _, line in _lines(meta, "minutes"))
            for phrase in [rows[0], rows[1], rows[3], rows[4]]:
                self.assertEqual(doc.count(phrase), 1, (level, phrase))
            self.assertIn("пятницу", n["summary"])
            self.assertIn("до среды", n["summary"])

    def test_several_outcomes_share_one_timeline_reference(self):
        result = minutes(["Решили оставить TEST, Вера обновит DEMO-2 до пятницы; нужно уточнить даты."],
                         [dict(decisions=[1], actions=[2, 3])])
        self.assertEqual(result["decisions"], [dict(ref=1, text="Решили оставить TEST")])
        self.assertEqual([(a["owner"], a["due"], a["ref"]) for a in result["actions"]],
                         [("Вера", "до пятницы", 1), ("", "", 1)])

    def test_no_assignment_based_on_negated_title(self):
        for phrase in ("Исполнитель пока не назначен.", "Ответственный не определён.",
                       "Предложили проверить интеграцию.", "Ольга могла бы проверить данные."):
            result = notes([phrase], actions=[1], decisions=[1])
            self.assertFalse(result["actions"] or result["decisions"])

    def test_legacy_record_still_exports_summary(self):
        item = dict(title="Тест", date="2026-02-01", duration=4, participants=[],
                    segments=[dict(speaker="", text="Тест", start=None)],
                    minutes=dict(summary="До обновления.", decisions=[], actions=[], questions=[], jira=[], details=[]))
        self.assertIn(("Normal", "До обновления."), list(_lines(item, "minutes")))

    def test_old_context_cannot_reappear_in_quick_mode(self):
        cfg = {"_quick_answers": True, "_meeting_context": "Вчерашняя задача. " + "х" * 25000 + "Срок 11 мая."}
        prompt = meeting_question(cfg, "Когда отчёт?")
        self.assertNotIn("Вчерашняя задача", prompt)
        self.assertIn("Срок 11 мая", prompt)
        self.assertIn("срок подготовки", prompt)
        self.assertNotIn("1–3", meeting_question(dict(cfg, _meeting_details=True), "Подробнее"))

    def test_missing_question_survives_without_assuming_it_is_open(self):
        sentences = ["Утвердили план.", "Кто проверит?", "Уже проверили."]
        n = minutes(sentences, [dict(decisions=[1], details=[1], questions=[])], "brief")
        self.assertFalse(n["questions"])
        self.assertIn("Кто проверит?", n["summary"] + str(n["details"]))

    def test_deadlines_in_distinct_clauses_do_not_cross_owners(self):
        sentences = ["Мария пришлёт доступ, а Игорь настроит сервер до пятницы."]
        result = minutes(sentences, [dict(actions=[1, 2])])
        self.assertEqual([(r["owner"], r["due"]) for r in result["actions"]],
                         [("Мария", ""), ("Игорь", "до пятницы")])

    def test_conditional_clause_not_detached_for_attribution(self):
        rows = ["Возможно, Мария пришлёт файл до пятницы.", "Если согласуют, Павел обновит стенд."]
        result = minutes(rows, [dict(actions=[1, 2, 3, 4], decisions=[1, 2, 3, 4])])
        self.assertFalse(result["actions"] or result["decisions"])

    def test_natural_deadlines_need_no_numeric_dates(self):
        for phrase, due in (("Илья подготовит записи до конца недели.", "до конца недели"),
                            ("Нужно отправить файл к концу дня.", "к концу дня"),
                            ("Зоя пришлёт ответ завтра.", "завтра"),
                            ("Срок выполнения: пятница.", "")):
            n = notes([phrase], actions=[1])
            self.assertEqual(n["actions"][0]["due"] if n["actions"] else "", due)

    def test_indirect_questions_are_not_assignments(self):
        n = notes(["Кто проверит документы", "Когда будет готов отчёт"],
                  decisions=[1, 2], actions=[1, 2], questions=[1, 2])
        self.assertFalse(n["actions"] or n["decisions"])
        self.assertEqual(len(n["questions"]), 2)

    def test_non_person_and_ambiguous_source_do_not_assign(self):
        for phrase in ("Заявка должна пройти проверку.", "Подготовить отчёт, исполнитель не определён.",
                       "Документация должна быть готова к четвергу."):
            n = notes([phrase], actions=[1])
            self.assertFalse(any(row.get("owner") for row in n["actions"]))
