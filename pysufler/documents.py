"""Read-only, bounded text extraction and evidence selection for local documents."""
import csv
from dataclasses import dataclass
import io
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET
from zipfile import ZipFile

FORMATS = {".txt", ".md", ".pdf", ".docx", ".csv", ".xlsx", ".json", ".log"}
IMAGES = {".png", ".jpg", ".jpeg"}
MAX_FILE = 12 * 1024**2
MAX_XML = 3 * 1024**2
MAX_TEXT = 160_000
MAX_PASSAGE = 1400
MAX_FILES = 5
_WORD = re.compile(r"[\w-]{3,}", re.UNICODE)
_STOP = {"что", "как", "этого", "этот", "какой", "какие", "документа", "документе",
         "найди", "скажи", "покажи", "пожалуйста", "для", "или", "который", "вложении"}


@dataclass(frozen=True)
class Passage:
    location: str
    text: str


@dataclass(frozen=True)
class Document:
    id: str
    name: str
    passages: tuple[Passage, ...]
    limited: bool = False
    size: int = 0
    image: str = ""
    project: str = ""
    selected: bool = True

    def summary(self):
        return {"id": self.id, "name": self.name, "count": len(self.passages), "limited": self.limited,
                "format": Path(self.name).suffix[1:].upper(), "size": self.size, "image": bool(self.image),
                "project": self.project, "selected": self.selected}


def _local(path):
    if str(path).startswith(("\\\\", "//")):
        raise ValueError("Выберите локальный файл.")
    stamp = path.stat(follow_symlinks=False)
    if path.suffix.casefold() not in FORMATS | IMAGES or not path.is_file() or path.is_symlink() or (
        getattr(stamp, "st_file_attributes", 0) & 0x400
    ):
        raise ValueError("Неподдерживаемый тип локального документа.")
    if not 0 < stamp.st_size <= MAX_FILE:
        raise ValueError("Допустимый размер файла — до 12 МБ.")


def _text(raw):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        text = raw.decode("utf-8-sig")
    if "\0" in text:
        raise ValueError("Для текстовых форматов используйте UTF-8 или UTF-16 с BOM.")
    return text


def _lines(text):
    block, start, size, last = [], 1, 0, 0
    for index, line in enumerate(text.splitlines(), 1):
        for offset in range(0, len(line) or 1, MAX_PASSAGE):
            part = line[offset:offset + MAX_PASSAGE]
            if block and (size + len(part) >= MAX_PASSAGE or not part.strip()):
                yield f"Строки {start}–{last}", "\n".join(block)
                block, size = [], 0
            if part.strip():
                if not block:
                    start = index
                block.append(part)
                size += len(part) + 1
                last = index
    if block:
        yield f"Строки {start}–{last}", "\n".join(block)


def _xml(archive, name):
    member = archive.getinfo(name)
    if member.file_size > MAX_XML:
        raise ValueError("Структура офисного документа превышает лимит.")
    with archive.open(member) as stream:
        raw = stream.read(MAX_XML + 1)
    if len(raw) > MAX_XML or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", raw.replace(b"\x00", b""), re.I):
        raise ValueError("Неподдерживаемая XML-структура.")
    return ET.fromstring(raw)


def _docx(archive):
    body = _xml(archive, "word/document.xml")
    nodes = body.findall(".//{*}p")
    section = ""
    for number, line in enumerate(nodes, 1):
        text = "".join(node.text or "" for node in line.findall(".//{*}t"))
        if text.strip():
            style = line.find("./{*}pPr/{*}pStyle")
            if style is not None and any(re.match(r"heading|title|заголовок", value, re.I)
                                          for value in style.attrib.values()):
                section = text[:100]
            yield (f"Раздел «{section}» · " if section else "") + f"Абзац {number}", text


def _xlsx(archive):
    identifiers = sorted((name for name in archive.namelist()
                          if re.fullmatch(r"xl/worksheets/sheet[1-9][0-9]{0,3}\.xml", name)),
                         key=lambda x: int(x.rsplit("sheet", 1)[1][:-4]))
    strings = []
    if "xl/sharedStrings.xml" in archive.namelist():
        strings = ["".join(el.text or "" for el in item.findall(".//{*}t"))
                   for item in _xml(archive, "xl/sharedStrings.xml").findall("{*}si")]
    sheet_names = {}
    if {"xl/workbook.xml", "xl/_rels/workbook.xml.rels"} <= set(archive.namelist()):
        targets = {rel.get("Id"): rel.get("Target", "") for rel in _xml(archive, "xl/_rels/workbook.xml.rels")
                   if rel.get("TargetMode") != "External"}
        for sheet in _xml(archive, "xl/workbook.xml").findall(".//{*}sheet"):
            relation = next((value for key, value in sheet.attrib.items() if key.endswith("}id")), None)
            target = targets.get(relation, "")
            target = target.lstrip("/") if target.startswith("/") else "xl/" + target
            sheet_names[target] = sheet.get("name", "")[:100]
    for name in identifiers:
        sheet = int(name.rsplit("sheet", 1)[1][:-4])
        label = f"«{sheet_names[name]}»" if sheet_names.get(name) else str(sheet)
        for number, row in enumerate(_xml(archive, name).findall(".//{*}row"), 1):
            values = []
            for cell in row.findall("{*}c"):
                value = cell.findtext("{*}v") or ""
                if cell.get("t") == "s":
                    value = strings[int(value)] if value.isascii() and value.isdigit() and int(value) < len(strings) else ""
                elif cell.get("t") == "inlineStr":
                    value = "".join(el.text or "" for el in cell.findall(".//{*}t"))
                if value:
                    values.append(f"{cell.get('r','')}: {value[:1200]}")
            if values:
                yield f"Лист {label}, строка {row.get('r',str(number))[:12]}", " | ".join(values)


def _pdf(raw):
    from pypdf import PdfReader, apply_configuration
    budget = 12 * 1024**2
    with apply_configuration(maximum_declared_stream_length=budget, zlib_maximum_output_length=budget,
                             lzw_maximum_output_length=budget, jbig2_maximum_output_length=budget,
                             array_based_stream_maximum_output_length=budget,
                             stream_decoding_work_maximum_length=40 * 1024**2,
                             page_tree_maximum_entries=2000):
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            raise ValueError("Для PDF с паролем сначала сохраните локальную разблокированную копию.")
        for number, page in enumerate(reader.pages, 1):
            if number > 100:
                yield "", ""
                break
            data = page.extract_text() or ""
            if data.strip():
                yield f"Страница {number}", data


def extract(path):
    _local(path)
    with path.open("rb") as stream:
        raw = stream.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE:
        raise ValueError("Допустимый размер файла — до 12 МБ.")
    suffix = path.suffix.casefold()
    if suffix in (".docx", ".xlsx"):
        with ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) > 4000 or len({m.filename for m in members}) != len(members):
                raise ValueError("Недопустимая структура офисного документа.")
            return _collect(_docx(archive) if suffix == ".docx" else _xlsx(archive))
    if suffix == ".pdf":
        return _collect(_pdf(raw))
    text = _text(raw)
    if suffix == ".csv":
        sample = text[:8192]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        return _collect((f"Строка {index}", " | ".join(row)) for index, row in
                        enumerate(csv.reader(io.StringIO(text), dialect, strict=True), 1))
    if suffix == ".json":
        json.loads(text)
    return _collect(_lines(text))


def _collect(rows):
    size, passages, limited = 0, [], False
    for location, text in rows:
        if not location:
            limited = True
            break
        text = "".join(ch for ch in text if ch in "\n\t" or ord(ch) >= 32).strip()
        for start in range(0, len(text), MAX_PASSAGE):
            if size >= MAX_TEXT or len(passages) >= 500:
                return passages, True
            part = text[start:start + min(MAX_PASSAGE, MAX_TEXT - size)]
            passages.append(Passage(location, part))
            size += len(part)
    if not passages:
        raise ValueError("В документе нет извлекаемого текста. Для сканов нужна текстовая копия.")
    return passages, limited


def evidence(documents, question, *, project=""):
    from .memory_query import fold

    def terms(value):
        return {word for word in _WORD.findall(value.casefold().replace("ё","е")) if word not in _STOP}
    query = terms(question)
    project_match = re.compile(r"(?<!\w)" + re.escape(fold(project)) + r"(?!\w)") if project else None
    result = []
    for doc in documents:
        if not doc.selected or doc.project and fold(doc.project) != fold(project):
            continue
        passages = enumerate(doc.passages)
        if project_match and not doc.project and not project_match.search(fold(doc.name)):
            passages = ((offset, passage) for offset, passage in passages
                        if project_match.search(fold(passage.location + "\n" + passage.text)))
        ranked = sorted(passages, key=lambda row: (
            -len(query & terms(row[1].text)), row[0]))
        # Reserve one passage per file for comparisons, then rank the extras.
        for rank, (offset, passage) in enumerate(ranked[:3]):
            score = len(query & terms(passage.text))
            if rank == 0 or score:
                result.append((doc, offset, passage, rank == 0, score))
    ranked = sorted(result,key=lambda row: (-row[3], -row[4]))[:8]
    return [dict(docId=doc.id, index=index, name=doc.name, location=passage.location,
                 text=passage.text, ref=f"D{number}")
            for number,(doc,index,passage,_,_) in enumerate(ranked, 1)]


def image_preview(path):
    import base64
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QSize, Qt
    from PySide6.QtGui import QImageReader
    _local(path)
    reader = QImageReader(str(path))
    if bytes(reader.format()) not in (b"png", b"jpeg"):
        raise ValueError("Неподдерживаемый тип изображения.")
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > 24_000_000:
        raise ValueError("Недопустимая размерность изображения.")
    reader.setAutoTransform(True)
    if max(size.width(), size.height()) > 1440:
        reader.setScaledSize(size.scaled(QSize(1440, 1440), Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    output = QByteArray()
    buffer = QBuffer(output)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if image.isNull() or not image.save(buffer, "JPEG", 86) or output.size() > 1024**2:
        raise ValueError("Не удалось подготовить изображение.")
    return base64.b64encode(bytes(output)).decode("ascii")


def main(args):
    """Isolate document parsing from the Qt process and audio threads."""
    try:
        # Keep parser log output away from the protocol.
        import logging
        logging.disable(logging.CRITICAL)
        path = Path(args[0])
        if path.suffix.casefold() in IMAGES:
            result = {"image": image_preview(path), "passages": [], "limited": False}
        else:
            rows, limited = extract(path)
            result = {"passages": [[r.location,r.text] for r in rows], "limited": limited}
        result["size"] = path.stat().st_size
    except ValueError as exc:
        # Low-level parsing errors can contain private text.
        result = {"error": str(exc) if type(exc) is ValueError and str(exc).startswith(
            ("Выберите","Неподдерживаемый","Допустимый","Структура","Для PDF","В документе","Недопустимая")) else
            "Не удалось безопасно прочитать документ."}
    except Exception:
        result = {"error": "Не удалось безопасно прочитать документ."}
    sys.stdout.buffer.write(json.dumps(result,ensure_ascii=False).encode("utf-8"))

