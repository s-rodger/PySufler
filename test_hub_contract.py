import unittest

import httpx

from pysufler.hub_contract import list_hub_models


ORIGIN = "http://127.0.0.1:38123"
CHAT = ORIGIN + "/hub/v1/pysufler/chat/completions"
CATALOG = ORIGIN + "/hub/v1/pysufler/catalog"
KEY = "synthetic-hub-key"


class HubContractTests(unittest.TestCase):
    def setUp(self):
        self.requests = []

    def read(self, response=None, *, url=CHAT, api_key=KEY):
        def handle(request):
            self.requests.append(request)
            if isinstance(response, Exception):
                raise response
            if response is None:
                self.fail("Unexpected Hub request")
            return response

        return list_hub_models(url, api_key=api_key, timeout=7, connect_timeout=3,
                               transport=httpx.MockTransport(handle))

    def test_exact_chat_path_uses_catalog_on_same_origin_and_allowlists_fields(self):
        result = self.read(httpx.Response(200, json={
            "version": 1, "client": "pysufler", "workspace": "local-ai",
            "mcp": {"url": ORIGIN + "/mcp/pysufler", "tools": ["lab_echo.echo"]},
            "model": {"id": "fixture", "stream": True, "base_url": "https://elsewhere.invalid",
                      "chat_url": "https://elsewhere.invalid/chat", "tools": True, "extra": KEY},
        }))

        self.assertEqual(result, [{"id": "fixture", "stream": True}])
        request, = self.requests
        self.assertEqual((request.method, str(request.url), request.content), ("GET", CATALOG, b""))
        self.assertEqual(request.headers["Authorization"], "Bearer " + KEY)
        self.assertEqual(request.extensions["timeout"]["connect"], 3)
        self.assertEqual(request.extensions["timeout"]["read"], 7)

    def test_non_hub_paths_make_no_request(self):
        for path in ("", "/v1/chat/completions", "/hub/v1/pysufler", "/hub/v1/jira-helper/chat/completions",
                     "/hub/v2/pysufler/chat/completions", "/prefix/hub/v1/pysufler/chat/completions",
                     "/hub/v1/pysufler/chat/completions/", "/hub/v1/pysufler/chat/%63ompletions"):
            with self.subTest(path=path):
                self.assertIsNone(self.read(url=ORIGIN + path))
        self.assertEqual(self.requests, [])

    def test_exact_path_rejects_unsafe_urls_and_malformed_key_before_get(self):
        for url in (CHAT + "?", CHAT + "#", CHAT + "?workspace=other", CHAT + "#fragment",
                    CHAT.replace("127.0.0.1", "user:password@127.0.0.1"),
                    CHAT.replace("127.0.0.1", "outside.invalid"), CHAT.replace(":38123", ":bad")):
            with self.subTest(url=url), self.assertRaisesRegex(RuntimeError, "адрес Hub"):
                self.read(url=url)
        with self.assertRaisesRegex(RuntimeError, "ключ Hub"):
            self.read(api_key="bad\nkey")
        self.assertEqual(self.requests, [])

    def test_https_preserves_explicit_origin_and_false_stream_capability(self):
        origin = "https://hub.example.invalid:8443"
        result = self.read(httpx.Response(200, json={"version": 1, "client": "pysufler",
                                                    "model": {"id": "fixture", "stream": False}}),
                           url=CHAT.replace(ORIGIN, origin))
        self.assertEqual(result, [{"id": "fixture", "stream": False}])
        self.assertEqual(str(self.requests[0].url), CATALOG.replace(ORIGIN, origin))

    def test_no_assignment_is_empty_and_never_falls_back(self):
        self.assertEqual(self.read(httpx.Response(200, json={"version": 1, "client": "pysufler", "model": None})), [])
        self.assertEqual(len(self.requests), 1)

    def test_never_follows_redirects_even_on_same_origin(self):
        for status, location in ((301, "/new-catalog"), (302, "https://elsewhere.invalid"),
                                 (307, "/new-catalog"), (308, "https://elsewhere.invalid")):
            with self.subTest(status=status):
                self.requests.clear()
                with self.assertRaisesRegex(RuntimeError, f"LLM HTTP {status}"):
                    self.read(httpx.Response(status, headers={"Location": location}))
                self.assertEqual([str(request.url) for request in self.requests], [CATALOG])

    def test_http_and_connection_failures_are_safe_to_report(self):
        for status in (401, 403, 404, 502):
            with self.subTest(status=status), self.assertRaisesRegex(RuntimeError, f"LLM HTTP {status}") as caught:
                self.read(httpx.Response(status, text=KEY))
            self.assertNotIn(KEY, str(caught.exception))
        for error in (httpx.ConnectTimeout(KEY), httpx.InvalidURL(KEY)):
            with self.subTest(error=type(error)), self.assertRaisesRegex(RuntimeError, "Ошибка подключения к каталогу Hub") as caught:
                self.read(error)
            self.assertNotIn(KEY, str(caught.exception))

    def test_rejects_invalid_catalog_and_non_boolean_stream(self):
        valid = {"version": 1, "client": "pysufler", "model": {"id": "fixture", "stream": True}}
        for value in ([], {**valid, "version": 2}, {**valid, "version": True}, {**valid, "client": "jira-helper"},
                      {"version": 1, "client": "pysufler"}, {**valid, "model": []},
                      {**valid, "model": {"id": "  ", "stream": True}}, {**valid, "model": {"id": "fixture"}},
                      {**valid, "model": {"id": "fixture", "stream": 1}}):
            with self.subTest(value=value), self.assertRaisesRegex(RuntimeError, "некорректный каталог"):
                self.read(httpx.Response(200, json=value))
        with self.assertRaisesRegex(RuntimeError, "некорректный каталог") as caught:
            self.read(httpx.Response(200, text=KEY))
        self.assertNotIn(KEY, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
