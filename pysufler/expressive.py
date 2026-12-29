"""Bounded speech controls. Answer text and provider markup travel separately."""
import math
import json
import re
from dataclasses import dataclass, replace
from xml.sax.saxutils import escape

from . import oral

INTENTS = ("explain", "question", "clarify", "correct", "react", "close")
EMOTIONS = ("neutral", "calm", "uncertain", "surprised", "joyful")
FIELDS = {"intent", "emotion", "intensity", "pace", "pitch", "pause_ms", "accents"}
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["text", "speech"],
    "properties": {
        "text": {"type": "string", "minLength": 1, "maxLength": 8000},
        "speech": {"type": "object", "additionalProperties": False, "required": sorted(FIELDS),
                   "properties": {
                       "intent": {"type": "string", "enum": list(INTENTS)},
                       "emotion": {"type": "string", "enum": list(EMOTIONS)},
                       "intensity": {"type": "number", "minimum": 0, "maximum": 1},
                       "pace": {"type": "number", "minimum": .85, "maximum": 1.15},
                       "pitch": {"type": "number", "minimum": -2, "maximum": 2},
                       "pause_ms": {"type": "integer", "minimum": 0, "maximum": 500},
                       "accents": {"type": "array", "maxItems": 2, "items": {"type": "string", "maxLength": 40}},
                   }},
    },
}
SPEECH_PROMPT = (
    "Верни JSON с полями speech, затем text. В text только ответ для пользователя. "
    "В speech отдельно опиши намерение, эмоцию и настройки речи. "
    "По умолчанию используй neutral, pace 1, pitch 0, pause_ms 0, accents []. "
    "Меняй манеру умеренно и только по смыслу. Pitch измеряется в полутонах. "
    "Логический акцент должен дословно встречаться в text. Не вставляй ремарки и разметку в text."
)
SCHEMA["properties"] = {key: SCHEMA["properties"][key] for key in ("speech", "text")}
_FIELD = re.compile(r'\s*"(?P<key>speech|text)"\s*:\s*')
_CHARS = re.compile(r'(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*')


def voice_prefix(raw):
    """Only decode text from the first or second outer field of the envelope."""
    cursor = len(raw) - len(raw.lstrip())
    if raw[cursor:cursor + 1] != "{":
        return "", None
    header = _FIELD.match(raw, cursor + 1)
    if not header:
        return "", None
    style = None
    if header["key"] == "speech":
        try:
            style, end = json.JSONDecoder().raw_decode(raw, header.end())
        except ValueError:
            return "", None
        style = style if isinstance(style, dict) else {}
        tail = raw[end:].lstrip()
        if not tail.startswith(","):
            return "", style
        raw = tail[1:]
        header = _FIELD.match(raw)
        if not header or header["key"] != "text":
            return "", style
    if raw[header.end():header.end()+1] != '"':
        return "", style
    matched = _CHARS.match(raw, header.end()+1)
    text = json.loads('"' + matched[0] + '"')
    if text and 0xD800 <= ord(text[-1]) <= 0xDBFF:
        text = text[:-1]
    if any(0xD800 <= ord(char) <= 0xDFFF for char in text):
        raise ValueError("invalid unicode in voice envelope")
    return text, style


@dataclass(frozen=True)
class SpeechStyle:
    intent: str = "explain"
    emotion: str = "neutral"
    intensity: float = 0.0
    pace: float = 1.0
    pitch: float = 0.0
    pause_ms: int = 0
    accents: tuple[str, ...] = ()


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high and math.isfinite(value)


def parse_style(raw, text):
    """Treat malformed metadata as neutral; never treat it as spoken text."""
    if not isinstance(raw, dict) or set(raw) != FIELDS:
        return SpeechStyle()
    intent, emotion = raw["intent"], raw["emotion"]
    intensity, pace, pitch = raw["intensity"], raw["pace"], raw["pitch"]
    pause, accents = raw["pause_ms"], raw["accents"]
    if (intent not in INTENTS or emotion not in EMOTIONS or not _number(intensity, 0, 1)
            or not _number(pace, .85, 1.15) or not _number(pitch, -2, 2)
            or type(pause) is not int or not 0 <= pause <= 500
            or not isinstance(accents, list) or len(accents) > 2
            or any(not isinstance(item, str) or not item or len(item) > 40 for item in accents)):
        return SpeechStyle()
    trusted = tuple(dict.fromkeys(item for item in accents if _accent_match(text, item)))
    return SpeechStyle(intent, emotion, intensity, pace, pitch, pause, trusted)


def infer_style(text):
    """Local fallback for real-time streaming; uncertainty and emphasis stay conservative."""
    line = text.strip().casefold()
    if not line:
        return SpeechStyle()
    if line.endswith("?"):
        return SpeechStyle("question", intensity=.2, pace=.94, pitch=1.1, pause_ms=100)
    if line.startswith(("исправляюсь", "уточню", "поправка", "проверим")):
        return SpeechStyle("correct", intensity=.2, pace=.90, pause_ms=180)
    if line.startswith(("пока неясно", "я не уверен", "кажется,")):
        return SpeechStyle("explain", "uncertain", .2, .92, -.6, 160)
    if line.startswith(("вот это", "неожиданно", "ничего себе")) and "!" in line:
        return SpeechStyle("react", "surprised", .3, 1.04, 1.15, 120)
    if line.startswith(("отлично", "здорово", "получилось")) and "!" in line:
        return SpeechStyle("react", "joyful", .3, 1.06, .9, 100)
    return SpeechStyle()


def with_strength(style, strength):
    if not _number(strength, 0, 1) or not strength:
        return SpeechStyle()
    # Semantic metadata does not force changes when the requested strength is low.
    return replace(style, intensity=style.intensity * strength, pace=1 + (style.pace - 1) * strength,
                   pitch=style.pitch * strength, pause_ms=round(style.pause_ms * strength),
                   accents=style.accents if strength >= .5 and style.intensity >= .25 else ())


def for_sentence(style, text):
    """Keep factual follow-ups neutral after an expressive opener."""
    local = infer_style(text)
    if local.intent == "question":
        return replace(style, pitch=max(style.pitch, local.pitch), pace=min(style.pace, local.pace))
    if style.emotion in ("surprised", "joyful"):
        if "!" not in text:
            return replace(local, accents=style.accents)
        if style.intensity >= .35:
            return replace(style, pitch=max(1., style.pitch))
    return style


def _accent_match(text, phrase):
    if not re.fullmatch(r"[\wЁё -]+", phrase):
        return None
    pattern = rf"(?<!\w){re.escape(phrase)}(?!\w)"
    hits = list(re.finditer(pattern, text, re.IGNORECASE))
    return hits[0] if len(hits) == 1 else None


def _emphasis(text, accents, tag):
    spans = sorted((m.start(), m.end()) for phrase in accents if (m := _accent_match(text, phrase)))
    parts = []
    end = 0
    for start, stop in spans:
        if start >= end:
            parts.extend((escape(text[end:start]), f"<{tag}>{escape(text[start:stop])}</{tag}>"))
            end = stop
    return "".join(parts) + escape(text[end:])


def sapi_markup(text, style):
    """SAPI consumes its native XML only on the explicit, locally generated path."""
    pitch = round(style.pitch)
    if not pitch and not style.pause_ms and not style.accents:
        return None
    joiner = f'<silence msec="{style.pause_ms}"/>' if style.pause_ms else " "
    speech = joiner.join(_emphasis(part, style.accents, "emph") for part in oral.sentences(text))
    return f'<pitch middle="{pitch}">{speech}</pitch>'


def silero_markup(text, style):
    """Bench adapter for the native Silero SSML API, not generic HTTP speech."""
    pitch = "high" if style.pitch >= .45 else "low" if style.pitch <= -.45 else "medium"
    rate = "fast" if style.pace >= 1.045 else "slow" if style.pace <= .955 else "medium"
    joiner = f'<break time="{style.pause_ms}ms"/>' if style.pause_ms else " "
    spoken = joiner.join(escape(part) for part in oral.sentences(text))
    return f'<speak><prosody rate="{rate}" pitch="{pitch}">{spoken}</prosody></speak>'

