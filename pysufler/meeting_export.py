"""Portable text and OOXML export. No Word installation or online conversion."""
from datetime import datetime
import json
import math
import re
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZIP_DEFLATED

from .meeting_store import clock_text
from .meeting_facts import JIRA as JIRA_REFERENCE, dated, has_reference

SECTIONS = (("details", "Ход обсуждения"), ("decisions", "Принятые решения"),
            ("actions", "Поручения"), ("milestones", "Даты событий"),
            ("questions", "Открытые вопросы"), ("jira", "Задачи Jira"))



def _label(segment):
    who = segment["speaker"]
    overlap = segment.get("overlap") or []
    if overlap:
        mark = "перекрытие: " + ", ".join(overlap)
        who = f"{who} ({mark})" if who else mark.capitalize()
    return who + " — " if who else ""


def _references(meta, item):
    refs = dict.fromkeys((item["ref"], *item.get("refs", ())))
    for ref in refs:
        if type(ref) is int and 1 <= ref <= len(meta["segments"]):
            yield ref, meta["segments"][ref-1]


def _reference(meta, item):
    labels = []
    for ref, seg in _references(meta, item):
        at = item.get("at", seg.get("start")) if ref == item["ref"] else seg.get("start")
        cite = f"реплика {ref}"
        if type(at) in (int, float) and math.isfinite(at) and 0 <= at <= meta["duration"]:
            cite += " · " + clock_text(at)
        if seg.get("speaker"):
            cite += " · " + seg["speaker"]
        labels.append(cite)
    return ", ".join(labels)


def _lines(meta, kind):
    yield "Title", meta["title"]
    date = datetime.fromisoformat(meta["date"]).strftime("%d.%m.%Y")
    yield "Meta", ("Протокол" if kind == "minutes" else "Расшифровка") + " от " + date + ", " + clock_text(meta["duration"])
    if meta["participants"]:
        yield "Normal", "Участники встречи — " + ", ".join(meta["participants"])
    if kind == "transcript":
        for segment in meta["segments"]:
            label = (clock_text(segment["start"]) + "  ") if segment.get("start") is not None else ""
            yield "Normal", label + _label(segment) + segment["text"]
        return
    notes = meta["minutes"]
    short = notes.get("detail") == "brief"
    intro = notes.get("intro", notes["summary"])
    if short and any(notes[key] for key in ("decisions", "actions", "questions")):
        intro = ""
    if intro:
        yield "Heading1", "Краткое содержание"
        yield "Normal", intro
    for key, title in SECTIONS:
        items = notes.get(key, [])
        if short and key == "details":
            printed = {item["text"] for item in notes.get("highlights", []) if item["text"] in intro}
            items = [item for item in items if item["text"] not in printed
                     and (has_reference(item["text"]) or dated(item["text"]) or JIRA_REFERENCE.search(item["text"]))]
            title = "Даты и обозначения"
        if not items and (short or key in ("details", "milestones")):
            continue
        yield "Heading1", title
        if not items:
            yield "Normal", "AI не выделил сведений для этого раздела."
        for item in items:
            cite = _reference(meta, item)
            suffix = ""
            if key == "actions":
                owner = "Ответственный — " + item["owner"] if item.get("owner") else "Ответственный не определён"
                due = "Срок — " + item["due"] if item.get("due") else "Срок не установлен"
                suffix = f"\n{owner}. {due}."
            utterance = item["text"].rstrip(" ,;:")
            if key != "jira" and utterance and utterance[-1] not in ".!?…":
                utterance += "."
            yield "Normal", utterance + (" (" + cite + ")" if cite else "") + suffix
    yield "Meta", "Протокол подготовлен с помощью ИИ. Сверьте выводы с расшифровкой."


def public_document(meta, kind):
    if kind not in ("transcript", "minutes") or not meta["segments"] or (kind == "minutes" and not meta["minutes"]):
        raise RuntimeError("Для выбранного экспорта ещё нет данных.")
    doc = {k: meta[k] for k in ("title", "date", "participants", "duration")}
    if kind == "minutes":
        doc["minutes"] = meta["minutes"]
        groups = [meta["minutes"].get(key, []) for key, _ in SECTIONS] + [meta["minutes"].get("highlights", [])]
        refs = {ref for group in groups for item in group for ref, _ in _references(meta, item)}
        doc["sources"] = {ref: {k: meta["segments"][ref-1].get(k)
                                for k in ("at", "start", "end", "speaker", "overlap")} for ref in sorted(refs)}
    else:
        doc["segments"] = meta["segments"]
        doc["diarized"] = meta["diarized"]
        if "source_segments" in meta:
            doc["source_segments"] = meta["source_segments"]
        if "initial_segments" in meta:
            doc["initial_segments"] = meta["initial_segments"]
        doc["subtitle_cues"] = subtitle_cues(meta)
        if meta.get("speaker_turns"):
            doc["speaker_turns"] = meta["speaker_turns"]
            doc["speaker_aliases"] = meta.get("speaker_aliases", {})
    return doc


def subtitle_cues(meta):
    """Create millisecond-bounded cues without editing recorded STT intervals."""
    limit = math.floor(meta["duration"] * 1000)
    spans = []
    for index, row in enumerate(meta["segments"], 1):
        start, end = row.get("start"), row.get("end")
        if not all(type(v) in (int, float) and math.isfinite(v) for v in (start, end)):
            continue
        start, end = max(0, round(start * 1000)), min(limit, round(end * 1000))
        if end > start:
            spans.append((start, end, index, row))
    cues, by_speaker = [], {}
    for start, end, index, row in sorted(spans, key=lambda span: (span[0], span[2])):
        speaker, overlap = row.get("speaker", ""), row.get("overlap") or []
        if row.get("speaker_change") and not row.get("speaker_manual"):
            speaker = ""
        prior = by_speaker.get(speaker)
        if speaker and prior and set(overlap) == set(prior["overlap"]) and start < prior["end_ms"]:
            prior["end_ms"] = max(prior["end_ms"], end)
            prior["text"] += " " + row["text"]
            prior["refs"].append(index)
        else:
            cue = {"start_ms": start, "end_ms": end, "speaker": speaker,
                   "overlap": overlap, "text": row["text"], "refs": [index]}
            cues.append(cue)
            if speaker:
                by_speaker[speaker] = cue
    return cues


def _subtitle(meta, ext, cues):
    if sum(len(cue["refs"]) for cue in cues) != len(meta["segments"]):
        raise RuntimeError("Для субтитров нужны временные метки от STT.")
    def stamp(value):
        seconds, ms = divmod(value, 1000)
        return clock_text(seconds) + ("," if ext == "srt" else ".") + f"{ms:03d}"
    blocks = ["WEBVTT"] if ext == "vtt" else []
    for i, row in enumerate(cues, 1):
        content = _label(row) + row["text"]
        text = escape(" ".join(content.split()))
        blocks.append(f"{i}\n{stamp(row['start_ms'])} --> {stamp(row['end_ms'])}\n{text}")
    return "\n\n".join(blocks) + "\n"


def export(meta, kind, ext, target):
    doc = public_document(meta, kind)
    if ext == "docx":
        _word(_lines(meta, kind), target)
        return
    if ext == "json":
        text = json.dumps(doc, ensure_ascii=False, indent=2)
    elif ext in ("srt", "vtt") and kind == "transcript":
        text = _subtitle(meta, ext, doc["subtitle_cues"])
    elif ext in ("txt", "md"):
        paragraphs = []
        for style, body in _lines(meta, kind):
            if ext == "md":
                body = re.sub(r"([\\\[\]!*_#\x60~|])", r"\\\1", escape(body))
                body = {"Title": "# ", "Heading1": "## "}.get(style, "") + body.replace("\n", "  \n")
            paragraphs.append(body)
        text = "\n\n".join(paragraphs) + "\n"
    else:
        raise RuntimeError("Выберите формат документа.")
    target.write_text(text, encoding="utf-8", newline="\n")


def _word(lines, target):
    # Minimal native WordprocessingML, text nodes only. No macros, linked
    # resources, author metadata or templating dependency in the portable app.
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    rels = "http://schemas.openxmlformats.org/package/2006/relationships"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    def relationship(kind, filename):
        return (f'<Relationships xmlns="{rels}"><Relationship Id="rId1" Type="{rel}/{kind}" '
                f'Target="{filename}"/></Relationships>')
    style_xml = []
    for code, name, size, before in (("Normal", "Normal", 24, 0), ("Meta", "Metadata", 21, 0),
                                     ("Title", "Title", 36, 0), ("Heading1", "heading 1", 30, 240)):
        heading = code in ("Heading1", "Title")
        props = "<w:keepNext/>" if heading else ""
        outline = '<w:outlineLvl w:val="0"/>' if code == "Heading1" else ""
        emphasis = "<w:b/>" if heading else ""
        style_xml.append(f'<w:style w:type="paragraph" w:styleId="{code}"><w:name w:val="{name}"/>'
                         f'<w:pPr>{props}<w:widowControl/><w:spacing w:before="{before}" w:after="120" '
                         f'w:line="264" w:lineRule="auto"/>{outline}</w:pPr>'
                         '<w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" '
                         f'w:cs="Times New Roman"/>{emphasis}<w:sz w:val="{size}"/><w:lang w:val="ru-RU"/>'
                         '</w:rPr></w:style>')
    with ZipFile(target, "w", compression=ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   f'<Override PartName="/word/document.xml" ContentType="{mime}.document.main+xml"/>'
                   f'<Override PartName="/word/styles.xml" ContentType="{mime}.styles+xml"/></Types>')
        z.writestr("_rels/.rels", relationship("officeDocument", "word/document.xml"))
        z.writestr("word/_rels/document.xml.rels", relationship("styles", "styles.xml"))
        z.writestr("word/styles.xml", f'<w:styles xmlns:w="{w}">' + "".join(style_xml) + '</w:styles>')
        with z.open("word/document.xml", "w") as out:
            out.write(f'<w:document xmlns:w="{w}"><w:body>'.encode())
            for style, value in lines:
                value = re.sub(r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]", "", value)
                content = '</w:t><w:br/><w:t xml:space="preserve">'.join(map(escape, value.splitlines()))
                out.write((f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr><w:r>'
                           f'<w:t xml:space="preserve">{content}</w:t></w:r></w:p>').encode())
            out.write(b'<w:sectPr><w:pgSz w:w="12240" w:h="15840"/>'
                      b'<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
                      b'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr></w:body></w:document>')
