import base64
import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from pysufler import dialogue_sources, pronunciation
from pysufler.providers import ChatProvider
from pysufler.streaming import CancellationToken
from pysufler.updates import MANIFEST, SIGNATURE, PackageSource, UpdateStore, _io_path


class Updates(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.TemporaryDirectory()
        self.root = Path(self.base.name)
        self.feed = self.root / "feed"
        self.feed.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()
        self.store = UpdateStore(self.state / "updates", self.state)
        self.key = Ed25519PrivateKey.generate()
        self.source = PackageSource(folder=self.feed, key=self.key.public_key().public_bytes_raw().hex())

    def tearDown(self):
        self.base.cleanup()

    def fixture(self, release, invalid_path=None):
        name = f"PySufler-{release}-portable.zip"
        path = self.feed / name
        with ZipFile(path,"w") as archive:
            archive.writestr("PySufler.exe",b"fixture")
            archive.writestr("_internal/build-info.json",json.dumps({"version":release}))
            if invalid_path:
                archive.writestr(invalid_path,b"untrusted")
        data = {"app":"PySufler","version":release,"package":name,
                "size":path.stat().st_size,"sha256":hashlib.sha256(path.read_bytes()).hexdigest()}
        raw = json.dumps(data).encode()
        (self.feed/MANIFEST).write_bytes(raw)
        (self.feed/SIGNATURE).write_bytes(base64.b64encode(self.key.sign(raw)))
        return path

    def test_signed_staging_backup_and_previous_version_selection(self):
        (self.state/"settings.json").write_text('{"scope":"personal"}')
        with closing(sqlite3.connect(self.state/"meetings.sqlite3")) as db, db:
            db.execute("CREATE TABLE t(value TEXT)")
            db.execute("INSERT INTO t VALUES ('fixture')")
        self.fixture("2.6.0-preview.2")
        first = self.store.stage(self.source,*self.source.check(),"2.6.0-preview.1")
        self.fixture("2.6.0-preview.3")
        self.store.stage(self.source,*self.source.check(),"2.6.0-preview.2")
        self.assertEqual(self.store.select("2.6.0-preview.2"), first)
        backups = list((self.store.root/"backups").glob("*/meetings.sqlite3"))
        self.assertEqual(len(backups),2)
        with closing(sqlite3.connect(backups[0])) as db:
            self.assertEqual(db.execute("SELECT value FROM t").fetchone()[0],"fixture")
        self.assertFalse(any((p.parent/"updates").exists() for p in backups))
        self.assertEqual([x["action"] for x in self.store.history()],["staged","staged","launch"])

    def test_signed_package_with_nested_windows_paths(self):
        long_member = "_internal/" + "/".join(["qt-web-resource-" + "x" * 24] * 5) + "/fragment.txt"
        self.fixture("2.6.1-rc.1", long_member)
        store = UpdateStore(self.root / ("updates-" + "y" * 35), self.state)
        target = store.stage(self.source, *self.source.check(), "2.6.0-rc.1")
        installed_file = _io_path(target.parent) / long_member
        self.assertEqual(installed_file.read_bytes(), b"untrusted")
        # Test temp paths may exceed the legacy cleanup limit as well.
        installed_file.unlink()
        for directory in list(installed_file.parents)[:5]:
            directory.rmdir()

    def test_rejects_bad_signatures_hashes_and_paths(self):
        release = "2.6.0-preview.2"
        file = self.fixture(release)
        (self.feed/MANIFEST).write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError,"Подпись"):
            self.source.check()
        file = self.fixture(release)
        checked = self.source.check()
        contents=bytearray(file.read_bytes())
        contents[-1] ^= 1
        file.write_bytes(contents)
        with self.assertRaisesRegex(ValueError,"SHA256"):
            self.store.stage(self.source,*checked,"2.6.0-preview.1")
        self.fixture(release,"_internal/../outside.exe")
        with self.assertRaisesRegex(ValueError,"путь"):
            self.store.stage(self.source,*self.source.check(),"2.6.0-preview.1")
        self.assertEqual(self.store.installed(),[])


class VoiceContracts(unittest.TestCase):
    def test_metadata_travels_before_clean_text(self):
        provider = ChatProvider({"llm_api_type":"ollama","llm_url":"http://127.0.0.1:11434","llm_model":"qwen"})
        packets = [
            {"message":{"content":'{"text":"Ответ?", "speech":{"intent":"question"}}'}},
            {"done":True},
        ]
        for pieces, expected in ((packets,["speech","text","completed"]),(
            [{"message":{"content":"{broken"}},{"done":True}],["text","completed"])):
            calls=[]
            def events(url,headers,payload,*_):
                calls.append(payload)
                return iter(pieces if len(calls)==1 else [{"message":{"content":"Резервный ответ."}},{"done":True}])
            with patch("pysufler.providers.http_events",side_effect=events):
                provider.settings.update(llm_timeout=30,_dialogue_answer=True)
                output=list(provider.generate_spoken("Что?",token=CancellationToken()))
            self.assertEqual([event.kind for event in output],expected)
            self.assertIn("format",calls[0])
            self.assertNotIn("{", next(event.text for event in output if event.kind=="text"))
            if len(calls)==2:
                self.assertNotIn("format",calls[1])

    def test_action_and_cached_accent_are_context_bound(self):
        self.assertEqual(dialogue_sources.request_kind("Помощник, создай задачу QA"),"action")
        self.assertEqual(dialogue_sources.request_kind("Как создать задачу?"),"information")
        self.assertNotEqual(dialogue_sources.request_kind("Подтверждаю"),"action")
        calls=[]
        pronunciation.cached_accentuator.cache_clear()
        with patch("pysufler.pronunciation.local_accentuator", return_value=lambda text: calls.append(text) or text):
            first=pronunciation.cached_accentuator("endpoint","profile-a","personal")
            first("слово")
            first("слово")
            pronunciation.cached_accentuator("endpoint","profile-b","personal")("слово")
        self.assertEqual(calls,["слово","слово"])


if __name__ == "__main__":
    unittest.main()

