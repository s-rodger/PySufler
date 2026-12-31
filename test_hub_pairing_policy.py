from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from pysufler.providers import ChatProvider
from pysufler.web_backend import WebBackend


class HubPairingPolicy(unittest.TestCase):
    def test_detected_meeting_question_waits_for_explicit_action(self):
        queued = {"id": "test", "text": "Synthetic meeting question"}
        request = Mock()
        context = SimpleNamespace(
            _closed=False, meeting=SimpleNamespace(mode="automatic", next_question=lambda: queued),
            session=SimpleNamespace(is_generating=False), library=SimpleNamespace(job=""),
            state={"voiceQuestion": False}, _meeting_running=None, _meeting_user_edit=False,
            _meeting_next_at=0, settings={"llm_api_type": "hub"}, _emit=Mock(), _request_answer=request,
            _review_stt=lambda text, **_: (text, []),
        )
        context._show_stt_review = lambda *args: WebBackend._show_stt_review(context, *args)
        context._set_stt_question = lambda text: WebBackend._set_stt_question(context, text)
        WebBackend._advance_meeting(context)
        request.assert_not_called()
        self.assertTrue(context._meeting_user_edit)
        self.assertEqual(context.state["question"], queued["text"])

    def test_automatic_memory_cannot_use_an_alternate_hub_profile(self):
        context = SimpleNamespace(settings={"llm_api_type": "openai"},
                                  library=SimpleNamespace(_llm_config=lambda _: {"llm_api_type": "hub"}))
        with self.assertRaisesRegex(RuntimeError, "подтвердите"):
            WebBackend._memory_request(context, "Synthetic question", "mixed", automatic=True)

    def test_automatic_provider_call_stops_before_transport(self):
        transport = Mock()
        provider = ChatProvider({"llm_api_type": "hub", "llm_url": "http://127.0.0.1:19090",
                                 "_meeting_automatic": True, "_model_kind": "chat",
                                 "llm_model": "synthetic"}, transport=transport)
        with self.assertRaisesRegex(RuntimeError, "действия"):
            list(provider.generate("Synthetic question"))
        transport.post.assert_not_called()
