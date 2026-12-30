"""File-based transcription using the explicitly bound STT profile."""
import json
import math
import re
import wave

import numpy as np

from .meeting_store import RATE
from .transcription import TranscriptionService
from .stt_corrections import correct


def _time(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _metrics(payload, *names):
    return {key: payload[key] for key in names if _time(payload.get(key))}


def extract(raw, text, offset, duration):
    """Use service timestamps only. An audio seek hint is not a subtitle."""
    payload = json.loads(raw)
    language = payload.get("language")
    response_metadata = {"language": language} if isinstance(language, str) and len(language) <= 32 else {}
    response_metadata.update(_metrics(payload, "language_probability"))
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
        row.update(_metrics(item, "avg_logprob", "no_speech_prob", "compression_ratio"))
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
    for row in rows:
        row.update(response_metadata)
    return rows


def _words(raw, offset, duration):
    words = []
    for word in raw if isinstance(raw, list) else ():
        if not isinstance(word, dict):
            continue
        a, b = word.get("start"), word.get("end")
        text = word.get("word", word.get("text"))
        if _time(a) and _time(b) and 0 <= a < b <= duration + 1 and a < duration and isinstance(text, str) and text.strip():
            words.append({"text": text.strip(), "start": offset + a, "end": offset + min(b, duration),
                          **_metrics(word, "probability")})
    return sorted(words, key=lambda word: word["start"])


def _same_word(a, b):
    normalize = lambda w: re.sub(r"\W+", "", w["text"].casefold())
    return (normalize(a) == normalize(b) and bool(normalize(a))
            and abs(a["start"]-b["start"]) <= .25
            and min(a["end"], b["end"]) > max(a["start"], b["start"]))


def _drop_shared_prefix(previous, block, boundary):
    """Keep distinct repetitions. Trim only words confirmed on both sides."""
    known = [word for row in previous[-12:] for word in row.get("words", ())
             if word["end"] > boundary - 1]
    output = []
    for row in block:
        count, cursor = 0, 0
        words = row.get("words", ())
        for word in words:
            if word["start"] >= boundary or not any(_same_word(word, other) for other in known):
                break
            match = row["text"].find(word["text"], cursor)
            if match < 0 or row["text"][cursor:match].strip():
                break
            count += 1
            cursor = match + len(word["text"])
        if not count:
            output.append(row)
            continue
        remaining = row["text"][cursor:].strip()
        if count == len(words):
            if remaining:
                output.append(row)
            continue
        row = {**row, "text": remaining, "words": words[count:],
               "start": words[count]["start"], "at": words[count]["start"]}
        output.append(row)
    return output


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
    if cfg.get("stt_api_type") in {"idp", "tinyasr_local"} or cfg.get("stt_diarize"):
        # Speaker IDs are meaningful within ONE response only.
        progress("Обрабатываю аудиофайл целиком")
        raw, text = service.transcribe_file(cfg, audio, token=token, on_retry=retry)
        rows = extract(raw, text, 0, duration)
    else:
        tail = None
        for offset, frames in _parts(audio):
            token.check()
            progress(f"Распознаю речь · {int(100 * offset / max(duration, .01))}%")
            if not frames.any():
                tail = None
                continue
            samples = np.concatenate((tail, frames)) if tail is not None else frames
            origin = offset - (len(samples) - len(frames)) / RATE
            raw, text = service.transcribe_with_raw(cfg, samples, RATE, token=token, on_retry=retry)
            block = extract(raw, text, origin, len(samples) / RATE)
            if tail is not None:
                if block and not all(row.get("words") for row in block):
                    raw, text = service.transcribe_with_raw(cfg, frames, RATE, token=token, on_retry=retry)
                    block = extract(raw, text, offset, len(frames) / RATE)
                else:
                    block = _drop_shared_prefix(rows, block, offset)
            tail = frames[-RATE//2:] if (cfg.get("stt_word_times") and block
                                        and all(row.get("words") for row in block)) else None
            if duration > 45:
                for row in block:
                    if row["speaker"]:
                        row["speaker"] += f" ({int(offset)} с)"
            rows.extend(block)
    token.check()
    if not rows:
        raise RuntimeError("Речь не найдена. Проверьте дорожку и язык STT.")
    if cfg.get("stt_api_type") in {"tinyasr", "tinyasr_local"} and cfg.get("stt_corrections"):
        for row in rows:
            corrected = correct(row["text"], cfg["stt_corrections"])
            if corrected != row["text"]:
                row["stt_correction"] = {"raw": row["text"], "text": corrected}
    return rows
