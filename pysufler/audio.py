"""MIC/WASAPI ownership, buffers and shutdown ordering, independent of Qt."""

import threading
import time
from math import gcd

import numpy as np
import sounddevice as sd
from scipy.signal import correlate, correlation_lags

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    pyaudio = None

from meeting_helper import get_system_audio_device, mix_audio_tracks, resample_audio

SAMPLE_RATE = 16000
CHANNELS = 1


def speech_tracks(frames, system_frames, spans=None):
    """Keep the original capture source and skip empty or silent tracks."""
    mic = np.concatenate(frames, axis=0) if frames else None
    system = np.concatenate(system_frames, axis=0) if system_frames else None
    if mic is not None and system is not None and spans and all(k in spans for k in ("mic", "sys")):
        mic = _subtract_spill(mic, system, spans["mic"], spans["sys"])
    for source, samples in (("mic", mic), ("sys", system)):
        if samples is not None and _has_speech_signal(samples):
            yield source, samples


def _playback_projection(signal, reference):
    """Approximate the short resampling filter of the Windows output path."""
    # Fit only the known player signal. Solving a small regularized least-squares
    # problem also compensates for a fractional sample of output device latency.
    radius = 8
    y = reference.reshape(-1)
    window = np.lib.stride_tricks.sliding_window_view(np.pad(y, radius), 2 * radius + 1)
    # Bound the fit for long answers. Leave unmatched speech outside the projection.
    stride = max(1, len(y) // 32000)
    x = window[::stride].astype(np.float64)
    target = signal.reshape(-1)[::stride].astype(np.float64)
    gram = x.T @ x
    gram.flat[::len(gram)+1] += max(1., float(np.trace(gram)) * 1e-6)
    coeff = np.linalg.solve(gram, x.T @ target)
    return np.convolve(y, coeff[::-1].astype(np.float32), "same").reshape(signal.shape)


def _subtract_spill(mic, system, mic_span, sys_span, *, min_similarity=.68, playback=False):
    """Subtract coherent SYS spill from MIC. Leave unrelated speech in the residual."""
    start = max(mic_span[0], sys_span[0])
    length = int((min(mic_span[1], sys_span[1]) - start) * SAMPLE_RATE)
    if length < SAMPLE_RATE:
        return mic
    a = round((start - mic_span[0]) * SAMPLE_RATE)
    b = round((start - sys_span[0]) * SAMPLE_RATE)
    count = min(length, len(mic) - a, len(system) - b, SAMPLE_RATE * 6)
    x = mic[a:a + count].reshape(-1).astype(np.float32)
    y = system[b:b + count].reshape(-1).astype(np.float32)
    if not np.any(x) or not np.any(y):
        return mic
    x -= x.mean()
    y -= y.mean()
    lags = correlation_lags(len(x), len(y))
    nearby = np.abs(lags) <= SAMPLE_RATE * .40
    correlation = correlate(x, y, method="fft")
    lag = int(lags[nearby][np.argmax(np.abs(correlation[nearby]))]) + a - b
    left = max(0, lag)
    right = min(len(mic), len(system) + lag)
    if right - left < SAMPLE_RATE // 2:
        return mic
    signal = mic[left:right].astype(np.float32)
    reference = system[left - lag:right - lag].astype(np.float32)
    dot = float(np.sum(signal * reference))
    ref_power = float(np.sum(reference * reference))
    mic_power = float(np.sum(signal * signal))
    if not ref_power or not mic_power or abs(dot) < min_similarity * np.sqrt(ref_power * mic_power):
        return mic
    cleaned = mic.copy()
    residual = signal - (dot / ref_power) * reference
    if playback and abs(dot) >= .9 * np.sqrt(ref_power * mic_power):
        filtered = signal - _playback_projection(signal, reference)
        if np.sum(filtered * filtered) < np.sum(residual * residual):
            residual = filtered
    cleaned[left:right] = np.clip(residual, -32768, 32767).astype(np.int16)
    return cleaned


def _has_speech_signal(samples):
    """Reject brief clicks and very low background noise before asking Whisper."""
    data = samples.reshape(-1).astype(np.float32)
    if not len(data) or np.max(np.abs(data)) <= 120:
        return False
    width = SAMPLE_RATE // 50
    blocks = len(data) // width
    if blocks < 5:
        return True
    windows = data[:blocks * width].reshape(-1, width)
    rms = np.sqrt(np.mean(windows * windows, axis=1))
    return np.count_nonzero(rms >= 65) >= 5


class _AudioBuffer:
    """Fixed-capacity PCM in RAM. Audio is never written to disk."""

    def __init__(self, max_seconds):
        self.data = np.empty((int(max_seconds * SAMPLE_RATE), 1), dtype=np.int16)
        self.samples = self.cursor = 0
        self.origin = None

    def append(self, chunk, *, end_time=None):
        if chunk.size:
            if self.origin is None:
                self.origin = (time.monotonic() if end_time is None else end_time) - len(chunk) / SAMPLE_RATE
            elif end_time is not None:
                # WASAPI loopback need not emit frames during device silence.
                # Restore a discontinuity without treating callback jitter as silence.
                gap = round((end_time - self.origin) * SAMPLE_RATE) - self.samples - len(chunk)
                if gap > SAMPLE_RATE // 3:
                    count = min(gap, len(self.data) - self.samples)
                    self.data[self.samples:self.samples + count].fill(0)
                    self.samples += count
            mono = np.asarray(chunk, dtype=np.int16).reshape(len(chunk), -1)
            if mono.shape[1] > 1:
                mono = mono.astype(np.int32).mean(axis=1).astype(np.int16)
            count = min(len(chunk), len(self.data) - self.samples)
            self.data[self.samples:self.samples + count] = mono[:count].reshape(-1, 1)
            self.samples += count
        return self.samples >= len(self.data)

    def read(self, start, count):
        return self.data[start:min(start + count, self.samples)].copy()

    def span(self, start, end):
        return (self.origin + start / SAMPLE_RATE, self.origin + end / SAMPLE_RATE)

    def close(self):
        self.data = np.empty((0, 1), dtype=np.int16)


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
        self._mic_buffer = self._sys_buffer = None
        self.on_limit = lambda: None
        self._limit_event = threading.Event()
        self._limit_lock = threading.Lock()
        self.live_spans = {}

    @property
    def max_seconds(self):
        return max(10, min(3600, self.settings.get("stt_buffer_seconds", 120)))

    @property
    def limit_reached(self):
        return self._limit_event.is_set()

    def _buffer_full(self):
        with self._limit_lock:
            if self._limit_event.is_set():
                return
            self._limit_event.set()
            self.stop_event.set()
        self.on_status("Достигнут лимит записи; захват остановлен. Продолжение не записано.")
        self.on_limit()

    def start(self, settings, stop_event):
        self.close()
        self.discard_audio()
        self.settings = dict(settings)
        self._limit_event.clear()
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
        if self.limit_reached:
            return
        if indata.size and np.max(np.abs(indata.astype(np.int32))) > 120:
            self.mic_signal_at = time.monotonic()
        if status:
            self.on_status("Предупреждение аудиопотока")
        self._update_audio_level(indata)
        with self.frames_lock:
            if self._mic_buffer is None:
                self._mic_buffer = _AudioBuffer(self.max_seconds)
            full = self._mic_buffer.append(indata)
        if full:
            self._buffer_full()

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
        divisor = source_rate // gcd(source_rate, SAMPLE_RATE)
        pending = np.empty((0, channels), dtype=np.int16)
        while not stop_event.is_set():
            try:
                available = stream.get_read_available()
                if available <= 0:
                    stop_event.wait(0.01)
                    continue
                frames = min(1024, available)
                data = stream.read(frames, exception_on_overflow=False)
                received = time.monotonic() - (available - frames) / source_rate
                chunk = np.frombuffer(data, dtype=np.int16).reshape(-1, channels)
                if len(pending):
                    chunk = np.concatenate((pending, chunk), axis=0)
                count = len(chunk) // divisor * divisor
                pending = chunk[count:].copy()
                if not count:
                    continue
                chunk = chunk[:count]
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
                    if self._sys_buffer is None:
                        self._sys_buffer = _AudioBuffer(self.max_seconds)
                    full = self._sys_buffer.append(chunk, end_time=received - len(pending) / source_rate)
                if full:
                    self._buffer_full()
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
        """Legacy contract; live reads at most chunk_seconds from bounded RAM."""
        count = int(SAMPLE_RATE * max(1, min(120, self.settings.get("chunk_seconds", 8), self.settings.get("stt_buffer_seconds", 120))))
        spans = {}
        def take(buffer, source):
            if buffer is None:
                return []
            if not final and buffer.cursor >= buffer.samples:
                return []
            start = 0 if final else max(0, buffer.cursor - min(SAMPLE_RATE // 2, count // 4))
            data = buffer.read(start, buffer.samples if final else count)
            buffer.cursor = start + len(data)
            if len(data):
                spans[source] = buffer.span(start, buffer.cursor)
            if final:
                buffer.close()
            return [data] if len(data) else []
        with self.frames_lock:
            mic = take(self._mic_buffer, "mic")
            self.frames = []
            if final:
                self.full_frames = []
                self._mic_buffer = None
        with self.system_frames_lock:
            system = take(self._sys_buffer, "sys")
            self.system_frames = []
            if final:
                self.full_system_frames = []
                self._sys_buffer = None
        self.live_spans = spans
        return mic, system

    def final_chunks(self, settings):
        """Detach stopped capture now; iterator owns RAM until closed by caller.

        Final inference reads *all* segments, independent of the live cursor.
        Chunks overlap by up to 0.5 seconds to keep words at boundaries.
        """
        with self.frames_lock, self.system_frames_lock:
            mic, system = self._mic_buffer, self._sys_buffer
            self._mic_buffer = self._sys_buffer = None
        return _FinalChunks(mic, system, settings)

    def discard_audio(self):
        with self.frames_lock, self.system_frames_lock:
            for buffer in (self._mic_buffer, self._sys_buffer):
                if buffer is not None:
                    buffer.close()
            self._mic_buffer = self._sys_buffer = None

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


class _FinalChunks:
    def __init__(self, mic, system, settings):
        self.mic, self.system, self.settings = mic, system, dict(settings)
        self.count = int(SAMPLE_RATE * max(1, min(120, settings.get("chunk_seconds", 8), settings.get("stt_buffer_seconds", 120))))
        self.overlap = min(SAMPLE_RATE // 2, self.count // 4)
        self.offset = 0
        self.spans = {}
        self.length = max((buffer.samples for buffer in (mic, system) if buffer is not None), default=0)

    def __iter__(self):
        return self

    def __next__(self):
        if self.offset >= self.length:
            self.close()
            raise StopIteration
        tracks = [[buffer.read(self.offset, self.count)] if buffer is not None else []
                  for buffer in (self.mic, self.system)]
        self.spans = {source: buffer.span(self.offset, min(self.offset + self.count, buffer.samples))
                      for source, buffer in (("mic", self.mic), ("sys", self.system))
                      if buffer is not None and buffer.samples > self.offset}
        end = self.offset + self.count
        self.offset = self.length if end >= self.length else end - self.overlap
        if self.settings.get("_meeting_split_sources"):
            return dict(speech_tracks(*tracks, spans=self.spans))
        return AudioCapture.mix_frames(self.settings, *tracks)

    def close(self):
        for buffer in (self.mic, self.system):
            if buffer is not None:
                buffer.close()
        self.mic = self.system = None

    def __del__(self):
        self.close()
