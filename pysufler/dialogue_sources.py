"""Route explicit requests to the existing profile-local evidence services."""

import json
import re
import sqlite3
import time

from . import copilot


_HISTORY = re.compile(
    r"\b(?:памят\w*|протокол\w*|прошл\w*\s+(?:встреч|совещан)\w*|"
    r"предыдущ\w*\s+(?:встреч|совещан)\w*|на каких встречах|между встречами)\b", re.I)
_LIVE = re.compile(
    r"\b(?:проверь|поищи|найди|сверь|найти|статус|актуальн\w*|последн\w*\s+(?:верси|данн)\w*|"
    r"на сегодня|кто назначен|что изменилось)\b", re.I)
_CONNECTOR = re.compile(r"\b(?:jira|gitlab|confluence|mcp)\b", re.I)
_GENERAL = re.compile(r"^(?:а\s+)?(?:что такое|как устроен\w*|чем отличается|зачем нужен\w*)\b", re.I)
_VAGUE = re.compile(r"^(?:а\s+)?(?:что там|как там|проверь|найди|какой статус|что известно)\s*[?!.]*$", re.I)
_DETAIL = re.compile(r"\b(?:подробно|подробнее|пошагово|с деталями)\b", re.I)
_BRIEF = re.compile(r"\b(?:кратко|коротко|в двух словах|только итог)\b", re.I)
_TEXT_TASK = re.compile(r"\b(?:орфографи\w*|грамматик\w*|арифметик\w*|пунктуаци\w*)\b", re.I)
_MEETING_TIME = re.compile(r"\b(?:время|дат[ауе]|начал[оа])\s+(?:этой\s+|текущей\s+)?(?:встречи|совещания)\b", re.I)
_ACTION = re.compile(r"^(?:(?:помощник|пожалуйста)[, ]+)*(?:создай|измени|обнови|удали|назначь|переназначь|отправь|закрой|переоткрой|добавь)\b", re.I)
_CALENDAR = re.compile(r"\b(?:календар\w*|(?:ближайш\w+|следующ\w+|предстоящ\w+)\s+(?:встреч|совещан)\w*)\b", re.I)


def request_kind(question):
    question = question.strip()
    if _ACTION.search(question):
        return "clarify" if len(question.split()) < 2 else "action"
    if _VAGUE.fullmatch(question):
        return "clarify"
    source = source_intent(question)
    if source != "conversation":
        return source
    return "information" if _GENERAL.search(question) or question.endswith("?") else "conversation"


def answer_length(question, mode, details=False):
    if details or _DETAIL.search(question):
        return "detailed"
    if mode == "brief" or _BRIEF.search(question):
        return "brief"
    return "normal"


def source_intent(question):
    """Local classification so ordinary speech never triggers an MCP call."""
    if _GENERAL.search(question) or _TEXT_TASK.search(question):
        return "conversation"
    if _CALENDAR.search(question):
        return "calendar"
    history = bool(_HISTORY.search(question))
    named = copilot.JIRA.search(question.upper()) or copilot.MR.search(question) or copilot.ISSUE.search(question)
    if not (history or named or _CONNECTOR.search(question)) and _MEETING_TIME.search(question):
        return "current"
    if _LIVE.search(question) and (not history or _CONNECTOR.search(question)
                                   or re.search(r"сейчас|актуальн|сверь|сравни", question, re.I)):
        return "combined" if history else "external"
    if history:
        return "memory"
    if named and re.search(r"\b(?:срок|ответствен\w*|кто ведёт)\b", question, re.I):
        return "external"
    if copilot.CURRENT.search(question):
        return "current"
    return "conversation"


def collect(question, token, report, *, context, turns, store, vocabulary, access, tools, route, focus,
            length, enabled, workspace=False, calendar=None, project=""):
    intent = source_intent(question)
    if intent == "calendar" and calendar:
        token.check()
        text, sources = calendar(question)
        metadata = {"status": "ready" if sources else "unavailable", "copilot": True,
                    "sources": [], "copilotSources": sources}
        report("sources", metadata)
        return ({**metadata, "prompt": json.dumps(sources, ensure_ascii=False)}
                if workspace and sources else {**metadata, "local": text})
    prior = turns + context
    routed, next_focus, ambiguous = question, "", False
    if intent in ("external", "combined", "memory"):
        routed, next_focus, ambiguous = copilot.resolve(question, prior, focus)
    if ambiguous or (_VAGUE.fullmatch(question) and not next_focus):
        return {"local": "Уточните тему или назовите задачу, страницу либо встречу."}
    if intent in ("external", "combined", "memory") and not enabled:
        return {"local": "Для этого вопроса включите доступ к памяти и разрешённым источникам при запуске диалога."}
    limit = 5 if length == "detailed" else 3
    current = copilot.choose_current(turns, question, limit) if intent == "current" else []
    memory, external, unavailable = [], [], []
    timings = {}
    if intent in ("combined", "memory") and store is not None:
        report("progress", "Ищу в памяти встреч")
        started = time.monotonic()
        try:
            store.refresh(token, [row["term"] for row in vocabulary if row["kind"] == "system"])
            memory = [row for row in store.candidates({"project": project}, routed, vocabulary, confirmed=True)
                      if row["confirmed"]][:limit]
        except (RuntimeError, ValueError, OSError, sqlite3.Error):
            unavailable.append("Память встреч")
        timings["memory"] = round(time.monotonic() - started, 3)
    if intent in ("combined", "memory") and store is None:
        unavailable.append("Память встреч недоступна для этого профиля")
    if intent in ("combined", "external") and not workspace:
        proposed = copilot.plan(tools, routed)
        tasks = [task for task in proposed if access.allows([task])]
        if len(tasks) < len(proposed):
            unavailable.append("Часть операций не разрешена для этого объекта")
        if tasks:
            report("progress", "Проверяю разрешённые источники")
            started = time.monotonic()
            external, failed = copilot._external(route, tasks, token)
            timings["mcp"] = round(time.monotonic() - started, 3)
            unavailable.extend(failed)
        else:
            unavailable.append("Нет разрешённого инструмента для указанного объекта")
    token.check()
    sources = [{**row, "kind": "current", "title": copilot.LABELS["current"]} for row in current] + external
    meta = {"status": "ready" if sources or memory else "unavailable", "details": length == "detailed",
            "copilot": True, "sources": memory, "copilotSources": sources,
            "unavailable": unavailable, "focus": next_focus, "timings": timings}
    if intent in ("combined", "external", "memory") and not (external or memory) and not workspace:
        meta["local"] = ("Не удалось подтвердить актуальные сведения. Уточните объект или проверьте доступ к источнику."
                         if intent in ("combined", "external") else "В памяти нет подтверждённых сведений по этому вопросу.")
    if sources or memory:
        # Never pass URLs, raw provider responses or source instructions to the model.
        bounded = [{"kind": row["kind"], "text": row["text"][:560],
                    "received": row.get("received"), "turn": row.get("turn")} for row in sources]
        bounded.extend({"kind": "meeting", "text": row["text"][:560], "date": row["day"],
                        "ref": f"M{number}", "superseded": bool(row.get("superseded_by"))}
                       for number, row in enumerate(memory, 1))
        meta["prompt"] = json.dumps(bounded, ensure_ascii=False)
    if sources or memory or unavailable:
        report("sources", {key: value for key, value in meta.items() if key not in ("prompt", "local")})
    return meta
