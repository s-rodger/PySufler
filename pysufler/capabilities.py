"""Synthetic, explicit per-model checks; no business data and no tool execution."""

from datetime import datetime, timezone

from .providers import ProviderRegistry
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
            ids = {p.get("id") or p.get("name") or p.get("model") for p in models if isinstance(p, dict)}
            report["model_ids"] = sorted(name for name in ids if name)
            if settings["llm_model"] not in ids:
                report["models"] = "FAIL"
                return report
        except RuntimeError as exc:
            if "401" in str(exc) or "403" in str(exc):
                report.update(server="PASS", authorization="FAIL")
            elif "LLM HTTP" in str(exc):
                report.update(server="PASS", authorization="NOT_VERIFIED", models="FAIL")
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
