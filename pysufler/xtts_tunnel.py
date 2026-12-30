"""A user-started, loopback-only Windows OpenSSH forward for the home voice engine."""
import ctypes
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import threading
import time

import httpx

from .meeting_store import atomic_json

HOST, PORT = "127.0.0.1", 8019
ROOT = f"http://{HOST}:{PORT}"
OWNER_URL = ROOT + "/tts"
DEMO_URL = ROOT + "/v1/audio/speech"
SSH_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")


def connection_settings(alias, port):
    if not isinstance(alias, str) or not SSH_ALIAS.fullmatch(alias):
        raise ValueError("Введите имя профиля Host из конфигурации OpenSSH.")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Укажите порт XTTS от 1 до 65535.")
    return {"alias": alias, "port": port}


def socket_owner(client_port=None):
    """Match the server side of this exact IPv4 connection, or the listening socket."""
    if os.name != "nt":
        return None
    get_table = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    size = ctypes.c_uint32(0)
    # TCP_TABLE_OWNER_PID_ALL, MIB_TCPTABLE_OWNER_PID + 6 DWORD per connection.
    buffer = None
    for _ in range(4):
        result = get_table(buffer, ctypes.byref(size), False, socket.AF_INET, 5, 0)
        if result == 0 and buffer is not None:
            break
        if result != 122 or not 4 <= size.value <= 16 * 1024 * 1024:
            return None
        buffer = ctypes.create_string_buffer(size.value)
    else:
        return None
    count, = struct.unpack_from("<I", buffer)
    local = socket.inet_aton(HOST)
    for i in range(count):
        state, addr, port, peer, other, pid = struct.unpack_from("<I4sI4sII", buffer, 4+i*24)
        if addr != local or port != socket.htons(PORT):
            continue
        if client_port is None and state == 2:
            return pid
        if client_port is not None and state == 5 and peer == local and other == socket.htons(client_port):
            return pid
    return None


def start_ssh(alias, port):
    connection_settings(alias, port)
    if os.name != "nt":
        raise ValueError("Управление SSH доступно в Windows.")
    executable = Path(os.environ.get("SystemRoot",r"C:\Windows")) / "System32/OpenSSH/ssh.exe"
    if not executable.is_file():
        raise ValueError("Установите компонент Windows «Клиент OpenSSH».")
    args = [str(executable), "-N", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "ForwardAgent=no",
            "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=4",
            "-o", "ConnectTimeout=10", "-o", "NumberOfPasswordPrompts=1", "-o", "ControlPath=none",
            "-o", "PermitLocalCommand=no", "-L", f"{HOST}:{PORT}:{HOST}:{port}", alias]
    env = os.environ.copy()
    # OpenSSH uses the agent and prompts via native askpass, or its own terminal.
    askpass = Path(env.get("SSH_ASKPASS", ""))
    if askpass.is_absolute() and askpass.is_file():
        env["SSH_ASKPASS_REQUIRE"] = "force"
        env.setdefault("DISPLAY", "localhost:0")
        options = dict(creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        env["SSH_ASKPASS_REQUIRE"] = "never"
        options = dict(creationflags=subprocess.CREATE_NEW_CONSOLE)
    return subprocess.Popen(args, env=env, **options)


def health():
    """Fetch only documented, non-sensitive fields. Never expose a raw server error to Qt."""
    with httpx.Client(timeout=3, follow_redirects=False, trust_env=False) as client:
        response = client.get(ROOT + "/health")
        response.raise_for_status()
        data = response.json()
        if (not isinstance(data, dict) or data.get("model") != "xtts-v2"
                or data.get("sample_rate") != 24000 or data.get("language") != "ru"):
            raise ValueError("Ответ сервиса не соответствует XTTS-v2.")
        if data.get("status") == "loading":
            return {"state":"loading", "message":"Загружается модель XTTS-v2…"}
        if data.get("status") != "ready" or data.get("loaded") is not True:
            raise ValueError("Не удалось загрузить модель XTTS-v2.")
        formats = data.get("formats") or []
        if not isinstance(formats, list) or "wav" not in formats:
            raise ValueError("XTTS не подтвердил формат WAV.")
        voices = client.get(ROOT + "/v1/audio/voices")
        voices.raise_for_status()
        rows = voices.json().get("data", [])
    waiting = data.get("waiting", 0)
    return {"state":"online", "message":"XTTS-v2 готов", "device":"GPU" if data.get("device")=="cuda" else "CPU",
            "pcm":"pcm" in formats, "busy":data.get("active") is True,
            "waiting":max(0, waiting) if type(waiting) is int else 0,
            "voices":[v["id"] for v in rows if isinstance(v, dict) and isinstance(v.get("id"), str)
                      and SSH_ALIAS.fullmatch(v["id"])]}


class HomeTunnel:
    """Own only the SSH process we launched. Never trust a third-party localhost listener."""
    def __init__(self, path=None):
        self._lock = threading.RLock()
        self._proc = None
        self._generation = 0
        self._probing = False
        self._info = {"state":"offline", "message":"Туннель отключён"}
        self._path = path
        self._settings = {"alias": "", "port": PORT}
        if path is not None:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self._settings = connection_settings(data["alias"], data["port"])
            except (OSError, ValueError, TypeError, KeyError):
                pass

    def configure(self, alias, port):
        settings = connection_settings(alias, port)
        with self._lock:
            status = self.snapshot()
            if status["checking"] or status["managed"]:
                raise ValueError("Сначала отключите SSH-туннель.")
            if self._path is not None:
                atomic_json(self._path, settings)
            self._settings = settings

    def snapshot(self):
        with self._lock:
            if self._proc is not None and self._proc.poll() is not None:
                self._proc = None
                self._generation += 1
                self._probing = False
                self._info = {"state":"error", "message":"SSH завершён. Проверьте сеть, профиль OpenSSH и авторизацию."}
            return {**self._info, "managed":self._proc is not None, "checking":self._probing,
                    **self._settings}

    def disconnect(self):
        with self._lock:
            self._generation += 1
            self._probing = False
            proc, self._proc = self._proc, None
            self._info = {"state":"offline", "message":"Туннель отключён"}
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def check(self, *, connect=False):
        with self._lock:
            self.snapshot()
            if self._probing:
                return
            self._generation += 1
            generation = self._generation
            self._probing = True
            if self._proc is None:
                self._info = {"state":"connecting", "message":"Ожидаю вход в OpenSSH…" if connect else "Проверяю порт…"}
        threading.Thread(target=self._probe, args=(generation,connect), daemon=True).start()

    def _probe(self, generation, connect):
        try:
            with self._lock:
                if generation != self._generation:
                    return
                proc = self._proc
                settings = self._settings
            if proc is None:
                if socket_owner() is not None:
                    raise ValueError("Порт 8019 занят. Закройте внешний туннель и подключитесь в PySufler.")
                if not connect:
                    raise ValueError("Для проверки подключите SSH-туннель.")
                proc = start_ssh(**settings)
                with self._lock:
                    if generation != self._generation:
                        proc.terminate()
                        return
                    self._proc = proc
                deadline = time.monotonic() + 150
                while proc.poll() is None and socket_owner() != proc.pid:
                    if time.monotonic() > deadline:
                        proc.terminate()
                        raise ValueError("Время входа в OpenSSH истекло.")
                    time.sleep(.2)
            if proc.poll() is not None or socket_owner() != proc.pid:
                raise ValueError("Не удалось открыть туннель. Проверьте профиль OpenSSH и авторизацию.")
            result = health()
        except ValueError as exc:
            result = {"state":"error","message":str(exc) if type(exc) is ValueError else "Некорректный ответ XTTS."}
        except Exception:
            result = {"state":"error","message":"XTTS недоступен. Проверьте SSH и состояние сервера."}
        with self._lock:
            if generation == self._generation:
                self._info, self._probing = result, False

    def require(self, pcm=False):
        with self._lock:
            status = self.snapshot()
            if (not status["managed"] or status["state"] != "online"
                    or socket_owner() != self._proc.pid):
                raise ValueError("Подключите XTTS через SSH в разделе «Голос и TTS».")
            if pcm and not status.get("pcm"):
                raise ValueError("Сервер не подтвердил поддержку PCM. Выберите WAV.")
            return self._proc

    def guard(self, pcm=False):
        """Check the accepted connection before sending any HTTP request bytes."""
        proc = self.require(pcm)
        confirmed = False

        async def verify(event, info):
            nonlocal confirmed
            if event == "connection.connect_tcp.complete":
                stream = info["return_value"]
                addr = stream.get_extra_info("client_addr")
                confirmed = (addr and addr[0] == HOST and self.require(pcm) is proc
                             and socket_owner(addr[1]) == proc.pid and proc.poll() is None)
                if not confirmed:
                    raise ValueError("Соединение не принадлежит SSH-туннелю. Отправка остановлена.")
            elif event.endswith("send_request_headers.started") and not confirmed:
                raise ValueError("Не удалось проверить SSH-соединение.")
        return verify
