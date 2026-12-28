import json
import unittest

from pysufler.diagnostics import SessionDiagnostics


class SafeDiagnosticsTest(unittest.TestCase):
    def test_only_allowlisted_values_leave_the_app(self):
        diag = SessionDiagnostics()
        diag.error("tts")
        for _ in range(10):
            diag.error("tts")
        diag.error("unexpected-private-key")
        diag.timing("firstText", 0.3)
        diag.timing("endpoint", 1)
        diag.timing("stt", float("nan"))
        row = diag.snapshot(
            build={"version":"2.3.0-rc.1","commit":"aacc1122","directory":"private-directory"},
            scope="work", route="hub", state={
                "connection":{"state":"online","authorization":"private-token"},
                "stt":{"state":"ready","message":"private spoken words"},
                "speech":{"state":"playing","url":"https://private.invalid"},
            }, audio={"micOpen":True}, capture={"active":True,"title":"private meeting"},
            queue={"running":True,"active":{"stage":"diarize","message":"private-stage"},
                   "items":[{"status":"queued"},{"status":"private-status"}],
                   "gpu":{"totalMiB":1024,"freeMiB":"private-GPU","utilization":float("inf")}},
            services=[{"state":"ready","name":"private-source"},{"state":"private-source-state"}], rings=1024)
        serialized = json.dumps(row, allow_nan=False)
        self.assertNotIn("private", serialized)
        self.assertEqual(row["capture"]["mic"], True)
        self.assertEqual(row["queue"]["counts"], {"queued": 1, "unknown": 1})
        self.assertEqual(row["resources"]["localGpu"], {"totalMiB":1024})
        self.assertEqual(row["services"]["sourcesByState"], {"ready":1,"unknown":1})
        self.assertEqual(row["latencySeconds"], {"firstText":.3})
        self.assertEqual([event["code"] for event in row["recentErrors"]], ["tts"])
