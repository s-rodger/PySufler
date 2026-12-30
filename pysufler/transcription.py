"""Shared speech recognition contract for local and HTTP providers."""

import asyncio
import os
import re
import ssl
import time
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import requests
import httpx
import numpy as np

from meeting_helper import audio_to_wav_bytes
from .streaming import GenerationCancelled
from .stt_profiles import idp_headers
from .tinyasr_local import LOCAL, RECOGNIZER
from .tinyasr_models import MODEL_ID


class TranscriptionService:
    MAX_BUSY_RETRIES = 2
    MAX_RETRY_WAIT = 15

    def __init__(self, transport=requests):
        self.transport = transport

    @staticmethod
    def _retry_delay(value, attempt):
        if value:
            try:
                return int(value) if value.isascii() and value.isdecimal() else max(
                    0, parsedate_to_datetime(value).timestamp() - time.time())
            except (ValueError, TypeError, OverflowError, OSError):
                pass
        return 2 ** attempt

    def transcribe_with_raw(self, settings, audio, sample_rate=16000, token=None, on_retry=None):
        if token is not None:
            token.check()
        if settings.get("stt_api_type") == LOCAL:
            audio = np.asarray(audio)
            if audio.ndim == 2:
                audio = audio.mean(axis=1, dtype=np.float32) if audio.dtype.kind == "f" else audio.mean(axis=1).astype(np.int16)
            if audio.dtype.kind == "f":
                audio = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
            if sample_rate != 16000:
                from .audio import resample_audio
                audio = resample_audio(audio, sample_rate, 16000)
            return RECOGNIZER.recognize(settings, (audio,), token)
        files = {"file": ("question.wav", audio_to_wav_bytes(audio, sample_rate), "audio/wav")}
        return self._send(settings, files, token, on_retry)

    def transcribe_file(self, settings, path, *, token, on_retry=None):
        if settings.get("stt_api_type") == LOCAL:
            return RECOGNIZER.file(settings, path, token)
        with path.open("rb") as audio:
            return self._send(settings, {"file": ("meeting.wav", audio, "audio/wav")}, token, on_retry)

    def _send(self, settings, files, token, on_retry):
        data = {"model": settings.get("stt_model", "whisper-1")}
        idp = settings.get("stt_api_type") == "idp"
        name = "TinyASR" if settings.get("stt_api_type") == "tinyasr" else "Whisper"
        if idp:
            headers = idp_headers(settings)
            if settings.get("stt_diarize"):
                data["diarize"] = "true"
            elif settings.get("_disable_idp_diarize"):
                data["diarize"] = "false"
        if settings.get("_meeting_segments") or idp:
            data["response_format"] = "verbose_json"
        if not idp and settings.get("language") not in (None, "", "auto"):
            data["language"] = settings["language"]
        if not idp and settings.get("stt_vad") is not None:
            data["vad_filter"] = "true" if settings["stt_vad"] else "false"
        if not idp and settings.get("_meeting_segments"):
            if settings.get("stt_word_times"):
                data["timestamp_granularities[]"] = ["segment", "word"]
            hint, terms = settings.get("stt_hint"), settings.get("_stt_terms")
            if hint in ("prompt", "hotwords") and terms:
                data[hint] = terms
        try:
            for attempt in range(self.MAX_BUSY_RETRIES + 1):
                if attempt and hasattr(files["file"][1], "seek"):
                    files["file"][1].seek(0)
                if token is not None:
                    token.check()
                if token is not None and self.transport is requests:
                    response = asyncio.run(self._post(settings, files, data, token))
                else:
                    options = {"headers": headers, "allow_redirects": False} if idp else {}
                    response = self.transport.post(settings["whisper_url"], files=files, data=data, **options,
                                                   timeout=(settings.get("stt_connect_timeout", 10), settings.get("stt_timeout", 120)))
                if token is not None:
                    token.check()
                if response.status_code != 503:
                    break
                delay = self._retry_delay(response.headers.get("Retry-After"), attempt)
                if attempt == self.MAX_BUSY_RETRIES or delay > self.MAX_RETRY_WAIT:
                    raise STTBusyError("Сервис распознавания занят (HTTP 503). Повторите попытку позже.",
                                       retry_after=delay)
                if on_retry:
                    on_retry(delay, attempt + 1, self.MAX_BUSY_RETRIES)
                if token is None:
                    time.sleep(delay)
                else:
                    token.event.wait(delay)
            response.raise_for_status()
        except (requests.HTTPError, httpx.HTTPStatusError) as exc:
            code = exc.response.status_code if exc.response is not None else "unknown"
            if idp:
                reason = {401: "Проверьте ключ рабочего профиля.", 403: "Нет доступа к выбранной модели STT.",
                          413: "Размер записи превышает лимит сервиса."}.get(code, "Проверьте модель и адрес STT.")
                raise RuntimeError(f"STT HTTP {code}. {reason}") from exc
            raise RuntimeError(f"{name} HTTP {code}. Проверьте настройки сервиса распознавания.") from exc
        except (requests.Timeout, httpx.TimeoutException) as exc:
            if idp:
                raise RuntimeError("Таймаут HTTPS-сервиса STT. Проверьте сеть и таймаут STT.") from exc
            raise RuntimeError(f"{name}: таймаут обработки. Сервер не ответил вовремя; проверьте загрузку STT-модели.") from exc
        except (requests.RequestException, httpx.RequestError) as exc:
            if idp:
                raise RuntimeError("Рабочий сервис STT недоступен. Проверьте подключение и VPN.") from exc
            raise RuntimeError(f"Ошибка подключения к {name}. Проверьте доступность сервиса.") from exc
        try:
            payload = response.json()
            text = payload.get("text", "")
            if not text and isinstance(payload.get("segments"), list):
                text = " ".join(str(s.get("text", "")).strip() for s in payload["segments"] if isinstance(s, dict))
            if not isinstance(text, str):
                raise ValueError("invalid text")
            return response.text, text.strip()
        except (ValueError, AttributeError) as exc:
            raise RuntimeError(f"{name} вернул некорректный ответ") from exc

    async def _post(self, settings, files, data, token):
        token.bind(asyncio.get_running_loop(), asyncio.current_task())
        try:
            token.check()
            ca = os.getenv("REQUESTS_CA_BUNDLE") or os.getenv("SSL_CERT_FILE")
            idp = settings.get("stt_api_type") == "idp"
            verify = ssl.create_default_context(cafile=ca) if ca or idp else True
            timeout = settings.get("stt_timeout", 120)
            async with httpx.AsyncClient(verify=verify, follow_redirects=False, trust_env=not idp,
                                        timeout=httpx.Timeout(timeout, connect=min(timeout, settings.get("stt_connect_timeout", 10)))) as client:
                options = {"headers": idp_headers(settings)} if idp else {}
                return await client.post(settings["whisper_url"], files=files, data=data, **options)
        except asyncio.CancelledError:
            raise GenerationCancelled() from None
        finally:
            token.unbind()

    def transcribe(self, settings, audio, sample_rate=16000, token=None, on_retry=None):
        return self.transcribe_with_raw(settings, audio, sample_rate, token=token, on_retry=on_retry)[1]

    def diagnostic_health(self, settings):
        """Best effort only; health=200 does not prove inference is ready."""
        if settings.get("stt_api_type") == LOCAL:
            return RECOGNIZER.health(settings.get("stt_local_model", MODEL_ID))
        if settings.get("stt_api_type") == "idp":
            return {"reachable": None, "state": "unknown", "loaded": None, "ready": None, "inference_ready": None}
        parts=urlsplit(settings["whisper_url"])
        try:
            response=self.transport.get(parts.scheme+"://"+parts.netloc+"/health",timeout=3)
            try:
                body=response.json()
            except ValueError:
                body={}
            if not isinstance(body, dict):
                body={}
            loaded=body.get("loaded") if isinstance(body.get("loaded"),bool) else None
            ready=body.get("ready") if isinstance(body.get("ready"),bool) else None
            ok=200 <= response.status_code < 300
            state="cold" if loaded is False else "not_ready" if not ok or ready is False else "health_ok"
            return {"reachable":True,"loaded":loaded,"ready":ready,"state":state,"inference_ready":None}
        except Exception:
            return {"reachable":False,"loaded":None,"ready":None,"state":"unreachable","inference_ready":None}

    def diagnostic_inference(self, settings, audio, sample_rate=16000, token=None):
        """Explicit probe only; never returns speech or treats health as inference proof."""
        health = self.diagnostic_health(settings)
        try:
            text = self.transcribe(settings, audio, sample_rate, token=token)
        except GenerationCancelled:
            raise
        except RuntimeError:
            current = self.diagnostic_health(settings)
            return {**current, "state": current["state"] if current["state"] in ("cold", "not_ready", "unreachable") else "inference_error",
                    "inference_ready": False, "loaded_at_start": health["loaded"]}
        return {**health, "state": "inference_ready" if text else "inference_empty",
                "inference_ready": bool(text), "loaded_at_start": health["loaded"]}


class STTBusyError(RuntimeError):
    def __init__(self, message, *, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


def retry_status(delay, attempt, limit):
    return f"Сервис распознавания занят. Жду {delay:.1f} с, повтор {attempt} из {limit}."


def _normalize_transcription_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def merge_segment_text(existing, segment):
    """Only dedupe a segment boundary; interior matches are legitimate speech."""
    existing, segment = _normalize_transcription_text(existing), _clean_live_transcription_text(segment)
    if not segment:
        return existing
    tail = _dedupe_boundary_words(existing, segment, max_words=64)
    return f"{existing} {tail}".strip()


def _clean_live_transcription_text(text: str) -> str:
    text = _normalize_transcription_text(text)
    # Whisper sometimes emits "..." as a no-speech or unfinished-preview marker.
    if re.fullmatch(r"[.\s…]+", text):
        return ""
    return re.sub(r"\s*\.{3,}\s*$", "", text).strip()


def _word_key(word: str) -> str:
    return re.sub(r"^[^\wа-яА-ЯёЁ]+|[^\wа-яА-ЯёЁ]+$", "", word, flags=re.UNICODE).lower()


def _has_meaningful_text(text: str) -> bool:
    return bool(re.search(r"[\wа-яА-ЯёЁ]", text or "", flags=re.UNICODE))


def _dedupe_boundary_words(existing: str, tail: str, max_words=4) -> str:
    existing_words = existing.split()
    tail_words = tail.split()
    if not existing_words or not tail_words:
        return tail
    existing_keys = [_word_key(word) for word in existing_words]
    tail_keys = [_word_key(word) for word in tail_words]
    for size in range(min(max_words, len(existing_words), len(tail_words)), 0, -1):
        if existing_keys[-size:] == tail_keys[:size]:
            return " ".join(tail_words[size:])
    return tail


def merge_transcription_chunks(existing: str, new_chunk: str) -> str:
    """Merge Whisper chunks without truncating text or duplicating overlap."""
    existing = _normalize_transcription_text(existing)
    new_chunk = _clean_live_transcription_text(new_chunk)
    if not _has_meaningful_text(new_chunk):
        return existing
    if not existing:
        return new_chunk
    if new_chunk == existing or new_chunk in existing:
        return existing
    if new_chunk.startswith(existing):
        return new_chunk
    if existing.endswith(new_chunk):
        return existing

    existing_words = existing.split()
    new_words = new_chunk.split()
    existing_keys = [_word_key(word) for word in existing_words]
    new_keys = [_word_key(word) for word in new_words]

    max_overlap = min(len(existing_words), len(new_words))
    for size in range(max_overlap, 0, -1):
        if existing_keys[-size:] == new_keys[:size]:
            tail = " ".join(new_words[size:])
            return f"{existing} {tail}".strip() if tail else existing

    tail = _dedupe_boundary_words(existing, new_chunk)
    return f"{existing} {tail}".strip() if tail else existing
