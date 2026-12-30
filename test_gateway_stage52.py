"""Synthetic gateway isolation, DPAPI boundary and answer style."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from PySide6.QtWidgets import QApplication, QLineEdit
import config_manager as config
from pysufler.gateway import auth_headers, configure_gateway, validate_gateway
from pysufler.gateway_dialog import GatewayDialog
from pysufler.history import HistoryStore
from pysufler.oral import SPOKEN_PROMPT
from pysufler.profiles import ProfileStore
from pysufler.providers import ChatProvider
from pysufler.web_backend import WebBackend


class WorkGatewayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = config.normalize_settings({"system_audio_enabled": False, "save_history": False, "llm_model": "fixture"})
        self.store = ProfileStore(self.root/"profiles.json").load(self.settings)
        self.personal = self.store.active_id
        self.options = dict(api_type="corporate", url="https://gateway.invalid/v1",
                            method="bearer", token="test-value-52")
        for target, result in [("_dpapi_protect","protected-value"),("_dpapi_unprotect",self.options["token"])]:
            p = patch.object(config, target, return_value=result)
            p.start()
            self.addCleanup(p.stop)

    def profile(self):
        return configure_gateway(self.store, **self.options)

    def bridge(self):
        b = WebBackend(settings=self.settings, profiles=self.store, history=HistoryStore(self.root/"history"))
        self.addCleanup(b.close)
        return b

    def test_native_entry_never_reaches_javascript_or_files(self):
        d = GatewayDialog(None, self.store)
        self.assertEqual(d.token.echoMode(), QLineEdit.Password)
        d.url.setText(self.options["url"])
        d.token.setText(self.options["token"])
        d.accept()
        self.assertFalse(d.token.text())
        self.store.persist()
        raw = self.store.path.read_text("utf8")
        self.assertIn("protected-value",raw)
        self.assertNotIn(self.options["token"],raw)
        snapshot = self.bridge().bootstrap()
        self.assertNotIn(self.options["token"],snapshot)
        self.assertNotIn("protected-value",snapshot)
        self.assertTrue(json.loads(snapshot)["profiles"][1]["gateway"])
        self.assertEqual(self.store.active_id, self.personal)

    def test_cancel_does_not_save_token(self):
        d = GatewayDialog(None,self.store)
        d.token.setText(self.options["token"])
        d.reject()
        self.assertFalse(d.token.text())
        self.assertEqual(len(self.store.list_profiles()),1)

    def test_work_preset_idempotent_and_does_not_activate(self):
        identifier = self.profile()
        self.assertEqual(self.store.record(identifier)["settings"]["llm_model"],"")
        self.store.update(identifier,{"llm_model":"arbitrary", "connect_timeout":13})
        self.assertEqual(self.profile(),identifier)
        self.store.persist()
        reloaded = ProfileStore(self.store.path).load(self.settings)
        configured = reloaded.runtime_settings(self.settings,identifier)
        self.assertEqual(configured["llm_model"],"arbitrary")
        self.assertEqual(configured["connect_timeout"],13)
        self.assertEqual(configured["connection_scope"],"work")
        self.assertEqual(configured["openai_api_key"],self.options["token"])
        self.assertEqual(reloaded.active_id,self.personal)
        self.assertFalse(reloaded.runtime_settings(configured)["_work_gateway"])

    def test_endpoint_change_cannot_carry_saved_key(self):
        identifier = self.profile()
        for change in ({"llm_url":"https://other.invalid/v1"},{"llm_api_type":"openai"},{"auth_method":"x-api-key"}):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                self.store.update(identifier,change)
        with self.assertRaises(RuntimeError):
            self.store.update(identifier,{},scope="personal")
        self.assertFalse(self.store.record(self.store.duplicate(identifier))["api_key_dpapi"])

    def test_forbidden_urls_and_token_injection(self):
        for url in ["http://gateway.invalid","https://u:p@example.invalid",
                    "https://example.invalid/v1?k=x","https://example.invalid/#token",
                    "https://example.invalid/hub/v1/pysufler/chat/completions",
                    "https://a b","https://example.invalid:0", "https://bad\\@other.invalid"]:
            with self.subTest(url=url),self.assertRaises(RuntimeError):
                validate_gateway("corporate",url,"bearer")
        with self.assertRaises(RuntimeError):
            auth_headers("bearer","x\r\nOrigin: test")
        with self.assertRaises(RuntimeError):
            auth_headers("Cookie","test")

    def test_dedicated_auth_headers_and_catalog_minimization(self):
        for auth,header in [("bearer","Authorization"), ("litellm","X-LiteLLM-API-Key"),
                            ("api-key","API-Key"), ("x-api-key","X-API-Key")]:
            self.options["method"]=auth
            identifier=self.profile()
            client=Mock()
            r=client.get.return_value
            r.status_code=200
            r.json.return_value={"data":[{"id":"model-from-catalog","secret":"no"},
                {"id":self.options["token"]},{"id":"line\nbreak"},{}]}
            provider=ChatProvider(self.store.runtime_settings(self.settings,identifier),transport=client)
            self.assertEqual(provider.list_models(),[{"id":"model-from-catalog"}])
            self.assertEqual(provider.models_url(),"https://gateway.invalid/v1/models")
            self.assertEqual(list(provider.headers()),[header])
            self.assertFalse(client.get.call_args.kwargs["allow_redirects"])
            r.status_code=302
            with self.assertRaises(RuntimeError):
                provider.list_models()

    def test_legacy_defaults_do_not_inherit_gateway_settings(self):
        identifier=self.profile()
        self.store.update(identifier,{"auth_method":"litellm"},api_key="test-key")
        legacy=self.store.record(self.personal)["settings"]
        legacy.pop("auth_method",None)
        legacy.pop("spoken_answers",None)
        state=self.store.runtime_settings(self.settings,identifier)
        personal=self.store.runtime_settings(state,self.personal)
        self.assertEqual(personal["auth_method"],"bearer")
        self.assertFalse(personal["openai_api_key"])
        self.assertFalse(personal["spoken_answers"])

    def test_spoken_option_does_not_mutate_tool_plans(self):
        identifier=self.profile()
        self.store.update(identifier, {"max_tokens": 300})
        settings=self.store.runtime_settings(self.settings,identifier)
        provider=ChatProvider(settings)
        history=[{"role":"system","content":"plan"}]
        with patch("pysufler.providers.http_events",return_value=[{"choices":[{"message":{"content":"yes"}}]}]) as req:
            list(provider.generate("hello",stream=False))
            body=req.call_args.args[2]
            self.assertIn(SPOKEN_PROMPT,body["messages"][0]["content"])
            self.assertEqual(body["max_tokens"],settings["max_tokens"])
            list(provider.generate("",messages=history,tools=[{"type":"function"}],stream=False))
            self.assertEqual(req.call_args.args[2]["messages"][0]["content"],"plan")

    def test_work_switch_requires_model_and_drops_personal_routes(self):
        identifier=self.profile()
        b=self.bridge()
        data=json.dumps({"id":identifier})
        self.assertFalse(json.loads(b.dispatch("profile:activate",data))["ok"])
        b.profiles.update(identifier,{"llm_model":"example"})
        with patch.object(b.tunnel,"disconnect") as stop:
            self.assertTrue(json.loads(b.dispatch("profile:activate",data))["ok"])
            stop.assert_called_once()
        self.assertFalse(b._stt_bound)
        self.assertFalse(json.loads(b.dispatch("speech:connect","{}"))["ok"])
        self.assertTrue(b.snapshot()["speech"]["work"])

    def test_voice_settings_and_sample_actions_are_separated_by_scope(self):
        identifier = self.profile()
        b = self.bridge()
        b.profiles.update(identifier, {"llm_model": "example"})
        owner = dict(name="Private voice", engine="xtts", url="http://127.0.0.1:8019/tts", auto=True)
        b.speech_profiles.save(owner)
        personal_id = b.speech_profiles.active
        b._dispatch("profile:activate", {"id": identifier})
        work = b.snapshot()["speech"]
        self.assertNotIn("Private voice", json.dumps(work))
        self.assertFalse(work["profiles"][0]["auto"])
        self.assertEqual(work["sampleIds"], [])
        self.assertFalse(json.loads(b.dispatch("speech:recordStart", '{"consent":true}'))["ok"])
        self.assertFalse(json.loads(b.dispatch("speech:save", json.dumps(owner)))["ok"])
        b._dispatch("speech:save", {"id":"windows", "volume": 30})
        b._dispatch("profile:activate", {"id": self.personal})
        self.assertEqual(b.speech_profiles.active, personal_id)
        self.assertTrue(b.speech_profiles.profiles[personal_id].auto)
        b._dispatch("profile:activate", {"id": identifier})
        self.assertEqual(b.speech_profiles.profiles["windows"].volume, 30)

    def test_gateway_only_action_cannot_supply_key_in_channel(self):
        b=self.bridge()
        with patch.object(b,'setup_gateway') as setup:
            result=b.dispatch("gateway:setup",json.dumps({"token":"private"}))
            self.assertFalse(json.loads(result)["ok"])
            setup.assert_not_called()
