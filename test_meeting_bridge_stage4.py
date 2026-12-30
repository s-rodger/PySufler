"""Meeting behavior through the Qt action boundary with isolated settings."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PySide6.QtWidgets import QApplication

import config_manager as config
from pysufler.audio import speech_tracks
from pysufler.history import HistoryStore
from pysufler.meeting_workflow import plan
from pysufler.profiles import ProfileStore
from pysufler.streaming import GenerationEvent
from pysufler.web_backend import WebBackend


class FixtureAnswers:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self.fail = False

    def reset(self):
        pass

    def generate(self, settings, question, history=(), *, token):
        self.calls.append((question, settings))
        self.started.set()
        while not self.release.wait(.01):
            token.check()
        if self.fail:
            raise RuntimeError("LLM недоступна")
        yield GenerationEvent("text", "Проверенный ответ")
        yield GenerationEvent("completed")


class MeetingBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        settings = config.normalize_settings({"save_history": False, "llm_model": "fixture"})
        profiles = ProfileStore(root / "profiles.json").load(settings)
        self.answers = FixtureAnswers()
        self.backend = WebBackend(settings=settings, profiles=profiles, history=HistoryStore(root / "history"),
                                  answers=self.answers)

    def tearDown(self):
        self.backend.close()
        self.answers.release.set()
        self.backend.session.wait_for_idle(1)
        self.temp.cleanup()

    def send(self, action, **payload):
        return json.loads(self.backend.dispatch(action, json.dumps(payload)))["ok"]

    def source(self, text, source="sys"):
        self.backend._source_transcript(self.backend.session.generation, source, text, True)

    def wait(self, condition):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            self.app.processEvents()
            if condition():
                return True
            time.sleep(.01)
        return False

    def test_smart_history_resolves_explicit_current_topic_and_keeps_search_local(self):
        question = "Что по этому вопросу обсуждалось на предыдущих встречах?"
        with patch.object(self.backend.library, "assistant_memory") as search:
            self.backend.ask_archive({"question": question, "history": True})
            search.assert_not_called()
            self.assertIn("Уточните тему", self.backend.state["answer"])
            self.backend.meeting.new_capture(10)
            self.backend.meeting.ingest("Тема: резервное копирование.", "sys", final=True)
            self.backend.ask_archive({"question": question, "history": True})
            search.assert_called_once_with("memory", "Что обсуждалось на предыдущих встречах? резервное копирование",
                                           local_only=True, details=False)
            self.assertEqual(self.backend.state["question"], question)

    def test_reopening_paused_dictionary_restores_unaccepted_proposals(self):
        bridge = self.backend.library
        meta = bridge.lib.create("Учебная сессия", ["file"])
        state = plan("file", "standard", False, "fixture")
        state["stt_id"] = "bound-stt"
        state["steps"]["dictionary"]["status"] = "review"
        bridge.options.store_dictionary("bound-stt", [
            {"term": "DEMO-42", "kind": "task", "variants": ["демо сорок два"]},
        ])
        meta.update(status="ready", duration=3, selection="file", workflow=state,
                    segments=[{"text": "Задача демо сорок два.", "speaker": "", "start": 0, "end": 1, "at": 0}])
        bridge.lib.save(meta)
        self.assertTrue(self.send("library:open", id=meta["id"]))
        self.assertTrue(self.wait(lambda: bridge.token is None))
        self.assertEqual(bridge.suggestions[0]["after"], "Задача DEMO-42.")
        self.assertEqual(bridge.lib.read(meta["id"])["segments"][0]["text"], "Задача демо сорок два.")
        self.assertEqual(bridge.state()["current"]["workflow"]["steps"]["dictionary"]["status"], "review")

    def test_manual_does_not_send_detected_questions(self):
        self.source("Когда начинается встреча?")
        self.backend._tick()
        self.assertFalse(self.answers.calls)

    def test_confirmed_live_question_does_not_wait_for_old_preview_timer(self):
        self.assertTrue(self.send("meeting:mode", mode="assisted"))
        self.backend.session.audio.continuous = True
        generation = self.backend.session.generation
        question = "Какие материалы нужны?"
        timing = ((0, len(question), (1., 4.)),)
        self.backend._source_transcript(generation, "sys", question, False, timing)
        self.backend._tick()
        self.assertTrue(self.answers.started.wait(1))
        self.backend._source_transcript(generation, "mic", question, True, timing)
        self.backend._source_transcript(generation, "sys", question, True, timing)
        self.answers.release.set()
        self.assertTrue(self.wait(lambda: self.backend.state["ai"]["state"] == "completed"))
        self.assertEqual(len(self.backend.meeting.public()["questions"]), 1)
        self.assertEqual(len(self.answers.calls), 1)

    def test_assisted_drafts_without_tools(self):
        self.assertTrue(self.send("meeting:mode", mode="assisted"))
        self.source("Подскажите, когда начинается встреча?")
        self.answers.release.set()
        self.assertTrue(self.wait(lambda: self.backend.state["ai"]["state"] == "completed"))
        question, settings = self.answers.calls[0]
        self.assertIn("встреча", question)
        self.assertFalse(settings["_agent_enabled"])
        self.assertIn("встреча", settings["_meeting_context"])
        self.assertEqual(self.backend.meeting.public()["questions"][0]["status"], "answered")

    def test_auto_stops_and_does_not_send_next_question(self):
        self.assertTrue(self.send("meeting:mode", mode="automatic"))
        self.source("Когда начинается встреча? Где лежит повестка?")
        self.assertTrue(self.wait(self.answers.started.is_set))
        self.assertTrue(self.answers.calls[0][1]["_agent_enabled"])
        self.assertTrue(self.send("meeting:stop"))
        self.assertTrue(self.wait(lambda: not self.backend.session.is_generating))
        self.backend._tick()
        self.assertEqual(self.backend.meeting.mode, "manual")
        self.assertEqual(len(self.answers.calls), 1)

    def test_editing_selected_question_pauses_queue_and_uses_edited_text(self):
        self.assertTrue(self.send("meeting:mode", mode="assisted"))
        self.source("Когда начинается встреча?")
        identifier = self.backend.meeting.public()["questions"][0]["id"]
        self.assertTrue(self.send("meeting:select", id=identifier))
        self.assertTrue(self.send("question:set", text="Когда начинается встреча по календарю?"))
        self.backend._tick()
        self.assertFalse(self.answers.calls)
        self.answers.release.set()
        self.assertTrue(self.send("answer:request"))
        self.assertTrue(self.wait(lambda: self.backend.state["ai"]["state"] == "completed"))
        self.assertEqual(self.answers.calls[0][0], "Когда начинается встреча по календарю?")

    def test_llm_failure_pauses_and_new_meeting_clears_state(self):
        self.answers.fail = True
        self.answers.release.set()
        self.assertTrue(self.send("meeting:mode", mode="automatic"))
        self.source("Когда начинается встреча? Где повестка?")
        self.assertTrue(self.wait(lambda: self.backend.state["ai"]["state"] == "error"))
        self.assertEqual(self.backend.snapshot()["meeting"]["status"], "paused")
        self.assertEqual(len(self.answers.calls), 1)
        self.assertTrue(self.send("meeting:new"))
        self.assertEqual(self.backend.meeting.context(), "")
        self.assertEqual(self.backend.snapshot()["meeting"]["questions"], [])

    def test_source_attribution_does_not_mix_audio(self):
        mic = np.full((300, 1), -32768, dtype=np.int16)
        sys_audio = np.full((200, 1), 300, dtype=np.int16)
        separated = dict(speech_tracks([mic], [sys_audio]))
        np.testing.assert_array_equal(separated["mic"], mic)
        np.testing.assert_array_equal(separated["sys"], sys_audio)
        self.assertEqual(list(speech_tracks([np.zeros((20, 1), dtype=np.int16)], [])), [])

    def test_auto_read_grant_is_explicit_and_reset_when_schema_changes(self):
        bridge = self.backend.agent
        profile, scope = bridge.identity()
        identifier = bridge.store.create(profile, scope, "Synthetic", url="http://127.0.0.1:9/mcp")
        tool = {"name": "lookup", "description": "Read fixture", "inputSchema": {"type": "object"},
                "annotations": {"readOnlyHint": True}}
        bridge.store.set_tools(profile, scope, identifier, [tool])
        self.assertFalse(self.send("mcp:auto-read", id=identifier, tool="lookup", enabled=True))
        bridge.store.set_tool_enabled(profile, scope, identifier, "lookup", True)
        self.assertTrue(self.send("mcp:auto-read", id=identifier, tool="lookup", enabled=True))
        self.assertTrue(bridge.public()["connections"][0]["tools"][0]["autoRead"])
        bridge.store.set_tools(profile, scope, identifier, [tool])
        self.assertTrue(bridge.public()["connections"][0]["tools"][0]["autoRead"])
        changed = {**tool, "inputSchema": {"type": "object", "additionalProperties": False}}
        bridge.store.set_tools(profile, scope, identifier, [changed])
        self.assertFalse(bridge.public()["connections"][0]["tools"][0].get("autoRead", False))
