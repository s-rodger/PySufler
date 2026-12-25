"""Synthetic provider/tool tests; no owner endpoints, credentials or conversations."""
import threading
import time
import unittest
from types import SimpleNamespace

from pysufler.agent import AgentRuntime, tool_alias, validate_arguments
from pysufler.agent_answers import AgentAnswerService
from pysufler.streaming import CancellationToken, GenerationCancelled, GenerationEvent, ToolCall


TOOL = {"connection_id": "local", "connection": "Synthetic", "name": "search.read",
        "readOnly": True, "trustedRead": True, "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}},
                                          "required": ["q"], "additionalProperties": False}}


class Provider:
    def __init__(self, rounds): self.rounds, self.messages, self.modes, self.last = iter(rounds), [], [], []
    def generate(self, question, **kwargs):
        self.messages.append(kwargs["messages"].copy())
        self.modes.append((kwargs.get("stream"), bool(kwargs.get("tools"))))
        self.last = next(self.rounds, self.last)
        yield from self.last


def invocation(tool=TOOL, text="test", identifier="c1"):
    return GenerationEvent("completed", tools=(ToolCall(identifier, tool_alias(tool["connection_id"], tool["name"]), {"q": text}),))


class AgentTests(unittest.TestCase):
    def run_agent(self, provider, tools=(TOOL,), call=lambda *args: {"content": [{"type": "text", "text": "synthetic"}]}, **kw):
        return list(AgentRuntime().generate(provider, {}, "synthetic", (), tools, call,
                                           token=kw.pop("token", CancellationToken()), **kw))

    def test_roundtrip_sources_and_tool_context(self):
        p = Provider([[invocation()], [GenerationEvent("text", "Ответ"), GenerationEvent("completed")]])
        events = self.run_agent(p)
        self.assertIn("Источники", "".join(e.text for e in events))
        self.assertEqual(p.messages[-1][-1]["role"], "tool")
        self.assertEqual(events[-1].kind, "completed")
        self.assertEqual(p.modes, [(False, True), (False, True), (True, False)])

    def test_no_tool_needed(self):
        p = Provider([[GenerationEvent("text", "Обычный ответ"), GenerationEvent("completed")]])
        self.assertEqual(self.run_agent(p)[0].text, "Обычный ответ")

    def test_duplicate_call_stopped(self):
        p = Provider([[invocation()], [invocation()]])
        with self.assertRaisesRegex(RuntimeError, "Повторяющийся"):
            self.run_agent(p)

    def test_unknown_tool_rejected(self):
        p = Provider([[GenerationEvent("completed", tools=(ToolCall("a", "unknown", {}),))]])
        with self.assertRaisesRegex(RuntimeError, "недоступный"):
            self.run_agent(p)

    def test_invalid_args_no_execution(self):
        p = Provider([[GenerationEvent("completed", tools=(ToolCall("a", tool_alias("local", "search.read"), {"q": 5}),))]])
        with self.assertRaisesRegex(RuntimeError, "Schema"):
            self.run_agent(p, call=lambda *args: self.fail("must not execute"))

    def test_external_schema_never_fetched(self):
        with self.assertRaises(RuntimeError):
            validate_arguments({"$ref": "https://example.invalid/secret"}, {})

    def test_write_needs_confirmation(self):
        write = {**TOOL, "readOnly": False}
        p = Provider([[invocation(write)], [GenerationEvent("text", "Отказ"), GenerationEvent("completed")]])
        self.run_agent(p, (write,), call=lambda *args: self.fail("write without consent"))
        self.assertIn("не подтвердил", p.messages[-1][-1]["content"])

    def test_server_read_hint_is_not_a_permission(self):
        untrusted = {**TOOL, "trustedRead": False}
        p = Provider([[invocation(untrusted)], [GenerationEvent("text", "Нет доступа"), GenerationEvent("completed")]])
        self.run_agent(p, (untrusted,), call=lambda *args: self.fail("untrusted read auto-executed"))
        self.assertIn("не подтвердил", p.messages[-1][-1]["content"])

    def test_confirmed_read_trust_is_request_local(self):
        untrusted = {**TOOL, "trustedRead": False}
        confirmations = []
        p = Provider([[invocation(untrusted)], [invocation(untrusted, text="second", identifier="c2")],
                      [GenerationEvent("text", "OK"), GenerationEvent("completed")]])
        self.run_agent(p, (untrusted,), confirm=lambda *args: confirmations.append(1) or True)
        self.assertEqual(confirmations, [1])
        self.assertFalse(untrusted["trustedRead"])

    def test_confirmed_write_once(self):
        write = {**TOOL, "readOnly": False}
        p = Provider([[invocation(write)], [GenerationEvent("text", "OK"), GenerationEvent("completed")]])
        called = []
        self.run_agent(p, (write,), call=lambda *args: called.append(1) or {}, confirm=lambda *args: True)
        self.assertEqual(called, [1])

    def test_cancellation_reaches_children(self):
        token, entered, ended = CancellationToken(), threading.Event(), threading.Event()
        def call(tool, args, child):
            entered.set()
            try:
                while True: child.check(); time.sleep(.01)
            finally: ended.set()
        timer = threading.Thread(target=lambda: (entered.wait(2), token.cancel()), daemon=True)
        timer.start()
        with self.assertRaises(GenerationCancelled):
            self.run_agent(Provider([[invocation()]]), call=call, token=token)
        self.assertTrue(ended.wait(1))

    def test_errors_not_presented_as_sources(self):
        p = Provider([[invocation()], [GenerationEvent("text", "Нет данных"), GenerationEvent("completed")]])
        events = self.run_agent(p, call=lambda *args: {"isError": True})
        self.assertNotIn("Источники", "".join(e.text for e in events))

    def test_parallel_reads(self):
        other = {**TOOL, "name": "second"}
        barrier = threading.Barrier(2)
        def call(*args): barrier.wait(1); return {}
        calls = (invocation().tools[0], invocation(other, identifier="c2").tools[0])
        p = Provider([[GenerationEvent("completed", tools=calls)], [GenerationEvent("text", "OK"), GenerationEvent("completed")]])
        self.run_agent(p, (TOOL, other), call=call)

    def test_cancel_does_not_start_queued_write(self):
        token, called = CancellationToken(), []
        first = {**TOOL, "readOnly": False}
        second = {**first, "name": "second_write"}
        calls = (invocation(first).tools[0], invocation(second, identifier="c2").tools[0])
        def call(tool, args, child):
            called.append(tool["name"])
            token.cancel()
            return {}
        with self.assertRaises(GenerationCancelled):
            self.run_agent(Provider([[GenerationEvent("completed", tools=calls)]]), (first, second),
                           call=call, token=token, confirm=lambda *args: True)
        self.assertEqual(called, [first["name"]])

    def test_explicit_manual_context_is_used_with_auto_agent_off(self):
        self._manual_context_case(False)

    def test_manual_context_prevents_duplicate_automatic_search(self):
        self._manual_context_case(True)

    def _manual_context_case(self, enabled):
        questions = []
        class PlainProvider:
            def generate(self, question, history=(), **kwargs):
                questions.append(question)
                yield GenerationEvent("text", "Ответ")
                yield GenerationEvent("completed")
        service = AgentAnswerService(SimpleNamespace(), lambda *args: None, lambda *args: False,
                                     registry=SimpleNamespace(create=lambda _: PlainProvider()))
        settings = {"_agent_enabled": enabled, "_agent_tools_verified": True,
                    "_agent_context": [{"tool": "search", "text": "selected synthetic context"}]}
        list(service.generate(settings, "question", token=CancellationToken()))
        self.assertIn("selected synthetic context", questions[0])


if __name__ == "__main__": unittest.main()
