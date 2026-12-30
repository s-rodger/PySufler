"""Windows process-scoped WASAPI capture through the native COM interfaces."""
import ctypes as C
from ctypes import wintypes as W
from contextlib import contextmanager
import os
from pathlib import PureWindowsPath
import sys
import threading
import time
from uuid import UUID

import numpy as np

BUILD = 20348
RATE = 48000
CHANNELS = 2
HANDLE = C.c_void_p
GUID = C.c_ubyte * 16
HRESULT = C.c_long
UINT = C.c_uint32
WAIT_TIMEOUT = 258
INVALID_HANDLE = C.c_void_p(-1).value

APPLICATIONS = {
    "ms-teams.exe": "Microsoft Teams", "teams.exe": "Microsoft Teams",
    "dion.exe": "DION", "zoom.exe": "Zoom", "trueconf.exe": "TrueConf",
    "tolk.exe": "Контур.Толк", "telemost.exe": "Яндекс Телемост",
    "mts-link.exe": "МТС Линк", "discord.exe": "Discord",
    "chrome.exe": "Google Chrome", "msedge.exe": "Microsoft Edge",
    "firefox.exe": "Firefox", "browser.exe": "Яндекс Браузер",
    "opera.exe": "Opera", "brave.exe": "Brave", "vivaldi.exe": "Vivaldi",
}
BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "browser.exe",
            "opera.exe", "brave.exe", "vivaldi.exe"}


class _ProcessEntry(C.Structure):
    _fields_ = [("size", UINT), ("usage", UINT), ("pid", UINT),
                ("heap", C.c_size_t), ("module", UINT), ("threads", UINT),
                ("parent", UINT), ("priority", W.LONG), ("flags", UINT),
                ("exe", W.WCHAR * 260)]


class _ActivationParams(C.Structure):
    _fields_ = [("kind", UINT), ("pid", UINT), ("mode", UINT)]


class _Blob(C.Structure):
    _fields_ = [("size", UINT), ("data", HANDLE)]


class _Variant(C.Structure):
    _fields_ = [("kind", W.WORD), ("reserved", W.WORD * 3), ("blob", _Blob)]


class _Format(C.Structure):
    _pack_ = 1
    _fields_ = [("tag", W.WORD), ("channels", W.WORD), ("rate", UINT), ("bytes_sec", UINT),
                ("alignment", W.WORD), ("bits", W.WORD), ("extra", W.WORD)]


def supported():
    return sys.platform == "win32" and sys.getwindowsversion().build >= BUILD


def _guid(text):
    return GUID.from_buffer_copy(UUID(text).bytes_le)


def _check(hr):
    if hr < 0:
        raise OSError(f"WASAPI HRESULT 0x{hr & 0xffffffff:08X}")


def _api(dll, name, result, *args):
    method = getattr(dll, name)
    method.restype, method.argtypes = result, args
    return method


def _call(obj, index, result, args, *values):
    table = C.cast(obj, C.POINTER(C.POINTER(HANDLE))).contents
    return C.WINFUNCTYPE(result, HANDLE, *args)(table[index])(obj, *values)


def _release(obj):
    if obj:
        _call(obj, 2, UINT, ())


@contextmanager
def _com():
    ole = C.OleDLL("ole32")
    init = ole.CoInitializeEx(None, 0)
    try:
        yield ole
    finally:
        if init in (0, 1):
            ole.CoUninitialize()


def _processes():
    kernel = C.WinDLL("kernel32", use_last_error=True)
    snapshot = _api(kernel, "CreateToolhelp32Snapshot", HANDLE, UINT, UINT)(2, 0)
    if snapshot == INVALID_HANDLE:
        raise C.WinError(C.get_last_error())
    rows = {}
    row = _ProcessEntry()
    row.size = C.sizeof(row)
    first = _api(kernel, "Process32FirstW", W.BOOL, HANDLE, C.POINTER(_ProcessEntry))
    next_entry = _api(kernel, "Process32NextW", W.BOOL, HANDLE, C.POINTER(_ProcessEntry))
    try:
        ok = first(snapshot, C.byref(row))
        while ok:
            rows[row.pid] = (row.parent, row.exe)
            ok = next_entry(snapshot, C.byref(row))
    finally:
        _close_handle(snapshot)
    return rows


def _close_handle(handle):
    _api(C.WinDLL("kernel32"), "CloseHandle", W.BOOL, HANDLE)(handle)


def _open_process(pid):
    kernel = C.WinDLL("kernel32", use_last_error=True)
    handle = _api(kernel, "OpenProcess", HANDLE, UINT, W.BOOL, UINT)(0x101000, False, pid)
    if not handle:
        raise C.WinError(C.get_last_error())
    return handle


def _creation(handle):
    kernel = C.WinDLL("kernel32", use_last_error=True)
    fields = [W.FILETIME() for _ in range(4)]
    if not _api(kernel, "GetProcessTimes", W.BOOL, HANDLE, *[C.POINTER(W.FILETIME)] * 4)(
            handle, *map(C.byref, fields)):
        raise C.WinError(C.get_last_error())
    created = fields[0]
    return (created.dwHighDateTime << 32) | created.dwLowDateTime


def _alive(handle):
    return _api(C.WinDLL("kernel32"), "WaitForSingleObject", UINT, HANDLE, UINT)(handle, 0) == WAIT_TIMEOUT


def _ancestors(pid, rows):
    seen = {pid}
    while pid in rows:
        pid = rows[pid][0]
        if not pid or pid in seen:
            break
        seen.add(pid)
    return seen


def _sessions(ole):
    enumerator = HANDLE()
    _check(ole.CoCreateInstance(C.byref(_guid("BCDE0395-E52F-467C-8E3D-C4579291692E")), None, 1,
                                 C.byref(_guid("A95664D2-9614-4F35-A746-DE8DB63617E6")),
                                 C.byref(enumerator)))
    devices = HANDLE()
    try:
        _check(_call(enumerator, 3, HRESULT, (UINT, UINT, C.POINTER(HANDLE)), 0, 1, C.byref(devices)))
        count = UINT()
        _check(_call(devices, 3, HRESULT, (C.POINTER(UINT),), C.byref(count)))
        active = {}
        for index in range(count.value):
            device = HANDLE()
            if _call(devices, 4, HRESULT, (UINT, C.POINTER(HANDLE)), index, C.byref(device)) >= 0:
                try:
                    _device_sessions(device, active)
                except OSError:
                    # A device can disappear while Windows enumerates sessions.
                    continue
                finally:
                    _release(device)
        return active
    finally:
        _release(devices)
        _release(enumerator)


def _device_sessions(device, active):
    manager, sessions = HANDLE(), HANDLE()
    try:
        iid = _guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
        if _call(device, 3, HRESULT, (C.POINTER(GUID), UINT, HANDLE, C.POINTER(HANDLE)),
                 C.byref(iid), 1, None, C.byref(manager)) < 0:
            return
        _check(_call(manager, 5, HRESULT, (C.POINTER(HANDLE),), C.byref(sessions)))
        count = C.c_int()
        _check(_call(sessions, 3, HRESULT, (C.POINTER(C.c_int),), C.byref(count)))
        for index in range(min(count.value, 1024)):
            control, extended = HANDLE(), HANDLE()
            try:
                iid = _guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
                if (_call(sessions, 4, HRESULT, (C.c_int, C.POINTER(HANDLE)), index, C.byref(control)) < 0
                        or _call(control, 0, HRESULT, (C.POINTER(GUID), C.POINTER(HANDLE)),
                                 C.byref(iid), C.byref(extended)) < 0):
                    continue
                pid, state = UINT(), UINT()
                if (_call(extended, 14, HRESULT, (C.POINTER(UINT),), C.byref(pid)) >= 0
                        and _call(control, 3, HRESULT, (C.POINTER(UINT),), C.byref(state)) >= 0
                        and pid.value and state.value != 2):
                    active[pid.value] = active.get(pid.value, False) or state.value == 1
            finally:
                _release(extended)
                _release(control)
    finally:
        _release(sessions)
        _release(manager)


def _root(pid, rows):
    while pid in rows:
        parent, name = rows[pid]
        if not parent or parent == pid or parent not in rows or rows[parent][1].casefold() != name.casefold():
            break
        # A reused parent PID can be newer than its apparent child.
        try:
            if _identity(parent) >= _identity(pid):
                break
        except OSError:
            break
        pid = parent
    return pid


def _identity(pid):
    handle = _open_process(pid)
    try:
        if not _alive(handle):
            raise OSError("Процесс завершён.")
        return _creation(handle)
    finally:
        _close_handle(handle)


def discover():
    if not supported():
        return []
    rows = _processes()
    with _com() as ole:
        sessions = _sessions(ole)
    current_tree = _ancestors(os.getpid(), rows)
    roots = {}
    for pid, on in sessions.items():
        root = _root(pid, rows)
        roots[root] = roots.get(root, False) or on
    # Include recognizable clients before they open an audio session.
    for pid, (_, exe) in rows.items():
        if exe.casefold() in APPLICATIONS:
            roots.setdefault(_root(pid, rows), False)
    result = []
    for pid, on in roots.items():
        if pid not in rows or pid in current_tree or os.getpid() in _ancestors(pid, rows):
            continue
        exe = rows[pid][1]
        try:
            created = _identity(pid)
        except OSError:
            continue
        name = APPLICATIONS.get(exe.casefold(), PureWindowsPath(exe).stem)
        browser = exe.casefold() in BROWSERS
        result.append(dict(id=f"{pid}:{created}", name=name, pid=pid, active=on,
                           browser=browser, conference=exe.casefold() in APPLICATIONS and not browser))
    return sorted(result, key=lambda row: (not row["active"], row["name"].casefold(), row["pid"]))[:128]


def _target(source):
    try:
        pid, created = map(int, source.split(":"))
    except (AttributeError, ValueError):
        raise RuntimeError("Выберите приложение из списка источников.") from None
    if not 0 < pid < 2**32 or created <= 0:
        raise RuntimeError("Выберите приложение из списка источников.")
    rows = _processes()
    if pid in _ancestors(os.getpid(), rows) or os.getpid() in _ancestors(pid, rows):
        raise RuntimeError("Нельзя выбрать PySufler или связанный с ним процесс.")
    handle = _open_process(pid)
    try:
        if not _alive(handle) or _creation(handle) != created:
            raise RuntimeError("Приложение завершилось. Обновите список источников.")
    except Exception:
        _close_handle(handle)
        raise
    return pid, handle


_callbacks = {}


def _completion(event):
    """Pin the agile callback while the activation operation owns COM references."""
    iid_list = [bytes(_guid(s)) for s in ("00000000-0000-0000-C000-000000000046",
                "94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90", "41D949AB-9862-444A-80F6-C261334DA5EB")]
    references = 1

    def addref(_):
        nonlocal references
        references += 1
        return references

    def release(this):
        nonlocal references
        references -= 1
        if not references:
            # Keep the trampoline alive until native Release has returned.
            cleanup = threading.Timer(.2, _callbacks.pop, args=(this, None))
            cleanup.daemon = True
            cleanup.start()
        return references

    def query(this, iid, out):
        out[0] = None
        if C.string_at(iid, 16) not in iid_list:
            return -2147467262  # E_NOINTERFACE
        addref(this)
        out[0] = this
        return 0

    def done(_, operation):
        event.set()
        return 0

    functions = (C.WINFUNCTYPE(HRESULT, HANDLE, HANDLE, C.POINTER(HANDLE))(query),
                 C.WINFUNCTYPE(UINT, HANDLE)(addref), C.WINFUNCTYPE(UINT, HANDLE)(release),
                 C.WINFUNCTYPE(HRESULT, HANDLE, HANDLE)(done))
    table = (HANDLE * len(functions))(*(C.cast(item, HANDLE) for item in functions))
    instance = (HANDLE * 1)(C.cast(table, HANDLE))
    pointer = C.addressof(instance)
    _callbacks[pointer] = (instance, table, functions)
    return pointer, release


def _client(pid):
    params = _ActivationParams(1, pid, 0)  # AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK, INCLUDE_TARGET_PROCESS_TREE
    prop = _Variant(65, (W.WORD * 3)(), _Blob(C.sizeof(params), C.addressof(params)))
    iid = _guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2")
    operation, client = HANDLE(), HANDLE()
    event = threading.Event()
    pointer, release = _completion(event)
    activate = _api(C.WinDLL("mmdevapi"), "ActivateAudioInterfaceAsync", HRESULT,
                    W.LPCWSTR, C.POINTER(GUID), C.POINTER(_Variant), HANDLE, C.POINTER(HANDLE))
    try:
        _check(activate("VAD\\Process_Loopback", C.byref(iid), C.byref(prop), pointer, C.byref(operation)))
        if not event.wait(4):
            raise RuntimeError("Windows не открыл процессный аудиопоток вовремя.")
        result = HRESULT()
        _check(_call(operation, 3, HRESULT, (C.POINTER(HRESULT), C.POINTER(HANDLE)),
                     C.byref(result), C.byref(client)))
        _check(result.value)
        return client
    finally:
        _release(operation)
        release(pointer)


def capture(source, stop, ready, deliver):
    """Run on a worker. Signal ready only after the selected Windows stream starts."""
    if not supported():
        raise RuntimeError("Захват приложения требует Windows 10 build 20348 или новее.")
    pid, process = _target(source)
    try:
        with _com():
            client = _client(pid)
            reader = HANDLE()
            started = False
            try:
                fmt = _Format(1, CHANNELS, RATE, RATE * CHANNELS * 2, CHANNELS * 2, 16, 0)
                _check(_call(client, 3, HRESULT, (UINT, UINT, C.c_int64, C.c_int64, C.POINTER(_Format), HANDLE),
                             0, 0x88020000, 0, 0, C.byref(fmt), None))
                iid = _guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317")
                _check(_call(client, 14, HRESULT, (C.POINTER(GUID), C.POINTER(HANDLE)), C.byref(iid), C.byref(reader)))
                _check(_call(client, 10, HRESULT, ()))
                started = True
                ready()
                _read_packets(reader, process, stop, deliver)
            finally:
                if started:
                    _call(client, 11, HRESULT, ())
                _release(reader)
                _release(client)
    finally:
        _close_handle(process)


def _read_packets(reader, process, stop, deliver):
    next_size, frames, flags = UINT(), UINT(), UINT()
    data = HANDLE()
    counter, ticks = C.c_uint64(), C.c_uint64()
    get_args = (C.POINTER(HANDLE), C.POINTER(UINT), C.POINTER(UINT),
                C.POINTER(C.c_uint64), C.POINTER(C.c_uint64))
    while not stop.is_set():
        _check(_call(reader, 5, HRESULT, (C.POINTER(UINT),), C.byref(next_size)))
        if not next_size.value:
            if not _alive(process):
                raise RuntimeError("Выбранное приложение завершилось.")
            stop.wait(.01)
            continue
        hr = _call(reader, 3, HRESULT, get_args, C.byref(data), C.byref(frames),
                   C.byref(flags), C.byref(counter), C.byref(ticks))
        _check(hr)
        if not frames.value:
            stop.wait(.01)
            continue
        try:
            shape = (frames.value, CHANNELS)
            pcm = (np.zeros(shape, dtype=np.int16) if flags.value & 2 else
                   np.frombuffer(C.string_at(data, frames.value * CHANNELS * 2), dtype=np.int16).reshape(shape))
        finally:
            _check(_call(reader, 4, HRESULT, (UINT,), frames.value))
        now = time.monotonic()
        end = ticks.value / 10_000_000 + frames.value / RATE
        deliver(pcm, end if not flags.value & 4 and abs(now - end) < 2 else now)
        if not _alive(process):
            raise RuntimeError("Выбранное приложение завершилось.")
