"""Short, bounded microphone recordings for a local voice profile."""

import io
import threading
import time
import wave

import numpy as np

RATE = 16000
MAX_SECONDS = 30


def assess_voice(rate, samples):
    duration = len(samples) / rate
    if not 3 <= duration <= MAX_SECONDS:
        raise ValueError("Нужен образец продолжительностью 3–30 секунд.")
    clipping = np.mean(np.abs(samples.astype(np.int32)) >= 32750)
    if clipping >= .008:
        raise ValueError("Сигнал перегружен. Уменьшите усиление микрофона и повторите запись.")
    mono = samples.astype(np.float32).reshape(len(samples), -1).mean(axis=1)
    width = max(1, rate // 50)
    frames = mono[:len(mono) // width * width].reshape(-1, width)
    centered = frames - frames.mean(axis=1, keepdims=True)
    rms = np.sqrt(np.mean(centered * centered, axis=1))
    if float(np.percentile(rms, 90)) < 45:
        raise ValueError("В записи тишина или слишком слабый сигнал.")
    # Speech normally rises above the background in multiple 20 ms frames.
    # The estimate stays local and does not send samples to STT.
    floor = float(np.percentile(rms, 20))
    if np.count_nonzero(rms >= max(65, floor * 1.65)) < 30:
        raise ValueError("Не обнаружено достаточно речи. Сделайте паузу и произнесите всю фразу.")
    return round(duration, 2)


class SampleRecorder:
    def __init__(self):
        self.stream = None
        self._lock = threading.Lock()
        self._buffer = np.empty((RATE * MAX_SECONDS, 1), dtype=np.int16)
        self._size = 0
        self._started = None

    @property
    def active(self):
        return self.stream is not None

    def seconds(self):
        return min(MAX_SECONDS, int(time.monotonic() - self._started)) if self.active else 0

    def peak(self):
        """Only send a normalized meter value to the renderer."""
        with self._lock:
            recent = self._buffer[max(0, self._size - RATE // 6):self._size]
            return round(float(np.max(np.abs(recent.astype(np.int32)))) / 32768, 3) if len(recent) else 0

    def start(self, device=None):
        if self.active:
            raise ValueError("Запись образца уже идёт.")
        import sounddevice as sd
        self._size = 0
        try:
            self.stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16",
                                         device=device, callback=self._receive)
            self._started = time.monotonic()
            self.stream.start()
        except Exception:
            self.cancel()
            raise ValueError("Не удалось открыть выбранный микрофон.") from None

    def _receive(self, data, frames, time_info, status):
        with self._lock:
            count = min(frames, len(self._buffer) - self._size)
            self._buffer[self._size:self._size + count] = data[:count]
            self._size += count

    def _close(self):
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.abort()
            finally:
                stream.close()

    def finish(self, *, guided=False):
        if not self.active:
            raise ValueError("Запись образца ещё не началась.")
        try:
            self._close()
            with self._lock:
                samples = self._buffer[:min(self._size, 10 * RATE) if guided else self._size].copy()
            if guided and len(samples) < RATE * 6:
                raise ValueError("Слишком коротко. Запишите от 6 до 10 секунд речи.")
            assess_voice(RATE, samples)
            audio = io.BytesIO()
            with wave.open(audio, "wb") as file:
                file.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
                file.writeframes(samples.tobytes())
            return audio.getvalue()
        finally:
            self._discard()

    def _discard(self):
        with self._lock:
            self._buffer[:self._size].fill(0)
            self._size = 0

    def cancel(self):
        try:
            self._close()
        except Exception:
            pass
        finally:
            self._discard()
