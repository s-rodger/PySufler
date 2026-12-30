"""Export the reviewed snapshot of locally sourced meeting evidence."""
from datetime import date, timedelta
import re

from .meeting_export import _word
from .meeting_store import clock_text

PREPARATION = {
    "decisions": "Последние решения", "open": "Незавершённые поручения",
    "deadlines": "Ближайшие сроки", "overdue": "Просроченные поручения",
    "questions": "Открытые вопросы", "blockers": "Известные блокеры", "changes": "Изменения договорённостей",
    "topics": "Темы для обсуждения",
}
PERIOD = {
    "completed": "Выполненные поручения", "open": "Текущие задачи",
    "decisions": "Принятые решения", "questions": "Оставшиеся проблемы",
    "planned": "Запланированные действия",
}


def report_period(filters):
    end = date.fromisoformat(filters["until"]) if filters.get("until") else date.today()
    start = date.fromisoformat(filters["since"]) if filters.get("since") else end - timedelta(days=6)
    if start > end:
        raise RuntimeError("Начало периода не может быть позже окончания.")
    return start.isoformat(), end.isoformat()


def export_report(path, fmt, groups, filters, *, period=False, reviewed=None, comment="", additional=()):
    if fmt not in ("docx", "md", "txt") or path.suffix.casefold() != "." + fmt or path.exists():
        raise RuntimeError("Укажите новое имя файла с выбранным расширением.")
    sections = PERIOD if period else PREPARATION
    title = "Отчёт за период" if period else "Подготовка к совещанию"
    lines = [("Title", title)]
    if period or filters.get("since") or filters.get("until"):
        bounds = report_period(filters) if period else (filters.get("since") or "без начала", filters.get("until") or "без окончания")
        lines.append(("Normal", "Период: " + " — ".join(bounds)))
    if filters.get("project"):
        lines.append(("Normal", "Проект: " + filters["project"]))
    matched = set()
    for key, label in sections.items():
        lines.append(("Heading1", label))
        for item in groups.get(key, ()):
            key_id = key + ":" + item["id"]
            if reviewed is not None and key_id not in reviewed:
                continue
            if reviewed is not None and item["revision"] != reviewed[key_id]:
                raise RuntimeError("Источники изменились. Обновите отчёт и проверьте его заново.")
            matched.add(key_id)
            origin = ", ".join(f"реплика {r['ref']}" + (f" · {clock_text(r['at'])}" if r["at"] is not None else "")
                               for r in item["refs"])
            fact = " · ".join(part for part in (item["text"], item["owner"], item["due"]) if part)
            lines.append(("Normal", f"{fact} ({item['title']} · {item['day'][:10]} · {origin})"))
            for document in item.get("documents", ()):
                lines.append(("Normal", f"{document['name']} · {document['location']} · {document['text']}"))
    if reviewed is not None and matched != set(reviewed):
        raise RuntimeError("Состав отчёта изменился. Обновите его перед экспортом.")
    if additional:
        lines.append(("Heading1", "Выбранные материалы"))
        for item in additional:
            origin = " · ".join(str(item.get(key) or "") for key in ("name", "location", "url") if item.get(key))
            lines.append(("Normal", f"{origin} · {item['text']}"))
    if comment:
        lines.extend((("Heading1", "Комментарий пользователя"), ("Normal", comment)))
    if fmt == "docx":
        _word(lines, path)
    else:
        with path.open("x", encoding="utf-8", newline="\n") as out:
            for style, text in lines:
                prefix = ""
                if fmt == "md":
                    prefix = {"Title": "# ", "Heading1": "## "}.get(style, "")
                    text = re.sub(r"([\\`*_{}\[\]<>#!|])", r"\\\1", text)
                out.write(prefix + text + "\n\n")
