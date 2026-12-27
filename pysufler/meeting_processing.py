"""Selection and dictionaries belonging to one meeting library partition."""

import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

import config_manager as config

from .diarization import MODEL_FIELDS, external_url, model_status, sherpa_available
from .meeting_store import atomic_json, read_json
from .meeting_resources import MODES

MAX_ENTRIES = 1000
MAX_FILE = 512 * 1024
FIELDS = ("term", "kind", "variants")
KINDS = {"term", "abbr", "system", "name", "task", "version"}
TASK_ID = re.compile(r"[A-Z][A-Z0-9_]{1,14}-[1-9]\d*")
VERSION_ID = re.compile(r"v?\d+(?:\.\d+){1,3}", re.I)
DEFAULTS = dict(engine="", speakers=0, threads=4, timeout=600, url="", model="",
                segmentation="", embedding="", stt="", llm="", tts="",
                min_speakers=0, max_speakers=0, threshold=.5, min_reaction=.25,
                pyannote_python="", pyannote_model="", nemo_cli="", nemo_model="", nemo_onset=0,
                device="cpu", overlap_policy="dominant", resource_mode="manual",
                gpu_reserve_mib=2048, allow_cpu_fallback=False)


def entries(raw):
    if not isinstance(raw, list) or len(raw) > MAX_ENTRIES:
        raise ValueError("Словарь может содержать до 1000 записей.")
    result, seen, substitutions = [], set(), {}
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValueError("Проверьте структуру словаря.")
        term = _term(entry.get("term"))
        kind = entry.get("kind") or "term"
        variants = entry.get("variants", [])
        if isinstance(variants, str):
            variants = variants.split("|") if variants else []
        if not isinstance(variants, list) or len(variants) > 12 or kind not in KINDS:
            raise ValueError("Проверьте категории и варианты написания.")
        if kind == "task" and not TASK_ID.fullmatch(term):
            raise ValueError("Укажите номер задачи в формате DEMO-42.")
        if kind == "version" and not VERSION_ID.fullmatch(term):
            raise ValueError("Укажите версию в формате 2.1.0 или v2.1.0.")
        variants = list(dict.fromkeys(_term(v) for v in variants if v != ""))
        if term.casefold() in seen:
            raise ValueError("Термин указан несколько раз.")
        seen.add(term.casefold())
        for variant in variants:
            old = substitutions.setdefault(variant.casefold(), term.casefold())
            if old != term.casefold():
                raise ValueError("Один вариант относится к двум разным терминам.")
        result.append(dict(term=term, kind=kind, variants=variants))
    return result


def _term(value):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 120
            or any(ord(char) < 32 for char in value) or value.strip()[0] in "=+-@" or "|" in value):
        raise ValueError("Введите термин или вариант до 120 символов без формул и разделителя |.")
    return value.strip()


def load_dictionary(path):
    if path.stat().st_size > MAX_FILE:
        raise ValueError("Файл словаря превышает 512 КиБ.")
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.casefold() == ".json":
        obj = json.loads(text)
        if not isinstance(obj, dict) or obj.get("version") != 1:
            raise ValueError("Ожидается JSON словаря версии 1.")
        return entries(obj.get("entries"))
    reader = csv.DictReader(io.StringIO(text))
    if path.suffix.casefold() != ".csv" or not reader.fieldnames or set(reader.fieldnames) != set(FIELDS):
        raise ValueError("Ожидается CSV с заголовком term,kind,variants.")
    return entries(list(reader))


def export_dictionary(path, rows):
    if path.suffix.casefold() == ".json":
        atomic_json(path, {"version": 1, "entries": rows})
    elif path.suffix.casefold() == ".csv":
        data = io.StringIO(newline="")
        writer = csv.DictWriter(data, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows({**item, "variants": "|".join(item["variants"])} for item in rows)
        path.write_text(data.getvalue(), encoding="utf-8-sig", newline="")
    else:
        raise ValueError("Выберите формат JSON или CSV.")


def suggest(rows, vocabulary, token, limit=200):
    replacements = {}
    canonical = {item["term"].casefold() for item in vocabulary}
    for item in vocabulary:
        for alt in item["variants"]:
            if alt.casefold() not in canonical:
                replacements[alt.casefold()] = item["term"]
    patterns = [(re.escape(alt), term) for alt, term in sorted(
        replacements.items(), key=lambda item: len(item[0]), reverse=True)]
    for item in vocabulary:
        term, kind = item["term"], item["kind"]
        if kind == "task":
            prefix, number = term.split("-")
            patterns.append((re.escape(prefix) + r"(?:[ \t]*[-‐‑–—−][ \t]*|[ \t]+)" + number, term))
        elif kind == "version":
            # Require a version cue so dotted dates and addresses remain intact.
            parts = re.escape(term.lstrip("vV")).replace(r"\.", r"[ \t]*\.[ \t]*")
            cue = r"(?:v[ \t]*|(?<=версия )|(?<=версии )|(?<=версию )|(?<=версией ))"
            patterns.append((cue + parts + r"(?![ \t]*\.[ \t]*\d)", term))
    if not patterns:
        return []
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(f"({source})" for source, _ in patterns) + r")(?!\w)", re.I)
    def replacement(match):
        if match[0].casefold() in canonical:
            return match[0]
        return patterns[match.lastindex - 1][1]
    suggestions = []
    for i, row in enumerate(rows):
        if i % 64 == 0:
            token.check()
        original = row["text"]
        text = pattern.sub(replacement, original)
        if original != text:
            suggestions.append(dict(index=i, before=original, after=text))
            if len(suggestions) >= limit:
                break
    return suggestions


def hints(vocabulary):
    parts, size = [], 0
    for item in vocabulary:
        term = item["term"]
        size += len(term) + 2
        if size > 600:
            break
        parts.append(term)
    return ", ".join(parts)


class MeetingProcessing:
    def __init__(self, base: Path, partition: str, scope: str):
        self.path = base / ("meeting-processing-" + partition + ".json")
        self.base = base
        self.partition = partition
        self.scope = scope
        self.options = {**DEFAULTS, **(read_json(self.path, {}) or {})}

    def public(self):
        value = {k: self.options[k] for k in DEFAULTS}
        return {**value, "hasKey": bool(self.options.get("credential")),
                "runtime": sherpa_available(),
                "modelStatus": {key: model_status(value[key]) for key in MODEL_FIELDS}}

    def _checked_id(self, value):
        if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{0,80}", value):
            raise ValueError("Выберите профиль обработки.")
        return value

    def save(self, data):
        values = {**self.options, **{k: data[k] for k in DEFAULTS if k in data}}
        if values["engine"] not in ("", "off", "stt", "sherpa", "endpoint", "pyannote", "nemo"):
            raise ValueError("Выберите движок диаризации.")
        for k, lower, upper in (("speakers", 0, 40), ("min_speakers", 0, 40), ("max_speakers", 0, 40),
                                ("threads", 1, 16), ("timeout", 10, 3600)):
            if type(values[k]) is not int or not lower <= values[k] <= upper:
                raise ValueError("Проверьте число спикеров, потоки и таймаут диаризации.")
        if values["max_speakers"] and values["min_speakers"] > values["max_speakers"]:
            raise ValueError("Нижняя граница числа спикеров превышает верхнюю.")
        if type(values["threshold"]) not in (int, float) or not .1 <= values["threshold"] <= 1:
            raise ValueError("Укажите порог кластеризации от 0,1 до 1.")
        if type(values["min_reaction"]) not in (int, float) or not .1 <= values["min_reaction"] <= 1:
            raise ValueError("Укажите порог длительности речи от 0,1 до 1 секунды.")
        if type(values["nemo_onset"]) not in (int, float) or not 0 <= values["nemo_onset"] <= 1:
            raise ValueError("Укажите порог активации NeMo от 0 до 1.")
        if values["device"] not in ("cpu", "cuda") or values["overlap_policy"] not in ("dominant", "unknown"):
            raise ValueError("Проверьте устройство и обработку перекрытий.")
        if (values["resource_mode"] not in MODES or type(values["allow_cpu_fallback"]) is not bool
                or type(values["gpu_reserve_mib"]) is not int or not 256 <= values["gpu_reserve_mib"] <= 49152):
            raise ValueError("Проверьте режим ресурсов и необходимый запас видеопамяти.")
        for k in ("stt", "llm", "tts"):
            self._checked_id(values[k])
        for k in ("segmentation", "embedding", "url", "model", "pyannote_python", "pyannote_model", "nemo_cli", "nemo_model"):
            if not isinstance(values[k], str) or len(values[k]) > 2000:
                raise ValueError("Проверьте путь к модели и параметры диаризации.")
        if values["url"]:
            external_url(values["url"], self.scope)
        if values["url"] != self.options["url"]:
            values.pop("credential", None)
        if "key" in data:
            key = data["key"]
            if not isinstance(key, str) or len(key) > 4096 or any(c in key for c in "\r\n"):
                raise ValueError("Проверьте ключ диаризации.")
            if key and urlsplit(values["url"]).scheme != "https":
                raise ValueError("Сохраняйте ключ только для HTTPS-сервиса.")
            values["credential"] = config._dpapi_protect(key) if key else ""
        atomic_json(self.path, values)
        self.options = values

    def dictionary_path(self, stt):
        profile = self._checked_id(stt) or "default"
        sid = sha256(profile.encode()).hexdigest()[:24]
        return self.base / f"meeting-dictionary-{self.partition}-{sid}.json"

    def dictionary(self, stt):
        return entries(read_json(self.dictionary_path(stt), []))

    def store_dictionary(self, stt, rows):
        rows = entries(rows)
        atomic_json(self.dictionary_path(stt), rows)

    def runtime(self):
        values = {k: self.options[k] for k in DEFAULTS}
        values["scope"] = self.scope
        if values["engine"] == "endpoint":
            if not values["model"].strip():
                raise RuntimeError("Укажите модель диаризации.")
            if self.scope == "work" and not self.options.get("credential"):
                raise RuntimeError("Для рабочего API диаризации нужен выделенный ключ.")
            if self.options.get("credential"):
                values["token"] = config._dpapi_unprotect(self.options["credential"])
        return values
