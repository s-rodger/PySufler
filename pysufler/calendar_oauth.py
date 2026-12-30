"""Browser authorization for registered public desktop calendar clients."""
import base64
import hashlib
import hmac
import json
import secrets
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from .calendar_transport import CalendarError, request


PROVIDERS = {
    "google": ("https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token",
               "https://www.googleapis.com/auth/calendar.events.readonly "
               "https://www.googleapis.com/auth/calendar.calendarlist.readonly"),
    "microsoft": ("https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
                  "https://login.microsoftonline.com/common/oauth2/v2.0/token",
                  "Calendars.Read offline_access"),
}


def json_reply(raw):
    try:
        value = json.loads(raw)
        if isinstance(value, dict):
            return value
    except (ValueError, RecursionError):
        pass
    raise CalendarError("Календарь вернул некорректный ответ JSON.")


def exchange(session, provider, connection, fields, token):
    form = {"client_id": connection["client_id"], **fields}
    if provider == "google" and connection.get("client_secret"):
        form["client_secret"] = connection["client_secret"]
    raw, _, _ = request(session, PROVIDERS[provider][1], "POST", token, limit=65536,
                        headers={"Content-Type": "application/x-www-form-urlencoded"},
                        body=urlencode(form).encode("ascii"))
    result = json_reply(raw)
    access = result.get("access_token")
    refresh = result.get("refresh_token", connection.get("refresh_token"))
    if not all(isinstance(value, str) and 1 <= len(value) <= 8192
               and all(32 < ord(char) < 127 for char in value) for value in (access, refresh)):
        raise CalendarError("Провайдер не выдал токен для фоновой синхронизации. Повторите вход.")
    return access, refresh


class BrowserFlow:
    def __init__(self, provider, connection):
        self.state = secrets.token_urlsafe(32)
        self.verifier = secrets.token_urlsafe(48)
        self.result = None
        flow = self

        class Callback(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(1)
                super().setup()

            def log_message(self, *_):
                return

            def do_GET(self):
                url = urlsplit(self.path)
                try:
                    query = parse_qs(url.query, max_num_fields=16) if len(url.query) < 8192 else {}
                except ValueError:
                    query = {}
                state = query.get("state", [""])[0]
                valid = url.path == "/callback" and hmac.compare_digest(state.encode(), flow.state.encode())
                if valid and flow.result is None:
                    flow.result = query.get("code", [""])[0]
                self.send_response(200 if valid else 404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(("Вернитесь в PySufler." if valid else "Invalid callback.").encode())

        self.server = HTTPServer(("127.0.0.1", 0), Callback)
        self.server.timeout = .25
        host = "localhost" if provider == "microsoft" else "127.0.0.1"
        self.redirect = f"http://{host}:{self.server.server_port}/callback"
        authorize, _, scope = PROVIDERS[provider]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).decode().rstrip("=")
        args = {"client_id": connection["client_id"], "redirect_uri": self.redirect,
                "scope": scope, "response_type": "code", "state": self.state,
                "code_challenge": challenge, "code_challenge_method": "S256"}
        if provider == "google":
            args.update(access_type="offline", prompt="consent")
        self.url = authorize + "?" + urlencode(args)

    def wait(self, session, provider, connection, token):
        try:
            deadline = time.monotonic() + 120
            while self.result is None:
                token.check()
                if time.monotonic() >= deadline:
                    raise CalendarError("Вход в браузере не завершён вовремя.")
                self.server.handle_request()
            token.check()
            if not self.result:
                raise CalendarError("Пользователь или провайдер отклонил доступ к календарю.")
            return exchange(session, provider, connection,
                            {"grant_type": "authorization_code", "code": self.result,
                             "redirect_uri": self.redirect, "code_verifier": self.verifier}, token)
        finally:
            self.server.server_close()
