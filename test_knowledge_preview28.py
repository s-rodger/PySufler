import base64
from datetime import date, timedelta
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from pysufler.meeting_memory import MeetingMemory, prepare
from pysufler.meeting_store import Library
from pysufler.memory_query import natural_filters
from pysufler.streaming import CancellationToken
from pysufler.updates import GitHubRateLimit, MANIFEST, SIGNATURE, PackageSource


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.library = Library(self.root, {"active_profile_id": "knowledge-qa"})
        self.memory = MeetingMemory(self.library)
        self.token = CancellationToken()

    def meeting(self, day, owner, due, decision):
        title = "Проект «Маяк»"
        row = self.library.create(title, ["file"])
        text = f"По задаче DEMO-7 в проекте «Маяк» {owner} проверит отчёт до {due}."
        row.update(status="ready", duration=12, date=day.isoformat(),
                   segments=[dict(speaker="", text=phrase, start=i*3, end=i*3+2)
                             for i, phrase in enumerate((text, decision, "Блокер DEMO-7: ждём итоговый отчёт.",
                                                         "Кто согласует контрольный список?"))],
                   minutes={"actions":[dict(text=text, owner=owner, due=due, ref=1)],
                            "decisions":[dict(text=decision, ref=2)],"questions":[dict(text="Кто согласует контрольный список?",ref=4)]})
        self.library.save(row)
        return row["id"]

    def confirm(self, kind, meeting, **extra):
        row, = self.memory.search({"kind":kind,"meeting":meeting})["items"]
        self.memory.update(row["id"], {"confirmed":True,"revision":row["revision"],**extra})
        return self.memory.search({"kind":kind,"meeting":meeting})["items"][0]

    def test_chronology_conflict_and_local_questions(self):
        older = self.meeting(date.today()-timedelta(days=2),"Анна","2027-01-03","Решили сохранить стенд по DEMO-7.")
        newer = self.meeting(date.today()-timedelta(days=1),"Ирина","2027-01-12","Решили отключить стенд по DEMO-7.")
        self.memory.refresh(self.token)
        previous = self.confirm("task",older)
        latest = self.confirm("task",newer,status="clarify")
        cancelled = self.confirm("decision",newer,status="cancelled")
        decision = self.confirm("decision",older)
        self.confirm("blocker",newer)
        self.confirm("question",newer)
        conflict, = self.memory.related(previous["id"])["conflicts"]
        self.assertEqual(conflict["fields"], ["ответственный","срок"])
        self.assertEqual(conflict["item"]["id"], latest["id"])
        self.memory.supersede(previous["id"], latest["id"])
        self.memory.supersede(decision["id"], cancelled["id"])
        self.assertEqual(self.memory.search({"kind":"decision"},confirmed=True)["items"], [])
        self.assertEqual(self.memory.related(previous["id"])["history"][0]["snapshot"]["event"], "superseded")
        self.memory.update(latest["id"], {"revision":latest["revision"]+1,"status":"progress"})
        self.memory.set_owner("Ирина")
        mine, = self.memory.candidates({}, "Какие поручения назначены мне?")
        self.assertEqual(mine["id"],latest["id"])
        self.assertEqual(self.memory.source(mine["id"],1)[0]["id"],newer)
        yesterday = self.memory.candidates({}, "Что обсуждали вчера?")
        self.assertTrue(yesterday and all(row["meeting"]==newer for row in yesterday))
        changed = self.memory.candidates({}, "Что изменилось за последнюю неделю?")
        self.assertIn(latest["id"], [row["id"] for row in changed])
        self.assertEqual(len(prepare(self.memory,{})["blockers"]),1)
        self.assertEqual(natural_filters({"until":"2000-01-01"},"Что обсуждали вчера?")[1]["until"],"2000-01-01")

    def test_document_anchor_search_revision_backup_and_isolation(self):
        mid = self.meeting(date.today(),"Анна","2027-01-03","Решили обновить стенд по DEMO-7.")
        self.memory.refresh(self.token)
        row = self.confirm("task",mid)
        self.memory.link_document(row["id"],row["revision"],
                                  {"name":"fixture.pdf","location":"Страница 3","text":"Контрольный маркер QUASAR"})
        found, = self.memory.search({"query":"QUASAR"})["items"]
        doc, = found["documents"]
        self.assertEqual(doc["location"],"Страница 3")
        other = MeetingMemory(Library(self.root,{"active_profile_id":"knowledge-qa","connection_scope":"work"}))
        self.assertFalse(other.search({"query":"QUASAR"})["items"])
        backup = self.root / "sample.sqlite3"
        self.memory.backup(backup)
        self.memory.link_document(row["id"],found["revision"],doc["id"],remove=True)
        self.assertEqual(self.memory.search({"query":"QUASAR"})["items"],[])
        self.memory.restore(backup)
        self.assertEqual(self.memory.search({"query":"QUASAR"})["items"][0]["id"],row["id"])


class GitHubQuotaTests(unittest.TestCase):
    def test_conditional_revalidation_reuses_only_signed_manifest(self):
        private = Ed25519PrivateKey.generate()
        info = {"app":"PySufler","version":"2.8.0","package":"PySufler-2.8.0-portable.zip",
                "sha256":hashlib.sha256(b"test").hexdigest()}
        manifest = json.dumps(info).encode()
        signature = base64.b64encode(private.sign(manifest))
        names = {MANIFEST:1,SIGNATURE:2,info["package"]:3}
        seen = []

        def responder(request):
            seen.append(request)
            if request.url.path.endswith("/releases"):
                if request.headers.get("If-None-Match") == '"sample"':
                    return httpx.Response(304)
                return httpx.Response(200,headers={"ETag":'"sample"'},json=[
                    {"tag_name":"v2.8.0","draft":False,"assets":[{"name":n,"id":i} for n,i in names.items()]}])
            return httpx.Response(200,content=manifest if request.url.path.endswith("/1") else signature)

        source = PackageSource(repo="sample-owner/sample-app",key=private.public_key().public_bytes_raw().hex(),
                               channel="stable")
        cache = {}
        with patch.object(source,"_client",side_effect=lambda:httpx.Client(transport=httpx.MockTransport(responder))):
            self.assertEqual(source.check(cache)[0]["version"],"2.8.0")
            self.assertEqual(source.check(cache)[0]["version"],"2.8.0")
            self.assertEqual(len(seen),4)
            self.assertNotIn("Authorization",seen[0].headers)
            cache["manifest"] = base64.b64encode(manifest.replace(b"2.8.0",b"2.8.1")).decode()
            with self.assertRaises(ValueError):
                source.check(cache)

        with patch.object(source,"_client",return_value=httpx.Client(transport=httpx.MockTransport(
                lambda _:httpx.Response(403,headers={"X-RateLimit-Remaining":"0","X-RateLimit-Reset":"1900000000"})))):
            with self.assertRaises(GitHubRateLimit) as blocked:
                source.check({})
        self.assertGreaterEqual(blocked.exception.retry_at,1900000000)
