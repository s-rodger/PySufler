import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import wave

from pysufler import meeting_resources as resources
from pysufler import meeting_workflow as workflow
from pysufler.meeting_bridge import _import, _transcription_changes
from pysufler.meeting_queue import MeetingQueue
from pysufler.meeting_store import Library
from pysufler.streaming import CancellationToken, GenerationCancelled


class BatchTests(unittest.TestCase):
    def setUp(self):
        test = tempfile.TemporaryDirectory()
        self.addCleanup(test.cleanup)
        self.path = Path(test.name)
        self.settings = {"active_profile_id": "test", "connection_scope": "personal"}
        self.lib = Library(self.path, self.settings)

    def test_queue_keeps_order_and_isolated_lease(self):
        queue = MeetingQueue(self.lib)
        queue.enqueue("processMeeting", "Учебная встреча", {"confirmed": True}, "safe-digest", "a" * 32)
        queue.enqueue("memory", "Индекс памяти", {}, "")
        with self.assertRaises(RuntimeError):
            queue.enqueue("retryProcessing", "Копия", {}, "safe-digest", "a" * 32)
        active = queue.claim()
        self.assertEqual(active["kind"], "processMeeting")
        peer = MeetingQueue(self.lib)
        peer.recover()
        self.assertEqual(peer.public()[0]["status"], "running")
        self.assertIsNone(peer.claim())
        queue.finish("error", "Сервис недоступен", "transcribe", engine="STT fixture")
        self.assertEqual(peer.public()[0]["stage"], "transcribe")
        self.assertEqual(peer.public()[0]["engine"], "STT fixture")
        peer.change(active["id"], "resume")
        self.assertEqual(peer.claim()["id"], active["id"])
        peer.finish("review", "Проверьте правки")
        self.assertEqual(peer.claim()["kind"], "memory")
        peer.finish("done", "Обновлено")
        self.assertIsNone(peer.claim())
        work = Library(self.path, {**self.settings, "connection_scope": "work"})
        self.assertEqual(MeetingQueue(work).public(), [])

    def test_accepts_interruption_but_does_not_restart_without_claim(self):
        queue = MeetingQueue(self.lib)
        queue.enqueue("import", "Учебный файл", {"file": "synthetic.wav"}, "")
        with queue._edit() as tasks:
            tasks[0]["status"] = "running"
        reopened = MeetingQueue(self.lib)
        reopened.recover()
        row, = reopened.public()
        self.assertEqual(row["status"], "interrupted")
        self.assertNotIn("payload", row)
        self.assertIsNone(reopened.claim())
        reopened.change(row["id"], "resume")
        self.assertIsNotNone(reopened.claim())
        reopened.finish("done", "Сохранено")

    def test_import_uses_stable_id_after_commit(self):
        source = self.path / "synthetic.wav"
        def decode(_, destination, token):
            with wave.open(str(destination), "wb") as stream:
                stream.setparams((1, 2, 16000, 0, "NONE", ""))
                stream.writeframes(b"\x00\x00" * 16000)
            return 1.0
        token = CancellationToken()
        with patch("pysufler.meeting_bridge.media.decode", side_effect=decode) as conversion:
            first = _import(self.lib, "Учебная встреча", source, "wav", token, key="a" * 32)
            again = _import(self.lib, "Учебная встреча", source, "wav", token, key="a" * 32)
        self.assertEqual(first, again)
        self.assertEqual(conversion.call_count, 1)
        self.assertEqual(len(self.lib.search()), 1)

    def test_policy_requires_opt_in_and_never_switches_a_service(self):
        defaults = dict(engine="nemo", resource_mode="auto", device="cuda", threads=8, gpu_reserve_mib=2048)
        self.assertIsNone(resources.select(defaults, {"freeMiB":1024}, cores=8))
        self.assertIsNone(resources.select({**defaults, "resource_mode":"quality", "allow_cpu_fallback":True}, None))
        fallback = resources.select({**defaults, "allow_cpu_fallback":True}, None, cores=8)
        self.assertEqual((fallback["device"], fallback["threads"]), ("cpu",4))
        fast = resources.select({**defaults, "resource_mode":"performance"}, {"freeMiB":4096}, cores=8)
        self.assertEqual((fast["device"], fast["threads"]), ("cuda",7))
        economy = resources.select({**defaults, "resource_mode":"economy"}, None, cores=8)
        self.assertEqual((economy["device"], economy["threads"]), ("cpu",2))
        remote = dict(defaults, engine="endpoint", url="https://example.invalid/diarization")
        self.assertEqual(resources.select(remote, None), remote)
        with patch("pysufler.meeting_resources.shutil.which", return_value=None):
            self.assertIsNone(resources.local_gpu())

    def test_capacity_changes_keep_route_binding_but_endpoint_changes_do_not(self):
        stt = {"whisper_url": "https://example.invalid/stt"}
        llm = {"llm_url": "https://example.invalid/llm"}
        options = {"engine":"nemo","nemo_model":"model.gguf","device":"cuda","threads":4}
        digest = workflow.content_signature("mix", "standard", False, stt, llm, options)
        self.assertEqual(digest, workflow.content_signature("mix", "standard", False, stt, llm,
                                                           dict(options, threads=2, device="cpu")))
        self.assertNotEqual(digest, workflow.content_signature("mix", "standard", False, stt,
                                                              dict(llm, llm_url="https://other.invalid"), options))

    def test_cancellation_while_waiting_does_not_execute_stage(self):
        token = CancellationToken()
        meta = {}
        plan = workflow.plan("mix","standard",False,"bound")
        def wait(_):
            raise GenerationCancelled()
        def unexpected():
            self.fail("Stage must not run while waiting for resources")
        result = workflow.run(meta, plan, {"transcribe":unexpected}, token=token,
                              save=lambda _:None, publish=lambda _:None,
                              error_text=str, before=wait)
        self.assertEqual(result["message"], "Действие отменено")
        self.assertEqual(meta["workflow"]["steps"]["transcribe"]["status"], "cancelled")
        self.assertEqual(meta["workflow"]["steps"]["diarize"]["status"], "pending")

    def test_retranscription_retains_only_confirmed_attribution_for_matching_track_and_text(self):
        row = dict(text="Проверим запись.", at=1., start=1., end=3., speaker="")
        saved = dict(row, speaker="Учебный спикер", speaker_manual=True)
        meta = {"segments":[saved], "selection":"file"}
        updated = _transcription_changes(meta, "file", [dict(row)], "nemo")
        self.assertEqual(updated["segments"][0]["speaker"], "Учебный спикер")
        self.assertEqual(updated["source_segments"][0]["speaker"], "")
        other = _transcription_changes(meta, "mic", [dict(row)], "nemo")
        self.assertEqual(other["segments"][0]["speaker"], "")
