"""AI Agent Hub v1 client. Python 3.10+ and httpx. No app/runtime imports."""

import hmac
import json
import re
import secrets
import ssl
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx


VERSION = 1
CLIENTS = {"pysufler", "jira-helper", "local-app"}
ERROR_CODES = frozenset({
    "bad_request", "busy", "invalid_upstream", "method_not_allowed", "model_unavailable",
    "no_model", "no_skill", "provider_key_missing", "request_too_large", "revoked",
    "timeout", "upstream_failed", "upstream_unauthorized",
})


class HubError(RuntimeError):
    def __init__(self, code, status=None, *, detail=None):
        super().__init__(f"Hub: {code}")
        self.code, self.status = code, status
        self.detail = detail or code


def endpoint(value):
    parsed = urlsplit(value)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
            or parsed.username is not None or parsed.password is not None or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment):
        raise HubError("invalid_loopback_address")
    return f"http://127.0.0.1:{parsed.port}"


def locator(state):
    root = Path(state or (Path(os.environ["LOCALAPPDATA"]) / "AI Agent Hub"))
    with (root / "hub-discovery.json").open("rb") as file:
        data = json.loads(file.read(4096))
    if data.get("version") != VERSION or not data.get("instance"):
        raise HubError("unsupported_version")
    return endpoint(data["endpoint"]), data["instance"]


def verify_instance(reply, instance):
    if (reply.status_code != 200 or reply.json().get("service") != "ai-agent-hub"
            or reply.headers.get("x-hub-instance") != instance):
        raise HubError("broker_inactive")


def discover(state=None):
    try:
        base, instance = locator(state)
        with httpx.Client(timeout=3, verify=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT), trust_env=False, follow_redirects=False) as client:
            reply = client.get(base + "/health")
        verify_instance(reply, instance)
        return base
    except (OSError, KeyError, ValueError, TypeError, httpx.HTTPError):
        raise HubError("broker_not_discovered") from None


async def discover_async(state=None):
    try:
        base, instance = locator(state)
        async with httpx.AsyncClient(timeout=3, verify=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT), trust_env=False, follow_redirects=False) as client:
            verify_instance(await client.get(base + "/health"), instance)
        return base
    except (OSError, KeyError, ValueError, TypeError, httpx.HTTPError):
        raise HubError("broker_not_discovered") from None


def auth_headers(identity, key, version=None):
    if identity not in CLIENTS or not isinstance(key, str) or not key or any(c.isspace() for c in key):
        raise HubError("invalid_identity")
    headers = {"Authorization": f"Bearer {key}"}
    if isinstance(version, str) and len(version) <= 48 and version.isascii() and all(
        c.isalnum() or c in ".-+ " for c in version
    ):
        headers["X-Hub-Client-Version"] = version
    return headers


def stream_packet(line, *, raw=False):
    packet = json.loads(line[6:])
    if "error" in packet:
        error = packet["error"]
        code = error.get("code") if isinstance(error, dict) else None
        raise HubError(code if isinstance(code, str) and code in ERROR_CODES else "upstream_failed")
    return [packet] if raw else [text for c in packet.get("choices", []) if (text := c.get("delta", {}).get("content"))]


def check(response):
    if not response.is_success:
        code = {401: "unauthorized", 403: "forbidden", 404: "not_found", 429: "busy", 504: "timeout"}.get(
            response.status_code, "request_failed")
        detail = response.headers.get("x-hub-error-code")
        raise HubError(code, response.status_code, detail=detail if detail in ERROR_CODES else None)


def versioned(result):
    if not isinstance(result, dict) or result.get("version") != VERSION:
        raise HubError("unsupported_version")
    return result


def legacy_status(catalog):
    return {"version": VERSION, "client": catalog.get("client"), "workspace": catalog.get("workspace"),
            "features": [], "revision": None,
            "permissions": {"model": bool(catalog.get("model")),
                            "mcp": bool(catalog.get("mcp", {}).get("tools")),
                            "skills": bool(catalog.get("skills"))}}


class BrokerProof(httpx.Auth):
    """Optional v1 extension for paired clients. Verify the peer before sending the key."""

    def __init__(self, base, identity, key, workspace):
        self.base = endpoint(base)
        if not isinstance(workspace, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", workspace):
            raise HubError("invalid_workspace")
        self.identity, self.key, self.workspace = identity, key, workspace

    def auth_flow(self, request):
        if (request.url.scheme != "http" or request.url.host != "127.0.0.1"
                or request.url.port != urlsplit(self.base).port):
            raise HubError("invalid_loopback_address")
        challenge = secrets.token_hex(24)
        headers = {"X-Hub-Challenge": challenge, "X-Hub-Identity": self.identity, "X-Hub-Workspace": self.workspace}
        response = yield httpx.Request("GET", self.base + "/health", headers=headers)
        if response.status_code == 403:
            raise HubError("forbidden", 403)
        instance = response.headers.get("X-Hub-Instance", "")
        message = "\0".join(("hub-broker-v1", instance, self.identity, self.workspace,
                             str(urlsplit(self.base).port), challenge))
        expected = hmac.digest(self.key.encode(), message.encode(), "sha256").hex()
        if (not instance or response.status_code != 200
                or not hmac.compare_digest(response.headers.get("X-Hub-Proof", "").encode(), expected.encode())):
            raise HubError("unverified_broker")
        request.headers["Authorization"] = f"Bearer {self.key}"
        request.headers["X-Hub-Workspace"] = self.workspace
        yield request


def connection_options(base, identity, key, client_version, workspace):
    headers = auth_headers(identity, key, client_version)
    if workspace is None:
        return {"headers": headers}
    headers.pop("Authorization")
    return {"headers": headers, "auth": BrokerProof(base, identity, key, workspace)}


def chat_payload(model, messages, max_tokens, temperature, stream=False):
    payload = {"model": model, "messages": messages}
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    if stream:
        payload["stream"] = True
    if temperature is not None:
        payload["temperature"] = temperature
    return payload


class HubClient:
    def __init__(self, base, identity, key, *, timeout=65, client_version=None, workspace=None):
        self.base = endpoint(base)
        self.prefix = f"/hub/v1/{identity}"
        self.mcp = f"/mcp/{identity}"
        self.http = httpx.Client(base_url=self.base, **connection_options(base, identity, key, client_version, workspace),
                                 timeout=httpx.Timeout(timeout, connect=5),
                                 verify=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT), trust_env=False, follow_redirects=False)
        self.protocol = None
        self.counter = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.http.close()

    def request(self, method, url, **kwargs):
        if not url.startswith(self.prefix + "/"):
            raise HubError("invalid_endpoint")
        try:
            response = self.http.request(method, url, **kwargs)
            check(response)
            return response.json()
        except httpx.TimeoutException:
            raise HubError("timeout") from None
        except httpx.ConnectError:
            raise HubError("broker_inactive") from None
        except (httpx.HTTPError, ValueError):
            raise HubError("invalid_response") from None

    def catalog(self):
        return versioned(self.request("GET", self.prefix + "/catalog"))

    def profiles(self):
        return versioned(self.request("GET", self.prefix + "/profiles"))["profiles"]

    def status(self):
        try:
            return versioned(self.request("GET", self.prefix + "/status"))
        except HubError as exc:
            if exc.status != 404:
                raise
        return legacy_status(self.catalog())

    def read_skill(self, skill_id, digest):
        return self.request("POST", self.prefix + "/skills/read", json={"id": skill_id, "digest": digest})

    def complete(self, model, messages, *, max_tokens=128, temperature=None):
        return self.request("POST", self.prefix + "/chat/completions",
                            json=chat_payload(model, messages, max_tokens, temperature))

    def stream(self, model, messages, *, max_tokens=128, temperature=None):
        payload = chat_payload(model, messages, max_tokens, temperature, stream=True)
        try:
            with self.http.stream("POST", self.prefix + "/chat/completions", json=payload) as response:
                check(response)
                for line in response.iter_lines():
                    if not line.startswith("data: "):
                        continue
                    if line == "data: [DONE]":
                        return
                    yield from stream_packet(line)
                raise HubError("incomplete_stream")
        except httpx.TimeoutException:
            raise HubError("timeout") from None
        except httpx.ConnectError:
            raise HubError("broker_inactive") from None
        except (httpx.HTTPError, ValueError):
            raise HubError("invalid_response") from None

    def rpc(self, method, params, *, notification=False):
        self.counter += 1
        request_id = self.counter
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            body["id"] = request_id
        headers = {"Accept": "application/json, text/event-stream"}
        if self.protocol:
            headers["MCP-Protocol-Version"] = self.protocol
        try:
            response = self.http.post(self.mcp, headers=headers, json=body)
            check(response)
            if notification:
                return None
            reply = response.json()
            if reply.get("id") != request_id or "error" in reply or "result" not in reply:
                raise HubError("mcp_error")
            return reply["result"]
        except httpx.TimeoutException:
            raise HubError("timeout") from None
        except (httpx.HTTPError, ValueError):
            raise HubError("invalid_mcp_response") from None

    def initialize(self):
        answer = self.rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                         "clientInfo": {"name": "hub-local-sdk", "version": "1.0"}})
        if answer.get("protocolVersion") not in {"2025-11-25", "2025-06-18", "2025-03-26"}:
            raise HubError("unsupported_mcp_version")
        self.protocol = answer["protocolVersion"]
        self.rpc("notifications/initialized", {}, notification=True)

    def list_tools(self):
        if not self.protocol:
            self.initialize()
        return self.rpc("tools/list", {})["tools"]

    def call_tool(self, name, arguments):
        if not self.protocol:
            self.initialize()
        result = self.rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            raise HubError("tool_failed")
        return result


class AsyncHubClient:
    """Cancellable v1 model requests for async callers. Own one instance per operation."""

    def __init__(self, base, identity, key, *, timeout=65, client_version=None, workspace=None):
        self.prefix = f"/hub/v1/{identity}"
        self.http = httpx.AsyncClient(
            base_url=endpoint(base), **connection_options(base, identity, key, client_version, workspace),
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5)), verify=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT), trust_env=False, follow_redirects=False,
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.http.aclose()

    async def request(self, method, suffix, **kwargs):
        try:
            response = await self.http.request(method, self.prefix + suffix, **kwargs)
            check(response)
            return response.json()
        except httpx.TimeoutException:
            raise HubError("timeout") from None
        except httpx.ConnectError:
            raise HubError("broker_inactive") from None
        except (httpx.HTTPError, ValueError):
            raise HubError("invalid_response") from None

    async def catalog(self):
        return versioned(await self.request("GET", "/catalog"))

    async def profiles(self):
        return versioned(await self.request("GET", "/profiles"))["profiles"]

    async def status(self):
        try:
            return versioned(await self.request("GET", "/status"))
        except HubError as exc:
            if exc.status != 404:
                raise
        return legacy_status(await self.catalog())

    async def read_skill(self, skill_id, digest):
        return await self.request("POST", "/skills/read", json={"id": skill_id, "digest": digest})

    async def complete(self, model, messages, *, max_tokens=128, temperature=None):
        return await self.request("POST", "/chat/completions",
                                  json=chat_payload(model, messages, max_tokens, temperature))

    async def stream(self, model, messages, *, max_tokens=128, temperature=None, raw=False):
        payload = chat_payload(model, messages, max_tokens, temperature, stream=True)
        try:
            async with self.http.stream("POST", self.prefix + "/chat/completions", json=payload) as response:
                check(response)
                async for line in response.aiter_lines():
                    if line == "data: [DONE]":
                        return
                    if line.startswith("data: "):
                        for item in stream_packet(line, raw=raw):
                            yield item
            raise HubError("incomplete_stream")
        except httpx.TimeoutException:
            raise HubError("timeout") from None
        except httpx.ConnectError:
            raise HubError("broker_inactive") from None
        except (httpx.HTTPError, ValueError):
            raise HubError("invalid_response") from None
