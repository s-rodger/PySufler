import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from pysufler.updates import MANIFEST, SIGNATURE, PackageSource, UpdateStore
from test_update_rc26 import UpdateCandidate


class FinalBackground(UpdateCandidate):
    def test_auto_download_does_not_prepare_or_interrupt_recording(self):
        release = "2.6.2-rc.1"
        (self.folder / f"PySufler-{release}-portable.zip").write_bytes(b"test")
        self.bridge.dispatch("update:save", {"key":self.bridge.feed["key"],"autoDownload":True})
        self.host.library.writer = object()
        self.bridge._automatic_check()
        self.await_check()
        self.assertTrue(self.bridge.public()["downloaded"])
        self.assertEqual(self.bridge.store.installed(), [])
        self.assertFalse((self.bridge.store.root / "backups").exists())
        with self.assertRaises(RuntimeError):
            self.bridge.dispatch("update:stage", {})


class FinalPackage(unittest.TestCase):
    def test_github_assets_retry_and_never_forward_token_to_cdn(self):
        release, package, content = "2.6.1", "PySufler-2.6.1-portable.zip", b"fixture-data"
        key = Ed25519PrivateKey.generate()
        raw = json.dumps({"app":"PySufler","version":release,"package":package,
                          "sha256":hashlib.sha256(content).hexdigest(),"size":len(content)}).encode()
        signature = base64.b64encode(key.sign(raw))
        attempts = 0

        def replies(request):
            nonlocal attempts
            if request.url.host == "release-assets.githubusercontent.com":
                self.assertNotIn("authorization", request.headers)
                self.assertNotEqual(request.headers.get("accept"), "application/octet-stream")
                attempts += 1
                return httpx.Response(503) if attempts == 1 else httpx.Response(200, content=content)
            self.assertEqual(request.headers["authorization"], "Bearer synthetic")
            if request.url.path.endswith("/releases"):
                return httpx.Response(200,json=[{"tag_name":"v"+release,"assets":[
                    {"name":name,"id":n} for n,name in enumerate((MANIFEST,SIGNATURE,package),1)]}])
            if request.url.path.endswith("/1"):
                return httpx.Response(200,content=raw)
            if request.url.path.endswith("/2"):
                return httpx.Response(200,content=signature)
            return httpx.Response(302,headers={"location":"https://release-assets.githubusercontent.com/download/demo"})

        real_client = httpx.Client
        with tempfile.TemporaryDirectory() as folder, patch(
                "pysufler.updates.httpx.Client", side_effect=lambda **kw: real_client(transport=httpx.MockTransport(replies), **kw)):
            source = PackageSource(repo="fixture/releases",key=key.public_key().public_bytes_raw().hex(),
                                   token="synthetic",channel="stable")
            file = Path(folder) / "download.zip"
            source.download(*source.check(), file)
            self.assertEqual(file.read_bytes(),content)
            self.assertEqual(attempts,2)

    def test_cached_data_is_revalidated_before_preparation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            feed, state = root/"feed", root/"state"
            feed.mkdir()
            state.mkdir()
            release = "2.6.1"
            package = feed / f"PySufler-{release}-portable.zip"
            with ZipFile(package, "w") as archive:
                archive.writestr("PySufler.exe", b"qa")
                archive.writestr("_internal/build-info.json", json.dumps({"version":release}))
            data = {"app":"PySufler","version":release,"package":package.name,"size":package.stat().st_size,
                    "sha256":hashlib.sha256(package.read_bytes()).hexdigest()}
            key = Ed25519PrivateKey.generate()
            raw = json.dumps(data).encode()
            (feed/MANIFEST).write_bytes(raw)
            (feed/SIGNATURE).write_bytes(base64.b64encode(key.sign(raw)))
            source = PackageSource(folder=feed,key=key.public_key().public_bytes_raw().hex(),channel="stable")
            checked, assets = source.check()
            store = UpdateStore(state/"updates",state)
            cached = store.download_only(source,checked,assets)
            cached.write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "повреждён"):
                store.stage(source,checked,assets,"2.6.0")
            self.assertEqual(store.installed(), [])
            store.download_only(source,checked,assets)
            package.unlink()
            self.assertTrue(store.stage(source,checked,assets,"2.6.0").is_file())
