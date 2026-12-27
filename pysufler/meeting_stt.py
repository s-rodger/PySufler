"""File-based transcription using the explicitly bound STT profile."""
import json
import math
import wave

import numpy as np

from .meeting_store import RATE
from .transcription import TranscriptionService


def _time(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def extract(raw, text, offset, duration):
    """Use service timestamps only. An audio seek hint is not a subtitle."""
    payload = json.loads(raw)
    segments = payload.get("segments")
    global_words = _words(payload.get("words"), offset, duration)
    word_index = 0
    rows = []
    for item in segments if isinstance(segments, list) else ():
        if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not item["text"].strip():
            continue
        a, b = item.get("start"), item.get("end")
        timed = _time(a) and _time(b) and 0 <= a < b and a < duration and b <= duration + 1
        speaker = item.get("speaker")
        if type(speaker) is int and speaker >= 0:
            speaker = f"Спикер {speaker}"
        row = {"text": item["text"].strip(),
                     "speaker": speaker.strip() if isinstance(speaker, str) else "",
                     "at": offset + a if timed else offset,
                     "start": offset + a if timed else None,
                     "end": offset + min(b, duration) if timed else None}
        words = _words(item.get("words"), offset, duration)
        if timed and not words and global_words:
            while word_index < len(global_words) and global_words[word_index]["end"] <= row["start"]:
                word_index += 1
            i = word_index
            while i < len(global_words) and global_words[i]["start"] < row["end"]:
                words.append(global_words[i])
                i += 1
            word_index = i
        if words:
            row["words"] = words
        rows.append(row)
    if not rows and text.strip():
        if global_words:
            start, end = global_words[0]["start"], max(word["end"] for word in global_words)
            rows.append({"text": text.strip(), "speaker": "", "at": start, "start": start,
                         "end": end, "words": global_words})
        else:
            rows.append({"text": text.strip(), "speaker": "", "at": offset, "start": None, "end": None})
    return rows


def _words(raw, offset, duration):
    words = []
    for word in raw if isinstance(raw, list) else ():
        if not isinstance(word, dict):
            continue
        a, b = word.get("start"), word.get("end")
        text = word.get("word", word.get("text"))
        if _time(a) and _time(b) and 0 <= a < b <= duration + 1 and a < duration and isinstance(text, str) and text.strip():
            words.append({"text": text.strip(), "start": offset + a, "end": offset + min(b, duration)})
    return sorted(words, key=lambda word: word["start"])


def _parts(file, block_seconds=45):
    # Choose the quietest boundary in the last five seconds. Never discard an overlap.
    with wave.open(str(file), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (RATE, 1, 2):
            raise RuntimeError("Нужна дорожка PCM 16 кГц.")
        while wav.tell() < wav.getnframes():
            start = wav.tell()
            frames = np.frombuffer(wav.readframes(block_seconds * RATE), dtype="<i2")
            if not len(frames):
                raise RuntimeError("Аудиофайл повреждён или обрывается.")
            if len(frames) == RATE * block_seconds and wav.tell() < wav.getnframes():
                step = RATE // 5
                tail = frames[-5 * RATE:].astype(float).reshape(-1, step)
                cut = len(frames) - 5 * RATE + int(np.argmin(np.mean(tail ** 2, axis=1))) * step + step // 2
                frames = frames[:cut]
                wav.setpos(start + cut)
            yield start / RATE, frames


def transcribe(settings, audio, duration, token, progress, service=None):
    if not settings.get("active_stt_profile_id"):
        raise RuntimeError("Сначала привяжите STT в разделе «Распознавание».")
    service = service or TranscriptionService()
    cfg = {**settings, "_meeting_segments": True}
    def retry(delay, *args):
        progress(f"Сервис занят. Повтор через {delay} с")
    rows = []
    if cfg.get("stt_api_type") == "idp" or cfg.get("stt_diarize"):
        # Speaker IDs are meaningful within ONE response only.
        progress("Обрабатываю аудиофайл целиком")
        raw, text = service.transcribe_file(cfg, audio, token=token, on_retry=retry)
        rows = extract(raw, text, 0, duration)
    else:
        for offset, frames in _parts(audio):
            token.check()
            progress(f"Распознаю речь · {int(100 * offset / max(duration, .01))}%")
            if not frames.any():
                continue
            raw, text = service.transcribe_with_raw(cfg, frames, RATE, token=token, on_retry=retry)
            block = extract(raw, text, offset, len(frames) / RATE)
            if duration > 45:
                for row in block:
                    if row["speaker"]:
                        row["speaker"] += f" ({int(offset)} с)"
            rows.extend(block)
    token.check()
    if not rows:
        raise RuntimeError("Речь не найдена. Проверьте дорожку и язык STT.")
    return rows
