"""Backend-neutral STT profiles. Never writes legacy config or LLM credentials."""

import copy
import json
import math
import os
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import config_manager as config
from .stt_corrections import compile_rules, review
from .tinyasr_local import DEFAULT_THREADS, LOCAL
from .tinyasr_models import MODEL_ID, model_for


STT_DEFAULTS = {
    "stt_api_type": "whisper", "stt_diarize": False,
    "whisper_url": config.DEFAULT_SETTINGS["whisper_url"],
    "stt_model": "whisper-1", "language": "ru", "stt_vad": None,
    "stt_hint": "", "stt_word_times": False,
    "chunk_seconds": 8, "live_chunk_seconds": 2,
    "stt_timeout": 120, "stt_connect_timeout": 10,
    "stt_buffer_seconds": 120,
    "stt_processing_mode": "live", "live_transcription": True,
    "stt_live_tiny_url": "", "stt_full_repass": False, "stt_corrections": "",
    "stt_live_local": False, "stt_local_threads": DEFAULT_THREADS,
    "stt_local_model": MODEL_ID, "stt_local_context": False,
}
STT_PROFILE_KEYS = frozenset(STT_DEFAULTS)


def has_separate_live(settings):
    return bool(settings.get("stt_live_local") or settings.get("stt_live_tiny_url"))


def review_question(settings, text, *, preview=False):
    if settings.get("stt_api_type") not in {"tinyasr", LOCAL} and not (preview and has_separate_live(settings)):
        return text, ()
    return review(text, settings.get("stt_corrections", ""))


def live_route(settings):
    if settings.get("stt_live_local"):
        return {**settings, "stt_api_type": LOCAL, "stt_model": settings.get("stt_local_model", MODEL_ID), "whisper_url": "",
                "stt_diarize": False, "stt_live_local": False}
    if settings.get("stt_live_tiny_url"):
        if settings.get("connection_scope") != "personal":
            raise ValueError("Удалённый TinyASR Live доступен только в личном профиле.")
        return {**settings, "stt_api_type": "tinyasr", "stt_model": MODEL_ID, "stt_vad": None,
                "whisper_url": settings["stt_live_tiny_url"], "stt_live_tiny_url": ""}
    return dict(settings)


def normalize_stt_settings(settings):
    result = copy.deepcopy(STT_DEFAULTS)
    result.update({k: v for k, v in settings.items() if k in STT_PROFILE_KEYS})
    provider = result["stt_api_type"]
    if provider not in ("whisper", "idp", "tinyasr", LOCAL) or type(result["stt_diarize"]) is not bool:
        raise ValueError("Некорректный тип подключения STT")
    if "stt_processing_mode" not in settings:
        result["stt_processing_mode"] = "live" if result["live_transcription"] else "final"
    if result["stt_processing_mode"] not in ("live", "final"):
        raise ValueError("Режим STT должен быть live или final")
    result["live_transcription"] = result["stt_processing_mode"] == "live"
    parts = urlsplit(result["whisper_url"])
    if provider != LOCAL and (parts.scheme not in ("http", "https") or not parts.hostname):
        raise ValueError("Некорректный адрес STT")
    if type(result["stt_full_repass"]) is not bool:
        raise ValueError("Проверьте настройку второго прохода STT")
    threads = result["stt_local_threads"]
    if (type(threads) is not int or not 1 <= threads <= 8 or type(result["stt_live_local"]) is not bool
            or type(result["stt_local_context"]) is not bool):
        raise ValueError("Проверьте параметры встроенного TinyASR.")
    if result["stt_live_local"] and (provider == "idp" or result["stt_live_tiny_url"]):
        raise ValueError("Выберите один источник Live STT.")
    if provider == LOCAL or result["stt_live_local"]:
        pack = model_for(result["stt_local_model"])
        if result["language"] not in pack.languages:
            raise ValueError("Выбранный язык отсутствует в комплекте TinyASR.")
    if provider == LOCAL:
        result.update(whisper_url="", stt_model=pack.id, stt_diarize=False, stt_hint="", stt_live_tiny_url="",
                      stt_word_times=True, stt_vad=None, stt_live_local=False)
    compile_rules(result["stt_corrections"])
    live_url = result["stt_live_tiny_url"]
    if not isinstance(live_url, str):
        raise ValueError("Некорректный адрес TinyASR Live")
    if result["stt_api_type"] == "tinyasr" or live_url:
        target = urlsplit(live_url or result["whisper_url"])
        if (target.scheme not in ("http", "https") or not target.hostname or target.username
                or target.password or target.query or target.fragment or result["stt_api_type"] == "idp"):
            raise ValueError("Укажите отдельный HTTP endpoint TinyASR без ключей в адресе")
    if result["stt_api_type"] == "tinyasr":
        result.update(stt_hint="", stt_vad=None, stt_diarize=False, stt_word_times=True)
    if not isinstance(result["stt_model"], str) or not result["stt_model"].strip():
        raise ValueError("Укажите модель STT")
    if not isinstance(result["language"], str):
        raise ValueError("Некорректный язык STT")
    if result["stt_vad"] is not None and type(result["stt_vad"]) is not bool:
        raise ValueError("VAD должен быть true, false или null")
    if result["stt_hint"] not in ("", "prompt", "hotwords") or type(result["stt_word_times"]) is not bool:
        raise ValueError("Проверьте параметры словаря и точности времени STT")
    if result["stt_api_type"] == "idp":
        result.update(stt_hint="", stt_word_times=False, stt_full_repass=False)
    for key, upper in (("chunk_seconds", 120), ("live_chunk_seconds", 30),
                       ("stt_timeout", 3600), ("stt_connect_timeout", 120), ("stt_buffer_seconds", 3600)):
        value = result[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= upper:
            raise ValueError("Некорректные длительности STT")
    if result["stt_buffer_seconds"] < 10:
        raise ValueError("Буфер STT должен быть от 10 до 3600 секунд")
    return result


class SttProfileStore:
    """Edit a fork, then persist explicitly; runtime_settings preserves all other keys."""

    def __init__(self, path=None):
        self.path = Path(path) if path is not None else config.DATA_DIR / "stt_profiles.json"
        self.document = {"version": 1, "active_id": "", "profiles": [], "ai_bindings": {}}

    @property
    def active_id(self):
        return self.document["active_id"]

    def load(self, legacy_settings, persist_migration=False):
        if self.path.exists():
            try:
                document = json.loads(self.path.read_text(encoding="utf-8"))
                if document["version"] != 1 or not document["profiles"]:
                    raise ValueError()
                ids = [p["id"] for p in document["profiles"]]
                if len(set(ids)) != len(ids) or document["active_id"] not in ids:
                    raise ValueError()
                for item in document["profiles"]:
                    if not isinstance(item["name"], str):
                        raise ValueError()
                    item["settings"] = normalize_stt_settings(item["settings"])
                    if item.setdefault("scope", "personal") not in ("personal", "work"):
                        raise ValueError()
                bindings = document.setdefault("ai_bindings", {})
                if not isinstance(bindings, dict) or any(not isinstance(k, str) or v not in ids for k, v in bindings.items()):
                    raise ValueError()
                self.document = document
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise OSError("Не удалось прочитать профили STT. Исходный файл сохранён.") from exc
        else:
            name = "TinyASR Local" if legacy_settings.get("stt_api_type") == LOCAL else "Основной STT"
            self.create(name, legacy_settings, scope=legacy_settings.get("connection_scope", "personal"))
            if legacy_settings.get("active_profile_id"):
                self.bind_ai_profile(legacy_settings["active_profile_id"], self.active_id)
            if persist_migration:
                self.persist()
        return self

    def fork(self):
        result = SttProfileStore(self.path)
        result.document = copy.deepcopy(self.document)
        return result

    def record(self, identifier):
        for item in self.document["profiles"]:
            if item["id"] == identifier:
                return item
        raise ValueError("Профиль STT не найден")

    def list_profiles(self):
        # Summary intentionally excludes endpoint (which can carry credentials).
        return [{"id": p["id"], "name": p["name"], "scope": p["scope"], "model": p["settings"]["stt_model"]}
                for p in self.document["profiles"]]

    def create(self, name, settings=None, *, scope="personal"):
        if scope not in ("personal", "work"):
            raise ValueError("Некорректная область профиля STT")
        values = normalize_stt_settings(settings or {})
        identifier = uuid.uuid4().hex
        self.document["profiles"].append({"id": identifier, "name": name.strip() or "STT", "scope": scope, "settings": values})
        if not self.active_id:
            self.document["active_id"] = identifier
        return identifier

    def update(self, identifier, settings, *, name=None, scope=None):
        if scope is not None and scope not in ("personal", "work"):
            raise ValueError("Некорректная область профиля STT")
        item = self.record(identifier)
        values = {**item["settings"], **{k: v for k, v in settings.items() if k in STT_PROFILE_KEYS}}
        if "live_transcription" in settings and "stt_processing_mode" not in settings:
            values.pop("stt_processing_mode", None)
        values = normalize_stt_settings(values)
        if (item["settings"]["whisper_url"] != values["whisper_url"] or
                item["settings"]["stt_api_type"] != values["stt_api_type"] or
                (scope is not None and scope != item["scope"])):
            item.pop("credential", None)
        item["settings"] = values
        if name is not None:
            item["name"] = name.strip() or "STT"
        if scope is not None:
            item["scope"] = scope

    def duplicate(self, identifier):
        item = self.record(identifier)
        return self.create(item["name"] + " — копия", copy.deepcopy(item["settings"]), scope=item["scope"])

    def activate(self, identifier):
        self.record(identifier)
        self.document["active_id"] = identifier

    def delete(self, identifier):
        self.record(identifier)
        if len(self.document["profiles"]) == 1:
            raise ValueError("Нельзя удалить последний профиль STT")
        self.document["profiles"] = [p for p in self.document["profiles"] if p["id"] != identifier]
        self.document["ai_bindings"] = {ai: stt for ai, stt in self.document["ai_bindings"].items() if stt != identifier}
        if self.active_id == identifier:
            self.document["active_id"] = self.document["profiles"][0]["id"]

    def bind_ai_profile(self, ai_profile_id, stt_profile_id, *, scope=None):
        """Explicit assignment only. A missing/deleted binding never falls back."""
        if not isinstance(ai_profile_id, str) or not ai_profile_id:
            raise ValueError("Укажите профиль AI")
        item = self.record(stt_profile_id)
        if scope is not None and item["scope"] != scope:
            raise ValueError("Области профилей AI и STT должны совпадать")
        self.document["ai_bindings"][ai_profile_id] = stt_profile_id

    def active_for_ai(self, ai_profile_id):
        return self.document["ai_bindings"].get(ai_profile_id)

    def runtime_settings(self, global_settings, identifier=None):
        ai_profile_id = global_settings.get("active_profile_id")
        if ai_profile_id:
            bound = self.active_for_ai(ai_profile_id)
            if bound is None or (identifier is not None and identifier != bound):
                raise ValueError("Для активного профиля AI выберите и привяжите профиль STT")
            identifier = bound
        identifier = identifier or self.active_id
        return self.connection_settings(global_settings, identifier)

    def connection_settings(self, global_settings, identifier):
        item = self.record(identifier)
        ai_profile_id = global_settings.get("active_profile_id")
        if ai_profile_id and item["scope"] != global_settings.get("connection_scope", "personal"):
            raise ValueError("Области профилей AI и STT должны совпадать")
        if item["scope"] != "personal" and (item["settings"]["stt_api_type"] == "tinyasr"
                                             or item["settings"]["stt_live_tiny_url"]):
            raise ValueError("Экспериментальный TinyASR доступен только в личном профиле")
        result = dict(global_settings)
        result.update(copy.deepcopy(item["settings"]))
        result["active_stt_profile_id"] = identifier
        result.pop("_dedicated_stt_token", None)
        result.pop("_dedicated_stt_unavailable", None)
        if item.get("credential") and item["scope"] == "work" and result["stt_api_type"] == "idp":
            try:
                token = config._dpapi_unprotect(item["credential"])
            except (OSError, ValueError, TypeError):
                token = ""
            if token:
                result["_dedicated_stt_token"] = token
            else:
                result["_dedicated_stt_unavailable"] = True
        return result

    def set_key(self, identifier, key):
        item = self.record(identifier)
        if item["scope"] != "work" or item["settings"]["stt_api_type"] != "idp":
            raise ValueError("Ключ доступен для рабочего STT-профиля.")
        if not isinstance(key, str) or len(key) > 4096 or any(c in key for c in "\r\n"):
            raise ValueError("Проверьте ключ STT.")
        validate_idp_url(item["settings"]["whisper_url"])
        item["credential"] = config._dpapi_protect(key) if key else ""

    def persist(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=self.path.name, suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                json.dump(self.document, target, ensure_ascii=False, indent=2)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)


def validate_idp_url(url):
    p = urlsplit(url)
    if (p.scheme != "https" or not p.hostname or p.path not in
            ("/audio/transcriptions", "/v1/audio/transcriptions") or p.query or p.fragment or p.username is not None):
        raise RuntimeError("Укажите полный HTTPS-адрес маршрута STT.")


def idp_headers(settings):
    """Reuse the active DPAPI credential only on the exact bound gateway."""
    from .gateway import auth_headers, validate_gateway

    if settings.get("_dedicated_stt_unavailable"):
        raise RuntimeError("Выделенный ключ STT недоступен. Введите его заново в настройках профиля.")
    dedicated = settings.get("_dedicated_stt_token")
    if dedicated and settings.get("connection_scope") == "work" and settings.get("stt_api_type") == "idp":
        validate_idp_url(settings["whisper_url"])
        return auth_headers("bearer", dedicated)

    if (settings.get("connection_scope") != "work" or not settings.get("_work_gateway")
            or settings.get("stt_api_type") != "idp"):
        raise RuntimeError("Для STT выберите рабочий профиль HTTPS-шлюза.")
    method = settings.get("auth_method", "bearer")
    validate_gateway(settings["llm_api_type"], settings["llm_url"], method)
    llm = urlsplit(settings["llm_url"])
    stt = urlsplit(settings["whisper_url"])
    if (stt.scheme != "https" or stt.netloc.lower() != llm.netloc.lower()
            or stt.path not in ("/audio/transcriptions", "/v1/audio/transcriptions")
            or stt.query or stt.fragment or stt.username is not None):
        raise RuntimeError("STT принимает аудио только на HTTPS-шлюзе выбранного рабочего профиля.")
    if not settings.get("openai_api_key"):
        raise RuntimeError("Сохраните ключ в рабочем профиле HTTPS-шлюз.")
    return auth_headers(method, settings["openai_api_key"])
