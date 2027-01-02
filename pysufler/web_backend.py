"""Allowlisted QWebChannel application API. Credentials never cross this boundary."""

import copy
import json
import re
import threading
import time
import uuid
import weakref
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from urllib.parse import urlsplit, urlunsplit
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QTimer, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QLineEdit

import config_manager as config
from .capabilities import CapabilityChecker
from .history import HistoryStore
from .startup_timing import mark
from .app_info import build_info
from .diagnostics import diagnostic_event, SessionDiagnostics
from .meeting_store import atomic_json
from .profiles import PROFILE_KEYS, ProfileStore, save_global_settings
from . import gateway
from .gateway_dialog import GatewayDialog
from .providers import ProviderRegistry, uses_hub
from .memory_query import fold, follow_up, project_names, project_scope
from .provider_errors import ProviderError
from .model_catalog import CHAT_KINDS, NON_CHAT, catalog, chat_ids, profile_catalog, selected_kind
mark("backend-audio-import-start")
from .session import SessionController
from .streaming import CancellationToken, GenerationCancelled
from .stt_profiles import SttProfileStore, STT_PROFILE_KEYS, has_separate_live, idp_headers, live_route, review_question, validate_idp_url
from .tinyasr_local import LOCAL, RECOGNIZER, verify_model
from . import tinyasr_models
from .shared_capture import SharedCapture
from .meeting_bridge import MeetingBridge
from .transcription import retry_status, STTBusyError
mark("backend-audio-and-meeting-imported")
from .agent_bridge import AgentBridge
from .agent_answers import AgentAnswerService
from .update_bridge import UpdateBridge
from .document_bridge import DocumentBridge
from .meeting import MeetingContext
from .echo import PlaybackEcho
from .speech import SpeechProfile, SpeechProfiles, SpeechService, TEST_TEXT, available_voices, output_devices
from .voice_samples import MAX_SECONDS, SampleRecorder
from .xtts_tunnel import HomeTunnel, OWNER_URL, DEMO_URL
from . import dialogue, dialogue_sources, expressive, oral, pronunciation
from .stt_corrections import compile_rules, review as review_stt
from .pronunciation_store import PronunciationStore
from . import copilot
from .meeting_intelligence import task_prefixes
mark("backend-integrations-imported")

GLOBAL_KEYS = {"whisper_url", "language", "input_device", "system_audio_device", "auto_system_loopback",
               "mic_enabled", "system_audio_enabled", "live_transcription", "live_chunk_seconds",
               "save_history", "diagnostic_mode", "hotkey", "buffer_minutes", "chunk_seconds"}
CHECK_FIELDS = ("server", "authorization", "models", "generation", "streaming", "tools")


def connection_state(item):
    if not item or not item["settings"].get("llm_url"):
        return {"state": "unconfigured", "checks": {}}
    return {"state": item.get("availability", "unknown"),
            "checks": {key: value for key, value in item.get("checks", {}).items() if key in CHECK_FIELDS}}


def require_chat(item, name):
    if not item or not item["settings"].get("llm_url") or not name.strip():
        raise RuntimeError("Выберите модель и сохраните профиль перед использованием.")
    if selected_kind(item, name) not in CHAT_KINDS:
        raise RuntimeError(NON_CHAT)


def public_url(value):
    """Never expose legacy URL credentials/query tokens to the renderer."""
    parts = urlsplit(str(value or ""))
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, "", ""))


def contains_secret(value):
    if isinstance(value, dict):
        return any(k.lower() in ("api_key", "apikey", "openai_api_key", "password", "token", "api_key_dpapi")
                   or contains_secret(v) for k, v in value.items())
    return isinstance(value, list) and any(contains_secret(v) for v in value)


class Events(QObject):
    status = Signal(int, str)
    transcript = Signal(int, str, bool)
    source_transcript = Signal(int, str, str, bool, object)
    utterance = Signal(int, str)
    barge = Signal(int, object)
    speech = Signal(str, str)
    voice_catalog = Signal(int, object)
    generation = Signal(int, int, str, object)
    task = Signal(int, str, object)
    stt_result = Signal(int, object)
    stt_model_result = Signal(object, object)


def weak_emit(target, name):
    reference = weakref.ref(target)
    def emit(*args):
        value = reference()
        if value is not None:
            try:
                getattr(value, name).emit(*args)
            except RuntimeError:
                pass
    return emit


_DIALOGUE_START = object()


class WebBackend(QObject):
    changed = Signal(str)
    ready = Signal()
    window_action = Signal(str, str)

    def __init__(self, parent=None, *, settings=None, profiles=None, history=None, answers=None):
        super().__init__(parent)
        first_run = profiles is None and not (config.APP_DIR / "profiles.json").exists()
        legacy = settings if settings is not None else config.load_config(import_env=False)
        fresh_stt = settings is None and not legacy.get("whisper_url")
        self.profiles = profiles or ProfileStore().load(legacy, persist_migration=True, allow_empty=settings is None)
        self.settings = self.profiles.runtime_settings(legacy)
        default_stt = {**self.settings, "stt_api_type": LOCAL, "language": "ru"} if fresh_stt else self.settings
        self.stt_profiles = SttProfileStore(self.profiles.path.parent / "stt_profiles.json").load(
            default_stt, persist_migration=True)
        self._apply_stt(self.settings)
        mark("profiles-and-stt-settings")
        for item in self.profiles.document["profiles"]:
            item.pop("availability", None)  # reachability must be checked again after restart
            item.pop("model_error", None)
        self.settings.setdefault("mic_enabled", not self.settings["system_audio_enabled"] or
                                 self.settings.get("mix_mic_and_system_audio", True))
        self.history = history or HistoryStore()
        self.events = Events(self)
        self.events.status.connect(self._status)
        self.events.transcript.connect(self._transcript)
        self.events.source_transcript.connect(self._source_transcript)
        self.events.utterance.connect(self._dialogue_turn)
        self.events.barge.connect(self._dialogue_barge)
        self.events.generation.connect(self._generation)
        self.events.task.connect(self._task_result)
        self.events.stt_result.connect(self._stt_result)
        self.events.stt_model_result.connect(self._stt_model_result)
        self._stt_model_token = None
        self._stt_model_state = None
        self.events.speech.connect(self._speech_result)
        self.events.voice_catalog.connect(self._voice_catalog_result)
        self.speech_profiles = self._load_speech_profiles(self.settings)
        mark("voice-profiles-ready")
        self._pronunciation_cache = (None, None)
        self._voice_modes_cache = (None, None)
        self.speech_echo = PlaybackEcho()
        self.tunnel = HomeTunnel(config.APP_DIR / "tts_ssh.json")
        self._tunnel_state = self.tunnel.snapshot()
        self._tunnel_next = 0
        self.speech = SpeechService(weak_emit(self.events, "speech"), self.speech_echo, tunnel=self.tunnel)
        self.sample_recorder = SampleRecorder()
        self._guided = False
        self._replacing = None
        self._sample_cache = ((), [])
        self._sample_second = 0
        self._voice_catalog_serial = 0
        self._speech_state = {"state": "idle", "message": "Готово", "devices": [], "catalog": None}
        self.session = SessionController(
            self.settings, audio_factory=SharedCapture, on_status=weak_emit(self.events, "status"),
            on_transcript=weak_emit(self.events, "transcript"), on_answer=lambda *args: None,
            on_generation=weak_emit(self.events, "generation"), answers=answers,
            history_writer=self.history.append, diagnostic=diagnostic_event,
            on_timed_source=weak_emit(self.events, "source_transcript"), echo=self.speech_echo,
            on_utterance=weak_emit(self.events, "utterance"),
            playback_ticket=self.speech.playback_ticket, on_barge=weak_emit(self.events, "barge"),
        )
        mark("session-ready")
        self.state = {"question": "", "transcript": "", "answer": "", "questionEdited": False,
                      "status": "Готов к работе", "error": None,
                      "connection": connection_state(self._active_connection()),
                      "devices": {"inputs": [], "loopbacks": []}}
        self.state.update(stt={"state":"idle", "message":"Не проверено", "seconds":None},
                          ai={"state":"idle", "message":"Готов" if self.settings["llm_model"] else "Не настроено", "seconds":None})
        self.state.update(answerSource="llm", memoryAuto=False, memoryAnswer=None, voiceQuestion=False, workspacePlan=False,
                          preparation=None, firstRun=first_run or not self.profiles.document["profiles"])
        self.state["dialogue"] = False
        self._dialogue_previous = ""
        self._dialogue_last_answer = ""
        self._dialogue_context = dialogue.DialogueContext()
        self._voice_draft = ""
        self._memory_turn = None
        self._dialogue_utterance = dialogue.Utterance()
        self._dialogue_speech = dialogue.ReplySpeech()
        self._accent_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="speech-accent")
        self._accent_job = None
        self._accent_key = None
        self._dialogue_heard_at = 0.
        self._dialogue_stopped_until = 0.
        self.state.update(dialoguePhase="", dialogueLookup="", sttCorrection=None)
        self._dialogue_sources_enabled = False
        self._last_audio_state = None
        self._dialogue_focus = ""
        self._dialogue_interrupted = False
        self.diagnostics = SessionDiagnostics()
        self._voice_question_generation = None
        self._stt_serial = 0
        self._probe_token = None
        self._stt_started = self._ai_started = None
        self._job = 0
        self._job_token = None
        self._retry = None
        self._record_started = None
        self._closed = False
        self._pending_answer = None
        self._budget_scope = None
        self._budget_question = ""
        self._memory_focus = ("", "")
        self._document_followup = False
        self._continuation_prefix = ""
        self.meeting = self._meeting_context()
        self._intelligence_followup = ""
        self._meeting_selected = self._meeting_running = None
        self._meeting_next_at = 0.0
        self._meeting_user_edit = False
        self._meeting_flush = {}
        self.agent = AgentBridge(self)
        if answers is None:
            self.session.answers = AgentAnswerService(self.agent.service, self.agent.notify, self.agent.confirm)
        self.ui = {"theme": "dark", "collapsed": False, "mode": "full", "topmost": False, "split": 35,
                   "questionFont":17,"answerFont":17,"compactQuestionCollapsed":False,"quickAnswers":True,
                   "onboardingDone":False}
        self.library = MeetingBridge(self)
        mark("meeting-library-ready")
        self.updates = UpdateBridge(self)
        self.documents = DocumentBridge(self)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        mark("background-timer-started")

    def _active_connection(self):
        return self.profiles.record(self.profiles.active_id) if self.profiles.active_id else None

    def public_profiles(self):
        result = []
        for meta in self.profiles.list_profiles():
            item = self.profiles.record(meta["id"])
            entries = profile_catalog(item)
            result.append({**meta, "settings": {key: copy.deepcopy(value) for key, value in item["settings"].items()
                                               if key in PROFILE_KEYS},
                           "hasKey": bool(item.get("api_key_dpapi")),
                           "pairedHub": item.get("template") == "agent-hub-v1",
                           "gateway": item.get("template") == gateway.TEMPLATE,
                           "route": "hub" if uses_hub(item["settings"]) else "direct",
                           "checks": connection_state(item)["checks"],
                           "modelError": item.get("model_error"), "catalog": entries,
                           "legacyCatalog": "model_ids" in item and "model_catalog" not in item,
                           "catalogKnown": "model_catalog" in item or "model_ids" in item,
                           "models": chat_ids(entries)})
            result[-1]["availability"] = item.get("availability", "unknown")
            if getattr(self, "_job_profile", None) == meta["id"] and self._job_token and not self._job_token.event.is_set() and getattr(self,"_checking",False):
                result[-1]["availability"] = "busy"
            result[-1]["settings"]["llm_url"] = public_url(item["settings"].get("llm_url", ""))
        return result

    def snapshot(self):
        integrations = self.agent.public()
        access = self.library.live_sources
        routes = list(dict.fromkeys(t["connection"] for t in self.library.copilot_tools()))
        return {**self.state, "about":build_info(), "meeting": self._public_meeting(), "integrations": integrations,
                "updates": self.updates.public(), "documents": self.documents.public(),
                "conversation": self._dialogue_context.public(),
                "lookupStatus": self.library.message if self.library.job == "assistantMemory" else "",
                "diagnostics": self._diagnostic_summary(),
                "copilotAvailability": {"external": routes, "turns": len(self.meeting.recent_evidence()),
                                        "sources": access.public(integrations, self.settings)},
                "sttRetry": self.session.can_retry_transcription, "sttProfiles": self._public_stt(), "profiles": self.public_profiles(), "activeProfile": self.profiles.active_id,
                "speech": self._public_speech(), "library": self.library.state(), "capture": self.library.meters(),
                "config": {key: public_url(self.settings.get(key)) if key == "whisper_url" else self.settings.get(key)
                           for key in GLOBAL_KEYS}, "ui": dict(self.ui),
                "audio": self.audio_state(), "generating": self.session.is_generating or self.library.job == "assistantMemory",
                "history": self._history_entries()}

    def _diagnostic_summary(self):
        capture = self.session.audio
        physical = getattr(capture, "devices", capture)
        rings = sum(data.nbytes for name in ("_mic_buffer", "_sys_buffer")
                    if (data := getattr(getattr(capture, name, None), "data", None)) is not None)
        speech = self.speech.telemetry()
        self.diagnostics.timing("synthesis", speech.get("synthesisSeconds"))
        return self.diagnostics.snapshot(build=build_info(), scope=self.settings.get("connection_scope"),
            route="hub" if uses_hub(self.settings) else "direct", state={**self.state, "speech": self._speech_state},
            audio={**self.audio_state(), "micOpen": physical.stream is not None,
                   "sysOpen": physical.system_audio_active},
            capture=self.library.meters(), queue=self.library._batch_state(),
            services=self.library.live_sources.public(self.agent.public(), self.settings), rings=rings)

    def _public_stt(self):
        scope = self.settings.get("connection_scope", "personal")
        profiles = []
        for item in self.stt_profiles.document["profiles"]:
            if item.get("scope", "personal") != scope:
                continue
            safe = copy.deepcopy(item)
            safe["hasKey"] = bool(safe.pop("credential", ""))
            safe["scope"] = item.get("scope", "personal")
            safe["settings"]["whisper_url"] = public_url(safe["settings"]["whisper_url"])
            profiles.append(safe)
        selected = self.settings.get("stt_local_model", tinyasr_models.MODEL_ID)
        return {"activeId": self.stt_profiles.active_for_ai(self.settings["active_profile_id"]), "profiles": profiles,
                "localStatus": RECOGNIZER.health(selected)["state"], "models": tinyasr_models.public_catalog(),
                "transfer": self._stt_model_state}

    def _edit_local_models(self, action, data):
        if action == "stt:modelCancel":
            if self._stt_model_token is not None:
                self._stt_model_token.cancel()
                self._stt_model_state = {**self._stt_model_state, "state": "cancelling"}
            return
        if self._stt_model_token is not None:
            raise RuntimeError("Дождитесь завершения загрузки модели или отмените её.")
        identifier = data.get("id")
        try:
            model = tinyasr_models.model_for(identifier)
            if model.bundled:
                raise ValueError("Встроенный комплект входит в дистрибутив и защищён от удаления.")
            if action == "stt:modelRemove":
                if any(p["settings"].get("stt_local_model") == identifier and
                       (p["settings"]["stt_api_type"] == LOCAL or p["settings"].get("stt_live_local"))
                       for p in self.stt_profiles.document["profiles"]):
                    raise ValueError("Сначала выберите другой комплект во всех профилях, использующих эту модель.")
                if self.session.audio.running or self.library.writer or self.library.token:
                    raise ValueError("Завершите запись и фоновую обработку перед удалением модели.")
                tinyasr_models.remove(identifier)
                self._stt_model_state = {"id": identifier, "state": "removed"}
                return
            if tinyasr_models.installed(model):
                raise ValueError("Комплект уже установлен.")
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        token = self._stt_model_token = CancellationToken()
        self._stt_model_state = {"id": identifier, "state": "downloading", "received": 0}
        emit = weak_emit(self.events, "stt_model_result")

        def publish(state, **extra):
            emit(token, {"id": identifier, "state": state, **extra})

        def verify(name, cancel):
            publish("verifying")
            verify_model(name, cancel)

        def run():
            try:
                tinyasr_models.install(identifier, token, lambda received: publish("downloading", received=received), verify)
            except GenerationCancelled:
                publish("cancelled")
            except (OSError, ValueError, RuntimeError) as exc:
                message = str(exc) if isinstance(exc, RuntimeError) else "Не удалось записать или проверить файл модели."
                publish("error", message=message)
            else:
                publish("installed")

        threading.Thread(target=run, daemon=True, name="tinyasr-download").start()

    def _stt_model_result(self, token, result):
        if self._closed or token is not self._stt_model_token:
            return
        if result["state"] in {"installed", "error", "cancelled"}:
            self._stt_model_token = None
        elif token.event.is_set():
            return
        self._stt_model_state = result
        self._emit({"sttProfiles": self._public_stt()})

    def _apply_stt(self, settings):
        settings.pop("_dedicated_stt_token", None)
        settings.pop("_dedicated_stt_unavailable", None)
        identifier = self.stt_profiles.active_for_ai(settings.get("active_profile_id"))
        self._stt_bound = bool(identifier and self.stt_profiles.record(identifier).get("scope", "personal") ==
                               settings.get("connection_scope", "personal"))
        if self._stt_bound:
            settings.update(self.stt_profiles.runtime_settings(settings))
        else:
            settings.update(whisper_url=config.DEFAULT_SETTINGS["whisper_url"], active_stt_profile_id="",
                            stt_api_type="whisper", stt_diarize=False)

    def _require_stt(self):
        if not self._stt_bound:
            raise RuntimeError("Выберите STT-профиль для активного AI-профиля; автоматическая передача отключена")
        if self.settings.get("stt_api_type") == "idp":
            idp_headers(self.settings)

    def _edit_stt(self, action, data):
        if self.session.audio.running:
            raise RuntimeError("Остановите запись перед изменением STT")
        draft = self.stt_profiles.fork()
        identifier = data.get("id")
        scope = self.settings.get("connection_scope", "personal")
        if identifier and draft.record(identifier).get("scope", "personal") != scope:
            raise RuntimeError("STT-профиль принадлежит другому пространству")
        if action == "stt:save":
            updates = dict(data.get("settings", {}))
            if "live_transcription" in updates:
                updates["stt_processing_mode"] = "live" if updates["live_transcription"] else "final"
            if "whisper_url" in updates:
                old = draft.record(identifier)["settings"]["whisper_url"] if identifier else ""
                if public_url(old) == updates["whisper_url"]:
                    updates["whisper_url"] = old
                elif public_url(updates["whisper_url"]) != updates["whisper_url"]:
                    raise RuntimeError("Не помещайте ключи в адрес STT")
            if scope == "work" and (updates.get("stt_api_type") == "tinyasr" or updates.get("stt_live_tiny_url")):
                raise ValueError("Экспериментальный TinyASR доступен только в личном профиле")
            if identifier:
                draft.update(identifier, updates, name=data.get("name"))
            else:
                identifier = draft.create(data.get("name", "STT"), updates, scope=scope)
            if "key" in data:
                draft.set_key(identifier, data["key"])
        elif action == "stt:delete":
            draft.delete(identifier)
        elif action == "stt:select":
            draft.bind_ai_profile(self.settings["active_profile_id"], identifier)
        if action == "stt:save" and data.get("activate") is True:
            draft.bind_ai_profile(self.settings["active_profile_id"], identifier)
        if action in ("stt:select", "stt:save") and draft.record(identifier)["settings"].get("stt_api_type") == "idp":
            if scope != "work":
                raise RuntimeError("STT по HTTPS с токеном доступно для рабочих профилей.")
            validate_idp_url(draft.record(identifier)["settings"]["whisper_url"])
        draft.persist()
        self.stt_profiles = draft
        self._configure(dict(self.settings))

    def _history_entries(self):
        try:
            return self.history.list(self.settings["active_profile_id"])
        except OSError:
            self.state["error"] = {"message": "Не удалось прочитать историю. Исходные файлы сохранены.", "retry": False}
            return []

    @Slot(result=str)
    def bootstrap(self):
        return json.dumps(self.snapshot(), ensure_ascii=False)

    def _emit(self, patch=None):
        if not self._closed:
            if patch is not None and (patch.keys() & {"stt", "speech", "error", "library"}):
                patch = {**patch, "diagnostics": self._diagnostic_summary()}
            message = {"patch": patch} if patch is not None else {"state": self.snapshot()}
            self.changed.emit(json.dumps(message, ensure_ascii=False))

    def audio_state(self):
        subscription = self.session.audio
        active = subscription.running
        audio = getattr(subscription, "devices", subscription)
        mic_open = active and subscription.stream is not None
        sys_open = active and subscription.system_audio_active and audio.system_audio_active
        return {"recording": active, "seconds": int(time.monotonic() - self._record_started)
                if active and self._record_started else 0,
                "micOpen": mic_open, "sysOpen": sys_open,
                "micLevel": audio.mic_level if mic_open and time.monotonic() - audio.mic_signal_at < 1 else 0,
                "sysLevel": audio.sys_level if sys_open and time.monotonic() - audio.sys_signal_at < 1 else 0}

    def _tick(self):
        if self._closed:
            return
        now = time.monotonic()
        self.library.tick(now)
        tunnel = self.tunnel.snapshot()
        if tunnel != self._tunnel_state:
            self._tunnel_state = tunnel
            self._tunnel_next = now + (3 if tunnel["state"] == "loading" else 15)
            self._emit({"speech": self._public_speech()})
        elif tunnel["managed"] and not tunnel["checking"] and now >= self._tunnel_next:
            self.tunnel.check()
            self._tunnel_next = now + 15
        if self.sample_recorder.active:
            seconds = self.sample_recorder.seconds()
            if seconds >= (10 if self._guided else MAX_SECONDS):
                try:
                    self._finish_voice_recording()
                except ValueError as exc:
                    self._speech_result("error", str(exc))
                except Exception:
                    self._speech_result("error", "Не удалось сохранить образец. Проверьте микрофон и доступ к файлам.")
            elif self._guided or seconds != self._sample_second:
                self._sample_second = seconds
                self._emit({"speech": self._public_speech()})
        self._settle_meeting_preview()
        self._advance_meeting()
        if self.session.audio.running:
            audio = self.audio_state()
            update = {"audio": audio} if audio != self._last_audio_state else {}
            self._last_audio_state = audio
            if self.state["dialogue"]:
                self._pump_dialogue_speech()
                if audio["micLevel"] > .045:
                    self._dialogue_heard_at = now
                if now < self._dialogue_stopped_until and audio["micLevel"] <= .045:
                    phase = "Остановлено"
                elif self.speech.busy():
                    phase = "Отвечаю" if self._speech_state["state"] == "playing" else "Готовлю озвучку"
                elif self.session.is_generating:
                    phase = self.state["dialogueLookup"] or "Думаю"
                elif audio["micLevel"] > .045:
                    phase = "Слушаю"
                elif now - self._dialogue_heard_at < 1.8:
                    phase = "Распознаю"
                elif (self._dialogue_utterance.pending and now < self._dialogue_utterance.deadline) or self.state["answer"]:
                    phase = "Ожидаю продолжения"
                else:
                    phase = "Слушаю"
                if phase != self.state["dialoguePhase"]:
                    self.state["dialoguePhase"] = update["dialoguePhase"] = phase
            if update:
                self._emit(update)
        else:
            self._last_audio_state = None
        if self._pending_answer is not None:
            generation, serial, text = self._pending_answer
            self._pending_answer = None
            if self.session.answer_is_current(generation, serial):
                self._emit({"answer": text})

    def _status(self, generation, text):
        if self.session.is_current(generation):
            self.state["status"] = text
            if "распоз" in text.lower() or "Whisper" in text or "текст" in text.lower():
                stage = "error" if text.startswith("Ошибка") else "ready" if ("готов" in text or "Ничего" in text) else "processing"
                self.state["stt"] = {"state":stage,"message":text,"seconds":round(time.monotonic()-self._stt_started,1) if self._stt_started else None}
                if stage == "ready":
                    self.diagnostics.timing("stt", self.state["stt"]["seconds"])
                if generation == self._voice_question_generation and stage in ("error","ready"):
                    self.state["voiceQuestion"] = False
            if text.startswith("Ошибка"):
                self._error(text, "stt" if self.state["stt"]["state"] == "error" else "command")
            else:
                self._emit({"status": text, "stt":self.state["stt"], "history": self._history_entries(),
                            "voiceQuestion": self.state["voiceQuestion"]})

    def _transcript(self, generation, text, final):
        if self.session.is_current(generation):
            self.state["transcript"] = text
            if generation == getattr(self, "_smart_generation", None):
                self._emit({"transcript": text})
                return
            if not self.state["questionEdited"] and not self.state["dialogue"]:
                self._set_stt_question(text, preview=not final, edited=False)
                if final:
                    self._voice_draft = text
            if final and generation == self._voice_question_generation:
                self._voice_draft = text
                self.state["voiceQuestion"] = False
            self._emit({"transcript": text, "question": self.state["question"], "voiceQuestion": self.state["voiceQuestion"],
                        "sttCorrection": self.state["sttCorrection"]})

    def _source_transcript(self, generation, source, text, final, ranges=()):
        if generation == self._voice_question_generation:
            return
        if self.session.is_current(generation) and self._captures_meeting_context():
            self.meeting.ingest(text, source, final=final, ranges=ranges)
            if final:
                self._meeting_flush.pop(source, None)
            elif self.session.audio.continuous and ranges and text.rstrip().endswith("?"):
                # The ring publishes only settled windows. Avoid waiting out
                # the legacy preview timeout for a complete, timed question.
                self._meeting_flush.pop(source, None)
                self.meeting.flush(source)
            else:
                self._meeting_flush[source] = (generation, time.monotonic() + 2.5)
            self._emit({"meeting": self._public_meeting()})

    def _review_stt(self, text, *, preview=False):
        return review_question(self.session.settings, text, preview=preview)

    def _set_stt_question(self, text, *, preview=False, edited=True):
        question, conflicts = self._review_stt(text, preview=preview)
        self.state.update(question=question, questionEdited=edited)
        self._show_stt_review(text, question, conflicts)
        if edited:
            self._voice_draft = text
        return question, conflicts

    def _show_stt_review(self, raw, corrected, conflicts):
        self.state["sttCorrection"] = ({"raw": raw, "corrected": corrected, "conflicts": conflicts}
                                       if raw != corrected or conflicts else None)

    def _edit_stt_dictionary(self, action, data):
        request = data.get("request", "")
        if not isinstance(request, str) or not re.fullmatch(r"[a-z0-9-]{1,60}", request):
            raise ValueError("dictionary request")
        try:
            rules = data.get("rules", "")
            if action == "stt:dictionaryImport":
                source, _ = QFileDialog.getOpenFileName(self.parent(), "Импорт словаря TinyASR",
                                                        "", "Текст UTF-8 (*.txt)")
                if not source:
                    return
                with Path(source).open("rb") as stream:
                    rules = stream.read(24_004).decode("utf-8-sig")
            compile_rules(rules)
            if action == "stt:dictionaryExport":
                target, _ = QFileDialog.getSaveFileName(self.parent(), "Экспорт словаря TinyASR",
                                                        "tinyasr-dictionary.txt", "Текст UTF-8 (*.txt)")
                if target:
                    Path(target).write_text(rules, encoding="utf-8")
            elif action == "stt:dictionaryImport":
                self._emit({"sttDictionary": {"request": request, "rules": rules}})
            else:
                text = data.get("text", "")
                if not isinstance(text, str) or len(text) > 800:
                    raise ValueError("Тестовая фраза должна быть длиной до 800 символов.")
                corrected, conflicts = review_stt(text, rules)
                self._emit({"sttDictionary": {"request": request, "raw": text,
                                             "corrected": corrected, "conflicts": conflicts}})
        except UnicodeError as exc:
            raise RuntimeError("Выберите текстовый словарь в кодировке UTF-8.") from exc
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc

    def _pump_dialogue_speech(self):
        reply = self._dialogue_speech
        if not self.state["dialogue"] or reply.key is None:
            return
        if not self.session.answer_is_current(*reply.key):
            reply.cancel()
            return
        if self.speech.busy():
            self._warm_dialogue_pronunciation(reply)
            return
        segment = reply.take()
        if segment:
            try:
                style = expressive.parse_style(reply.style, reply.text) if reply.style is not None else None
                self._speak(segment, answer=True, model_style=style)
            except ValueError as exc:
                reply.cancel()
                self._speech_result("error", str(exc))

    def _warm_dialogue_pronunciation(self, reply):
        if self._accent_job and not self._accent_job.done():
            return
        segment = reply.peek()
        if not segment:
            return
        key = self.profiles.active_id, reply.key, reply.offset, segment
        if key == self._accent_key:
            return
        try:
            profile = self._answer_voice()
            options = self._speech_options(answer=True)
            call = self._accent_for(options)
        except ValueError:
            return
        if call is not None:
            self._accent_key = key
            self._accent_job = self._accent_executor.submit(pronunciation.prepare, segment, options,
                                                            profile.engine, accentuator=call)

    def _dialogue_barge(self, generation, ticket):
        if self.state["dialogue"] and self.session.is_current(generation) and self.session.audio.running:
            if self.speech.interrupt_ticket(ticket):
                self._dialogue_speech.cancel()
                self._dialogue_interrupted = True
                self._invalidate_dialogue_answer()

    def _invalidate_dialogue_answer(self):
        pending = self.session.is_generating or self.state["ai"]["state"] == "generating"
        self.session.cancel_answer(notify=pending)
        self._pending_answer = None

    def _stop_dialogue_reply(self):
        self._dialogue_utterance = dialogue.Utterance()
        self._dialogue_speech.cancel()
        self.speech.stop()
        self._invalidate_dialogue_answer()
        self._dialogue_stopped_until = time.monotonic() + 1.1
        self.state["dialoguePhase"] = "Остановлено"
        self._emit({"dialoguePhase": "Остановлено"})

    def _dialogue_turn(self, generation, text):
        if not self.state["dialogue"] or not self.session.is_current(generation) or not self.session.audio.running:
            return
        previous, self._dialogue_previous = self._dialogue_previous, text
        if not text.startswith(previous):
            return  # A rewrite is not a new utterance.
        raw = text[len(previous):].strip()
        if not raw:
            return
        interrupted, self._dialogue_interrupted = self._dialogue_interrupted, False
        speaking = self.speech.busy()
        raw_intent = dialogue.intent(raw)
        if raw_intent == "stop":
            self._stop_dialogue_reply()
            return
        if speaking and not interrupted:
            return
        raw = self._dialogue_utterance.accept(raw, time.monotonic())
        if not raw:
            return
        phrase, conflicts = self._review_stt(raw, preview=True)
        decision = dialogue.intent(raw)
        if conflicts and decision in (None, "question"):
            self.state.update(question=phrase, questionEdited=True)
            self._voice_draft = raw
            self._show_stt_review(raw, phrase, conflicts)
            self._emit({"question": self.state["question"], "questionEdited": True,
                        "sttCorrection": self.state["sttCorrection"]})
            return
        if decision is None and dialogue_sources.request_kind(raw) in ("action", "clarify"):
            decision = "question"
        if decision is None and dialogue.intent(phrase) == "question":
            decision = "question"
        if decision in (None, "question"):
            if decision is None:
                self._dialogue_context.add("user", phrase, channel="voice",
                                           private=self.documents.authorized() or bool(self.state.get("workspacePlan")),
                                           access=self._workspace_access())
            self._show_stt_review(raw, phrase, ())
            self._emit({"sttCorrection": self.state["sttCorrection"]})
        if decision:
            try:
                if decision in ("repeat", "repeat-last"):
                    self._repeat_dialogue(decision == "repeat-last")
                else:
                    prompt = {"continue": "Продолжи предыдущую мысль.", "detail": "Объясни предыдущий ответ подробнее."}
                    if decision in prompt and not self.state["answer"]:
                        return
                    if self.session.is_generating and self.ui.get("dialogueBarge"):
                        self._dialogue_speech.cancel()
                        self.session.cancel_answer()
                    question = prompt.get(decision, phrase)
                    source = (dialogue_sources.automatic_source(question, document_followup=self._document_followup)
                              if self.state["answerSource"] == "auto" else "")
                    if source == "action":
                        self._local_answer(question, "Для выполнения действия выберите многоэтапный режим и подтвердите параметры.")
                        self._emit()
                        return
                    if source in ("history", "preparation"):
                        self._auto_request(question, details=decision == "detail")
                        self._emit()
                        return
                    self._request_answer(question, automatic=True,
                                         details=decision == "detail", dialogue_turn=True,
                                         raw_question=raw if decision == "question" else "", source=source)
            except (RuntimeError, ValueError) as exc:
                self._error(str(exc), "dialogue")

    def _repeat_dialogue(self, last=False):
        text = self._dialogue_last_answer or self.state["answer"]
        if last:
            text = dialogue.last_sentence(text)
        if text and not self.session.is_generating:
            self._dialogue_speech.cancel()
            self.speech.stop()
            self._speak(text, answer=True)

    def _settle_meeting_preview(self):
        now = time.monotonic()
        for source, (generation, deadline) in tuple(self._meeting_flush.items()):
            if now < deadline:
                continue
            self._meeting_flush.pop(source, None)
            if self._captures_meeting_context() and self.session.is_current(generation):
                revision = self.meeting.intelligence.revision
                if self.meeting.flush(source) or self.meeting.intelligence.revision != revision:
                    self._emit({"meeting": self._public_meeting()})

    def _captures_meeting_context(self):
        return (self.meeting.intelligence.origin is not None or self.meeting.mode != "manual"
                or self.state["answerSource"] in ("current", "copilot"))

    def _public_meeting(self):
        result = self.meeting.public()
        result["turns"] = len(self.meeting.recent_evidence())
        result["intelligence"] = self.meeting.intelligence.view()
        if self._meeting_user_edit and self.meeting.mode != "manual":
            result["status"] = "paused"
        return result

    def _advance_meeting(self):
        if (self._closed or self.state.get("dialogue") or self.meeting.mode == "manual" or self.state.get("answerSource") in copilot.MODES
                or self.session.is_generating
                or self.library.job == "assistantMemory" or self.state["voiceQuestion"]
                or self._meeting_running or self._meeting_user_edit or time.monotonic() < self._meeting_next_at):
            return
        item = self.meeting.next_question()
        if not item:
            return
        self._meeting_selected = item["id"]
        question, conflicts = self._set_stt_question(item["text"])
        if conflicts:
            self._meeting_user_edit = True
            self._emit()
            return
        if uses_hub(self.settings) or self.state.get("answerSource") == "auto":
            self._meeting_user_edit = True
            self._emit()
            return
        mode = self.state["answerSource"]
        if self.state["memoryAuto"] and mode != "llm":
            if self.library.token:
                self.meeting.finish(item["id"], "cancelled")
                return
            try:
                self._memory_request(question, mode, automatic=True)
                self._meeting_running = item["id"]
                self.meeting.finish(item["id"], "running")
            except RuntimeError as exc:
                self.meeting.finish(item["id"], "error")
                self._meeting_user_edit = True
                self._error(str(exc))
        else:
            self._request_answer(question, automatic=True)
        self._emit()

    def _request_answer(self, question, *, automatic=False, details=False, dialogue_turn=False, raw_question="",
                        source=""):
        if self.session.is_generating or self.library.job == "assistantMemory":
            return
        self.state["memoryAnswer"] = None
        self._clear_generation_budget()
        try:
            require_chat(self._active_connection(), self.settings["llm_model"])
        except RuntimeError as exc:
            if not automatic:
                raise
            self._meeting_user_edit = True
            self._error(str(exc))
            return
        self.settings.setdefault("_history_session", uuid.uuid4().hex)
        self.agent.prepare()
        self._meeting_running = self._meeting_selected
        if self._meeting_running:
            self.meeting.finish(self._meeting_running, "running")
        runtime = self.session.settings
        mode = self._voice_modes()["active"]
        runtime["_spoken_style"] = {
            "brief": "brief", "natural": "natural",
        }.get(mode, self._pronunciation()[1]["answer_style"])
        runtime["_meeting_automatic"] = automatic
        length = dialogue_sources.answer_length(question, mode, details) if dialogue_turn else ""
        if length == "detailed" and mode == "brief":
            runtime["_spoken_style"] = "neutral"
        runtime["_dialogue_length"] = length
        runtime["_quick_answers"] = (length == "brief" if dialogue_turn else
                                      not details and (mode == "brief" or self.ui.get("quickAnswers", False)))
        runtime["_dialogue_answer"] = dialogue_turn
        voice_options = self._pronunciation()[1]
        runtime["_dialogue_expressive"] = bool(dialogue_turn and voice_options.get("expressive")
                                                and voice_options.get("expressive_strength"))
        runtime["_dialogue_schema_compatible"] = bool(voice_options.get("schema_compatible"))
        channel = "voice" if dialogue_turn and automatic or self._voice_draft else "text"
        runtime["_history_channel"] = channel
        recognized = raw_question or self._voice_draft
        runtime["_stt_raw_question"] = recognized if recognized != question else ""
        self._voice_draft = ""
        runtime["_meeting_details"] = details or length == "detailed"
        runtime["_meeting_context"] = self.meeting.context() if self.meeting.mode != "manual" and not uses_hub(self.settings) else ""
        if automatic:
            runtime["_agent_enabled"] = not dialogue_turn and self.meeting.mode == "automatic"
            runtime["_agent_context"] = []
        voice_action = dialogue_turn and dialogue_sources.request_kind(question) == "action"
        if source:
            runtime.update(_agent_enabled=False, _agent_context=[], _meeting_context="")
        workspace = bool(self.state.get("workspacePlan") and not uses_hub(self.settings))
        if workspace and dialogue_turn:
            runtime["_agent_enabled"] = self.agent.preferences.get(self.profiles.active_id, False)
        runtime["_workspace_plan"] = workspace
        runtime["_workspace_write"] = workspace and dialogue_sources.request_kind(question) == "action"
        current_project = self._dialogue_context.topic(question, access=self._workspace_access())
        use_documents = (not source or source == "documents") and (dialogue_turn or not automatic) and not voice_action
        if use_documents and len(project_names(question)) > 1:
            self._local_answer(question, "Укажите один проект для поиска по документам.")
            return
        project = self.documents.project(current_project) if use_documents and self.documents.authorized() else current_project
        document_context = self.documents.context(question, project=project) if use_documents else ""
        if not document_context:
            self.documents.sources = []
        runtime["_dialogue_documents"] = document_context
        runtime["_workspace_images"] = self.documents.images(project=project) if use_documents else []
        if source == "documents" and not (document_context or runtime["_workspace_images"]):
            self._local_answer(question, "Выберите документы и разрешите передачу фрагментов нужного проекта. "
                                "Если выбрано несколько проектов, назовите один в вопросе.")
            return
        self._document_followup = bool(document_context or runtime["_workspace_images"])
        private_context = bool(document_context or runtime["_workspace_images"] or workspace)
        runtime["_history_private"] = private_context
        access = (self._workspace_access()
                  if not voice_action and (workspace or document_context or runtime["_workspace_images"]) else None)
        runtime["_history_sources"] = [{k: row[k] for k in ("ref","name","location")} for row in self.documents.sources]
        if project.casefold() != self._dialogue_context.topic(access=access).casefold():
            self._dialogue_focus = ""
        context = self._dialogue_context.prompt(access=access, project=project) if not uses_hub(self.settings) else ""
        previous = [{"text": text} for text in self._dialogue_context.source_turns(question)[-8:]]
        self._dialogue_context.add("user", question, channel=channel, private=private_context, access=access, project=project)
        self._budget_scope = self._workspace_access()
        self._budget_question = question
        runtime["_dialogue_context"] = context
        runtime["_history_project"] = project
        if document_context:
            runtime.update(_agent_context=[],_meeting_context="")
        if private_context and not workspace:
            runtime["_agent_enabled"] = False
        runtime["_voice_action"] = voice_action
        if voice_action:
            runtime["_agent_enabled"] = (
                self.agent.preferences.get(self.profiles.active_id, False)
                and runtime.get("_agent_tools_verified") and not uses_hub(self.settings)
            )
        self.state["question"] = question
        runtime["_history_session"] = self.settings["_history_session"]
        self._retry = None if automatic else ("answer:request", {"question": question})
        if source in ("external", "memory", "calendar"):
            lookup = self.library.dialogue_lookup(previous, enabled=not dialogue_turn or self._dialogue_sources_enabled,
                                                   length=length, focus=self._dialogue_focus,
                                                   project=project, intent_override=source)
            self.session.request_answer(question, prepare=lookup)
        elif workspace and not voice_action:
            lookup = self.library.dialogue_lookup(previous, enabled=True, length=length, focus=self._dialogue_focus,
                                                   workspace=True, project=project)
            self.session.request_answer(question, prepare=lookup)
        elif not source and (dialogue_turn and not private_context or voice_action):
            lookup = self.library.dialogue_lookup(previous, enabled=self._dialogue_sources_enabled,
                                                   length=length, focus=self._dialogue_focus, project=project)
            if voice_action:
                prepare = None if runtime["_agent_enabled"] else lambda *_: {
                    "local": "Для действия нужен включённый Agent, разрешённый инструмент и проверенная поддержка вызовов моделью."}
            else:
                prepare = lookup
            self.session.request_answer(question, prepare=prepare)
        else:
            self.session.request_answer(question)

    def _memory_request(self, question, mode, *, details=False, automatic=False, local_only=False):
        if automatic and uses_hub(self.library._llm_config(dict(self.settings))):
            raise RuntimeError("Для отправки контекста через Hub подтвердите конкретный запрос.")
        if self.session.is_generating or self.library.token:
            raise RuntimeError("Дождитесь завершения или отмените текущее действие.")
        if len(question) > 1600:
            raise RuntimeError("Для поиска по памяти сократите вопрос до 1600 символов.")
        if len(project_names(question)) > 1:
            self._local_answer(question, "Укажите один проект для поиска по памяти.")
            return
        self._retry = None
        explicit, _ = project_scope(question)
        remembered, earlier = self._memory_focus
        project = explicit or (remembered if earlier and follow_up(question) else self._dialogue_context.topic()) or remembered
        lookup = (earlier + "\n" + question)[:1600] if earlier and fold(project) == fold(remembered) and follow_up(question) else ""
        self._memory_focus = project, ""
        self._begin_memory_turn(question)
        self.library.assistant_memory(mode, question, details=details, local_only=local_only, lookup=lookup, project=project)
        self.state.update(question=question, answer="", memoryAnswer=None, error=None)

    def _memory_response(self, result):
        self.diagnostics.finish_copilot(bool(result.get("assistant")))
        if result.get("error"):
            self.diagnostics.error("source")
        if "preparation" in result:
            self.state["preparation"] = result["preparation"]
            return
        response = result.get("assistant")
        turn, self._memory_turn = self._memory_turn, None
        if not response:
            self.state["memoryAnswer"] = {"status": "error" if result.get("error") else "cancelled",
                                          "sources": []}
            self._end_meeting_answer("error" if result.get("error") else "cancelled")
            return
        if response.get("focus"):
            self.library.live_sources.focus = response["focus"]
        if response.get("memoryQuery"):
            project, _ = self._memory_focus
            self._memory_focus = project, response["memoryQuery"]
        self.state.update(answer=response["text"], memoryAnswer={k:v for k,v in response.items()
                                                                if k not in ("text", "focus", "memoryQuery")})
        if turn:
            question, channel, raw = turn
            self._dialogue_context.add("assistant", response["text"], channel=channel, private=True)
            self._dialogue_last_answer = response["text"]
            try:
                self.history.append({**self.settings, "_history_question":question, "_stt_raw_question":raw,
                                     "_history_channel":channel,"_history_private":True},
                                    "suggestions.txt", response["text"])
            except OSError:
                self._error("Не удалось сохранить ответ в истории разговора.")
        self._end_meeting_answer("answered", response["text"])

    def _begin_memory_turn(self, question):
        self._clear_generation_budget()
        self.documents.sources = []
        self.settings.setdefault("_history_session", uuid.uuid4().hex)
        channel = "voice" if self._voice_draft else "text"
        self._memory_turn = question,channel,self._voice_draft
        self._dialogue_context.add("user", question, channel=channel, private=True)
        self._voice_draft = ""

    def _local_answer(self, question, text, sources=()):
        self._clear_generation_budget()
        self.documents.sources = []
        self._retry = None
        self.state.update(question=question, answer=text, error=None, status="Готов к работе",
                          memoryAnswer={"status": "ready" if sources else "unavailable", "sources": [],
                                        "copilot": bool(sources), "copilotSources": list(sources)})

    def _auto_request(self, question, *, details=False):
        explicit, _ = project_scope(question)
        if explicit and fold(explicit) != fold(self._memory_focus[0]):
            self._memory_focus = ("", "")
        source = dialogue_sources.automatic_source(question, memory_followup=bool(self._memory_focus[1]),
                                                    document_followup=self._document_followup)
        if source != "memory":
            self._memory_focus = ("", "")
        if source != "documents":
            self._document_followup = False
        if source == "memory":
            if (re.search(r"\b(?:по этому проекту|в этом проекте)\b", question, re.I)
                    and not (self._dialogue_context.topic() or self._memory_focus[0])):
                self._local_answer(question, "Укажите проект, по которому нужно проверить изменения.")
                return
            self._memory_request(question, "memory", details=details, local_only=True)
        elif source in ("calendar", "preparation"):
            self._begin_memory_turn(question)
            if source == "preparation":
                if len(project_names(question)) > 1:
                    self._local_answer(question, "Укажите один проект для подготовки к встрече.")
                    self._memory_turn = None
                    return
                project = explicit or self._dialogue_context.topic(access=self._workspace_access())
                include_documents = dialogue_sources.asks_documents(question)
                if include_documents and self.documents.authorized():
                    project = self.documents.project(project)
                    self.documents.context(question, project=project)
                self.library.assistant_calendar(question, preparation=True, project=project,
                                                documents=tuple(self.documents.sources), documents_requested=include_documents)
            else:
                self.library.assistant_calendar(question)
            self.state.update(question=question, answer="", memoryAnswer=None, error=None)
        elif source == "history":
            project = explicit or self._dialogue_context.topic()
            sources = self.history.excerpts(self.settings["active_profile_id"], question, project, limit=8 if details else 4)
            recap = "**Из сохранённых разговоров**\n\n" + "\n".join(f"- {row['text']}" for row in sources[:3])
            self._local_answer(question, recap if sources else
                               "В сохранённых разговорах этого профиля нет совпадений.", sources)
        elif source == "action":
            self._local_answer(question, "Для выполнения действия выберите многоэтапный режим и подтвердите параметры.")
        else:
            self._request_answer(question, details=details, source=source)

    def _end_meeting_answer(self, status, answer=""):
        if self._meeting_running:
            self.meeting.finish(self._meeting_running, status, answer, self.agent.sources)
            if status == "answered":
                for event in self.agent.events:
                    result = event.get("result")
                    if isinstance(result, dict) and not result.get("error"):
                        self.meeting.add_tool_result(event.get("tool", "MCP"),
                                                     json.dumps(result, ensure_ascii=False), self._meeting_running)
            self._meeting_running = None
            self._meeting_next_at = time.monotonic() + 2

    def _meeting_context(self):
        return MeetingContext(task_prefixes=task_prefixes(self.settings.get("meeting_task_prefixes", "")))

    def _new_meeting(self):
        self.meeting = self._meeting_context()
        self._intelligence_followup = ""
        self._meeting_selected = self._meeting_running = None
        self._meeting_next_at = 0.0
        self._meeting_user_edit = False
        self._meeting_flush.clear()
        if hasattr(self, "library"):
            self.library.live_sources.revoke()
            self.library.live_sources.focus = ""

    def start_archive_live(self, settings, sources, *, resume=False):
        if self.session.audio.running or self.session.is_generating or self.state["dialogue"]:
            raise RuntimeError("Остановите суфлёр, диалог или текущий ответ перед запуском Live STT встречи.")
        if not resume:
            grants = self.library.live_sources
            self.meeting = self._meeting_context()
            self._intelligence_followup = ""
            self._meeting_flush.clear()
            self.state.update(transcript="", answer="", memoryAnswer=None)
            grants.revoke()
            grants.focus = ""
        self._cancel_stt_probe()
        started = time.monotonic()
        runtime = {**settings, "save_history": False, "_meeting_split_sources": True,
                   "_dialogue": False, "_dialogue_barge": False, "_archive_live": True,
                   "mic_enabled": "mic" in sources, "system_audio_enabled": "sys" in sources}
        runtime = live_route(runtime)
        self.session.start_recording(runtime)
        self._smart_generation = self.session.generation
        self.meeting.new_capture(started)
        self._record_started = started
        self.state["stt"] = {"state":"listening", "message":"Live STT встречи", "seconds":None}

    def stop_archive_live(self):
        if getattr(self, "_smart_generation", None) is None:
            return
        self.session.interrupt()
        self._smart_generation = None
        self.meeting.flush()
        self._meeting_flush.clear()
        self.state["stt"] = {"state":"idle", "message":"Live STT встречи остановлен", "seconds":None}

    def ask_archive(self, data):
        question = data.get("question")
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 1600:
            raise RuntimeError("Введите вопрос до 1600 символов.")
        question = question.strip()
        if not self.session.is_generating:
            self._clear_generation_budget()
        details = data.get("details") is True
        if data.get("sources") is True:
            if data.get("confirmed") is not True:
                raise RuntimeError("Подтвердите запрос к разрешённым источникам.")
            if self.session.is_generating:
                raise RuntimeError("Дождитесь текущего ответа.")
            self.library.assistant_copilot("copilot", question, details=details, confirmed=True, archive=True)
        elif self._quick_meeting_answer(question, details=details, explicit=True):
            return
        elif self.session.is_generating:
            raise RuntimeError("Дождитесь текущего ответа.")
        elif data.get("history") is True:
            lookup = question
            reference = re.search(r"\bпо (?:этому вопросу|этой теме|этой задаче)\b", question, re.I)
            if reference:
                digest = self.meeting.intelligence.view()
                subject = digest["selected"] or (digest["topic"] or {}).get("text")
                if not subject:
                    self.state.update(question=question, questionEdited=True,
                                      answer="Уточните тему или укажите номер задачи для поиска по прошлым встречам.",
                                      memoryAnswer={"status": "clarify", "sources": []}, error=None)
                    return
                rest = question[:reference.start()] + question[reference.end():]
                lookup = f"{' '.join(rest.split())} {subject}"
            self.library.assistant_memory("memory", lookup, local_only=True, details=details)
        else:
            self.library.assistant_copilot("current", question, details=details, archive=True)
        self.state.update(question=question, questionEdited=True, answer="", memoryAnswer=None)

    def _quick_meeting_answer(self, question, *, details=False, explicit=False):
        live = self.meeting.intelligence
        if not explicit and live.origin is None:
            return False
        answer = live.quick(question, self.settings.get("meeting_owner", ""), self._intelligence_followup, details,
                            role=self.settings.get("meeting_role", ""))
        if answer is None:
            self._intelligence_followup = ""
            return False
        if self.session.is_generating or self.library.job == "assistantMemory":
            raise RuntimeError("Остановите текущий ответ перед новым вопросом.")
        kind, rows, empty = answer
        self._clear_generation_budget()
        self._intelligence_followup = kind
        sources = []
        lines = []
        for row in rows:
            ref = row["ref"]
            status = "Подтверждено" if row["confirmed"] else "По расшифровке · требует проверки"
            note = ref.get("speaker") or ""
            if kind == "proposal":
                note = ("В реплике упомянут автор: " + row["owner"]) if row.get("owner") else "Автор не подтверждён"
            suffix = f" ({copilot._literal(note)})" if note else ""
            lines.append(f"- **{status}** · {copilot._literal(row['text'])}{suffix}")
            at = ref["at"]
            sources.append({"kind": "current", "title": status, "text": ref["quote"], "source": ref["source"],
                            "at": at, "ref": ref["id"]})
        text = "\n".join(lines) or empty
        self.state.update(question=question, questionEdited=True, answer=text, error=None, status="Готов к работе",
                          memoryAnswer={"status": "ready" if rows else "unavailable", "sources": [],
                                        "copilot": True, "copilotSources": sources})
        self._retry = None
        return True

    def _generation(self, generation, serial, kind, text):
        if not self.session.answer_is_current(generation, serial):
            return
        key = generation, serial
        dialogue_reply = self.state.get("dialogue") and self.session.settings.get("_dialogue_answer")
        previous = self._continuation_prefix
        if kind == "speech":
            if dialogue_reply and self._dialogue_speech.key == key:
                self._dialogue_speech.style = text
            return
        if kind == "usage":
            self.state["generationUsage"] = text
            self._emit({"generationUsage": text})
            return
        if kind == "progress":
            self.state["dialogueLookup"] = text
            self._emit({"dialogueLookup": text})
            return
        if kind == "sources":
            if text.get("focus"):
                self._dialogue_focus = text["focus"]
            for stage, seconds in text.get("timings", {}).items():
                self.diagnostics.timing("dialogue_" + stage, seconds)
            self.state["memoryAnswer"] = {k: v for k, v in text.items() if k not in ("focus", "timings")}
            self._emit({"memoryAnswer": self.state["memoryAnswer"]})
            return
        if kind == "text":
            if dialogue_reply:
                self._dialogue_speech.feed(key, text[len(previous)+2:] if previous else text)
                self._pump_dialogue_speech()
            if self._ai_started and not self.state["answer"]:
                self.diagnostics.timing("firstText", time.monotonic()-self._ai_started)
            self.state["answer"] = text
            self._pending_answer = (generation, serial, text)
            return
        self._pending_answer = None
        self.state["dialogueLookup"] = ""
        record = self._active_connection()
        if kind == "started":
            if dialogue_reply:
                self._dialogue_speech.start(key)
            self._ai_started = time.monotonic()
            self.state.update(answer=previous, status="Готовлю ответ", error=None, answerCanContinue=False)
        elif kind == "completed":
            self._end_meeting_answer("answered", text)
            limited = (self.state.get("generationUsage") or {}).get("limitReached")
            self.state.update(answer=text, status="Достигнут лимит генерации" if limited else "Ответ готов",
                              answerCanContinue=self.state["answerSource"] in ("llm", "auto") and self.session.answer_can_continue
                              and self._budget_scope == self._workspace_access())
            self._dialogue_last_answer = text
            grounded = self.state.get("memoryAnswer") or {}
            external_context = bool(grounded.get("sources") or grounded.get("copilotSources"))
            if previous:
                self._dialogue_context.replace_last_answer(text)
            else:
                self._dialogue_context.add("assistant", text,
                                       channel=self.session.settings.get("_history_channel", "text"),
                                       private=external_context or bool(self.session.settings.get("_history_private")),
                                       access=None if external_context else self._workspace_access())
            if dialogue_reply:
                self._dialogue_speech.feed(key, text[len(previous)+2:] if previous else text, final=True)
                self._pump_dialogue_speech()
            if self.session.answer_from_provider and record is not None:
                record["availability"] = "online"
                record.pop("model_error", None)
                for entry in record.get("model_catalog", []):
                    if entry["id"] == self.settings["llm_model"] and entry["kind"] == "unknown":
                        entry["kind"] = "chat"
                checks = record.setdefault("checks", {})
                checks.update(generation="PASS", server="PASS", authorization="PASS")
                self.state["connection"] = connection_state(record)
            if not dialogue_reply and self.speech_profiles.profiles[self.speech_profiles.active].auto:
                try:
                    self._speak(text[len(previous)+2:] if previous else text, answer=True)
                except ValueError as exc:
                    self._speech_result("error", str(exc))
        elif kind == "cancelled":
            self.state["answerCanContinue"] = False
            if previous:
                self.state.update(answer=previous, generationUsage=None)
            if dialogue_reply:
                self._dialogue_speech.cancel()
                self.speech.stop()
                self.state["memoryAnswer"] = None
            self._end_meeting_answer("cancelled")
            self.state["status"] = "Генерация остановлена. Частичный ответ не сохранён."
            self.state["connection"] = connection_state(record)
        else:
            if previous:
                self.state["answer"] = previous
            if dialogue_reply:
                self._dialogue_speech.cancel()
                self.speech.stop()
            self._end_meeting_answer("error")
            if self.meeting.mode != "manual":
                self._meeting_user_edit = True
            failure = self.session.answer_failure
            if failure and record is not None:
                availability, code = failure
                self._set_availability(record, availability)
                if availability == "reachable":
                    record["model_error"] = code or "generation"
                    record.setdefault("checks", {})["generation"] = "FAIL"
                self.state["connection"] = connection_state(record)
            self._error(text, "llm")
        if kind != "started":
            self._continuation_prefix = ""
        self.state["ai"] = {"state":"generating" if kind == "started" else kind,
                            "message":{"started":"Генерация","completed":"Ответ готов","cancelled":"Остановлено"}.get(kind,"Ошибка AI"),
                            "seconds":round(time.monotonic()-self._ai_started,1) if self._ai_started and kind != "started" else None}
        if kind == "completed":
            self.diagnostics.timing("generation", self.state["ai"]["seconds"])
        self._emit()

    def _error(self, text, code="command"):
        self.diagnostics.error(code)
        self.state["error"] = {"message": text, "retry": self._retry is not None}
        self.state["status"] = text if text.startswith("Ошибка") else "Ошибка: " + text
        self._emit({"error": self.state["error"], "status": self.state["status"], "generating": self.session.is_generating,
                    "sttRetry": self.session.can_retry_transcription})

    def _configure(self, settings, draft=None):
        if self.library.writer:
            raise RuntimeError("Сначала завершите сохранение встречи.")
        if self.sample_recorder.active:
            raise RuntimeError("Завершите запись голосового образца перед сменой профиля.")
        if self.session.audio.running:
            raise RuntimeError("Остановите запись перед изменением подключения или устройств")
        self.agent.cancel()
        if draft is not None:
            draft.persist()
            self.profiles = draft
        self._apply_stt(settings)
        changed = self.session.configure(settings)
        if changed:
            self.speech.stop()
        if settings.get("connection_scope") != self.settings.get("connection_scope"):
            self.speech_profiles = self._load_speech_profiles(settings)
            self._sample_cache = ((), [])
            self._voice_catalog_serial += 1
            self._speech_state.update(state="idle", message="Готово", catalog=None)
        if settings.get("connection_scope") == "work":
            self.tunnel.disconnect()
        if (settings.get("active_profile_id") != self.settings.get("active_profile_id") or
                any(settings.get(key) != self.settings.get(key) for key in STT_PROFILE_KEYS)):
            self._cancel_stt_probe()
            self.state["stt"]={"state":"idle","message":"Не проверено","seconds":None}
        switched = (settings.get("active_profile_id"), settings.get("connection_scope")) != (
            self.settings.get("active_profile_id"), self.settings.get("connection_scope"))
        prefix_changed = settings.get("meeting_task_prefixes", "") != self.settings.get("meeting_task_prefixes", "")
        self.settings = settings
        if switched or self.library.token:
            self.library.reset()
        if switched or changed:
            self.diagnostics = SessionDiagnostics()
            self.state.update(answerSource="llm",memoryAuto=False,memoryAnswer=None,voiceQuestion=False,preparation=None)
            self._voice_question_generation = None
        self._job += 1
        if self._job_token:
            self._job_token.cancel()
        if self.state.get("error"):
            self.state["status"] = "Готов к работе"
        self.state.update(error=None, connection=connection_state(self._active_connection()))
        self.state["ai"]={"state":"idle","message":"Готов" if settings["llm_model"] else "Не настроено","seconds":None}
        self.state["answerCanContinue"] = False
        if changed or switched:
            self._new_meeting()
            self._reset_conversation()
            self.settings["_history_session"] = uuid.uuid4().hex
            self.session.settings["_history_session"] = self.settings["_history_session"]
            self.state.update(question="", answer="", transcript="", questionEdited=False)
        elif prefix_changed:
            self.meeting.intelligence.prefixes = task_prefixes(settings.get("meeting_task_prefixes", ""))
        self._pending_answer = self._retry = None

    def _background(self, kind, identifier=None):
        target = identifier or self.profiles.active_id
        if not target or not self.profiles.record(target)["settings"].get("llm_url"):
            raise RuntimeError("Настройте AI-подключение, чтобы проверить его.")
        if self.state.get("error"):
            self.state.update(error=None, status="Готов к работе")
        if self.state["connection"]["state"] == "busy":
            self.state["connection"] = connection_state(self._active_connection())
        self._checking = True
        self._job += 1
        self._job_profile = identifier or self.profiles.active_id
        serial, settings = self._job, self.profiles.runtime_settings(self.settings, self._job_profile)
        if self._job_token:
            self._job_token.cancel()
        token = self._job_token = CancellationToken()
        emit = weak_emit(self.events, "task")
        if self._job_profile == self.profiles.active_id:
            self.state["connection"]["state"] = "busy"
        self._emit()
        def run():
            try:
                provider = ProviderRegistry().create(settings)
                result = CapabilityChecker().check(settings, token) if kind == "check" else provider.list_models()
            except ProviderError as err:
                result = {"error": str(err), "availability": err.availability}
            except Exception:
                result = {"error": "Не удалось проверить AI. Проверьте адрес и параметры профиля.",
                          "availability": "unknown"}
            if not token.event.is_set():
                emit(serial, kind, result)
        threading.Thread(target=run, daemon=True).start()

    @staticmethod
    def _set_availability(record, state):
        if state == "auth":
            for key in ("model_ids", "model_catalog", "checks", "model_error"):
                record.pop(key, None)
            record["checks"] = {"server": "PASS", "authorization": "FAIL"}
        # A model failure or a read timeout does not invalidate a successful connection.
        if state in ("unknown", "reachable") and record.get("availability") == "online":
            return
        record["availability"] = state

    def _task_result(self, serial, kind, result):
        if serial != self._job or self._closed:
            return
        record = self.profiles.record(self._job_profile)
        self._checking = False
        error = result.get("error") if isinstance(result, dict) else None
        entries = None
        if error:
            self._set_availability(record, result.get("availability", "unknown"))
        elif kind == "check":
            entries = result.get("model_catalog")
            record["checks"] = {key: value for key, value in result.items()
                                if key in (*CHECK_FIELDS, "model", "checked_at")}
            availability = result.get("availability", "online" if result.get("authorization") == "PASS" else "unknown")
            self._set_availability(record, availability)
            if availability == "auth":
                entries = None
                error = "Доступ отклонён. Проверьте ключ и разрешения профиля."
            elif result.get("generation") == "FAIL":
                record["model_error"] = result.get("http_status") or "generation"
            elif result.get("generation") == "PASS":
                record.pop("model_error", None)
        else:
            entries = catalog(result)
            record["availability"] = "online"
            record.setdefault("checks", {}).update(server="PASS", authorization="PASS")
        if entries is not None:
            known_chat = {row["id"] for row in record.get("model_catalog", []) if row["kind"] == "chat"}
            if record.get("checks", {}).get("generation") == "PASS":
                known_chat.add(record["settings"]["llm_model"])
            for entry in entries:
                if entry["kind"] == "unknown" and entry["id"] in known_chat:
                    entry["kind"] = "chat"
            record["model_catalog"] = entries
            record["model_ids"] = chat_ids(entries)
            if uses_hub(record["settings"]):
                selected = next((row for row in entries if row["id"] == record["settings"]["llm_model"]), {})
                checks = record.setdefault("checks", {})
                if selected.get("stream") is False:
                    checks["streaming"] = "UNSUPPORTED"
                elif selected.get("stream") and checks.get("streaming") == "UNSUPPORTED":
                    checks.pop("streaming")
        if self._job_profile == self.profiles.active_id:
            self.state["connection"] = connection_state(record)
            options = self.profiles.model_options(record)
            self.settings.update(options)
            self.session.settings.update(options)
        try:
            self.profiles.persist()
        except OSError:
            self._error("Не удалось сохранить результат проверки. Проверьте доступ к файлу профилей.")
        if error:
            self._error(error)
        self._emit()

    def _cancel_stt_probe(self):
        self._stt_serial += 1
        if self._probe_token:
            self._probe_token.cancel()
        self._probe_token = None

    def _probe_stt(self):
        self._require_stt()
        if self.session.audio.running or self.state["stt"]["state"] == "checking":
            raise RuntimeError("Остановите запись или дождитесь проверки STT")
        self._cancel_stt_probe()
        serial, settings = self._stt_serial, dict(self.settings)
        token = self._probe_token = CancellationToken()
        local = settings.get("stt_api_type") == LOCAL
        language = settings.get("language", "ru") if local else "en"
        probe_file = {"en": "stt-probe.wav", "ru": "stt-probe-ru.wav", "uk": "stt-probe-uk.wav"}.get(language)
        settings["stt_timeout"] = 45
        settings["language"] = language
        self.state["stt"]={"state":"checking","message":"Загружаю и проверяю встроенный TinyASR…" if local
                           else "Проверяю синтетическую речь…","seconds":None}
        emit = weak_emit(self.events,"stt_result")
        def run():
            started=time.monotonic()
            initial_health=self.session.transcription.diagnostic_health(settings)
            if token.event.is_set():
                return
            if not local and initial_health["reachable"] and initial_health["loaded"] is False:
                emit(serial,{"state":"checking","message":"Сервер доступен, модель ещё не загружена. Проверяю речь…","seconds":None})
            try:
                if probe_file is None:
                    RECOGNIZER.prepare(settings, token)
                    emit(serial, {"state": "ready", "message": f"Модель загружена ({language}). Распознавание речи не проверено.",
                                  "seconds": round(time.monotonic() - started, 1)})
                    return
                from scipy.io import wavfile
                from meeting_helper import resample_audio
                root=Path(getattr(sys,"_MEIPASS",Path(__file__).resolve().parents[1]))
                rate,audio=wavfile.read(root / "assets" / probe_file)
                if audio.ndim==1:audio=audio[:,None]
                text=self.session._stt_call(
                    self.session.transcription.transcribe, settings, resample_audio(audio,rate,16000), token,
                    lambda *args: emit(serial, {"state":"checking", "message":retry_status(*args),
                                               "seconds":round(time.monotonic()-started,1)}))
                message = (f"TinyASR Local распознал контрольную фразу ({language})" if local
                           else "Синтетическая речь распознана") if text else "STT вернул пустой текст"
                result={"state":"ready" if text else "error","message":message}
            except GenerationCancelled:
                return
            except Exception as exc:
                result={"state":"error","message":str(exc) if isinstance(exc,RuntimeError) else "STT недоступен. Проверьте endpoint и наличие файла проверки."}
                health=self.session.transcription.diagnostic_health(settings)
                result.update(health)
                if not local and health["reachable"] and health["loaded"] is False and not isinstance(exc, STTBusyError):
                    result["message"]="Whisper доступен, но STT-модель не загружена. Проверьте загрузку модели и CUDA на сервере."
                elif not local and initial_health["reachable"] and initial_health["loaded"] is False and "таймаут" in str(exc).lower():
                    result["message"]="Таймаут STT. До запроса модель не была загружена; проверьте состояние сервера."
                    result["loadedAtStart"]=False
            result["seconds"]=round(time.monotonic()-started,1)
            if not token.event.is_set():
                emit(serial,result)
        threading.Thread(target=run,daemon=True).start()

    def _stt_result(self, serial, result):
        if not self._closed and serial==self._stt_serial:
            self.state["stt"]=result
            if result.get("state") == "error":
                self.diagnostics.error("stt")
            elif result.get("state") == "ready":
                self.diagnostics.timing("stt", result.get("seconds"))
            self._emit()

    def _devices(self):
        import sounddevice as sd
        from .audio import pyaudio
        inputs = [{"id": i, "name": d["name"]} for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]
        loopbacks = []
        if pyaudio:
            pa = pyaudio.PyAudio()
            try:
                loopbacks = [{"id": int(d["index"]), "name": d["name"]} for d in pa.get_loopback_device_info_generator()]
            finally:
                pa.terminate()
        self.state["devices"] = {"inputs": inputs, "loopbacks": loopbacks}

    def setup_hub(self):
        if self.settings.get("connection_scope") != "personal":
            raise RuntimeError("Выберите личный профиль PySufler для сопряжения.")
        if self.session.audio.running or self.session.is_generating or self.library.writer or self.library.token or self.sample_recorder.active:
            raise RuntimeError("Завершите запись и текущие операции перед сопряжением.")
        from .hub_dialog import PairDialog
        self._job += 1
        if self._job_token:
            self._job_token.cancel()
        self._checking = False
        draft = self.profiles.fork()
        dialog = PairDialog(self.parent(), draft)
        self._pairing = True
        try:
            identifier = dialog.run()
        finally:
            self._pairing = False
            dialog.deleteLater()
        if not identifier or self._closed:
            return
        self.profiles = draft
        if identifier == draft.active_id:
            self._configure(draft.runtime_settings(self.settings))
        self.state["gatewaySetup"] = {"id": identifier, "revision": uuid.uuid4().hex}
        self._background("models", identifier)

    def setup_gateway(self, initial=None):
        if self.session.audio.running or self.session.is_generating:
            raise RuntimeError("Завершите запись и генерацию перед настройкой шлюза.")
        draft = self.profiles.fork()
        item = next((p for p in draft.document["profiles"] if p.get("template") == gateway.TEMPLATE), None)
        dialog = GatewayDialog(self.parent(), draft, item["settings"] if item else initial)
        try:
            if not dialog.exec() or self._closed:
                return
            identifier = dialog.identifier
        finally:
            dialog.token.clear()
            dialog.deleteLater()
        if identifier == draft.active_id:
            self._configure(draft.runtime_settings(self.settings), draft)
        else:
            draft.persist()
            self.profiles = draft
        self.state["gatewaySetup"] = {"id": identifier, "revision": uuid.uuid4().hex}
        self._background("models", identifier)

    def _secret(self, identifier, remove=False):
        draft = self.profiles.fork()
        if not remove and draft.record(identifier).get("template") == gateway.TEMPLATE:
            raise ValueError("Для этого профиля откройте «Настроить шлюз».")
        if remove:
            key = ""
        else:
            dialog = QInputDialog(self.parent())
            dialog.setWindowTitle("PySufler · защищённый ключ")
            dialog.setLabelText("Ключ будет защищён Windows DPAPI.\nОн доступен только вашей учётной записи.")
            dialog.setTextEchoMode(QLineEdit.Password)
            dialog.setOkButtonText("Сохранить")
            dialog.setCancelButtonText("Отмена")
            mode = self.ui.get("theme", "dark")
            light = mode == "light" or (mode == "system" and QApplication.styleHints().colorScheme() == Qt.ColorScheme.Light)
            bg, text, field, focus = ("#f4f5f8", "#222635", "#ffffff", "#e2e4ff") if light else (
                "#191b20", "#ededf2", "#2b2d38", "#424559")
            dialog.setStyleSheet(f"""
                QDialog {{ background:{bg}; color:{text} }}
                QLabel {{ color:{text}; font:14px 'Segoe UI' }}
                QLineEdit, QPushButton {{ padding:9px 14px; background:{field}; color:{text};
                     border:0; border-radius:8px; font:14px 'Segoe UI' }}
                QLineEdit:focus, QPushButton:focus, QPushButton:hover {{ background:{focus} }}
            """)
            dialog.resize(520, 160)
            if not dialog.exec():
                dialog.setTextValue("")
                dialog.deleteLater()
                return
            key = dialog.textValue().strip()
            dialog.setTextValue("")
            dialog.deleteLater()
            if not key:
                return
        draft.update(identifier, {}, api_key=key)
        if identifier == draft.active_id:
            self._configure(draft.runtime_settings(self.settings), draft)
        else:
            draft.persist()
            self.profiles = draft

    @Slot(str, str, result=str)
    def dispatch(self, action, payload):
        try:
            if len(payload) > 2_000_000:
                raise ValueError("request too large")
            data = json.loads(payload or "{}")
            if not isinstance(data, dict) or contains_secret(data):
                raise ValueError("credentials cannot cross QWebChannel")
            meeting_paused = self._meeting_user_edit
            self._dispatch(action, data)
            if action.startswith(("profile:", "secret:")) or action == "model:select":
                self._job += 1
                if self._job_token:
                    self._job_token.cancel()
                if self.state["connection"]["state"] == "busy" and not self.session.is_generating:
                    self.state["connection"]["state"] = "unknown"
            if action == "question:set":
                patch = {"question": self.state["question"], "questionEdited": self.state["questionEdited"]}
                if meeting_paused != self._meeting_user_edit:
                    patch["meeting"] = self._public_meeting()
                self._emit(patch)
            elif action in ("library:play", "library:stopPreview", "library:cancel"):
                self.library.emit_activity()
            elif not action.startswith("stt:dictionary"):
                # Dictionary actions emit a transient result for the open editor.
                # A following snapshot would replace it in the same React update.
                self._emit()
            return '{"ok":true}'
        except Exception as exc:
            message = str(exc) if isinstance(exc, RuntimeError) else "Не удалось выполнить действие. Проверьте параметры и доступ к локальным файлам."
            if action.startswith("library:calendarSync"):
                self.library.calendar_sync.error = message
                self.library.refresh_calendar()
            elif action.startswith("library:"):
                self.library.notice_scope = "memory" if action.startswith("library:memory") and action != "library:memorySource" else "meetings"
                self.library.error = message
                self.library.emit_activity(include_scope=True)
            else:
                self._error(message)
            return '{"ok":false}'

    def _dispatch(self, action, data):
        if getattr(self, "_pairing", False):
            raise RuntimeError("Завершите сопряжение в открытом окне.")
        if self.updates.busy == "stage" and action != "update:cancel" and not action.startswith(("window:", "ui:")):
            raise RuntimeError("Дождитесь сохранения резервной копии и новой версии.")
        try:
            if self.updates.dispatch(action, data):
                return
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        if self.documents.dispatch(action, data):
            if action in ("document:add", "document:paste", "document:remove", "document:allow",
                          "document:revoke", "document:configure"):
                self.state["answerCanContinue"] = False
            return
        if action.startswith("library:"):
            self.library.dispatch(action[8:], data)
            return
        if self.library.writer and (action.startswith(("stt:", "profile:", "secret:")) or
                action in ("model:select", "settings:save", "speech:recordStart", "speech:samplePlay", "gateway:setup")):
            raise RuntimeError("Сначала завершите запись в разделе «Совещания».")
        if self.agent.dispatch(action, data):
            return
        if action == "ui:ready":
            mark("react-ready")
            self.updates.confirm_started()
            self.ready.emit()
        elif action == "diagnostics:export":
            destination, _ = QFileDialog.getSaveFileName(
                self.parent(), "Сохранить обезличенную диагностику", "PySufler-diagnostics.json", "JSON (*.json)")
            if destination:
                try:
                    atomic_json(Path(destination), self._diagnostic_summary())
                except OSError as exc:
                    raise RuntimeError("Не удалось сохранить диагностический отчёт.") from exc
        elif action.startswith("speech:"):
            try:
                self._dispatch_speech(action, data)
            except ValueError as exc:
                self._speech_result("error", str(exc))
                raise RuntimeError(str(exc)) from exc
        elif action == "ui:update":
            patch = {key: value for key, value in data.items() if key in ("theme", "collapsed", "split", "topmost", "questionFont", "answerFont", "compactQuestionCollapsed", "quickAnswers", "onboardingDone", "dialogueBarge")}
            if patch.get("theme", "dark") not in ("dark", "light", "system"):
                raise ValueError("theme")
            if "split" in patch:
                patch["split"] = max(25, min(70, float(patch["split"])))
            for key in ("questionFont", "answerFont"):
                if key in patch:
                    patch[key] = max(14,min(28,int(patch[key])))
            for key in ("topmost", "collapsed", "compactQuestionCollapsed", "quickAnswers", "onboardingDone", "dialogueBarge"):
                if key in patch and not isinstance(patch[key], bool):
                    raise ValueError("boolean preference")
            self.ui.update(patch)
            self.window_action.emit("preferences", json.dumps(self.ui))
        elif action == "window:mode":
            self.ui["mode"] = "compact" if self.ui["mode"] == "full" else "full"
            self.window_action.emit("mode", self.ui["mode"])
        elif action in ("window:minimize", "window:maximize", "window:close"):
            self.window_action.emit(action.split(":")[1], "")
        elif action == "question:set":
            self._meeting_user_edit = True
            self.state.update(question=str(data.get("text", "")), questionEdited=True)
        elif action == "question:transcript":
            self._meeting_selected = None
            self._set_stt_question(self.state["transcript"], preview=self.session.audio.running, edited=False)
        elif action == "meeting:mode":
            mode = data.get("mode")
            if mode not in ("manual", "assisted", "automatic"):
                raise ValueError("meeting mode")
            if self.session.audio.running and self.meeting.mode == "manual" and mode != "manual":
                raise RuntimeError("Остановите запись, чтобы включить раздельное распознавание MIC и SYS")
            if mode != "automatic" and self.meeting.mode == "automatic" and self._meeting_running:
                self._end_meeting_answer("cancelled")
                self.agent.cancel()
                self.session.cancel_answer()
            self.meeting.mode = mode
            self._meeting_user_edit = False
        elif action == "meeting:select":
            item = next((q for q in self.meeting.public()["questions"] if q["id"] == data.get("id")), None)
            if item is None:
                raise RuntimeError("Вопрос больше не доступен")
            if self.session.is_generating:
                raise RuntimeError("Дождитесь ответа или остановите генерацию")
            self._meeting_selected = item["id"]
            self._set_stt_question(item["text"])
        elif action == "meeting:stop":
            self.meeting.mode = "manual"
            self._end_meeting_answer("cancelled")
            self.agent.cancel()
            self.session.cancel_answer()
            if self.library.job == "assistantMemory":
                self.library.token.cancel()
        elif action.startswith("intelligence:"):
            live = self.meeting.intelligence
            if action == "intelligence:confirm":
                if type(data.get("confirmed")) is not bool:
                    raise ValueError("Invalid review state")
                live.confirm(data.get("id"), data["confirmed"])
            elif action == "intelligence:select":
                live.select(data.get("task"))
            elif action == "intelligence:mic":
                if not self.session.audio.running:
                    raise RuntimeError("Включите суфлёр, чтобы взять последнюю реплику MIC.")
                turn = next((turn for _, turn, _ in reversed(live.turns.values()) if turn["source"] == "mic"), None)
                if not turn:
                    raise RuntimeError("Дождитесь завершённой реплики микрофона.")
                self._set_stt_question(turn["quote"])
            elif action == "intelligence:ask":
                question = data.get("question")
                if not isinstance(question, str) or not 1 <= len(question.strip()) <= 1600:
                    raise ValueError("Invalid question")
                if not self._quick_meeting_answer(question.strip(), details=data.get("details") is True, explicit=True):
                    raise RuntimeError("Выберите быстрый вопрос или обычный поиск Copilot.")
            elif action in ("intelligence:history", "intelligence:status"):
                task = live.view()["selected"]
                if not task:
                    raise RuntimeError("Выберите задачу в сводке.")
                if self.session.is_generating or self.library.job == "assistantMemory":
                    raise RuntimeError("Дождитесь ответа или остановите генерацию.")
                question = ("Что обсуждали раньше по задаче " if action == "intelligence:history"
                            else "Какой текущий статус задачи ") + task + "?"
                if action == "intelligence:history":
                    self.library.assistant_memory("memory", question, local_only=True, details=True)
                else:
                    self.library.assistant_copilot("sources", question, details=True,
                                                   confirmed=data.get("confirmed") is True, exact_resource=True)
                self._intelligence_followup = ""
                self.state.update(question=question, questionEdited=True, answer="", memoryAnswer=None, error=None)
            else:
                raise ValueError("Unknown meeting intelligence action")
        elif action in ("copilot:prepare", "copilot:check"):
            if data.get("confirmed") is not True:
                raise RuntimeError("Подтвердите проверку выбранных сервисов.")
            if self.session.is_generating or self.library.token:
                raise RuntimeError("Сначала завершите текущее действие.")
            self.library.prepare_copilot(warm=data.get("warm") is True, sources_only=action == "copilot:check")
            self.state["preparation"] = None
        elif action in ("copilot:select", "copilot:grant", "copilot:revoke"):
            access = self.library.live_sources
            if action == "copilot:revoke":
                access.revoke()
                if self.library.job == "assistantMemory" and self.library.token:
                    self.library.token.cancel()
                if self.state["dialogue"] and self.session.is_generating:
                    self._stop_dialogue_reply()
            elif self.library.token or (self.state["dialogue"] and self.session.is_generating):
                raise RuntimeError("Остановите поиск перед изменением операций.")
            elif action == "copilot:select":
                access.choose(self.library.copilot_tools(selected=False), data.get("ids"))
            else:
                if data.get("confirmed") is not True:
                    raise RuntimeError("Подтвердите временное разрешение.")
                access.grant(self.library.copilot_tools(), data.get("ids"), data.get("resource"))
        elif action == "copilot:open":
            index = data.get("index")
            sources = (self.state.get("memoryAnswer") or {}).get("copilotSources", ())
            if type(index) is not int or not 0 <= index < len(sources):
                raise RuntimeError("Источник ответа больше не доступен.")
            link = copilot.safe_link(sources[index].get("url"))
            if not link or not QDesktopServices.openUrl(QUrl(link)):
                raise RuntimeError("Не удалось открыть ссылку в браузере.")
        elif action == "answer:source":
            mode = data.get("mode")
            if mode not in ("llm", "auto", "memory", "mixed", "calendar", *copilot.MODES) or self.library.job == "assistantMemory" or self.session.is_generating:
                raise RuntimeError("Остановите ответ перед изменением источника.")
            if mode != self.state["answerSource"]:
                self.state.update(answerSource=mode,memoryAuto=False,answerCanContinue=False)
                self.state["workspacePlan"] = False
        elif action == "answer:memoryAuto":
            if data.get("enabled") is True and (data.get("confirmed") is not True or self.state["answerSource"] not in ("memory", "mixed")):
                raise RuntimeError("Выберите память и подтвердите автоматическую передачу.")
            self.state["memoryAuto"] = data.get("enabled") is True
            if self.state["memoryAuto"]:
                self._meeting_user_edit = False
        elif action == "workspace:plan":
            if self.session.is_generating or self.state.get("dialogue"):
                raise RuntimeError("Остановите текущий разговор перед переключением режима.")
            if data.get("enabled") is True and (uses_hub(self.settings) or self.state["answerSource"] != "llm"):
                raise RuntimeError("Для многоэтапного запроса выберите прямой AI-профиль и «Обычный ответ».")
            self.state["workspacePlan"] = data.get("enabled") is True
        elif action == "answer:request":
            question = str(data.get("question", self.state["question"])).strip()
            if not question:
                raise RuntimeError("Введите вопрос или запишите речь")
            correction = self.state.get("sttCorrection")
            if correction and correction.get("conflicts") and question == correction["corrected"].strip():
                raise RuntimeError("Уточните спорный термин в поле вопроса перед отправкой.")
            if self.state["answerSource"] == "auto":
                if self.session.is_generating or self.library.job == "assistantMemory":
                    raise RuntimeError("Дождитесь завершения текущего ответа.")
                self._auto_request(question, details=data.get("details") is True)
                return
            if self.state["answerSource"] == "calendar":
                if self.session.is_generating or self.library.token:
                    raise RuntimeError("Дождитесь завершения текущего действия.")
                self.library.assistant_calendar(question)
                self._begin_memory_turn(question)
                self.state.update(question=question, answer="", memoryAnswer=None, error=None)
                return
            if not self.state["workspacePlan"] and not self.documents.authorized() and self.state["answerSource"] != "sources" and self._quick_meeting_answer(
                    question, details=data.get("details") is True):
                return
            if self.state["answerSource"] == "llm":
                self._request_answer(question, details=data.get("details") is True, dialogue_turn=bool(self.state["dialogue"]))
            elif self.state["answerSource"] in copilot.MODES:
                if len(question) > 1600:
                    raise RuntimeError("Для поиска сократите вопрос до 1600 символов.")
                self._retry = None
                self.library.assistant_copilot(self.state["answerSource"], question, details=data.get("details") is True,
                                               confirmed=data.get("confirmed") is True)
                self._begin_memory_turn(question)
                self.state.update(question=question, answer="", memoryAnswer=None, error=None)
            else:
                if data.get("confirmed") is not True:
                    raise RuntimeError("Подтвердите использование памяти для этого ответа.")
                self._memory_request(question, self.state["answerSource"],details=data.get("details") is True)
        elif action == "answer:continue":
            if (self.state["answerSource"] not in ("llm", "auto") or not self.state.get("answerCanContinue")
                    or self._budget_scope != self._workspace_access()
                    or self.session.is_generating or self.library.job == "assistantMemory"):
                raise RuntimeError("Продолжение доступно для последнего ответа, остановленного по лимиту.")
            previous = self.state["answer"]
            self._continuation_prefix = previous
            if not self.session.request_answer(self._budget_question, continue_from=previous):
                self._continuation_prefix = ""
                self.state["answerCanContinue"] = False
                raise RuntimeError("Ответ уже недоступен для продолжения.")
            self.state.update(generationUsage=None, answerCanContinue=False)
        elif action == "answer:cancel":
            if self.state["dialogue"]:
                self._dialogue_speech.cancel()
                self.speech.stop()
            if self.library.job == "assistantMemory":
                self.library.token.cancel()
            if self._meeting_running:
                self._meeting_user_edit = True
            self._end_meeting_answer("cancelled")
            self.agent.cancel()
            self.session.cancel_answer()
        elif action in ("session:clear", "meeting:new", "conversation:new"):
            if getattr(self, "_smart_generation", None) is not None:
                raise RuntimeError("Сначала остановите оперативную расшифровку встречи.")
            if action == "conversation:new" and (self.session.audio.running or self.session.is_generating):
                raise RuntimeError("Остановите запись или ответ перед началом нового разговора.")
            if action == "meeting:new" and self.session.audio.running:
                raise RuntimeError("Остановите запись перед началом новой встречи")
            if action != "conversation:new":
                self._new_meeting()
            self.agent.cancel()
            if self.library.job == "assistantMemory":
                self.library.reset()
            if self.state["dialogue"]:
                self._dialogue_speech.cancel()
                self.speech.stop()
                self.session.interrupt()
            self.session.clear()
            self._reset_conversation()
            self._voice_question_generation = None
            self.state["dialogue"] = False
            self.state.update(question="", answer="", transcript="", questionEdited=False, error=None,
                              memoryAnswer=None, voiceQuestion=False, preparation=None)
            self._retry = self._pending_answer = None
            self.settings.pop("_history_session", None)
            self.state["ai"]={"state":"idle","message":"Готов","seconds":None}
        elif action == "record:dialogue":
            if self.state["dialogue"]:
                self._dispatch("record:toggle", {})
                return
            require_chat(self._active_connection(), self.settings["llm_model"])
            if (data.get("confirmed") is not True or self.session.audio.running or uses_hub(self.settings)
                    or self.settings.get("connection_scope") != "personal"
                    or not self.settings.get("live_transcription") or has_separate_live(self.settings)
                    or self.settings.get("stt_full_repass")
                    or not self.settings.get("mic_enabled") or self.state["answerSource"] not in ("llm", "auto")):
                raise RuntimeError("Для диалога выберите личный прямой AI-профиль, MIC, Live STT без второго прохода и источник AI")
            self._dispatch("record:toggle", {"dialogue": _DIALOGUE_START,
                                             "sources": data.get("sources") is True})
        elif action == "dialogue:repeat":
            self._repeat_dialogue()
        elif action == "dialogue:detail":
            if self.state["dialogue"] and not self.speech.busy() and self._dialogue_last_answer:
                self._request_answer("Объясни предыдущий ответ подробнее.", automatic=True,
                                     details=True, dialogue_turn=True)
        elif action in ("record:toggle", "record:voiceQuestion"):
            if getattr(self, "_smart_generation", None) is not None:
                raise RuntimeError("Управляйте оперативной расшифровкой в разделе «Совещания».")
            voice = action == "record:voiceQuestion"
            if self.session.audio.running:
                if voice and not self.state["voiceQuestion"]:
                    raise RuntimeError("Остановите текущую запись перед голосовым вопросом.")
                self._stt_started=time.monotonic()
                self.state["stt"]={"state":"processing","message":"Распознаю…","seconds":None}
                if self.state["dialogue"]:
                    self.state.update(dialogue=False, dialoguePhase="")
                    self._dialogue_speech.cancel()
                    self.speech.stop()
                    self.session.cancel_answer()
                self.session.stop_recording()
            else:
                if self.sample_recorder.active:
                    raise RuntimeError("Сначала завершите запись голосового образца.")
                self._require_stt()
                self.library.stop_preview()
                self.agent.cancel()
                self._cancel_stt_probe()
                self.settings.setdefault("_history_session", uuid.uuid4().hex)
                self._end_meeting_answer("cancelled")
                capture_start = time.monotonic()
                dialog = data.get("dialogue") is _DIALOGUE_START
                runtime = {**self.settings, "_meeting_split_sources": not voice, "_dialogue": dialog,
                           "_dialogue_barge": dialog and self.ui.get("dialogueBarge", False)}
                if dialog:
                    runtime["system_audio_enabled"] = False
                if voice:
                    runtime.update(mic_enabled=True, system_audio_enabled=False, stt_processing_mode="final",
                                   live_transcription=False, _meeting_split_sources=False)
                self.session.start_recording(runtime)
                self.state["dialogue"] = dialog
                self._dialogue_sources_enabled = dialog and data.get("sources") is True
                self._dialogue_focus = ""
                self._dialogue_previous = ""
                self._dialogue_utterance = dialogue.Utterance()
                self._dialogue_speech.cancel()
                self.state.update(dialoguePhase="Слушаю" if dialog else "", dialogueLookup="", sttCorrection=None)
                self._dialogue_heard_at = 0.
                self._dialogue_stopped_until = 0.
                self._dialogue_interrupted = False
                if not voice:
                    self.meeting.new_capture(capture_start)
                self._voice_question_generation = self.session.generation if voice else None
                self.state["voiceQuestion"] = voice
                if voice:
                    self.state.update(question="",transcript="",questionEdited=False)
                self._record_started = time.monotonic()
                self._stt_started = None
                self.state["stt"]={"state":"listening","message":"Слушаю","seconds":None}
            self._emit({"audio": self.audio_state()})
        elif action == "devices:refresh":
            if self.session.audio.running:
                raise RuntimeError("Остановите запись перед обновлением устройств")
            self._devices()
        elif action == "settings:save":
            updates = {key: value for key, value in data.items() if key in GLOBAL_KEYS}
            for key in ("mic_enabled", "system_audio_enabled", "auto_system_loopback", "live_transcription", "save_history", "diagnostic_mode"):
                if key in updates and not isinstance(updates[key], bool):
                    raise ValueError("boolean setting")
            for key in ("input_device", "system_audio_device"):
                if key in updates and updates[key] is not None and (type(updates[key]) is not int or updates[key] < 0):
                    raise ValueError("device setting")
            for key, (low, high) in {"live_chunk_seconds": (1, 30), "chunk_seconds": (1, 120), "buffer_minutes": (1, 120)}.items():
                if key in updates and (type(updates[key]) not in (int, float) or not low <= updates[key] <= high):
                    raise ValueError("numeric setting")
            if "system_audio_device" in updates:
                updates["auto_system_loopback"] = updates["system_audio_device"] is None
            if "whisper_url" in updates:
                if updates["whisper_url"] == public_url(self.settings["whisper_url"]):
                    updates["whisper_url"] = self.settings["whisper_url"]
                elif public_url(updates["whisper_url"]) != updates["whisper_url"]:
                    raise RuntimeError("Не указывайте секреты в URL сервиса")
            if not isinstance(updates.get("mic_enabled", True), bool):
                raise ValueError("mic flag")
            settings = {**self.settings, **updates}
            settings["mix_mic_and_system_audio"] = bool(settings["mic_enabled"] and settings["system_audio_enabled"])
            stt_updates = {k: v for k, v in updates.items() if k in
                           ("whisper_url", "language", "live_transcription", "live_chunk_seconds", "chunk_seconds")}
            if stt_updates and self._stt_bound:
                stt_draft = self.stt_profiles.fork()
                if "live_transcription" in stt_updates:
                    stt_updates["stt_processing_mode"] = "live" if stt_updates["live_transcription"] else "final"
                stt_draft.update(stt_draft.active_for_ai(self.settings["active_profile_id"]), stt_updates)
                stt_draft.persist()
                self.stt_profiles = stt_draft
            self._configure(settings)
            save_global_settings({k: v for k, v in self.settings.items() if not k.startswith("_")})
        elif action == "gateway:setup":
            self.setup_gateway()
        elif action == "hub:pair":
            self.setup_hub()
        elif action == "profile:activate":
            draft = self.profiles.fork()
            if data["id"] != "":
                item = draft.record(data["id"])
                require_chat(item, item["settings"]["llm_model"])
            draft.activate(data["id"])
            self._configure(draft.runtime_settings(self.settings), draft)
        elif action == "model:select":
            draft = self.profiles.fork()
            name = str(data["model"]).strip()
            require_chat(draft.record(draft.active_id), name)
            draft.update(draft.active_id, {"llm_model": name})
            retry_question = self.state["question"] if self.state["ai"]["state"] == "error" else ""
            self._configure(draft.runtime_settings(self.settings), draft)
            if retry_question:
                # Only a model switch inside this same profile. Never auto-send it.
                self.state.update(question=retry_question, questionEdited=True)
        elif action == "profile:save":
            draft = self.profiles.fork()
            identifier = data.get("id") or draft.create(str(data.get("name", "Новый профиль")), data["settings"]["llm_api_type"])
            current_url = draft.record(identifier)["settings"]["llm_url"]
            if data["settings"].get("llm_url") == public_url(current_url):
                data["settings"]["llm_url"] = current_url
            elif public_url(data["settings"].get("llm_url", "")) != data["settings"].get("llm_url", ""):
                raise RuntimeError("Введите API-ключ в защищённом окне, а не в URL")
            draft.update(identifier, data["settings"], name=str(data.get("name", "Профиль")), scope=data.get("scope", "personal"))
            item = draft.record(identifier)
            if item["settings"]["llm_model"].strip():
                require_chat(item, item["settings"]["llm_model"])
            if not data.get("id") and not self.profiles.active_id:
                scope = item["scope"]
                stt = self.stt_profiles.fork()
                local_id = next((p["id"] for p in stt.document["profiles"]
                                 if p["scope"] == scope and p["settings"]["stt_api_type"] == LOCAL), None)
                if local_id is None:
                    local_id = stt.create("TinyASR Local", {"stt_api_type": LOCAL}, scope=scope)
                stt.bind_ai_profile(identifier, local_id, scope=scope)
                stt.persist()
                self.stt_profiles = stt
            if identifier == draft.active_id:
                self._configure(draft.runtime_settings(self.settings), draft)
            else:
                draft.persist()
                self.profiles = draft
        elif action in ("profile:duplicate", "profile:delete"):
            draft = self.profiles.fork()
            if action.endswith("duplicate"):
                draft.duplicate(data["id"])
            else:
                draft.delete(data["id"])
            if draft.active_id != self.profiles.active_id:
                self._configure(draft.runtime_settings(self.settings), draft)
            else:
                draft.persist()
                self.profiles = draft
        elif action in ("secret:edit", "secret:remove"):
            self._secret(data["id"], action.endswith("remove"))
        elif action in ("stt:save", "stt:select", "stt:delete"):
            self._edit_stt(action, data)
        elif action in ("stt:modelDownload", "stt:modelCancel", "stt:modelRemove"):
            self._edit_local_models(action, data)
        elif action in ("stt:dictionaryPreview", "stt:dictionaryImport", "stt:dictionaryExport"):
            self._edit_stt_dictionary(action, data)
        elif action == "stt:retry":
            self.session.retry_transcription()
        elif action == "stt:exportRetryAudio":
            folder = QFileDialog.getExistingDirectory(self.parent(), "Сохранить дорожки MIC и SYS")
            if folder:
                if str(folder).startswith(("\\", "//")):
                    raise RuntimeError("Выберите локальный каталог.")
                self.session.export_retry_audio(folder)
                self.state["status"] = "Аудиодорожки сохранены в WAV"
        elif action == "stt:check":
            self._probe_stt()
        elif action in ("models:refresh", "connection:check", "connection:probe"):
            self._retry = (action, {"id": data["id"]} if data.get("id") else {})
            self._background("check" if action == "connection:check" else "models", data.get("id"))
        elif action == "clipboard:copy":
            field = data.get("field")
            if field not in ("answer", "question"):
                raise ValueError("clipboard field")
            QApplication.clipboard().setText(self.state[field])
        elif action == "clipboard:code":
            text=str(data.get("text",""))
            if text not in self.state["answer"]:
                raise ValueError("code is not in active answer")
            QApplication.clipboard().setText(text)
        elif action in ("history:copy", "history:delete"):
            entry=next(item for item in self._history_entries() if item["id"]==data["id"])
            if action.endswith("delete"):
                self.history.delete(self.settings["active_profile_id"],entry["id"])
            else:
                QApplication.clipboard().setText((entry.get("question","")+"\n\n"+entry["text"]).strip() if entry["kind"]=="answer" else entry["text"])
        elif action == "history:clear":
            self.history.clear(self.settings["active_profile_id"])
        elif action == "history:open":
            entry = next(item for item in self.history.list(self.settings["active_profile_id"]) if item["id"] == data["id"])
            if self.session.audio.running:
                raise RuntimeError("Остановите запись перед открытием разговора.")
            if self.library.job == "assistantMemory":
                self.library.reset()
            self.agent.cancel()
            self.speech.stop()
            self.session.clear()
            self._new_meeting()
            self._reset_conversation()
            self.settings["_history_session"] = entry.get("session") or uuid.uuid4().hex
            self._resume_conversation(entry)
            self.state.update(question=(entry.get("question") or entry["text"]) if entry["kind"] == "question" else entry.get("question", ""),
                              answer=entry["text"] if entry["kind"] == "answer" else "", transcript="", questionEdited=True)
        elif action == "error:retry":
            if self._retry:
                retry, values = self._retry
                self._dispatch(retry, values)
        elif action == "error:dismiss":
            self.state["error"] = None
        else:
            raise ValueError("unknown action")

    def _workspace_access(self):
        workspace = bool(self.state.get("workspacePlan"))
        if workspace or self.documents.authorized():
            return (self.documents.identity(), self.documents.approved,
                    self.documents.grant_revision, self.documents.vision, workspace)
        return None

    def _reset_conversation(self):
        self._clear_generation_budget()
        self._memory_focus = ("", "")
        self._document_followup = False
        self._dialogue_context.clear()
        self._dialogue_speech.cancel()
        self._dialogue_last_answer = ""
        self._dialogue_focus = ""
        self._voice_draft = ""
        self._memory_turn = None
        self.state["workspacePlan"] = False
        self.documents.reset()

    def _clear_generation_budget(self):
        self.state.update(generationUsage=None, answerCanContinue=False)
        self._budget_scope = None
        self._budget_question = ""
        self._continuation_prefix = ""

    def _resume_conversation(self, entry):
        session_id = entry.get("session")
        rows = [item for item in reversed(self._history_entries())
                if session_id and item.get("session") == session_id] if session_id else [entry]
        previous = None
        for item in rows:
            question = item.get("question") or ""
            private = bool(item.get("private") or item.get("document"))
            channel = item.get("channel") or ("voice" if item.get("rawQuestion") else "text")
            if item["kind"] == "question":
                previous = question or item["text"]
                self._dialogue_context.add("user", previous, channel=channel, private=private)
            else:
                if question and question != previous:
                    self._dialogue_context.add("user", question, channel=channel, private=private)
                self._dialogue_context.add("assistant", item["text"], channel=channel, private=private)
                if not private and question:
                    self.session.history.add_exchange(question, item["text"])
                self._dialogue_last_answer = item["text"]
                previous = None

    def _load_speech_profiles(self, settings):
        work = settings.get("connection_scope") == "work"
        filename = "work_tts_profiles.json" if work else "tts_profiles.json"
        return SpeechProfiles(self.profiles.path.parent / filename, windows_only=work)

    def _public_speech(self):
        store = self.speech_profiles
        samples = store.profiles[store.active].samples
        if samples != self._sample_cache[0]:
            self._sample_cache = (samples, store.sample_info())
        return {**self._speech_state, **store.public(), **self.speech.telemetry(),
                "pronunciation": self._pronunciation()[1], "pronunciationProfile": self.profiles.active_id,
                "modes": self._voice_modes(),
                "sampleIds": list(samples), "sampleInfo": self._sample_cache[1],
                "home": self.tunnel.snapshot(), "work": self.settings.get("connection_scope") == "work",
                "samplePeak": self.sample_recorder.peak() if self.sample_recorder.active else 0,
                "recordingSample": self.sample_recorder.active, "recordingSeconds": self.sample_recorder.seconds()}

    def _speech_result(self, state, message):
        if not self._closed:
            if state == "error":
                self._dialogue_speech.cancel()
                self.diagnostics.error("tts")
            self._speech_state.update(state=state, message=message)
            self._emit({"speech": self._public_speech()})

    def _speech_draft(self, data):
        profile = self.speech_profiles.profiles[self.speech_profiles.active]
        draft = data.get("profile")
        if not isinstance(draft, dict):
            return profile
        identifier = draft.get("id") or uuid.uuid4().hex
        samples = profile.samples if identifier == profile.id else ()
        return SpeechProfiles.validate({**asdict(SpeechProfile(identifier)), **draft,
                                        "id": identifier, "samples": samples})

    def _voice_catalog(self, profile):
        if self.settings.get("connection_scope") == "work" and profile.engine != "windows":
            raise ValueError("Для рабочего AI-профиля доступна озвучка Windows на этом ПК.")
        if profile.home:
            self.tunnel.require()
        self._voice_catalog_serial += 1
        serial = self._voice_catalog_serial
        key = {"engine": profile.engine, "url": profile.url}
        self._speech_state["catalog"] = {**key, "state": "checking", "voices": []}
        done = weak_emit(self.events, "voice_catalog")
        def retrieve():
            try:
                voices = available_voices(profile)
                done(serial, {**key, "state": "online" if voices is not None else "unsupported",
                              "voices": voices or []})
            except ValueError as exc:
                done(serial, {**key, "state": "offline", "voices": [], "message": str(exc)})
        threading.Thread(target=retrieve, daemon=True).start()

    def _voice_catalog_result(self, serial, data):
        if not self._closed and serial == self._voice_catalog_serial:
            self._speech_state["catalog"] = data
            self._emit({"speech": self._public_speech()})

    def _finish_voice_recording(self):
        data = self.sample_recorder.finish(guided=self._guided)
        self.speech_profiles.add_samples([data], consent=True, replace=self._replacing)
        self._speech_result("idle", "Проверка сигнала пройдена. Прослушайте запись.")

    def _pronunciation(self):
        store = PronunciationStore(self.profiles.path.parent, self.profiles.active_id,
                                   self.settings.get("connection_scope", "personal"))
        if self._pronunciation_cache[0] != store.path:
            self._pronunciation_cache = (store.path, store.read())
        return store, self._pronunciation_cache[1]

    def _voice_modes(self):
        store, _ = self._pronunciation()
        if self._voice_modes_cache[0] != store.path:
            self._voice_modes_cache = (store.path, store.voice_modes())
        modes = self._voice_modes_cache[1]
        voices = self.speech_profiles.profiles
        references = {mode: voice for mode, voice in modes["voices"].items()
                      if voice in voices and (mode != "owner" or (
                          voices[voice].engine == "xtts" and voices[voice].samples and voices[voice].home))}
        return {"active": modes["active"], "voices": references}

    def _answer_voice(self):
        store = self.speech_profiles
        modes = self._voice_modes()
        mode = modes["active"]
        voice = modes["voices"].get(mode)
        if mode == "owner" and not voice:
            raise ValueError("Назначьте сохранённый собственный голос режиму «Мой голос».")
        return store.profiles[voice or store.active]

    def _speech_options(self, *, answer=False, override=None):
        options = self._pronunciation()[1] if override is None else override
        if answer:
            style = {"brief": "brief", "natural": "natural"}.get(self._voice_modes()["active"])
            if style:
                options = {**options, "enabled": True, "style": style}
        return options

    def _accent_for(self, options):
        endpoint = options.get("ruaccent_url", "")
        scope = self.settings.get("connection_scope")
        if options["enabled"] and options["accents"] and endpoint and scope != "work":
            return pronunciation.cached_accentuator(endpoint, self.profiles.active_id, scope)
        return None

    def _speak(self, text, *, answer=False, profile=None, comparison=None, pronunciation_options=None,
               model_style=None, playback=True):
        if self.sample_recorder.active:
            raise ValueError("Сначала завершите запись голосового образца.")
        profile = profile or (self._answer_voice() if answer else
                              self.speech_profiles.profiles[self.speech_profiles.active])
        if self.settings.get("connection_scope") == "work" and profile.engine != "windows":
            raise ValueError("Рабочий ответ можно озвучить только через Windows на этом ПК.")
        if answer and (self.state.get("memoryAnswer") or {}).get("copilot"):
            text = re.sub(r"(?:https?://|www\.)[^\s)>]+", "", text)
            text = re.sub(r"(?<!\w)(?:[\w.-]+(?:/[\w.-]+)+[!#]\d+|[A-Z][A-Z0-9_]{1,14}-[1-9]\d*)(?!\w)", "", text)
        original = text
        prepare = None
        options = self._speech_options(answer=answer, override=pronunciation_options)
        if comparison == "raw":
            profile = replace(profile, pronounce=False)
        elif options["enabled"] or comparison == "prepared":
            options = {**options, "enabled": True}
            call = self._accent_for(options)
            if call is not None:
                def prepare(value, token):
                    def accent(sentence):
                        token.check()
                        return call(sentence)
                    try:
                        return pronunciation.prepare(value, options, profile.engine, accentuator=accent)
                    except ValueError:
                        token.check()
                        return pronunciation.prepare(value, options, profile.engine)
            else:
                text = pronunciation.prepare(text, options, profile.engine)
            profile = replace(profile, pronounce=False)
        elif answer and not profile.pronounce:
            text = oral.prepare(text, expand=self.settings.get("spoken_answers", False))
        speech_style = None
        if answer and options["expressive"] and options["expressive_strength"]:
            selected = expressive.for_sentence(model_style, original) if model_style is not None else expressive.infer_style(original)
            inferred = expressive.with_strength(selected, options["expressive_strength"] / 100)
            if profile.engine in ("windows", "piper", "piper_local") or profile.home:
                # Apply to this playback job only. The profile keeps the user's defaults.
                profile = replace(profile, speed=max(.6, min(1.8, profile.speed * inferred.pace)))
            if profile.engine == "windows":
                speech_style = inferred
            elif (profile.home or profile.engine == "piper_local") and inferred.pause_ms:
                profile = replace(profile, pause_ms=max(profile.pause_ms, inferred.pause_ms))
        if profile.engine == "xtts" and not profile.samples:
            raise ValueError("Добавьте образец своего голоса перед синтезом XTTS.")
        if profile.engine == "xtts" and not profile.home:
            raise ValueError("Для передачи образцов выберите XTTS через SSH.")
        if profile.home:
            self.tunnel.require(profile.pcm_stream)
        self.speech.enqueue(text, profile, tuple(self.speech_profiles.sample_path(s) for s in profile.samples),
                            work=self.settings.get("connection_scope") == "work",
                            echo_text=original if prepare or text != original else None,
                            prepare=prepare, speech_style=speech_style, playback=playback)

    def _dispatch_speech(self, action, data):
        store = self.speech_profiles
        if store.windows_only and action in {
            "speech:recordStart", "speech:recordStop", "speech:samples", "speech:samplePlay",
            "speech:sampleDelete", "speech:clearSamples",
        }:
            raise ValueError("Работа с образцами доступна только в личном профиле.")
        if self.sample_recorder.active and action not in ("speech:recordStop", "speech:recordCancel", "speech:stop"):
            raise ValueError("Сначала завершите запись голосового образца.")
        if action == "speech:voiceModes":
            if self.speech.busy() or self.session.is_generating or self.library.job == "assistantMemory":
                raise ValueError("Дождитесь окончания ответа перед сменой голосового режима.")
            target, _ = self._pronunciation()
            modes = target.validate_modes(data)
            for mode, voice in modes["voices"].items():
                profile = store.profiles.get(voice)
                if not profile or (mode == "owner" and
                                   (profile.engine != "xtts" or not profile.samples or not profile.home)):
                    raise ValueError("Выберите доступный голос в текущем контуре.")
            if modes["active"] == "owner" and "owner" not in modes["voices"]:
                raise ValueError("Сначала назначьте собственный голос.")
            target.save_modes(modes)
            self._voice_modes_cache = (target.path, modes)
            return
        if action.startswith("speech:pronunciation"):
            target, current = self._pronunciation()
            if action == "speech:pronunciationSave":
                target.save(data)
                self._pronunciation_cache = (target.path, target.read())
            elif action == "speech:pronunciationCompare":
                variant = data.get("variant")
                if variant not in ("raw", "prepared", "both"):
                    raise ValueError("Выберите вариант произношения.")
                text = str(data.get("text") or TEST_TEXT)
                profile = self._speech_draft(data)
                options = pronunciation.validate(data.get("options", current))
                for item in (("raw", "prepared") if variant == "both" else (variant,)):
                    self._speak(text, profile=profile, comparison=item, pronunciation_options=options)
            elif action in ("speech:pronunciationImport", "speech:pronunciationExport"):
                importing = action.endswith("Import")
                choose = QFileDialog.getOpenFileName if importing else QFileDialog.getSaveFileName
                filename, _ = choose(self.parent(), "Словарь произношения",
                                     "" if importing else "pronunciation.json", "JSON (*.json)")
                if filename:
                    path = Path(filename)
                    if path.is_symlink() or str(path).startswith(("\\\\", "//")):
                        raise RuntimeError("Выберите обычный локальный файл.")
                    if importing:
                        target.save(target.load_file(path))
                        self._pronunciation_cache = (target.path, target.read())
                    else:
                        atomic_json(path, current)
            else:
                raise ValueError("Неизвестное действие произношивания.")
        elif action in ("speech:connect", "speech:disconnect", "speech:health"):
            if action == "speech:disconnect":
                self.speech.stop()
                self.tunnel.disconnect()
            else:
                if self.settings.get("connection_scope") == "work":
                    raise ValueError("Переключитесь на личный AI-профиль для XTTS через SSH.")
                if action == "speech:connect" and "alias" in data:
                    self.tunnel.configure(data["alias"], data.get("port"))
                self.tunnel.check(connect=action == "speech:connect")
        elif action == "speech:devices":
            try:
                self._speech_state["devices"] = output_devices()
            except Exception:
                self._speech_result("error", "Не удалось получить устройства вывода.")
        elif action in ("speech:select", "speech:save", "speech:delete", "speech:clearSamples"):
            self._dialogue_speech.cancel()
            self._voice_catalog_serial += 1
            self._speech_state["catalog"] = None
            self.speech.stop()
            if action == "speech:select":
                store.select(data.get("id"))
            elif action == "speech:save":
                store.save(data)
            elif action == "speech:delete":
                store.delete()
            else:
                store.clear_samples()
        elif action == "speech:samples":
            if data.get("consent") is not True:
                raise ValueError("Подтвердите согласие на использование своего голоса.")
            if store.profiles[store.active].engine != "xtts":
                raise ValueError("Сохраните профиль локального XTTS.")
            paths, _ = QFileDialog.getOpenFileNames(self.parent(), "Образцы вашего голоса", "", "Звук WAV (*.wav)")
            if paths:
                self.speech.stop()
                store.import_sample(paths, consent=True)
        elif action == "speech:recordStart":
            profile = store._sample_profile(data.get("consent"))
            self._guided = data.get("guided") is True
            self._replacing = data.get("replace")
            if self._replacing is not None and self._replacing not in profile.samples:
                raise ValueError("Выберите образец активного профиля.")
            if self.session.audio.running:
                raise ValueError("Остановите запись совещания, чтобы записать образец.")
            if self._speech_state["state"] in ("synthesizing", "playing"):
                raise ValueError("Остановите озвучивание перед записью образца.")
            if len(profile.samples) >= 5 and not self._replacing:
                raise ValueError("Можно добавить до пяти WAV-образцов.")
            device = data.get("device", self.settings.get("input_device"))
            if "device" in data and device is not None and (type(device) is not int or
                    device not in [row["id"] for row in self.state["devices"]["inputs"]]):
                raise ValueError("Выберите доступный микрофон.")
            self.speech.stop()
            self._sample_second = 0
            self.sample_recorder.start(device=device)
        elif action == "speech:recordStop":
            self._finish_voice_recording()
        elif action == "speech:recordCancel":
            self.sample_recorder.cancel()
            self._speech_result("idle", "Запись образца отменена.")
        elif action == "speech:samplePlay":
            if self.session.audio.running:
                raise ValueError("Остановите запись совещания перед прослушиванием образца.")
            profile = store.profiles[store.active]
            self.speech.preview(store.read_sample(data.get("id")), self._speech_draft(data))
        elif action == "speech:sampleDelete":
            self.speech.stop()
            store.delete_sample(data.get("id"))
        elif action == "speech:voices":
            self._voice_catalog(self._speech_draft(data))
        elif action == "speech:piperPick":
            kind = data.get("kind")
            if store.windows_only or kind not in ("piper_exe", "piper_model"):
                raise ValueError("Этот файл нельзя выбрать в текущем профиле.")
            title, filters = (("Исполняемый файл Piper", "Piper (piper.exe)") if kind == "piper_exe"
                              else ("Модель голоса Piper", "Модель ONNX (*.onnx)"))
            path, _ = QFileDialog.getOpenFileName(self.parent(), title, "", filters)
            self._speech_state["piperPick"] = {"kind": kind, "path": path, "request": data.get("request")}
        elif action in ("speech:test", "speech:piperCheck"):
            self._speak(str(data.get("text") or TEST_TEXT), profile=self._speech_draft(data),
                        playback=action == "speech:test")
        elif action == "speech:answer":
            if not self.session.is_generating:
                self._speak(self.state["answer"], answer=True)
        elif action == "speech:stop":
            if self.state["dialogue"]:
                self._stop_dialogue_reply()
            else:
                self._dialogue_speech.cancel()
                self.speech.stop()
        else:
            raise ValueError("Неизвестное действие озвучивания.")

    def interrupt(self):
        """A missing renderer must not leave unattended inputs or AI active."""
        self._cancel_stt_probe()
        self.agent.cancel()
        self._end_meeting_answer("cancelled")
        self.meeting.mode = "manual"
        self._meeting_flush.clear()
        self.sample_recorder.cancel()
        self._dialogue_speech.cancel()
        self.state.update(dialogue=False, dialoguePhase="", sttCorrection=None)
        self.speech.stop()
        try:
            self.session.interrupt()
        finally:
            self.library.close()
            self.library.reset()
        self._pending_answer = self._retry = None
        self._record_started = self._stt_started = self._ai_started = None
        self.state.update(status="Готов к работе",
                          stt={"state": "idle", "message": "Остановлено", "seconds": None},
                          ai={"state": "idle", "message": "Готов", "seconds": None},
                          error={"message": "Окно интерфейса перезапущено. Запись и AI остановлены.", "retry": False})

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.updates.close()
        if self._stt_model_token is not None:
            self._stt_model_token.cancel()
        self._accent_executor.shutdown(wait=False, cancel_futures=True)
        self._cancel_stt_probe()
        self.agent.cancel()
        self.session.cancel_transcription()
        self.session.cancel_answer(notify=False)
        self.sample_recorder.cancel()
        self.speech.stop()
        self.timer.stop()
        self._job += 1
        if self._job_token:
            self._job_token.cancel()
        try:
            try:
                self.library.close()
            finally:
                self.session.close()
        finally:
            self.speech.close()
            self.tunnel.disconnect()
            self.session.wait_for_idle(timeout=2)
            RECOGNIZER.close()
