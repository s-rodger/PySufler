"""Selection and dictionaries belonging to one meeting library partition."""

import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

import config_manager as config

from .diarization import external_url, sherpa_available
from .meeting_store import atomic_json, read_json

MAX_ENTRIES = 1000
MAX_FILE = 512 * 1024
FIELDS = ("term", "kind", "variants")
KINDS = {"term", "abbr", "system", "name"}
DEFAULTS = dict(engine="", speakers=0, threads=4, timeout=600, url="", model="",
                segmentation="", embedding="", stt="", llm="", tts="")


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
    if not replacements:
        return []
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(
        re.escape(s) for s in sorted(replacements, key=len, reverse=True)
    ) + r")(?!\w)", re.I)
    suggestions = []
    for i, row in enumerate(rows):
        if i % 64 == 0:
            token.check()
        original = row["text"]
        text = pattern.sub(lambda match: replacements.get(match[0].casefold(), match[0]), original)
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
                "runtime": sherpa_available()}

    def _checked_id(self, value):
        if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{0,80}", value):
            raise ValueError("Выберите профиль обработки.")
        return value

    def save(self, data):
        values = {**self.options, **{k: data[k] for k in DEFAULTS if k in data}}
        if values["engine"] not in ("", "off", "stt", "sherpa", "endpoint"):
            raise ValueError("Выберите движок диаризации.")
        for k, lower, upper in (("speakers", 0, 40), ("threads", 1, 16), ("timeout", 10, 3600)):
            if type(values[k]) is not int or not lower <= values[k] <= upper:
                raise ValueError("Проверьте число спикеров, потоки и таймаут диаризации.")
        for k in ("stt", "llm", "tts"):
            self._checked_id(values[k])
        for k in ("segmentation", "embedding", "url", "model"):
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
