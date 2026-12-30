import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from pysufler.profile_migration import migrate_profile


class ProfileMigrationTest(unittest.TestCase):
    def test_snapshot_preserves_data_and_detaches_external_library(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            source, target = root / "stable", root / "rc1"
            source.mkdir()
            (source / "profiles.json").write_text("{}", encoding="utf-8")
            (source / "credentials.json").write_bytes(b"synthetic ciphertext")
            (source / "updates").mkdir()
            (source / "updates" / "feed.json").write_text('{"protected":"synthetic"}', encoding="utf-8")
            (source / "updates" / "history.json").write_text("[]", encoding="utf-8")
            partition = "work-" + "0" * 24
            external = root / "external"
            library = external / "PySufler-Meetings" / partition
            library.mkdir(parents=True)
            (library / "meeting.wav").write_bytes(b"synthetic audio")
            (source / "meeting_folders.json").write_text(json.dumps({partition: str(external)}), encoding="utf-8")
            database = sqlite3.connect(source / "memory.sqlite")
            try:
                database.execute("PRAGMA journal_mode=WAL")
                database.execute("CREATE TABLE decisions (message TEXT)")
                database.execute("INSERT INTO decisions VALUES ('sample')")
                database.commit()
                migrate_profile(source, target)
            finally:
                database.close()
            self.assertTrue((source / "meeting_folders.json").exists())
            self.assertFalse((target / "meeting_folders.json").exists())
            self.assertFalse((target / "updates" / "history.json").exists())
            self.assertEqual((target / "updates" / "feed.json").read_bytes(),
                             (source / "updates" / "feed.json").read_bytes())
            self.assertEqual((target / "credentials.json").read_bytes(), b"synthetic ciphertext")
            stored = target / "PySufler-Meetings" / partition / "meeting.wav"
            self.assertEqual(stored.read_bytes(), (library / "meeting.wav").read_bytes())
            with sqlite3.connect(target / "memory.sqlite") as db:
                self.assertEqual(db.execute("SELECT message FROM decisions").fetchone(), ("sample",))
            db.close()
            with self.assertRaises(ValueError):
                migrate_profile(source, target)
