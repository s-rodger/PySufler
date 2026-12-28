"""Bounded MCP clients. No I/O until an explicit operation, no logging.

Use one client on one asyncio loop; operations on it are serialized. Cancellation
accepts PySufler's CancellationToken (only its event is read), or task.cancel().
Schema validation and authorization belong to AgentRuntime, not this transport.
Hub callers must supply the already routed MCP endpoint, never a discovery URL.

SECURITY: stdio executables must be trusted: they run with the user's filesystem
permissions. command/args/workspace are public UI settings and OS process metadata;
never put secrets in them. Only HTTP(S) supports a native API key. The child gets
a minimal OS environment, not the parent's API tokens. Common credential flags
are rejected, but arbitrary positional secrets cannot be detected automatically.
"""

import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .app_info import VERSION


PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
STDIO_TRUST_WARNING = (
    "Локальная MCP-программа работает с правами пользователя. Запускайте только доверенный "
    "исполняемый файл. Аргументы публичны: не передавайте в них ключи, пароли и токены."
)


class MCPError(Exception):
    """Sanitized transport/protocol error; never contains server text or arguments."""


class MCPTimeout(MCPError):
    pass


class MCPHubBlocked(MCPError):
    """The Hub has not registered the pysufler client; surface state=blocked."""


class MCPCancelled(asyncio.CancelledError):
    pass


class MCPRemoteError(MCPError):
    def __init__(self, code):
        self.code = code if type(code) is int else None
        super().__init__(f"MCP request rejected ({self.code})")


class _SessionExpired(MCPError):
    pass


def validate_url(url):
    """Credentials belong only in the native API key field, never in URLs."""
    try:
        parts = urlsplit(url)
        valid = (parts.scheme in ("http", "https") and parts.hostname
                 and parts.username is None and parts.password is None
                 and not parts.query and not parts.fragment and parts.port != 0
                 and not any(ord(c) <= 32 or ord(c) == 127 for c in url)
                 and "?" not in url and "#" not in url)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise ValueError("MCP URL must be HTTP(S), without credentials, query or fragment")
    if parts.scheme == "http" and parts.hostname.lower() not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Для удалённого MCP используйте HTTPS; HTTP разрешён только на localhost")
    return url


def validate_public_args(args):
    if not isinstance(args, list) or not all(isinstance(a, str) and "\0" not in a for a in args):
        raise ValueError("MCP args must be a list of strings")
    for arg in args:
        flag, separator, value = arg.partition("=")
        normalized = flag.lower().replace("_", "-")
        sensitive = ("token", "password", "secret", "api-key", "apikey", "credential", "credentials", "authorization")
        if ((normalized.startswith("-") and any(normalized.lstrip("-") == name
                or normalized.endswith("-" + name) for name in sensitive))
                or (separator and any(word in flag.upper() for word in ("TOKEN", "PASSWORD", "SECRET", "API_KEY")))
                or arg.lower().startswith(("authorization:", "bearer ", "x-api-key:", "api-key:"))):
            raise ValueError("MCP args are public; credential arguments are forbidden")
        candidate = value if separator else arg
        if candidate.startswith(("http://", "https://")):
            validate_url(candidate)


def validate_stdio(command, args, workspace):
    if (not isinstance(command, str) or not Path(command).is_absolute()
            or not Path(command).is_file() or "\0" in command
            or Path(command).suffix.lower() in (".bat", ".cmd", ".ps1", ".sh")):
        raise ValueError("MCP command must be an absolute executable file")
    if (not isinstance(workspace, str) or not Path(workspace).is_absolute()
            or not Path(workspace).is_dir() or "\0" in workspace):
        raise ValueError("MCP workspace must be an explicit absolute directory")
    validate_public_args(args)


def _encode(message, limit):
    try:
        data = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise MCPError("Invalid MCP JSON") from None
    if len(data) > limit:
        raise MCPError("MCP request exceeds limit")
    return data


def _decode(data):
    try:
        def invalid(_):
            raise ValueError()
        message = json.loads(data.decode("utf-8"), parse_constant=invalid)
    except (ValueError, UnicodeError, RecursionError):
        raise MCPError("Invalid MCP JSON") from None
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise MCPError("Invalid MCP envelope")
    return message


class HTTPTransport:
    def __init__(self, url, api_key="", *, max_response_bytes=4 * 1024 * 1024,
                 max_request_bytes=1024 * 1024, hub=False, client=None):
        self.url = validate_url(url)
        if not isinstance(api_key, str) or any(not 0x21 <= ord(c) <= 0x7e for c in api_key):
            raise ValueError("Invalid MCP key")
        self._key = api_key
        self._hub = hub
        self.max_response_bytes = max_response_bytes
        self.max_request_bytes = max_request_bytes
        self.session_id = None
        self.protocol_version = None
        self._client = client
        self._owns_client = client is None

    def reset(self):
        self.session_id = self.protocol_version = None

    def _headers(self):
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
                   "Accept-Encoding": "identity"}
        if self._key:
            headers["Authorization"] = "Bearer " + self._key
        if self.session_id:
            headers["MCP-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        return headers

    async def exchange(self, message, *, reply=False):
        if self._client is None:
            # Do not inherit proxy credentials or netrc, and never redirect keys.
            self._client = httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=None)
        data = _encode(message, self.max_request_bytes)
        async with self._client.stream("POST", self.url, headers=self._headers(), content=data) as response:
            if response.status_code == 404 and self.session_id:
                self.reset()
                raise _SessionExpired("MCP session expired")
            if response.status_code == 404 and self._hub:
                raise MCPHubBlocked("Hub blocked: /mcp/pysufler is not registered (HTTP 404)")
            if response.status_code >= 300:
                raise MCPError(f"MCP HTTP status {response.status_code}")
            if message.get("method") == "initialize":
                session = response.headers.get("MCP-Session-Id")
                if session is not None and (not session or len(session) > 4096
                        or any(not 0x21 <= ord(c) <= 0x7e for c in session)):
                    raise MCPError("Invalid MCP session header")
                self.session_id = session
            if "id" not in message or reply:
                if response.status_code != 202:
                    raise MCPError("MCP notification was not accepted")
                return None
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise MCPError("Compressed MCP responses are not supported")
            if content_type == "application/json":
                body = bytearray()
                async for chunk in response.aiter_raw():
                    if len(body) + len(chunk) > self.max_response_bytes:
                        raise MCPError("MCP response exceeds limit")
                    body.extend(chunk)
                value = _decode(bytes(body))
                if value.get("id") != message["id"] or "method" in value:
                    raise MCPError("MCP response ID mismatch")
                return value
            if content_type != "text/event-stream":
                raise MCPError("Unsupported MCP content type")
            return await self._sse(response, message["id"])

    async def _sse(self, response, request_id):
        # Bound the entire stream, including comments and unrelated notifications.
        total, pending, data, first_line = 0, bytearray(), [], True
        async for chunk in response.aiter_raw():
            total += len(chunk)
            if total > self.max_response_bytes:
                raise MCPError("MCP response exceeds limit")
            pending.extend(chunk)
            while True:
                # SSE supports CRLF, LF and CR, including split CRLF chunks.
                positions = [p for p in (pending.find(b"\n"), pending.find(b"\r")) if p >= 0]
                if not positions:
                    break
                end = min(positions)
                if pending[end] == 13 and end + 1 == len(pending):
                    break
                line = bytes(pending[:end])
                if first_line:
                    line = line.removeprefix(b"\xef\xbb\xbf")
                    first_line = False
                width = 2 if pending[end:end + 2] == b"\r\n" else 1
                del pending[:end + width]
                if not line:
                    if data:
                        value = _decode(b"\n".join(data))
                        data.clear()
                        if "method" in value:
                            await self._server_message(value)
                        elif value.get("id") == request_id:
                            return value
                elif line.startswith(b"data:"):
                    field = line[5:]
                    if field.startswith(b" "):
                        field = field[1:]
                    if field:  # MCP's empty priming event is not JSON.
                        data.append(field)
        if pending == b"\r" and data:
            value = _decode(b"\n".join(data))
            if "method" in value:
                await self._server_message(value)
            elif value.get("id") == request_id:
                return value
        raise MCPError("MCP SSE ended before response; outcome may be unknown")

    async def _server_message(self, message):
        if "id" in message:
            result = {"jsonrpc": "2.0", "id": message["id"]}
            if message["method"] == "ping":
                result["result"] = {}
            else:
                result["error"] = {"code": -32601, "message": "Client capability not supported"}
            await self.exchange(result, reply=True)
        # Never log or retain server notifications (including logging/message).

    async def aclose(self):
        try:
            if self._client and self.session_id:
                try:
                    async with asyncio.timeout(1):
                        async with self._client.stream("DELETE", self.url, headers=self._headers()):
                            pass
                except (TimeoutError, httpx.HTTPError):
                    pass
        finally:
            self.reset()
            if self._client:
                if self._owns_client:
                    await self._client.aclose()
                self._client = None


class StdioTransport:
    def __init__(self, command, args, workspace, *, max_response_bytes=4 * 1024 * 1024,
                 max_request_bytes=1024 * 1024):
        validate_stdio(command, args, workspace)
        self.command, self.args, self.workspace = command, list(args), workspace
        self.max_response_bytes = max_response_bytes
        self.max_request_bytes = max_request_bytes
        self.protocol_version = None
        self.process = None
        self._stderr_task = None

    @property
    def alive(self):
        return self.process is not None and self.process.returncode is None

    async def _start(self):
        if self.alive:
            return
        await self.aclose()
        allowed = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE",
                   "LANG", "LC_ALL", "LC_CTYPE"}
        env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
        env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        options = {"creationflags": 0x08000000} if os.name == "nt" else {}
        try:
            self.process = await asyncio.create_subprocess_exec(
                self.command, *self.args, cwd=self.workspace, env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, limit=self.max_response_bytes + 1, **options)
        except (OSError, ValueError):
            raise MCPError("Cannot start MCP process") from None
        self._stderr_task = asyncio.create_task(self._drain_stderr(self.process.stderr))

    async def _drain_stderr(self, stream):
        # Fixed-size reads and zero retained bytes: stderr may contain credentials.
        while await stream.read(4096):
            pass

    async def _write(self, message):
        self.process.stdin.write(_encode(message, self.max_request_bytes) + b"\n")
        await self.process.stdin.drain()

    async def exchange(self, message, *, reply=False):
        if not self.alive:
            if message.get("method") != "initialize":
                raise MCPError("MCP process exited; outcome may be unknown")
            await self._start()
        try:
            await self._write(message)
            if "id" not in message or reply:
                return None
            total = 0
            while True:
                line = await self.process.stdout.readline()
                if not line:
                    raise MCPError("MCP process exited; outcome may be unknown")
                total += len(line)
                if total > self.max_response_bytes:
                    raise MCPError("MCP response exceeds limit")
                value = _decode(line)
                if "method" in value:
                    if "id" in value:
                        reply = {"jsonrpc": "2.0", "id": value["id"]}
                        if value["method"] == "ping":
                            reply["result"] = {}
                        else:
                            reply["error"] = {"code": -32601, "message": "Client capability not supported"}
                        await self._write(reply)
                elif value.get("id") == message["id"]:
                    return value
        except (ValueError, BrokenPipeError, ConnectionError):
            raise MCPError("MCP stdio failed") from None

    async def aclose(self):
        process, self.process = self.process, None
        if process:
            async def discard_stdout():
                while await process.stdout.read(4096):
                    pass
            # Draining avoids wait() deadlocks when a noisy child fills stdout.
            drainer = asyncio.create_task(discard_stdout())
            if process.stdin:
                process.stdin.close()
            try:
                try:
                    await asyncio.wait_for(process.wait(), .25)
                except TimeoutError:
                    try:
                        process.terminate()
                    except ProcessLookupError:
                        pass
                    try:
                        await asyncio.wait_for(process.wait(), .5)
                    except TimeoutError:
                        try:
                            process.kill()
                        except ProcessLookupError:
                            pass
                        await process.wait()
            finally:
                drainer.cancel()
                await asyncio.gather(drainer, return_exceptions=True)
        if self._stderr_task:
            self._stderr_task.cancel()
            await asyncio.gather(self._stderr_task, return_exceptions=True)
            self._stderr_task = None
        self.protocol_version = None


class MCPClient:
    def __init__(self, transport, *, timeout=30, max_tools=1000, max_pages=100):
        if timeout <= 0 or max_tools <= 0 or max_pages <= 0:
            raise ValueError("MCP limits must be positive")
        self.transport = transport
        self.timeout, self.max_tools, self.max_pages = timeout, max_tools, max_pages
        self._lock = asyncio.Lock()
        self._initialized = None
        self._next_id = 0

    @classmethod
    def from_connection(cls, connection, *, timeout=30, max_response_bytes=4 * 1024 * 1024,
                        max_request_bytes=1024 * 1024, max_tools=1000, max_pages=100):
        if max_response_bytes <= 0 or max_request_bytes <= 0:
            raise ValueError("MCP limits must be positive")
        limits = dict(max_response_bytes=max_response_bytes, max_request_bytes=max_request_bytes)
        if connection["kind"] in ("http", "hub"):
            transport = HTTPTransport(connection["url"], connection.get("api_key", ""),
                                      hub=connection["kind"] == "hub", **limits)
        elif connection["kind"] == "stdio":
            if connection.get("api_key"):
                raise ValueError("Native MCP API keys are only supported over HTTP")
            transport = StdioTransport(connection["command"], connection.get("args", []),
                                       connection["workspace"], **limits)
        else:
            raise ValueError("Unknown MCP transport")
        return cls(transport, timeout=timeout, max_tools=max_tools, max_pages=max_pages)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()

    async def _cancel_request(self, identifier):
        try:
            async with asyncio.timeout(.25):
                await self.transport.exchange({"jsonrpc": "2.0", "method": "notifications/cancelled",
                                               "params": {"requestId": identifier}})
        except (MCPError, OSError, httpx.HTTPError, TimeoutError):
            pass

    async def _rpc(self, method, params):
        self._next_id += 1
        identifier = self._next_id
        try:
            response = await self.transport.exchange({"jsonrpc": "2.0", "id": identifier,
                                                      "method": method, "params": params})
        except asyncio.CancelledError:
            # Initialize cannot be cancelled by protocol notification.
            if method != "initialize":
                await self._cancel_request(identifier)
            raise
        if "error" in response and "result" in response:
            raise MCPError("Ambiguous MCP response")
        if "error" in response:
            error = response["error"]
            raise MCPRemoteError(error.get("code") if isinstance(error, dict) else None)
        if not isinstance(response.get("result"), dict):
            raise MCPError("Invalid MCP result")
        return response["result"]

    async def _initialize(self):
        if isinstance(self.transport, StdioTransport) and not self.transport.alive:
            self._initialized = None
        if self._initialized is None:
            result = await self._rpc("initialize", {"protocolVersion": PROTOCOL_VERSIONS[0],
                "capabilities": {}, "clientInfo": {"name": "PySufler", "version": VERSION}})
            if result.get("protocolVersion") not in PROTOCOL_VERSIONS or not isinstance(result.get("capabilities"), dict):
                raise MCPError("Unsupported MCP initialization")
            self.transport.protocol_version = result["protocolVersion"]
            await self.transport.exchange({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self._initialized = result
        return self._initialized

    async def _request(self, method, params):
        for attempt in range(2):
            try:
                await self._initialize()
                if "tools" not in self._initialized["capabilities"]:
                    raise MCPError("MCP server does not support tools")
                return await self._rpc(method, params)
            except _SessionExpired:
                self._initialized = None
                if method == "tools/call":
                    raise MCPError("MCP call session expired; outcome may be unknown; call was not retried") from None
                if "cursor" in params:
                    raise  # The old session's cursor must never enter a new session.
                if attempt:
                    raise MCPError("MCP session repeatedly expired") from None

    async def _run(self, operation, *, token, timeout):
        async def work():
            async with self._lock:
                try:
                    return await operation()
                except (MCPError, asyncio.CancelledError, httpx.HTTPError, OSError):
                    self._initialized = None
                    await self.transport.aclose()
                    raise

        async def watch():
            # No bind/unbind: many simultaneous clients can share a parent token.
            while not token.event.is_set():
                await asyncio.sleep(.025)

        duration = self.timeout if timeout is None else timeout
        if duration <= 0:
            raise ValueError("MCP timeout must be positive")
        if token is not None and token.event.is_set():
            raise MCPCancelled()
        task = asyncio.create_task(work())
        watcher = asyncio.create_task(watch()) if token is not None else None
        try:
            async with asyncio.timeout(duration):
                if watcher:
                    done, _ = await asyncio.wait((task, watcher), return_when=asyncio.FIRST_COMPLETED)
                    if watcher in done:
                        raise MCPCancelled()
                return await task
        except TimeoutError:
            raise MCPTimeout("MCP operation timed out; outcome may be unknown") from None
        except httpx.HTTPError:
            raise MCPError("MCP HTTP transport failed; outcome may be unknown") from None
        except OSError:
            raise MCPError("MCP transport failed") from None
        finally:
            task.cancel()
            if watcher:
                watcher.cancel()
            await asyncio.gather(task, *([watcher] if watcher else []), return_exceptions=True)

    async def initialize(self, *, token=None, timeout=None):
        return await self._run(self._initialize, token=token, timeout=timeout)

    async def list_tools(self, *, token=None, timeout=None):
        async def operation():
            tools, cursors, names, size, cursor = [], set(), set(), 0, None
            restarted = False
            for _ in range(self.max_pages):
                try:
                    result = await self._request("tools/list", {} if cursor is None else {"cursor": cursor})
                except _SessionExpired:
                    if restarted:
                        raise MCPError("MCP pagination session repeatedly expired") from None
                    restarted = True
                    tools, cursors, names, size, cursor = [], set(), set(), 0, None
                    continue
                page = result.get("tools")
                if not isinstance(page, list):
                    raise MCPError("Invalid MCP tools page")
                for tool in page:
                    if (not isinstance(tool, dict) or not isinstance(tool.get("name"), str)
                            or not tool["name"] or tool["name"] in names
                            or not isinstance(tool.get("inputSchema"), dict)):
                        raise MCPError("Invalid or duplicate MCP tool")
                    names.add(tool["name"])
                    size += len(_encode(tool, self.transport.max_response_bytes))
                    if len(tools) >= self.max_tools or size > self.transport.max_response_bytes:
                        raise MCPError("MCP tools exceed limit")
                    tools.append(tool)
                cursor = result.get("nextCursor")
                if cursor is None:
                    return tools
                if not isinstance(cursor, str) or not cursor or cursor in cursors:
                    raise MCPError("Invalid MCP pagination cursor")
                cursors.add(cursor)
            raise MCPError("MCP pagination exceeds limit")
        return await self._run(operation, token=token, timeout=timeout)

    async def call_tool(self, name, arguments, *, token=None, timeout=None):
        if not isinstance(name, str) or not name or not isinstance(arguments, dict):
            raise MCPError("Invalid MCP tool call")
        return await self._run(lambda: self._request("tools/call", {"name": name, "arguments": arguments}),
                               token=token, timeout=timeout)

    async def aclose(self):
        async with self._lock:
            self._initialized = None
            await self.transport.aclose()
