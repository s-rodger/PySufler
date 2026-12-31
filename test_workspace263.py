import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from pysufler.agent import AgentRuntime, _explicit_issue_lookup, tool_alias
from pysufler.dialogue import DialogueContext
from pysufler.documents import Document, Passage, evidence, extract
from pysufler.history import HistoryStore
from pysufler.providers import ChatProvider
from pysufler.streaming import CancellationToken, GenerationEvent, ToolCall
from pysufler.updates import MANIFEST, SIGNATURE, PackageSource


class KnowledgeWorkspace(unittest.TestCase):
    def test_explicit_document_scope_is_authoritative(self):
        docs = [Document("one", "Договор.md", (Passage("Раздел 1", "Срок приемки — вторник."),), project="Маяк"),
                Document("two", "Требования.md", (Passage("Раздел 2", "Ответственная — Анна."),), project="Маяк"),
                Document("three", "Маяк.md", (Passage("Раздел 3", "Ответственный — Иван."),), project="Вектор"),
                Document("four", "Резерв.md", (Passage("Раздел 4", "Срок — пятница."),), project="Маяк", selected=False)]
        rows = evidence(docs, "Срок приемки и ответственный?", project="маяк")
        self.assertEqual({row["docId"] for row in rows}, {"one", "two"})
        self.assertTrue(all(row["location"].startswith("Раздел") for row in rows))

    def test_history_search_is_local_and_excludes_private_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            store = HistoryStore(Path(folder))
            profile = "a" * 32
            settings = dict(active_profile_id=profile, save_history=True, _history_project="Маяк")
            store.append(settings, "suggestions.txt", "Резервная копия готова к проверке.")
            store.append({**settings, "_history_private": True}, "suggestions.txt", "Бэкап использует секретный код.")
            store.append({**settings, "_history_project": "Вектор"}, "suggestions.txt", "Бэкап нужен в пятницу.")
            rows = store.excerpts(profile, "Найди бэкап в истории разговоров проекта «Маяк»", "Маяк")
            self.assertEqual([row["text"] for row in rows], ["Резервная копия готова к проверке."])
            self.assertFalse(store.excerpts("b" * 32, "Найди бэкап в истории разговоров", "Маяк"))

    def test_explicit_status_route_keeps_exact_ids_and_rejects_ambiguous_servers(self):
        tool = {"connection_id":"one","name":"get_issue","readOnly":True,
                "inputSchema":{"type":"object","properties":{"key":{"type":"string"}},"required":["key"]}}
        catalog = {tool_alias("one","get_issue"):tool}
        question = "Сверь актуальный статус ABC-12 и ABC-50 с протоколом."
        self.assertEqual([call.arguments for call in _explicit_issue_lookup(question,catalog,4)],
                         [{"key":"ABC-12"},{"key":"ABC-50"}])
        catalog[tool_alias("other","get_issue")] = {**tool,"connection_id":"other"}
        self.assertFalse(_explicit_issue_lookup(question,catalog,4))

    def test_scoped_context_and_sheet_names(self):
        context = DialogueContext()
        context.add("assistant", "Фрагмент с ограниченным доступом", private=True, access=("profile", "grant"))
        self.assertIn("ограниченным", context.prompt(access=("profile", "grant")))
        self.assertNotIn("ограниченным", context.prompt(access=("profile", None)))
        self.assertNotIn("ограниченным", context.prompt(access=("other", "grant")))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rows.xlsx"
            with ZipFile(path, "w") as archive:
                archive.writestr("xl/workbook.xml", '<workbook xmlns:r="test"><sheets><sheet name="Задачи" r:id="demo"/></sheets></workbook>')
                archive.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="demo" Target="worksheets/sheet7.xml"/></Relationships>')
                archive.writestr("xl/worksheets/sheet7.xml", '<sheet><row r="19"><c r="B19"><f>command()</f><v>42</v></c></row></sheet>')
            rows, _ = extract(path)
            self.assertEqual((rows[0].location, rows[0].text), ("Лист «Задачи», строка 19", "B19: 42"))

    def test_reasoning_is_counted_but_not_visible_or_spoken(self):
        settings = {"llm_api_type":"openai", "llm_url":"http://127.0.0.1:8000/v1", "llm_model":"test",
                    "llm_timeout":30, "max_tokens":160, "openai_reasoning":"none"}
        def transport(_url, _headers, payload, *_):
            self.assertEqual(payload["max_completion_tokens"], 160)
            self.assertNotIn("max_tokens", payload)
            self.assertTrue(payload["stream_options"]["include_usage"])
            yield {"choices":[{"delta":{"reasoning_content":"скрыто"}}]}
            yield {"choices":[{"delta":{"content":"Готово"},"finish_reason":"stop"}]}
            yield {"choices":[], "usage":{"completion_tokens":12, "completion_tokens_details":{"reasoning_tokens":8}}}
        with patch("pysufler.providers.http_events", side_effect=transport):
            events = list(ChatProvider(settings).generate("Что нового?", token=CancellationToken()))
        self.assertEqual([e.text for e in events if e.kind == "text"], ["Готово"])
        self.assertEqual(next(e.usage for e in events if e.kind == "usage")["visible"], 4)

    def test_vision_goes_to_final_provider_only(self):
        settings = {"llm_api_type":"openai", "llm_url":"http://127.0.0.1:8000/v1", "llm_model":"test",
                    "llm_timeout":30, "_workspace_images":[("shot.jpg","YQ==")]}
        captured = []
        def transport(_url, _headers, payload, *_):
            captured.append(payload["messages"][-1]["content"])
            yield {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}
        messages = [{"role":"system","content":"read"}, {"role":"user","content":"Опиши"}]
        with patch("pysufler.providers.http_events", side_effect=transport):
            provider = ChatProvider(settings)
            list(provider.generate_plan("", token=CancellationToken(), messages=messages, tools=(), stream=True))
            list(provider.generate("", token=CancellationToken(), messages=messages))
        self.assertEqual(captured[0], "Опиши")
        self.assertEqual(captured[1][1]["image_url"]["url"], "data:image/jpeg;base64,YQ==")

    def test_partial_result_and_approval_when_context_is_private(self):
        tools = [{"connection_id":name,"name":name,"readOnly":True,"trustedRead":True,"inputSchema":{"type":"object"}}
                 for name in ("tickets","server")]
        class Planner:
            def generate(self, _q, *, tools, **_kw):
                if tools:
                    yield GenerationEvent("completed", tools=tuple(
                        ToolCall(str(i), row["function"]["name"], {}) for i,row in enumerate(tools)))
                else:
                    yield GenerationEvent("text", "Поручение открыто [1].")
                    yield GenerationEvent("completed")
        approvals = []
        def confirm(tool, _args, _token):
            approvals.append(tool["name"])
            return True
        def call(tool, _args, _token):
            return {"content":[{"type":"text","text":"открыто"}]} if tool["name"]=="tickets" else {"isError":True}
        events = list(AgentRuntime(max_calls=2).generate(Planner(), {"_workspace_plan":True,"_agent_tools_verified":True}, "Сверь статусы",
                      (), tools, call, token=CancellationToken(), confirm=confirm))
        self.assertEqual(approvals, ["tickets", "server"])
        self.assertIn("Часть внешних сведений", "".join(event.text for event in events))

    def test_signed_package_cannot_cross_channel(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            key = Ed25519PrivateKey.generate()
            raw = json.dumps({"app":"PySufler","version":"2.6.0-preview.3","package":"PySufler-2.6.0-preview.3-portable.zip",
                              "sha256":hashlib.sha256(b"fixture").hexdigest()}).encode()
            (root / MANIFEST).write_bytes(raw)
            (root / SIGNATURE).write_bytes(base64.b64encode(key.sign(raw)))
            public = key.public_key().public_bytes_raw().hex()
            self.assertEqual(PackageSource(folder=root, key=public, channel="preview").check()[0]["version"],"2.6.0-preview.3")
            with self.assertRaisesRegex(ValueError, "другому каналу"):
                PackageSource(folder=root, key=public, channel="stable").check()
