"""Qt boundary for opt-in recording, the profile library and explicit analysis."""
from copy import deepcopy
from functools import partial
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import weakref

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QInputDialog, QLineEdit
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput

from . import meeting_media as media
from . import application_audio
from . import diarization
from . import meeting_speakers as speakers
from . import speaker_voices as voices
from . import meeting_workflow as workflow
from . import meeting_resources as resources
from . import copilot, dialogue_sources
from .copilot_access import LiveSources, ReadRoute, hub_tools
from .meeting_queue import MeetingQueue, WORKFLOWS
from . import meeting_memory as memory
from .meeting_export import export
from .memory_reports import export_report, report_period
from .memory_embeddings import VectorCache, allow_route, embedding_settings, hybrid_rank, index as embedding_index, probe as embedding_probe
from .memory_assistant import respond as memory_respond
from .optional_models import download_segmentation
from .memory_query import fold, issue_id
from .meeting_processing import MeetingProcessing, entries, export_dictionary, hints, load_dictionary, suggest
from .meeting_store import Library, Recorder, clock_text, lock_record, partition
from .meeting_calendar import CalendarStore, agenda, conference_url
from .calendar_controller import CalendarController
from .providers import ProviderRegistry, uses_hub
from .meeting_stt import transcribe
from .minutes import analyze, ask
from .stt_profiles import idp_headers
from .streaming import CancellationToken, GenerationCancelled
from .meeting_intelligence import MEMORY_KINDS, archived_events


def _safe_error(exc):
    if isinstance(exc, RuntimeError) and not re.search(r"https?://|[\\/]|Bearer |token=", str(exc), re.I):
        return str(exc)
    if isinstance(exc, OSError):
        return "Не удалось записать или прочитать файл. Проверьте путь и свободное место."
    return "Проверьте выбранную встречу, файл и параметры операции."


def _import(lib, title, source, fmt, token, *, key=None):
    # Fail before creating any history item if a file is corrupt or cancelled.
    root = lib.path("0" * 32).parent
    root.mkdir(exist_ok=True, parents=True)
    if key and (lib.path(key) / "meeting.json").is_file():
        existing = lib.read(key)
        if existing["status"] == "ready":
            lib.track(existing, "file")
            return media.compress(lib, existing, token) if fmt == "flac" and existing["format"] != "flac" else existing
        if existing["status"] != "importing":
            raise RuntimeError("Встреча уже создана. Проверьте её в библиотеке.")
    with tempfile.TemporaryDirectory(dir=root) as folder:
        wav = Path(folder) / "file.wav"
        duration = media.decode(source, wav, token)
        token.check()
        if key and lib.path(key).is_dir():
            path = lib.path(key)
            meta = lib.read(key) if (path / "meeting.json").is_file() else None
            if meta is None:
                # The process may stop after creating the empty directory.
                path.rmdir()
                meta = lib.create(title, ["file"], importing=True, key=key)
        else:
            meta = lib.create(title, ["file"], importing=True, key=key)
        os.replace(wav, lib.path(meta["id"]) / "file.wav")
        meta.update(duration=duration, status="ready")
        lib.save(meta)
    return media.compress(lib, meta, token) if fmt == "flac" else meta


def _export(lib, meta, kind, ext, track, target, token):
    if target.suffix.casefold() != "." + ext or target.is_symlink() or target.resolve().is_relative_to(lib.root.parent.resolve()):
        raise RuntimeError("Выберите имя с правильным расширением вне каталога библиотеки.")
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / ("export." + ext)
        if kind == "audio":
            if ext not in ("wav", "flac", "mp4"):
                raise ValueError()
            with media.playable(lib, meta, track, token) as audio:
                if ext == "wav":
                    shutil.copyfile(audio, staged)
                else:
                    media.encode(audio, staged, token)
        else:
            export(meta, kind, ext, staged)
        token.check()
        os.replace(staged, target)


def _edit(meta, data):
    name = str(data.get("title", meta["title"])).strip()
    if not name or len(name) > 180:
        raise RuntimeError("Введите название до 180 символов.")
    participants = data.get("participants", meta["participants"])
    if (not isinstance(participants, list) or len(participants) > 400
            or not all(isinstance(p, str) and len(p) <= 120 for p in participants)):
        raise ValueError()
    changes = data.get("changes", {})
    if not isinstance(changes, dict):
        raise ValueError()
    changed_speakers = []
    for key, update in changes.items():
        i = int(key)
        if not 0 <= i < len(meta["segments"]) or not isinstance(update, dict):
            raise ValueError()
        row = meta["segments"][i]
        speaker, text = update.get("speaker", row["speaker"]), update.get("text", row["text"])
        if not isinstance(text, str) or not text.strip() or not isinstance(speaker, str) or len(speaker) > 120:
            raise RuntimeError("Укажите текст каждой реплики и проверьте подписи спикеров.")
        if "source_segments" not in meta:
            meta["source_segments"] = deepcopy(meta["segments"])
        if speaker.strip() != row["speaker"]:
            changed_speakers.append((i, speaker.strip()))
        row["text"] = text.strip()
    if changed_speakers:
        meta["speaker_undo"] = speakers.snapshot(meta, (i for i, _ in changed_speakers))
        for i, name in changed_speakers:
            speakers.rename_row(meta["segments"][i], name)
    if changes:
        meta["minutes"] = None
        if meta.get("workflow"):
            meta["workflow"]["steps"]["analyze"] = {"status": "pending"}
    meta.update(title=name, participants=list(dict.fromkeys(x.strip() for x in participants if x.strip())))
    return meta


def _transcription_changes(meta, track, rows, engine):
    original = deepcopy(rows)
    if engine in ("off", *diarization.ADAPTERS):
        for row in rows:
            row["speaker"] = ""
    if track == meta.get("selection", track):
        manual = {}
        for row in meta["segments"]:
            if row.get("speaker_manual") and row.get("start") is not None and row.get("end") is not None:
                key = (row["text"], round(row["start"], 2), round(row["end"], 2))
                manual.setdefault(key, set()).add(row["speaker"])
        for row in rows:
            if row.get("start") is None or row.get("end") is None:
                continue
            labels = manual.get((row["text"], round(row["start"], 2), round(row["end"], 2)), ())
            if len(labels) == 1:
                speakers.rename_row(row, next(iter(labels)))
                row["speaker_manual"] = True
    marked = any(row["speaker"] for row in original) and engine not in ("off", *diarization.ADAPTERS)
    result = dict(segments=rows, minutes=None, diarized=marked, selection=track,
                  source_segments=original, speaker_turns=[], workflow_turns=[],
                  aligned_segments=[{"speaker": row["speaker"]} for row in rows],
                  speaker_aliases={}, speaker_undo=None, diarization_engine="stt" if marked else "")
    if meta["segments"] and "initial_segments" not in meta:
        result["initial_segments"] = meta.get("source_segments", meta["segments"])
    return result


def _analyze_saved(lib, meta, config, detail, token, progress, binding):
    cache = meta.get("analysis_progress") or {}
    if not isinstance(cache, dict) or cache.get("binding") != binding or not isinstance(cache.get("batches"), dict):
        cache = {"binding": binding, "batches": {}}
    batches = cache["batches"]

    def save_batch(key, notes):
        batches[key] = notes
        meta["analysis_progress"] = cache
        lib.save(meta)

    return analyze(config, meta["segments"], detail, token, progress, cached=batches, checkpoint=save_batch)


class MeetingBridge(QObject):
    finished = Signal(int, object)
    progress = Signal(int, str)
    checkpoint = Signal(int, object)
    batch_event = Signal(object, object)

    def __init__(self, backend):
        super().__init__(backend)
        self.backend = backend
        self.finished.connect(self._receive)
        self.progress.connect(self._progress)
        self.checkpoint.connect(self._checkpoint)
        self.batch_event.connect(self._batch_event)
        self.writer = None
        self.player = self.output = None
        self._played = ""
        self._preview_cache = None
        self._pending_start = None
        self._tick_at = 0
        self._ticket = 0
        self.token = None
        self.batch_token = None
        self._batch_idle = threading.Event()
        self.codecs = {"mp4": media.encodable("mp4"), "flac": media.encodable("flac")}
        self.calendar_sync = CalendarController(self)
        self.reset()

    def reset(self):
        self.application_sources = []
        self.calendar_events = []
        self.calendar_preparation = None
        self.notice_scope = ""
        self.live_speakers = None
        self._intelligence_review = None
        if hasattr(self, "live_sources"):
            self.live_sources.revoke()
        self.live_sources = LiveSources()
        self._ticket += 1
        if self.token:
            self.token.cancel()
        self.token = None
        if self.batch_token:
            self.batch_token.cancel()
        self.batch_token = None
        self.batch = None
        self.batch_running = False
        self.batch_active = None
        self.batch_rows = []
        self.batch_checked = 0
        self.batch_wait = ""
        self.gpu_telemetry = None
        self.stop_preview()
        self.rows, self.current, self.answer = [], None, None
        self.suggestions = []
        self.voice_suggestion = None
        self.voices = None
        self.memory_view = None
        self.memory_seek = None
        self.workflow_state = None
        self.options = None
        self.message, self.error, self.job, self.query = "", "", "", ""
        try:
            self.lib = Library(self.backend.profiles.path.parent, self.backend.settings)
            self.options = MeetingProcessing(self.backend.profiles.path.parent, self.lib.key,
                                             self.backend.settings.get("connection_scope", "personal"))
            self.voices = voices.SpeakerVoices(self.lib.base, self.lib.key)
            self.batch = MeetingQueue(self.lib)
            self.batch.recover()
            self.batch_rows = self.batch.public()
        except (ValueError, RuntimeError, OSError, TypeError, AttributeError):
            self.lib = None
            self.error = "Не удалось открыть библиотеку выбранного профиля."
        self.calendar_sync.bind(self.lib)
        if self.lib:
            try:
                self._load_calendar()
            except (ValueError, RuntimeError, OSError, TypeError, AttributeError, KeyError):
                self.error = "Не удалось прочитать локальный календарь. Библиотека встреч доступна."

    def _load_calendar(self):
        remote = self.calendar_sync.events()
        try:
            events = CalendarStore(self.lib).events(remote)
        except (ValueError, RuntimeError, OSError, TypeError, AttributeError, KeyError):
            self.calendar_events = [event.public() for event in remote]
            raise
        self.calendar_events = [event.public() for event in events]

    def refresh_calendar(self):
        try:
            self._load_calendar()
        except (ValueError, RuntimeError, OSError, TypeError, AttributeError, KeyError):
            self.calendar_sync.error = "Не удалось прочитать локальный импорт ICS."
        self.backend._emit({"library": {"calendarEvents": self.calendar_events,
                                        "calendarSync": self.calendar_sync.public()}})

    def state(self):
        current = None
        if self.current:
            saved_workflow = self.current.get("workflow")
            view_workflow = self.workflow_state
            if self.batch_active and self.batch_active["meeting"] == self.current["id"]:
                view_workflow = self.batch_active.get("workflow") or view_workflow
            if not view_workflow and saved_workflow:
                view_workflow = {key: saved_workflow[key] for key in ("steps", "track", "detail")}
                if not self.token:
                    view_workflow["steps"] = {
                        stage: ({**step, "status": "interrupted"} if step["status"] == "running" else step)
                        for stage, step in saved_workflow["steps"].items()
                    }
            current = {key: self.current[key] for key in ("id", "title", "date", "participants", "status",
                "duration", "tracks", "segments", "diarized", "minutes", "warnings")}
            current.update(selection=self.current.get("selection", "mix"),
                           hasOriginal="source_segments" in self.current,
                           speakerCounts=speakers.statistics(self.current["segments"]),
                           canUndoSpeaker=bool(self.current.get("speaker_undo")),
                           workflow=view_workflow,
                           diarization_engine=self.current.get("diarization_engine", ""))
            current["calendar"] = self.current.get("calendar")
            review = getattr(self, "_intelligence_review", None)
            if review and review[0] is self.current:
                current["intelligence"] = review[1]
        return dict(items=self.rows, current=current, answer=self.answer, busy=self.job,
                    message=self.message, error=self.error, query=self.query, codecs=self.codecs,
                    processing=self.options.public() if self.options else None,
                    suggestions=self.suggestions,
                    voiceSuggestion=({k: self.voice_suggestion[k] for k in ("id", "name", "source", "similarity")}
                                     if current and self.voice_suggestion
                                     and self.voice_suggestion["meeting"] == current["id"] else None),
                    speakerVoices=self._speaker_voices(),
                    memory=self.memory_view, memorySeek=self.memory_seek, queue=self._batch_state(),
                    dictionary=self._dictionary(),
                    calendarEvents=self.calendar_events,
                    calendarSync=self.calendar_sync.public(),
                    calendarPreparation=self.calendar_preparation, noticeScope=self.notice_scope,
                    applicationAudio=application_audio.supported(), audioApplications=self.application_sources,
                    liveSpeakers=self.live_speakers if self.writer else None,
                    folder=str(self.lib.root) if self.lib else "")

    def _speaker_voices(self):
        try:
            return self.voices.public() if self.voices else []
        except (OSError, ValueError, TypeError, KeyError):
            return []

    def _voice_action(self, action, data, lib, meta):
        store = self.voices
        if action == "voiceDismiss":
            self.voice_suggestion = None
            return
        if data.get("confirmed") is not True:
            raise RuntimeError("Подтвердите действие с голосовыми данными.")
        if action == "voiceRemove":
            store.remove(data.get("voiceId"))
            self.voice_suggestion = None
            self.message = "Шаблоны голоса удалены из этой библиотеки."
            return
        if action == "voiceApply":
            candidate = self.voice_suggestion
            if (not candidate or candidate["meeting"] != meta["id"] or candidate["id"] != data.get("voiceId")
                    or not any(row["id"] == candidate["id"] for row in store.public())
                    or (lib.path(meta["id"]) / "meeting.json").stat().st_mtime_ns != candidate["stamp"]):
                raise RuntimeError("Расшифровка или голосовой профиль изменились. Выполните сравнение заново.")
            if any(row["speaker"] == candidate["name"] for row in meta["segments"]):
                raise RuntimeError("Такое имя уже есть в расшифровке. Используйте ручное объединение после проверки.")
            self.dispatch("renameSpeaker", {"id": meta["id"], "source": candidate["source"], "target": candidate["name"]})
            return
        model = self.options.options["embedding"]
        if not diarization.sherpa_available() or diarization.model_status(model) != "selected":
            raise RuntimeError("Сначала выберите локальную модель эмбеддингов Sherpa-ONNX.")
        self.voice_suggestion = None
        if action == "voiceEnroll":
            name = data.get("name")
            source, _ = QFileDialog.getOpenFileName(self.backend.parent(), "Добровольно предоставленный образец", "", "WAV (*.wav)")
            if not source:
                return
            file = Path(source)
            if file.suffix.casefold() != ".wav" or file.stat().st_size > 12 * 1024 * 1024:
                raise RuntimeError("Выберите локальный образец WAV до 12 МиБ, длительностью 3–30 секунд.")

            def enroll(token, progress):
                with tempfile.TemporaryDirectory() as output:
                    wav = Path(output) / "sample.wav"
                    duration = media.decode(file, wav, token)
                    if not 3 <= duration <= 30:
                        raise RuntimeError("Нужен образец продолжительностью 3–30 секунд.")
                    model_id, vector = voices.extract(wav, model, token, progress)
                    store.add(name, model_id, vector, token)
                return {"message": "Образец обработан. Сохранён защищённый шаблон, исходный WAV не скопирован."}

            self._run("voiceEnroll", "Проверяю образец голоса локально", enroll)
            return
        source = data.get("source")
        span = voices.clean_span(meta["segments"], source)
        stamp = (lib.path(meta["id"]) / "meeting.json").stat().st_mtime_ns
        if not store.public():
            raise RuntimeError("Сначала добавьте добровольно предоставленные образцы.")

        def match(token, progress):
            with media.playable(lib, meta, meta.get("selection", "mix"), token) as audio:
                model_id, vector = voices.extract(audio, model, token, progress, span)
            result = store.match(model_id, vector)
            if result:
                result.update(meeting=meta["id"], source=source, stamp=stamp)
            return {"voiceSuggestion": result, "message": ("Проверьте предложенное совпадение."
                    if result else "Неизвестный спикер. Достаточно уверенного совпадения нет.")}

        self._run("voiceMatch", "Сравниваю голос локально", match)

    def _stt_record(self):
        key = self.options.options["stt"] or self.backend.settings.get("active_stt_profile_id")
        if not key:
            return None
        try:
            record = self.backend.stt_profiles.record(key)
        except ValueError:
            return None
        return record if record["scope"] == self.options.scope else None

    def _dictionary(self):
        if not self.options:
            return []
        record = self._stt_record()
        try:
            return self.options.dictionary(record["id"] if record else "")
        except (ValueError, OSError):
            return []

    def _prepare_stt(self, settings, engine, with_terms=False):
        record = self._stt_record()
        if record:
            settings = self.backend.stt_profiles.connection_settings(settings, record["id"])
        else:
            self.backend._require_stt()
        if settings.get("stt_api_type") == "idp":
            idp_headers(settings)
        if engine:
            if settings.get("stt_diarize") and engine != "stt":
                settings["_disable_idp_diarize"] = True
            settings["stt_diarize"] = engine == "stt"
        if with_terms:
            settings["_stt_terms"] = hints(self._dictionary())
        return settings

    def _llm_config(self, settings):
        identifier = self.options.options["llm"]
        if not identifier:
            return settings
        record = self.backend.profiles.record(identifier)
        if record["scope"] != self.options.scope:
            raise RuntimeError("Выберите LLM из того же контура.")
        return self.backend.profiles.runtime_settings(settings, identifier)

    def _preferences(self, action, data):
        if action == "processing":
            for name, store in (("stt", self.backend.stt_profiles), ("llm", self.backend.profiles)):
                if data.get(name) and store.record(data[name])["scope"] != self.options.scope:
                    raise RuntimeError("Выберите профиль из того же контура.")
            if data.get("tts") and data["tts"] not in self.backend.speech_profiles.profiles:
                raise RuntimeError("Голосовой профиль недоступен.")
            self.options.save(data)
            self.suggestions = []
        elif action == "chooseModelFolder":
            path = QFileDialog.getExistingDirectory(self.backend.parent(), "Папка с моделями Sherpa")
            if path:
                self.options.save(diarization.models_in_folder(path))
        elif action == "chooseModel":
            key = data.get("field")
            if key not in ("embedding", "segmentation"):
                raise ValueError()
            path, _ = QFileDialog.getOpenFileName(self.backend.parent(), "Файл модели Sherpa", "", "ONNX (*.onnx)")
            if path:
                self.options.save({key: path})
        elif action == "chooseDiarizationFiles":
            key = data.get("field")
            if key == "pyannote_python":
                path, _ = QFileDialog.getOpenFileName(self.backend.parent(), "Python среды Pyannote", "", "Python (python.exe)")
            elif key == "pyannote_model":
                path = QFileDialog.getExistingDirectory(self.backend.parent(), "Локальная папка Community-1")
            elif key == "nemo_cli":
                path, _ = QFileDialog.getOpenFileName(self.backend.parent(), "NeMo-Speech.cpp", "", "NeMo (nemo-speech.exe)")
            elif key == "nemo_model":
                path, _ = QFileDialog.getOpenFileName(self.backend.parent(), "Модель Nemotron", "", "GGUF (*.gguf)")
            else:
                raise ValueError()
            if path:
                self.options.save({key: path})
        else:
            record = self._stt_record()
            stt = record["id"] if record else ""
            if action == "dictionarySave":
                self.options.store_dictionary(stt, data.get("entries"))
                self.suggestions = []
            elif action == "dictionaryImport":
                path, _ = QFileDialog.getOpenFileName(self.backend.parent(), "Импорт словаря", "", "Словари (*.json *.csv)")
                if path:
                    self.options.store_dictionary(stt, entries(load_dictionary(Path(path))))
                    self.suggestions = []
                    self.message = "Словарь импортирован"
            else:
                path, _ = QFileDialog.getSaveFileName(self.backend.parent(), "Экспорт словаря", "Словарь.json", "JSON (*.json);;CSV (*.csv)")
                if path:
                    export_dictionary(Path(path), self._dictionary())
                    self.message = "Словарь экспортирован"

    def meters(self):
        capture = self.backend.session.audio
        writer = self.writer
        playing = self.player and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        data = dict(active=bool(writer), paused=bool(writer and writer.started is None),
                    seconds=int(writer.seconds) if writer else 0,
                    title=writer.meta["title"] if writer else "", sources=sorted(writer.sources) if writer else [],
                    application=getattr(writer, "application_name", "") if writer else "",
                    smart=bool(writer and writer.live_settings),
                    smartListening=bool(writer and writer.started is not None and capture.running
                                        and getattr(self.backend, "_smart_generation", None) is not None),
                    playing=bool(playing), position=self.player.position()/1000 if playing else 0,
                    previewTrack=self._played, micLevel=0, sysLevel=0)
        if writer and writer.started is not None:
            device = capture.devices
            for name in writer.sources:
                if time.monotonic() - getattr(device, name + "_signal_at") < .65:
                    data[name + "Level"] = getattr(device, name + "_level")
        return data

    def _emit(self):
        self.backend._emit({"library": self.state(), "capture": self.meters()})

    def emit_activity(self, *, include_scope=False):
        # Progress and seek events must not serialize the transcript or protocol.
        patch = {"message": self.message, "error": self.error, "busy": self.job}
        if include_scope:
            patch["noticeScope"] = self.notice_scope
        self.backend._emit({"library": patch, "capture": self.meters()})

    def tick(self, now):
        self._tick_batch(now)
        if self.writer and self.writer.problem:
            self._finish()
            self._emit()
            return
        if self.writer and self.writer.started is not None:
            device = self.backend.session.audio.devices
            if "mic" in self.writer.sources:
                try:
                    mic_open = device.stream is not None and getattr(device.stream, "active", True)
                except Exception:  # PortAudio can no longer query a removed input.
                    mic_open = False
                if not mic_open:
                    self.writer.problem = "Микрофон отключился. Проверьте устройство и восстановите запись."
                    return
            if "sys" in self.writer.sources and not device.system_audio_active:
                self.writer.problem = ("Захват приложения завершился. Проверьте сохранённую часть записи."
                                       if getattr(self.writer, "application", None) else
                                       "Системный звук отключился. Проверьте устройство и восстановите запись.")
                return
        if (self.writer or self._played) and now >= self._tick_at:
            self._tick_at = now + .12
            self.backend._emit({"capture": self.meters()})

    def _progress(self, ticket, text):
        if self._ticket == ticket and self.token:
            self.message = text
            self.emit_activity()
            if self.job == "assistantMemory":
                self.backend._emit({"lookupStatus": text})

    def _checkpoint(self, ticket, state):
        if self._ticket == ticket and self.token:
            self.workflow_state = state
            self._emit()

    def _recording_title(self):
        state = ("recording" if self.writer.started is not None else "paused") if self.writer else ""
        self.backend.window_action.emit("archive", state)

    def _batch_state(self):
        active = self.batch_active
        return {"running": self.batch_running, "items": self.batch_rows, "gpu": self.gpu_telemetry,
                "waitReason": self.batch_wait,
                "active": ({k: active[k] for k in ("id", "meeting", "stage", "message", "seconds",
                                                    "engine", "waiting", "progress")}
                           if active else None)}

    def _batch_emit(self):
        self.backend._emit({"library": {"queue": self._batch_state()}})

    def _idle_for_batch(self):
        session = self.backend.session
        return not (self.writer or self.token or session.audio.running or session.is_generating
                    or self.backend._speech_state["state"] in ("synthesizing", "playing"))

    def _tick_batch(self, now):
        if not self.batch:
            return
        idle = self._idle_for_batch()
        if idle:
            self._batch_idle.set()
        else:
            self._batch_idle.clear()
        if now < self.batch_checked:
            return
        self.batch_checked = now + .8
        pending = any(row["status"] == "queued" for row in self.batch_rows)
        wait = ("Возобновите очередь." if not self.batch_running else
                "Приоритет у записи и голосового помощника." if not idle else "")
        wait = wait if pending and not self.batch_active else ""
        if wait != self.batch_wait:
            self.batch_wait = wait
            self._batch_emit()
        if self.batch_active:
            self.batch_active["seconds"] = round(now - self.batch_active["since"], 1)
            self._batch_emit()
        if self.batch_active or not self.batch_running or not idle:
            return
        try:
            task = self.batch.claim()
            if task:
                self.batch_rows = self.batch.public()
                self._start_batch(task)
        except (RuntimeError, ValueError, OSError) as exc:
            self.batch_running = False
            self.error = _safe_error(exc)
            self._emit()

    def _queue_binding(self, config, engine, with_terms, track, detail, settings):
        stt = self._prepare_stt(config, engine, with_terms=with_terms)
        llm = self._llm_config(config)
        # Persist only a digest of routing and model settings, never endpoints or keys.
        return workflow.content_signature(track, detail, with_terms, stt, llm, settings)

    def _queue_workflow_request(self, action, data, lib, config):
        if data.get("confirmed") is not True:
            raise RuntimeError("Подтвердите выбранные сервисы обработки.")
        key = data.get("id")
        meta = lib.read(key)
        if meta["status"] not in ("ready", "recovered"):
            raise RuntimeError("Сначала завершите запись или восстановите встречу.")
        if action == "processMeeting":
            track, detail = data.get("track", "mix"), data.get("detail", "standard")
            with_terms = data.get("withTerms") is True
        else:
            stored = meta.get("workflow")
            if not stored:
                raise RuntimeError("У встречи ещё нет сохранённых этапов.")
            track, detail, with_terms = (stored[key] for key in ("track", "detail", "withTerms"))
        stage = data.get("stage", "")
        if (track != "mix" and track not in meta["tracks"] or detail not in ("brief", "standard", "detailed")
                or action == "retryProcessing" and stage not in workflow.STAGES):
            raise ValueError()
        settings = self.options.public()
        binding = self._queue_binding(config, settings["engine"], with_terms, track, detail, settings)
        # A request queued against an old review must not approve a later review.
        stamp = (lib.path(key) / "meeting.json").stat().st_mtime_ns if action != "processMeeting" else None
        payload = dict(track=track, detail=detail, withTerms=with_terms, stage=stage, confirmed=True, stamp=stamp)
        self.batch.enqueue(action, meta["title"], payload, binding, key)

    def _queue_action(self, action, data, lib, config):
        if action == "queueRun":
            self.batch_running = data.get("enabled") is True
        elif action == "queueAdd":
            kind = data.get("kind")
            if kind in WORKFLOWS:
                self._queue_workflow_request(kind, data, lib, config)
            elif kind == "memory":
                if not lib.root.is_dir() or not any(lib.root.iterdir()):
                    raise RuntimeError("В библиотеке ещё нет совещаний.")
                self.batch.enqueue("memory", "Индекс памяти", {}, "")
            elif kind == "import":
                fmt = data.get("format", "wav")
                if fmt not in ("wav", "flac") or (fmt == "flac" and not self.codecs["flac"]):
                    raise RuntimeError("Формат записи недоступен.")
                name, _ = QFileDialog.getOpenFileName(self.backend.parent(), "Импорт в очередь", "",
                                                      "Медиа (*.wav *.mp3 *.m4a *.flac *.mp4)")
                if name:
                    source = Path(name)
                    media.check_local_audio(source)
                    stat = source.stat()
                    title = str(data.get("title") or source.stem).strip()[:180]
                    self.batch.enqueue("import", title, {"file": str(source), "format": fmt,
                                                          "stamp": [stat.st_size, stat.st_mtime_ns]}, "")
            else:
                raise ValueError()
        elif action == "queueCancel" and self.batch_active and self.batch_active["id"] == data.get("jobId"):
            self.batch_token.cancel()
        elif action in ("queueRemove", "queueResume", "queueCancel"):
            self.batch.change(data.get("jobId"), action[5:].lower())
        else:
            raise ValueError()
        self.batch_rows = self.batch.public()

    def _start_batch(self, task):
        queue = self.batch
        active = self.batch_active = {"id": task["id"], "meeting": task["meeting"],
                                      "since": time.monotonic(), "seconds": 0, "stage": "", "message": "Готовлю задачу",
                                      "engine": "", "waiting": False, "progress": None}
        lib, config, kind, query = self.lib, dict(self.backend.settings), task["kind"], self.query
        data = task["payload"]
        token = self.batch_token = CancellationToken()
        ready = self._batch_idle
        owner = weakref.ref(self)
        self._batch_emit()

        def send(**event):
            bridge = owner()
            if bridge:
                try:
                    bridge.batch_event.emit(active, event)
                except RuntimeError:
                    pass

        stage_name = ""
        engines = {"import": "Декодирование аудио", "memory": "SQLite"}

        def wait_for_foreground():
            announced = False
            while not ready.wait(.15):
                token.check()
                if not announced:
                    send(message="Приоритет у записи и голосового помощника.", waiting=True)
                    announced = True
            token.check()
            return announced

        def before(stage):
            nonlocal stage_name
            stage_name = stage
            send(stage=stage, message=workflow.LABELS[stage], engine=engines.get(stage, ""),
                 waiting=False, progress=None)
            if wait_for_foreground():
                send(message=workflow.LABELS[stage], waiting=False)

        def batch_progress(message):
            wait = message.startswith(("Сервис занят.", "Жду свободную VRAM"))
            if wait:
                # Do not keep submitting paused background work while the user
                # is speaking, even when the current stage has already started.
                wait_for_foreground()
            changes = {"message": message, "waiting": wait}
            match = re.fullmatch(r"Распознаю речь · (\d{1,3})%", message)
            if stage_name == "transcribe" and match:
                changes["progress"] = min(100, int(match[1]))
            send(**changes)

        try:
            available = self.options.public()
            if kind in WORKFLOWS:
                meta = lib.read(task["meeting"])
                stamp = (lib.path(meta["id"]) / "meeting.json").stat().st_mtime_ns
                if data.get("stamp") is not None and data["stamp"] != stamp and task["seconds"] == 0:
                    raise RuntimeError("Состояние встречи изменилось. Проверьте её и добавьте задачу заново.")
                current = self._queue_binding(config, available["engine"], data["withTerms"], data["track"],
                                              data["detail"], available)
                if current != task["binding"]:
                    raise RuntimeError("Профили обработки изменились. Подтвердите новый запуск.")
                stt = self._prepare_stt(config, available["engine"], with_terms=data["withTerms"])
                engines.update(transcribe=stt.get("stt_model", ""), analyze=self._llm_config(config).get("llm_model", ""),
                               diarize={"nemo": "Nemotron", "sherpa": "Sherpa-ONNX", "pyannote": "Pyannote",
                                        "stt": "STT", "endpoint": available["model"]}.get(available["engine"], ""))
                prepare = self._workflow(kind, data, lib, meta, config, data["track"], queued=True)
            else:
                prepare = None
            vocabulary = [row["term"] for row in self._dictionary() if row["kind"] == "system"]
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            queue.finish("error", _safe_error(exc))
            self._batch_event(active, {"done": True})
            return

        def work():
            nonlocal stage_name
            result = {}
            try:
                token.check()
                if prepare:
                    result = prepare(token, batch_progress, lambda state: send(workflow=state), before)
                elif kind == "import":
                    stage_name = "import"
                    send(stage=stage_name, engine=engines[stage_name], message="Извлекаю аудио и сохраняю копию")
                    source = Path(data["file"])
                    # Completion is idempotent. An already committed copy needs no source.
                    if not (lib.path(task["id"]) / "meeting.json").is_file() or lib.read(task["id"])["status"] != "ready":
                        stat = source.stat()
                        if [stat.st_size, stat.st_mtime_ns] != data["stamp"]:
                            raise RuntimeError("Исходный файл изменился. Выберите его для импорта заново.")
                    saved = _import(lib, task["title"], source, data["format"], token, key=task["id"])
                    result = {"current": saved, "items": lib.search(query), "message": "Аудио импортировано локально"}
                else:
                    stage_name = "memory"
                    send(stage=stage_name, engine=engines[stage_name], message="Обновляю индекс памяти")
                    count = memory.MeetingMemory(lib).refresh(token, vocabulary)
                    result = {"message": f"Индекс обновлён. Встреч обработано: {count}"}
                if result.get("error"):
                    status = "error"
                elif token.event.is_set():
                    status = "cancelled"
                elif result.get("suggestions") or kind in WORKFLOWS and result.get("message", "").startswith("Проверьте"):
                    status = "review"
                else:
                    status = "done"
            except GenerationCancelled:
                status, result = "cancelled", {"message": "Действие отменено"}
            except Exception as exc:
                status, result = "error", {"error": _safe_error(exc)}
            steps = (result.get("current", {}).get("workflow") or {}).get("steps", {})
            stage = next((name for name, item in steps.items()
                          if item["status"] in ("error", "cancelled", "review")), stage_name)
            try:
                queue.finish(status, result.get("error", result.get("message", "")),
                             stage, meeting=result.get("current", {}).get("id", ""), engine=engines.get(stage, ""))
            except (OSError, RuntimeError) as exc:
                result["error"] = _safe_error(exc)
            send(done=True, result=result, query=query)

        threading.Thread(target=work, daemon=True, name="MeetingBatch").start()

    def _batch_event(self, active, event):
        if active is not self.batch_active or self.backend._closed:
            return
        if not event.get("done"):
            active.update(event)
            update = {"queue": self._batch_state()}
            if "workflow" in event and self.current and active["meeting"] == self.current["id"]:
                update["current"] = self.state()["current"]
            self.backend._emit({"library": update})
            return
        self.batch_token = self.batch_active = None
        self.batch_rows = self.batch.public()
        result = event.get("result") or {}
        meta = result.get("current")
        if meta and self.current and self.current["id"] == meta["id"]:
            self.current = meta
            self.suggestions = result.get("suggestions", [])
            self.voice_suggestion = None
        if self.query == event.get("query") and "items" in result:
            self.rows = result["items"]
        self._emit()

    def _run(self, kind, label, work):
        if self.token:
            raise RuntimeError("Дождитесь завершения или отмените текущую операцию.")
        self.stop_preview()
        self._ticket += 1
        serial, owner = self._ticket, weakref.ref(self)
        self.error, self.job, self.message = "", kind, label
        if kind == "assistantMemory":
            self.backend.diagnostics.start_copilot()
        token = self.token = CancellationToken()
        def send(signal, payload):
            obj = owner()
            if obj:
                try:
                    getattr(obj, signal).emit(serial, payload)
                except RuntimeError:
                    pass
        def run():
            try:
                progress = lambda text: send("progress", text)
                if kind == "workflow":
                    result = work(token, progress, lambda state: send("checkpoint", state))
                else:
                    result = work(token, progress)
                    token.check()
            except GenerationCancelled:
                result = {"message": "Действие отменено"}
            except Exception as exc:
                result = {"error": _safe_error(exc)}
            send("finished", result)
        threading.Thread(target=run, daemon=True, name="Meeting-" + kind).start()

    def _receive(self, serial, result):
        if serial != self._ticket or self.backend._closed:
            return
        kind = self.job
        self.job, self.token = "", None
        self.workflow_state = None
        self.message, self.error = result.get("message", ""), result.get("error", "")
        if "calendarPreparation" in result:
            self.calendar_preparation = result["calendarPreparation"]
        if kind == "audioApplications":
            self.application_sources = result.get("audioApplications", [])
        if kind == "liveSpeakers" and self.writer and result.get("meeting") == self.writer.meta["id"]:
            self.live_speakers = result.get("liveSpeakers")
        if self.error and kind != "assistantMemory":
            self.backend.diagnostics.error("meeting")
        if kind == "assistantMemory":
            for identifier, status, reason in result.get("sourceChecks", ()):
                self.live_sources.checked(identifier, status, reason)
            if "hubTools" in result:
                # Changed assignments require a fresh session permission.
                if self.live_sources.hub != result["hubTools"]:
                    self.live_sources.revoke()
                self.live_sources.hub = result["hubTools"]
            self.backend._memory_response(result)
        if "current" in result:
            self.current = result["current"]
            self.answer = None
            self.suggestions = []
            self.voice_suggestion = None
        if "intelligenceReview" in result:
            self._intelligence_review = (self.current, result["intelligenceReview"])
        if "suggestions" in result:
            self.suggestions = result["suggestions"]
        if "voiceSuggestion" in result:
            self.voice_suggestion = result["voiceSuggestion"]
        if "gpuTelemetry" in result:
            self.gpu_telemetry = result["gpuTelemetry"] or {"unavailable": True}
        if "previewMix" in result:
            cache, start, end = result["previewMix"]
            if self.backend.session.audio.running:
                cache.cleanup()
                self.error = "Остановите захват суфлёра перед прослушиванием."
            else:
                self._play_path(Path(cache.name) / "mix.wav", "mix", start, end, cache)
        if "component" in result:
            try:
                self.options.save({"segmentation":result["component"]})
            except (OSError,ValueError,RuntimeError) as exc:
                self.error = _safe_error(exc)
        if "memory" in result:
            self.memory_view = result["memory"]
        if kind == "memoryIndex" and "memory" not in result and self.memory_view is not None:
            try:
                store = memory.MeetingMemory(self.lib)
                self.memory_view["embeddingIndex"] = VectorCache(self.lib).status(store.embeddings(),store.embedding_records())
            except (RuntimeError, ValueError, OSError, sqlite3.Error):
                pass
        if "answer" in result:
            self.answer = result["answer"]
        if "items" in result:
            self.rows = result["items"]
        if kind == "calendarImport":
            self.refresh_calendar()
        if kind in ("import", "compress") and "current" not in result:
            self.rows = self.lib.search(self.query)
        if kind == "assistantMemory":
            self.backend._emit()
        else:
            self._emit()

    def assistant_memory(self, mode, question, *, local_only=False, details=False, lookup="", project=""):
        if not self.lib or self.lib.key != partition(self.backend.settings):
            raise RuntimeError("Выберите библиотеку профиля.")
        store, settings = memory.MeetingMemory(self.lib), self._llm_config(dict(self.backend.settings))
        vocabulary = self._dictionary()
        scope = self.options.scope
        authorized = not local_only and (scope == "personal" or bool(settings.get("_work_gateway") and not uses_hub(settings)))
        if mode == "mixed" and not authorized:
            raise RuntimeError("Для рабочего ответа выберите разрешённое прямое AI-подключение.")

        def work(token, progress):
            store.refresh(token, [row["term"] for row in vocabulary if row["kind"] == "system"])
            return {"assistant": memory_respond(store, settings, scope, mode, question, vocabulary, token, progress,
                                                 llm_allowed=authorized, details=details, lookup=lookup, project=project)}
        self._run("assistantMemory", "Ищу сведения в памяти", work)

    def copilot_tools(self, *, selected=True):
        profile, scope = self.backend.agent.identity()
        snapshot = self.backend.agent.service.store.snapshot(profile, scope)
        return self.live_sources.tools(snapshot, self.backend.settings, selected=selected)

    def dialogue_lookup(self, context, *, enabled, length, focus, workspace=False, project="", intent_override=""):
        settings = dict(self.backend.settings)
        enabled = enabled and copilot.direct_allowed(settings, settings.get("connection_scope"))
        memory_available = enabled and self.lib is not None and self.lib.key == partition(settings)
        if not workspace:
            enabled = memory_available
        access = self.live_sources
        route = ReadRoute(self.backend.agent.service, settings, access, confirmed=False)
        return partial(dialogue_sources.collect, context=context,
                       turns=self.backend.meeting.recent_evidence() if enabled else [],
                       store=memory.MeetingMemory(self.lib) if memory_available else None,
                       vocabulary=self._dictionary() if memory_available else [],
                       access=access, tools=self.copilot_tools() if enabled and not workspace else [], route=route,
                       focus=focus, length=length, enabled=enabled, workspace=workspace,
                       calendar=self.calendar_lookup(), project=project, intent_override=intent_override)

    def calendar_lookup(self):
        lib = self.lib
        settings = self.backend.settings
        if lib is None or lib.key != partition(settings):
            return None
        accounts = self.calendar_sync.store

        def find(question):
            return agenda(CalendarStore(lib).events(accounts.events() if accounts else ()), question)

        return find

    def assistant_calendar(self, question, *, preparation=False, project="", documents=(), documents_requested=False):
        if preparation:
            lib = self.lib
            if lib is None or lib.key != partition(self.backend.settings):
                raise RuntimeError("Локальный календарь этого профиля недоступен.")
            calendar = CalendarStore(lib)
            cached = self.calendar_sync.events()
            vocabulary = self._dictionary()

            def prepare(token, _):
                token.check()
                schedule, entries = agenda(calendar.events(cached), question, project=project, first_only=True)
                parts = [schedule]
                facts = []
                if entries:
                    event = calendar.find(entries[0]["eventId"], cached)
                    store = memory.MeetingMemory(lib)
                    store.refresh(token, [row["term"] for row in vocabulary if row["kind"] == "system"])
                    groups = memory.prepare_event(store, event, token)["groups"]
                    facts = groups["open"] or groups["decisions"]
                    if project:
                        facts = [row for row in facts if not row["project"] or
                                 fold(row["project"]) == fold(project)]
                        if not facts:
                            facts = store.search({"project": project, "unfinished": True}, confirmed=True, limit=8)["items"]
                    facts = memory.merge_evidence(facts)[:4]
                    if facts:
                        parts.append("**Подготовка по памяти**\n\n" + "\n".join(
                            f"- [M{index}] {row['text']}" + (" · Срок: " + row["due"] if row["due"] and row["due"] not in row["text"] else "")
                            + (" · Ответственный: " + row["owner"] if row["owner"] and row["owner"] not in row["text"] else "")
                            + (" · Есть расхождение в источниках" if row.get("conflict_fields") else "")
                            for index, row in enumerate(facts, 1)))
                    else:
                        parts.append("В памяти нет подтверждённых материалов для подготовки к этой встрече.")
                if documents:
                    parts.append("**Выбранные документы**\n\n" + "\n".join(
                        f"- [{row['ref']}] {row['name']} · {row['location']}\n  {row['text'][:320]}"
                        for row in documents[:3]))
                elif documents_requested:
                    parts.append("Нет доступных фрагментов выбранного документа для этого проекта.")
                return {"assistant": {"text": "\n\n".join(parts), "status": "ready" if entries or facts or documents else "unavailable",
                                      "sources": facts, "copilot": True, "copilotSources": entries, "details": True}}

            self._run("assistantMemory", "Проверяю календарь и материалы к встрече", prepare)
            return
        lookup = self.calendar_lookup()
        if not lookup:
            raise RuntimeError("Локальный календарь этого профиля недоступен.")

        def work(token, _):
            token.check()
            text, sources = lookup(question)
            return {"assistant": {"text": text, "status": "ready", "sources": [],
                                  "copilot": True, "copilotSources": sources}}

        self._run("assistantMemory", "Проверяю сохранённый календарь", work)

    def assistant_copilot(self, mode, question, *, details=False, confirmed=False, exact_resource=False, archive=False):
        settings = dict(self.backend.settings)
        if not self.lib or self.lib.key != partition(settings):
            raise RuntimeError("Выберите библиотеку профиля.")
        store = memory.MeetingMemory(self.lib)
        turns = ([{"text": row["quote"], "source": row["source"], "ref": row["id"], "at": row["at"]}
                  for row in self.backend.meeting.intelligence.recent()]
                 if archive else self.backend.meeting.recent_evidence())
        vocabulary = self._dictionary() if mode == "copilot" else []
        _, scope = self.backend.agent.identity()
        access = self.live_sources
        route = ReadRoute(self.backend.agent.service, settings, access, confirmed=confirmed)
        tools = self.copilot_tools()
        if exact_resource:
            operation = "gitlab_issue" if copilot.ISSUE.search(question) else "jira_issue"
            tools = [tool for tool in tools if tool["operation"] == operation]
        focus = access.focus
        routed, _, ambiguous = copilot.resolve(question, turns, focus)
        tasks = [] if mode == "current" or ambiguous else copilot.plan(tools, routed, external_only=mode == "sources")
        if exact_resource and not tasks:
            raise RuntimeError("Для статуса задачи нет разрешённой операции чтения. "
                               "Добавьте подключение в «MCP и Agent Hub» и проверьте доступные инструменты.")
        if mode != "current" and not ambiguous and not confirmed and not access.allows(tasks):
            raise RuntimeError("Подтвердите выбранные источники для этого запроса.")

        def work(token, progress):
            deadline = time.monotonic() + copilot.SEARCH_SECONDS
            memory_ready = True
            if mode == "copilot":
                progress("Проверяю локальную память")
                try:
                    store.refresh(token, [row["term"] for row in vocabulary if row["kind"] == "system"])
                except (RuntimeError, ValueError, OSError, sqlite3.Error):
                    memory_ready = False
            return {"assistant": copilot.respond(mode, question, turns, store, vocabulary, settings,
                                                  scope, route, tools, token, progress, details=details,
                                                  memory_ready=memory_ready, focus=focus, deadline=deadline)}
        self._run("assistantMemory", "Выбираю источники", work)

    def prepare_copilot(self, *, warm=False, sources_only=False):
        profile, scope = self.backend.agent.identity()
        service = self.backend.agent.service
        settings = {**self.backend.settings, "connect_timeout": 4, "llm_timeout": 15}
        stt = self.backend.session.transcription
        tools = [t for t in self.copilot_tools(selected=False) if t["connection_id"] != "paired-hub"]

        def work(token, progress):
            checks = []
            source_checks, assigned = [], []
            if not sources_only:
                progress("Проверяю распознавание")
                health = stt.diagnostic_health(settings)
                checks.append("STT: " + {"health_ok": "доступен по health", "cold": "модель ещё не загружена",
                                          "not_ready": "сервер пока не готов"}.get(health.get("state"),
                                                                                 "доступность не подтверждена"))
            token.check()
            try:
                if not sources_only:
                    progress("Проверяю модель AI")
                    provider = ProviderRegistry().create(settings)
                    models = provider.list_models()
                    visible = any(model.get("id") == settings.get("llm_model") if isinstance(model, dict)
                                  else model == settings.get("llm_model") for model in models)
                    checks.append("AI: " + ("модель в каталоге" if visible else "модель не подтверждена каталогом"))
                    if warm and copilot.direct_allowed(settings, scope):
                        for event in provider.generate("Ответь одним словом: готов.", token=token, tools=(), stream=True):
                            token.check()
                            if event.kind == "text":
                                checks.append("AI: получен первый фрагмент прогрева")
                                break
                    elif warm:
                        checks.append("Прогрев требует разрешённого прямого подключения")
            except (RuntimeError, ValueError, OSError):
                checks.append("AI: проверка не завершилась")
            token.check()
            if settings.get("_hub_link"):
                progress("Проверяю назначения Hub")
                try:
                    assigned = hub_tools(settings, token)
                    source_checks.append(("paired-hub", "ready", "" if assigned else "Нет назначенных поддерживаемых операций чтения"))
                except Exception as exc:
                    token.check()
                    reason = _safe_error(exc)
                    source_checks.append(("paired-hub", "error", reason))
                    checks.append("Hub: каталог недоступен")
            routes = {tool["connection_id"]: tool["connection"] for tool in tools}
            for identifier, label in list(routes.items())[:copilot.MAX_CALLS]:
                token.check()
                progress("Проверяю каталог инструментов")
                try:
                    advertised = service.discover(profile, scope, identifier, token, persist=False, copilot=True)
                    granted = [t for t in tools if t["connection_id"] == identifier]
                    live = {t["name"]: t for t in advertised}
                    matches = sum(t["name"] in live and t["inputSchema"] == live[t["name"]].get("inputSchema")
                                  and live[t["name"]].get("annotations", {}).get("readOnlyHint") is True
                                  for t in granted)
                    checks.append(f"{label}: подтверждено инструментов чтения {matches} из {len(granted)}")
                    source_checks.append((identifier, "ready" if matches else "blocked",
                                          "" if matches else "Схемы или разрешения изменились"))
                except Exception as exc:
                    token.check()
                    checks.append(f"{label}: каталог недоступен")
                    source_checks.append((identifier, "error", _safe_error(exc)))
            if not routes and not assigned:
                checks.append("Подключения: нет разрешённых инструментов")
            elif len(routes) > copilot.MAX_CALLS:
                checks.append("Проверены первые три подключения")
            return {"preparation": checks, "sourceChecks": source_checks, "hubTools": assigned}
        self._run("assistantMemory", "Готовлю помощника", work)

    def stop_preview(self):
        self._played = ""
        self._pending_start = None
        self._preview_end = None
        if self.player:
            self.player.stop()
            self.player.setSource(QUrl())
        if self._preview_cache:
            self._preview_cache.cleanup()
            self._preview_cache = None

    def _media_status(self, status):
        if status == QMediaPlayer.MediaStatus.LoadedMedia and self._pending_start is not None:
            # setPosition() during LoadingMedia is ignored on Windows.
            start, self._pending_start = self._pending_start, None
            self.player.setPosition(start)
            self.player.play()
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._played = ""
            self.backend._emit({"capture": self.meters()})

    def _play_error(self, *_):
        self._pending_start = None
        self._played = ""
        self.error = "Не удалось воспроизвести дорожку. Проверьте аудиофайл и устройство вывода."
        self._emit()

    def _preview_position(self, position):
        if self._preview_end is not None and position >= self._preview_end:
            self.stop_preview()
            self.backend._emit({"capture": self.meters()})

    def preview(self, lib, meta, track, seconds, end=None):
        if self.backend.session.audio.running:
            raise RuntimeError("Остановите захват суфлёра перед прослушиванием.")
        start = round(max(0, min(seconds, meta["duration"])) * 1000)
        stop = round(min(end, meta["duration"]) * 1000) if end is not None else None
        if stop is not None and stop <= start:
            stop = None
        if track != "mix" or len(meta["tracks"]) == 1:
            source = next(iter(meta["tracks"])) if track == "mix" else track
            self._play_path(lib.track(meta, source), source, start, stop)
            return
        if self._preview_cache and self._played == "mix":
            self._play_path(Path(self._preview_cache.name) / "mix.wav", "mix", start, stop)
            return

        def mix(token, _):
            cache = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
            with media.playable(lib, meta, "mix", token) as audio:
                shutil.move(audio, Path(cache.name) / "mix.wav")
                token.check()
            return {"previewMix": (cache, start, stop)}

        self._run("previewMix", "Готовлю общую дорожку", mix)

    def _play_path(self, path, track, start, stop, cache=None):
        if self.player is None:
            self.player = QMediaPlayer(self)
            self.output = QAudioOutput(self)
            self.player.setAudioOutput(self.output)
            self.player.mediaStatusChanged.connect(self._media_status)
            self.player.errorOccurred.connect(self._play_error)
            self.player.positionChanged.connect(self._preview_position)
        if self._played != track:
            self.stop_preview()
            self._played, self._pending_start = track, start
            self._preview_cache = cache
            self._preview_end = stop
            self.player.setSource(QUrl.fromLocalFile(str(path)))
        elif self._pending_start is not None:
            self._pending_start = start
            self._preview_end = stop
        else:
            self._preview_end = stop
            self.player.setPosition(start)
            self.player.play()

    def _finish(self, closing=False):
        writer, self.writer = self.writer, None
        self._recording_title()
        try:
            try:
                try:
                    if writer.live_settings:
                        self.backend.stop_archive_live()
                finally:
                    self.backend.session.audio.detach()
            finally:
                meta = writer.finish()
            if closing:
                return
            if meta["status"] == "failed":
                raise RuntimeError("Запись слишком короткая. Не удалось получить аудио.")
            lib = self.lib
            self.message = "Встреча сохранена. После протокола проверьте решения и поручения в разделе «Память»."
            self.current = meta
            self.query = ""
            if meta["format"] == "flac":
                def compact(token, _):
                    saved = media.compress(lib, meta, token)
                    return dict(current=saved, items=lib.search(), message="Дорожки FLAC проверены и сохранены")
                self._run("compress", "Сжимаю дорожки и проверяю целостность", compact)
        except Exception as exc:
            self.error = _safe_error(exc)
        if not closing:
            self.rows = self.lib.search(self.query)

    def _live_speaker_snapshot(self):
        writer = self.writer
        engine = self.options.options["engine"]
        if not writer or writer.started is None or engine not in ("sherpa", "nemo"):
            raise RuntimeError("Для списка спикеров выберите локальный Sherpa-ONNX или Nemotron в настройках обработки.")
        source = "sys" if "sys" in writer.sources else "mic"
        options = self.options.runtime()
        self.live_speakers = None

        def work(token, progress):
            with tempfile.TemporaryDirectory() as folder:
                audio = Path(folder) / "snapshot.wav"
                at, duration = writer.copy_recent_audio(source, audio)
                tuned = resources.admitted(options, token, progress)
                intervals = diarization.intervals(diarization.run(engine, audio, tuned, token, progress), duration)
            speakers = list(dict.fromkeys(row["speaker"] for row in intervals))
            return {"meeting": writer.meta["id"], "liveSpeakers": {"names": speakers, "source": source,
                    "from": round(at), "to": round(at + duration)}, "message": "Список спикеров обновлён"}

        self._run("liveSpeakers", "Определяю спикеров локально", work)

    def _start_live_preview(self, writer, *, resume=False):
        if not writer.live_settings:
            return
        try:
            self.backend.start_archive_live(writer.live_settings, writer.sources, resume=resume)
        except (RuntimeError, ValueError, OSError):
            self.error = "Live STT не запустился. Запись на диск продолжается."

    def close(self):
        self.calendar_sync.close()
        self._ticket += 1
        if self.token:
            self.token.cancel()
        if self.batch_token:
            self.batch_token.cancel()
        self.stop_preview()
        if self.writer:
            self._finish(closing=True)

    def _workflow(self, action, data, lib, meta, config, track, *, queued=False):
        if data.get("confirmed") is not True:
            raise RuntimeError("Подтвердите выбранные сервисы обработки.")
        stored = meta.get("workflow")
        resume, retry = action == "continueProcessing", data.get("stage", "") if action == "retryProcessing" else ""
        if action != "processMeeting" and not stored:
            raise RuntimeError("Сначала запустите обработку совещания.")
        if action == "retryProcessing" and retry not in workflow.STAGES:
            raise ValueError()
        if resume or retry:
            track, detail, with_terms = stored["track"], stored["detail"], stored["withTerms"]
        else:
            detail, with_terms = data.get("detail", "standard"), data.get("withTerms") is True
        if detail not in ("brief", "standard", "detailed"):
            raise ValueError()
        processor = self.options
        available = processor.public()
        engine = available["engine"]
        stt = self._prepare_stt(config, engine, with_terms=with_terms)
        llm = self._llm_config(config)
        binding = workflow.signature(track, detail, with_terms, stt, llm, available)
        content = workflow.content_signature(track, detail, with_terms, stt, llm, available)
        reuse = bool(stored and (stored["binding"] == binding or stored.get("content_binding") == content))
        if (resume or retry) and not reuse:
            raise RuntimeError("Профили обработки изменились. Подтвердите новый запуск.")
        plan = stored if (resume or retry or reuse) else workflow.plan(track, detail, with_terms, binding)
        plan.setdefault("content_binding", content)
        if not (resume or retry or reuse):
            plan["stt_id"] = stt.get("active_stt_profile_id", "")
        runtime = processor.runtime() if engine == "endpoint" else available
        vocabulary = self._dictionary()
        query = self.query

        def process(token, progress, checkpoint, before=None):
            def announce(stage, run):
                def operation():
                    progress(workflow.LABELS[stage])
                    return run()
                return operation

            def recognize():
                with media.playable(lib, meta, track, token) as audio:
                    rows = transcribe(stt, audio, meta["duration"], token, progress)
                return _transcription_changes(meta, track, rows, engine), [], False

            def speakers():
                if engine not in diarization.ADAPTERS:
                    return {}, [], not meta["diarized"]
                settings = resources.admitted(runtime, token, progress)
                with media.playable(lib, meta, track, token) as audio:
                    turns = diarization.run(engine, audio, settings, token, progress)
                return {"workflow_turns": turns}, [], False

            def align():
                turns = meta.get("workflow_turns")
                if engine not in diarization.ADAPTERS or not turns:
                    return {}, [], ("Спикеры уже размечены сервисом STT." if meta["diarized"]
                                    else "Отдельная разметка спикеров не выбрана.")
                updated = deepcopy(meta)
                diarization.apply_turns(updated, turns, duration=meta["duration"], engine=engine,
                                        overlap_policy=available.get("overlap_policy", "dominant"))
                reason = (False if any(row["speaker"] for row in updated["segments"])
                          else "Уверенно связать реплики со спикерами не удалось.")
                return {k: v for k, v in updated.items() if k != "workflow"}, [], reason

            def dictionary():
                proposals = suggest(meta["segments"], vocabulary, token)
                return {}, proposals, not proposals

            def minutes():
                if uses_hub(llm):
                    return {}, [], "Для отправки расшифровки через Hub запустите анализ отдельно и подтвердите запрос."
                notes = _analyze_saved(lib, meta, llm, detail, token, progress, plan["binding"])
                return {"minutes": notes, "analysis_progress": None}, [], False

            handlers = (recognize, speakers, align, dictionary, minutes)
            operations = {key: announce(key, run) for key, run in zip(workflow.STAGES, handlers)}
            with lock_record(lib.path(meta["id"])):
                result = workflow.run(meta, plan, operations, token=token, save=lib.save,
                                      publish=lambda steps: checkpoint({"steps": steps, "track": track, "detail": detail}),
                                      error_text=_safe_error, retry=retry, resume=resume, before=before)
            return {**result, "current": meta, "items": lib.search(query)}

        if queued:
            return process
        self._run("workflow", "Готовлю обработку встречи", process)

    def _memory(self, action, data, lib, config):
        store = memory.MeetingMemory(lib)
        filters = data.get("filters", {})
        if not isinstance(filters, dict):
            raise ValueError()
        if action == "memorySource":
            meta, ref = store.source(data.get("id"), data.get("ref"))
            self.stop_preview()
            self.current = meta
            self.suggestions = []
            self.memory_seek = {"index": ref["ref"]-1, "at": ref["at"], "nonce": round(time.monotonic()*1000)}
            at = ref["at"]
            if at is not None and data.get("play", True) is not False:
                try:
                    track = meta.get("selection", "mix")
                    self.preview(lib, meta, track if track == "mix" or track in meta["tracks"] else "mix", at)
                except (RuntimeError, ValueError, OSError):
                    self.message = "Реплика открыта. Аудиодорожка недоступна."
            return
        path = None
        if action in ("memoryBackup", "memoryRestore", "memoryExport"):
            if action == "memoryExport" and data.get("period") is True and data.get("confirmed") is not True:
                raise RuntimeError("Проверьте и подтвердите отчёт перед экспортом.")
            if action == "memoryRestore":
                name, _ = QFileDialog.getOpenFileName(self.backend.parent(), "Восстановить память", "", "SQLite (*.sqlite3)")
            else:
                ext = data.get("format") if action == "memoryExport" else "sqlite3"
                if ext not in ("sqlite3", "docx", "md", "txt"):
                    raise ValueError()
                name, _ = QFileDialog.getSaveFileName(self.backend.parent(), "Сохранить память",
                                                       "PySufler-memory." + ext, f"Файл (*.{ext})")
            if not name:
                return
            path = Path(name)
            rollback = (action == "memoryRestore" and path.resolve().parent == lib.root.resolve()
                        and re.fullmatch(r"memory-before-restore-\d+\.sqlite3", path.name))
            if not rollback and path.resolve().is_relative_to(lib.root.parent.resolve()):
                raise RuntimeError("Выберите файл вне рабочего каталога библиотеки.")
        if action == "memoryAsk":
            config = self._llm_config(config)
            if (self.options.scope == "work" and (not config.get("_work_gateway") or uses_hub(config))):
                raise RuntimeError("Для AI-поиска в рабочей памяти выберите разрешённый прямой рабочий шлюз.")
            if data.get("confirmed") is not True:
                raise RuntimeError("Подтвердите отправку найденных сведений.")
        if action in ("memoryEmbeddingKey", "memoryEmbeddingUnkey"):
            settings = store.embeddings()
            if not settings["url"]:
                raise RuntimeError("Сначала сохраните параметры embeddings.")
            if action == "memoryEmbeddingKey":
                allow_route({**settings, "key": True}, self.options.scope, self._llm_config(config))
                key, ok = QInputDialog.getText(self.backend.parent(), "Ключ embeddings",
                                               "Ключ Windows DPAPI", QLineEdit.Password)
                if not ok or not key.strip():
                    return
            else:
                key = ""
            store.save_embeddings(settings["url"],settings["model"],settings["api"],settings["enabled"],key=key.strip())
        vocabulary = self._dictionary()
        systems = [row["term"] for row in vocabulary if row["kind"] == "system"]
        attachments = tuple(getattr(getattr(self.backend, "documents", None), "documents", ()))
        extra_sources = []
        if action in ("memoryOverview", "memoryExport") and not data.get("period"):
            selected = data.get("documents", [])
            if not isinstance(selected, list) or len(selected) > 8 or any(not isinstance(key, str) for key in selected):
                raise ValueError()
            for doc in attachments:
                if doc.id in selected and doc.passages:
                    for part in doc.passages[:2]:
                        extra_sources.append({"name": doc.name, "location": part.location, "text": part.text[:750],
                                              "kind": "document"})
            if data.get("includeMcp") is True:
                current = self.backend.state.get("memoryAnswer") or {}
                for part in current.get("copilotSources", ())[:8]:
                    if part.get("kind") == "external" and part.get("text"):
                        extra_sources.append({"name": part.get("title", "MCP")[:240], "location": part.get("ref", "MCP"),
                                              "text": part["text"][:750], "kind": "mcp",
                                              "url": part.get("url") if str(part.get("url") or "").startswith("https://") else None})

        def operate(token, progress):
            store.refresh(token, systems)
            extra, message = {}, ""
            if action == "memoryUpdate":
                store.update(data.get("id"), data)
            elif action in ("memoryDocument", "memoryUnlinkDocument"):
                if action == "memoryDocument":
                    doc = next((doc for doc in attachments if doc.id == data.get("document")), None)
                    index = data.get("index")
                    if not doc or type(index) is not int or not 1 <= index <= len(doc.passages):
                        raise RuntimeError("Выберите фрагмент вложения из этого разговора.")
                    part = doc.passages[index-1]
                    citation = {"name": doc.name[:240], "location": part.location[:200], "text": part.text[:1500]}
                else:
                    citation = data.get("document")
                store.link_document(data.get("id"), data.get("revision"), citation,
                                    remove=action == "memoryUnlinkDocument")
                message = "Связь с документом сохранена" if action == "memoryDocument" else "Связь с документом удалена"
            elif action == "memoryOwner":
                store.set_owner(data.get("owner"))
            elif action == "memoryEmbeddings":
                route = embedding_settings(data.get("url",""),data.get("model",""),data.get("api","ollama"),
                                           data.get("enabled") is True)
                if route["model"]:
                    allow_route(route, self.options.scope, self._llm_config(config))
                store.save_embeddings(route["url"],route["model"],route["api"],route["enabled"])
                message = "Настройки поиска сохранены"
            elif action in ("memoryEmbeddingKey","memoryEmbeddingUnkey"):
                message = "Учётные данные embeddings обновлены"
            elif action == "memoryEmbeddingProbe":
                settings = store.embeddings(private=True)
                if not settings["model"]:
                    raise RuntimeError("Сначала сохраните модель embeddings.")
                allow_route(settings, self.options.scope, self._llm_config(config))
                message = f"Embeddings доступны · размерность {embedding_probe(settings, token)}"
            elif action == "memoryEmbeddingIndex":
                settings = store.embeddings(private=True)
                if data.get("confirmed") is not True or not settings["enabled"]:
                    raise RuntimeError("Включите embeddings и подтвердите индексацию библиотеки.")
                allow_route(settings, self.options.scope, self._llm_config(config))
                summary = embedding_index(settings,store.embedding_records(),token,VectorCache(lib),progress)
                message = f"Embeddings · {summary['indexed']} из {summary['total']}"
            elif action == "memoryRelated":
                extra["detail"] = {"id": data.get("id"), **store.related(data.get("id"))}
            elif action == "memorySupersede":
                if data.get("confirmed") is not True:
                    raise RuntimeError("Подтвердите связь записей.")
                store.supersede(data.get("earlier"), data.get("later"))
            elif action == "memoryAsk":
                progress("Проверяю релевантные подтверждённые записи")
                question = memory._text(data.get("question", ""), 1000)
                if not question:
                    raise ValueError()
                started = time.perf_counter()
                candidates = store.candidates(filters, question, vocabulary)
                local = store.candidates(filters, question, vocabulary, confirmed=False)
                retrieval_ms = round((time.perf_counter() - started) * 1000)
                intent, _ = memory.memory_query.natural_filters(filters, question)
                answer = ({"text": "Для проверки расхождений показаны обе версии.",
                           "items": candidates, "status": "local"}
                          if intent == "conflicts" else memory.answer(config, question, candidates, token))
                extra["answer"] = {**answer, "local": local, "retrievalMs": retrieval_ms}
            elif action == "memorySemantic":
                query = memory._text(filters.get("query", ""), 500)
                settings = store.embeddings(private=True)
                if data.get("confirmed") is not True or not query or not settings["enabled"]:
                    raise RuntimeError("Настройте и подтвердите поиск по смыслу.")
                allow_route(settings, self.options.scope, self._llm_config(config))
                lexical = store.search(filters, limit=16, vocabulary=vocabulary)["items"]
                issue = issue_id(query)
                pool_filters = {**filters, "query": "", "offset": 0}
                if issue:
                    if not filters.get("task"):
                        pool_filters["task"] = issue[0]
                    elif filters["task"].casefold() != issue[0].casefold():
                        pool_filters["task"] = "нет совпадения"
                pool = store.embedding_records(pool_filters)
                try:
                    started = time.perf_counter()
                    found = hybrid_rank(settings, query, lexical, pool, token, cache=VectorCache(lib)) if pool else lexical
                    extra["answer"] = {"text": "Результаты полнотекстового поиска и поиска по смыслу.",
                                       "items": found, "status": "semantic", "local": lexical,
                                       "elapsedMs": round((time.perf_counter() - started) * 1000)}
                except (RuntimeError, ValueError, KeyError, TypeError):
                    extra["answer"] = {"text": "Embeddings недоступны. Показаны результаты полнотекстового поиска.",
                                       "items": [], "status": "semantic_unavailable", "local": lexical}
            elif action in ("memoryOverview", "memoryReport", "memoryExport"):
                period = action == "memoryReport" or data.get("period") is True
                overview = memory.prepare(store, filters, vocabulary, report=period)
                if period:
                    extra["report"] = {"groups": overview, "period": report_period(filters)}
                else:
                    extra["overview"] = overview
                    extra["counts"] = memory.overview_counts(store, filters, vocabulary)
                    extra["preparationSources"] = extra_sources
                if action == "memoryExport":
                    reviewed = data.get("reviewed") if period else None
                    if period and (not isinstance(reviewed, dict) or len(reviewed) > 600
                                   or any(type(rev) is not int for rev in reviewed.values())):
                        raise RuntimeError("Проверьте состав отчёта перед экспортом.")
                    export_report(path, data["format"], overview, filters, period=period, reviewed=reviewed,
                                  comment=memory._text(data.get("comment", ""), 4000) if period else "",
                                  additional=extra_sources)
                    message = "Отчёт сохранён" if period else "Сводка сохранена"
            elif action == "memoryBackup":
                store.backup(path)
                message = "Копия индекса сохранена"
            elif action == "memoryRestore":
                if data.get("confirmed") is not True:
                    raise RuntimeError("Подтвердите восстановление памяти.")
                backup = store.path.with_name("memory-before-restore-" + str(time.time_ns()) + ".sqlite3")
                store.backup(backup)
                store.restore(path)
                store.refresh(token, systems)
                message = "Память восстановлена. Перед заменой сохранена отдельная копия."
            elif action != "memorySearch":
                raise ValueError()
            if data.get("view") == "overview" and "overview" not in extra:
                extra["overview"] = memory.prepare(store, filters, vocabulary)
                extra["counts"] = memory.overview_counts(store, filters, vocabulary)
            if data.get("view") == "report" and "report" not in extra:
                extra["report"] = {"groups": memory.prepare(store, filters, vocabulary, report=True),
                                   "period": report_period(filters)}
            route = store.embeddings()
            status = VectorCache(lib).status(route,store.embedding_records()) if route["model"] else None
            intent, parsed = memory.memory_query.natural_filters(filters, memory._text(filters.get("query", ""), 500))
            found = store.search(filters, vocabulary=vocabulary) if not intent or action != "memorySearch" else {
                **store.search({**filters, "query": ""}, limit=1, vocabulary=vocabulary),
                "items": store.knowledge_rows(intent, parsed, vocabulary, confirmed=intent != "discussion"),
                "more": False,
            }
            if intent and action == "memorySearch":
                message = "Локальный поиск по источникам" if found["items"] else "По запросу нет подтверждённых сведений"
            return {"memory": {**found, "embeddings": route,"embeddingIndex":status, **extra}, "message": message}
        self._run("memoryIndex" if action=="memoryEmbeddingIndex" else "memory", "Обновляю память встреч", operate)

    def dispatch(self, action, data):
        if not self.lib or self.lib.key != partition(self.backend.settings):
            raise RuntimeError("Библиотека текущего профиля недоступна.")
        lib = self.lib
        config = dict(self.backend.settings)
        capture = self.backend.session.audio
        if action == "dismissNotice":
            self.message = self.error = ""
            return
        if action not in ("cancel", "stopPreview") and not self.token:
            self.notice_scope = "memory" if action.startswith("memory") and action != "memorySource" else "meetings"
        if action.startswith("queue"):
            self._queue_action(action, data, lib, config)
            return
        if action.startswith("calendarSync"):
            self.calendar_sync.action(action, data)
            return
        if action == "resourceProbe":
            if self.token:
                raise RuntimeError("Дождитесь завершения текущего действия.")
            self._run("resourceProbe", "Проверяю локальную видеокарту",
                      lambda token, _: {"gpuTelemetry": resources.local_gpu(), "message": "Проверка видеокарты завершена"})
            return
        if action == "cancel":
            if self.token:
                self.token.cancel()
                self.message = "Отменяю операцию…"
            return
        if action == "stopPreview":
            self.stop_preview()
            return
        if self.token and not (self.writer and action in ("pause", "resume", "finish")):
            raise RuntimeError("Дождитесь завершения операции.")
        self.message = self.error = ""
        if self.writer:
            if action == "pause":
                try:
                    if self.writer.live_settings:
                        self.backend.stop_archive_live()
                finally:
                    capture.detach()
                self.message = "Запись встречи на паузе"
            elif action == "resume":
                if self.writer.started is None:
                    capture.attach(self.writer, config)
                    self._start_live_preview(self.writer, resume=True)
                self.message = "Идёт запись на диск"
            elif action == "finish":
                self._finish()
            elif action == "liveSpeakers":
                self._live_speaker_snapshot()
            elif action == "smartAsk":
                if not self.writer.live_settings:
                    raise RuntimeError("Оперативная расшифровка этой встречи не включена.")
                self.backend.ask_archive(data)
            elif action != "refresh":
                raise RuntimeError("Сначала завершите запись встречи.")
            if action in ("pause", "resume"):
                self._recording_title()
            return
        if action.startswith("memory"):
            self._memory(action, data, lib, config)
            return
        if action.startswith("calendar"):
            store = CalendarStore(lib)
            if action in ("calendarPrepare", "calendarPrepareAI"):
                event = store.find(data.get("id"), self.calendar_sync.events())
                ai = action == "calendarPrepareAI"
                if ai and (data.get("confirmed") is not True
                           or data.get("profileId") != config.get("active_profile_id")
                           or not config.get("llm_model") or data.get("model") != config["llm_model"]):
                    raise RuntimeError("Подтвердите отправку в текущую модель активного профиля.")
                if not ai:
                    self.calendar_preparation = None
                systems = [row["term"] for row in self._dictionary() if row["kind"] == "system"]

                def prepare(token, _):
                    index = memory.MeetingMemory(lib)
                    index.refresh(token, systems)
                    result = memory.prepare_event(index, event, token)
                    if ai:
                        groups = result["groups"]
                        candidates = [row for key in ("decisions", "open", "blockers", "questions", "conflicts")
                                      for row in groups[key]]
                        unique = list({row["id"]: row for row in candidates}.values())
                        result["ai"] = memory.answer(config, "Что уточнить перед встречей «" + event.title + "»?", unique, token)
                    return {"calendarPreparation": result}

                self._run("calendarPrepare", "Подбираю материалы в памяти встреч", prepare)
            elif action == "calendarImport":
                file, _ = QFileDialog.getOpenFileName(self.backend.parent(), "Импорт календаря",
                                                       "", "Календарь iCalendar (*.ics)")
                if file:
                    def read_ics(token, _):
                        count = store.import_file(Path(file), token)
                        return {"message": f"Событий в импортированном календаре · {count}"}
                    self._run("calendarImport", "Читаю локальный файл ICS", read_ics)
            elif action == "calendarOpen":
                if data.get("confirmed") is not True:
                    raise RuntimeError("Подтвердите открытие ссылки в браузере.")
                event = store.find(data.get("id"), self.calendar_sync.events())
                link = conference_url(event.url)
                url = QUrl(link, QUrl.ParsingMode.StrictMode)
                if not link or not url.isValid() or not QDesktopServices.openUrl(url):
                    raise RuntimeError("Не удалось открыть ссылку конференции.")
            elif action == "calendarClear":
                if data.get("confirmed") is not True:
                    raise RuntimeError("Подтвердите очистку импортированного календаря.")
                store.clear()
                self.refresh_calendar()
            else:
                raise RuntimeError("Неизвестное действие календаря.")
            return
        if action == "audioApplications":
            self._run("audioApplications", "Ищу приложения со звуком",
                      lambda token, _: {"audioApplications": application_audio.discover()})
            return
        if action == "downloadSegmentation":
            if data.get("confirmed") is not True:
                raise RuntimeError("Подтвердите загрузку модели.")
            def work(token,progress):
                path = download_segmentation(self.backend.profiles.path.parent,token,progress)
                return {"component":str(path),"message":"Модель сегментации загружена и проверена."}
            self._run("component","Загружаю модель сегментации",work)
            return
        fmt = data.get("format", "wav")
        if fmt not in ("wav", "flac") or (fmt == "flac" and not self.codecs["flac"]):
            raise RuntimeError("Формат записи недоступен.")
        if action == "start":
            if self.backend.sample_recorder.active:
                raise RuntimeError("Завершите запись голосового образца.")
            self.stop_preview()
            sources = [k for k in ("mic", "sys") if data.get(k) is True]
            live_settings = None
            if data.get("live") is True:
                if data.get("liveConfirmed") is not True:
                    raise RuntimeError("Подтвердите отправку звука выбранному сервису Live STT.")
                if capture.running or self.backend.session.is_generating:
                    raise RuntimeError("Остановите суфлёр или завершите текущий ответ перед Live STT встречи.")
                live_settings = self._prepare_stt(config, "")
                if (live_settings.get("stt_processing_mode") != "live" or
                        live_settings.get("stt_api_type") == "idp" or live_settings.get("stt_full_repass")):
                    raise RuntimeError("Выберите профиль Live STT без второго прохода. Итоговый файл обрабатывается отдельно.")
            source_id = data.get("application")
            source = None
            if source_id is not None:
                source = next((row for row in self.application_sources if row["id"] == source_id), None)
                if not source or "sys" not in sources or not application_audio.supported():
                    raise RuntimeError("Обновите список и выберите приложение для дорожки SYS.")
            title = data.get("title", "")
            event = (CalendarStore(lib).find(data["calendarEvent"], self.calendar_sync.events())
                     if data.get("calendarEvent") else None)
            writer = Recorder(lib, title or (event.title if event else ""), sources, fmt,
                              calendar=event.public() if event else None)
            writer.live_settings = live_settings
            if source:
                writer.application, writer.application_name = source["id"], source["name"]
            try:
                capture.attach(writer, config)
            except Exception:
                writer.finish()
                raise
            self.writer = writer
            self.live_speakers = None
            self._recording_title()
            self.current = self.answer = None
            self.message = "Идёт запись на диск"
            self._start_live_preview(writer)
            return
        if action == "folder":
            path = QFileDialog.getExistingDirectory(self.backend.parent(), "Где хранить встречи", str(lib.parent))
            if not path:
                return
            lib.choose(path)
            self.reset()
            lib = self.lib
            self.message = "Предыдущие файлы остались в исходном каталоге."
            action = "refresh"
        if action in ("refresh", "search"):
            if action == "search":
                self.query = str(data.get("query", "")).strip()
            query = self.query
            label = self.message
            self._run("search", "Ищу встречи", lambda token, _: {"items": lib.search(query), "message": label})
            return
        if action in ("processing", "chooseModel", "chooseModelFolder", "chooseDiarizationFiles",
                      "dictionarySave", "dictionaryImport", "dictionaryExport"):
            self._preferences(action, data)
            return
        if action == "import":
            file, _ = QFileDialog.getOpenFileName(self.backend.parent(), "Импорт встречи", "",
                                                   "Медиа (*.wav *.mp3 *.m4a *.flac *.mp4)")
            if not file:
                return
            source = Path(file)
            title = str(data.get("title") or source.stem)
            self.query = ""
            def load(token, _):
                meta = _import(lib, title, source, fmt, token)
                return dict(current=meta, items=lib.search(), message="Аудио импортировано локально")
            self._run("import", "Извлекаю аудио и сохраняю копию", load)
            return
        if action == "ask":
            keys = data.get("ids")
            if not isinstance(keys, list) or not 1 <= len(keys) <= 20 or not all(isinstance(k, str) for k in keys):
                raise RuntimeError("Выберите от одной до двадцати встреч.")
            if data.get("confirmed") is not True:
                raise RuntimeError("Подтвердите отправку выбранных расшифровок.")
            question = str(data.get("question", "")).strip()
            if not question or len(question) > 2500:
                raise RuntimeError("Задайте вопрос длиной до 2500 символов.")
            self.answer = None
            config = self._llm_config(config)
            def inquire(token, _):
                meetings = [lib.read(k) for k in dict.fromkeys(keys)]
                return dict(answer=ask(config, meetings, question, token), message="Ответ получен")
            self._run("ask", "Ищу ответ по выбранным встречам", inquire)
            return
        if action == "clear":
            self.stop_preview()
            self.current = self.answer = None
            self.suggestions = []
            self.voice_suggestion = None
            return
        key = data.get("id")
        # The open item was already validated for this profile. preview() still
        # checks the file and its owner on every access, including further seeks.
        if action == "play" and self.current and self.current["id"] == key:
            meta = self.current
        else:
            meta = lib.read(key)
        query = self.query
        if action == "recover":
            def fix(token, _):
                token.check()
                return dict(current=lib.recover(key), items=lib.search(query), message="Аудио восстановлено")
            self._run("recover", "Проверяю дорожки", fix)
            return
        if meta["status"] not in ("ready", "recovered"):
            raise RuntimeError("Восстановите незавершённую запись.")
        if action == "open":
            self.stop_preview()
            self.current = meta
            self.memory_seek = None
            self.suggestions = []
            saved_workflow = meta.get("workflow") or {}
            if saved_workflow.get("steps", {}).get("dictionary", {}).get("status") == "review":
                stt_id = saved_workflow.get("stt_id")
                vocabulary = self.options.dictionary(stt_id) if stt_id is not None else self._dictionary()

                def restore_review(token, _):
                    return {"suggestions": suggest(meta["segments"], vocabulary, token),
                            "message": "Проверьте словарные правки и продолжите обработку."}

                self._run("suggest", "Восстанавливаю словарные правки", restore_review)
            return
        if action == "delete":
            if data.get("confirmed") is not True:
                raise RuntimeError("Подтвердите удаление встречи из библиотеки.")
            def discard(token, _):
                token.check()
                lib.discard(key)
                memory.MeetingMemory(lib).refresh(token)
                return {"current": None, "items": lib.search(query), "memory": None, "message": "Встреча удалена из библиотеки"}
            self._run("delete", "Удаляю встречу из библиотеки", discard)
            return
        if not self.current or self.current["id"] != key:
            raise RuntimeError("Снова откройте выбранную встречу.")
        if action in ("intelligenceReview", "intelligencePublish"):
            if not meta["segments"]:
                raise RuntimeError("Для итоговой сводки сначала получите расшифровку.")
            if action == "intelligencePublish" and data.get("confirmed") is not True:
                raise RuntimeError("Подтвердите добавление выбранных сведений в память.")
            vocabulary = [row["term"] for row in self._dictionary() if row["kind"] == "system"]

            def review(token, _):
                token.check()
                if action == "intelligencePublish":
                    with lock_record(lib.path(key)):
                        current = lib.read(key)
                        selected = data.get("ids")
                        choices = {row["id"] for row in archived_events(current) if row["kind"] in MEMORY_KINDS}
                        if not isinstance(selected, list) or not 1 <= len(selected) <= 320 or any(
                                not isinstance(item, str) or item not in choices for item in selected):
                            raise RuntimeError("Сведения изменились. Обновите сводку и проверьте реплики.")
                        current["intelligence_approved"] = sorted(set(current.get("intelligence_approved", ())) | set(selected))
                        token.check()
                        lib.save(current)
                    memory.MeetingMemory(lib).refresh(token, vocabulary)
                else:
                    current = meta
                return {"current": current, "intelligenceReview": archived_events(current),
                        "message": "Выбранные сведения добавлены в память" if action == "intelligencePublish" else ""}

            self._run("intelligenceReview", "Проверяю исходные реплики", review)
            return
        track = data.get("track", "mix")
        if track != "mix" and track not in meta["tracks"]:
            raise ValueError()
        if action == "play":
            index = data.get("excerpt")
            if index is None:
                self.preview(lib, meta, track, float(data.get("at", 0)))
            else:
                if type(index) is not int or not 0 <= index < len(meta["segments"]):
                    raise ValueError()
                row = meta["segments"][index]
                self.preview(lib, meta, track, row.get("start") if row.get("start") is not None else row["at"],
                             row.get("end"))
            return
        if action in ("voiceEnroll", "voiceRemove", "voiceMatch", "voiceDismiss", "voiceApply"):
            self._voice_action(action, data, lib, meta)
            return
        if action in ("processMeeting", "continueProcessing", "retryProcessing"):
            self._workflow(action, data, lib, meta, config, track)
            return
        if action == "edit":
            with lock_record(lib.path(key)):
                _edit(meta, data)
                lib.save(meta)
            self.current, self.answer = meta, None
            self.suggestions = []
            self.voice_suggestion = None
            self.message = "Изменения сохранены"
            self.rows = lib.search(query)
            return
        if action in ("renameSpeaker", "splitSpeaker", "undoSpeaker"):
            with lock_record(lib.path(key)):
                if action == "splitSpeaker":
                    speakers.split(meta, data.get("source"), data.get("target"), data.get("indices"))
                elif action == "undoSpeaker":
                    speakers.undo(meta)
                else:
                    source = data.get("source")
                    indices = [i for i, row in enumerate(meta["segments"])
                               if row["speaker"] == source or source in row.get("overlap", ())
                               or any(word.get("speaker") == source or source in word.get("overlap", ())
                                      for word in row.get("words", ()))]
                    meta["speaker_undo"] = speakers.snapshot(meta, indices)
                    diarization.rename_speakers(meta, source, data.get("target"))
                meta["minutes"] = None
                if meta.get("workflow"):
                    meta["workflow"]["steps"]["analyze"] = {"status": "pending"}
                lib.save(meta)
            self.current = meta
            self.answer = None
            self.suggestions = []
            self.voice_suggestion = None
            self.rows = lib.search(query)
            self.message = "Спикеры обновлены"
            return
        if action == "suggest":
            vocabulary = self._dictionary()
            def propose(token, _):
                result = suggest(meta["segments"], vocabulary, token)
                return {"suggestions": result, "message": "Проверьте варианты словаря" if result else "Совпадений со словарём нет"}
            self._run("suggest", "Ищу термины", propose)
            return
        if action == "acceptTerm":
            index = data.get("index")
            item = next((i for i in self.suggestions if i["index"] == index), None)
            if item is None or meta["segments"][index]["text"] != item["before"]:
                raise RuntimeError("Текст изменился. Найдите варианты заново.")
            with lock_record(lib.path(key)):
                _edit(meta, {"changes": {index: {"text": item["after"]}}})
                lib.save(meta)
            self.current = meta
            self.suggestions = [i for i in self.suggestions if i["index"] != index]
            self.message = "Правка подтверждена. Исходный текст сохранён"
            return
        if action == "speakMinutes":
            if not meta["minutes"] or data.get("confirmed") is not True:
                raise RuntimeError("Подтвердите озвучивание готового протокола.")
            store = self.backend.speech_profiles
            name = self.options.options["tts"] or store.active
            if name not in store.profiles:
                raise RuntimeError("Выбранный голосовой профиль недоступен.")
            self.backend._speak(meta["minutes"]["summary"], answer=True, profile=store.profiles[name])
            self.message = "Краткое содержание в очереди озвучивания"
            return
        if action == "export":
            kind = data.get("kind")
            ext = data.get("ext")
            if ext not in ("docx", "md", "json", "txt", "srt", "vtt", "wav", "flac", "mp4"):
                raise ValueError()
            label = {"audio": "Аудио", "minutes": "Протокол", "transcript": "Расшифровка",
                     "original": "Исходная расшифровка"}[kind]
            basename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", meta["title"])[:90]
            dest, _ = QFileDialog.getSaveFileName(self.backend.parent(), "Экспорт встречи",
                                                  f"{basename} — {label}.{ext}", f"{ext.upper()} (*.{ext})")
            if not dest:
                return
            if kind == "original":
                meta = {**meta, "segments": meta.get("initial_segments", meta.get("source_segments", meta["segments"])),
                        "diarized": False, "speaker_turns": []}
                meta.pop("source_segments", None)
                meta.pop("initial_segments", None)
                kind = "transcript"
            def publish(token, _):
                _export(lib, meta, kind, ext, track, Path(dest), token)
                return {"message": "Сохранено в файл " + Path(dest).name}
            self._run("export", "Сохраняю файл", publish)
            return
        if action not in ("transcribe", "analyze", "diarize") or data.get("confirmed") is not True:
            raise RuntimeError("Подтвердите выбранную операцию.")
        opts = self.options.runtime() if action == "diarize" else self.options.public()
        engine = opts["engine"]
        if action == "transcribe":
            config = self._prepare_stt(config, engine, with_terms=data.get("withTerms") is True)
        if action == "diarize" and (engine not in diarization.ADAPTERS or not meta["segments"]):
            raise RuntimeError("Выберите отдельный движок и получите расшифровку.")
        if action == "diarize" and track != meta.get("selection", track):
            raise RuntimeError("Для диаризации выберите дорожку исходной расшифровки.")
        if action == "analyze":
            config = self._llm_config(config)
        def process(token, progress):
            with lock_record(lib.path(key)):
                if action == "transcribe":
                    with media.playable(lib, meta, track, token) as audio:
                        rows = transcribe(config, audio, meta["duration"], token, progress)
                    meta.update(_transcription_changes(meta, track, rows, engine))
                    label = "Расшифровка готова"
                elif action == "diarize":
                    with media.playable(lib, meta, track, token) as audio:
                        turns = diarization.run(engine, audio, resources.admitted(opts, token, progress), token, progress)
                    diarization.apply_turns(meta, turns, duration=meta["duration"], engine=engine,
                                            overlap_policy=opts["overlap_policy"])
                    label = ("Спикеры размечены" if any(r["start"] is not None for r in meta["source_segments"])
                             else "Интервалы спикеров готовы. Для привязки текста нужны временные метки STT.")
                else:
                    detail = data.get("detail", "standard")
                    binding = workflow.signature(track, detail, False, {}, config, {})
                    notes = _analyze_saved(lib, meta, config, detail, token, progress, binding)
                    meta.update(minutes=notes, analysis_progress=None)
                    label = "Протокол готов"
                token.check()
                meta.pop("workflow", None)
                lib.save(meta)
            return dict(current=meta, items=lib.search(query), message=label)
        self._run(action, {"transcribe": "Распознаю речь", "diarize": "Определяю спикеров",
                           "analyze": "Готовлю протокол"}[action], process)
