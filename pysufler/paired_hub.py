"""Optional AI Agent Hub connector. Local grant only, no source credentials or remote fallback."""
import asyncio
import json
import os
from pathlib import Path
import re
from contextlib import aclosing

import config_manager as config

from .app_info import VERSION
from .hub_contract import CHAT_PATH
from .hub_sdk import AsyncHubClient, HubClient, HubError, discover, endpoint
from .provider_errors import GenerationBudgetError, ProviderError
from .streaming import GenerationCancelled, GenerationEvent, generation_usage, openai_usage
from .mcp_client import HTTPTransport, MCPClient
from .agent import validate_arguments

TEMPLATE = "agent-hub-v1"
ROLE = "pysufler"


class HubProblem(ProviderError):
    """Only locally defined messages may cross the UI boundary."""


def discover_service(cancelled=lambda: False):
    """Look for official discovery records in this user's Hub data directories."""
    appdata = os.environ.get("LOCALAPPDATA")
    if not appdata:
        return False
    root = Path(appdata) / "AI Agent Hub"
    spaces = root / "workspaces"
    candidates = [root]
    try:
        if spaces.is_dir() and not spaces.is_symlink() and not spaces.is_junction():
            candidates.extend(path for path in sorted(spaces.iterdir())[:24]
                              if re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", path.name)
                              and not path.is_symlink() and not path.is_junction()
                              and (path / "hub-discovery.json").is_file())
    except OSError:
        pass
    for candidate in candidates[:4]:
        if cancelled():
            break
        try:
            discover(candidate)
            return True
        except HubError:
            continue
    return False


def enroll(draft, role, base, workspace, key):
    """Create or re-bind one personal profile. Do not select or use a new profile."""
    if (role != ROLE or not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", workspace)
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", key) or endpoint(base) != base):
        raise HubProblem("Неверные параметры сопряжения.")
    prior = next((p for p in draft.document["profiles"]
                  if p.get("template") == TEMPLATE and p.get("hub_space") == workspace), None)
    if prior and prior.get("scope") != "personal":
        raise HubProblem("Для Hub нужен личный профиль PySufler.")
    identifier = prior["id"] if prior else draft.create("AI Agent Hub · " + workspace)
    record = draft.record(identifier)
    envelope = json.dumps([1, identifier, role, base, workspace, key])
    try:
        protected = config._dpapi_protect(envelope)
    except OSError:
        raise HubProblem("Windows не удалось защитить допуск приложения.") from None
    if not protected:
        raise HubProblem("Допуск приложения не сохранён.")
    record.update(template=TEMPLATE, hub_space=workspace, hub_link_dpapi=protected, api_key_dpapi="")
    record["settings"].update(llm_api_type="hub", llm_url=base + CHAT_PATH, auth_method="bearer",
                              openwebui_chat_id="", llm_model="", stream_answers=True)
    for field in ("model_ids", "model_catalog", "checks", "model_error", "availability"):
        record.pop(field, None)
    return identifier


def _options(settings):
    try:
        version, profile, role, base, workspace, key = json.loads(config._dpapi_unprotect(settings["_hub_link"]))
        if (version != 1 or role != ROLE or profile != settings.get("active_profile_id")
                or settings.get("connection_scope") != "personal" or settings.get("_work_gateway")
                or settings.get("llm_api_type") != "hub" or settings.get("openai_api_key")
                or workspace != settings["_hub_space"] or endpoint(base) + CHAT_PATH != settings["llm_url"]):
            raise ValueError()
        return dict(base=base, identity=ROLE, key=key, workspace=workspace, client_version=VERSION,
                    timeout=min(90, max(1, int(settings.get("llm_timeout", 65)))))
    except (OSError, KeyError, ValueError, TypeError, HubError):
        raise HubProblem("Профиль Hub изменился или недоступен. Повторите сопряжение в личном профиле.") from None


def _explain(error):
    if error.status in (401, 403) or error.code in ("revoked", "unauthorized", "forbidden"):
        return HubProblem("LLM HTTP 403. Проверьте допуск PySufler и выбранное пространство Hub.", "auth", status=403)
    if error.code == "unverified_broker":
        return HubProblem("Не удалось подтвердить брокер. Проверьте пространство и повторите сопряжение.", "auth")
    if error.code == "timeout":
        return HubProblem("Hub не ответил вовремя. Проверьте брокер и модель, затем повторите запрос.", "unknown")
    if error.code == "incomplete_stream":
        return HubProblem("Поток Hub прерван. Запрос не повторялся.")
    if error.detail in {"no_model", "model_unavailable", "provider_key_missing", "upstream_unauthorized", "upstream_failed"}:
        return HubProblem("Hub доступен. Проверьте назначение модели и её подключение в Hub.", "reachable")
    if error.code == "busy":
        return HubProblem("В Hub достигнут лимит запросов. Повторите после завершения другой операции.", "reachable")
    return HubProblem("Не удалось связаться с Hub. Запустите службу в том же пространстве и повторите проверку.", "offline")


def _models(catalog, workspace):
    if (not isinstance(catalog, dict) or catalog.get("workspace") != workspace
            or catalog.get("client") != ROLE or catalog.get("version") != 1 or "model" not in catalog):
        raise HubProblem("Получен каталог другого пространства или версии Hub.")
    model = catalog["model"]
    if model is None:
        return []
    if (not isinstance(model, dict) or not isinstance(model.get("id"), str) or not model["id"].strip()
            or type(model.get("stream")) is not bool):
        raise HubProblem("Hub вернул некорректное назначение модели.")
    return [{"id": model["id"], "stream": model["stream"]}]


def list_models(settings):
    options = _options(settings)
    try:
        with HubClient(**options) as client:
            return _models(client.catalog(), options["workspace"])
    except HubError as exc:
        raise _explain(exc) from None
    except (AttributeError, TypeError, ValueError):
        raise HubProblem("Не удалось прочитать каталог Hub.") from None


def read_tools(settings, token, *, tool=None, arguments=None):
    """Use the same broker proof and role grant as model requests."""
    opts = _options(settings)
    opts["timeout"] = min(opts["timeout"], 7)

    async def run():
        token.bind(asyncio.get_running_loop(), asyncio.current_task())
        try:
            token.check()
            async with asyncio.timeout(10), AsyncHubClient(**opts) as client:
                catalog = await client.catalog()
                _models(catalog, opts["workspace"])
                spaces = await client.profiles()
                if not any(row.get("id") == opts["workspace"] and row.get("kind") in ("personal", "local")
                           for row in spaces):
                    raise HubProblem("Для сопряжённого Copilot разрешено только личное пространство Hub.", "auth")
                mcp = catalog.get("mcp", {})
                url = opts["base"] + "/mcp/" + ROLE
                if mcp.get("url") != url or not isinstance(mcp.get("tools"), list):
                    raise HubProblem("Каталог Hub вернул неподтверждённый маршрут MCP.")
                async with MCPClient(HTTPTransport(url, hub=True, client=client.http,
                                                   max_response_bytes=768 * 1024, max_request_bytes=16 * 1024),
                                     timeout=7, max_tools=200, max_pages=8) as mcp_client:
                    available = [item for item in await mcp_client.list_tools()
                                 if item["name"] in mcp["tools"]]
                    token.check()
                    if tool is None:
                        return available
                    from .copilot import hub_operation
                    live = next((row for row in available if row["name"] == tool["name"]), {})
                    if (not hub_operation(tool["name"]) or live.get("inputSchema") != tool["inputSchema"]
                            or live.get("description", "") != tool.get("description", "")
                            or live.get("annotations", {}).get("readOnlyHint") is False):
                        raise HubProblem("Назначение инструмента изменилось. Обновите источники.", "auth")
                    validate_arguments(live["inputSchema"], arguments)
                    return await mcp_client.call_tool(tool["name"], arguments)
        finally:
            token.unbind()

    try:
        return asyncio.run(run())
    except asyncio.CancelledError:
        raise GenerationCancelled() from None
    except HubError as exc:
        raise _explain(exc) from None
    except TimeoutError:
        raise HubProblem("Каталог или инструмент Hub не ответил вовремя.") from None


async def _answer(settings, payload, stream):
    options = _options(settings)
    async with AsyncHubClient(**options) as client:
        rows = _models(await client.catalog(), options["workspace"])
        if not rows:
            raise HubProblem("Назначьте проверенную локальную модель приложению PySufler в Hub.")
        if settings["llm_model"] != rows[0]["id"]:
            raise HubProblem("Назначение Hub изменилось. Обновите список, выберите модель и сохраните профиль.")
        parameters = dict(model=rows[0]["id"], messages=payload["messages"],
                          max_tokens=payload.get("max_tokens"), temperature=payload.get("temperature"))
        if stream and rows[0]["stream"]:
            async with aclosing(client.stream(**parameters, raw=True)) as chunks:
                async for part in chunks:
                    yield part
        else:
            reply = await client.complete(**parameters)
            yield reply


def generate(settings, payload, stream, token):
    """Run on the existing PySufler generation worker. Cancel the in-flight HTTPX operation."""
    async def read_one():
        token.check()
        token.bind(asyncio.get_running_loop(), asyncio.current_task())
        try:
            return await anext(iterator)
        finally:
            token.unbind()

    token.check()
    content = False
    output_chars = 0
    counts = {}
    exhausted = False
    iterator = _answer(settings, payload, stream)
    try:
        with asyncio.Runner() as loop:
            try:
                while True:
                    token.check()
                    try:
                        packet = loop.run(read_one())
                    except StopAsyncIteration:
                        break
                    token.check()
                    counts.update(openai_usage(packet))
                    choice = next(iter(packet.get("choices", ())), {})
                    exhausted |= choice.get("finish_reason") == "length"
                    chunk = (choice.get("delta") or choice.get("message") or {}).get("content") or ""
                    if not isinstance(chunk, str):
                        raise HubProblem("Hub вернул некорректный текст.")
                    if chunk:
                        output_chars += len(chunk)
                        content = content or bool(chunk.strip())
                        yield GenerationEvent("text", chunk)
            finally:
                loop.run(iterator.aclose())
    except asyncio.CancelledError:
        raise GenerationCancelled() from None
    except HubError as exc:
        token.check()
        raise _explain(exc) from None
    except (KeyError, AttributeError, IndexError, TypeError, ValueError):
        raise HubProblem("Не удалось прочитать ответ Hub.") from None
    token.check()
    if stats := generation_usage(counts, output_chars, limit=payload.get("max_tokens"), exhausted=exhausted):
        yield stats
    if not content:
        if exhausted:
            raise GenerationBudgetError("Лимит Hub исчерпан до появления текста.")
        raise HubProblem("Hub вернул пустой ответ.")
    yield GenerationEvent("completed")
