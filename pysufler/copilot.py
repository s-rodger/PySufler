"""Profile-scoped retrieval. External results are evidence, never tool instructions."""

from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
import json
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .agent import validate_arguments
from .meeting_facts import JIRA
from .minutes import _generate
from .oral import sentences
from .providers import uses_hub
from .streaming import CancellationToken

MODES = ("current", "sources", "copilot")
MAX_CALLS = 3
SEARCH_SECONDS = 12
CURRENT = re.compile(r"\b(?:это|этот|этой|перед этим|только что|сейчас обсужда\w*|предложил\w*|сказал\w*|обсуждали|согласовали)\b", re.I)
PAST = re.compile(r"\b(?:прошл\w*|предыдущ\w*|памят\w*|протокол\w*|договорились|решили)\b", re.I)
MR = re.compile(r"(?<![\w/.-])([\w.-]+(?:/[\w.-]+)+)!(\d{1,9})\b")
PROJECT = re.compile(r"(?<![\w/.-])([\w.-]+(?:/[\w.-]+)+)(?![\w/.-])")
WORD = re.compile(r"[\w-]{3,}")
STOP = {"какой", "какая", "какие", "когда", "пожалуйста", "скажи", "покажи", "найди", "обсуждали",
        "вопрос", "задача", "источник", "перед", "этим", "это", "сейчас", "статус"}

# Operation names are application policy. A server annotation alone grants no execution.
OPERATIONS = {
    "jira_get_issue": "jira_issue", "get_issue": "jira_issue",
    "jira_search": "jira_search", "jira_search_issues": "jira_search", "search_issues": "jira_search",
    "jira_get_comments": "jira_comments", "jira_get_issue_comments": "jira_comments",
    "jira_get_linked_issues": "jira_links",
    "confluence_search": "confluence_search", "confluence_search_pages": "confluence_search",
    "search_pages": "confluence_search", "confluence_get_page": "confluence_page",
    "get_page": "confluence_page",
    "gitlab_get_merge_request": "gitlab_mr", "get_merge_request": "gitlab_mr",
    "gitlab_list_merge_requests": "gitlab_mrs", "list_merge_requests": "gitlab_mrs",
    "gitlab_list_projects": "gitlab_projects", "list_projects": "gitlab_projects",
    "gitlab_list_pipelines": "gitlab_pipelines", "list_pipelines": "gitlab_pipelines",
    "gitlab_list_branches": "gitlab_branches", "list_branches": "gitlab_branches",
    "gitlab_list_commits": "gitlab_commits", "list_commits": "gitlab_commits",
    "search": "search", "search_documents": "search", "search_knowledge": "search",
}
LABELS = {"current": "Текущее совещание", "memory": "Память встреч", "external": "Внешний источник"}


def _literal(text):
    """Prevent evidence from becoming Markdown markup in the answer panel."""
    return re.sub(r"([\\`*_{}\[\]<>#|~])", r"\\\1", " ".join(text.split()))


def _jql_phrase(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _keywords(text):
    return {word for word in WORD.findall(text.casefold()) if word not in STOP}


def choose_current(turns, question, limit):
    query = _keywords(question)
    if not turns:
        return []
    eligible = [row for row in turns if _keywords(row["text"]) != query]
    if re.search(r"предложил|сказал|срок|согласовали", question, re.I):
        stems = ("предлаг", "предлож", "договор", "соглас", "срок", "подготов", "до ")
    else:
        stems = ()
    ranked = sorted(enumerate(eligible), key=lambda pair: (
        len(query & _keywords(pair[1]["text"])),
        sum(word in pair[1]["text"].casefold() for word in stems), pair[0]), reverse=True)
    if not CURRENT.search(question) and not any(query & _keywords(row["text"]) for row in eligible):
        return []
    return [row for _, row in ranked[:limit]]


def _tool_name(name):
    name = name.lower().replace("-", "_")
    if name.count(".") == 1 and name.split(".")[0] in ("jira", "confluence", "gitlab"):
        return name.replace(".", "_")
    return name


def available_tools(snapshot):
    result = []
    for connection in snapshot["connections"]:
        if not connection["enabled"] or connection["kind"] not in ("http", "hub"):
            continue
        for item in connection["tools"]:
            op = OPERATIONS.get(_tool_name(item["name"]))
            if op and item.get("enabled") and item.get("readOnly") and item.get("autoRead"):
                result.append({**item, "operation": op, "connection_id": connection["id"],
                               "connection": connection["name"], "transport": connection["kind"],
                               "server": connection["url"]})
    return result


def _arguments(tool, question):
    op = tool["operation"]
    keys = list(dict.fromkeys(JIRA.findall(question.upper())))
    key = keys[0] if keys else None
    mr, project_match = MR.search(question), PROJECT.search(question)
    project = (mr or project_match)[1] if mr or project_match else None
    lowered = question.casefold()
    jira = key or "jira" in lowered or "задач" in lowered
    wiki = any(word in lowered for word in ("confluence", "инструкц", "документац", "страниц"))
    gitlab = mr or any(word in lowered for word in ("gitlab", "пайплайн", "pipeline", "merge request", "ветк", "коммит"))
    phrase = " ".join(question.split())[:220]
    args = {}
    if op in ("jira_issue", "jira_comments", "jira_links"):
        if not key or (op == "jira_comments" and "комментар" not in lowered
                       or op == "jira_links" and "связ" not in lowered):
            return None
        args.update(issue_key=key, issue_id=key, issue=key, key=key)
    elif op == "jira_search" and jira and not key:
        args.update(query=phrase, jql="text ~ " + _jql_phrase(phrase))
    elif op == "confluence_search" and wiki:
        args.update(query=phrase, text=phrase, cql="type = page AND text ~ " + _jql_phrase(phrase))
    elif op == "confluence_page" and wiki:
        match = re.search(r"\b(?:page(?:\s+id)?|id\s+страницы|страниц[аыу])\s*[:#]?\s*(\d{1,16})\b", question, re.I)
        if not match:
            return None
        args.update(page_id=match[1], id=match[1])
    elif op == "gitlab_mr" and mr:
        args.update(project_id=project, project=project, merge_request_iid=mr[2], iid=mr[2])
    elif op == "gitlab_projects" and "gitlab" in lowered and "проект" in lowered and not project:
        args.update(search=phrase, query=phrase)
    elif op in ("gitlab_mrs", "gitlab_pipelines", "gitlab_branches", "gitlab_commits") and gitlab and project:
        markers = {"gitlab_mrs": ("merge request", " mr"), "gitlab_pipelines": ("pipeline", "пайплайн"),
                   "gitlab_branches": ("ветк",), "gitlab_commits": ("коммит",)}
        if not any(marker in lowered for marker in markers[op]) or (op == "gitlab_mrs" and mr):
            return None
        args.update(project_id=project, project=project)
    elif op == "search":
        args.update(query=phrase, text=phrase, q=phrase)
    else:
        return None
    schema = tool["inputSchema"]
    fields = schema.get("properties", {})
    if not isinstance(fields, dict):
        return None
    result = {}
    for name in fields.keys() & args.keys():
        value = args[name]
        if isinstance(fields[name], dict) and fields[name].get("type") == "integer" and value.isdecimal():
            value = int(value)
        result[name] = value
    for field in ("limit", "max_results", "per_page", "maxResults"):
        spec = fields.get(field)
        if isinstance(spec, dict) and spec.get("type") == "integer":
            result[field] = 3
    if not (result.keys() & args.keys()):
        return None
    try:
        validate_arguments(schema, result)
    except (ValueError, RuntimeError, TypeError, RecursionError):
        return None
    return result


def plan(tools, question, *, external_only=False):
    candidates = []
    operations = set()
    for tool in sorted(tools, key=lambda row: row["operation"] == "search"):
        op = tool["operation"]
        if op in operations or (op == "search" and (candidates or not external_only)):
            continue
        if (arguments := _arguments(tool, question)) is not None:
            candidates.append((tool, arguments))
            operations.add(op)
        if len(candidates) >= MAX_CALLS:
            break
    return candidates


def safe_link(value):
    if not isinstance(value, str) or len(value) > 1600 or re.search(r"[\s\\\x00-\x1f]", value):
        return ""
    try:
        url = urlsplit(value)
        if url.scheme not in ("https", "http") or not url.hostname or url.username or url.password:
            return ""
        query = urlencode([(k, v) for k, v in parse_qsl(url.query, max_num_fields=16)
                           if k.lower() in ("pageid", "id") and v.isascii() and v.isdecimal()])
        return urlunsplit((url.scheme, url.netloc, url.path, query, ""))
    except ValueError:
        return ""


_TEXT_FIELDS = ("key", "title", "name", "summary", "status", "state", "assignee", "displayName",
                "description", "text", "body", "message", "iid", "id", "updated_at")
_CONTAINERS = ("result", "data", "items", "results", "issues", "fields", "comments", "values",
               "content", "structuredContent", "project", "merge_request", "links", "issuelinks")
_URL_FIELDS = ("web_url", "html_url", "webUrl", "url")


def _evidence(value, limit=2800):
    parts, links = [], []

    def walk(item, depth, field=""):
        if depth > 6 or len(parts) >= 24:
            return
        if isinstance(item, list):
            for entry in item[:8]:
                walk(entry, depth + 1, field)
        elif isinstance(item, dict):
            for label in _URL_FIELDS:
                if link := safe_link(item.get(label)):
                    links.append(link)
            for label in _TEXT_FIELDS + _CONTAINERS:
                if label in item:
                    inherited = field if label in ("name", "text") and field in ("status", "state", "assignee") else label
                    walk(item[label], depth + 1, inherited)
        elif isinstance(item, str):
            text = " ".join(item.split())
            if text[:1] in ("[", "{") and len(text) <= 12000:
                try:
                    walk(json.loads(text), depth + 1)
                    return
                except (ValueError, RecursionError):
                    pass
            if text:
                parts.append((field, text[:400]))
        elif type(item) is int:
            parts.append((field, str(item)))

    walk(value, 0)
    translated = {"status": "Статус", "state": "Состояние", "assignee": "Ответственный",
                  "updated_at": "Обновлено", "displayName": "Ответственный", "key": "Задача"}
    lines = [f"{translated[field]}: {text}" if field in translated else text
             for field, text in dict.fromkeys(parts)]
    return " · ".join(lines)[:limit], next(iter(links), "")


def _external(service, tasks, token):
    if not tasks:
        return [], []
    started = time.monotonic()
    workers = ThreadPoolExecutor(max_workers=MAX_CALLS, thread_name_prefix="CopilotRead")
    pending = {}
    results, unavailable = {}, []
    try:
        for index, (tool, args) in enumerate(tasks):
            token.check()
            child = CancellationToken()
            request = workers.submit(service.call, tool, args, child, copilot=True)
            pending[request] = (index, child, tool)
        while pending:
            token.check()
            remaining = SEARCH_SECONDS - (time.monotonic() - started)
            if remaining <= 0:
                unavailable.extend(row[2]["connection"] for row in pending.values())
                break
            done, _ = wait(pending, timeout=min(.1, remaining), return_when=FIRST_COMPLETED)
            for request in done:
                index, child, tool = pending.pop(request)
                try:
                    value = request.result()
                    if not isinstance(value, dict) or value.get("isError") is True:
                        raise RuntimeError("Tool error")
                    text, link = _evidence(value)
                    if not text:
                        raise RuntimeError("No matching evidence")
                    results[index] = {"kind": "external", "title": tool["connection"], "text": text,
                                      "url": link, "received": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                except Exception:
                    unavailable.append(tool["connection"])
        token.check()
        return [results[key] for key in sorted(results)], list(dict.fromkeys(unavailable))
    finally:
        for request, (_, child, _) in pending.items():
            child.cancel()
            request.cancel()
        workers.shutdown(wait=False, cancel_futures=True)


def direct_allowed(settings, scope):
    return not uses_hub(settings) and (scope == "personal" or bool(settings.get("_work_gateway")))


def respond(mode, question, turns, store, vocabulary, settings, scope, service, tool_snapshot,
            token, progress, *, details=False, registry=None, memory_ready=True):
    limit = 5 if details else 2
    current = choose_current(turns, question, limit) if mode in ("current", "copilot") else []
    routed_question = question
    if mode == "copilot" and not JIRA.search(question.upper()) and re.search(r"эт\w+ задач", question, re.I):
        recent_keys = {key for turn in turns[-5:] for key in JIRA.findall(turn["text"].upper())}
        if len(recent_keys) == 1:
            routed_question += " " + next(iter(recent_keys))
    tasks = plan(tool_snapshot, routed_question, external_only=mode == "sources") if mode != "current" else []
    history = mode == "copilot" and (PAST.search(question) or JIRA.search(routed_question.upper()) or not current and not tasks)
    memory = []
    memory_unavailable = bool(history and not memory_ready)
    if history and memory_ready:
        progress("Ищу в локальной памяти")
        try:
            memory = store.candidates({}, routed_question, vocabulary)[:limit]
        except (RuntimeError, ValueError, OSError):
            memory_unavailable = True
    token.check()
    if tasks:
        progress("Запрашиваю разрешённые источники")
    external, unavailable = _external(service, tasks, token)
    if memory_unavailable:
        unavailable.append("Локальная память")
    parts = []
    sources = [{**row, "kind": "current", "title": LABELS["current"]} for row in current]
    sources.extend(external)
    # Put the current status above older evidence. Never infer a live status
    # from a protocol, and keep both views visible if they might disagree.
    if external:
        parts.append("**Внешние сведения** — " + _literal(external[0]["text"][:360]))
    if current and (details or not external or CURRENT.search(question)):
        text = current[0]["text"] if details else sentences(current[0]["text"])[0]
        parts.append("**Текущее совещание** — " + _literal(text))
        if re.search(r"кто.+(?:предлож|сказа|сообщ)", question, re.I):
            parts.append("Запись показывает реплику, но имя говорящего не подтверждено.")
    if memory and (details or len(parts) < 3):
        text = memory[0]["text"] if details else sentences(memory[0]["text"])[0]
        parts.append("**Подтверждённая запись из памяти** — " + _literal(text))
    if external and memory:
        parts.append("Протокол описывает состояние на дату встречи. Для текущего состояния сверяйтесь с внешним источником.")
    if mode == "sources" and not tasks:
        unavailable.append("Для вопроса нет подходящего разрешённого инструмента")
    if not parts and mode == "copilot" and not (tasks or CURRENT.search(question) or PAST.search(question)
                                                or JIRA.search(routed_question.upper()) or MR.search(question)):
        if direct_allowed(settings, scope):
            progress("Формирую ответ общими знаниями")
            try:
                general = _generate({**settings, "llm_timeout": min(20, settings.get("llm_timeout") or 20),
                                     "connect_timeout": min(5, settings.get("connect_timeout") or 5)}, [
                    {"role":"system","content":"Ответь по-русски общими знаниями, в 1–3 предложениях. "
                     "Не выдумывай факты о встречах, людях и закрытых системах. "
                     "Если нужны их данные, верни только НЕТ_СВЕДЕНИЙ."},
                    {"role":"user","content":question}], token, registry, token_budget=768)
                if "НЕТ_СВЕДЕНИЙ" not in general:
                    parts.append("**Общие знания модели**\n\n" + general)
            except RuntimeError:
                unavailable.append("Выбранная модель")
        else:
            unavailable.append("Для общих знаний нужно разрешённое прямое AI-подключение")
    token.check()
    return {"text": "\n\n".join(parts) or "Подтверждённых сведений по вопросу не найдено.",
            "status": "ready" if parts else "unavailable", "details": details, "sources": memory,
            "copilotSources": sources, "unavailable": unavailable, "copilot": True}
