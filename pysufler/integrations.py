"""MCP operations owned by one AI profile/scope, not by the renderer."""
import asyncio
import copy

from .mcp_client import MCPClient
from .agent import validate_arguments
from .providers import uses_hub


class IntegrationService:
    def __init__(self, store):
        self.store = store

    def discover(self, profile, scope, identifier, token, *, persist=True, copilot=False):
        store = self.store
        connection = store.runtime_connection(profile, scope, identifier)
        if copilot and (not connection["enabled"] or connection["kind"] not in ("http", "hub")
                        or scope == "work" and not connection["url"].startswith("https://")):
            raise PermissionError("Подключение не разрешено для диагностики Copilot")
        limits = {"timeout": 5, "max_response_bytes": 768 * 1024, "max_pages": 8} if copilot else {}
        async def run():
            async with MCPClient.from_connection(connection, **limits) as client:
                return await client.list_tools(token=token)
        tools = asyncio.run(run())
        token.check()
        if self.store is not store:
            raise RuntimeError("Конфигурация MCP изменилась во время проверки")
        if persist:
            store.set_tools(profile, scope, identifier, tools)
            store.set_state(profile, scope, identifier, "ready")
            store.persist()
        return tools

    def catalog(self, settings, token):
        profile, scope = settings["active_profile_id"], settings.get("connection_scope", "personal")
        # This is the per-answer snapshot, never the persisted profile.
        settings.pop("_hub_tools_unavailable", None)
        result = []
        for connection in self.store.snapshot(profile, scope)["connections"]:
            token.check()
            if not connection["enabled"] or not any(t["enabled"] for t in connection["tools"]):
                continue
            # Every explicit answer gets fresh definitions. A changed schema loses
            # its grant; a restarted server gets a new initialize. No call replay.
            try:
                self.discover(profile, scope, connection["id"], token)
            except Exception:
                token.check()
                self.store.set_state(profile, scope, connection["id"], "error")
                if connection["kind"] == "hub" and not uses_hub(settings):
                    # The optional tool connection cannot disable the explicitly
                    # selected direct LLM. Never substitute a different endpoint.
                    settings["_hub_tools_unavailable"] = True
                    continue
                raise RuntimeError("MCP недоступен. Проверьте подключение; автоматический переход к другому серверу запрещён") from None
            connection = next(c for c in self.store.snapshot(profile, scope)["connections"] if c["id"] == connection["id"])
            for tool in connection["tools"]:
                if tool["enabled"]:
                    result.append({**copy.deepcopy(tool), "connection_id": connection["id"],
                                   "connection": connection["name"], "profile_id": profile, "scope": scope,
                                   "trustedRead": bool(settings.get("_meeting_automatic") and tool.get("autoRead"))})
        return result

    def call(self, tool, arguments, token, *, copilot=False):
        profile, scope, identifier = tool["profile_id"], tool["scope"], tool["connection_id"]
        self.store.assert_tool_enabled(profile, scope, identifier, tool["name"])
        connection = self.store.runtime_connection(profile, scope, identifier)
        if copilot:
            from .copilot import available_tools

            def recheck():
                current = available_tools(self.store.snapshot(profile, scope))
                if not any(t["connection_id"] == identifier and
                           all(t[key] == tool[key] for key in ("name", "inputSchema", "description", "server", "transport"))
                           for t in current):
                    raise PermissionError("Разрешение на чтение изменилось")
                if scope == "work" and not connection["url"].startswith("https://"):
                    raise PermissionError("Для рабочего поиска требуется защищённое подключение")

            recheck()
        limits = {"timeout": 8, "max_response_bytes": 768 * 1024, "max_request_bytes": 16 * 1024} if copilot else {}
        async def run():
            async with MCPClient.from_connection(connection, **limits) as client:
                # Revalidate against live schema immediately before the call.
                definitions = await client.list_tools(token=token)
                live = next((t for t in definitions if t["name"] == tool["name"]), None)
                if live is None or live.get("inputSchema") != tool["inputSchema"] or live.get("description", "") != tool.get("description", ""):
                    raise RuntimeError("Определение инструмента изменилось; обновите каталог и разрешения")
                if (live.get("annotations", {}).get("readOnlyHint") is True) != tool.get("readOnly", False):
                    raise RuntimeError("Свойства инструмента изменились; требуется повторное разрешение")
                validate_arguments(live["inputSchema"], arguments)
                self.store.assert_tool_enabled(profile, scope, identifier, tool["name"])
                if copilot:
                    recheck()
                return await client.call_tool(tool["name"], arguments, token=token)
        return asyncio.run(run())
