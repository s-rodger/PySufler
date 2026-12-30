import unittest
from unittest.mock import patch

from config_manager import normalize_settings
from pysufler.hub_sdk import chat_payload
from pysufler.paired_hub import generate as generate_paired
from pysufler.providers import ChatProvider
from pysufler.session import SessionController
from pysufler.streaming import CancellationToken, GenerationEvent


class GenerationBudgetTests(unittest.TestCase):
    def test_paired_hub_preserves_reported_usage_and_finish_reason(self):
        async def broker(*_):
            yield {"choices": [{"delta": {"content": "Фрагмент"}}]}
            yield {"choices": [{"delta": {}, "finish_reason": "length"}]}
            yield {"choices": [], "usage": {"completion_tokens": 24}}

        payload = chat_payload("fixture", [], None, None)
        self.assertNotIn("max_tokens", payload)
        with patch("pysufler.paired_hub._answer", side_effect=broker):
            events = list(generate_paired({}, payload, True, CancellationToken()))
        usage = next(event.usage for event in events if event.kind == "usage")
        self.assertEqual(usage["completion"], 24)
        self.assertTrue(usage["limitReached"])
        self.assertIsNone(usage["limit"])

    def test_budget_and_usage_use_each_providers_contract(self):
        routes = ("openai", "openwebui", "ollama", "ollama_generate")
        for route in routes:
            for budget in (0, 300, 2048):
                with self.subTest(route=route, budget=budget):
                    native = route.startswith("ollama")
                    settings = normalize_settings({"llm_api_type": route, "llm_url": "http://127.0.0.1:8000",
                                                   "llm_model": "fixture", "max_tokens": budget})

                    def transport(_url, _headers, payload, *_):
                        effective = payload.get("options", {}).get("num_predict") if native else payload.get("max_tokens")
                        self.assertEqual(effective, budget or None)
                        if native:
                            yield {"response": "Фрагмент", "message": {"content": "Фрагмент"},
                                   "eval_count": 8, "done": True, "done_reason": "length"}
                        else:
                            yield {"choices": [{"delta": {"content": "Фрагмент"}, "finish_reason": "length"}]}

                    with patch("pysufler.providers.http_events", side_effect=transport):
                        events = list(ChatProvider(settings).generate("Проверка"))
                    usage = next(event.usage for event in events if event.kind == "usage")
                    self.assertTrue(usage["limitReached"])
                    self.assertEqual(usage["limit"], budget or None)
                    self.assertEqual(usage.get("completion"), 8 if native else None)
                    self.assertEqual(usage.get("estimatedVisible"), None if native else 2)

    def test_continuation_reuses_original_question_and_updates_exchange(self):
        class FixtureAnswers:
            def generate(self, settings, question, history, *, token):
                if settings.get("_continuing_answer"):
                    self.history = history
                    yield GenerationEvent("text", "Вторая часть.")
                    yield GenerationEvent("usage", usage={"limitReached": False, "completion": 5})
                else:
                    yield GenerationEvent("text", "Первая часть.")
                    yield GenerationEvent("usage", usage={"limitReached": True, "completion": 5})
                yield GenerationEvent("completed")

        calls = []
        engine = FixtureAnswers()
        settings = normalize_settings({"llm_model": "fixture"})
        session = SessionController(settings, answers=engine, on_status=lambda *_: None,
                                    on_transcript=lambda *_: None, on_answer=lambda *_: None,
                                    on_generation=lambda *args: calls.append(args[2:]))
        self.addCleanup(session.close)
        self.assertTrue(session.request_answer("Объясни"))
        self.assertTrue(session.wait_for_idle())
        self.assertTrue(session.answer_can_continue)
        self.assertFalse(session.request_answer("Другой вопрос", continue_from="Первая часть."))
        self.assertTrue(session.request_answer("Объясни", continue_from="Первая часть."))
        self.assertTrue(session.wait_for_idle())
        whole = "Первая часть.\n\nВторая часть."
        self.assertFalse(session.answer_can_continue)
        self.assertEqual(engine.history[-2]["content"], "Объясни")
        self.assertEqual(engine.history[-1]["content"], "Первая часть.")
        self.assertEqual(calls[-1], ("completed", whole))
        self.assertEqual(len(session.history.get_messages()), 2)

    def test_local_answer_emits_no_usage(self):
        calls = []
        session = SessionController(normalize_settings({}), on_status=lambda *_: None,
                                    on_transcript=lambda *_: None, on_answer=lambda *_: None,
                                    on_generation=lambda *args: calls.append(args[2:]))
        self.addCleanup(session.close)
        session.request_answer("Когда встреча?", prepare=lambda *_: {"local": "В среду."})
        self.assertTrue(session.wait_for_idle())
        self.assertFalse(session.answer_from_provider)
        self.assertFalse(session.answer_can_continue)
        self.assertNotIn("usage", [kind for kind, _ in calls])
