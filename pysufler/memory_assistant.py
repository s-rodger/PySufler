"""Grounded assistant responses with separate general knowledge."""
import re

from .meeting_memory import answer, merge_evidence, visible_conflicts
from .memory_embeddings import VectorCache, allow_route, hybrid_rank
from .memory_query import issue_id, project_scope
from .minutes import _generate
from .oral import sentences


def retrieve(store, question, filters, dictionary, llm, scope, token, *, semantic=True):
    lexical = store.candidates(filters, question, dictionary)
    project, _ = project_scope(question)
    if project:
        if filters.get("project") and filters["project"].casefold() != project.casefold():
            return [], False, False
        filters = {**filters, "project": project}
    if not semantic or issue_id(question.upper()):
        return lexical, False, False
    try:
        settings = store.embeddings(private=True)
        if not settings["enabled"]:
            return lexical, False, False
        allow_route(settings, scope, llm)
        pool = store.embedding_records(filters)
        cache = VectorCache(store.library)
        rows = hybrid_rank(settings, question, lexical, pool, token, 8, cache) if pool else lexical
        return merge_evidence(rows), False, cache.status(settings,pool)["indexed"] < len(pool)
    except (RuntimeError, ValueError, OSError, TypeError, KeyError):
        return lexical, True, False


def respond(store, settings, scope, mode, question, dictionary, token, progress, *, llm_allowed=True, details=False,
            lookup="", project=""):
    progress("Ищу сведения в памяти")
    sources, degraded, incomplete = retrieve(store, lookup or question, {"project": project}, dictionary,
                                             settings, scope, token, semantic=llm_allowed and not lookup)
    token.check()
    if sources:
        progress(f"Найдено источников: {len(sources)}")
    if llm_allowed and (sources or mode == "mixed"):
        progress("Формирую ответ")
    selection = answer(settings, question, sources, token) if sources and llm_allowed else {}
    conflicts = visible_conflicts(sources)
    verified = selection.get("items") if selection.get("status") in ("selected","conflicts") else []
    literal = issue_id(question.upper())
    if not verified and literal:
        verified = [row for row in sources if row["task"] == literal[0]]
    if not llm_allowed:
        verified = sources
    marked = {row["id"]: row for row in conflicts}
    selection_rows = ([marked.get(row["id"], row) for row in sources] if conflicts else
                      verified if mode == "mixed" else verified or sources)
    rows = selection_rows[:8 if details or conflicts else 2]
    parts = []
    if rows:
        label = "В источниках есть различия" if conflicts else "По памяти совещаний" if verified else "Найденные записи для проверки"
        def display(row):
            fact = row["text"] if details else sentences(row["text"])[0]
            if row["kind"] == "fragment":
                ref = next((ref for ref in row.get("refs", ()) if ref.get("speaker")), None)
                if ref:
                    name = re.sub(r"[<>*_~`\[\]\\]", "", ref["speaker"])
                    fact = f"{name}: {fact}"
            marked = "Устаревшая запись · " if row.get("superseded_by") else ""
            if row.get("conflict_fields"):
                marked = "Расхождение · "
            attributes = [row[key] for key in ("owner", "due") if row[key] and row[key].casefold() not in fact.casefold()]
            before = row.get("previous")
            changes = [f"{label}: {before[key] or 'не указан'} → {row[key] or 'не указан'}"
                       for key, label in (("owner", "ответственный"), ("due", "срок"))
                       if before and before[key] != row[key]]
            if before and before["status"] != row["status"]:
                statuses = {"open": "открыто", "progress": "в работе", "done": "выполнено", "cancelled": "отменено"}
                changes.append(f"статус: {statuses.get(before['status'], 'не указан')} → "
                               f"{statuses.get(row['status'], 'не указан')}")
            if before and before["text"] != row["text"] and row["kind"] == "decision":
                changes.append("ранее: " + before["text"])
            return "- " + marked + fact + "".join(" · " + value for value in (*attributes, *changes))
        parts.append(f"**{label}**\n\n" + "\n".join(map(display,rows)))
    if not rows and mode == "mixed" and llm_allowed and not project and not project_scope(question)[0]:
        token.check()
        try:
            length = "До шести предложений." if details else "От одного до трёх коротких предложений."
            general = _generate(settings, [
                {"role":"system","content":"Ответь общими знаниями. " + length +
                 " Не выдумывай сведения о встречах, участниках или договорённостях. "
                 "Если вопрос требует сведений конкретной встречи, верни единственное слово НЕТ_СВЕДЕНИЙ."},
                {"role":"user","content":question}], token, None, token_budget=1024 if details else 768).strip()
        except RuntimeError:
            general = ""
        if (general and "НЕТ_СВЕДЕНИЙ" not in general.upper()
                and not re.search(r"\b(?:нет доступа|не имею доступа|мне недоступн\w*|не могу знать)\b", general, re.I)):
            parts.append("**Общие знания модели**\n\n" + general)
    if not parts:
        if incomplete:
            parts.append("Подтверждённых совпадений пока нет. Семантический индекс ещё не завершён, доступен полнотекстовый поиск.")
        elif degraded:
            parts.append("Поиск по тексту не нашёл подтверждённых совпадений. Embeddings сейчас недоступны.")
        else:
            parts.append("В выбранной библиотеке нет подтверждённых сведений по этому вопросу.")
    token.check()
    return {"text":"\n\n".join(parts), "sources":rows,
            "status":"ready" if rows or parts[0].startswith("**") else "unavailable", "degraded":degraded,
            "details":details, "memoryQuery": lookup or question if rows else ""}
