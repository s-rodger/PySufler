"""Fault/recovery checks with synthetic loopback services. No user endpoints or SSH login."""

import asyncio
import json
import threading
import unittest
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, Mock, patch

import numpy as np

import config_manager as config
from pysufler import oral, xtts_tunnel
from pysufler.audio import AudioWindow, SAMPLE_RATE, _subtract_spill
from pysufler.echo import PlaybackEcho
from pysufler.mcp_client import MCPClient, MCPError
from pysufler.session import SessionController
from pysufler.speech import SpeechProfile, SpeechService
from pysufler.streaming import CancellationToken
from pysufler.transcription import TranscriptionService
from test_mcp_stage3 import HTTPFixture


class FaultEndpoint(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls[self.path] += 1
        attempt = self.server.calls[self.path]
        if attempt == 1:
            status = 503 if self.path != "/v1/chat/completions" else 500
            body = b'{"detail":"PRIVATE_INPUT"}'
            mime = "application/json"
        elif self.path == "/stt":
            self.server.wav = b"RIFF" in data
            status, body, mime = 200, b'{"text":"ok"}', "application/json"
        elif self.path == "/v1/chat/completions":
            self.server.chat = json.loads(data)
            status, mime = 200, "text/event-stream"
            body = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
        else:
            status, body, mime = 200, b"\x10\x01" * 1400, "audio/pcm"
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Retry-After", "0")
        self.end_headers()
        self.wfile.write(body)


class HttpRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FaultEndpoint)
        self.server.calls = Counter()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def test_whisper_busy_then_same_audio(self):
        notify = Mock()
        result = TranscriptionService().transcribe({"whisper_url": self.origin + "/stt"},
                                                   np.ones((16000, 1), dtype=np.int16),
                                                   token=CancellationToken(), on_retry=notify)
        self.assertEqual(result, "ok")
        self.assertTrue(self.server.wav)
        self.assertEqual(self.server.calls["/stt"], 2)
        notify.assert_called_once_with(0, 1, 2)

    def test_llm_failure_then_explicit_repeat_without_hub_or_failed_context(self):
        events, history = Mock(), Mock()
        settings = {**config.DEFAULT_SETTINGS, "llm_api_type": "openai", "llm_url": self.origin,
                    "llm_model": "local-test", "openai_api_key": "", "stream_answers": True}
        session = SessionController(settings, on_generation=events, on_answer=Mock(),
                                    on_status=Mock(), on_transcript=Mock(), history_writer=history)
        self.addCleanup(session.close)
        with patch("pysufler.providers.hub_headers", side_effect=AssertionError), \
                patch("pysufler.providers.list_hub_models", side_effect=AssertionError):
            session.request_answer("failed-synthetic")
            self.assertTrue(session.wait_for_idle())
            self.assertEqual(events.call_args.args[2], "error")
            self.assertNotIn("PRIVATE_INPUT", str(events.call_args_list))
            self.assertEqual(session.answer_failure, ("reachable", 500))
            self.assertEqual(self.server.calls["/v1/chat/completions"], 1)
            history.assert_not_called()
            self.assertTrue(session.request_answer("fresh-synthetic"))
            self.assertTrue(session.wait_for_idle())
            self.assertEqual(events.call_args.args[2:], ("completed", "ok"))
            self.assertNotIn("failed-synthetic", str(self.server.chat))
            self.assertEqual(len(self.server.calls), 1)
            history.assert_called_once()

    def test_xtts_503_then_short_pcm_without_automatic_replay(self):
        events, samples = [], []
        done = threading.Event()
        def notify(k, t):
            events.append((k, t))
            if k in ("error", "idle"):
                done.set()
        def sink(blocks, *args):
            samples.extend(blocks)
        service = SpeechService(notify, PlaybackEcho(), play=sink, tunnel=Mock(guard=Mock(return_value=AsyncMock())))
        profile = SpeechProfile("demo", engine="http", url=self.origin+"/speech",
                                pcm_stream=True, model="xtts-v2")
        # Replace only the endpoint constant in this test. No sample uploads.
        with patch("pysufler.speech.DEMO_URL", profile.url):
            service.enqueue("проверка", profile)
            self.assertTrue(done.wait(5))
            self.assertEqual(events[-1][0], "error")
            self.assertIn("XTTS", events[-1][1])
            self.assertNotIn("PRIVATE_INPUT", str(events))
            self.assertEqual(self.server.calls["/speech"], 1)
            done.clear()
            service.enqueue("повтор", profile)
            self.assertTrue(done.wait(5))
            self.assertEqual(events[-1][0], "idle")
            self.assertEqual(sum(map(len, samples)), 1400)
            self.assertEqual(self.server.calls["/speech"], 2)


class ClientRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_expired_call_cannot_replay_but_next_explicit_call_works(self):
        fixture = HTTPFixture()
        self.addAsyncCleanup(asyncio.to_thread, fixture.close)
        async with MCPClient.from_connection({"kind": "http", "url": fixture.url + "/json"}) as client:
            await client.list_tools()
            fixture.session = "next-session"
            with self.assertRaisesRegex(MCPError, "not retried"):
                await client.call_tool("echo", {"text": "old"})
            self.assertEqual(fixture.calls, 0)
            response = await client.call_tool("echo", {"text": "new"})
            self.assertEqual(response["content"][0]["text"], "new")
            self.assertEqual(fixture.calls, 1)
            self.assertEqual(fixture.initializations, 2)
            self.assertEqual([m["params"]["arguments"]["text"] for _,m,_ in fixture.messages
                              if m.get("method") == "tools/call"], ["old", "new"])

    async def test_dead_tunnel_needs_fresh_authorization_and_rejects_stale_socket(self):
        tunnel = xtts_tunnel.HomeTunnel()
        tunnel.configure("speech-fixture", 18019)
        first, second = Mock(pid=81), Mock(pid=82)
        first.poll.return_value = second.poll.return_value = None
        owner = [None]
        def launch(**settings):
            proc = first if not first.poll.return_value else second
            owner[0] = proc.pid
            return proc
        async def connect():
            tunnel.check(connect=True)
            async with asyncio.timeout(3):
                while tunnel.snapshot()["checking"]:
                    await asyncio.sleep(.01)
            self.assertTrue(tunnel.snapshot()["managed"])
        with patch.object(xtts_tunnel, "start_ssh", side_effect=launch) as ssh, \
                patch.object(xtts_tunnel, "socket_owner", side_effect=lambda *a: owner[0]), \
                patch.object(xtts_tunnel, "health", return_value={"state":"online", "pcm":True}):
            await connect()
            old_guard = tunnel.guard(True)
            first.poll.return_value = 255
            owner[0] = None
            self.assertFalse(tunnel.snapshot()["managed"])
            with self.assertRaises(ValueError):
                tunnel.require(True)
            self.assertEqual(ssh.call_count, 1)
            await connect()
            stream = Mock()
            stream.get_extra_info.return_value = (xtts_tunnel.HOST, 55001)
            info = {"return_value": stream}
            with self.assertRaises(ValueError):
                await old_guard("connection.connect_tcp.complete", info)
            new_guard = tunnel.guard(True)
            await new_guard("connection.connect_tcp.complete", info)
            await new_guard("http11.send_request_headers.started", {})
            tunnel.disconnect()
            second.terminate.assert_called_once()


class EchoAndPronunciation(unittest.TestCase):
    def test_returned_playback_on_both_sources_preserves_an_interruption(self):
        now = [0.]
        echo = PlaybackEcho(lambda: now[0])
        controller = SessionController({}, on_status=Mock(), on_answer=Mock(),
                                       on_transcript=Mock(), echo=echo)
        self.addCleanup(controller.close)
        ref = echo.begin("Речь из динамиков.")
        system = np.zeros((2 * SAMPLE_RATE, 1), dtype=np.int16)
        rng = np.random.default_rng(59)
        for i in range(10):
            now[0] = i * .1
            packet = rng.normal(0, 3300, (1280, 1)).astype(np.int16)
            echo.record(ref, packet)
            at = round(now[0] * SAMPLE_RATE) + 580
            system[at:at+len(packet)] = .7 * packet
        now[0] = 1.2
        echo.end(ref)
        microphone = np.zeros_like(system)
        microphone[1440:] = system[:-1440] * .46
        settings = {"_meeting_split_sources": True}
        spans = {"mic": (0., 2.), "sys": (0., 2.)}
        window = AudioWindow(len(system), True, False, {"mic": microphone, "sys": system}, spans)
        self.assertEqual(window.speech(settings, controller._remove_playback_audio), {})
        other = np.zeros_like(system)
        other[1800:10400] = rng.normal(0, 260, (8600, 1))
        window.tracks["mic"] = microphone + other
        tracks = window.speech(settings, controller._remove_playback_audio)
        self.assertEqual(set(tracks), {"mic"})
        self.assertGreater(np.corrcoef(tracks["mic"][:, 0], other[:, 0])[0, 1], .99)

    def test_subsecond_pcm_jitter_and_overlapping_speaker(self):
        now = [0.]
        echo = PlaybackEcho(lambda: now[0])
        controller = SessionController({}, on_status=Mock(), on_answer=Mock(),
                                       on_transcript=Mock(), echo=echo)
        self.addCleanup(controller.close)
        handle = echo.begin("Синтетический ответ.")
        system = np.zeros((2 * SAMPLE_RATE, 1), dtype=np.int16)
        rng = np.random.default_rng(746)
        # A streamed response. The device drains between some packets,
        # while the reference still sees a single continuous utterance.
        pos = 0
        for i, size in enumerate((1364, 1366, 800, 1366, 1366, 1364, 730, 1366, 1366, 1366)):
            packet = rng.normal(0, 3400, (size, 1)).astype(np.int16)
            echo.record(handle, packet)
            pos += (583, 0, 157, 41)[i % 4]
            system[pos:pos + size] = .65 * packet
            now[0] += size / SAMPLE_RATE
            pos += size
        echo.end(handle)
        # Check full and clipped windows. The first and last packet can be partial.
        for start, end in [(0, len(system)), (983, pos - 500)]:
            with self.subTest(start=start):
                span = {"sys": (start / SAMPLE_RATE, end / SAMPLE_RATE)}
                x = system[start:end]
                self.assertIsNone(controller._remove_playback_audio(x, span, "sys"))
                other = rng.normal(0, 440, x.shape).astype(np.int16)
                clean = controller._remove_playback_audio(x + other, span, "sys")
                self.assertGreater(np.corrcoef(clean[:, 0], other[:, 0])[0, 1], .994)
                np.testing.assert_array_equal(controller._remove_playback_audio(other, span, "sys"), other)

    def test_short_xtts_bursts_after_stalls_follow_independent_output_delays(self):
        now = [0.]
        echo = PlaybackEcho(lambda: now[0])
        controller = SessionController({}, on_status=Mock(), on_answer=Mock(),
                                       on_transcript=Mock(), echo=echo)
        self.addCleanup(controller.close)
        ref = echo.begin("Синтетический ответ.")
        rng = np.random.default_rng(42)
        system = np.zeros((4 * SAMPLE_RATE, 1), dtype=np.int16)
        for second, latency in enumerate((.054, .097, .18, .067)):
            now[0] = float(second)
            packet = rng.normal(0, 1700, (SAMPLE_RATE // 6, 1)).astype(np.int16)
            echo.record(ref, packet)
            start = second * SAMPLE_RATE + round(latency * SAMPLE_RATE)
            system[start:start+len(packet)] = .7 * packet
        now[0] = 3.2
        echo.end(ref)
        spans = {"sys": (0., 4.)}
        self.assertEqual(len(echo.audio_references(spans["sys"], split_stalls=True)), 4)
        self.assertIsNone(controller._remove_playback_audio(system, spans, "sys"))
        other = rng.normal(0, 210, system.shape).astype(np.int16)
        clean = controller._remove_playback_audio(system + other, spans, "sys")
        self.assertGreater(np.corrcoef(clean[:,0], other[:,0])[0,1], .998)
        np.testing.assert_array_equal(controller._remove_playback_audio(other, spans, "sys"), other)

    def test_diffuse_echo_filter_leaves_independent_speech(self):
        rng = np.random.default_rng(42)
        system = rng.normal(0, 1700, SAMPLE_RATE * 4).astype(np.int16)
        path = np.zeros(950)
        path[320] = 1.
        path[rng.choice(np.arange(321,920), 96, replace=False)] = rng.choice([-.82,.82], size=96)
        room = np.convolve(system, path/np.linalg.norm(path))[:len(system)]
        voice = np.zeros_like(room)
        voice[24000:39000] = rng.normal(0, 650, 15000)
        raw = (room*.65 + voice).astype(np.int16)
        result = _subtract_spill(raw[:,None], system[:,None], (0,4), (0,4))
        self.assertLess(np.linalg.norm(result[:,0] - voice), .2*np.linalg.norm(raw - voice))
        separate = rng.normal(0, 650, (len(system), 1)).astype(np.int16)
        unchanged = _subtract_spill(separate, system[:,None], (0,4), (0,4))
        np.testing.assert_array_equal(unchanged, separate)

    def test_reference_follows_long_speech_then_expires(self):
        now = [1.]
        echo = PlaybackEcho(lambda: now[0])
        service = SpeechService(Mock(), echo)
        speech = np.arange(67 * SAMPLE_RATE, dtype=np.int16).reshape(-1, 1)
        for block in service._tracked([speech], "Проверка длинного ответа.", CancellationToken(), SAMPLE_RATE):
            self.assertLessEqual(len(block), SAMPLE_RATE // 10)
            now[0] += len(block)/SAMPLE_RATE
        ref, timing = echo.audio_references((66, 68))[0]
        self.assertAlmostEqual(timing[0], 8.)
        self.assertAlmostEqual(timing[1], 68.)
        np.testing.assert_array_equal(ref, speech[-60*SAMPLE_RATE:])
        echo.retire_before(69.)
        self.assertFalse(echo.audio_references((66, 68)))
        self.assertTrue(echo.exclude("Проверка длинного ответа.", (66, 68)))

    def test_scope_switch_drops_audio_and_transcript_references(self):
        echo = PlaybackEcho(lambda: 1.)
        ref = echo.begin("Синтетический рабочий ответ.")
        echo.record(ref, np.ones((SAMPLE_RATE,1)))
        controller = SessionController({"connection_scope": "work"}, on_status=Mock(),
                                       on_answer=Mock(), on_transcript=Mock(), echo=echo)
        self.addCleanup(controller.close)
        controller._preview = "контекст работы"
        controller.configure({"connection_scope": "personal"})
        self.assertFalse(echo.audio_references((1,2)))
        self.assertFalse(controller._preview)

    def test_multitap_spill_and_gain_with_pre_roll(self):
        rng = np.random.default_rng(128)
        n = SAMPLE_RATE * 4
        system = rng.normal(0, 2700, n + 8000).astype(np.int16)
        response = (.76 * system + .24 * np.roll(system, 1) + .09 * np.roll(system, 383))
        mic = (np.linspace(.78, .45, n) * response[8000-1141:-1141] + rng.normal(0, 12, n)).astype(np.int16)
        result = _subtract_spill(mic[:,None], system[:,None], (0, 4), (-.5, 4))
        self.assertLess(float(np.linalg.norm(result.astype(float))/np.linalg.norm(mic.astype(float))), .055)

    def test_independent_speaker_not_muted_by_correlated_system_sound(self):
        rng = np.random.default_rng(910)
        system = rng.normal(0, 2300, (SAMPLE_RATE * 3, 1)).astype(np.int16)
        speaker = np.zeros_like(system)
        speaker[13000:27000, 0] = rng.normal(0, 1300, 14000)
        mic = (.8 * system + speaker).astype(np.int16)
        result = _subtract_spill(mic, system, (0,3), (0,3))
        self.assertGreater(np.corrcoef(result[:,0], speaker[:,0])[0,1], .998)

    def test_shared_pause_does_not_cut_a_speaking_participant(self):
        ones = np.ones((2*SAMPLE_RATE,1), dtype=np.int16) * 1300
        early = ones.copy()
        early[SAMPLE_RATE:] = 0
        window = AudioWindow(len(ones), False, False, {"mic": early, "sys": ones}, {"mic":(0,2),"sys":(0,2)})
        window.settle(0)
        self.assertFalse(window.complete)
        window.tracks["sys"] = early
        window.settle(0)
        self.assertTrue(window.complete)
        self.assertAlmostEqual(window.end/SAMPLE_RATE, 1.3, places=2)

    def test_terms_and_units_are_only_prepared_for_speech(self):
        text = "API отвечает за 250 мс. Нужно 12 ГБ, 1 сек и 2.5 ГГц."
        self.assertEqual(oral.prepare(text), text)
        self.assertEqual(oral.prepare(text, expand=True),
                         "эй пи ай отвечает за 250 миллисекунд. Нужно 12 гигабайт, 1 секунда и 2,5 гигагерца.")
        self.assertEqual(oral.prepare("VPN, CI/CD и UI.", expand=True, custom="UI = интерфейс"),
                         "ви пи эн, си ай си ди и интерфейс.")
        self.assertEqual(oral.prepare("12 GB VRAM, 2 ГБ RAM, 130 ms", expand=True),
                         "12 гигабайт видеопамяти, 2 гигабайта оперативной памяти, 130 миллисекунд")
