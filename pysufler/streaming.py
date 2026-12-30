"""Cancellable HTTP work with a bounded queue and no Qt or private socket APIs."""

import asyncio
import json
import os
import queue
import ssl
import threading
from dataclasses import dataclass

import httpx

from .provider_errors import ProviderError, connection_error, http_error, timeout_error


class GenerationCancelled(Exception):
    pass


class CancellationToken:
    def __init__(self):
        self.event = threading.Event()
        self._lock = threading.Lock()
        self._loop = self._task = None

    def cancel(self):
        self.event.set()
        self.abort_io()

    def abort_io(self):
        """Stop transport cleanup without misclassifying a protocol error as user cancellation."""
        with self._lock:
            loop, task = self._loop, self._task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    def bind(self, loop, task):
        with self._lock:
            self._loop, self._task = loop, task
        if self.event.is_set():
            task.cancel()

    def unbind(self):
        with self._lock:
            self._loop = self._task = None

    def check(self):
        if self.event.is_set():
            raise GenerationCancelled()


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class GenerationEvent:
    kind: str
    text: str = ""
    tools: tuple = ()
    from_provider: bool = True
    speech: dict | None = None
    usage: dict | None = None


def openai_usage(packet):
    counts = packet.get("usage")
    if not isinstance(counts, dict):
        return {}
    details = counts.get("completion_tokens_details")
    values = {"completion": counts.get("completion_tokens"),
              "reasoning": details.get("reasoning_tokens") if isinstance(details, dict) else None}
    return {key: value for key, value in values.items() if type(value) is int and value >= 0}


def generation_usage(counts, output_chars, *, limit, exhausted, reasoning_seen=False):
    usage = dict(counts)
    if "completion" in usage and 0 <= usage.get("reasoning", -1) <= usage["completion"]:
        usage["visible"] = usage["completion"] - usage["reasoning"]
    if output_chars and "completion" not in usage:
        usage["estimatedVisible"] = max(1, (output_chars + 3) // 4)
    if usage or reasoning_seen or exhausted:
        return GenerationEvent("usage", usage={**usage, "reasoningSeen": reasoning_seen,
                                               "limitReached": exhausted, "limit": limit})
    return None


def parse_tool_calls(items):
    result = []
    for index, item in enumerate(items or []):
        function = item["function"]
        arguments = function.get("arguments", {})
        if isinstance(arguments, str):
            arguments = json.loads(arguments)
        if not isinstance(arguments, dict) or not function.get("name"):
            raise ValueError("invalid tool call")
        result.append(ToolCall(str(item.get("id") or f"call_{index}"), function["name"], arguments))
    return tuple(result)


def http_events(url, headers, payload, native, timeout, token, connect_timeout=10):
    """Yield decoded protocol messages; cancellation closes the async connection."""
    events = queue.Queue(maxsize=64)

    async def put(item):
        while True:
            token.check()
            try:
                events.put_nowait(item)
                return
            except queue.Full:
                await asyncio.sleep(0.01)

    async def request():
        ca = os.getenv("REQUESTS_CA_BUNDLE") or os.getenv("SSL_CERT_FILE")
        context = ssl.create_default_context(cafile=ca) if url.lower().startswith("https://") else True
        async with httpx.AsyncClient(verify=context, follow_redirects=False, trust_env=False,
                                    timeout=httpx.Timeout(timeout, connect=min(timeout, connect_timeout))) as client:
            async with client.stream("POST", url, headers=headers, json=payload) as response:
                if response.status_code >= 300:
                    # Open WebUI wraps a failed upstream connection in HTTP 500.
                    # Inspect a small plain response only. Never echo the body.
                    hint = b""
                    if (response.status_code == 400 or response.status_code >= 500) and "content-encoding" not in response.headers:
                        try:
                            if 0 < int(response.headers.get("content-length", "0")) <= 4096:
                                hint = (await response.aread()).lower()
                        except (ValueError, httpx.HTTPError):
                            pass
                    raise http_error(response.status_code, hint=hint)
                if not payload.get("stream"):
                    await response.aread()
                    await put(response.json())
                    return
                data = []
                async for line in response.aiter_lines():
                    token.check()
                    if len(line) > 1024 * 1024:
                        raise RuntimeError("Слишком большой фрагмент ответа LLM")
                    if native:
                        if line.strip():
                            value = json.loads(line)
                            await put(value)
                            if value.get("done"):
                                return
                    elif line.startswith("data:"):
                        data.append(line[5:].lstrip())
                    elif not line and data:
                        value = "\n".join(data)
                        data = []
                        if value == "[DONE]":
                            await put({"_done": True})
                            return
                        else:
                            await put(json.loads(value))
                if data:
                    value = "\n".join(data)
                    await put({"_done": True} if value == "[DONE]" else json.loads(value))

    async def run():
        token.bind(asyncio.get_running_loop(), asyncio.current_task())
        try:
            await request()
        except (asyncio.CancelledError, GenerationCancelled):
            pass
        except Exception as exc:
            if isinstance(exc, ProviderError):
                error = exc
            elif isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError)):
                error = connection_error()
            elif isinstance(exc, httpx.TimeoutException):
                error = timeout_error()
            else:
                error = ProviderError("Поток LLM прерван или ответ имеет неверный формат.", "unknown")
            try:
                await put(error)
            except GenerationCancelled:
                pass
        finally:
            token.unbind()

    finished = threading.Event()
    def worker():
        try:
            asyncio.run(run())
        except (asyncio.CancelledError, GenerationCancelled):
            pass
        except Exception:
            # Never print a transport traceback containing request metadata.
            try:
                events.put_nowait(RuntimeError("Не удалось завершить сетевой запрос LLM"))
            except queue.Full:
                pass
        finally:
            finished.set()
    thread = threading.Thread(target=worker, daemon=True)
    token.check()
    thread.start()
    try:
        while not finished.is_set() or not events.empty():
            token.check()
            try:
                item = events.get(timeout=0.05)
            except queue.Empty:
                continue
            if isinstance(item, Exception):
                raise item
            yield item
        token.check()
    finally:
        if not finished.is_set():
            token.abort_io()
        thread.join(timeout=3)
