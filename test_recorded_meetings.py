"""Regressions for archive capture, profile boundaries and meeting intelligence."""
from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock
import wave
from xml.etree import ElementTree
import zipfile

import numpy as np
from PySide6.QtWidgets import QApplication

import config_manager as config
from pysufler.audio import AudioCapture, SAMPLE_RATE as RATE
from pysufler.history import HistoryStore
from pysufler.meeting_bridge import _edit, _export, _import
from pysufler.agent import meeting_question
from pysufler.meeting_export import export
from pysufler.meeting_store import Library, Recorder, lock_record, wav_header
from pysufler.meeting_stt import transcribe, extract, _parts
from pysufler.minutes import analyze, ask, _notes, _sections
from pysufler.profiles import ProfileStore
from pysufler.shared_capture import SharedCapture
from pysufler.streaming import CancellationToken, GenerationCancelled, GenerationEvent
from pysufler.stt_profiles import idp_headers, normalize_stt_settings
from pysufler.transcription import TranscriptionService
from pysufler.web_backend import WebBackend


def sample_rows():
    return [
        dict(text=s, start=i * 3, end=i * 3 + 2.5, at=i * 3, speaker="Тест")
        for i, s in enumerate(("Решили проверить DEMO-12.", "Анна подготовит расписание до пятницы.",
                               "Сколько мест в группе?", "Сроки запуска пока не определены.",
                               "План занятия пока не согласован."))
    ]


def fake_registry(text):
    provider = Mock()
    provider.generate.side_effect = lambda *a, **k: iter([GenerationEvent("text", text), GenerationEvent("completed")])
    registry = Mock()
    registry.create.return_value = provider
    return registry


class LibraryCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = dict(active_profile_id="demo", connection_scope="personal", llm_model="demo-model",
                        mic_enabled=True, system_audio_enabled=False, input_device=None, stt_processing_mode="live")
        self.lib = Library(self.root, self.cfg)
        self.token = CancellationToken()

    def meeting(self):
        meta = self.lib.create("Открытый урок", ["file"])
        meta.update(status="ready", duration=16, participants=["Мария"], segments=sample_rows())
        meta["minutes"] = analyze(self.cfg, meta["segments"], "standard", self.token, lambda x: None,
             fake_registry(json.dumps({"summary": "План занятия", "details": [1], "decisions": [1],
                                       "actions": [{"ref": 2, "owner": "Анна", "due": "до пятницы"}],
                                       "questions": [3]})))
        self.lib.save(meta)
        return meta


class StoreTests(LibraryCase):
    def test_isolated_partitions_even_if_scope_changes_or_root_shared(self):
        item = self.meeting()
        for cfg in ({**self.cfg, "connection_scope": "work"}, {**self.cfg, "active_profile_id": "demo2"}):
            other = Library(self.root, cfg)
            self.assertFalse(other.search())
            with self.assertRaises(RuntimeError):
                other.read(item["id"])
            with self.assertRaises(ValueError):
                other.save(item)
            with self.assertRaises(ValueError):
                other.track(item, "file")

    def test_cannot_read_other_paths(self):
        for bad in ("..", "/a", "1"*31, "e"*32 + "/a", None):
            with self.assertRaises(ValueError):
                self.lib.read(bad)
        item = self.meeting()
        item["tracks"]["file"] = "../else.wav"
        self.lib.save(item)
        with self.assertRaises(ValueError):
            self.lib.read(item["id"])

    def test_folder_preference_survives_restart_without_moving_files(self):
        key = self.meeting()["id"]
        target = self.root / "Данные"
        target.mkdir()
        self.lib.choose(target)
        another = Library(self.root, self.cfg)
        self.assertEqual(another.parent, target)
        self.assertFalse(another.search())
        self.assertTrue(self.lib.read(key))
        another.choose(self.root)
        self.assertEqual(len(Library(self.root, self.cfg).search()), 1)

    def test_search_across_all_fields(self):
        item = self.meeting()
        for q in ["ОТКРЫТЫЙ", "Мария", "расписание", "DEMO-12", "план занятия", "Анна пятницы",
                  item["date"][:10], "сколько мест"]:
            self.assertEqual([x["id"] for x in self.lib.search(q)], [item["id"]], q)
        self.assertEqual(self.lib.search("другой проект"), [])

    def test_crash_recovery_does_not_depend_on_valid_header_sizes(self):
        item = self.lib.create("Тест", {"mic", "sys"})
        for source in item["tracks"]:
            (self.lib.path(item["id"]) / (source + ".wav")).write_bytes(wav_header(0) + b"\x01\x00"*RATE + b"\x01")
        saved = self.lib.recover(item["id"])
        self.assertEqual(saved["status"], "recovered")
        for source in saved["tracks"]:
            with wave.open(str(self.lib.track(saved, source))) as audio:
                self.assertEqual(audio.getnframes(), RATE)
        with self.assertRaises(RuntimeError):
            self.lib.recover(item["id"])

    def test_other_instance_cannot_repair_an_active_recorder(self):
        recorder = Recorder(self.lib, "Проверка", {"mic"}, "wav")
        try:
            with self.assertRaisesRegex(RuntimeError, "уже открыта"):
                self.lib.recover(recorder.meta["id"])
        finally:
            recorder.finish()

    def test_paused_sources_are_not_written(self):
        now = [0.]
        writer = Recorder(self.lib, "Пауза", {"mic", "sys"}, "wav", lambda: now[0])
        writer.resume()
        first = np.full(RATE, 100, np.int16)
        now[0] = 1
        writer.accept("mic", first, 1)
        writer.accept("sys", -first, 1)
        writer.pause()
        now[0] = 50
        writer.accept("mic", first * 9, 50)
        writer.resume()
        now[0] = 51
        writer.accept("mic", first*2, 51)
        writer.pause()
        meta = writer.finish()
        self.assertEqual(meta["duration"], 2)
        for src, expected in (("mic", [first, first*2]), ("sys", [-first, first*0])):
            with wave.open(str(self.lib.track(meta, src))) as f:
                self.assertTrue(np.array_equal(np.frombuffer(f.readframes(RATE*2), "<i2"), np.concatenate(expected)))

    def test_stereo_loopback_is_downmixed_without_doubling_time_or_wrapping(self):
        now = [0.]
        writer = Recorder(self.lib, "Стерео", {"sys"}, "wav", lambda: now[0])
        writer.resume()
        left = np.tile(np.array([30000, -31000, 0, 100], np.int16), RATE//4)
        right = np.tile(np.array([20000, -30000, 2, 10], np.int16), RATE//4)
        now[0] = 1
        writer.accept("sys", np.column_stack((left, right)), 1)
        meta = writer.finish()
        with wave.open(str(self.lib.track(meta, "sys"))) as f:
            self.assertEqual((f.getnframes(), f.getnchannels()), (RATE, 1))
            self.assertTrue(np.array_equal(np.frombuffer(f.readframes(RATE), "<i2"),
                                           (left.astype(np.int32) + right) // 2))

    def test_speaker_snapshot_copies_only_recent_checkpointed_frames(self):
        now = [0.]
        writer = Recorder(self.lib, "Срез", {"sys"}, "wav", lambda: now[0])
        writer.resume()
        now[0] = 2.
        writer.accept("sys", np.repeat(np.array([100, 200], np.int16), RATE), 2.)
        meta = writer.finish()
        original = self.lib.track(meta, "sys")
        before = original.read_bytes()
        snapshot = self.root / "tail.wav"
        self.assertEqual(writer.copy_recent_audio("sys", snapshot, seconds=1), (1., 1.))
        with wave.open(str(snapshot)) as audio:
            self.assertEqual(audio.readframes(RATE), b"\xc8\x00" * RATE)
        self.assertEqual(original.read_bytes(), before)

    def test_edits_do_not_allow_client_timestamp_injection(self):
        item = self.meeting()
        _edit(item, {"changes": {"0": {"text": "Исправлено", "speaker": "Анна", "start": -20}}})
        self.assertEqual(item["segments"][0]["start"], 0)
        self.assertIsNone(item["minutes"])
        self.assertEqual(item["segments"][0]["speaker"], "Анна")

    def test_metadata_does_not_change_results(self):
        self.assertIsNotNone(_edit(self.meeting(), {"participants": ["Алексей"]})["minutes"])

    def test_bad_metadata_does_not_break_other_search_results(self):
        healthy, broken = self.meeting(), self.meeting()
        broken["segments"] = [None]
        self.lib.save(broken)
        for query in ("", "DEMO-12"):
            self.assertEqual([row["id"] for row in self.lib.search(query)], [healthy["id"]])

    def test_reject_playlist_before_creating_history_or_decoding(self):
        source = self.root / "wrong.mp3"
        source.write_bytes(b"#EXTM3U\nhttps://example.invalid/sound\n")
        with self.assertRaises(RuntimeError):
            _import(self.lib, "Ошибка", source, "wav", self.token)
        self.assertEqual(self.lib.search(), [])


class TestSharedCapture(LibraryCase):
    @contextmanager
    def hardware(self):
        physical = AudioCapture()
        with patch("pysufler.audio.sd.InputStream") as mic, patch.object(physical, "start_system_audio") as sys:
            shared = SharedCapture(lambda _: None, physical)
            try:
                yield shared, mic, sys
            finally:
                shared.detach()
                shared.close()

    def test_two_consumers_one_stream_and_independent_stop(self):
        with self.hardware() as (shared, mic, sys):
            writer = Mock(sources={"mic", "sys"}, application=None)
            shared.attach(writer, self.cfg)
            self.assertFalse(shared.running)
            shared.start(self.cfg, threading.Event())
            pcm = np.ones((1024, 1), dtype=np.int16)
            shared.devices.audio_callback(pcm, len(pcm), None, 0)
            shared.devices.tap("sys", pcm, time.monotonic())
            self.assertIsNotNone(shared._mic_buffer)
            self.assertIsNone(shared._sys_buffer)
            shared.close()
            self.assertTrue(shared.devices.running)
            shared.devices.audio_callback(pcm, len(pcm), None, 0)
            self.assertEqual(writer.accept.call_count, 3)
            shared.detach()
            self.assertFalse(shared.devices.running)
            self.assertEqual((mic.call_count, sys.call_count), (1, 1))
            mic.return_value.close.assert_called_once()

    def test_join_archive_to_stt_and_release_unused_inputs(self):
        with self.hardware() as (shared, mic, sys):
            shared.start(self.cfg, threading.Event())
            shared.attach(Mock(sources={"sys"}, application=None), self.cfg)
            self.assertTrue(shared.devices.system_audio_active)
            shared.detach()
            self.assertTrue(shared.running)
            self.assertFalse(shared.devices.system_audio_active)
            shared.close()
            self.assertEqual((mic.call_count, sys.call_count), (1, 1))

    def test_bad_optional_input_does_not_close_active_mic(self):
        with self.hardware() as (shared, mic, sys):
            shared.start(self.cfg, threading.Event())
            sys.side_effect = OSError("Unavailable")
            with self.assertRaises(RuntimeError):
                shared.attach(Mock(sources={"sys"}, application=None), self.cfg)
            self.assertTrue(shared.running)
            mic.return_value.close.assert_not_called()

    def test_application_failure_never_opens_system_loopback(self):
        with self.hardware() as (shared, mic, sys):
            shared.start(self.cfg, threading.Event())
            sys.side_effect = OSError("Application unavailable")
            with self.assertRaises(RuntimeError):
                shared.attach(Mock(sources={"mic", "sys"}, application="42:7"), self.cfg)
            sys.assert_called_once_with("42:7")
            self.assertTrue(shared.running)
            mic.return_value.close.assert_not_called()

    def test_end_of_application_does_not_replace_scoped_assistant_audio(self):
        with self.hardware() as (shared, _, sys):
            device = shared.devices
            def open_application(source):
                device.application_source = source
                device.system_audio_active = True
            sys.side_effect = open_application
            shared.attach(Mock(sources={"sys"}, application="42:7"), self.cfg)
            shared.start({**self.cfg, "system_audio_enabled": True}, threading.Event())
            device.system_audio_active = False
            shared.detach()
            sys.assert_called_once_with("42:7")
            self.assertFalse(shared.system_audio_active)


class IntelligenceTests(LibraryCase):
    def test_quick_reply_and_details_are_requested_separately(self):
        prompt = "Когда занятие?"
        self.assertEqual(meeting_question({}, prompt), prompt)
        brief = meeting_question(dict(_quick_answers=True, _meeting_context="В пятницу"), prompt)
        detailed = meeting_question(dict(_meeting_details=True), prompt)
        self.assertIn("1–3", brief)
        self.assertIn("В пятницу", brief)
        self.assertNotIn("1–3", detailed)
        self.assertIn("источники", detailed)

    def test_user_selected_depth_and_literal_only(self):
        for level in ("brief", "standard", "detailed"):
            registry = fake_registry(json.dumps({
                "summary": "План", "details": [1, 2], "decisions": [1, 3, 4, 999],
                "actions": [{"ref": 2, "owner": "Борис", "due": "31 января"}],
                "questions": [3]}))
            notes = analyze(self.cfg, sample_rows(), level, self.token, lambda x: None, registry)
            self.assertEqual(notes["detail"], level)
            self.assertEqual(notes["jira"], [{"text": "DEMO-12", "ref": 1}])
            self.assertEqual([x["ref"] for x in notes["decisions"]], [1])
            self.assertEqual(notes["actions"][0]["owner"], "Анна")
            self.assertEqual(notes["actions"][0]["due"], "до пятницы")
            self.assertEqual([x["ref"] for x in notes["questions"]], [3])

    def test_freeform_summary_cannot_invent_task_or_date(self):
        raw = {"summary": "Проверка формы поручена Марии до 20 июня.", "details": [1],
               "actions": [{"ref": 1, "owner": "Мария", "due": "20 июня"}]}
        notes = analyze(self.cfg, [{"text": "Проверили форму."}], "standard", self.token,
                        lambda x: None, fake_registry(json.dumps(raw)))
        self.assertEqual(notes["summary"], "Проверили форму.")
        self.assertFalse(notes["actions"])

    def test_proposal_and_negative_are_not_facts(self):
        cases = ["Мы не решили открыть запись.", "Решение не принято.",
                 "Предлагаю объявить набор.", "Решили отменить обучение?", "Пока не назначили дату."]
        for sentence in cases:
            raw = dict(summary="План", decisions=[1], actions=[1])
            notes = _notes(json.dumps(raw), [{"text": sentence, "ref": 1}])
            self.assertFalse(notes["decisions"] or notes["actions"], sentence)

    def test_speaker_and_model_guess_do_not_create_task_metadata(self):
        rows = [dict(text="Нужно проверить расписание.", speaker="Сергей", ref=1)]
        record = {"summary": "План", "actions": [{"ref": 1, "owner": "Сергей", "due": "завтра"}]}
        notes = _notes(json.dumps(record), rows)
        self.assertEqual((notes["actions"][0]["owner"], notes["actions"][0]["due"]), ("", ""))
        self.assertEqual(notes["discarded"], 2)

    def test_untrusted_summary_or_invalid_depth(self):
        with self.assertRaises(RuntimeError):
            _notes("ответ с ошибкой", [])
        with self.assertRaises(RuntimeError):
            analyze(self.cfg, sample_rows(), "unknown", self.token, print, fake_registry(""))

    def test_chunking_keeps_original_links(self):
        parts = list(_sections([{"text": "А" * 6400 + ". Сколько записей?", "speaker": ""}]))
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(x["line"] == 1 for part in parts for x in part))
        self.assertEqual(sum(r["text"].count("А") for p in parts for r in p), 6400)

    def test_bounded_question_keeps_matching_part_and_only_valid_sources(self):
        a, b = self.meeting(), self.meeting()
        a["segments"][0]["text"] = "Текст " * 3900
        b["segments"][1]["text"] = "Разбирали объективы."
        registry = fake_registry("Да [2:2] [2:2] [3:7]")
        reply = ask(self.cfg, [a, b], "Объективы обсуждали?", self.token, registry)
        self.assertTrue(reply["partial"])
        self.assertEqual([r["id"] for r in reply["sources"]], [b["id"]])
        messages = registry.create.return_value.generate.call_args.kwargs["messages"]
        self.assertLess(len(messages[1]["content"]), 15000)
        self.assertNotIn(a["owner"], messages[1]["content"])

    def test_cancellation_precedes_network(self):
        registry = fake_registry("")
        self.token.cancel()
        with self.assertRaises(GenerationCancelled):
            analyze(self.cfg, sample_rows(), "standard", self.token, print, registry)
        registry.create.assert_not_called()


class STTTests(LibraryCase):
    def setUp(self):
        super().setUp()
        self.cfg.update(active_stt_profile_id="demo-stt")
        self.corp = dict(connection_scope="work", llm_api_type="corporate", _work_gateway=True,
                         llm_url="https://invalid.example/v1", stt_api_type="idp", auth_method="bearer",
                         openai_api_key="test", stt_model="asr", stt_diarize=True,
                         whisper_url="https://invalid.example/audio/transcriptions")

    def test_chunked_audio_has_no_holes(self):
        samples = np.arange(93 * RATE, dtype=np.int16)
        p = self.root / "sample.wav"
        p.write_bytes(wav_header(len(samples)) + samples.tobytes())
        blocks = list(_parts(p))
        self.assertEqual(len(blocks), 3)
        acc = 0
        for offset, frames in blocks:
            self.assertEqual(round(offset * RATE), acc)
            np.testing.assert_array_equal(frames, samples[acc:acc+len(frames)])
            acc += len(frames)
        self.assertEqual(acc, len(samples))

    def test_incomplete_or_invalid_times_do_not_become_subtitles(self):
        self.assertEqual(extract("{}", "Да", 7, 9)[0],
                         {"speaker": "", "text": "Да", "at": 7, "start": None, "end": None})
        for v in (None, float("nan"), -1, 15, False, "0"):
            row = extract(json.dumps({"segments": [{"text": "Да", "start": v, "end": 5}]}), "", 3, 6)[0]
            self.assertIsNone(row["end"])

    def test_numeric_zero_is_a_valid_speaker_id(self):
        raw = json.dumps({"segments": [{"text": "Да", "speaker": 0}, {"text": "Нет", "speaker": None}]})
        self.assertEqual([r["speaker"] for r in extract(raw, "", 0, 3)], ["Спикер 0", ""])

    def test_explicit_diarization_one_file_source_not_a_speaker(self):
        service = Mock()
        service.transcribe_file.return_value = (json.dumps({"segments": [
            {"start": 2.4, "end": 3.5, "speaker": "A", "text": "Вопрос?"},
            {"start": 47.1, "end": 49, "speaker": "B", "text": "Ответ."}
        ]}), "")
        rows = transcribe({**self.cfg, "stt_diarize": True}, self.root / "mic.wav", 49,
                          self.token, lambda x: None, service)
        self.assertEqual([row["speaker"] for row in rows], ["A", "B"])
        self.assertEqual(rows[-1]["at"], 47.1)
        service.transcribe_file.assert_called_once()
        service.transcribe_with_raw.assert_not_called()

    def test_idp_rejects_cross_origin_and_personal_profiles(self):
        self.assertTrue(idp_headers(self.corp)["Authorization"].startswith("Bearer "))
        for change in ({"connection_scope": "personal"}, {"_work_gateway": False},
                       {"openai_api_key": ""}, {"whisper_url": "https://other.invalid/audio/transcriptions"},
                       {"whisper_url": "http://invalid.example/audio/transcriptions"},
                       {"whisper_url": "https://invalid.example/audio/transcriptions?q=1"},
                       {"whisper_url": "https://invalid.example/other"}):
            with self.assertRaises(RuntimeError):
                idp_headers({**self.corp, **change})

    def test_contract_uses_required_fields_and_no_credential_in_form(self):
        p = self.root / "test.wav"
        p.write_bytes(wav_header(1) + bytes(2))
        transport = Mock()
        reply = transport.post.return_value
        reply.status_code = 200
        reply.json.return_value = {"segments": [{"speaker": "A", "text": "Проверка"}]}
        reply.text = json.dumps(reply.json.return_value)
        _, text = TranscriptionService(transport).transcribe_file(self.corp, p, token=self.token)
        self.assertEqual(text, "Проверка")
        args = transport.post.call_args.kwargs
        self.assertEqual(args["data"], {"model": "asr", "diarize": "true", "response_format": "verbose_json"})
        self.assertIn("Authorization", args["headers"])
        self.assertFalse(args["allow_redirects"])

    def test_no_service_by_default_or_invalid_profile(self):
        service = Mock()
        with self.assertRaises(RuntimeError):
            transcribe({}, None, 10, self.token, print, service)
        self.assertFalse(service.mock_calls)
        with self.assertRaises(ValueError):
            normalize_stt_settings({"stt_diarize": "false"})
        self.assertEqual(normalize_stt_settings({})["stt_api_type"], "whisper")


class ExportTests(LibraryCase):
    def test_text_formats_and_source_metadata(self):
        meta = self.meeting()
        for kind in ("minutes", "transcript"):
            for ext in ("txt", "md", "json"):
                out = self.root / ("test." + ext)
                export(meta, kind, ext, out)
                contents = out.read_text("utf-8")
                self.assertIn("Открытый урок", contents)
                self.assertIn("Анна", contents)
                self.assertNotIn(meta["owner"], contents)
                self.assertNotIn("file.wav", contents)
                if ext == "json":
                    data = json.loads(contents)
                    self.assertIn("minutes" if kind == "minutes" else "segments", data)
                    self.assertNotIn("tracks", data)

    def test_word_no_macros_or_external_parts(self):
        meta = self.meeting()
        meta["title"] = "Текст <проверка> & «пример»"
        target = self.root / "test.docx"
        for kind in ("minutes", "transcript"):
            export(meta, kind, "docx", target)
            with zipfile.ZipFile(target) as doc:
                for name in doc.namelist():
                    self.assertNotIn("vba", name.lower())
                    content = doc.read(name)
                    self.assertNotIn(b'TargetMode="External"', content)
                    ElementTree.fromstring(content)
                text = "".join(ElementTree.fromstring(doc.read("word/document.xml")).itertext())
                self.assertIn(meta["title"], text)
                self.assertIn("Анна", text)

    def test_subtitles_require_valid_timings(self):
        meta = self.meeting()
        for ext, decimal in (("srt", ","), ("vtt", ".")):
            target = self.root / ("sample." + ext)
            export(meta, "transcript", ext, target)
            text = target.read_text("utf-8")
            self.assertIn(f"00:00:00{decimal}000 --> 00:00:02{decimal}500", text)
            self.assertEqual(text.startswith("WEBVTT"), ext == "vtt")
        meta["segments"][1]["start"] = None
        with self.assertRaises(RuntimeError):
            export(meta, "transcript", "srt", target)

    def test_no_overwriting_library_or_output_on_cancel(self):
        meta = self.meeting()
        target = self.root / "sample.txt"
        target.write_text("before", "utf-8")
        self.token.cancel()
        with self.assertRaises(GenerationCancelled):
            _export(self.lib, meta, "minutes", "txt", "mix", target, self.token)
        self.assertEqual(target.read_text("utf-8"), "before")
        with self.assertRaises(RuntimeError):
            _export(self.lib, meta, "minutes", "json", "mix",
                    self.lib.path(meta["id"]) / "meeting.json", self.token)


class BridgeTests(LibraryCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        cfg = config.normalize_settings({"save_history": False, "system_audio_enabled": False})
        profiles = ProfileStore(self.root / "profiles.json").load(cfg)
        self.backend = WebBackend(settings=cfg, profiles=profiles, history=HistoryStore(self.root / "history"))
        self.addCleanup(self.backend.close)
        self.bridge = self.backend.library
        self.lib = self.bridge.lib

    def test_explicit_archive_is_not_live_capture(self):
        with patch.object(self.backend.session.audio, "attach", side_effect=RuntimeError("SYS")):
            with self.assertRaises(RuntimeError):
                self.bridge.dispatch("start", {"sys": True})
        self.assertFalse(self.lib.search())
        self.assertFalse(self.bridge.meters()["active"])

    def test_seek_is_lightweight_and_checks_file_for_every_access(self):
        meta = self.meeting()
        args = {"id": meta["id"], "track": "file", "at": 4}
        self.bridge.dispatch("open", args)
        self.bridge.current["segments"] *= 3000
        self.bridge.player = Mock()
        updates = []
        self.backend.changed.connect(updates.append)
        with patch.object(self.lib, "read", side_effect=AssertionError("reread")), \
                patch.object(self.lib, "track", return_value=self.root / "file.wav") as check:
            for seek in (4, 8, 12):
                result = self.backend.dispatch("library:play", json.dumps(dict(args, at=seek)))
                self.assertTrue(json.loads(result)["ok"])
            self.assertEqual(check.call_count, 3)
        self.assertEqual(len(updates), 3)
        for data in updates:
            self.assertLess(len(data), 1024)
            self.assertEqual(set(json.loads(data)["patch"]["library"]), {"busy", "message", "error"})
        with self.assertRaises(RuntimeError):
            self.bridge.dispatch("play", args)

    def test_stale_progress_cannot_modify_new_library(self):
        self.bridge.token = self.token
        ticket = self.bridge._ticket
        self.bridge._progress(ticket, "Операция")
        self.assertEqual(self.bridge.message, "Операция")
        self.backend.settings["active_profile_id"] = "other"
        self.bridge.reset()
        self.bridge._progress(ticket, "Из предыдущего профиля")
        self.assertFalse(self.bridge.message)

    def test_profile_change_ignores_outgoing_result(self):
        meta = self.meeting()
        self.bridge.dispatch("open", {"id": meta["id"]})
        old = self.bridge._ticket
        self.bridge.token = self.token
        self.backend.settings["active_profile_id"] = "other"
        self.bridge.reset()
        self.assertTrue(self.token.event.is_set())
        self.bridge._receive(old, {"current": meta, "answer": "old"})
        self.assertIsNone(self.bridge.current)
        self.assertIsNone(self.bridge.answer)
        self.assertFalse(self.bridge.lib.search())

    def test_no_implicit_consent(self):
        meta = self.meeting()
        self.bridge.dispatch("open", {"id": meta["id"]})
        with patch.object(self.bridge, "_run") as worker:
            for cmd in ("ask", "transcribe", "analyze"):
                with self.assertRaises(RuntimeError):
                    self.bridge.dispatch(cmd, {"id": meta["id"], "ids": [meta["id"]], "question": "Что?"})
            worker.assert_not_called()

    def test_initial_seek_is_delayed_until_qt_finishes_loading(self):
        from PySide6.QtMultimedia import QMediaPlayer
        p = self.bridge.player = Mock()
        item = self.meeting()
        (self.lib.path(item["id"]) / "file.wav").write_bytes(wav_header(1) + bytes(2))
        self.bridge.preview(self.lib, item, "file", 7.3)
        p.setPosition.assert_not_called()
        self.bridge._media_status(QMediaPlayer.MediaStatus.LoadedMedia)
        p.setPosition.assert_called_once_with(7300)
        self.bridge.stop_preview()
        self.bridge._media_status(QMediaPlayer.MediaStatus.LoadedMedia)
        p.play.assert_called_once()

    def test_old_profile_access_blocked_even_with_stale_ui(self):
        self.backend.settings["connection_scope"] = "work"
        with self.assertRaises(RuntimeError):
            self.bridge.dispatch("refresh", {})

    def wait_for_job(self):
        deadline = time.monotonic() + 4
        while self.bridge.token and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertIsNone(self.bridge.token)

    def test_network_failure_does_not_replace_transcript_or_protocol(self):
        meta = self.meeting()
        (self.lib.path(meta["id"]) / "file.wav").write_bytes(wav_header(160) + bytes(320))
        params = dict(id=meta["id"], confirmed=True)
        self.bridge.dispatch("open", params)
        self.backend._stt_bound = True
        for action in ("transcribe", "analyze"):
            with self.subTest(operation=action), patch("pysufler.meeting_bridge." + action,
                    side_effect=RuntimeError("HTTP 503 https://example.invalid/private-resource")) as service:
                self.bridge.dispatch(action, params)
                self.wait_for_job()
                service.assert_called_once()
                self.assertTrue(self.bridge.error)
                self.assertNotIn("private-resource", self.bridge.error)
                self.assertEqual(self.bridge.current, meta)
                self.assertEqual(self.lib.read(meta["id"]), meta)

    def test_cancel_after_inference_has_no_partial_commit(self):
        meta = self.meeting()
        params = dict(id=meta["id"], confirmed=True)
        self.bridge.dispatch("open", params)
        entered = threading.Event()
        def delayed(settings, rows, detail, token, progress, **options):
            entered.set()
            token.event.wait(timeout=2)
            return {"summary": "Поздний результат"}
        with patch("pysufler.meeting_bridge.analyze", delayed):
            self.bridge.dispatch("analyze", params)
            self.assertTrue(entered.wait(2))
            self.bridge.dispatch("cancel", {})
            self.wait_for_job()
        self.assertIn("отменено", self.bridge.message)
        self.assertEqual(self.lib.read(meta["id"]), meta)

    def test_interrupt_stops_both_consumers_and_does_not_request_final_stt(self):
        with patch("pysufler.audio.sd.InputStream") as stream, patch.object(
                self.backend.session.transcription, "transcribe") as request:
            self.bridge.dispatch("start", dict(mic=True))
            self.backend.session.start_recording(self.cfg | {"stt_processing_mode": "final"})
            self.backend.session._stt_tokens.add(self.token)
            self.backend.meeting.mode = "automatic"
            self.backend.interrupt()
            stream.assert_called_once()
            stream.return_value.close.assert_called_once()
            self.assertFalse(self.backend.session.audio.running)
            self.assertIsNone(self.bridge.writer)
            self.assertEqual(self.backend.meeting.mode, "manual")
            self.assertEqual(self.backend.state["stt"]["state"], "idle")
            self.assertTrue(self.token.event.is_set())
            request.assert_not_called()

    def test_unplug_ends_recording_and_permits_repair(self):
        with patch("pysufler.audio.sd.InputStream") as mic:
            self.bridge.dispatch("start", dict(mic=True))
            identifier = self.bridge.writer.meta["id"]
            self.bridge.writer.started -= .25
            mic.return_value.active = False
            self.bridge.tick(time.monotonic())
            self.bridge.tick(time.monotonic())
            self.assertIn("Микрофон", self.bridge.error)
            self.assertIsNone(self.bridge.writer)
            self.assertEqual(self.lib.read(identifier)["status"], "interrupted")
            self.assertGreaterEqual(self.lib.recover(identifier)["duration"], .25)
