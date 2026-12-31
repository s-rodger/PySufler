"""Meeting orchestration. Callbacks carry a generation, never Qt objects."""

import json
import threading
import time
import inspect
import uuid

import numpy as np

from meeting_helper import ConversationHistory, save_history_entry
from .answers import AnswerService
from .audio import AudioCapture, SAMPLE_RATE, speech_tracks, _align_playback_packets, _has_speech_signal, _subtract_spill
from .continuous import ContinuousTranscript
from .barge import SpeechOnset, interruption_samples
from .stt_corrections import correct
from .providers import connection_identity
from .provider_errors import ProviderError
from .transcription import TranscriptionService, merge_transcription_chunks, merge_segment_text, _clean_live_transcription_text
from .transcription import STTBusyError, retry_status
from .streaming import CancellationToken, GenerationCancelled
from .stt_profiles import has_separate_live, live_route
from .tinyasr_local import LOCAL, LiveReader, uncommitted_text


class SessionController:
    def __init__(self, settings, *, on_status, on_transcript, on_answer,
                 diagnostic=lambda *args, **kwargs: None, audio=None,
                 transcription=None, answers=None, on_generation=None, history_writer=None,
                 on_source_transcript=None, on_timed_source=None, echo=None, audio_factory=AudioCapture, on_utterance=None, playback_ticket=None, on_barge=None):
        self.settings = dict(settings)
        self.on_status, self.on_transcript, self.on_answer = on_status, on_transcript, on_answer
        self.on_generation = on_generation
        self.on_source_transcript = on_source_transcript
        self.on_timed_source, self.echo = on_timed_source, echo
        self.on_utterance = on_utterance
        self.playback_ticket = playback_ticket
        self.on_barge = on_barge
        self._retry_audio = None
        self.history_writer = history_writer
        self.diagnostic = diagnostic
        self.audio = audio or audio_factory(self._capture_status)
        self.transcription = transcription or TranscriptionService()
        self.answers = answers or AnswerService()
        self.history = ConversationHistory(max_exchanges=5)
        self.generation = 0
        self.stop_event = threading.Event()
        self._live_stop = threading.Event()
        self._lock = threading.RLock()
        self._capture_lock = threading.RLock()
        self._workers = set()
        self._answer_pending = None
        self._preview = ""
        self._continuous = None
        self._closed = False
        self.answer_serial = 0
        self._answer_continuation = None
        self.answer_failure = None
        self.answer_from_provider = False
        self._answer_token = None
        self._stt_tokens = set()
        self._live_token = None
        self._stt_stopping = False
        self._stt_limit_reached = False
        if isinstance(self.audio, AudioCapture):
            self.audio.on_limit = self._capture_limit

    def is_current(self, generation):
        return not self._closed and generation == self.generation

    def _capture_status(self, text):
        self.on_status(self.generation, text)

    def _capture_limit(self):
        # PortAudio must be stopped outside its callback/reader thread.
        generation = self.generation
        self._spawn(self._stop_at_limit, generation)

    def _stop_at_limit(self, generation):
        with self._capture_lock:
            if not self.is_current(generation):
                return
            if self.settings.get("_archive_live"):
                self._interrupt()
                self.on_status(self.generation, "Оперативное распознавание остановлено. Запись встречи сохраняется отдельно.")
            else:
                self._stop_recording(generation, True)

    def configure(self, settings):
        with self._capture_lock:
            return self._configure(settings)

    def _configure(self, settings):
        if self._closed or self.audio.running:
            raise RuntimeError("Остановите запись перед изменением настроек")
        with self._lock:
            self.cancel_transcription()
            self._discard_retry_audio()
            self.cancel_answer(notify=False)
            connection_changed = connection_identity(settings) != connection_identity(self.settings)
            if connection_changed:
                self.history.clear()
                self._preview = ""
                self._continuous = None
                if self.echo is not None:
                    self.echo.clear()
            self.settings = dict(settings)
            self.generation += 1
            self.answers.reset()
            return connection_changed

    def start_recording(self, settings):
        with self._capture_lock:
            return self._start_recording(settings)

    def _start_recording(self, settings):
        if self.audio.running:
            raise RuntimeError("Запись уже идёт")
        self.configure(settings)
        self.stop_event = threading.Event()
        self._live_stop = threading.Event()
        self._preview = ""
        self._stt_stopping = False
        self._stt_limit_reached = False
        self._local_preview_failed = False
        live = dict(self.settings)
        capture = self.settings
        if self._stt_live_enabled() and (has_separate_live(live) or live.get("stt_full_repass")):
            capture = {**capture, "stt_processing_mode": "final"}
            live = live_route(live)
            live["_preview_only"] = True
        if self._stt_live_enabled():
            capture = {**capture, "_stt_early_pause": True}
        status = self.audio.start(capture, self.stop_event)
        self._reset_continuous()
        if self._stt_live_enabled():
            self._spawn(self._live_worker, self.generation, live, self._live_stop)
        if settings.get("_dialogue_barge") and self.playback_ticket and self.on_barge:
            self._spawn(self._barge_worker, self.generation, self._live_stop)
        return status

    def _barge_worker(self, generation, stop_event):
        cursor = 0
        handled = None
        detector = SpeechOnset()
        last = None
        context = None
        context_end = None
        primed = False
        while not stop_event.wait(.055) and self.is_current(generation):
            ticket = self.playback_ticket()
            cursor, samples, span = self.audio.mic_slice(cursor, capture=ticket is not None)
            if ticket is not last:
                detector = SpeechOnset()
                last = ticket
                context = context_end = None
                primed = False
            if ticket is None or ticket is handled or samples is None:
                continue
            if context is not None and abs(span[0] - context_end) <= 1 / SAMPLE_RATE:
                context = np.concatenate((context, samples))[-SAMPLE_RATE // 2:]
            else:
                context = samples
                detector = SpeechOnset()
                primed = False
            context_end = span[1]
            # Use enough signal to resolve the room delay before testing the
            # newest microphone samples. The STT buffer remains untouched.
            if len(context) < SAMPLE_RATE * 34 // 100:
                continue
            interval = (context_end - len(context) / SAMPLE_RATE, context_end)
            residual = self._remove_playback_audio(context, {"mic": interval}, "mic")
            # The first window also contains speech from the correlation
            # warm-up. Test those frames once alongside subsequent fresh PCM.
            size = len(samples) if primed else len(context)
            primed = True
            fresh = interruption_samples(context[-size:], None if residual is None else residual[-size:])
            if detector.feed(fresh):
                handled = ticket
                self.on_barge(generation, ticket)

    def stop_recording(self, *, _generation=None, _limit=False):
        with self._capture_lock:
            self._stop_recording(_generation, _limit)

    def _stop_recording(self, _generation, _limit):
        with self._lock:
            if not self.is_current(self.generation if _generation is None else _generation):
                return
            if _limit:
                self._stt_limit_reached = True
            if self._stt_stopping:
                return
            self._stt_stopping = True
        self.stop_event.set()
        self._live_stop.set()
        with self._lock:
            if self._live_token is not None:
                self._live_token.cancel()
        try:
            self.audio.close()
        except Exception:
            with self._lock:
                self._stt_stopping = False
            raise
        settings, generation = dict(self.settings), self.generation
        if settings.get("stt_live_local") and getattr(self, "_local_preview_failed", False):
            settings["_local_preview_failed"] = True
        if callable(getattr(type(self.audio), "final_chunks", None)):
            chunks = self.audio.final_chunks(settings)
            self.on_status(generation, "Распознаю...")
            self._spawn(self._final_chunks_worker, generation, settings, chunks, self._continuous)
            return
        frames, system_frames = self.audio.take_frames(final=True)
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

    def _stt_live_enabled(self):
        return self.settings.get("stt_processing_mode", "live" if self.settings.get("live_transcription", False) else "final") == "live"

    def _reset_continuous(self):
        rolling = isinstance(self.audio, AudioCapture) and self.audio.continuous
        self._continuous = ContinuousTranscript() if rolling else None

    def cancel_transcription(self):
        """Cancel STT only; safe for clear/configure/close and independent of LLM."""
        with self._lock:
            for token in tuple(self._stt_tokens):
                token.cancel()

    def _stt_call(self, method, settings, audio, token, on_retry=None):
        token.check()
        # Older adapters/fakes implement only (settings, audio). Do not retry on
        # TypeError: that could send the same audio to the server twice.
        parameters = inspect.signature(method).parameters
        kwargs = {"token": token} if "token" in parameters else {}
        if "on_retry" in parameters:
            kwargs["on_retry"] = on_retry
        value = method(settings, audio, **kwargs)
        token.check()
        return value

    def _live_worker(self, generation, settings, stop_event):
        token = CancellationToken()
        with self._lock:
            if stop_event.is_set() or not self.is_current(generation):
                return
            self._stt_tokens.add(token)
            self._live_token = token
            progress = self._continuous
            if settings.get("_preview_only") and isinstance(self.audio, AudioCapture):
                # Use windowed VAD for the preview without reusing its checkpoint
                # or sending any preview text to the meeting agent.
                progress = ContinuousTranscript()
        native = LiveReader(settings, token) if progress is not None and settings.get("stt_api_type") == LOCAL else None
        try:
            if progress is not None:
                self._continuous_live(generation, settings, stop_event, token, progress, native=native)
            else:
                self._live_chunks(generation, settings, stop_event, token)
        finally:
            if native is not None:
                native.close()
            with self._lock:
                self._stt_tokens.discard(token)
                if self._live_token is token:
                    self._live_token = None

    def _read_window(self, generation, settings, token, window, progress, native=None):
        def waiting(seconds, attempt, limit):
            progress.retry_at = time.monotonic() + seconds
            self.on_status(generation, retry_status(seconds, attempt, limit))

        parts = {}
        token.check()
        for source, samples in window.speech(settings, self._remove_playback_audio).items():
            token.check()
            remaining = progress.retry_at - time.monotonic()
            if remaining > TranscriptionService.MAX_RETRY_WAIT:
                raise STTBusyError("Сервис распознавания ещё занят. Повторите запись позже.")
            if remaining > 0:
                # Stop can cancel a live 503 wait. Honour the rest of that
                # short delay before submitting the uncommitted tail.
                self.on_status(generation, f"Сервис распознавания занят. Ожидание {remaining:.1f} с.")
                token.event.wait(remaining)
                token.check()
            local = settings.get("stt_api_type") == LOCAL
            overlap = max(0, progress.committed - window.start)
            if native is not None:
                span = self._audio_span(window.spans, source)
                origin = round(span[0] * SAMPLE_RATE) if span else window.start
                text = native.read(source, origin, samples, window.complete, overlap=overlap)
                if (not text and window.pause and source == "mic" and settings.get("_dialogue")
                        and not progress.sources.get("mic") and _has_speech_signal(samples)):
                    raw, _ = self._stt_call(self.transcription.transcribe_with_raw, settings, samples, token, waiting)
                    text = uncommitted_text(json.loads(raw).get("words", ()), overlap)
            elif local:
                raw, _ = self._stt_call(self.transcription.transcribe_with_raw, settings, samples, token, waiting)
                text = uncommitted_text(json.loads(raw).get("words", ()), overlap)
            else:
                text = self._stt_call(self.transcription.transcribe, settings, samples, token, waiting)
            parts[source] = self._exclude_echo(_clean_live_transcription_text(text), window.spans, source)
        if native is not None and window.complete:
            native.finish_window()
        if settings.get("stt_api_type") == LOCAL:
            seconds = max(0, progress.committed - window.start) / SAMPLE_RATE
            window.spans = {source: (min(end, start + seconds), end)
                            for source, (start, end) in window.spans.items()}
        return parts

    def _continuous_live(self, generation, settings, stop_event, token, progress, native=None):
        # A single reader drains the ring. A slow server can't grow an audio queue.
        delay = 0
        failures = 0
        while not token.event.wait(min(delay, threading.TIMEOUT_MAX)):
            with self._lock:
                if not self.is_current(generation) or stop_event.is_set() or token.event.is_set():
                    return
                window = self.audio.live_window(progress.committed, progress.shown)
            if window is None:
                delay = .1
                continue
            speech_boundary = settings.get("_dialogue") and progress.ended_at_pause
            try:
                if speech_boundary:
                    window.skip_committed_overlap(progress.committed)
                window.settle(progress.committed)
                if window.probe and not window.pause:
                    delay = .1
                    continue
                parts = self._read_window(generation, settings, token, window, progress, native)
            except GenerationCancelled:
                return
            except Exception as exc:
                if settings.get("stt_api_type") == LOCAL:
                    self._local_preview_failed = True
                # Do not advance the checkpoint. Retry against retained PCM after backoff.
                self._diagnose(settings, "whisper_live_error", error_type=type(exc).__name__)
                failures = min(failures + 1, 4)
                delay = 2 ** (failures - 1)
                if isinstance(exc, STTBusyError):
                    delay = min(threading.TIMEOUT_MAX, max(delay, exc.retry_after))
                    progress.retry_at = time.monotonic() + delay
                if self.is_current(generation) and not stop_event.is_set():
                    message = (str(exc) if settings.get("stt_api_type") == LOCAL and isinstance(exc, RuntimeError) else
                               "Сервис распознавания занят" if isinstance(exc, STTBusyError)
                               else "Распознавание временно недоступно")
                    self.on_status(generation, f"{message}. Повтор через {delay:.1f} с. Запись продолжается.")
                continue
            with self._lock:
                if not self.is_current(generation) or stop_event.is_set() or token.event.is_set():
                    return
                was_lost = progress.lost
                text, sources, ranges = progress.update(window, parts,
                                                       speech_boundary=speech_boundary or native is not None)
                # Unfinished preview text belongs in the editor only. Feeding it to
                # the agent's pause timer creates questions out of clipped words.
                if window.complete and not settings.get("_preview_only"):
                    if self.echo is not None and window.spans:
                        self.echo.retire_before(max(end for _, end in window.spans.values()) - 1.)
                    for source, value in sources.items():
                        if value != progress.displayed.get(source, ""):
                            self._publish_source(generation, source, value, False, ranges.get(source, ()))
                    progress.displayed = sources
                    if settings.get("_dialogue") and window.pause and self.on_utterance:
                        self.on_utterance(generation, sources.get("mic", ""))
                if text and text != self._preview:
                    self._preview = text
                    self.on_transcript(generation, text, False)
                if progress.lost and not was_lost:
                    self.on_status(generation, "STT не успел обработать часть звука. В тексте есть пропуск. Запись продолжается.")
                elif failures or parts:
                    self.on_status(generation, "Распознавание продолжается. В тексте есть пропуск."
                                   if progress.lost else "Распознавание в реальном времени")
            delay = failures = 0

    def _live_chunks(self, generation, settings, stop_event, token):
        source_texts, ranges = {}, {}
        while not stop_event.wait(max(1, settings.get("live_chunk_seconds", 2))):
            with self._lock:
                if stop_event.is_set() or not self.is_current(generation):
                    return
                frames, system_frames = self.audio.take_frames()
            if settings.get("_meeting_split_sources"):
                self._live_sources(generation, settings, stop_event, token, source_texts, frames,
                                   system_frames, ranges)
                continue
            audio = self.audio.mix_frames(settings, frames, system_frames)
            audio = self._remove_playback_audio(audio, getattr(self.audio, "live_spans", {}))
            if audio is None:
                continue
            self.on_status(generation, "Распознавание в реальном времени...")
            try:
                raw, text = self._stt_call(self.transcription.transcribe_with_raw, settings, audio, token,
                                          lambda *args: self.on_status(generation, retry_status(*args)))
            except GenerationCancelled:
                return
            except Exception as exc:
                if settings.get("stt_api_type") == LOCAL:
                    self._local_preview_failed = True
                self._diagnose(settings, "whisper_live_error", error_type=type(exc).__name__)
                if not stop_event.is_set() and self.is_current(generation):
                    self.on_status(generation, f"Ошибка: {exc}" if isinstance(exc, STTBusyError)
                                   else "Ошибка распознавания. Проверьте выбранный STT-профиль.")
                continue
            with self._lock:
                if stop_event.is_set() or not self.is_current(generation):
                    return
                cleaned = _clean_live_transcription_text(text)
                cleaned = self._exclude_echo(cleaned, getattr(self.audio, "live_spans", {}))
                merged = merge_transcription_chunks(self._preview, cleaned)
                self._diagnose(settings, "whisper_live_chunk", raw_bytes=len(raw.encode("utf-8")),
                               extracted_chars=len(text), cleaned_chars=len(cleaned), merged_chars=len(merged))
                if merged == self._preview:
                    continue
                self._preview = merged
                self.on_transcript(generation, merged, False)
                self.on_status(generation, "Промежуточный текст")

    @staticmethod
    def _audio_span(spans, source):
        if not spans:
            return None
        if source:
            return spans.get(source)
        return min(s[0] for s in spans.values()), max(s[1] for s in spans.values())

    def _exclude_echo(self, text, spans, source=None):
        if self.echo is None:
            return text
        span = self._audio_span(spans, source)
        return self.echo.exclude(text, span)

    def _remove_playback_audio(self, samples, spans, source=None):
        if samples is None or self.echo is None:
            return samples
        span = self._audio_span(spans, source)
        references = self.echo.audio_references(span, split_stalls=True)
        if not references:
            return samples
        residual = samples
        for reference, timing in references:
            # The playback reference is exact application audio. A lower
            # threshold retains the overlapping speaker after subtraction.
            residual = _subtract_spill(residual, reference, span, timing, min_similarity=.40, playback=True)
        if residual is not samples and not _has_speech_signal(residual):
            return None
        packets = self.echo.audio_references(span, packets=True)
        if packets:
            residual = _align_playback_packets(samples, span, packets, residual)
            if residual is not samples and not _has_speech_signal(residual):
                return None
        return residual

    def _publish_source(self, generation, source, text, final, ranges):
        if self.on_timed_source:
            self.on_timed_source(generation, source, text, final, tuple(ranges))
        if self.on_source_transcript:
            self.on_source_transcript(generation, source, text, final)

    @staticmethod
    def _record_range(ranges, before, after, span):
        if span is not None and before != after:
            ranges.append((max(0, len(before) - 1), len(after), span))

    def _live_sources(self, generation, settings, stop_event, token, source_texts, frames, system_frames,
                      ranges=None):
        ranges = {} if ranges is None else ranges
        spans = getattr(self.audio, "live_spans", {})
        for source, audio in speech_tracks(frames, system_frames, spans):
            audio = self._remove_playback_audio(audio, spans, source)
            if audio is None:
                continue
            try:
                text = self._stt_call(self.transcription.transcribe, settings, audio, token,
                                      lambda *args: self.on_status(generation, retry_status(*args)))
            except GenerationCancelled:
                return
            except Exception:
                if self.is_current(generation) and not stop_event.is_set():
                    self.on_status(generation, "Ошибка распознавания источника. Следующий фрагмент будет обработан отдельно.")
                continue
            with self._lock:
                if not self.is_current(generation) or stop_event.is_set():
                    return
                cleaned = _clean_live_transcription_text(text)
                cleaned = self._exclude_echo(cleaned, spans, source)
                before = source_texts.get(source, "")
                merged = merge_segment_text(before, cleaned)
                if not merged or merged == source_texts.get(source):
                    continue
                source_texts[source] = merged
                timeline = ranges.setdefault(source, [])
                self._record_range(timeline, before, merged, spans.get(source))
                if not settings.get("_preview_only"):
                    self._publish_source(generation, source, merged, False, timeline)
                self._preview = merge_segment_text(self._preview, cleaned)
                self.on_transcript(generation, self._preview, False)

    def _final_worker(self, generation, settings, audio):
        self._final_chunks_worker(generation, settings, iter((audio,)))

    @property
    def can_retry_transcription(self):
        with self._lock:
            return self._retry_audio is not None

    def _discard_retry_audio(self):
        if self._retry_audio:
            self._retry_audio[1].close()
            self._retry_audio = None

    def export_retry_audio(self, folder):
        with self._capture_lock, self._lock:
            if self._retry_audio is None:
                raise RuntimeError("Нет записи для сохранения.")
            return self._retry_audio[1].save_wav(folder)

    def retry_transcription(self):
        with self._capture_lock, self._lock:
            if self.audio.running or self._retry_audio is None:
                raise RuntimeError("Нет записи для повторного распознавания.")
            settings, chunks, progress = self._retry_audio
            settings = {key: value for key, value in settings.items() if key != "_local_preview_failed"}
            self._retry_audio = None
            self.on_status(self.generation, "Повторяю распознавание…")
            self._spawn(self._final_chunks_worker, self.generation, settings, chunks, progress)

    def _final_chunks_worker(self, generation, settings, chunks, progress=None):
        token = CancellationToken()
        with self._lock:
            if not self.is_current(generation):
                if hasattr(chunks, "close"):
                    chunks.close()
                return
            self._stt_tokens.add(token)
        retained = False
        try:
            if settings.get("_local_preview_failed"):
                raise RuntimeError("Встроенный TinyASR не завершил Live. Запись не отправлена в сетевой STT. "
                                   "Сохраните её локально или подтвердите повтор вручную.")
            if progress is None and settings.get("stt_api_type") == LOCAL and hasattr(chunks, "tail_window"):
                progress = ContinuousTranscript()
            if progress is not None:
                while window := chunks.tail_window(progress.committed):
                    token.check()
                    speech_boundary = settings.get("_dialogue") and progress.ended_at_pause
                    if speech_boundary:
                        window.skip_committed_overlap(progress.committed)
                    window.settle(progress.committed)
                    parts = self._read_window(generation, settings, token, window, progress)
                    progress.update(window, parts,
                                    speech_boundary=speech_boundary or settings.get("stt_api_type") == LOCAL)
                self._finish_transcript(generation, settings, token, progress.text, progress.sources,
                                        progress.ranges, progress.lost)
                return
            text = ""
            source_texts = {}
            ranges = {}
            for audio in chunks:
                token.check()
                if audio is None or not len(audio):
                    continue
                tracks = audio.items() if isinstance(audio, dict) else ((None, audio),)
                spans = getattr(chunks, "spans", {})
                for source, samples in tracks:
                    samples = self._remove_playback_audio(samples, spans, source)
                    if samples is None:
                        continue
                    segment = self._stt_call(self.transcription.transcribe, settings, samples, token,
                                             lambda *args: self.on_status(generation, retry_status(*args)))
                    segment = self._exclude_echo(segment, spans, source)
                    text = merge_segment_text(text, segment)
                    if source:
                        before = source_texts.get(source, "")
                        merged = source_texts[source] = merge_segment_text(before, segment)
                        self._record_range(ranges.setdefault(source, []), before, merged, spans.get(source))
        except GenerationCancelled:
            return
        except Exception as exc:
            self._diagnose(settings, "whisper_final_error", error_type=type(exc).__name__)
            with self._lock:
                if self.is_current(generation) and not token.event.is_set():
                    if callable(getattr(chunks, "rewind", None)):
                        chunks.rewind()
                        self._discard_retry_audio()
                        self._retry_audio = (settings, chunks, progress)
                        retained = True
                    if progress is not None and progress.text:
                        self._finish_transcript(generation, settings, token, progress.text, progress.sources,
                                                progress.ranges, True)
                    else:
                        reason = str(exc) if isinstance(exc, (STTBusyError, RuntimeError)) else "Проверьте STT-профиль."
                        message = f"Ошибка распознавания. {reason}"
                        if retained:
                            message += " Аудио удерживается в памяти. Можно повторить распознавание."
                        self.on_status(generation, message)
            return
        finally:
            if not retained and hasattr(chunks, "close"):
                chunks.close()
            with self._lock:
                self._stt_tokens.discard(token)
        self._finish_transcript(generation, settings, token, text, source_texts, ranges)

    def _finish_transcript(self, generation, settings, token, text, source_texts, ranges, incomplete=False):
        with self._lock:
            if token.event.is_set() or not self.is_current(generation):
                return
            if not text:
                self.on_status(generation, "Ошибка распознавания. Часть аудио потеряна." if incomplete
                               else "Ничего не распознано")
                return
            self._preview = text
            for source, value in source_texts.items():
                if value:
                    self._publish_source(generation, source, value, True, ranges.get(source, ()))
            self.on_transcript(generation, text, True)
            if incomplete:
                self.on_status(generation, "Ошибка распознавания. Текст неполный, в историю не записан.")
                return
            if settings.get("stt_api_type") in {"tinyasr", LOCAL}:
                corrected = correct(text, settings.get("stt_corrections", ""))
                if corrected != text:
                    settings = {**settings, "_stt_corrected_question": corrected}
            saved = self._save(settings, "transcript.txt", text)
            status = "Финальный текст готов" if saved else "Финальный текст готов; не удалось сохранить историю"
            if self._stt_limit_reached:
                status += "; достигнут лимит записи, продолжение не записано"
            self.on_status(generation, status)

    def request_answer(self, question, *, prepare=None, continue_from=None):
        question = question.strip()
        if not question:
            self.on_status(self.generation, "Ничего не распознано")
            return False
        with self._lock:
            generation = self.generation
            if self._answer_pending == generation:
                return False
            prefix = ""
            settings = dict(self.settings)
            settings["_history_answer_id"] = uuid.uuid4().hex
            unified = settings.get("_dialogue_context") or settings.get("_dialogue_answer")
            history = [] if unified or settings.get("_history_private") or settings.get("_dialogue_documents") else self.history.get_messages()
            if continue_from is not None:
                saved = self._answer_continuation
                if (saved is None or saved[0] != question or saved[1] != continue_from
                        or connection_identity(saved[2]) != connection_identity(settings)):
                    return False
                budget = settings.get("max_tokens", 0)
                _, prefix, settings, history = saved
                settings = {**settings, "max_tokens": budget, "_continuing_answer": True, "_dialogue_expressive": False}
            self._answer_continuation = None
            self._answer_pending = generation
            self.answer_failure = None
            self.answer_from_provider = False
            self.answer_serial += 1
            serial = self.answer_serial
            token = CancellationToken()
            self._answer_token = token
        if self.on_generation is None:
            self.on_status(generation, "Запрашиваю ответ...")
        else:
            self.on_generation(generation, serial, "started", "")
        self._spawn(self._answer_worker, generation, settings, question, history, serial, token, prepare, prefix)
        return True

    @property
    def answer_can_continue(self):
        return self._answer_continuation is not None

    @property
    def is_generating(self):
        return self._answer_pending is not None

    def answer_is_current(self, generation, serial):
        return self.is_current(generation) and serial == self.answer_serial

    def cancel_answer(self, notify=True):
        with self._lock:
            token = self._answer_token
            if token is not None:
                token.cancel()
            self._answer_token = None
            self._answer_pending = None
            self._answer_continuation = None
            self.answer_serial += 1
            if notify and self.on_generation is not None:
                self.on_generation(self.generation, self.answer_serial, "cancelled", "")

    def _answer_worker(self, generation, settings, question, history, serial, token, prepare=None, prefix=""):
        started = time.monotonic()
        from_provider = True
        usage = {}
        try:
            evidence = {}
            if prepare is not None and self.on_generation is not None:
                def report(kind, payload):
                    token.check()
                    if self.answer_is_current(generation, serial):
                        self.on_generation(generation, serial, kind, payload)

                evidence = prepare(question, token, report)
                token.check()
                settings["_dialogue_evidence"] = evidence.get("prompt", "")
                if evidence.get("sources") or evidence.get("copilotSources"):
                    settings["_history_private"] = True
                report("progress", "Формирую ответ" if "local" not in evidence else "")
            if "local" in evidence:
                answer = evidence["local"]
                from_provider = False
            elif self.on_generation is None:
                answer = self.answers.answer(settings, question, history)
            else:
                answer = ""
                completed = False
                prompt, messages = question, history
                if prefix:
                    messages = [*history, {"role": "user", "content": question},
                                {"role": "assistant", "content": prefix}]
                    prompt = ("Продолжи предыдущий незавершённый ответ с места остановки. "
                              "Выведи только новое продолжение, сохрани стиль и не повторяй написанное.")
                for event in self.answers.generate(settings, prompt, messages, token=token):
                    token.check()
                    if not self.answer_is_current(generation, serial):
                        return
                    if event.kind == "text":
                        answer += event.text
                        self.on_generation(generation, serial, "text", prefix + "\n\n" + answer if prefix else answer)
                    elif event.kind == "speech":
                        self.on_generation(generation, serial, "speech", event.speech)
                    elif event.kind == "usage":
                        usage = event.usage or {}
                        self.on_generation(generation, serial, "usage", usage)
                    elif event.kind == "completed":
                        completed = True
                        from_provider = event.from_provider
                if not completed:
                    raise RuntimeError("Поток LLM оборвался до завершения ответа")
                if not answer:
                    raise RuntimeError("LLM не вернула текст ответа")
                if prefix:
                    answer = prefix + "\n\n" + answer
            with self._lock:
                if token.event.is_set() or not self.answer_is_current(generation, serial):
                    return
                self.answer_from_provider = from_provider
                if (from_provider and usage.get("limitReached") and not settings.get("_workspace_plan")
                        and not settings.get("_agent_context") and not settings.get("_meeting_context")
                        and not (settings.get("_agent_enabled") and
                                 (settings.get("_agent_tools_verified") or settings.get("_meeting_automatic")))
                        and not (evidence.get("sources") or evidence.get("copilotSources"))):
                    self._answer_continuation = question, answer, settings, history
                if not settings.get("_history_private") and not settings.get("_dialogue_documents"):
                    if not prefix or not self.history.replace_last_answer(question, prefix, answer):
                        self.history.add_exchange(question, answer)
                settings.update(_history_question=question, _generation_seconds=round(time.monotonic()-started, 2))
                saved = self._save(settings, "suggestions.txt", answer)
                self.on_answer(generation, answer)
                if self.on_generation is not None:
                    self.on_generation(generation, serial, "completed", answer)
                if self.on_generation is None:
                    self.on_status(generation, "Ответ получен" if saved else
                                   "Ответ получен; не удалось сохранить историю")
        except GenerationCancelled:
            pass
        except Exception as exc:
            with self._lock:
                if not self.answer_is_current(generation, serial) or token.event.is_set():
                    return
                if isinstance(exc, ProviderError):
                    self.answer_failure = (exc.availability, exc.status)
                # Only provider-generated safe errors are shown to the user.
                text = str(exc) if isinstance(exc, RuntimeError) else "Не удалось получить ответ LLM"
                if self.on_generation is None:
                    self.on_status(generation, f"Ошибка: {text}")
                if self.on_generation is not None:
                    self.on_generation(generation, serial, "error", text)
        finally:
            with self._lock:
                if self._answer_pending == generation and self.answer_serial == serial:
                    self._answer_pending = None
                    self._answer_token = None

    def _save(self, settings, filename, text):
        try:
            if self.history_writer is None:
                save_history_entry(settings, filename, text)
            else:
                self.history_writer(settings, filename, text)
            return True
        except OSError:
            return False

    def _diagnose(self, settings, event, **metrics):
        self.diagnostic(settings.get("diagnostic_mode", False), event, **metrics)

    def clear(self):
        with self._capture_lock, self._lock:
            self._discard_retry_audio()
            self.cancel_transcription()
            self.cancel_answer(notify=False)
            self.generation += 1
            self._live_stop.set()
            self._preview = ""
            self._reset_continuous()
            self.history.clear()
            if callable(getattr(type(self.audio), "discard_audio", None)):
                self.audio.discard_audio()
            if self.audio.running and self._stt_live_enabled():
                self._live_stop = threading.Event()
                self._spawn(self._live_worker, self.generation, dict(self.settings), self._live_stop)

    def interrupt(self):
        """Stop capture without final transcription, retaining completed turns."""
        with self._capture_lock:
            self._interrupt()

    def _interrupt(self):
        with self._lock:
            self._discard_retry_audio()
            self.cancel_transcription()
            self.cancel_answer(notify=False)
            self.generation += 1
            self.stop_event.set()
            self._live_stop.set()
            self._continuous = None
            self._preview = ""
        self.audio.close()
        if callable(getattr(type(self.audio), "discard_audio", None)):
            self.audio.discard_audio()

    def close(self):
        with self._capture_lock:
            with self._lock:
                if self._closed:
                    return
                self._closed = True
                self.on_status = self.on_transcript = self.on_answer = lambda *args: None
                self.on_generation = self.on_source_transcript = self.on_timed_source = None
            self._interrupt()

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
