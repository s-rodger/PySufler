"""Meeting orchestration. Callbacks carry a generation, never Qt objects."""

import threading

from meeting_helper import ConversationHistory, save_history_entry
from .answers import AnswerService
from .audio import AudioCapture
from .providers import connection_identity
from .transcription import TranscriptionService, merge_transcription_chunks, _clean_live_transcription_text


class SessionController:
    def __init__(self, settings, *, on_status, on_transcript, on_answer,
                 diagnostic=lambda *args, **kwargs: None, audio=None,
                 transcription=None, answers=None):
        self.settings = dict(settings)
        self.on_status, self.on_transcript, self.on_answer = on_status, on_transcript, on_answer
        self.diagnostic = diagnostic
        self.audio = audio or AudioCapture(self._capture_status)
        self.transcription = transcription or TranscriptionService()
        self.answers = answers or AnswerService()
        self.history = ConversationHistory(max_exchanges=5)
        self.generation = 0
        self.stop_event = threading.Event()
        self._live_stop = threading.Event()
        self._lock = threading.RLock()
        self._workers = set()
        self._answer_pending = None
        self._preview = ""
        self._closed = False

    def is_current(self, generation):
        return not self._closed and generation == self.generation

    def _capture_status(self, text):
        self.on_status(self.generation, text)

    def configure(self, settings):
        if self.audio.running:
            raise RuntimeError("Остановите запись перед изменением настроек")
        with self._lock:
            connection_changed = connection_identity(settings) != connection_identity(self.settings)
            if connection_changed:
                self.history.clear()
            self.settings = dict(settings)
            self.generation += 1
            self.answers.reset()
            return connection_changed

    def start_recording(self, settings):
        if self.audio.running:
            raise RuntimeError("Запись уже идёт")
        self.configure(settings)
        self.stop_event = threading.Event()
        self._live_stop = threading.Event()
        self._preview = ""
        status = self.audio.start(self.settings, self.stop_event)
        if self.settings.get("live_transcription", False):
            self._spawn(self._live_worker, self.generation, dict(self.settings), self._live_stop)
        return status

    def stop_recording(self):
        self.stop_event.set()
        self._live_stop.set()
        self.audio.close()
        frames, system_frames = self.audio.take_frames(final=True)
        settings, generation = dict(self.settings), self.generation
        audio = self.audio.mix_frames(settings, frames, system_frames)
        if audio is None:
            self.on_status(generation, "Ничего не распознано")
            return
        self.on_status(generation, "Распознаю...")
        self._spawn(self._final_worker, generation, settings, audio)

    def _spawn(self, target, *args):
        def run():
            try:
                target(*args)
            finally:
                with self._lock:
                    self._workers.discard(threading.current_thread())
        thread = threading.Thread(target=run, daemon=True)
        with self._lock:
            self._workers.add(thread)
        thread.start()

    def _live_worker(self, generation, settings, stop_event):
        while not stop_event.wait(max(1, settings.get("live_chunk_seconds", 2))):
            with self._lock:
                if stop_event.is_set() or not self.is_current(generation):
                    return
                frames, system_frames = self.audio.take_frames()
            audio = self.audio.mix_frames(settings, frames, system_frames)
            if audio is None:
                continue
            self.on_status(generation, "Распознавание в реальном времени...")
            try:
                raw, text = self.transcription.transcribe_with_raw(settings, audio)
            except Exception as exc:
                self._diagnose(settings, "whisper_live_error", error_type=type(exc).__name__)
                if not stop_event.is_set() and self.is_current(generation):
                    self.on_status(generation, "Ошибка распознавания. Проверьте Whisper.")
                continue
            with self._lock:
                if stop_event.is_set() or not self.is_current(generation):
                    return
                cleaned = _clean_live_transcription_text(text)
                merged = merge_transcription_chunks(self._preview, cleaned)
                self._diagnose(settings, "whisper_live_chunk", raw_bytes=len(raw.encode("utf-8")),
                               extracted_chars=len(text), cleaned_chars=len(cleaned), merged_chars=len(merged))
                if merged == self._preview:
                    continue
                self._preview = merged
                self.on_transcript(generation, merged, False)
                self.on_status(generation, "Промежуточный текст")

    def _final_worker(self, generation, settings, audio):
        try:
            text = self.transcription.transcribe(settings, audio)
        except Exception as exc:
            self._diagnose(settings, "whisper_final_error", error_type=type(exc).__name__)
            if self.is_current(generation):
                self.on_status(generation, "Ошибка распознавания. Проверьте Whisper.")
            return
        with self._lock:
            if not self.is_current(generation):
                return
            if not text:
                self.on_status(generation, "Ничего не распознано")
                return
            self._preview = text
            self.on_transcript(generation, text, True)
            saved = self._save(settings, "transcript.txt", text)
            self.on_status(generation, "Финальный текст готов" if saved else
                           "Финальный текст готов; не удалось сохранить историю")

    def request_answer(self, question):
        question = question.strip()
        if not question:
            self.on_status(self.generation, "Ничего не распознано")
            return False
        with self._lock:
            generation = self.generation
            if self._answer_pending == generation:
                return False
            self._answer_pending = generation
            settings, history = dict(self.settings), self.history.get_messages()
        self.on_status(generation, "Запрашиваю ответ...")
        self._spawn(self._answer_worker, generation, settings, question, history)
        return True

    def _answer_worker(self, generation, settings, question, history):
        try:
            answer = self.answers.answer(settings, question, history)
            with self._lock:
                if not self.is_current(generation):
                    return
                self.history.add_exchange(question, answer)
                saved = self._save(settings, "suggestions.txt", answer)
                self.on_answer(generation, answer)
                self.on_status(generation, "Ответ получен" if saved else
                               "Ответ получен; не удалось сохранить историю")
        except Exception as exc:
            if self.is_current(generation):
                # Only provider-generated safe errors are shown to the user.
                text = str(exc) if isinstance(exc, RuntimeError) else "Не удалось получить ответ LLM"
                self.on_status(generation, f"Ошибка: {text}")
        finally:
            with self._lock:
                if self._answer_pending == generation:
                    self._answer_pending = None

    def _save(self, settings, filename, text):
        try:
            save_history_entry(settings, filename, text)
            return True
        except OSError:
            return False

    def _diagnose(self, settings, event, **metrics):
        self.diagnostic(settings.get("diagnostic_mode", False), event, **metrics)

    def clear(self):
        with self._lock:
            self.generation += 1
            self._live_stop.set()
            self._preview = ""
            self.history.clear()
            if self.audio.running and self.settings.get("live_transcription", False):
                self._live_stop = threading.Event()
                self._spawn(self._live_worker, self.generation, dict(self.settings), self._live_stop)

    def close(self):
        with self._lock:
            self._closed = True
            self.generation += 1
            self.stop_event.set()
            self._live_stop.set()
            self.on_status = self.on_transcript = self.on_answer = lambda *args: None
        self.audio.close()

    def wait_for_idle(self, timeout=5):
        """Bounded wait for tests/shutdown; network requests retain their timeouts."""
        import time
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                workers = list(self._workers)
            if not workers:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            workers[0].join(remaining)
