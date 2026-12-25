"""MCP regression with real loopback HTTP/SSE and local executable fixtures."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import config_manager as config
from pysufler.app_info import VERSION
from pysufler.mcp_client import (
    MCPClient, MCPError, MCPTimeout, MCPCancelled, MCPRemoteError, MCPHubBlocked, validate_url,
)
from pysufler.mcp_connections import ConnectionStore
from pysufler.streaming import CancellationToken


def tool(name="echo", read_only=True):
    return {"name": name, "description": "Synthetic tool",
            "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
            "annotations": {"readOnlyHint": read_only}}


class HTTPFixture:
    def __init__(self):
        self.messages = []
        self.session = "synthetic-session-1"
        self.initializations = 0
        self.calls = 0
        self.expired_page = False
        self.deleted = []
        self.started = threading.Event()
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def handle(self):
                try:
                    super().handle()
                except ConnectionError:
                    pass  # Expected peer aborts in timeout/cancellation tests.

            def send(self, status, value=None, content_type="application/json", session=None):
                data = b"" if value is None else json.dumps(value, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                if session:
                    self.send_header("MCP-Session-Id", session)
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionError):
                    pass

            def do_DELETE(self):
                fixture.deleted.append(dict(self.headers))
                self.send(405)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                if not raw:  # A cancellation may close a connection before its body.
                    return
                value = json.loads(raw)
                fixture.messages.append((self.path, value, dict(self.headers)))
                method = value.get("method")
                if self.path == "/mcp/pysufler":
                    self.send(404, {"error": "synthetic-secret"})
                    return
                if method == "initialize":
                    fixture.initializations += 1
                    result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                              "serverInfo": {"name": "fixture", "version": "1"}}
                    if self.path == "/badversion":
                        result["protocolVersion"] = "1900-01-01"
                    self.send(200, {"jsonrpc": "2.0", "id": value["id"], "result": result},
                              session=fixture.session)
                    return
                if self.headers.get("MCP-Session-Id") != fixture.session:
                    self.send(404)
                    return
                if "id" not in value or method is None:
                    self.send(202)
                    return
                if method == "tools/list":
                    if self.path == "/loop":
                        result = {"tools": [], "nextCursor": "same"}
                    else:
                        cursor = value.get("params", {}).get("cursor")
                        if self.path == "/expirepage" and cursor and not fixture.expired_page:
                            fixture.expired_page = True
                            fixture.session = "synthetic-restarted-mid-page"
                            self.send(404)
                            return
                        result = {"tools": [tool("second" if cursor else "echo")]}
                        if not cursor:
                            result["nextCursor"] = "page2"
                else:
                    fixture.calls += 1
                    if self.path == "/call404":
                        self.send(404)
                        return
                    if self.path == "/drop":
                        self.close_connection = True
                        self.connection.shutdown(2)
                        self.connection.close()
                        return
                    if self.path == "/slow":
                        fixture.started.set()
                        time.sleep(.8)
                    result = {"content": [{"type": "text", "text": value["params"]["arguments"].get("text", "ok")}],
                              "isError": False}
                response = {"jsonrpc": "2.0", "id": value["id"], "result": result}
                if self.path == "/oversize":
                    response["padding"] = "a" * 12000
                if self.path == "/wrongid":
                    response["id"] += 100
                if self.path == "/remoteerror":
                    response = {"jsonrpc": "2.0", "id": value["id"],
                                "error": {"code": -32001, "message": "synthetic-secret", "data": "private"}}
                if self.path in ("/sse", "/sseoversize"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    chunks = [b": keepalive\r\n\r\nid: prime\r\ndata:\r\n\r\n",
                              b'data: {"jsonrpc":"2.0","method":"notifications/message","params":{"text":"private"}}\r\n\r\n',
                              b'data: {"jsonrpc":"2.0","id":"server-ping","method":"ping"}\r\n\r\n']
                    if self.path == "/sseoversize":
                        chunks.append(b":" + b"a" * 12000 + b"\n\n")
                    chunks.append(b"event: message\r\ndata: " + json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\r\n\r\n")
                    try:
                        # Deliberately split UTF-8 and CRLF boundaries.
                        for chunk in chunks:
                            for start in range(0, len(chunk), 7):
                                self.wfile.write(chunk[start:start + 7])
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionError):
                        pass
                    self.close_connection = True
                else:
                    self.send(200, response)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=.02), daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(1)


STDIO_FIXTURE = r'''
import json, os, sys, time
mode = sys.argv[1]
sys.stderr.write("synthetic-secret\n" * 12000)
sys.stderr.flush()
for line in sys.stdin.buffer:
    message = json.loads(line.decode("utf-8"))
    method = message.get("method")
    if "id" not in message or method is None:
        continue
    if method == "initialize":
        result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "fixture", "version": "1"}}
    elif method == "tools/list":
        if mode == "oversize":
            sys.stdout.write("x" * 12000 + "\n")
            sys.stdout.flush()
            continue
        result = {"tools": [{"name": "echo", "description": "Синтетический", "inputSchema": {"type": "object"}}]}
    else:
        if mode == "slow":
            time.sleep(20)
        if mode == "exit":
            sys.exit(0)
        result = {"content": [{"type": "text", "text": message["params"]["arguments"]["text"]}], "cwd": os.getcwd(), "leaked": any(k in os.environ for k in ("OPENAI_API_KEY", "SYNTHETIC_MCP_API_TOKEN", "HTTP_PROXY"))}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}, ensure_ascii=False) + "\n")
    sys.stdout.flush()
'''


class HTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = HTTPFixture()

    async def asyncTearDown(self):
        await asyncio.to_thread(self.fixture.close)

    def client(self, path="/json", **limits):
        return MCPClient.from_connection({"kind": "http", "url": self.fixture.url + path,
                                          "api_key": "synthetic-key"}, **limits)

    async def test_real_json_handshake_pagination_headers_call_delete(self):
        async with self.client() as client:
            self.assertEqual(self.fixture.messages, [])
            tools = await client.list_tools()
            self.assertEqual([t["name"] for t in tools], ["echo", "second"])
            result = await client.call_tool("echo", {"text": "Привет"})
            self.assertEqual(result["content"][0]["text"], "Привет")
        requests = self.fixture.messages
        self.assertEqual(requests[0][1]["params"]["clientInfo"]["version"], VERSION)
        self.assertEqual(requests[0][1]["method"], "initialize")
        self.assertNotIn("MCP-Session-Id", requests[0][2])
        self.assertEqual(requests[1][1]["method"], "notifications/initialized")
        for _, _, headers in requests[1:]:
            self.assertEqual(headers["MCP-Session-Id"], self.fixture.session)
            self.assertEqual(headers["MCP-Protocol-Version"], "2025-06-18")
            self.assertEqual(headers["Authorization"], "Bearer synthetic-key")
            self.assertIn("text/event-stream", headers["Accept"])
        self.assertEqual(self.fixture.deleted[0]["MCP-Session-Id"], self.fixture.session)

    async def test_real_sse_notifications_ping_and_utf8(self):
        async with self.client("/sse") as client:
            self.assertEqual(len(await client.list_tools()), 2)
            result = await client.call_tool("echo", {"text": "Снег ❄"})
            self.assertEqual(result["content"][0]["text"], "Снег ❄")
        self.assertTrue(any(message.get("id") == "server-ping" and message.get("result") == {}
                            for _, message, _ in self.fixture.messages))

    async def test_expired_session_discovery_reconnects(self):
        async with self.client() as client:
            await client.list_tools()
            self.fixture.session = "synthetic-restarted"
            self.assertEqual(len(await client.list_tools()), 2)
            self.assertEqual(self.fixture.initializations, 2)

    async def test_call_never_replayed_after_404(self):
        async with self.client("/call404") as client:
            with self.assertRaisesRegex(MCPError, "not retried"):
                await client.call_tool("echo", {})
            self.assertEqual(self.fixture.calls, 1)
            self.assertEqual(self.fixture.initializations, 1)

    async def test_restart_mid_pagination_discards_old_cursor_and_pages(self):
        async with self.client("/expirepage") as client:
            self.assertEqual([t["name"] for t in await client.list_tools()], ["echo", "second"])
            self.assertEqual(self.fixture.initializations, 2)
        methods = [m["method"] for _, m, _ in self.fixture.messages if "method" in m]
        self.assertEqual(methods.count("tools/list"), 4)

    async def test_call_network_loss_not_replayed(self):
        async with self.client("/drop") as client:
            with self.assertRaisesRegex(MCPError, "outcome may be unknown"):
                await client.call_tool("echo", {})
            self.assertEqual(self.fixture.calls, 1)

    async def test_http_timeout_and_cancellation_notification(self):
        async with self.client("/slow") as client:
            await client.initialize()
            with self.assertRaises(MCPTimeout):
                await client.call_tool("echo", {}, timeout=.12)
        cancelled = [m for _, m, _ in self.fixture.messages if m.get("method") == "notifications/cancelled"]
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0]["params"]["requestId"], 2)

    async def test_shared_token_does_not_bind_or_overwrite_parent_task(self):
        token = CancellationToken()
        async with self.client("/slow") as first, self.client("/slow") as second:
            await asyncio.gather(first.initialize(), second.initialize())
            tasks = [asyncio.create_task(c.call_tool("echo", {}, token=token)) for c in (first, second)]
            await asyncio.sleep(.15)
            self.assertIsNone(token._task)
            token.cancel()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            self.assertTrue(all(isinstance(result, asyncio.CancelledError) for result in results))
            self.assertIsNone(token._task)
            self.assertEqual(self.fixture.calls, 2)

    async def test_queued_timeout_does_not_abort_active_request(self):
        async with self.client("/slow") as client:
            await client.initialize()
            active = asyncio.create_task(client.call_tool("echo", {"text": "active"}))
            await asyncio.sleep(.08)
            with self.assertRaises(MCPTimeout):
                await client.call_tool("echo", {}, timeout=.05)
            self.assertEqual((await active)["content"][0]["text"], "active")
            self.assertEqual(self.fixture.calls, 1)

    async def test_bounds_protocol_and_sanitized_errors(self):
        for path in ("/oversize", "/sseoversize", "/wrongid", "/loop", "/badversion"):
            with self.subTest(path=path):
                async with self.client(path, max_response_bytes=2048) as client:
                    with self.assertRaises(MCPError):
                        await client.list_tools()
        async with self.client("/remoteerror") as client:
            with self.assertRaises(MCPRemoteError) as raised:
                await client.list_tools()
            self.assertEqual(raised.exception.code, -32001)
            self.assertNotIn("synthetic-secret", str(raised.exception))

    async def test_hub_explicit_blocked(self):
        async with MCPClient.from_connection({"kind": "hub", "url": self.fixture.url + "/mcp/pysufler"}) as client:
            with self.assertRaisesRegex(MCPHubBlocked, "not registered"):
                await client.list_tools()
        self.assertEqual(len(self.fixture.messages), 1)

    async def test_request_bound_and_precancelled_no_io(self):
        token = CancellationToken()
        token.cancel()
        async with self.client(max_request_bytes=400) as client:
            with self.assertRaises(MCPCancelled):
                await client.list_tools(token=token)
            self.assertFalse(self.fixture.messages)
            with self.assertRaisesRegex(MCPError, "request exceeds"):
                await client.call_tool("echo", {"text": "x" * 1000})
            self.assertEqual(self.fixture.calls, 0)


class StdioTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.script = self.root / "synthetic_mcp.py"
        self.script.write_text(STDIO_FIXTURE, encoding="utf-8")

    async def asyncTearDown(self):
        self.temporary.cleanup()

    def client(self, mode="normal", **limits):
        return MCPClient.from_connection({"kind": "stdio", "command": sys.executable,
                                          "args": ["-u", str(self.script), mode], "workspace": str(self.root)}, **limits)

    async def test_real_process_lazy_utf8_cwd_and_stderr_discard(self):
        async with self.client() as client:
            self.assertIsNone(client.transport.process)
            tools = await client.list_tools()
            self.assertEqual(tools[0]["description"], "Синтетический")
            process = client.transport.process
            result = await client.call_tool("echo", {"text": "Привет ; $(not-a-shell)"})
            self.assertEqual(result["content"][0]["text"], "Привет ; $(not-a-shell)")
            self.assertEqual(Path(result["cwd"]), self.root)
            self.assertFalse(hasattr(client.transport, "stderr"))
        self.assertIsNotNone(process.returncode)

    async def test_child_environment_does_not_inherit_api_tokens(self):
        with patch.dict(os.environ, OPENAI_API_KEY="synthetic-secret", SYNTHETIC_MCP_API_TOKEN="synthetic-secret",
                        HTTP_PROXY="http://synthetic-user:synthetic-secret@localhost:9"):
            async with self.client() as client:
                result = await client.call_tool("echo", {"text": "safe"})
                self.assertFalse(result["leaked"])

    async def test_stdio_timeout_terminates_then_can_restart(self):
        async with self.client("slow") as client:
            await client.list_tools()
            process = client.transport.process
            with self.assertRaises(MCPTimeout):
                await client.call_tool("echo", {"text": "secret"}, timeout=.1)
            self.assertIsNotNone(process.returncode)
            self.assertIsNone(client.transport.process)
            self.assertEqual(len(await client.list_tools()), 1)

    async def test_stdio_cancel_terminates(self):
        token = CancellationToken()
        async with self.client("slow") as client:
            await client.list_tools()
            process = client.transport.process
            task = asyncio.create_task(client.call_tool("echo", {"text": "secret"}, token=token))
            await asyncio.sleep(.08)
            token.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertIsNotNone(process.returncode)

    async def test_stdio_exit_is_not_replayed_and_next_operation_restarts(self):
        async with self.client("exit") as client:
            with self.assertRaises(MCPError):
                await client.call_tool("echo", {"text": "x"})
            self.assertEqual(len(await client.list_tools()), 1)

    async def test_stdio_oversize_is_bounded_and_process_reaped(self):
        async with self.client("oversize", max_response_bytes=2048) as client:
            with self.assertRaises(MCPError):
                await client.list_tools()
            self.assertIsNone(client.transport.process)

    async def test_stdio_requires_explicit_executable_and_cwd(self):
        for command, args, workspace in (("python", [], str(self.root)), (sys.executable, [], ""),
                                         (sys.executable, "unsafe", str(self.root))):
            with self.assertRaises(ValueError):
                MCPClient.from_connection({"kind": "stdio", "command": command, "args": args,
                                           "workspace": workspace})


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.paths = patch.object(config, "APP_DIR", self.root)
        self.paths.start()
        self.store = ConnectionStore().load()
        self.cid = self.store.create("profile-a", "personal", "Synthetic", url="http://127.0.0.1:99/mcp")

    def tearDown(self):
        self.paths.stop()
        self.temporary.cleanup()

    def test_isolation_defaults_explicit_grants_and_no_annotation_authority(self):
        item = self.store.snapshot("profile-a", "personal")["connections"][0]
        self.assertFalse(item["enabled"])
        self.assertEqual(self.store.runtime_connection("profile-a", "personal", self.cid)["allowlist"], [])
        self.store.set_tools("profile-a", "personal", self.cid, [tool()])
        self.assertFalse(self.store.snapshot("profile-a", "personal")["connections"][0]["tools"][0]["enabled"])
        self.assertEqual(self.store.snapshot("profile-a", "work"), {"connections": []})
        self.assertEqual(self.store.snapshot("profile-b", "personal"), {"connections": []})
        for operation in (self.store.runtime_connection, self.store.delete):
            with self.assertRaises(ValueError):
                operation("profile-b", "personal", self.cid)
        with self.assertRaises(PermissionError):
            self.store.assert_tool_enabled("profile-a", "personal", self.cid, "echo")
        self.store.set_tool_enabled("profile-a", "personal", self.cid, "echo", True)
        with self.assertRaises(PermissionError):
            self.store.assert_tool_enabled("profile-a", "personal", self.cid, "echo")
        self.store.update("profile-a", "personal", self.cid, {"enabled": True})
        self.store.assert_tool_enabled("profile-a", "personal", self.cid, "echo")

    def test_fork_persist_reload_public_copies_and_endpoint_revokes(self):
        self.store.set_tools("profile-a", "personal", self.cid, [tool()])
        self.store.set_tool_enabled("profile-a", "personal", self.cid, "echo", True)
        self.store.update("profile-a", "personal", self.cid, {"enabled": True})
        self.store.set_state("profile-a", "personal", self.cid, "ready")
        self.store.persist()
        original = self.store.path.read_bytes()
        draft = self.store.fork()
        draft.update("profile-a", "personal", self.cid, {"url": "http://127.0.0.1:100/mcp"})
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertTrue(self.store.snapshot("profile-a", "personal")["connections"][0]["enabled"])
        record = draft.snapshot("profile-a", "personal")["connections"][0]
        self.assertFalse(record["enabled"])
        self.assertEqual(record["tools"], [])
        record["name"] = "mutated"
        self.assertEqual(draft.snapshot("profile-a", "personal")["connections"][0]["name"], "Synthetic")
        restored = ConnectionStore().load()
        self.assertEqual(restored.snapshot("profile-a", "personal")["connections"][0]["state"], "disconnected")
        restored.assert_tool_enabled("profile-a", "personal", self.cid, "echo")
        draft.persist()
        self.assertEqual(ConnectionStore().load().runtime_connection("profile-a", "personal", self.cid)["allowlist"], [])

    @unittest.skipUnless(os.name == "nt", "Real Windows DPAPI required")
    def test_real_dpapi_private_per_connection_failure_atomic_and_key_removal(self):
        self.store.update("profile-a", "personal", self.cid, {}, api_key="synthetic-secret-one")
        other = self.store.create("profile-b", "work", "Other", url="http://localhost:3", api_key="synthetic-secret-two")
        self.store.persist()
        self.assertNotIn("synthetic-secret", self.store.path.read_text(encoding="utf-8"))
        public = json.dumps(self.store.snapshot("profile-a", "personal"))
        self.assertNotIn("dpapi", public)
        self.assertNotIn("api_key", public)
        self.assertTrue(self.store.snapshot("profile-a", "personal")["connections"][0]["hasKey"])
        restored = ConnectionStore().load()
        self.assertEqual(restored.runtime_connection("profile-a", "personal", self.cid)["api_key"], "synthetic-secret-one")
        self.assertEqual(restored.runtime_connection("profile-b", "work", other)["api_key"], "synthetic-secret-two")
        before = restored.snapshot("profile-a", "personal")
        with patch.object(config, "_dpapi_protect", side_effect=OSError("synthetic-secret")):
            with self.assertRaises(OSError):
                restored.update("profile-a", "personal", self.cid, {"name": "bad"}, api_key="replacement")
        self.assertEqual(restored.snapshot("profile-a", "personal"), before)
        restored.update("profile-a", "personal", self.cid, {}, api_key="")
        restored.persist()
        self.assertFalse(restored.snapshot("profile-a", "personal")["connections"][0]["hasKey"])
        self.assertEqual(restored.runtime_connection("profile-a", "personal", self.cid)["api_key"], "")

    def test_repeated_discovery_preserves_identical_grant_only(self):
        self.store.set_tools("profile-a", "personal", self.cid, [tool()])
        self.store.set_tool_enabled("profile-a", "personal", self.cid, "echo", True)
        self.store.set_tools("profile-a", "personal", self.cid, [tool(), tool("new")])
        self.assertEqual(self.store.runtime_connection("profile-a", "personal", self.cid)["allowlist"], ["echo"])
        changed = tool()
        changed["inputSchema"]["required"] = ["text"]
        self.store.set_tools("profile-a", "personal", self.cid, [changed])
        self.assertEqual(self.store.runtime_connection("profile-a", "personal", self.cid)["allowlist"], [])

    def test_corrupt_file_preserved_and_atomic_write_failure(self):
        self.store.persist()
        before = self.store.path.read_bytes()
        with patch("pysufler.mcp_connections.os.replace", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                self.store.persist()
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])
        for raw in (b"{broken", b'{"version":9,"connections":[]}',
                    b'{"version":1,"connections":[{"id":"x"}]}'):
            self.store.path.write_bytes(raw)
            with self.assertRaises(OSError):
                ConnectionStore().load()
            self.assertEqual(self.store.path.read_bytes(), raw)

    def test_hub_manual_workspace_and_no_startup(self):
        cid = self.store.create("profile-a", "work", "Hub", "hub", url="http://localhost:8811", workspace="Manual workspace")
        self.assertEqual(self.store.runtime_connection("profile-a", "work", cid)["url"], "http://localhost:8811/mcp/pysufler")
        self.assertEqual(self.store.snapshot("profile-a", "work")["connections"][0]["workspace"], "Manual workspace")
        self.store.set_state("profile-a", "work", cid, "blocked")
        self.assertEqual(self.store.snapshot("profile-a", "work")["connections"][0]["state"], "blocked")
        stdio = self.store.create("profile-a", "work", "Local", "stdio", command=sys.executable,
                                  args=["-c", "raise RuntimeError('must not run')"], workspace=str(self.root))
        self.store.persist()
        self.assertFalse(self.store.runtime_connection("profile-a", "work", stdio)["enabled"])

    def test_missing_executable_does_not_prevent_settings_recovery(self):
        cid = self.store.create("profile-a", "personal", "Uninstalled", "stdio",
                                command=str(self.root / "missing.exe"), workspace=str(self.root))
        self.store.update("profile-a", "personal", cid, {"enabled": True})
        self.store.persist()
        restored = ConnectionStore().load()
        self.assertEqual(len(restored.snapshot("profile-a", "personal")["connections"]), 2)
        with self.assertRaises(ValueError):
            MCPClient.from_connection(restored.runtime_connection("profile-a", "personal", cid))

    def test_stdio_credentials_cannot_be_put_in_public_args_or_native_key(self):
        for args in (["--api-key", "synthetic-secret"], ["--access-token=synthetic-secret"],
                     ["OPENAI_API_KEY=synthetic-secret"], ["Authorization: Bearer synthetic-secret"],
                     ["--url=http://user:pass@localhost/mcp"]):
            with self.assertRaises(ValueError):
                self.store.create("profile-a", "personal", "bad", "stdio", command=sys.executable,
                                  args=args, workspace=str(self.root))
        with self.assertRaises(ValueError):
            self.store.create("profile-a", "personal", "bad", "stdio", command=sys.executable,
                              workspace=str(self.root), api_key="synthetic-secret")

    def test_urls_reject_credentials_query_fragment_and_public_field_injection(self):
        for url in ("http://user:pass@localhost/mcp", "http://localhost?api_key=synthetic-secret", "http://localhost/#key",
                    "file:///private", "http://localhost:bad", "http://localhost\n/private", "http://localhost?"):
            with self.assertRaises(ValueError):
                validate_url(url)
        for changes in ({"api_key": "secret"}, {"scope": "work"}, {"profile_id": "b"}, {"enabled": "true"}):
            with self.assertRaises(ValueError):
                self.store.update("profile-a", "personal", self.cid, changes)


class IntegrationBoundaryTests(unittest.TestCase):
    def test_real_discover_catalog_and_call_through_main_service(self):
        from pysufler.integrations import IntegrationService

        fixture = HTTPFixture()
        try:
            with tempfile.TemporaryDirectory() as temporary:
                store = ConnectionStore(Path(temporary) / "connections.json").load()
                identifier = store.create("profile", "personal", "Synthetic", url=fixture.url + "/sse")
                service = IntegrationService(store)
                token = CancellationToken()
                settings = {"active_profile_id": "profile", "connection_scope": "personal"}
                self.assertEqual(service.catalog(settings, token), [])
                self.assertEqual(fixture.messages, [])
                self.assertEqual(len(service.discover("profile", "personal", identifier, token)), 2)
                self.assertEqual(service.catalog(settings, token), [])
                store.update("profile", "personal", identifier, {"enabled": True})
                store.set_tool_enabled("profile", "personal", identifier, "echo", True)
                catalog = service.catalog(settings, token)
                self.assertEqual([t["name"] for t in catalog], ["echo"])
                result = service.call(catalog[0], {"text": "Интеграция"}, token)
                self.assertEqual(result["content"][0]["text"], "Интеграция")
                self.assertEqual(fixture.calls, 1)
                with self.assertRaises(ValueError):
                    service.call({**catalog[0], "scope": "work"}, {"text": "denied"}, token)
                self.assertEqual(fixture.calls, 1)
        finally:
            fixture.close()


if __name__ == "__main__":
    unittest.main()
