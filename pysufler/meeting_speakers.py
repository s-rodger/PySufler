"""Reversible speaker edits and timing statistics for one meeting."""

from copy import deepcopy
from math import isfinite


def _labels(row):
    fields = ("speaker", "speaker_manual", "overlap")
    return {key: deepcopy(row[key]) for key in fields if key in row}


def snapshot(meta, indices):
    segments = meta["segments"]
    return {
        "aliases": deepcopy(meta.get("speaker_aliases", {})),
        "rows": {str(i): [_labels(segments[i]), *map(_labels, segments[i].get("words", ()))]
                 for i in indices},
    }


def rename_row(row, name):
    old = row["speaker"]
    if old == name:
        return
    row.update(speaker=name, speaker_manual=True)
    for part in (row, *row.get("words", ())):
        if part is not row and part.get("speaker") == old:
            part["speaker"] = name
        if old in part.get("overlap", ()):
            other = sorted(({name if x == old else x for x in part["overlap"]}) - {""})
            part["overlap"] = other if len(other) > 1 else []


def split(meta, source, target, indices):
    rows = meta["segments"]
    if (not isinstance(target, str) or not 1 <= len(target.strip()) <= 120
            or any(ord(char) < 32 for char in target)
            or not isinstance(source, str) or not source or not isinstance(indices, list)
            or not indices or any(type(i) is not int or not 0 <= i < len(rows) for i in indices)):
        raise RuntimeError("Выберите реплики одного спикера и укажите имя нового.")
    target = target.strip()
    existing = {row["speaker"] for row in rows}
    existing.update(meta.get("speaker_aliases", {}).values())
    if target in existing:
        raise RuntimeError("Для разделения укажите подпись, которой ещё нет в расшифровке.")
    indices = set(indices)
    if any(rows[i]["speaker"] != source for i in indices) or all(
            i in indices for i, row in enumerate(rows) if row["speaker"] == source):
        raise RuntimeError("Выберите только часть реплик исходного спикера.")
    if "source_segments" not in meta:
        meta["source_segments"] = deepcopy(rows)
    meta["speaker_undo"] = snapshot(meta, sorted(indices))
    for i in indices:
        rename_row(rows[i], target)


def undo(meta):
    change = meta.get("speaker_undo")
    if not change:
        raise RuntimeError("Нет правки спикеров, которую можно отменить.")
    for index, labels in change["rows"].items():
        row = meta["segments"][int(index)]
        for part, previous in zip((row, *row.get("words", ())), labels):
            for key in ("speaker", "speaker_manual", "overlap"):
                part.pop(key, None)
            part.update(previous)
    meta["speaker_aliases"] = change["aliases"]
    del meta["speaker_undo"]


def statistics(rows):
    groups = {}
    for row in rows:
        name = row["speaker"]
        if not name:
            continue
        group = groups.setdefault(name, {"speaker": name, "first": row["at"], "intervals": 0, "ranges": []})
        group["first"] = min(group["first"], row["at"])
        start, end = row.get("start"), row.get("end")
        if all(type(x) in (float, int) and isfinite(x) for x in (start, end)) and 0 <= start < end:
            group["intervals"] += 1
            group["ranges"].append((start, end))
    for group in groups.values():
        total, previous = 0.0, 0.0
        ranges = group.pop("ranges")
        for start, end in sorted(ranges):
            total += max(0, end - max(start, previous))
            previous = max(previous, end)
        group["seconds"] = round(total, 3) if ranges else None
    return list(groups.values())
