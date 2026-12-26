"""Reduce provider catalogs to safe identifiers and model roles, never server metadata."""

import re


CHAT_KINDS = {"chat", "unknown"}
_ROLES = {
    "chat": ("chat", "chat_completion", "chat_completions", "conversational", "completion", "generate",
             "text_generation", "text_generation_inference", "llm"),
    "embedding": ("embedding", "embeddings", "embed", "sentence_embedding", "feature_extraction"),
    "rerank": ("rerank", "reranker", "reranking", "re_rank"),
    "speech": ("speech", "audio_speech", "tts", "stt", "audio_transcription", "transcription",
               "text_to_speech", "automatic_speech_recognition"),
    "image": ("image", "images", "image_generation", "text_to_image", "image_edit"),
    "other": ("other", "moderation", "classification", "text_classification", "ocr", "search", "responses", "video_generation"),
}
_MODES = {mode: role for role, modes in _ROLES.items() for mode in modes}
# Some /models and /api/tags endpoints return just an id. Match standalone
# task markers only. Vision, coding, tool support etc. do not exclude text chat.
_HINTS = {
    "rerank": r"rerank(?:er|ing)?",
    "embedding": r"embed(?:ding(?:s)?)?",
    "speech": r"whisper|tts|stt|asr",
    "image": r"dall-e|stable-diffusion|text-to-image",
    "other": r"moderation",
}
NON_CHAT = "Эта модель не поддерживает чат. Выберите разговорную модель или укажите другой ID."


def _role(value):
    if isinstance(value, str):
        return _MODES.get(value.strip().lower().replace("-", "_").replace(" ", "_"))
    return None


def _declared(row):
    info = row.get("info")
    meta = info.get("meta") if isinstance(info, dict) else None
    for part in (row, row.get("openai"), row.get("ollama"), meta):
        if not isinstance(part, dict):
            continue
        for field in ("mode", "task", "type", "pipeline_tag"):
            kind = _role(part.get(field))
            if kind:
                return kind
        caps = part.get("capabilities")
        if isinstance(caps, dict):
            if caps.get("chat") is True or caps.get("completion") is True:
                return "chat"
            for key in ("embedding", "embeddings", "rerank", "reranking", "tts", "stt"):
                if caps.get(key) is True:
                    return _role(key)
            if caps.get("chat") is False:
                return "other"
        elif isinstance(caps, list):
            roles = {_role(value) for value in caps}
            for kind in _ROLES:
                if kind in roles:
                    return kind
    return None


def safe_models(rows, token=""):
    """Keep only recognized fields. Never echo a reflected key, URL or model description."""
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("id") or row.get("name") or row.get("model")
        if (not isinstance(name, str) or not name.strip() or len(name) > 256 or not name.isprintable()
                or "://" in name or (token and token in name)):
            continue
        entry = result.setdefault(name, {"id": name})
        if kind := _declared(row):
            entry.setdefault("mode", kind)
        if type(row.get("stream")) is bool:
            entry["stream"] = row["stream"]
    return list(result.values())


def kind_for(name):
    for kind, marker in _HINTS.items():
        if re.search(rf"(?:^|[^a-z0-9])(?:{marker})(?:[^a-z0-9]|$)", name, re.I):
            return kind
    return "unknown"


def catalog(rows):
    return [{"id": row["id"], "kind": row.get("mode") or kind_for(row["id"]),
             **({"stream": row["stream"]} if "stream" in row else {})} for row in safe_models(rows)]


def profile_catalog(record):
    if "model_catalog" in record:
        return record["model_catalog"]
    # Existing profiles may have a cached flat list from an earlier build.
    return catalog({"id": name} for name in record.get("model_ids", []))


def selected_kind(record, name):
    return next((row["kind"] for row in profile_catalog(record) if row["id"] == name), kind_for(name))


def chat_ids(entries):
    return [entry["id"] for entry in entries if entry["kind"] in CHAT_KINDS]
