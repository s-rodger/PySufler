"""Qt boundary for opt-in tools. Workers emit values, never touch widgets."""
import copy
import json
import threading
import time
import uuid
from datetime import datetime, timezone
from hashlib import sha256

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QInputDialog, QLineEdit

from .agent import validate_arguments
from .agent_answers import AgentAnswerService
from .integrations import IntegrationService
from .mcp_connections import ConnectionStore
from .mcp_client import validate_url
from .profiles import _atomic_json
from .streaming import CancellationToken


class AgentBridge(QObject):
    result = Signal(int, str, object)

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.store = ConnectionStore(host.profiles.path.parent / "mcp_connections.json").load()
        self.service = IntegrationService(self.store)
        self.path = host.profiles.path.parent / "agent_settings.json"
        self.audit_root = self.path.parent / "action-journal"
        self.preferences = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        if not isinstance(self.preferences, dict) or any(type(v) is not bool for v in self.preferences.values()):
            raise OSError("Не удалось прочитать настройки Agent; исходный файл сохранён")
        self.epoch, self.token = 0, None
        self.events, self.sources, self.contexts = [], [], []
        self.pending = None
        self._confirmation = None
        self.result.connect(self._receive)

    def identity(self):
        return (self.host.profiles.active_id or self.host.settings["active_profile_id"],
                self.host.settings.get("connection_scope", "personal"))

    def cancel(self):
        self.epoch += 1
        if self.token:
            self.token.cancel()
        if self._confirmation:
            self._confirmation["event"].set()
        self.pending = self._confirmation = None
        self.events, self.sources, self.contexts = [], [], []
        profile, scope = self.identity()
        for connection in self.store.snapshot(profile, scope)["connections"]:
            if connection["state"] == "checking":
                self.store.set_state(profile, scope, connection["id"], "disconnected")

    def public(self):
        profile, scope = self.identity()
        events = copy.deepcopy(self.events)
        if self.pending:
            events.append({**copy.deepcopy(self.pending), "state": "confirmation_required",
                           "message": "Свойства инструмента заявлены сервером и не гарантированы. Проверьте вызов и аргументы."})
        return {**self.store.snapshot(profile, scope), "agentEnabled": self.preferences.get(profile, False),
                "events": events, "sources": copy.deepcopy(self.sources),
                "confirmation": copy.deepcopy(self.pending), "journal": self._journal()}

    def _audit_path(self):
        from hashlib import sha256
        profile, scope = self.identity()
        return self.audit_root / (sha256((scope + ":" + profile).encode()).hexdigest() + ".json")

    def _journal(self):
        try:
            rows = json.loads(self._audit_path().read_text(encoding="utf-8"))
            return rows[-50:] if isinstance(rows, list) else []
        except (OSError, ValueError):
            return []

    def prepare(self):
        contexts = copy.deepcopy(self.contexts)
        self.cancel()
        profile, _ = self.identity()
        settings = self.host.session.settings
        settings.update(_agent_enabled=self.preferences.get(profile, False), _agent_epoch=self.epoch,
                        _agent_tools_verified=self.host.profiles.record(profile).get("checks", {}).get("tools") == "PASS",
                        _agent_context=contexts)

    def notify(self, settings, token, kind, payload):
        if not token.event.is_set():
            self.result.emit(settings["_agent_epoch"], kind, payload)

    def confirm(self, settings, tool, args, token):
        snapshot = copy.deepcopy(args)
        digest = sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        targets = {k: v for k,v in snapshot.items() if k.casefold() in
                   {"key", "issue", "issuekey", "issue_key", "id", "project", "project_id", "path", "resource", "url"}
                   and isinstance(v,(str,int))}
        request = {"requestId": uuid.uuid4().hex, "tool": tool["name"],
                   "connection": tool.get("connection", "MCP"), "arguments": snapshot,
                   "target": targets, "digest": digest, "deadline": time.monotonic() + 90,
                   "description": tool.get("description", "")[:400],
                   "readOnly": tool.get("readOnly", False),
                   "event": threading.Event(), "approved": False}
        self.result.emit(settings["_agent_epoch"], "confirm", request)
        while not request["event"].wait(.05):
            token.check()
            if time.monotonic() >= request["deadline"]:
                self.result.emit(settings["_agent_epoch"], "expired", request["requestId"])
                return False
        token.check()
        return request["approved"] and time.monotonic() < request["deadline"]

    def _receive(self, epoch, kind, payload):
        if epoch != self.epoch or self.host._closed:
            if kind == "confirm": payload["event"].set()
            return
        profile, scope = self.identity()
        if kind == "confirm":
            self._confirmation = payload
            self.pending = copy.deepcopy({k: v for k, v in payload.items() if k not in ("event", "approved", "deadline")})
        elif kind == "expired":
            if self.pending and self.pending["requestId"] == payload:
                self.pending = self._confirmation = None
        elif kind == "catalog":
            identifier, tools, error = payload
            self.store.set_state(profile, scope, identifier, "blocked" if error and self._is_hub(identifier) else "error" if error else "ready")
            if error:
                self.host._error("Agent Hub не допускает клиента pysufler: проверьте версию и отдельное назначение клиента" if self._is_hub(identifier)
                                 else "MCP недоступен. Проверьте endpoint, ключ и транспорт")
            else:
                self.store.set_tools(profile, scope, identifier, tools)
                self.store.persist()
        elif kind == "manual":
            tool, result = payload
            self.store.set_state(profile, scope, tool["connection_id"], "ready")
            text = json.dumps(result, ensure_ascii=False)
            if len(text) > 32000:
                self.host._error("Результат слишком большой; сузьте параметры поиска")
            elif result.get("isError"):
                self.host._error("Инструмент сообщил об ошибке")
            else:
                self.contexts = (self.contexts + [{"tool": tool["name"], "text": text}])[-4:]
                self.events.append({"kind": "result", "tool": tool["name"], "result": result, "message": "Контекст добавлен для следующего ответа"})
        elif kind == "source":
            self.sources.append(payload)
        elif kind == "action":
            path = self._audit_path()
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                row = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "tool": payload["tool"], "state": payload["state"]}
                _atomic_json(path, (self._journal() + [row])[-50:])
            except OSError:
                self.host._error("Не удалось сохранить событие в журнал действий.")
        else:
            self.events.append({"kind": kind, **payload})
            self.events = self.events[-20:]
            if payload.get("message"):
                self.host.state["ai"] = {"state": "processing", "message": payload["message"], "seconds": None}
        self.host._emit()

    def _is_hub(self, identifier):
        return next(c for c in self.store.snapshot(*self.identity())["connections"] if c["id"] == identifier)["kind"] == "hub"

    def dispatch(self, action, data):
        if not action.startswith(("mcp:", "agent:")):
            return False
        profile, scope = self.identity()
        if action == "agent:confirm":
            request = self._confirmation
            if (not request or set(data) != {"requestId","digest","approved"}
                    or data["requestId"] != request["requestId"] or data["digest"] != request["digest"]
                    or time.monotonic() >= request["deadline"] or type(data["approved"]) is not bool):
                raise RuntimeError("Запрос подтверждения устарел")
            request["approved"] = data["approved"]
            self.pending = self._confirmation = None
            request["event"].set()
            return True
        if self.host.session.is_generating:
            raise RuntimeError("Остановите генерацию перед изменением инструментов")
        if action == "agent:toggle":
            if type(data.get("enabled")) is not bool: raise ValueError()
            self.preferences[profile] = data["enabled"]
            _atomic_json(self.path, self.preferences)
            self.cancel()
        elif action == "mcp:save":
            if data.get("scope", scope) != scope: raise RuntimeError("Подключение должно принадлежать активной области")
            if data.get("kind") in ("http", "hub") and data.get("url"):
                try:
                    validate_url(data["url"])
                except ValueError:
                    raise RuntimeError("Укажите HTTPS URL без credentials/query; HTTP разрешён только на localhost") from None
            draft = self.store.fork()
            fields = {k: data[k] for k in ("name", "kind", "url", "command", "args", "workspace", "enabled") if k in data}
            identifier = data.get("id")
            if not identifier:
                enabled = fields.pop("enabled", False)
                identifier = draft.create(profile, scope, **fields)
                draft.update(profile, scope, identifier, {"enabled": enabled})
            else:
                draft.update(profile, scope, identifier, fields)
            draft.persist(); self.store = draft; self.service.store = draft; self.cancel()
        elif action == "mcp:delete":
            draft = self.store.fork(); draft.delete(profile, scope, data["id"])
            draft.persist(); self.store = draft; self.service.store = draft; self.cancel()
        elif action == "mcp:auto-read":
            draft = self.store.fork()
            draft.set_auto_read(profile, scope, data["id"], data["tool"], data["enabled"])
            draft.persist()
            self.store = self.service.store = draft
            self.cancel()
        elif action == "mcp:select-tools":
            draft = self.store.fork()
            connection = next(c for c in draft.snapshot(profile, scope)["connections"] if c["id"] == data["id"])
            requested = data["tools"]
            if not isinstance(requested, list) or not all(isinstance(t, dict) and isinstance(t.get("name"), str) and type(t.get("enabled")) is bool for t in requested):
                raise ValueError()
            if not {t["name"] for t in requested}.issubset({t["name"] for t in connection["tools"]}): raise ValueError()
            enabled = {t["name"] for t in requested if t["enabled"]}
            for tool in connection["tools"]:
                draft.set_tool_enabled(profile, scope, data["id"], tool["name"], tool["name"] in enabled)
            draft.persist(); self.store = draft; self.service.store = draft; self.cancel()
        elif action == "mcp:key":
            dialog = QInputDialog(self.host.parent()); dialog.setWindowTitle("Ключ MCP")
            dialog.setLabelText("Ключ защищается DPAPI и не передаётся в React. Пустое значение удаляет ключ.")
            dialog.setTextEchoMode(QLineEdit.EchoMode.Password)
            if dialog.exec():
                key = dialog.textValue().strip(); dialog.setTextValue("")
                self.store.update(profile, scope, data["id"], {}, api_key=key); self.store.persist(); self.cancel()
            dialog.deleteLater()
        elif action in ("mcp:check", "mcp:workspaces", "agent:search"):
            self.cancel(); epoch = self.epoch; token = self.token = CancellationToken()
            identifier = data.get("connectionId") if action == "agent:search" else data["id"]
            # Validate ownership synchronously before dispatching any network/process work.
            connection = self.store.runtime_connection(profile, scope, identifier)
            self.store.set_state(profile, scope, identifier, "checking")
            def work():
                if action != "agent:search":
                    try:
                        tools = self.service.discover(profile, scope, identifier, token, persist=False)
                        error = False
                    except BaseException:
                        tools, error = [], True
                    if not token.event.is_set(): self.result.emit(epoch, "catalog", (identifier, tools, error))
                else:
                    try:
                        tool = next(t for t in connection["tools"] if t["name"] == data["tool"] and t["enabled"] and t["readOnly"])
                        tool = {**tool, "connection_id": identifier, "profile_id": profile, "scope": scope}
                        validate_arguments(tool["inputSchema"], data["arguments"])
                        result = self.service.call(tool, data["arguments"], token)
                        if not token.event.is_set(): self.result.emit(epoch, "manual", (tool, result))
                    except BaseException:
                        if not token.event.is_set(): self.result.emit(epoch, "catalog", (identifier, [], True))
            threading.Thread(target=work, daemon=True).start()
        else:
            raise ValueError("unknown integration action")
        return True
