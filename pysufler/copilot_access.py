"""Transient source selection and narrowly scoped meeting permissions."""

from datetime import datetime, timezone
from hashlib import sha256
import re
import time

from . import copilot, paired_hub

PER_QUERY = {"jira_search", "confluence_search", "gitlab_projects", "search"}


def tool_id(tool):
    fields = (tool["connection_id"], tool["name"], repr(tool["inputSchema"]))
    return sha256("\0".join(fields).encode()).hexdigest()[:24]


def _scope(value):
    return value.strip() if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_./!-]{1,120}", value.strip()) else ""


def _in_scope(operation, args, scope):
    if operation in ("jira_issue", "jira_comments", "jira_links"):
        key = next((args[k] for k in ("issue_key", "key", "issue_id", "issue") if k in args), "")
        return isinstance(key, str) and (key.upper() == scope.upper()
                                        or key.upper().partition("-")[0] == scope.upper())
    if operation == "confluence_page":
        return str(args.get("page_id", args.get("id", ""))) == scope
    if operation.startswith("gitlab_") and operation != "gitlab_projects":
        return str(args.get("project_id", args.get("project", args.get("id", "")))) == scope
    return False


class LiveSources:
    def __init__(self):
        self.selected = None
        self.grants = {}
        self.checks = {}
        self.hub = []
        self.focus = ""
        self.until = 0.0
        self.revision = 0

    def revoke(self):
        self.revision += 1
        self.grants.clear()
        self.until = 0.0

    def checked(self, identifier, state, reason=""):
        self.checks[identifier] = {"state": state, "reason": reason,
                                  "checked": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    def tools(self, snapshot, settings, *, selected=True):
        profile, scope = settings["active_profile_id"], settings.get("connection_scope", "personal")
        rows = copilot.available_tools(snapshot)
        if settings.get("_hub_link") and scope == "personal":
            rows.extend(self.hub)
        if scope == "work":
            rows = [row for row in rows if row["server"].startswith("https://")]
        return [{**tool, "profile_id": profile, "scope": scope, "id": tool_id(tool)} for tool in rows
                if not selected or self.selected is None or tool_id(tool) in self.selected]

    def choose(self, tools, identifiers):
        valid = {tool["id"] for tool in tools}
        if not isinstance(identifiers, list) or len(identifiers) > 200 or any(
                not isinstance(key, str) or key not in valid for key in identifiers):
            raise RuntimeError("Выберите доступные операции текущего профиля.")
        self.selected = set(identifiers)
        self.revoke()

    def grant(self, tools, identifiers, resource):
        resource = _scope(resource)
        supported = {t["id"] for t in tools if t["operation"] not in PER_QUERY}
        if (not resource or not isinstance(identifiers, list) or not 1 <= len(identifiers) <= copilot.MAX_CALLS
                or any(not isinstance(key, str) or key not in supported for key in identifiers)):
            raise RuntimeError("Для сессии выберите до трёх точных операций и укажите ключ, проект или ID страницы.")
        self.revoke()
        self.grants.update((key, resource) for key in identifiers)
        self.until = time.monotonic() + 2 * 60 * 60

    def allows(self, tasks):
        return bool(tasks and time.monotonic() < self.until and all(
            (scope := self.grants.get(tool["id"])) and _in_scope(tool["operation"], args, scope)
            for tool, args in tasks))

    def public(self, snapshot, settings):
        all_tools = self.tools(snapshot, settings, selected=False)
        active = {t["id"] for t in self.tools(snapshot, settings)}
        rows = []
        for connection in snapshot["connections"]:
            state = self.checks.get(connection["id"], {})
            tools = [t for t in all_tools if t["connection_id"] == connection["id"]]
            reason = state.get("reason", "") or ("Нет разрешённых операций чтения" if not tools else "")
            rows.append({"name": connection.get("name", "MCP"),
                         "state": state.get("state", connection.get("state", "disconnected")) if tools else "blocked",
                         "checked": state.get("checked"), "reason": reason, "tools": tools})
        if settings.get("_hub_link"):
            state = self.checks.get("paired-hub", {})
            rows.append({"name": "AI Agent Hub", "state": state.get("state", "disconnected"),
                         "checked": state.get("checked"), "reason": state.get("reason", ""),
                         "tools": [t for t in all_tools if t["connection_id"] == "paired-hub"]})
        return [{**row, "profile": settings.get("profile_name", ""), "tools": [
            {"id": t["id"], "name": t["name"], "selected": t["id"] in active,
             "canGrant": t["operation"] not in PER_QUERY,
             "granted": t["id"] in self.grants and time.monotonic() < self.until}
            for t in row["tools"]]} for row in rows[:30]]


def hub_tools(settings, token):
    rows = []
    for item in paired_hub.read_tools(settings, token):
        if (op := copilot.hub_operation(item["name"])) and item.get("annotations", {}).get("readOnlyHint") is not False:
            rows.append({**item, "operation": op, "connection_id": "paired-hub", "connection": "AI Agent Hub",
                         "transport": "paired-hub", "server": settings["llm_url"]})
    return rows


class ReadRoute:
    def __init__(self, service, settings, access, *, confirmed):
        self.service, self.settings, self.access = service, settings, access
        self.revision, self.confirmed = access.revision, confirmed

    def call(self, tool, args, token, *, copilot=False):
        token.check()
        if self.revision != self.access.revision or not (self.confirmed or self.access.allows([(tool, args)])):
            raise PermissionError("Разрешение встречи отозвано.")
        if tool["connection_id"] == "paired-hub":
            return paired_hub.read_tools(self.settings, token, tool=tool, arguments=args)
        return self.service.call(tool, args, token, copilot=copilot)
