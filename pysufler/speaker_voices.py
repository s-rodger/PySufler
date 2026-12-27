"""Local, opt-in speaker templates, deliberately separate from TTS profiles."""

import hashlib
import json
from pathlib import Path
import uuid

import numpy as np

import config_manager as config
from . import diarization
from .meeting_store import atomic_json, lock_record, read_json


MIN_SCORE = .78
MIN_MARGIN = .12


class SpeakerVoices:
    def __init__(self, base, partition):
        self.folder = base / "speaker-voices" / partition
        self.path = self.folder / "voices.json"

    def records(self):
        return read_json(self.path, [])

    def public(self):
        return [{"id": row["id"], "name": row["name"], "samples": len(row["samples"])}
                for row in self.records()]

    def add(self, name, model, vector, token):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120 or any(ord(char) < 32 for char in name):
            raise RuntimeError("Укажите имя участника длиной до 120 символов.")
        name = name.strip()
        self.folder.mkdir(parents=True, exist_ok=True)
        with lock_record(self.folder):
            rows = self.records()
            entry = next((row for row in rows if row["name"].casefold() == name.casefold()), None)
            if entry is None:
                if len(rows) >= 100:
                    raise RuntimeError("Достигнут предел библиотеки в 100 голосовых профилей.")
                entry = {"id": uuid.uuid4().hex, "name": name, "model": model, "samples": []}
                rows.append(entry)
            if entry["model"] != model or len(entry["samples"]) >= 8:
                raise RuntimeError("Для этого профиля уже выбрана другая модель или добавлено восемь образцов.")
            if entry["samples"] and max(_unit(json.loads(config._dpapi_unprotect(item))) @ vector
                                         for item in entry["samples"]) < .65:
                raise RuntimeError("Новый образец сильно отличается от сохранённого. Проверьте голос и качество записи.")
            entry["samples"].append(config._dpapi_protect(json.dumps(vector.tolist())))
            token.check()
            atomic_json(self.path, rows)

    def remove(self, key):
        if not self.path.is_file():
            return
        with lock_record(self.folder):
            rows = [row for row in self.records() if row["id"] != key]
            if rows:
                atomic_json(self.path, rows)
            else:
                self.path.unlink()

    def match(self, model, vector):
        ranked = []
        for row in self.records():
            if row["model"] != model:
                continue
            samples = [_unit(json.loads(config._dpapi_unprotect(item))) for item in row["samples"]]
            if samples:
                score = min(float(_unit(np.mean(samples, axis=0)) @ vector),
                            max(float(sample @ vector) for sample in samples))
                ranked.append((score, row))
        if not ranked:
            return None
        ranked.sort(key=lambda item: item[0], reverse=True)
        score, row = ranked[0]
        if (len(row["samples"]) < 2 or score < MIN_SCORE
                or len(ranked) > 1 and score - ranked[1][0] < MIN_MARGIN):
            return None
        return {"id": row["id"], "name": row["name"], "similarity": round(score, 2)}


def _unit(values):
    vector = np.asarray(values, dtype=np.float64)
    if vector.ndim != 1 or not 16 <= len(vector) <= 4096 or not np.isfinite(vector).all():
        raise ValueError("Invalid voice embedding")
    norm = np.linalg.norm(vector)
    if norm <= 1e-8:
        raise ValueError("Empty voice embedding")
    return vector / norm


def extract(path, model, token, progress, bounds=None):
    if not diarization.sherpa_available() or diarization.model_status(model) != "selected":
        raise RuntimeError("Выберите локальную модель эмбеддингов Sherpa-ONNX в движках встречи.")
    token.check()
    with Path(model).open("rb") as stream:
        identity = hashlib.file_digest(stream, "sha256").hexdigest()
    args = [*diarization._worker_command(), "embed", str(path), model, json.dumps(bounds)]
    result = diarization.local_worker(args, diarization._worker_env(), token, progress,
                                      "Не удалось открыть аудио или модель эмбеддингов Sherpa.")
    if isinstance(result, dict) and "quality" in result:
        raise RuntimeError(result["quality"])
    return identity, _unit(result)


def clean_span(rows, name):
    candidates = []
    for row in rows:
        a, b = row.get("start"), row.get("end")
        if (row["speaker"] == name and not row.get("overlap") and not row.get("speaker_change")
                and a is not None and b is not None and b - a >= 3.2):
            candidates.append((a + .1, min(b - .1, a + 15)))
    if not candidates:
        raise RuntimeError("Нужна реплика этого спикера от 3,2 секунды с точными метками и без перекрытий.")
    return max(candidates, key=lambda span: span[1] - span[0])
