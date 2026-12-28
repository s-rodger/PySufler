import io
import threading
import unittest
import wave
from unittest.mock import Mock

from pysufler.audio import AudioCapture
from pysufler.speech import SpeechProfile, SpeechService


class RecordingLifecycleTest(unittest.TestCase):
    def test_concurrent_stop_releases_each_native_handle_once(self):
        capture = AudioCapture()
        mic, system, driver = Mock(), Mock(), Mock()
        driver.terminate.side_effect = system.close
        capture.stream, capture.system_stream, capture.system_pa = mic, system, driver
        start = threading.Barrier(3)

        def stop():
            start.wait()
            capture.close()

        threads = [threading.Thread(target=stop) for _ in range(2)]
        for thread in threads:
            thread.start()
        start.wait()
        for thread in threads:
            thread.join(2)
            self.assertFalse(thread.is_alive())
        mic.stop.assert_called_once()
        mic.close.assert_called_once()
        system.stop_stream.assert_called_once()
        system.close.assert_called_once()
        driver.terminate.assert_called_once()

    def test_native_stop_error_does_not_skip_release_or_repeat_it(self):
        capture = AudioCapture()
        mic, system, driver = Mock(), Mock(), Mock()
        driver.terminate.side_effect = system.close
        capture.stream, capture.system_stream, capture.system_pa = mic, system, driver
        system.stop_stream.side_effect = RuntimeError("native stop")
        with self.assertRaisesRegex(RuntimeError, "native stop"):
            capture.close()
        capture.close()
        system.close.assert_called_once()
        driver.terminate.assert_called_once()
        mic.close.assert_called_once()

    def test_running_reader_keeps_its_handles_until_retry(self):
        capture = AudioCapture()
        reader, system, driver = Mock(), Mock(), Mock()
        driver.terminate.side_effect = system.close
        reader.is_alive.side_effect = [True, False]
        capture._system_reader_thread, capture.system_stream, capture.system_pa = reader, system, driver
        with self.assertRaises(RuntimeError):
            capture.close()
        system.close.assert_not_called()
        driver.terminate.assert_not_called()
        self.assertTrue(capture._system_stop_event.is_set())
        capture.close()
        system.close.assert_called_once()
        driver.terminate.assert_called_once()

    def test_driver_does_not_retry_a_failed_native_close(self):
        capture = AudioCapture()
        driver = Mock()
        system = Mock()
        system.close.side_effect = RuntimeError("native close")
        driver.terminate.side_effect = system.close
        capture.system_stream, capture.system_pa = system, driver
        with self.assertRaisesRegex(RuntimeError, "native close"):
            capture.close()
        capture.close()
        system.close.assert_called_once()
        driver.terminate.assert_called_once()

    def test_speech_close_waits_for_playback_owner_and_drops_queue(self):
        entered, released = threading.Event(), threading.Event()

        def play(_blocks, _rate, _channels, _profile, token):
            entered.set()
            if token.event.wait(2):
                released.set()
            token.check()

        data = io.BytesIO()
        with wave.open(data, "wb") as track:
            track.setparams((1, 2, 16000, 0, "NONE", ""))
            track.writeframes(bytes(320))
        service = SpeechService(Mock(), Mock(), play=play)
        profile = SpeechProfile("test")
        service.preview(data.getvalue(), profile)
        self.assertTrue(entered.wait(2))
        service.preview(data.getvalue(), profile)
        self.assertTrue(service.close())
        self.assertTrue(released.is_set())
        self.assertTrue(service.close())
        self.assertEqual(service.telemetry()["queued"], 0)
