"""Independent speaker diarization adapters and timeline reconciliation."""

import asyncio
from bisect import bisect_left, bisect_right
from collections import defaultdict
from copy import deepcopy
from itertools import accumulate, groupby
import importlib.util
import json
import math
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

import httpx

from .streaming import GenerationCancelled


def _bounds(item, duration):
    start, end = item.get("start"), item.get("end")
    if any(type(x) not in (int, float) or not math.isfinite(x) for x in (start, end)):
        return None
    if start < 0 or start >= min(end, duration) or end > duration + 1:
        return None
    return float(start), min(float(end), duration)


def intervals(raw, duration):
    if not isinstance(raw, list):
        raise RuntimeError("Движок не вернул интервалы спикеров.")
    rows = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        bounds = _bounds(item, duration)
        name = item.get("speaker")
        if bounds and (isinstance(name, str) or type(name) is int):
            name = str(name).strip()
            if 0 < len(name) <= 120:
                rows.append(dict(start=bounds[0], end=bounds[1], speaker=name))
    rows.sort(key=lambda t: (t["start"], t["end"], t["speaker"]))
    names = {}
    for row in rows:
        number = names.setdefault(row["speaker"], len(names) + 1)
        row["speaker"] = f"Спикер {number}"
    if not rows:
        raise RuntimeError("Диаризация не обнаружила речь. Расшифровка сохранена.")
    return rows


def _active(turns, a, b):
    """Measure coverage by unique speaker, including genuine overlap."""
    spans = defaultdict(list)
    for t in turns:
        if t["start"] < b and t["end"] > a:
            spans[t["speaker"]].append((max(a, t["start"]), min(b, t["end"])))
    scores = []
    for k, ranges in spans.items():
        total, previous = 0.0, a
        for start, end in ranges:
            total += max(0, end - max(start, previous))
            previous = max(previous, end)
        scores.append((total, k))
    scores.sort(reverse=True)
    label = ""
    if scores and scores[0][0] >= (b-a)*.42:
        if len(scores) == 1 or scores[0][0] - scores[1][0] >= min(.12, (b-a)*.16):
            label = scores[0][1]
    relevant = sorted(k for length, k in scores if length >= min(.08, (b-a)*.35))
    overlap = set()
    for i, t in enumerate(turns):
        if t["speaker"] not in relevant or t["end"] <= a:
            continue
        for u in turns[i+1:]:
            if u["start"] >= min(b, t["end"]):
                break
            if u["speaker"] in relevant and u["speaker"] != t["speaker"]:
                if min(b, t["end"], u["end"]) - max(a, t["start"], u["start"]) >= min(.05, (b-a)*.25):
                    overlap.update((t["speaker"], u["speaker"]))
    return label, sorted(overlap)


def _word_parts(row, a, b):
    """Split only when every source character is covered by matched words."""
    cursor, parts = 0, []
    for word in row.get("words", ()):
        text = word["text"].strip()
        start = row["text"].find(text, cursor)
        if (not text or start < 0 or row["text"][cursor:start].strip()
                or not a <= word["start"] < word["end"] <= b
                or (parts and word["start"] < parts[-1][1]["start"])):
            return []
        cursor = start + len(text)
        parts.append((start, word))
    return parts if not row["text"][cursor:].strip() else []


def align(rows, turns, duration, *, split=False, overlap_policy="dominant"):
    """Keep row order and literal text. Never invent word boundaries."""
    result = deepcopy(rows)
    output = []
    ordered = sorted(turns, key=lambda turn: turn["start"])
    starts = [turn["start"] for turn in ordered]
    latest_ends = list(accumulate((turn["end"] for turn in ordered), max))
    for index, row in enumerate(result):
        time = _bounds(row, duration)
        if time:
            a, b = time
            first = bisect_right(latest_ends, a)
            last = bisect_left(starts, b, lo=first)
            candidates = [t for t in ordered[first:last] if t["end"] > a]
            speaker, overlap = _active(candidates, a, b)
            row["overlap"] = overlap
            row["speaker"] = "" if overlap and overlap_policy == "unknown" else speaker
            for word in row.get("words", ()):
                span = _bounds(word, duration)
                if span:
                    word["speaker"], word["overlap"] = _active(candidates, *span)
                    if split and word["overlap"]:
                        word["speaker"] = ""
            if split:
                row["source_index"] = index
                parts = _word_parts(row, a, b)
                groups = [list(group) for _, group in groupby(parts, key=lambda x: (
                    x[1].get("speaker", ""), tuple(x[1].get("overlap", ()))))]
                if len({g[0][1].get("speaker") for g in groups if g[0][1].get("speaker")}) > 1:
                    for j, group in enumerate(groups):
                        words = [word for _, word in group]
                        end = groups[j+1][0][0] if j+1 < len(groups) else len(row["text"])
                        start = words[0]["start"]
                        output.append({**row, "text": row["text"][group[0][0]:end].strip(),
                                       "start": start, "at": start, "end": max(w["end"] for w in words),
                                       "speaker": words[0].get("speaker", ""), "words": words,
                                       "overlap": words[0].get("overlap", [])})
                    continue
                # A mixed segment without reliable word anchors has no single owner.
                labels = {t["speaker"] for t in candidates
                          if min(b, t["end"]) - max(a, t["start"]) >= min(.3, (b-a)*.2)}
                if len(labels) > 1 and not overlap:
                    row["speaker"] = ""
                    row["speaker_change"] = True
        else:
            row["speaker"] = ""
            row["overlap"] = []
            if split:
                row["source_index"] = index
        output.append(row)
    return output


def same_shape(original, edited):
    return len(original) == len(edited) and all(
        a.get("start") == b.get("start") and a.get("end") == b.get("end") and a.get("at") == b.get("at")
        for a, b in zip(original, edited)
    )


def _carried_labels(meta, turns):
    previous = meta.get("speaker_turns", ())
    aliases = meta.get("speaker_aliases") or {}
    if not aliases or not previous:
        return {}
    totals, votes = defaultdict(float), defaultdict(lambda: defaultdict(float))
    for row in turns:
        start, end = row["start"], row["end"]
        span = end - start
        totals[row["speaker"]] += span
        label, overlap = _active(previous, start, end)
        target = display_speaker(label, aliases)
        if label and target != label and not overlap:
            votes[row["speaker"]][target] += span
    names = {}
    for identifier, matching in votes.items():
        target = max(matching, key=matching.get)
        if target != identifier and matching[target] >= totals[identifier] * .75:
            names[identifier] = target
    return names


def apply_turns(meta, raw, *, duration, engine, overlap_policy="dominant"):
    original = meta.get("source_segments", meta["segments"])
    edited = meta["segments"]
    previous = meta.get("aligned_segments") or original
    keyed = len(previous) == len(edited) and all(type(r.get("source_index")) is int for r in previous)
    if not (same_shape(previous, edited) if keyed else same_shape(original, edited)):
        raise RuntimeError("Исходные интервалы изменились. Сначала сохраните новую расшифровку.")
    turns = intervals(raw, duration)
    labels = _carried_labels(meta, turns)
    saved = defaultdict(list)
    for i, (old, row) in enumerate(zip(previous, edited)):
        source = old["source_index"] if keyed else i
        baseline = old.get("text", original[source]["text"])
        manual = bool(row.get("speaker_manual")) or row["speaker"] != old["speaker"]
        saved[source].append((row, manual, row["text"] != baseline, baseline))
    resolved = defaultdict(list)
    for row in align(original, turns, duration, split=True, overlap_policy=overlap_policy):
        resolved[row["source_index"]].append(row)
    output, reference = [], []
    for i in range(len(original)):
        edits = saved[i]
        changed = any(manual or text for _, manual, text, _ in edits)
        rows = (align([row for row, _, _, _ in edits], turns, duration, overlap_policy=overlap_policy)
                if changed else resolved[i])
        for j, row in enumerate(rows):
            row["source_index"] = i
            for part in (row, *row.get("words", ())):
                part["speaker"] = labels.get(part.get("speaker", ""), part.get("speaker", ""))
                overlap = sorted({labels.get(name, name) for name in part.get("overlap", ())})
                part["overlap"] = overlap if len(overlap) > 1 else []
            reference.append({k: row[k] for k in ("at", "start", "end", "speaker", "text", "source_index")})
            if changed:
                reference[-1]["text"] = edits[j][3]
            if changed and edits[j][1]:
                row.update(speaker=edits[j][0]["speaker"], speaker_manual=True)
            output.append(row)
    meta.update(source_segments=original, aligned_segments=reference, segments=output,
                speaker_turns=turns, diarized=bool(turns), diarization_engine=engine,
                speaker_aliases=labels, speaker_undo=None, minutes=None)


def display_speaker(name, aliases):
    seen = set()
    while name in aliases and name not in seen:
        seen.add(name)
        name = aliases[name]
    return name


def rename_speakers(meta, source, target):
    if not isinstance(source, str) or not isinstance(target, str):
        raise ValueError()
    target = target.strip()
    if not source or not target or len(target) > 120 or source == target or any(ord(char) < 32 for char in target):
        raise ValueError()
    aliases = meta.get("speaker_aliases") or {}
    known = {row["speaker"] for row in meta["segments"]}
    known.update(display_speaker(row["speaker"], aliases) for row in meta.get("speaker_turns", ()))
    if source not in known:
        raise RuntimeError("Спикер отсутствует в текущей расшифровке.")
    meta.setdefault("source_segments", deepcopy(meta["segments"]))
    for row in meta["segments"]:
        if row["speaker"] == source:
            row.update(speaker=target, speaker_manual=True)
        for part in (row, *row.get("words", [])):
            if part is not row and part.get("speaker") == source:
                part["speaker"] = target
            if source in part.get("overlap", ()):
                labels = sorted({target if i == source else i for i in part["overlap"]})
                part["overlap"] = labels if len(labels) >= 2 else []
    # Names are display labels. Preserve engine output for diagnostics and reruns.
    flattened = {alias: display_speaker(alias, aliases) for alias in aliases}
    meta["speaker_aliases"] = {alias: target if name == source else name for alias, name in flattened.items()}
    meta["speaker_aliases"][source] = target
    meta["speaker_aliases"].pop(target, None)
    meta["minutes"] = None


def external_url(url, scope):
    if not isinstance(url, str) or len(url) > 2000:
        raise ValueError("Укажите URL диаризации.")
    p = urlsplit(url)
    if (p.scheme not in ("http", "https") or not p.hostname or p.username is not None
            or p.query or p.fragment or (scope == "work" and p.scheme != "https")):
        raise ValueError("Укажите полный URL диаризации. Для рабочего профиля нужен HTTPS.")
    return url


def _worker_command():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--diarization-worker"]
    # A Windows venv executable is a redirector. Use the actual interpreter
    # so the process that owns the model is the one the caller can cancel.
    executable = Path(sys.base_prefix) / "python.exe" if sys.platform == "win32" else Path(sys.executable)
    return [str(executable), "-B", "-m", "pysufler.diarization_worker"]


def _worker_env():
    if getattr(sys, "frozen", False):
        return None
    return {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}


def sherpa_available():
    return importlib.util.find_spec("sherpa_onnx") is not None


MODEL_FIELDS = ("segmentation", "embedding")
WORKER_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)


def model_status(path):
    if not path:
        return "unset"
    model = Path(path)
    if model.suffix.casefold() != ".onnx":
        return "invalid"
    try:
        return "selected" if model.is_file() and model.stat().st_size else "missing"
    except OSError:
        return "missing"


def models_in_folder(folder):
    root = Path(folder)
    candidates = {
        "segmentation": [root / "segmentation.onnx", root / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"],
        "embedding": [root / "embedding.onnx", *root.glob("*eres2net*.onnx")],
    }
    found = {key: [path for path in paths if model_status(str(path)) == "selected"]
             for key, paths in candidates.items()}
    if any(len(paths) != 1 for paths in found.values()):
        raise ValueError("Не удалось однозначно определить две модели. Выберите каждый файл отдельно.")
    if len({paths[0].resolve() for paths in found.values()}) != len(MODEL_FIELDS):
        raise ValueError("Для сегментации и эмбеддингов нужны разные файлы.")
    return {key: str(paths[0]) for key, paths in found.items()}


def _read_progress(target):
    try:
        return (target / "progress").read_text(encoding="ascii")
    except OSError:
        return ""


def sherpa(path, options, token, progress):
    if not sherpa_available():
        raise RuntimeError("Установите локальный движок Sherpa-ONNX по инструкции.")
    for key, label in (("segmentation", "сегментации"), ("embedding", "эмбеддингов")):
        if model_status(options.get(key)) != "selected":
            raise RuntimeError(f"Модель {label} отсутствует или пуста. Выберите файл ONNX.")
    args = [str(path), options["segmentation"], options["embedding"], str(options["speakers"]), str(options["threads"])]
    tuning = [str(options.get(key, fallback)) for key, fallback in
              (("threshold", .5), ("min_speakers", 0), ("max_speakers", 0), ("min_reaction", .25))]
    return local_worker(_worker_command() + args, _worker_env(), token, progress,
                        "Sherpa не загрузил модели ONNX. Проверьте целостность файлов и назначение каждой модели.",
                        suffix=tuning)


def pyannote(path, options, token, progress):
    python, model = (Path(options.get(key, "")) for key in ("pyannote_python", "pyannote_model"))
    if not (python.is_absolute() and python.is_file() and python.suffix.casefold() == ".exe"):
        raise RuntimeError("Выберите python.exe из отдельного окружения Pyannote.")
    if not (model.is_absolute() and model.is_dir() and (model / "config.yaml").is_file()):
        raise RuntimeError("Выберите папку с локальной моделью Community-1 и файлом config.yaml.")
    if any(str(p).startswith(("\\\\", "//")) for p in (python, model)):
        raise RuntimeError("Для Pyannote нужны локальные пути.")
    argv = [str(python), "-I", "-B", str(Path(__file__).with_name("pyannote_worker.py")), str(path), str(model),
            options["device"], *(str(options[k]) for k in ("speakers", "min_speakers", "max_speakers", "threads"))]
    env = _isolated_env()
    env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYANNOTE_METRICS_ENABLED="0", TORCH_FORCE_WEIGHTS_ONLY_LOAD="1")
    return local_worker(argv, env, token, progress,
                        "Pyannote не запустился. Проверьте отдельное окружение, локальные веса и выбранное устройство.")


def _isolated_env():
    return {k: v for k, v in os.environ.items() if k.upper() in
            {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "SYSTEMDRIVE", "USERPROFILE", "APPDATA", "LOCALAPPDATA"}}


def _rttm(file):
    rows = []
    with file.open(encoding="utf-8") as lines:
        for line in lines:
            parts = line.split()
            if not parts or parts[0] != "SPEAKER":
                continue
            if len(parts) != 10 or len(rows) >= 300000:
                raise RuntimeError("Некорректный результат RTTM от NeMo.")
            start, duration = map(float, parts[3:5])
            rows.append({"start": start, "end": start + duration, "speaker": parts[7]})
    return rows


def nemo(path, options, token, progress):
    binary = Path(options.get("nemo_cli", ""))
    model = Path(options.get("nemo_model", ""))
    if not (binary.is_absolute() and binary.is_file() and binary.name.casefold() == "nemo-speech.exe"):
        raise RuntimeError("Выберите локальный nemo-speech.exe из Windows-архива NVIDIA.")
    if not (model.is_absolute() and model.is_file() and model.suffix.casefold() == ".gguf"):
        raise RuntimeError("Выберите локальный файл модели Nemotron GGUF.")
    if any(str(p).startswith(("\\\\", "//")) for p in (binary, model)):
        raise RuntimeError("Для NeMo нужны локальные пути.")
    token.check()
    progress("NeMo определяет спикеров")
    with tempfile.TemporaryDirectory() as output:
        target = Path(output) / "speakers.rttm"
        command = [str(binary), "diarize", str(path), "--model", str(model), "--device",
                   options["device"], "--preset", "v3-offline", "--format", "rttm",
                   "--output", str(target)]
        if options.get("nemo_onset"):
            command.extend(("--onset", str(options["nemo_onset"])))
        proc = subprocess.Popen(command, cwd=binary.parent, env=_isolated_env(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=WORKER_FLAGS)
        try:
            while proc.poll() is None:
                token.check()
                token.event.wait(.10)
            token.check()
            if proc.returncode or not target.is_file():
                raise RuntimeError("NeMo не завершил диаризацию. Проверьте GGUF, сборку NeMo и выбранное устройство.")
            return _rttm(target)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def local_worker(argv, env, token, progress, model_error, *, suffix=()):
    token.check()
    with tempfile.TemporaryDirectory() as output:
        target = Path(output)
        proc = subprocess.Popen([*argv, output, *suffix], env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=WORKER_FLAGS)
        last = ""
        try:
            while proc.poll() is None:
                token.check()
                value = _read_progress(target)
                stage, sep, percent = value.partition(":")
                percent = percent if sep else stage
                if percent.isascii() and percent.isdecimal() and len(percent) <= 3 and value != last:
                    last = value
                    label = {"auto": "Автопоиск спикеров", "bound": "Уточняю число спикеров"}.get(stage, "Спикеры")
                    progress(f"{label} · {percent}%")
                token.event.wait(.10)
            token.check()
            if proc.returncode:
                if _read_progress(target) in ("", "models"):
                    raise RuntimeError(model_error)
                raise RuntimeError("Обработка аудио завершилась ошибкой. Проверьте модель, аудиофайл и доступную память.")
            return json.loads((target / "result.json").read_text(encoding="utf-8"))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def endpoint(path, options, token, progress):
    """Multipart contract for separate diarization, including IDP and LocalAI."""
    url = external_url(options["url"], options["scope"])
    headers = {"Authorization": "Bearer " + options["token"]} if options.get("token") else {}
    if headers and urlsplit(url).scheme != "https":
        raise RuntimeError("Передача ключа диаризации требует HTTPS.")
    form = {"model": options["model"], "response_format": "verbose_json"}
    if options["speakers"]:
        form["num_speakers"] = str(options["speakers"])

    async def request():
        task = asyncio.current_task()
        token.bind(asyncio.get_running_loop(), task)
        try:
            timing = httpx.Timeout(options["timeout"], connect=8)
            async with httpx.AsyncClient(verify=ssl.create_default_context(), timeout=timing,
                                         follow_redirects=False, trust_env=False) as client:
                with path.open("rb") as audio:
                    reply = await client.post(url, data=form, headers=headers,
                                              files={"file": ("meeting.wav", audio, "audio/wav")})
            if reply.status_code in (401, 403):
                raise RuntimeError(f"Модель диаризации недоступна с текущим ключом (HTTP {reply.status_code}).")
            if reply.status_code == 413:
                raise RuntimeError("Запись превышает лимит размера запроса сервиса диаризации.")
            if reply.status_code != 200:
                raise RuntimeError(f"Сервис диаризации вернул HTTP {reply.status_code}.")
            try:
                payload = reply.json()
                return payload["segments"]
            except (TypeError, KeyError, ValueError):
                raise RuntimeError("Сервис диаризации вернул неподдерживаемый ответ.") from None
        except asyncio.CancelledError:
            raise GenerationCancelled() from None
        except httpx.TimeoutException:
            raise RuntimeError("Время ожидания сервиса диаризации истекло.") from None
        except httpx.RequestError:
            raise RuntimeError("Не удалось подключиться к сервису диаризации.") from None
        finally:
            token.unbind()

    progress("Ожидаю интервалы спикеров")
    return asyncio.run(request())


ADAPTERS = {"sherpa": sherpa, "endpoint": endpoint, "pyannote": pyannote, "nemo": nemo}


def run(engine, path, options, token, progress):
    if engine not in ADAPTERS:
        raise ValueError("Неизвестный движок диаризации.")
    token.check()
    result = ADAPTERS[engine](path, options, token, progress)
    token.check()
    return result
