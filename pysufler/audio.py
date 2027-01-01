"""MIC/WASAPI ownership, buffers and shutdown ordering, independent of Qt."""

import tempfile
import threading
import time
import wave
from pathlib import Path
from dataclasses import dataclass
from math import gcd

import numpy as np
import sounddevice as sd

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    pyaudio = None

from meeting_helper import get_system_audio_device, mix_audio_tracks, resample_audio
from . import application_audio

SAMPLE_RATE = 16000
CHANNELS = 1


def speech_tracks(frames, system_frames, spans=None, *, earlier_system=None):
    """Keep the original capture source and skip empty or silent tracks."""
    mic = np.concatenate(frames, axis=0) if frames else None
    system = np.concatenate(system_frames, axis=0) if system_frames else None
    if mic is not None and system is not None and spans and all(k in spans for k in ("mic", "sys")):
        ref, timing = system, spans["sys"]
        if earlier_system is not None and len(earlier_system):
            ref = np.concatenate((earlier_system, system))
            timing = (timing[0] - len(earlier_system) / SAMPLE_RATE, timing[1])
        mic = _subtract_spill(mic, ref, spans["mic"], timing)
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


def _refine_echo(signal, direct):
    """Track a changing loudspeaker gain and one room reflection, only when coherent."""
    from scipy.signal import correlate
    residual = signal - direct
    power = np.sum(residual * residual)
    if not power:
        return residual
    # Estimate gain on short speech blocks. Never gate or mute the microphone.
    block = SAMPLE_RATE // 5
    n = len(direct) // block * block
    if n >= 3 * block:
        blocks = direct[:n].reshape(-1, block)
        energy = np.sum(blocks * blocks, axis=1)
        active = energy > max(1., .003 * energy.max())
        if active.sum() >= 3:
            gain = np.sum(blocks * signal[:n].reshape(-1, block), axis=1)[active] / energy[active]
            centers = np.flatnonzero(active) * block + block // 2
            scale = np.interp(np.arange(len(signal)), centers, gain.clip(.5, 1.5))
            adjusted = direct * scale.astype(np.float32)[:, None]
            candidate = signal - adjusted
            if np.sum(candidate * candidate) < .92 * power:
                residual, direct = candidate, adjusted
                power = np.sum(residual * residual)
    if power < len(signal) * 16:
        return residual
    # A short, distinct delayed copy may survive the direct-path filter.
    limit = min(len(signal) // 3, SAMPLE_RATE // 8)
    correlation = correlate(residual[:, 0], direct[:, 0], method="fft")
    delayed = correlation[len(signal) - 1 + 16:len(signal) - 1 + limit]
    if len(delayed):
        lag = int(np.argmax(np.abs(delayed))) + 16
        ref = direct[:-lag]
        dot = float(np.sum(ref * residual[lag:]))
        energy = float(np.sum(ref * ref))
        if energy and .45 * np.sqrt(power * energy) < abs(dot) < .5 * energy:
            residual[lag:] -= (dot / energy) * ref
    return residual


def _room_residual(signal, reference):
    """Estimate a short room response on alternate blocks and verify it on held-out audio."""
    from scipy.signal import fftconvolve
    width = 4096
    blocks = min(len(signal) // width, 48)
    if blocks < 4:
        return None
    n = blocks * width
    taper = np.hanning(width).astype(np.float32)
    def spectrum(track):
        return np.fft.rfft(track[:n].reshape(blocks, width) * taper)

    x, y = spectrum(signal), spectrum(reference)
    # Estimate only the repeatable part of the transfer function. Independent
    # speech in the other blocks must not benefit from fitting its own samples.
    before, after = 320, 960
    predictions = []
    for parity in (0, 1):
        ref = y[parity::2]
        power = np.sum(abs(ref)**2, axis=0)
        cross = np.sum(x[parity::2] * ref.conj(), axis=0)
        response = np.fft.irfft(cross / (power + max(1., power.mean() * .02)))
        kernel = np.concatenate((response[-before:], response[:after])).astype(np.float32)
        estimate = fftconvolve(reference[:, 0], kernel)[before:before+len(signal)]
        held = slice(1-parity, None, 2)
        target = signal[:n].reshape(blocks, width)[held]
        predicted = estimate[:n].reshape(blocks, width)[held]
        if np.sum((target - predicted)**2) >= .9 * np.sum(target**2):
            return None
        predictions.append(estimate)
    return signal - ((predictions[0] + predictions[1]) * .5)[:, None]


def _subtract_spill(mic, system, mic_span, sys_span, *, min_similarity=.68, playback=False):
    """Subtract coherent SYS spill from MIC. Leave unrelated speech in the residual."""
    from scipy.signal import correlate, correlation_lags
    # A known playback packet may last less than the output latency and
    # arrive entirely after its reference. Search around its scheduled time.
    slack = .4 if playback else 0.
    start = max(mic_span[0], sys_span[0] - slack)
    end = min(mic_span[1], sys_span[1] + slack)
    minimum = SAMPLE_RATE // 20 if playback else SAMPLE_RATE // 4
    if end - start < (.05 if playback else 1 / 3):
        return mic
    a = max(0, round((start - mic_span[0]) * SAMPLE_RATE))
    b = max(0, round((start - sys_span[0] - slack) * SAMPLE_RATE))
    stop = min(round((end - mic_span[0]) * SAMPLE_RATE), a + SAMPLE_RATE * 12)
    limit = min(round((end - sys_span[0] + slack) * SAMPLE_RATE), b + SAMPLE_RATE * 12)
    x = mic[a:stop].reshape(-1).astype(np.float32)
    y = system[b:limit].reshape(-1).astype(np.float32)
    if min(len(x), len(y)) < minimum or not np.any(x) or not np.any(y):
        return mic
    x -= x.mean()
    y -= y.mean()
    lags = correlation_lags(len(x), len(y)) + a - b
    nearby = np.abs(lags + round((mic_span[0] - sys_span[0]) * SAMPLE_RATE)) <= SAMPLE_RATE * .40
    if not nearby.any():
        return mic
    correlation = correlate(x, y, method="fft")
    lag = int(lags[nearby][np.argmax(np.abs(correlation[nearby]))])
    left = max(0, lag)
    right = min(len(mic), len(system) + lag)
    if right - left < minimum:
        return mic
    signal = mic[left:right].astype(np.float32)
    reference = system[left - lag:right - lag].astype(np.float32)
    dot = float(np.sum(signal * reference))
    ref_power = float(np.sum(reference * reference))
    mic_power = float(np.sum(signal * signal))
    if not ref_power or not mic_power:
        return mic
    similarity = abs(dot) / np.sqrt(ref_power * mic_power)
    if similarity < .06 or (len(signal) < SAMPLE_RATE // 4 and similarity < .80):
        return mic
    residual = signal - (dot / ref_power) * reference
    if similarity < .85:
        room = _room_residual(signal, reference)
        if room is not None and np.sum(room * room) < np.sum(residual * residual):
            residual = room
        elif similarity < min_similarity:
            return mic
    if similarity >= .85:
        projected = _playback_projection(signal, reference)
        filtered = _refine_echo(signal, projected)
        # A tiny in-sample gain can be accidental correlation with the other speaker.
        if np.sum(filtered * filtered) < (.99 if playback else .93) * np.sum(residual * residual):
            residual = filtered
    # Suppress only near-pure echo frames (residual below -28 dB). Preserve
    # interruptions and gaps where a person is speaking independently.
    block = SAMPLE_RATE // 50
    count = len(signal) // block * block
    out = residual[:count].reshape(-1, block)
    energy = np.sum(signal[:count].reshape(-1, block)**2, axis=1)
    out[np.sum(out**2, axis=1) < .0016 * energy] = 0
    cleaned = mic.copy()
    cleaned[left:right] = np.clip(residual, -32768, 32767).astype(np.int16)
    return cleaned


def _packet_match(samples, packet):
    """Find a coherent playback packet, allowing partial packets at window edges."""
    from scipy.signal import correlate
    x = samples[:, 0].astype(np.float32)
    y = packet[:, 0].astype(np.float32, copy=False)
    n, m = len(x), len(y)
    minimum = SAMPLE_RATE // 125  # 8 ms of a packet clipped by the window
    if m < minimum or n < minimum or not x.any():
        return None
    # Normalize each candidate lag by the energy of the overlapping samples.
    # Raw correlation can align a quiet packet with an unrelated loud syllable.
    lag = np.arange(minimum - m, n - minimum + 1)
    left = lag.clip(min=0)
    right = (lag + m).clip(max=n)
    xx = np.r_[0., np.cumsum(x * x, dtype=np.float64)]
    yy = np.r_[0., np.cumsum(y * y, dtype=np.float64)]
    power_x = xx[right] - xx[left]
    power_y = yy[right - lag] - yy[left - lag]
    dots = correlate(x, y, method="fft")[minimum - 1:n + m - minimum]
    scores = np.abs(dots) / np.sqrt((power_x * power_y).clip(min=1.))
    scores[np.minimum(power_x, power_y) < 40**2 * (right - left)] = 0.
    best = int(scores.argmax())
    lo, hi = left[best], right[best]
    if scores[best] < (.95 if hi - lo < SAMPLE_RATE // 25 else .83):
        return None
    # Only remove the shared component, retaining a person talking over TTS.
    ref = y[lo - lag[best]:hi - lag[best]]
    gain = np.sum(x[lo:hi] * ref) / power_y[best]
    residual = x[lo:hi] - gain * ref
    if abs(gain) > 3 or np.sum(residual**2) > .6 * power_x[best]:
        return None
    return lo, hi, scores[best], residual.clip(-32768, 32767).astype(np.int16)


def _align_playback_packets(samples, span, packets, fallback):
    """Recover from short underruns that shift part of the playback within a run."""
    cleaned = None
    for packet, timing in packets:
        start = max(0, round((timing[0] - span[0] - .4) * SAMPLE_RATE))
        end = min(len(samples), round((timing[1] - span[0] + .4) * SAMPLE_RATE))
        match = _packet_match(samples[start:end], packet)
        if match is None:
            continue
        lo, hi, score, residual = match
        area = slice(start + lo, start + hi)
        if cleaned is None:
            cleaned = samples.copy()
            confidence = np.zeros(len(samples), dtype=np.float32)
        # Compare against the original signal. Subtract at most once per sample.
        better = confidence[area] < score
        cleaned[area, 0][better] = residual[better]
        confidence[area][better] = score
    if cleaned is None:
        return fallback
    if np.sum(cleaned.astype(np.float32)**2) >= np.sum(fallback.astype(np.float32)**2):
        return fallback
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
    """Mono PCM in RAM. A rolling buffer uses absolute, never modulo, time offsets."""

    def __init__(self, max_seconds, *, rolling=False, origin=None):
        self.data = np.empty((int(max_seconds * SAMPLE_RATE), 1), dtype=np.int16)
        self.samples = self.cursor = 0
        self.origin = origin
        self.rolling = rolling
        self.lost_before = self.last_frame = 0

    @property
    def first(self):
        return max(0, self.samples - len(self.data))

    def _write(self, count, data=None):
        capacity = len(self.data)
        if not self.rolling:
            count = min(count, capacity - self.samples)
        if count <= 0 or not capacity:
            return
        end = self.samples + count
        # A long WASAPI pause is represented by zeros, never a gap-sized allocation.
        if self.rolling and end > capacity:
            last = end if data is not None and count > capacity else self.last_frame
            self.lost_before = max(self.lost_before, min(last, end - capacity))
        size = min(count, capacity)
        pos = (end - size) % capacity
        head = min(size, capacity - pos)
        self.data[pos:pos + head] = 0 if data is None else data[count-size:count-size+head]
        if head < size:
            self.data[:size-head] = 0 if data is None else data[count-size+head:count]
        self.samples = end
        if data is not None:
            self.last_frame = end

    def append(self, chunk, *, end_time=None):
        if chunk.size:
            if self.origin is None:
                self.origin = (time.monotonic() if end_time is None else end_time) - len(chunk) / SAMPLE_RATE
            elif end_time is not None:
                # Restore gaps when loopback is idle, ignoring ordinary callback jitter.
                gap = round((end_time - self.origin) * SAMPLE_RATE) - self.samples - len(chunk)
                if gap > (SAMPLE_RATE // 12 if not self.samples else SAMPLE_RATE // 3):
                    self._write(gap)
            mono = np.asarray(chunk, dtype=np.int16).reshape(len(chunk), -1)
            if mono.shape[1] > 1:
                mono = mono.astype(np.int32).mean(axis=1).astype(np.int16)
            self._write(len(chunk), mono.reshape(-1, 1))
        return not self.rolling and self.samples >= len(self.data)

    def read(self, start, count):
        """Copy the part of [start, start+count) that is still retained."""
        end = min(start + count, self.samples)
        start = max(start, self.first)
        if end <= start:
            return np.empty((0, 1), dtype=np.int16)
        pos = start % len(self.data)
        size = end - start
        if pos + size <= len(self.data):
            return self.data[pos:pos + size].copy()
        return np.concatenate((self.data[pos:], self.data[:pos+size-len(self.data)]))

    def span(self, start, end):
        return (self.origin + start / SAMPLE_RATE, self.origin + end / SAMPLE_RATE)

    def close(self):
        self.data = np.empty((0, 1), dtype=np.int16)


@dataclass
class AudioWindow:
    end: int
    complete: bool
    lost: bool
    tracks: dict
    spans: dict
    earlier_system: np.ndarray | None = None
    start: int = 0
    silent: bool = False
    pause: bool = False
    probe: bool = False

    def skip_committed_overlap(self, committed):
        offset = committed - self.start
        if offset <= 0:
            return
        for source, samples in self.tracks.items():
            left, right = self.spans[source]
            skip = min(offset, len(samples))
            self.tracks[source] = samples[skip:]
            self.spans[source] = (left + skip / SAMPLE_RATE, right)
        self.start = committed

    def settle(self, committed):
        """Prefer a shared pause to splitting a sentence at a fixed timer tick."""
        block = SAMPLE_RATE // 50
        committed = max(self.start, committed)
        fresh = self.end - committed
        count = fresh // block
        if count < 25 or self.lost:
            return
        active = np.zeros(count, dtype=bool)
        for audio in self.tracks.values():
            offset = committed - self.start
            samples = audio[offset:offset + count * block]
            n = len(samples) // block
            if n:
                energy = np.mean(samples[:n*block].astype(np.float32).reshape(n, block)**2, axis=1)
                active[:n] |= energy >= 65 ** 2
        if not active.any():
            self.silent = self.complete = self.pause = True
            return
        voiced = np.flatnonzero(active)
        gaps = np.diff(np.append(voiced, count))
        pauses = voiced[gaps >= 16]
        if not pauses.size:
            return
        cut = committed + (int(pauses[-1]) + 16) * block
        for source, samples in self.tracks.items():
            self.tracks[source] = samples[:cut - self.start]
            left = self.spans[source][0]
            self.spans[source] = (left, left + len(self.tracks[source]) / SAMPLE_RATE)
        self.end, self.complete, self.pause = cut, True, True

    def speech(self, settings, remove_playback=None):
        if self.silent:
            return {}
        mic, system = self.tracks.get("mic"), self.tracks.get("sys")
        # The exact player reference must see the original tracks. Fitting
        # the room response first can distort the tail of a short TTS burst.
        if remove_playback is not None:
            mic = remove_playback(mic, self.spans, "mic")
            system = remove_playback(system, self.spans, "sys")
        # Also remove spill in manual mode before mixing the two tracks.
        tracks = dict(speech_tracks([mic] if mic is not None else [],
                                    [system] if system is not None else [], self.spans,
                                    earlier_system=self.earlier_system))
        if settings.get("_meeting_split_sources") or not tracks:
            return tracks
        return {None: mix_audio_tracks(list(tracks.values()))}


def _window(mic, system, settings, committed, shown, *, final=False):
    """Snapshot one overlapping window. Reserve room to catch up after a slow request."""
    buffers = {k: b for k, b in (("mic", mic), ("sys", system)) if b is not None and b.samples > committed}
    if not buffers:
        return None
    capacity = min(len(b.data) for b in buffers.values())
    width = min(capacity // 2, SAMPLE_RATE * max(1, min(120, int(settings.get("chunk_seconds", 8)))))
    overlap = min(SAMPLE_RATE // 2, width // 4)
    step = min(width - overlap, SAMPLE_RATE * max(1, int(settings.get("live_chunk_seconds", 2))))
    available = max(b.samples for b in buffers.values())
    # WASAPI may stop emitting entirely during silence. Commit its last partial word.
    idle = not final and all(time.monotonic() - b.origin - b.samples / SAMPLE_RATE > .45
                             for b in buffers.values())
    if not (idle or final) and len(buffers) == 2:
        available -= SAMPLE_RATE // 12  # allow the other device to catch up
    start = max(0, committed - overlap, min(b.first for b in buffers.values()))
    end = min(start + width, available)
    complete = final or idle or end == start + width
    probe = not complete and end - shown < step
    # Before the regular preview tick, only look for a complete speech pause.
    # Keep the same overlap and the same silence threshold as normal windows.
    if end <= committed or (probe and (not settings.get("_stt_early_pause") or
                                      end - max(committed, shown) < SAMPLE_RATE * 65 // 100)):
        return None
    tracks, spans, earlier = {}, {}, None
    for source, buffer in buffers.items():
        left, right = max(start, buffer.first), min(end, buffer.samples)
        if left < right:
            tracks[source] = buffer.read(left, right - left)
            spans[source] = buffer.span(left, right)
            if source == "sys" and mic is not None and left:
                prefix = min(left, SAMPLE_RATE // 2)
                earlier = buffer.read(left - prefix, prefix)
    return AudioWindow(end, complete, any(b.lost_before > committed for b in buffers.values()),
                       tracks, spans, earlier, start, probe=probe)


class AudioCapture:
    def __init__(self, on_status=lambda text: None):
        self.on_status = on_status
        self.settings = {}
        self.stream = self.system_stream = self.system_pa = None
        self._system_reader_thread = None
        self._system_stop_event = threading.Event()
        self._devices_lock = threading.RLock()
        self.stop_event = threading.Event()
        self.frames_lock = threading.Lock()
        self.system_frames_lock = threading.Lock()
        self.frames, self.system_frames = [], []
        self.full_frames, self.full_system_frames = [], []
        self.running = False
        self.system_audio_active = self.system_audio_seen = False
        self.application_source = None
        self.system_audio_has_signal = self._system_status_reported = False
        self.mic_signal_at = self.sys_signal_at = 0.0
        self.audio_level = 0.0
        self.mic_level = self.sys_level = 0.0
        self._mic_buffer = self._sys_buffer = None
        self.on_limit = lambda: None
        self._limit_event = threading.Event()
        self._limit_lock = threading.Lock()
        self.live_spans = {}
        self.continuous = False
        self._origin = None
        self.tap = None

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

    def _prepare(self, settings, stop_event):
        self.discard_audio()
        self.settings = dict(settings)
        # A final-only profile must never send speech before the user stops.
        self.continuous = settings.get("stt_processing_mode",
                                       "live" if settings.get("live_transcription") else "final") == "live"
        self._limit_event.clear()
        self.stop_event = stop_event
        self.frames, self.system_frames = [], []
        self.full_frames, self.full_system_frames = [], []
        self.mic_signal_at = self.sys_signal_at = 0.0
        self.system_audio_seen = self.system_audio_has_signal = False
        self._system_status_reported = False
        self.audio_level = 0.0
        self.mic_level = self.sys_level = 0.0

    def _open_mic(self):
        self.stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16",
            device=self.settings["input_device"], callback=self.audio_callback,
        )
        self._origin = time.monotonic()
        self.stream.start()

    def start(self, settings, stop_event):
        with self._devices_lock:
            return self._start(settings, stop_event)

    def _start(self, settings, stop_event):
        self.close()
        self._prepare(settings, stop_event)
        system_enabled = settings.get("system_audio_enabled", False)
        mic_enabled = settings.get("mic_enabled", not system_enabled or settings.get("mix_mic_and_system_audio", True))
        if not mic_enabled and not system_enabled:
            raise RuntimeError("Выберите MIC или SYS перед записью")
        try:
            if mic_enabled:
                self._open_mic()
            else:
                self._origin = time.monotonic()
            self.running = True
            if system_enabled:
                try:
                    application = settings.get("_application_audio")
                    if application:
                        self.start_system_audio(application)
                    else:
                        self.start_system_audio()
                        self.system_audio_active = True
                    return "Захватываю звук приложения" if application else "Системный звук: обнаружен"
                except Exception:
                    self._close_system_audio()
                    if settings.get("_application_audio"):
                        raise
                    if not mic_enabled:
                        raise RuntimeError("Звук системы недоступен")
                    return "Звук системы недоступен, слушаю микрофон"
            return "Слушаю..."
        except Exception as exc:
            self.close()
            if settings.get("_application_audio"):
                raise RuntimeError("Не удалось открыть выбранное приложение. Обновите список источников.") from exc
            raise RuntimeError("Не удалось начать запись. Проверьте выбранные аудиоустройства.")

    def audio_callback(self, indata, frames, time_info, status):
        if self.limit_reached:
            return
        if indata.size and np.max(np.abs(indata.astype(np.int32))) > 120:
            self.mic_signal_at = time.monotonic()
        if status:
            self.on_status("Предупреждение аудиопотока")
        self._update_audio_level(indata)
        if self.tap is not None:
            self.tap("mic", indata, time.monotonic())
            return
        self._append_mic(indata)

    def _append_mic(self, indata):
        with self.frames_lock:
            if self._mic_buffer is None:
                self._mic_buffer = self._new_buffer()
            full = self._mic_buffer.append(indata)
        if full:
            self._buffer_full()

    def start_system_audio(self, application=None):
        if application:
            self._start_application_audio(application)
            return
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
        self._system_stop_event = threading.Event()
        self._system_reader_thread = threading.Thread(
            target=self._system_audio_reader,
            args=(channels, source_rate, self.system_stream, self._system_stop_event), daemon=True,
        )
        self._system_reader_thread.start()

    def _start_application_audio(self, application):
        self._system_stop_event = stop = threading.Event()
        opened = threading.Event()
        errors = []

        def deliver(samples, end):
            chunk = np.asarray(resample_audio(samples, application_audio.RATE, SAMPLE_RATE), dtype=np.int16)
            self._deliver_sys(chunk, end)

        def ready():
            self.system_audio_active = True
            opened.set()

        def run():
            try:
                application_audio.capture(application, stop, ready, deliver)
            except Exception as exc:
                errors.append(exc)
                self.system_audio_active = False
                if opened.is_set() and not stop.is_set():
                    self.on_status("Захват приложения завершён. Запись всего системного звука не включалась.")
            finally:
                opened.set()

        self.application_source = application
        self._system_reader_thread = threading.Thread(target=run, daemon=True, name="application-loopback")
        self._system_reader_thread.start()
        if not opened.wait(5) or errors:
            raise RuntimeError("Windows не запустила захват выбранного приложения.") from (errors[0] if errors else None)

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
                self._deliver_sys(chunk, received - len(pending) / source_rate)
            except Exception:
                self.system_audio_active = False
                self.on_status("Звук системы недоступен: ошибка захвата")
                break

    def _deliver_sys(self, chunk, end):
        self.system_audio_seen = True
        peak = int(np.max(np.abs(chunk.astype(np.int32)))) if chunk.size else 0
        if peak > 120:
            self.sys_signal_at = time.monotonic()
            self.system_audio_has_signal = True
            if not self._system_status_reported:
                self._system_status_reported = True
                self.on_status("Звук приложения: есть сигнал" if self.application_source else "Системный звук: запись идёт")
        self._update_audio_level(chunk, "sys")
        if self.tap is not None:
            self.tap("sys", chunk, end)
        else:
            self._append_sys(chunk, end)

    def _append_sys(self, chunk, end):
        with self.system_frames_lock:
            if self._sys_buffer is None:
                self._sys_buffer = self._new_buffer()
            full = self._sys_buffer.append(chunk, end_time=end)
        if full:
            self._buffer_full()

    def _close_system_audio(self):
        with self._devices_lock:
            self._release_system_audio()

    def _release_system_audio(self):
        self._system_stop_event.set()
        self.system_audio_active = False
        reader = self._system_reader_thread
        if reader is not None:
            if reader.ident is not None:
                reader.join(timeout=3)
                if reader.is_alive():
                    raise RuntimeError("системный аудиопоток ещё завершается; повторите остановку")
            self._system_reader_thread = None
        self.application_source = None
        stream, self.system_stream = self.system_stream, None
        driver, self.system_pa = self.system_pa, None
        try:
            if stream is not None:
                stream.stop_stream()
        finally:
            # PyAudio owns its streams and closes them in terminate(). A direct
            # close here would let terminate retry a failed native close.
            if driver is not None:
                driver.terminate()
            elif stream is not None:
                stream.close()

    def close(self):
        with self._devices_lock:
            self.running = False
            self.stop_event.set()
            try:
                self._release_system_audio()
            finally:
                self._close_mic()

    def _close_mic(self):
        with self._devices_lock:
            stream, self.stream = self.stream, None
            if stream is not None:
                try:
                    stream.stop()
                finally:
                    stream.close()

    def _update_audio_level(self, indata, source="mic"):
        samples = indata.astype(np.float32)
        rms = float(np.sqrt(np.mean(samples * samples)) / 32768.0)
        self.audio_level = max(min(1.0, rms * 9.0), self.audio_level * 0.82)
        setattr(self, source + "_level", min(1.0, rms * 9.0))

    def _new_buffer(self):
        return _AudioBuffer(self.max_seconds, rolling=self.continuous,
                            origin=self._origin if self.continuous else None)

    def live_window(self, committed, shown):
        # Hold the capture locks for the PCM copy only. No DSP or network I/O.
        with self.frames_lock, self.system_frames_lock:
            return _window(self._mic_buffer, self._sys_buffer, self.settings, committed, shown)

    def mic_slice(self, cursor, *, capture):
        """Return at most 240 ms of fresh MIC PCM, independently of STT."""
        with self.frames_lock:
            mic = self._mic_buffer
            if mic is None:
                return cursor, None, None
            end = mic.samples
            if not capture or end <= cursor:
                return end, None, None
            start = max(mic.first, cursor, end - SAMPLE_RATE * 24 // 100)
            return end, mic.read(start, end - start), mic.span(start, end)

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
            start = max(start, buffer.first)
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

        Final-only recordings retain all segments. Live sessions use tail_window
        to resume at the last committed sample, with a short overlap for words
        at boundaries. Direct iteration yields only the retained audio.
        """
        with self.frames_lock, self.system_frames_lock:
            mic, system = self._mic_buffer, self._sys_buffer
            self._mic_buffer = self._sys_buffer = None
        return _FinalChunks(mic, system, settings)

    def discard_audio(self):
        with self.frames_lock, self.system_frames_lock:
            self._origin = time.monotonic()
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

    def save_wav(self, folder):
        target = Path(tempfile.mkdtemp(prefix="PySufler-audio-", dir=folder))
        for name, buffer in (("mic", self.mic), ("sys", self.system)):
            if buffer is None or buffer.samples <= buffer.first:
                continue
            with wave.open(str(target / f"{name}.wav"), "wb") as file:
                file.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
                for offset in range(buffer.first, buffer.samples, 30 * SAMPLE_RATE):
                    file.writeframes(buffer.read(offset, 30 * SAMPLE_RATE).astype("<i2", copy=False).tobytes())
        return target

    def rewind(self):
        self.offset = 0
        self.spans = {}

    def tail_window(self, committed):
        return _window(self.mic, self.system, self.settings, committed, committed, final=True)

    def __next__(self):
        retained = {name: buf for name, buf in (("mic", self.mic), ("sys", self.system))
                    if buf is not None and buf.samples > self.offset}
        if not retained:
            self.close()
            raise StopIteration
        self.offset = max(self.offset, min(buf.first for buf in retained.values()))
        end = self.offset + self.count
        self.spans = {}
        tracks = [[], []]
        for i, source in enumerate(("mic", "sys")):
            buf = retained.get(source)
            if buf is not None and buf.first < end:
                tracks[i].append(buf.read(self.offset, self.count))
                self.spans[source] = buf.span(max(self.offset, buf.first), min(end, buf.samples))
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
