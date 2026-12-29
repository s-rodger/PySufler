import asyncio
import base64
import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from pysufler import dialogue, documents
from pysufler.agent import AgentRuntime
from pysufler.agent_bridge import AgentBridge
from pysufler.providers import ChatProvider
from pysufler.streaming import CancellationToken, GenerationEvent, ToolCall
from pysufler.updates import PackageSource, UpdateCancelled, signed_manifest


class LocalDocuments(unittest.TestCase):
    def test_extensions_and_source_labels(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for ext in (".txt",".md",".log",".csv",".json"):
                sample=root/("fixture"+ext)
                sample.write_text('{"label":"DEMO26"}' if ext==".json" else 'Параметр;DEMO26',encoding="utf-8")
                passages, limited=documents.extract(sample)
                self.assertIn("DEMO26",passages[0].text)
                self.assertIn("Строк",passages[0].location)
                self.assertFalse(limited)
            word=root/"test.docx"
            with ZipFile(word,"w") as archive:
                archive.writestr("word/document.xml",
                                '<w:document xmlns:w="urn:test"><w:p><w:r><w:t>DEMO26</w:t></w:r></w:p></w:document>')
            book=root/"test.xlsx"
            with ZipFile(book,"w") as archive:
                archive.writestr("xl/sharedStrings.xml",'<sst><si><t>DEMO26</t></si></sst>')
                archive.writestr("xl/worksheets/sheet2.xml",'<sheet><row r="7"><c r="A7" t="s"><v>0</v></c></row></sheet>')
            writer=PdfWriter()
            page=writer.add_blank_page(350,200)
            page[NameObject("/Resources")]=DictionaryObject({
                NameObject("/Font"):DictionaryObject({NameObject("/F1"):DictionaryObject({
                    NameObject("/Type"):NameObject("/Font"),NameObject("/Subtype"):NameObject("/Type1"),
                    NameObject("/BaseFont"):NameObject("/Helvetica")})})})
            stream=DecodedStreamObject()
            stream.set_data(b"BT /F1 14 Tf 10 100 Td (DEMO26) Tj ET")
            page[NameObject("/Contents")]=writer._add_object(stream)
            pdf=root/"test.pdf"
            writer.write(pdf)
            for path,label in ((word,"Абзац 1"),(book,"Лист 2, строка 7"),(pdf,"Страница 1")):
                rows, limited=documents.extract(path)
                self.assertIn("DEMO26",rows[0].text)
                self.assertFalse(limited)
                self.assertEqual(rows[0].location,label)

    def test_xml_embedded_commands_are_never_loaded(self):
        with tempfile.TemporaryDirectory() as folder:
            document=Path(folder)/"rejected.docx"
            with ZipFile(document,"w") as archive:
                archive.writestr("word/document.xml",
                                 '<!DOCTYPE test [<!ENTITY x SYSTEM "file:///C:/test">]><test>&x;</test>')
                archive.writestr("word/vbaProject.bin",b"ignored")
            with self.assertRaisesRegex(ValueError,"XML"):
                documents.extract(document)

    def test_private_context_excluded_and_top_sources_match(self):
        ctx=dialogue.DialogueContext()
        ctx.add("user","Секрет из вложения",private=True)
        ctx.add("assistant","Не переносить фрагмент",private=True)
        ctx.add("user","Обычная предыдущая реплика",channel="voice")
        self.assertIn("Обычная предыдущая",ctx.prompt())
        self.assertNotIn("вложения",ctx.prompt())
        self.assertEqual(ctx.public()[-1]["channel"],"voice")
        def doc(identifier,text):
            return documents.Document(identifier,"план.txt",(documents.Passage("Строки 2–3",text),))
        sources=documents.evidence([doc("a","Бюджет на январь"),doc("b","Договор в сентябре")],"Когда договор?")
        self.assertEqual((sources[0]["docId"],sources[0]["ref"]),("b","D1"))


class StreamingWorkspace(unittest.TestCase):
    def test_compatible_stream_yields_answer_before_envelope_end(self):
        provider=ChatProvider({"llm_api_type":"openai","llm_url":"http://127.0.0.1:8000/v1",
                               "llm_model":"test","llm_timeout":30,"_dialogue_schema_compatible":True})
        consumed=[]
        def chunks(url, headers, payload, *_):
            self.assertEqual(payload["response_format"]["type"],"json_schema")
            for n,raw in enumerate(('{"text":"Первая часть. ', 'Вторая часть.", "speech":{"intent":"explain"}}')):
                consumed.append(n)
                yield {"choices":[{"delta":{"content":raw}}]}
            yield {"choices":[{"delta":{},"finish_reason":"stop"}]}
        with patch("pysufler.providers.http_events",side_effect=chunks):
            stream=provider.generate_spoken("Вопрос",token=CancellationToken())
            self.assertEqual(next(stream).text,"Первая часть. ")
            self.assertEqual(consumed,[0])
            self.assertEqual("".join(e.text for e in stream),"Вторая часть.")

    def test_approved_execution_uses_sealed_parameters_once(self):
        schema={"type":"object","properties":{"key":{"type":"string"}},"required":["key"]}
        tool={"connection_id":"c","name":"change","connection":"Sandbox","readOnly":False,
              "enabled":True,"inputSchema":schema}
        writes=[]
        class Planner:
            def generate(self,q,*,tools,**kwargs):
                if tools:
                    yield GenerationEvent("completed", tools=(ToolCall("unique",tools[0]["function"]["name"],
                                                                       {"key":"SYN-2"}),)) if not writes else GenerationEvent("completed")
                else:
                    yield GenerationEvent("text","Готово.")
                    yield GenerationEvent("completed")
        def confirm(_,draft,token):
            draft["key"]="AFTER-PREVIEW"
            return True
        def call(_,args,token):
            writes.append(args)
            return {"content":[{"type":"text","text":"ok"}]}
        list(AgentRuntime().generate(Planner(),{"_agent_tools_verified":True},"Обнови",(),[tool],call,
                                     token=CancellationToken(),confirm=confirm))
        self.assertEqual(writes,[{"key":"SYN-2"}])

    def test_confirmation_expiry_digest_and_reuse(self):
        approval={"requestId":"preview-id","digest":"preview-digest","approved":True}
        request={"requestId":"preview-id","digest":"preview-digest","approved":False,
                 "deadline":time.monotonic()+15,"event":threading.Event()}
        bridge=SimpleNamespace(identity=lambda:("fixture","personal"), _confirmation=request,pending=request.copy())
        with self.assertRaises(RuntimeError):
            AgentBridge.dispatch(bridge,"agent:confirm",{**approval,"digest":"changed"})
        with self.assertRaises(RuntimeError):
            AgentBridge.dispatch(bridge,"agent:confirm",{**approval,"arguments":{"key":"changed"}})
        request["deadline"]=time.monotonic()-1
        with self.assertRaises(RuntimeError):
            AgentBridge.dispatch(bridge,"agent:confirm",approval)
        self.assertFalse(request["event"].is_set())
        request["deadline"]=time.monotonic()+15
        self.assertTrue(AgentBridge.dispatch(bridge,"agent:confirm",approval))
        self.assertTrue(request["event"].is_set())
        with self.assertRaises(RuntimeError):
            AgentBridge.dispatch(bridge,"agent:confirm",approval)


class UpdateRecovery(unittest.TestCase):
    def test_unknown_size_network_retry_and_cancel(self):
        key=Ed25519PrivateKey.generate()
        payload=b"synthetic-package-for-retry"
        raw=json.dumps({"app":"PySufler","version":"2.6.0-preview.2","package":"PySufler-2.6.0-preview.2-portable.zip",
                        "sha256":hashlib.sha256(payload).hexdigest(),"notes":"Описание изменений"}).encode()
        manifest=signed_manifest(raw,base64.b64encode(key.sign(raw)),key.public_key())
        self.assertIsNone(manifest["size"])
        source=PackageSource(repo="fixture/releases",key=key.public_key().public_bytes_raw().hex())
        attempts=[]
        def read(*_):
            attempts.append(1)
            if len(attempts)==1:
                yield payload[:6]
                raise httpx.ReadError("synthetic disconnect")
            yield payload
        with tempfile.TemporaryDirectory() as folder, patch.object(source,"_read_asset",side_effect=read):
            file=Path(folder)/"download.bin"
            source.download(manifest,{},file,cancel=threading.Event())
            self.assertEqual(file.read_bytes(),payload)
            self.assertEqual(len(attempts),2)
            cancel=threading.Event()
            part=Path(folder)/"cancel.bin"
            def progress(received,*_):
                if received:
                    cancel.set()
            with self.assertRaises(UpdateCancelled):
                source.download(manifest,{},part,cancel=cancel,progress=progress)
            self.assertFalse(part.exists())


if __name__=="__main__":
    unittest.main()

