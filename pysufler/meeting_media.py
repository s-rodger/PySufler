"""Local-only audio conversions via the Qt Multimedia codecs in the desktop app."""
from contextlib import contextmanager, ExitStack
from pathlib import Path
import tempfile
import time
import wave

import numpy as np
from math import gcd
from PySide6.QtCore import QFile, QIODevice, QEventLoop, QTimer, QUrl
from PySide6.QtMultimedia import (QAudioBuffer, QAudioBufferInput, QAudioDecoder, QAudioFormat,
                                  QMediaCaptureSession, QMediaFormat, QMediaRecorder)

from .meeting_store import RATE

FORMATS = {"flac": ("FLAC", "FLAC"), "mp4": ("MPEG4", "AAC"),
           "m4a": ("Mpeg4Audio", "AAC"), "mp3": ("MP3", "MP3")}


def _format(ext):
    container, codec = FORMATS[ext]
    fmt = QMediaFormat(getattr(QMediaFormat.FileFormat, container))
    fmt.setAudioCodec(getattr(QMediaFormat.AudioCodec, codec))
    return fmt


def encodable(ext):
    return ext in FORMATS and _format(ext).isSupported(QMediaFormat.ConversionMode.Encode)


def _pcm():
    fmt = QAudioFormat()
    fmt.setSampleRate(RATE)
    fmt.setChannelCount(1)
    fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    return fmt


class _Conversion:
    """Run on a worker with its own local Qt event loop and bounded inactivity."""
    def __init__(self, token):
        self.loop = QEventLoop()
        self.timer = QTimer(self.loop)
        self.token = token
        self.last = time.monotonic()
        self.finished = False
        self.error = ""

    def fail(self, *_):
        self.error = "Не удалось обработать аудио. Проверьте формат, кодек и место на диске."
        self.stop()

    def stop(self):
        self.finished = True
        self.loop.quit()

    def pulse(self):
        if self.token.event.is_set():
            self.stop()
        elif time.monotonic() - self.last > 25:
            self.fail()

    def wait(self):
        self.timer.timeout.connect(self.pulse)
        self.timer.start(120)
        if not self.finished:
            self.loop.exec()
        self.timer.stop()
        self.timer.timeout.disconnect(self.pulse)
        self.token.check()
        if self.error or not self.finished:
            raise RuntimeError(self.error or "Преобразование прервано.")


def check_local_audio(path):
    if not path.is_file() or path.is_symlink() or str(path).startswith(("\\\\", "//")):
        raise RuntimeError("Выберите локальный аудиофайл.")
    with path.open("rb") as f:
        header = f.read(16)
    ext = path.suffix.casefold()
    # Do not let an extension masquerade as a playlist or a network source.
    if not ((ext == ".wav" and header[:4] in (b"RIFF", b"RF64") and header[8:12] == b"WAVE")
            or (ext == ".flac" and header.startswith(b"fLaC"))
            or (ext == ".mp3" and (header.startswith(b"ID3") or
                                  (len(header) > 2 and header[0] == 255 and header[1] & 224 == 224)))
            or (ext in (".m4a", ".mp4") and header[4:8] in (b"ftyp", b"moov", b"mdat", b"free"))):
        raise RuntimeError("Нужен файл WAV, MP3, FLAC, M4A или MP4 со звуком.")


def decode(source, dest, token):
    """Normalise one local track, never expose a file URL to WebEngine."""
    from scipy.signal import resample_poly
    check_local_audio(source)
    token.check()
    operation = _Conversion(token)
    device = QFile(str(source), operation.loop)
    if not device.open(QIODevice.OpenModeFlag.ReadOnly):
        raise RuntimeError("Не удалось открыть аудиофайл.")
    decoder = QAudioDecoder(operation.loop)
    decoder.setSourceDevice(device)
    # Decode at the native rate. A short MP3 priming frame (e.g. 47 samples
    # at 44.1 kHz) stalls Qt's resampler before the first 16 kHz packet.
    formats = {QAudioFormat.SampleFormat.Float: ("<f4", 32768, 0),
               QAudioFormat.SampleFormat.Int16: ("<i2", 1, 0),
               QAudioFormat.SampleFormat.Int32: ("<i4", 1 / 65536, 0),
               QAudioFormat.SampleFormat.UInt8: ("u1", 256, 128)}
    with wave.open(str(dest), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", ""))
        pending, count, rate = [], 0, 0

        def flush(final=False):
            nonlocal pending, count
            if not count:
                return
            raw = np.concatenate(pending)
            samples = len(raw) if final else len(raw) // rate * rate
            pcm = raw[:samples]
            if rate != RATE:
                k = gcd(rate, RATE)
                pcm = resample_poly(pcm, RATE // k, rate // k)
            if (out.getnframes() + len(pcm)) * 2 > 2**32 - 44:
                raise RuntimeError("Дорожка слишком велика для WAV.")
            out.writeframesraw(np.rint(pcm).clip(-32768, 32767).astype("<i2").tobytes())
            pending = [raw[samples:].copy()]
            count = len(raw) - samples

        def read():
            nonlocal count, rate
            try:
                block = decoder.read()
                if not block.isValid() or not block.byteCount():
                    return
                fmt = block.format()
                if rate and fmt.sampleRate() != rate:
                    operation.fail()
                    return
                rate = fmt.sampleRate()
                dtype, scale, zero = formats[fmt.sampleFormat()]
                data = np.frombuffer(block.constData()[:block.byteCount()], dtype=dtype)
                mono = data.reshape(-1, fmt.channelCount()).mean(axis=1, dtype=np.float64)
                pending.append((mono - zero) * scale)
                count += len(mono)
                if count >= rate:
                    flush()
                operation.last = time.monotonic()
                if token.event.is_set():
                    operation.stop()
            except Exception:
                operation.fail()
        decoder.bufferReady.connect(read)
        decoder.finished.connect(operation.stop)
        decoder.error.connect(operation.fail)
        try:
            decoder.start()
            operation.wait()
            flush(True)
            if not out.getnframes():
                raise RuntimeError("В файле нет доступной аудиодорожки.")
            return out.getnframes() / RATE
        finally:
            decoder.stop()
            decoder.bufferReady.disconnect(read)
            decoder.error.disconnect(operation.fail)
            decoder.finished.disconnect(operation.stop)
            device.close()


def encode(source, dest, token):
    """Push PCM into the encoder using its own backpressure, no playback."""
    token.check()
    ext = dest.suffix.lower().lstrip(".")
    if not encodable(ext):
        raise RuntimeError("В этой сборке Qt нет подходящего кодека.")
    job = _Conversion(token)
    session = QMediaCaptureSession(job.loop)
    recorder = QMediaRecorder(job.loop)
    fmt = _pcm()
    feed = QAudioBufferInput(fmt, job.loop)
    session.setRecorder(recorder)
    session.setAudioBufferInput(feed)
    recorder.setMediaFormat(_format(ext))
    recorder.setOutputLocation(QUrl.fromLocalFile(str(dest.resolve())))
    # The Windows AAC encoder negotiates HE-AAC for low sample rates.
    recorder.setAudioSampleRate(RATE if ext == "flac" else 48000)
    recorder.setAudioChannelCount(1 if ext == "flac" else 2)
    if ext != "flac":
        recorder.setEncodingMode(QMediaRecorder.EncodingMode.ConstantBitRateEncoding)
        recorder.setAudioBitRate(128000)
    recorder.setAutoStop(True)
    with wave.open(str(source), "rb") as audio:
        if audio.getframerate() != RATE or audio.getnchannels() != 1 or audio.getsampwidth() != 2:
            raise ValueError("Expected normalized audio")
        pending = None
        ended = False
        def supply():
            nonlocal pending, ended
            if ended or token.event.is_set():
                return
            try:
                if pending is None:
                    stamp = audio.tell() * 1_000_000 // RATE
                    raw = audio.readframes(4096)
                    pending = QAudioBuffer(raw, fmt, stamp) if raw else QAudioBuffer()
                if feed.sendAudioBuffer(pending):
                    ended = not pending.isValid()
                    pending = None
                    job.last = time.monotonic()
            except Exception:
                job.fail()
        def state(value):
            if value == QMediaRecorder.RecorderState.StoppedState:
                job.stop()
        recorder.recorderStateChanged.connect(state)
        recorder.errorOccurred.connect(job.fail)
        feed.readyToSendAudioBuffer.connect(supply)
        try:
            recorder.record()
            job.wait()
            if not ended or not dest.is_file() or dest.stat().st_size < 24:
                raise RuntimeError("Не удалось завершить аудиофайл.")
        finally:
            feed.readyToSendAudioBuffer.disconnect(supply)
            recorder.stop()
            recorder.recorderStateChanged.disconnect(state)
            recorder.errorOccurred.disconnect(job.fail)
            session.setAudioBufferInput(None)
            session.setRecorder(None)


@contextmanager
def playable(library, meta, selection, token):
    """Stream without loading a meeting into memory. Clean up job-local PCM."""
    keys = list(meta["tracks"]) if selection == "mix" else [selection]
    with tempfile.TemporaryDirectory(dir=library.path(meta["id"]), prefix=".preview-") as work:
        paths = []
        for source in keys:
            path = library.track(meta, source)
            if path.suffix == ".flac":
                pcm = Path(work) / (source + ".wav")
                decode(path, pcm, token)
                path = pcm
            paths.append(path)
        if len(paths) == 1:
            yield paths[0]
            return
        dest = Path(work) / "mix.wav"
        with ExitStack() as stack:
            tracks = [stack.enter_context(wave.open(str(path), "rb")) for path in paths]
            output = stack.enter_context(wave.open(str(dest), "wb"))
            output.setparams((1, 2, RATE, 0, "NONE", ""))
            while True:
                token.check()
                blocks = [np.frombuffer(track.readframes(RATE), "<i2") for track in tracks]
                size = max(map(len, blocks))
                if not size:
                    break
                values = np.zeros(size, np.int32)
                for block in blocks:
                    values[:len(block)] += block
                output.writeframesraw(values.clip(-32768, 32767).astype("<i2").tobytes())
        yield dest


def compress(library, meta, token):
    """Only retire staging WAVs after bit-for-bit verification of all FLACs."""
    import os
    from .meeting_store import lock_record
    folder = library.path(meta["id"])
    tracks = {}
    originals = []
    with lock_record(folder), tempfile.TemporaryDirectory(dir=folder) as temp:
        for source in meta["tracks"]:
            wav = library.track(meta, source)
            compact = Path(temp) / (source + ".flac")
            encode(wav, compact, token)
            verified = Path(temp) / "check.wav"
            decode(compact, verified, token)
            with wave.open(str(verified)) as a, wave.open(str(wav)) as b:
                while True:
                    token.check()
                    block = a.readframes(65536)
                    if block != b.readframes(65536):
                        raise RuntimeError("Проверка FLAC не пройдена. Исходный WAV сохранён.")
                    if not block:
                        break
            originals.append(wav)
            tracks[source] = compact.name
        token.check()
        for name in tracks.values():
            os.replace(Path(temp) / name, folder / name)
        saved = dict(meta, tracks=tracks, format="flac")
        library.save(saved)
        for staging in originals:
            staging.unlink()
        return saved
