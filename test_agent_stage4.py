"""Synthetic meeting runtime tests with no real provider or MCP endpoint."""
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pysufler.agent import AgentRuntime, tool_alias
from pysufler.agent_answers import AgentAnswerService
from pysufler.providers import ProviderRegistry
from pysufler.streaming import CancellationToken, GenerationCancelled, GenerationEvent
from test_agent_stage3 import Provider, TOOL, invocation


ANSWER = [GenerationEvent("text", "Проверено [1]"), GenerationEvent("completed")]
SECOND = {**TOOL, "name": "lookup.read"}
AUTO = {"_meeting_automatic": True, "_agent_tools_verified": False}


def planned(tool=TOOL, q="test"):
    return {"name": tool_alias(tool["connection_id"], tool["name"]), "arguments": {"q": q}}


def plan(*calls, mode="parallel"):
    return [GenerationEvent("text", json.dumps({"mode": mode, "calls": list(calls)})),
            GenerationEvent("completed")]


def response(events):
    return "".join(event.text for event in events)


class MeetingAgentTests(unittest.TestCase):
    def run_agent(self, provider, tools=(TOOL,), *, settings=AUTO, history=(), **kwargs):
        call = kwargs.pop("call", lambda *args: {"content": [{"text": "record", "type": "text"}]})
        return list(AgentRuntime().generate(provider, settings, "Вопрос", history, tools, call,
                                            token=CancellationToken(), **kwargs))

    def test_json_rounds_use_meeting_context_history_and_previous_result(self):
        history = [{"role": "user", "content": "Earlier question"},
                   {"role": "assistant", "content": "Earlier reply"}]
        provider = Provider([plan(planned(q="project")), plan(planned(SECOND, "found-id")), plan(), ANSWER])
        queries = []

        def call(tool, args, token):
            queries.append((tool["name"], args["q"]))
            return {"structuredContent": {"id": "found-id"}}

        events = self.run_agent(provider, (TOOL, SECOND), history=history, call=call,
                                settings={"_meeting_automatic": True, "_meeting_context": "Meeting transcript"})
        self.assertEqual(queries, [(TOOL["name"], "project"), (SECOND["name"], "found-id")])
        self.assertEqual(provider.modes, [(False, False)] * 3 + [(True, False)])
        self.assertIn("Meeting transcript", provider.messages[0][-1]["content"])
        self.assertIn("Earlier reply", provider.messages[0][-1]["content"])
        self.assertIn("found-id", provider.messages[1][-1]["content"])
        self.assertIn('"source": 2', provider.messages[-1][-1]["content"])
        self.assertIn("[2] Synthetic · lookup.read", response(events))

    def test_invalid_batch_executes_nothing(self):
        write = {**TOOL, "name": "write", "readOnly": False}
        disabled = {**TOOL, "name": "disabled", "enabled": False}
        invalid = {**planned(SECOND), "arguments": {"q": 10}}
        mixed = (plan(planned(), planned(write)), plan(planned(), planned(disabled)),
                 plan(planned(), invalid), plan(planned(), planned()),
                 [GenerationEvent("text", 'prefix {"mode":"parallel","calls":[]}'),
                  GenerationEvent("completed")],
                 [GenerationEvent("text", '{"mode":"parallel","mode":"sequential","calls":[]}'),
                  GenerationEvent("completed")],
                 [plan(planned())[0]], plan(*[planned(q=str(i)) for i in range(9)]))
        for events in mixed:
            with self.subTest(events=events):
                provider = Provider([events, ANSWER])
                output = self.run_agent(provider, (TOOL, SECOND, write, disabled),
                                        call=lambda *args: self.fail("Invalid batch executed"),
                                        confirm=lambda *args: self.fail("Invalid batch prompted confirmation"))
                self.assertNotIn(planned(write)["name"], provider.messages[0][-1]["content"])
                self.assertNotIn(planned(disabled)["name"], provider.messages[0][-1]["content"])
                self.assertIn("не удалось подтвердить", response(output))
                self.assertNotIn("Проверено", response(output))

    def test_automatic_native_write_cannot_be_confirmed_or_executed(self):
        write = {**TOOL, "name": "write", "readOnly": False, "trustedRead": True, "autoRead": True}
        provider = Provider([[invocation(write)], ANSWER])
        output = self.run_agent(provider, (TOOL, write),
                                settings={**AUTO, "_agent_tools_verified": True},
                                call=lambda *args: self.fail("Automatic write executed"),
                                confirm=lambda *args: self.fail("Automatic write prompted confirmation"))
        self.assertIn("не удалось подтвердить", response(output))

    def test_auto_read_policy_requires_confirmation_for_untrusted_tools(self):
        untrusted = {**SECOND, "trustedRead": False, "autoRead": True}
        provider = Provider([plan(planned(), planned(untrusted)), plan(), ANSWER])
        confirmed, executed = [], []

        output = self.run_agent(provider, (TOOL, untrusted),
                                call=lambda tool, *args: executed.append(tool["name"]) or {"content": ["data"]},
                                confirm=lambda tool, *args: confirmed.append(tool["name"]) or False)
        self.assertEqual(confirmed, [SECOND["name"]])
        self.assertEqual(executed, [TOOL["name"]])
        self.assertIn("Часть внешних сведений не удалось подтвердить", response(output))
        self.assertNotIn("[2]", response(output))

    def test_json_parallel_failure_keeps_successful_result(self):
        provider = Provider([plan(planned(), planned(SECOND)), plan(), ANSWER])
        barrier = threading.Barrier(2)

        def call(tool, *args):
            barrier.wait(timeout=2)
            if tool["name"] == SECOND["name"]:
                raise OSError("private endpoint error")
            return {"content": ["verified"]}

        output = self.run_agent(provider, (TOOL, SECOND), call=call)
        self.assertIn("[1] Synthetic · search.read", response(output))
        self.assertNotIn("private endpoint error", str(provider.messages))
        self.assertNotIn("lookup.read", response(output))

    def test_sequential_batch_keeps_call_order_and_has_no_overlap(self):
        provider = Provider([plan(planned(q="first"), planned(SECOND, "second"), mode="sequential"),
                             plan(), ANSWER])
        completed = []

        def call(tool, args, token):
            if args["q"] == "second" and completed != ["first"]:
                return {"isError": True}
            completed.append(args["q"])
            return {"content": [args["q"]]}

        output = self.run_agent(provider, (TOOL, SECOND), call=call)
        self.assertEqual(completed, ["first", "second"])
        self.assertIn("[2] Synthetic · lookup.read", response(output))

    def test_all_mcp_failures_do_not_delegate_an_unsupported_answer(self):
        provider = Provider([plan(planned()), plan(), ANSWER])
        output = self.run_agent(provider, call=lambda *args: {"isError": True})
        self.assertIn("не удалось подтвердить", response(output))
        self.assertNotIn("Проверено", response(output))
        self.assertNotIn("Источники", response(output))
        self.assertEqual(provider.modes, [(False, False), (False, False)])

    def test_round_budget_and_repeated_call_stop_further_reads(self):
        for repeated in (True, False):
            provider = Provider([plan(planned(q="0")), plan(planned(q="0" if repeated else "1")), ANSWER])
            executed = []
            runtime = AgentRuntime(max_rounds=2)
            list(runtime.generate(provider, AUTO, "Вопрос", (), (TOOL,),
                                  lambda tool, args, token: executed.append(args["q"]) or {"content": ["data"]},
                                  token=CancellationToken()))
            self.assertEqual(executed, ["0"] if repeated else ["0", "1"])
            self.assertEqual(provider.modes, [(False, False)] * 2 + [(True, False)])


class MeetingAgentAdapterTests(unittest.TestCase):
    def test_unverified_assisted_answer_uses_context_without_catalog(self):
        questions = []

        class PlainProvider:
            def generate(self, question, history, *, token):
                questions.append(question)
                yield from ANSWER

        integrations = SimpleNamespace(catalog=lambda *args: self.fail("Assisted answer requested tools"))
        service = AgentAnswerService(integrations, lambda *args: None, lambda *args: False,
                                     registry=SimpleNamespace(create=lambda _: PlainProvider()))
        for enabled in (True, False):
            list(service.generate({"_agent_enabled": enabled, "_meeting_context": "Earlier meeting"},
                                  "question", token=CancellationToken()))
        self.assertTrue(all("Earlier meeting" in question for question in questions))

    def test_unverified_auto_uses_json_provider(self):
        provider = Provider([plan(planned()), plan(), ANSWER])
        integrations = SimpleNamespace(catalog=lambda *args: [TOOL],
                                       call=lambda *args: {"content": ["found"]})
        service = AgentAnswerService(integrations, lambda *args: None, lambda *args: False,
                                     registry=SimpleNamespace(create=lambda _: provider))
        output = list(service.generate({"_agent_enabled": True, "_meeting_automatic": True},
                                       "question", token=CancellationToken()))
        self.assertEqual(provider.modes, [(False, False), (False, False), (True, False)])
        self.assertIn("[1] Synthetic · search.read", response(output))

    def test_ollama_generate_sends_json_plan_as_text_prompt(self):
        provider = ProviderRegistry().create({"llm_api_type": "ollama_generate",
                                              "llm_url": "http://localhost:11434",
                                              "llm_model": "synthetic", "llm_timeout": 5})
        with patch("pysufler.providers.http_events", return_value=[
            {"response": '{"mode":"parallel","calls":[]}', "done": True}
        ]) as request:
            list(provider.generate("", messages=[{"role": "system", "content": "Plan only"},
                                                  {"role": "user", "content": "Meeting context"}], stream=False))
        payload = request.call_args.args[2]
        self.assertEqual(payload["system"], "Plan only")
        self.assertEqual(json.loads(payload["prompt"]), [{"role": "user", "content": "Meeting context"}])
        self.assertNotIn("tools", payload)
    def test_catalog_failure_and_cancellation_do_not_switch_provider(self):
        def catalog(settings, token):
            if settings.get("cancel"):
                token.cancel()
                token.check()
            raise RuntimeError("private endpoint error")

        service = AgentAnswerService(SimpleNamespace(catalog=catalog), lambda *args: None, lambda *args: False,
                                     registry=SimpleNamespace(create=lambda _: self.fail("Unexpected provider")))
        settings = {**AUTO, "_agent_enabled": True}
        output = list(service.generate(settings, "question", token=CancellationToken()))
        self.assertIn("не удалось подтвердить", response(output))
        self.assertNotIn("private endpoint error", response(output))
        with self.assertRaises(GenerationCancelled):
            list(service.generate({**settings, "cancel": True}, "question", token=CancellationToken()))
