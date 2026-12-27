"""Grounded assistant responses with separate general knowledge."""
from .meeting_memory import answer
from .memory_embeddings import VectorCache, allow_route, hybrid_rank
from .memory_query import issue_id
from .minutes import _generate


def retrieve(store, question, filters, dictionary, llm, scope, token, *, semantic=True):
    lexical = store.candidates(filters, question, dictionary)
    if not semantic or issue_id(question.upper()):
        return lexical, False
    try:
        settings = store.embeddings(private=True)
        if not settings["enabled"]:
            return lexical, False
        allow_route(settings, scope, llm)
        pool = store.search({**filters, "query":"", "offset":0}, limit=1500, confirmed=True)["items"]
        rows = hybrid_rank(settings, question, lexical, pool, token, 8, VectorCache(store.library)) if pool else lexical
        return rows, False
    except (RuntimeError, ValueError, OSError, TypeError, KeyError):
        return lexical, True


def respond(store, settings, scope, mode, question, dictionary, token, progress, *, llm_allowed=True):
    progress("Ищу сведения в памяти")
    sources, degraded = retrieve(store, question, {}, dictionary, settings, scope, token, semantic=llm_allowed)
    token.check()
    if sources:
        progress(f"Найдено источников: {len(sources)}")
    if llm_allowed and (sources or mode == "mixed"):
        progress("Формирую ответ")
    selection = answer(settings, question, sources, token) if sources and llm_allowed else {}
    rows = (selection.get("items") or sources)[:3]
    parts = []
    if rows:
        parts.append("**По памяти совещаний**\n\n" + "\n".join(
            "- " + row["text"] + (" · " + row["due"] if row["due"] and row["due"] not in row["text"] else "")
            for row in rows))
    else:
        parts.append("В выбранной библиотеке нет подтверждённых сведений по этому вопросу.")
    if mode == "mixed" and llm_allowed:
        token.check()
        try:
            general = _generate(settings, [
                {"role":"system","content":"Дай короткий общий ответ, максимум три предложения. "
                 "Тебе недоступны записи совещаний. Не выдумывай факты о встречах, участниках или договорённостях. "
                 "Если вопрос требует знаний о конкретной встрече, скажи об этом."},
                {"role":"user","content":question}], token, None, token_budget=768)
        except RuntimeError:
            general = "Общий ответ модели недоступен."
        parts.append("**Общие знания модели**\n\n" + general)
    token.check()
    return {"text":"\n\n".join(parts), "sources":rows,
            "status":"ready" if rows else "unavailable", "degraded":degraded}
