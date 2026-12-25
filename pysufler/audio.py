"""MIC/WASAPI ownership, buffers and shutdown ordering, independent of Qt."""

import threading
import time

import numpy as np
import sounddevice as sd

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    pyaudio = None

from meeting_helper import get_system_audio_device, mix_audio_tracks, resample_audio

SAMPLE_RATE = 16000
CHANNELS = 1


class AudioCapture:
    def __init__(self, on_status=lambda text: None):
        self.on_status = on_status
        self.settings = {}
        self.stream = self.system_stream = self.system_pa = None
        self._system_reader_thread = None
        self.stop_event = threading.Event()
        self.frames_lock = threading.Lock()
        self.system_frames_lock = threading.Lock()
        self.frames, self.system_frames = [], []
        self.full_frames, self.full_system_frames = [], []
        self.running = False
        self.system_audio_active = self.system_audio_seen = False
        self.system_audio_has_signal = self._system_status_reported = False
        self.mic_signal_at = self.sys_signal_at = 0.0
        self.audio_level = 0.0
        self.mic_level = self.sys_level = 0.0

    def start(self, settings, stop_event):
        self.close()
        self.settings = dict(settings)
        self.stop_event = stop_event
        self.frames, self.system_frames = [], []
        self.full_frames, self.full_system_frames = [], []
        self.mic_signal_at = self.sys_signal_at = 0.0
        self.system_audio_seen = self.system_audio_has_signal = False
        self._system_status_reported = False
        self.audio_level = 0.0
        self.mic_level = self.sys_level = 0.0
        system_enabled = settings.get("system_audio_enabled", False)
        mic_enabled = settings.get("mic_enabled", not system_enabled or settings.get("mix_mic_and_system_audio", True))
        if not mic_enabled and not system_enabled:
            raise RuntimeError("Выберите MIC или SYS перед записью")
        try:
            if mic_enabled:
                self.stream = sd.InputStream(
                    samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16",
                    device=settings["input_device"], callback=self.audio_callback,
                )
                self.stream.start()
            self.running = True
            if system_enabled:
                try:
                    self.start_system_audio()
                    self.system_audio_active = True
                    return "Системный звук: обнаружен"
                except Exception:
                    self._close_system_audio()
                    if not mic_enabled:
                        raise RuntimeError("Звук системы недоступен")
                    return "Звук системы недоступен, слушаю микрофон"
            return "Слушаю..."
        except Exception:
            self.close()
            raise RuntimeError("Не удалось начать запись. Проверьте выбранные аудиоустройства.")

    def audio_callback(self, indata, frames, time_info, status):
        if indata.size and np.max(np.abs(indata.astype(np.int32))) > 120:
            self.mic_signal_at = time.monotonic()
        if status:
            self.on_status("Предупреждение аудиопотока")
        self._update_audio_level(indata)
        with self.frames_lock:
            self.frames.append(indata.copy())
            self.full_frames.append(indata.copy())

    def start_system_audio(self):
        if pyaudio is None:
            raise RuntimeError("pyaudiowpatch не установлен")
        self.system_pa = pyaudio.PyAudio()
        device_index = get_system_audio_device(self.settings)
        if device_index is None:
            raise RuntimeError("loopback device не найден")
        info = self.system_pa.get_device_info_by_index(device_index)
        if not info.get("isLoopbackDevice"):
            info = self.system_pa.get_wasapi_loopback_analogue_by_index(device_index)
            device_index = int(info["index"])
        channels = max(1, min(2, int(info.get("maxInputChannels", 1))))
        source_rate = int(info.get("defaultSampleRate", SAMPLE_RATE))
        self.system_stream = self.system_pa.open(
            format=pyaudio.paInt16, channels=channels, rate=source_rate,
            input=True, input_device_index=device_index, frames_per_buffer=1024,
        )
        self._system_reader_thread = threading.Thread(
            target=self._system_audio_reader,
            args=(channels, source_rate, self.system_stream, self.stop_event), daemon=True,
        )
        self._system_reader_thread.start()

    def _system_audio_reader(self, channels, source_rate, stream, stop_event):
        while not stop_event.is_set():
            try:
                available = stream.get_read_available()
                if available <= 0:
                    stop_event.wait(0.01)
                    continue
                data = stream.read(min(1024, available), exception_on_overflow=False)
                chunk = np.frombuffer(data, dtype=np.int16).reshape(-1, channels)
                chunk = np.asarray(resample_audio(chunk, source_rate, SAMPLE_RATE), dtype=np.int16)
                self.system_audio_seen = True
                peak = int(np.max(np.abs(chunk))) if chunk.size else 0
                if peak > 120:
                    self.sys_signal_at = time.monotonic()
                    self.system_audio_has_signal = True
                    if not self._system_status_reported:
                        self._system_status_reported = True
                        self.on_status("Системный звук: запись идёт")
                self._update_audio_level(chunk, "sys")
                with self.system_frames_lock:
                    self.system_frames.append(chunk.copy())
                    self.full_system_frames.append(chunk.copy())
            except Exception:
                self.system_audio_active = False
                self.on_status("Звук системы недоступен: ошибка захвата")
                break

    def _close_system_audio(self):
        reader = self._system_reader_thread
        if reader is not None:
            reader.join(timeout=3)
            if reader.is_alive():
                raise RuntimeError("системный аудиопоток ещё завершается; повторите остановку")
            self._system_reader_thread = None
        if self.system_stream is not None:
            self.system_stream.stop_stream()
            self.system_stream.close()
            self.system_stream = None
        if self.system_pa is not None:
            self.system_pa.terminate()
            self.system_pa = None
        self.system_audio_active = False

    def close(self):
        self.running = False
        self.stop_event.set()
        # Never close or terminate PortAudio while its reader is still running.
        self._close_system_audio()
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None

    def _update_audio_level(self, indata, source="mic"):
        samples = indata.astype(np.float32)
        rms = float(np.sqrt(np.mean(samples * samples)) / 32768.0)
        self.audio_level = max(min(1.0, rms * 9.0), self.audio_level * 0.82)
        setattr(self, source + "_level", min(1.0, rms * 9.0))

    def take_frames(self, final=False):
        with self.frames_lock:
            mic = list(self.full_frames if final else self.frames)
            self.frames = []
            if final:
                self.full_frames = []
        with self.system_frames_lock:
            system = list(self.full_system_frames if final else self.system_frames)
            self.system_frames = []
            if final:
                self.full_system_frames = []
        return mic, system

    @staticmethod
    def mix_frames(settings, frames, system_frames):
        tracks = []
        system_enabled = settings.get("system_audio_enabled", False)
        mix_sources = settings.get("mix_mic_and_system_audio", True)
        if frames and settings.get("mic_enabled", not system_enabled or mix_sources):
            tracks.append(np.concatenate(frames, axis=0))
        if system_frames and system_enabled:
            tracks.append(np.concatenate(system_frames, axis=0))
        return mix_audio_tracks(tracks) if tracks else None
