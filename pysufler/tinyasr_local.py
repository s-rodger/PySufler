"""Cancellable local STT transport. The native DLL is loaded only by its worker."""
import atexit
from contextlib import contextmanager
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import wave

import numpy as np

from .app_info import ROOT
from .streaming import CancellationToken
from .tinyasr_worker import MAX_SAMPLES, MODEL_ID, available, read_message, write_message
from .stt_corrections import recognition_hints

LOCAL = "tinyasr_local"
DEFAULT_THREADS = max(1, min(4, os.cpu_count() or 1))


class Worker:
    def __init__(self):
        self.process = None
        self.ready = self.loading = False
        self.model = None

    def close(self):
        process, self.process = self.process, None
        self.ready = self.loading = False
        self.model = None
        if process is not None:
            if process.poll() is None:
                # EOF lets the worker free the model. Bound the wait if the DLL
                # is still decoding, then terminate only this worker process.
                process.stdin.close()
                try:
                    process.wait(timeout=.12)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
            process.stdin.close()
            process.stdout.close()

    def exchange(self, action, token, timeout, *, audio=None, **options):
        token.check()
        if self.process is None or self.process.poll() is not None:
            self.close()
            if action not in {"begin", "verify_model"}:
                raise RuntimeError("Процесс TinyASR завершился. Можно повторить распознавание локально.")
            command = [sys.executable, "--tinyasr-worker"] if getattr(sys, "frozen", False) else [
                sys.executable, "-m", "pysufler.tinyasr_worker"]
            try:
                self.process = subprocess.Popen(
                    command, cwd=Path(sys.executable).parent if getattr(sys, "frozen", False) else ROOT,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as exc:
                raise RuntimeError("Не удалось запустить встроенный TinyASR.") from exc
        process = self.process
        response = queue.Queue(maxsize=1)
        pcm = b"" if audio is None else np.asarray(audio, dtype="<i2").tobytes()
        request = {"action": action, "samples": len(pcm) // 2, **options}

        def transact():
            try:
                write_message(process.stdin, request, pcm)
                response.put(read_message(process.stdout))
            except (OSError, EOFError, ValueError):
                response.put(None)

        if action == "begin":
            self.loading = not self.ready or self.model != options.get("model", MODEL_ID)
        threading.Thread(target=transact, daemon=True, name="tinyasr-io").start()
        deadline = time.monotonic() + timeout
        try:
            while True:
                token.check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("Таймаут встроенного TinyASR.")
                try:
                    result = response.get(timeout=min(.04, remaining))
                    break
                except queue.Empty:
                    continue
            token.check()
            if not isinstance(result, dict):
                raise RuntimeError("Процесс TinyASR завершился. Можно повторить распознавание локально.")
            if "error" in result:
                raise RuntimeError(result["error"])
            if action == "begin":
                self.ready = True
                self.model = options.get("model", MODEL_ID)
            return result.get("result")
        except Exception:
            # Cancellation must not wait on a native call or let a stale reply
            # become the next request's result.
            if process.poll() is None:
                process.kill()
            self.close()
            raise
        finally:
            self.loading = False


def _render(words):
    result = ""
    for word in words:
        value = word["text"]
        result += value if not result or word.get("join") else " " + value
    return result.strip()


def uncommitted_text(words, overlap_samples):
    """Keep distinct repetitions using each word's position in the audio."""
    boundary = overlap_samples / 16000
    return _render(word for word in words if (word["start"] + word["end"]) * .5 >= boundary)


def _payload(words, language):
    segments, run = [], []
    for word in words:
        run.append(word)
        if len(run) >= 30 or word["text"].rstrip().endswith((".", "!", "?", "…")):
            segments.append(run)
            run = []
    if run:
        segments.append(run)
    text = _render(words)
    return json.dumps({"text": text, "language": language, "words": words, "segments": [
        {"text": _render(segment), "start": segment[0]["start"], "end": segment[-1]["end"], "words": segment}
        for segment in segments
    ]}, ensure_ascii=False), text


def _params(settings, live=False):
    hints = recognition_hints(settings.get("stt_corrections", "")) if settings.get("stt_local_context") else ""
    context = " ".join(filter(None, (settings.get("_stt_terms"), hints)))
    return {"language": settings.get("language", "ru"), "threads": settings.get("stt_local_threads", DEFAULT_THREADS),
            "model": settings.get("stt_local_model", MODEL_ID), "context": context, "live": live}


def verify_model(identifier, token):
    worker = Worker()
    try:
        worker.exchange("verify_model", token, 90, model=identifier)
    finally:
        worker.close()


class LocalRecognizer:
    def __init__(self):
        self.worker = Worker()
        self.lock = threading.Lock()
        self.idle = None

    def _expire(self):
        with self.lock:
            if self.idle is threading.current_thread():
                self.worker.close()
                self.idle = None

    def close(self):
        if self.lock.acquire(timeout=.3):
            try:
                if self.idle is not None:
                    self.idle.cancel()
                    self.idle = None
                self.worker.close()
            finally:
                self.lock.release()

    @contextmanager
    def _session(self, settings, token):
        while not self.lock.acquire(timeout=.04):
            token.check()
        try:
            if self.idle is not None:
                self.idle.cancel()
                self.idle = None
            timeout = settings.get("stt_timeout", 120)
            self.worker.exchange("begin", token, timeout, **_params(settings))
            yield lambda action, **data: self.worker.exchange(action, token, timeout, **data)
        except Exception:
            self.worker.close()
            raise
        finally:
            if self.worker.ready:
                self.idle = threading.Timer(45, self._expire)
                self.idle.daemon = True
                self.idle.start()
            self.lock.release()

    def recognize(self, settings, blocks, token=None):
        words = []
        with self._session(settings, token or CancellationToken()) as request:
            for block in blocks:
                for start in range(0, len(block), MAX_SAMPLES):
                    words.extend(request("push", audio=block[start:start + MAX_SAMPLES]))
            words.extend(request("finish"))
        return _payload(words, settings.get("language", "ru"))

    def file(self, settings, path, token):
        try:
            with wave.open(str(path), "rb") as wav:
                if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2):
                    raise RuntimeError("Для TinyASR требуется подготовленный WAV 16 кГц, моно, PCM16.")
                blocks = (np.frombuffer(raw, dtype="<i2") for raw in iter(lambda: wav.readframes(MAX_SAMPLES), b""))
                return self.recognize(settings, blocks, token)
        except (wave.Error, EOFError) as exc:
            raise RuntimeError("Не удалось прочитать WAV для TinyASR.") from exc

    def prepare(self, settings, token):
        """Check model and language without claiming a speech recognition result."""
        with self._session(settings, token) as request:
            request("end")

    def health(self, identifier=MODEL_ID):
        try:
            installed = available(identifier)
        except (OSError, RuntimeError):
            installed = False
        loaded = self.worker.ready and self.worker.model == identifier
        return {"reachable": installed, "loaded": loaded, "ready": loaded,
                "inference_ready": None, "state": "unreachable" if not installed else
                "loading" if self.worker.loading else "health_ok" if loaded else "cold"}


class LiveReader:
    """Keep only the open audio window. Push each extension into the native session."""
    def __init__(self, settings, token):
        self.settings, self.token = settings, token
        self.workers = {}
        self.windows = {}

    def _events(self, source, events):
        start, seen, committed, tail = self.windows[source]
        for event in events:
            kind = event.get("type")
            if kind == "commit":
                committed.extend(event.get("words", ()))
                tail = []
            elif kind == "replace":
                committed = list(event.get("words", ()))
                tail = []
            elif kind == "partial":
                tail = event.get("open", []) + event.get("tail", [])
        self.windows[source] = (start, seen, committed, tail)

    def read(self, source, start, samples, complete, *, overlap=0):
        worker = self.workers.setdefault(source, Worker())
        timeout = self.settings.get("stt_timeout", 120)
        window = self.windows.get(source)
        if window is None or window[0] != start or window[1] > len(samples) or not worker.ready:
            worker.exchange("begin", self.token, timeout, **_params(self.settings, live=True))
            self.windows[source] = (start, 0, [], [])
        seen = self.windows[source][1]
        try:
            for offset in range(seen, len(samples), MAX_SAMPLES):
                block = samples[offset:offset + MAX_SAMPLES]
                self._events(source, worker.exchange("push", self.token, timeout, audio=block))
            if complete:
                self._events(source, worker.exchange("finish", self.token, timeout))
            _, _, committed, tail = self.windows[source]
            if complete:
                self.windows.pop(source)
            else:
                self.windows[source] = (start, len(samples), committed, tail)
            return uncommitted_text(committed if complete else committed + tail, overlap)
        except Exception:
            self.windows.pop(source, None)
            worker.close()
            raise

    def finish_window(self):
        for source in tuple(self.windows):
            self.workers[source].exchange("end", self.token, self.settings.get("stt_timeout", 120))
            self.windows.pop(source, None)

    def close(self):
        for worker in self.workers.values():
            worker.close()


RECOGNIZER = LocalRecognizer()
atexit.register(RECOGNIZER.close)
