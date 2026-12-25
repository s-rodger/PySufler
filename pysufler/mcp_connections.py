"""Profile/scope isolated MCP settings, explicit persistence, native-only DPAPI keys.

No discovery or subprocess startup is performed here. Tool annotations are
untrusted metadata, never a permission grant. AgentRuntime owns mutation policy
and full JSON Schema validation; assert_tool_enabled enforces only the allowlist.
"""

import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import uuid

import config_manager as config
from .mcp_client import validate_public_args, validate_url


STATES = {"disconnected", "checking", "ready", "error", "blocked"}
_FIELDS = {"name", "kind", "url", "command", "args", "workspace", "enabled"}
_MAX_FILE = 8 * 1024 * 1024


def _context(profile_id, scope):
    if not isinstance(profile_id, str) or not profile_id or scope not in ("personal", "work"):
        raise ValueError("Invalid MCP profile or scope")


def _text(value, label, maximum=4096):
    if not isinstance(value, str) or len(value) > maximum or "\0" in value:
        raise ValueError("Invalid MCP " + label)
    return value


def _tool(item):
    if not isinstance(item, dict):
        raise ValueError("Invalid MCP tool")
    name = _text(item.get("name"), "tool name", 512)
    description = _text(item.get("description", ""), "tool description", 65536)
    schema = item.get("inputSchema")
    if not name or not isinstance(schema, dict):
        raise ValueError("Invalid MCP tool schema")
    annotations = item.get("annotations", {})
    if not isinstance(annotations, dict):
        raise ValueError("Invalid MCP annotations")
    return {"name": name, "description": description, "inputSchema": copy.deepcopy(schema),
            "enabled": False, "readOnly": annotations.get("readOnlyHint") is True}


def _validate_connection(item):
    _context(item["profile_id"], item["scope"])
    if not _text(item["id"], "id", 128) or not _text(item["name"], "name", 512).strip():
        raise ValueError("Invalid MCP identity")
    if item["kind"] not in ("http", "stdio", "hub") or type(item["enabled"]) is not bool:
        raise ValueError("Invalid MCP kind or enabled flag")
    for field in ("url", "command", "workspace"):
        _text(item[field], field)
    if (not isinstance(item["args"], list) or len(item["args"]) > 256
            or not all(isinstance(a, str) and len(a) <= 8192 and "\0" not in a for a in item["args"])):
        raise ValueError("Invalid MCP args")
    validate_public_args(item["args"])
    # Empty endpoint fields are permitted for an incomplete disabled UI draft.
    if item["kind"] in ("http", "hub"):
        if item["url"]:
            validate_url(item["url"])
        elif item["enabled"]:
            raise ValueError("Enabled MCP connection requires URL")
        if item["command"] or item["args"] or (item["kind"] == "http" and item["workspace"]):
            raise ValueError("Unexpected MCP process configuration")
        if item["kind"] == "hub" and item["enabled"] and not item["workspace"].strip():
            raise ValueError("Hub requires an explicit workspace label")
    else:
        if item["url"]:
            raise ValueError("Unexpected MCP URL")
        # Loading settings must still work when a local server was uninstalled.
        # Filesystem existence is checked by MCPClient before explicit execution.
        if item["command"] and not Path(item["command"]).is_absolute():
            raise ValueError("MCP command must be absolute")
        if item["workspace"] and not Path(item["workspace"]).is_absolute():
            raise ValueError("MCP workspace must be absolute")
        if item["enabled"] and (not item["command"] or not item["workspace"]):
            raise ValueError("Enabled MCP process requires command and workspace")
    if not isinstance(item["key_dpapi"], str):
        raise ValueError("Invalid MCP credential storage")
    if item["kind"] == "stdio" and item["key_dpapi"]:
        raise ValueError("Native MCP API keys are only supported over HTTP")
    tools = item["tools"]
    if not isinstance(tools, list) or len(tools) > 1000:
        raise ValueError("Invalid MCP tools")
    names = set()
    for tool in tools:
        if (not isinstance(tool, dict) or set(tool) - {"autoRead"} !=
                {"name", "description", "inputSchema", "enabled", "readOnly"}):
            raise ValueError("Invalid MCP tool fields")
        normalized = _tool(tool)
        if ("autoRead" in tool and (type(tool["autoRead"]) is not bool or
                                   (tool["autoRead"] and not (tool["enabled"] and tool["readOnly"])))):
            raise ValueError("Invalid MCP automatic read permission")
        if (normalized["name"] in names or type(tool.get("enabled")) is not bool
                or type(tool.get("readOnly")) is not bool):
            raise ValueError("Invalid MCP tool permissions")
        names.add(normalized["name"])


class ConnectionStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else config.APP_DIR / "mcp_connections.json"
        self._document = {"version": 1, "connections": []}
        self._states = {}
        self._lock = threading.RLock()

    def load(self):
        with self._lock:
            if not self.path.exists():
                return self
            try:
                with self.path.open("rb") as source:
                    raw = source.read(_MAX_FILE + 1)
                if len(raw) > _MAX_FILE:
                    raise ValueError()
                def invalid_constant(_):
                    raise ValueError()
                document = json.loads(raw.decode("utf-8"), parse_constant=invalid_constant)
                if (not isinstance(document, dict) or document.get("version") != 1
                        or not isinstance(document.get("connections"), list)
                        or set(document) != {"version", "connections"}):
                    raise ValueError()
                identifiers = set()
                expected = {"id", "profile_id", "scope", "name", "kind", "url", "command",
                            "args", "workspace", "enabled", "key_dpapi", "tools"}
                for item in document["connections"]:
                    if not isinstance(item, dict) or set(item) != expected or item["id"] in identifiers:
                        raise ValueError()
                    _validate_connection(item)
                    identifiers.add(item["id"])
            except (ValueError, KeyError, TypeError, RecursionError, UnicodeError):
                raise OSError("Cannot read MCP connections; original file preserved") from None
            self._document = document
            self._states = {}
        return self

    def persist(self):
        with self._lock:
            try:
                raw = json.dumps(self._document, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
            except (ValueError, TypeError, UnicodeError, RecursionError):
                raise ValueError("Invalid MCP configuration JSON") from None
            if len(raw) > _MAX_FILE:
                raise ValueError("MCP configuration exceeds limit")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="wb", dir=self.path.parent,
                                                 prefix=self.path.name + ".", suffix=".tmp", delete=False) as target:
                    temporary = Path(target.name)
                    target.write(raw)
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(temporary, self.path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)

    def fork(self):
        with self._lock:
            draft = ConnectionStore(self.path)
            draft._document = copy.deepcopy(self._document)
            draft._states = self._states.copy()
            return draft

    def _record(self, profile_id, scope, connection_id):
        _context(profile_id, scope)
        for item in self._document["connections"]:
            if item["id"] == connection_id and item["profile_id"] == profile_id and item["scope"] == scope:
                return item
        # Do not distinguish a foreign profile's connection from a missing one.
        raise ValueError("MCP connection not found")

    def _public(self, item):
        return {key: copy.deepcopy(item[key]) for key in (
            "id", "name", "kind", "url", "command", "args", "workspace", "enabled", "scope", "tools"
        )} | {"hasKey": bool(item["key_dpapi"]), "state": self._states.get(item["id"], "disconnected")}

    def snapshot(self, profile_id, scope):
        _context(profile_id, scope)
        with self._lock:
            return {"connections": [self._public(item) for item in self._document["connections"]
                                    if item["profile_id"] == profile_id and item["scope"] == scope]}

    def create(self, profile_id, scope, name, kind="http", *, url="", command="", args=None,
               workspace="", api_key=None):
        _context(profile_id, scope)
        item = {"id": uuid.uuid4().hex, "profile_id": profile_id, "scope": scope,
                "name": name, "kind": kind, "url": url, "command": command,
                "args": copy.deepcopy(args) if args is not None else [], "workspace": workspace,
                "enabled": False, "key_dpapi": "", "tools": []}
        _validate_connection(item)
        if api_key is not None:
            if kind == "stdio" and api_key:
                raise ValueError("Native MCP API keys are only supported over HTTP")
            item["key_dpapi"] = self._protect(api_key)
        with self._lock:
            self._document["connections"].append(item)
        return item["id"]

    @staticmethod
    def _protect(key):
        if not isinstance(key, str) or len(key) > 16384 or any(not 0x21 <= ord(c) <= 0x7e for c in key):
            raise ValueError("Invalid MCP API key")
        try:
            return config._dpapi_protect(key) if key else ""
        except (OSError, ValueError):
            raise OSError("Cannot protect MCP key with Windows DPAPI") from None

    def update(self, profile_id, scope, connection_id, changes, *, api_key=None):
        if not isinstance(changes, dict) or set(changes) - _FIELDS:
            raise ValueError("Unsupported MCP connection fields")
        if "enabled" in changes and type(changes["enabled"]) is not bool:
            raise ValueError("MCP enabled flag must be boolean")
        with self._lock:
            original = self._record(profile_id, scope, connection_id)
            item = copy.deepcopy(original)
            item.update(copy.deepcopy(changes))
            changed_endpoint = any(item[key] != original[key] for key in (
                "kind", "url", "command", "args", "workspace")) or (api_key is not None)
            if changed_endpoint:
                item["enabled"], item["tools"] = False, []
                if api_key is None:
                    item["key_dpapi"] = ""
            _validate_connection(item)
            if api_key is not None:
                if item["kind"] == "stdio" and api_key:
                    raise ValueError("Native MCP API keys are only supported over HTTP")
                item["key_dpapi"] = self._protect(api_key)
            if changed_endpoint:
                # Grants and credentials must not silently follow a changed server.
                self._states.pop(connection_id, None)
            original.clear()
            original.update(item)

    def delete(self, profile_id, scope, connection_id):
        with self._lock:
            self._record(profile_id, scope, connection_id)
            self._document["connections"] = [item for item in self._document["connections"]
                                               if item["id"] != connection_id]
            self._states.pop(connection_id, None)

    def set_tools(self, profile_id, scope, connection_id, tools):
        if not isinstance(tools, list) or len(tools) > 1000:
            raise ValueError("Invalid MCP tools")
        normalized = [_tool(tool) for tool in tools]
        if len({tool["name"] for tool in normalized}) != len(normalized):
            raise ValueError("Duplicate MCP tools")
        # Reject non-JSON schemas here, but do not attempt partial schema validation.
        try:
            encoded = json.dumps(normalized, ensure_ascii=False, allow_nan=False)
        except (ValueError, TypeError, RecursionError, UnicodeError):
            raise ValueError("Invalid MCP tool JSON") from None
        if len(encoded.encode("utf-8")) > 4 * 1024 * 1024:
            raise ValueError("MCP tools exceed limit")
        with self._lock:
            item = self._record(profile_id, scope, connection_id)
            previous = {tool["name"]: tool for tool in item["tools"]}
            for tool in normalized:
                old = previous.get(tool["name"])
                # Preserve grants only for identical definitions, never by name alone.
                if old and all(old[key] == tool[key] for key in ("description", "inputSchema", "readOnly")):
                    tool["enabled"] = old["enabled"]
                    if old.get("autoRead") and tool["enabled"] and tool["readOnly"]:
                        tool["autoRead"] = True
            item["tools"] = normalized

    def set_tool_enabled(self, profile_id, scope, connection_id, tool_name, enabled):
        if type(enabled) is not bool:
            raise ValueError("MCP enabled flag must be boolean")
        with self._lock:
            item = self._record(profile_id, scope, connection_id)
            for tool in item["tools"]:
                if tool["name"] == tool_name:
                    tool["enabled"] = enabled
                    if not enabled:
                        tool.pop("autoRead", None)
                    return
            raise ValueError("MCP tool not found")

    def set_auto_read(self, profile_id, scope, connection_id, tool_name, enabled):
        if type(enabled) is not bool:
            raise ValueError("MCP automatic read flag must be boolean")
        with self._lock:
            item = self._record(profile_id, scope, connection_id)
            for tool in item["tools"]:
                if tool["name"] == tool_name and tool["enabled"] and tool["readOnly"]:
                    if enabled:
                        tool["autoRead"] = True
                    else:
                        tool.pop("autoRead", None)
                    return
        raise ValueError("Automatic search requires an enabled read-only tool")

    def set_state(self, profile_id, scope, connection_id, state):
        if state not in STATES:
            raise ValueError("Invalid MCP state")
        with self._lock:
            self._record(profile_id, scope, connection_id)
            self._states[connection_id] = state

    def runtime_connection(self, profile_id, scope, connection_id):
        with self._lock:
            item = self._record(profile_id, scope, connection_id)
            result = self._public(item)
            result.pop("hasKey")
            encrypted = item["key_dpapi"]
            try:
                if encrypted and os.name != "nt":
                    raise OSError()
                key = config._dpapi_unprotect(encrypted) if encrypted else ""
                if encrypted and not key:
                    raise OSError()
            except (OSError, ValueError, UnicodeError):
                raise OSError("MCP key unavailable to this Windows user") from None
            result["api_key"] = key
            result["allowlist"] = [tool["name"] for tool in item["tools"] if tool["enabled"]]
            if item["kind"] == "hub" and item["url"]:
                result["url"] = item["url"].rstrip("/") + "/mcp/pysufler"
            return result

    def assert_tool_enabled(self, profile_id, scope, connection_id, tool_name):
        with self._lock:
            item = self._record(profile_id, scope, connection_id)
            if item["enabled"] and any(tool["name"] == tool_name and tool["enabled"] for tool in item["tools"]):
                return
        raise PermissionError("MCP connection or tool is disabled")
