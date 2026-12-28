"""Opt-in local Windows pairing for SDK v1. Only JSON, no remote or persistent listener.

The application calls receive() after a user action. A corresponding Hub action
connects as the named pipe client. Both operators must compare the same code.
Token storage belongs to the application, never to its web frontend.
"""

from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import secrets
from time import monotonic, sleep


ROLES = {"pysufler", "jira-helper", "local-app"}
NAMESPACE = "AI-Agent-Hub-SDK-v1"
TIMEOUT = 100
LIMIT = 4096


class PairError(RuntimeError):
    pass


def _check(value):
    if not value:
        raise PairError("Windows не подтвердила локальный процесс. Повторите сопряжение.")


def _api(library, name, result, *args):
    method = getattr(library, name)
    method.argtypes, method.restype = args, result
    return method


if os.name == "nt":
    K = c.WinDLL("kernel32", use_last_error=True)
    A = c.WinDLL("advapi32", use_last_error=True)
    P = c.c_void_p
    H, D, B, S = w.HANDLE, w.DWORD, w.BOOL, w.LPCWSTR
    PD = c.POINTER(D)
    create = _api(K, "CreateNamedPipeW", H, S, D, D, D, D, D, D, P)
    attach = _api(K, "CreateFileW", H, S, D, D, P, D, D, H)
    connect = _api(K, "ConnectNamedPipe", B, H, P)
    mode = _api(K, "SetNamedPipeHandleState", B, H, PD, P, P)
    read = _api(K, "ReadFile", B, H, P, D, PD, P)
    write = _api(K, "WriteFile", B, H, P, D, PD, P)
    client_pid = _api(K, "GetNamedPipeClientProcessId", B, H, PD)
    server_pid = _api(K, "GetNamedPipeServerProcessId", B, H, PD)
    close = _api(K, "CloseHandle", B, H)
    open_process = _api(K, "OpenProcess", H, D, B, D)
    process_path = _api(K, "QueryFullProcessImageNameW", B, H, D, w.LPWSTR, PD)
    open_token = _api(A, "OpenProcessToken", B, H, D, c.POINTER(H))
    token_info = _api(A, "GetTokenInformation", B, H, D, P, D, PD)
    sid_length = _api(A, "GetLengthSid", D, P)
    session_id = _api(K, "ProcessIdToSessionId", B, D, PD)
    INVALID = c.c_void_p(-1).value


def _identity(pid):
    proc = open_process(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    _check(proc)
    token = H()
    try:
        path, size, session = c.create_unicode_buffer(32768), D(32768), D()
        _check(process_path(proc, 0, path, c.byref(size)))
        _check(session_id(pid, c.byref(session)))
        _check(open_token(proc, 8, c.byref(token)))  # TOKEN_QUERY
        buffer = c.create_string_buffer(1024)
        _check(token_info(token, 1, buffer, len(buffer), c.byref(size)))
        sid = c.cast(buffer, c.POINTER(P))[0]
        length = sid_length(sid)
        _check(8 <= length <= 80)
        return path.value, session.value, c.string_at(sid, length)
    finally:
        if token:
            close(token)
        close(proc)


class Channel:
    def __init__(self, handle, listener, owner, cancelled, timeout):
        self.handle = handle
        self.cancelled = cancelled
        self.until = monotonic() + min(timeout, TIMEOUT)
        self.owner = owner
        self.pid_api = client_pid if listener else server_pid

    def check(self):
        if self.cancelled():
            raise PairError("Сопряжение отменено.")
        if monotonic() >= self.until:
            raise PairError("Срок сопряжения истёк. Запустите мастер в обоих приложениях заново.")

    def peer(self):
        self.check()
        pid = D()
        _check(self.pid_api(self.handle, c.byref(pid)))
        path, session, sid = _identity(pid.value)
        if (session, sid) != self.owner or pid.value == os.getpid():
            raise PairError("Устройство или пользователь Windows не совпадает.")
        return pid.value, path

    def send(self, **fields):
        self.check()
        body = json.dumps(fields, separators=(",", ":")).encode("ascii")
        sent = D()
        if len(body) > LIMIT or not write(self.handle, body, len(body), c.byref(sent), None) or sent.value != len(body):
            raise PairError("Канал сопряжения закрыт. Повторите подключение в обоих окнах.")

    def take(self, kind):
        data, n = c.create_string_buffer(LIMIT), D()
        while True:
            self.check()
            if read(self.handle, data, LIMIT, c.byref(n), None):
                break
            if c.get_last_error() != 232:  # no message yet
                raise PairError("Приложение завершило сопряжение или отклонило запрос.")
            sleep(.05)
        try:
            packet = json.loads(data.raw[:n.value])
            if isinstance(packet, dict) and packet.get("kind") == kind:
                return packet
        except (ValueError, RecursionError):
            pass
        raise PairError("Неподдерживаемый ответ при сопряжении.")


@contextmanager
def channel(role, *, listener, cancelled, timeout, ready=None):
    if os.name != "nt" or role not in ROLES:
        raise PairError("Для сопряжения нужен Windows и роль приложения SDK v1.")
    _, session, sid = _identity(os.getpid())
    name = rf"\\.\pipe\{NAMESPACE}-{session}-{sha256(sid).hexdigest()[:24]}-{role}"
    if listener:
        # Duplex, first instance only, no remote clients, message mode, non-blocking.
        handle = create(name, 0x80003, 8 | 4 | 2 | 1, 1, LIMIT, LIMIT, 0, None)
    else:
        # Anonymous SQOS. The pipe server must not impersonate Hub.
        handle = attach(name, 0xC0000000, 0, None, 3, 0x100000, None)
    if handle in (None, INVALID):
        raise PairError("Откройте сопряжение в приложении и повторите попытку. Канал занят или ещё не создан.")
    try:
        pipe = Channel(handle, listener, (session, sid), cancelled, timeout)
        if listener:
            if ready:
                ready()
            while not connect(handle, None):
                code = c.get_last_error()
                if code == 535:
                    break
                if code != 536:
                    raise PairError("Не удалось открыть локальный канал Windows.")
                pipe.check()
                sleep(.05)
        else:
            _check(mode(handle, c.byref(D(3)), None, None))
        yield pipe
    finally:
        close(handle)


def _receipt(key, nonce):
    return hmac.digest(key.encode(), ("hub-pair-v1:" + nonce).encode(), "sha256").hex()


def receive(role, confirm, store, *, cancelled=lambda: False, timeout=TIMEOUT, ready=None):
    """Call from an app worker. confirm(pid, exe, code) must show a native question.

    store(identity, url, workspace, key) must persist only to app-owned secure
    storage, without automatically activating or sending a prompt. Returns no key.
    """
    with channel(role, listener=True, cancelled=cancelled, timeout=timeout, ready=ready) as pipe:
        peer = pipe.peer()
        nonce = secrets.token_hex(24)
        code = f"{secrets.randbelow(1000000):06d}"
        pipe.send(kind="hello", version=1, role=role, nonce=nonce, code=code)
        if not confirm(*peer, code) or pipe.peer() != peer:
            raise PairError("Сопряжение отменено в приложении.")
        pipe.send(kind="agreed", nonce=nonce)
        offer = pipe.take("offer")
        url, workspace, key = [offer.get(k) for k in ("url", "workspace", "key")]
        if (offer.get("nonce") != nonce or offer.get("role") != role
                or not isinstance(url, str) or not re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}", url)
                or not 1 <= int(url.rsplit(":", 1)[1]) <= 65535
                or not isinstance(workspace, str) or not re.fullmatch("[a-z][a-z0-9_-]{0,47}", workspace)
                or not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9_-]{43}", key)
                or pipe.peer() != peer):
            raise PairError("Недопустимые параметры локального допуска.")
        store(role, url, workspace, key)
        pipe.send(kind="stored", receipt=_receipt(key, nonce))
        if pipe.take("done").get("nonce") != nonce:
            raise PairError("Допуск не подтверждён. Повторите сопряжение.")
        return {"role": role, "url": url, "workspace": workspace}


def issue(role, url, workspace, confirm, commit, *, expected="", cancelled=lambda: False, timeout=TIMEOUT):
    """Hub side. No persistent listener and no SDK endpoint to mint a grant."""
    with channel(role, listener=False, cancelled=cancelled, timeout=timeout) as pipe:
        peer = pipe.peer()
        if expected and Path(expected).suffix.lower() == ".exe" and Path(expected) != Path(peer[1]):
            raise PairError("Процесс не совпал с зарегистрированным EXE. Проверьте путь приложения.")
        hello = pipe.take("hello")
        code, nonce = hello.get("code"), hello.get("nonce")
        if (hello.get("version") != 1 or hello.get("role") != role
                or not isinstance(code, str) or not re.fullmatch("[0-9]{6}", code)
                or not isinstance(nonce, str) or not re.fullmatch("[0-9a-f]{48}", nonce)):
            raise PairError("Проверьте совместимость приложения с сопряжением SDK v1.")
        if not confirm(*peer, code):
            raise PairError("Сопряжение отклонено в Hub.")
        if pipe.take("agreed").get("nonce") != nonce or pipe.peer() != peer:
            raise PairError("Не удалось подтвердить приложение.")
        key = secrets.token_urlsafe(32)
        pipe.send(kind="offer", url=url, workspace=workspace, role=role, key=key, nonce=nonce)
        receipt = pipe.take("stored").get("receipt")
        if (not isinstance(receipt, str) or not hmac.compare_digest(_receipt(key, nonce).encode(), receipt.encode())
                or pipe.peer() != peer):
            raise PairError("Приложение не подтвердило сохранение допуска.")
        commit(key)
        pipe.send(kind="done", nonce=nonce)
