"""Synthetic, explicit per-model checks; no business data and no tool execution."""

from datetime import datetime, timezone

from .providers import ProviderRegistry
from .model_catalog import catalog, chat_ids
from .provider_errors import ProviderError
from .streaming import CancellationToken, GenerationCancelled

ECHO_TOOL = {"type": "function", "function": {
    "name": "pysufler_echo", "description": "Return the supplied value, a synthetic capability test.",
    "parameters": {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]},
}}


class CapabilityChecker:
    def __init__(self, registry=None):
        self.registry = registry or ProviderRegistry()

    def check(self, settings, token=None):
        token = token or CancellationToken()
        report = {name: "BLOCKED" for name in ("server", "authorization", "models", "generation", "streaming", "tools")}
        report.update(model=settings["llm_model"], checked_at=datetime.now(timezone.utc).isoformat())
        provider = self.registry.create(settings)
        try:
            token.check()
            models = provider.list_models()
            report.update(server="PASS", authorization="PASS", models="PASS")
            entries = catalog(models)
            report.update(model_catalog=entries, model_ids=chat_ids(entries))
            if settings["llm_model"] not in report["model_ids"]:
                report["models"] = "FAIL"
                return report
            provider.settings["_model_kind"] = next(r["kind"] for r in entries if r["id"] == settings["llm_model"])
        except ProviderError as exc:
            report["availability"] = exc.availability
            report["http_status"] = exc.status
            if exc.availability == "auth":
                report.update(server="PASS", authorization="FAIL")
            elif exc.availability == "reachable":
                report.update(server="PASS", authorization="NOT_VERIFIED", models="FAIL")
            return report
        except RuntimeError:
            report["availability"] = "unknown"
            return report
        for field, streamed in (("generation", False), ("streaming", True)):
            if streamed and getattr(provider, "is_hub", False) is True and any(
                row.get("id") == settings["llm_model"] and row.get("stream") is False
                for row in models if isinstance(row, dict)
            ):
                report[field] = "UNSUPPORTED"
                continue
            try:
                events = list(provider.generate("Reply with the single word OK.", stream=streamed, token=token))
                report[field] = "PASS" if any(e.kind == "text" for e in events) else "FAIL"
            except GenerationCancelled:
                raise
            except ProviderError as exc:
                report[field] = "FAIL"
                if exc.status == 401:
                    report.update(authorization="FAIL", availability="auth", http_status=401)
                    return report
                if field == "generation":
                    report["http_status"] = exc.status
                    if exc.availability == "offline":
                        report["availability"] = "offline"
                        return report
                    if exc.status in (403, 404, 429) or (exc.status or 0) >= 500:
                        # Do not multiply calls to a failing model with stream/tool probes.
                        return report
            except RuntimeError:
                report[field] = "FAIL"
        report["tools"] = self.check_tools(provider, token)
        return report

    def check_tools(self, provider, token=None):
        token = token or CancellationToken()
        if provider.settings["llm_api_type"] == "ollama_generate" or getattr(provider, "is_hub", False) is True:
            return "UNSUPPORTED"
        try:
            events = list(provider.generate(
                'Call pysufler_echo with value "ok". This is a synthetic test. Do not answer in prose.',
                stream=False, tools=[ECHO_TOOL], token=token,
            ))
            calls = [call for event in events for call in event.tools]
            return "PASS" if any(
                call.name == "pysufler_echo" and call.arguments == {"value": "ok"} for call in calls
            ) else "NOT_VERIFIED"
        except GenerationCancelled:
            raise
        except RuntimeError:
            return "FAIL"
