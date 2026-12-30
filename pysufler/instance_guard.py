"""Profile-wide ownership and a user-restricted activation message."""
import ctypes
from hashlib import sha256
import os
from pathlib import Path
import time

from PySide6.QtCore import QLockFile, QObject, QTimer, Qt, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox


_ACTIVATE = b"activate\n"
_ACK = b"ok\n"


def _profile_key(profile):
    path = os.path.normcase(str(Path(profile).resolve()))
    return "PySufler-profile-" + sha256(os.fsencode(path)).hexdigest()[:32]


class _WindowsMutex:
    def __init__(self, name):
        self.name = "Global\\" + name
        self.handle = None
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
        self.kernel.CreateMutexW.restype = ctypes.c_void_p
        self.kernel.CloseHandle.argtypes = (ctypes.c_void_p,)

    def try_lock(self):
        handle = self.kernel.CreateMutexW(None, False, self.name)
        error = ctypes.get_last_error()
        if not handle:
            raise OSError(error, "Не удалось открыть блокировку профиля.")
        if error == 183:  # ERROR_ALREADY_EXISTS
            self.kernel.CloseHandle(handle)
            return False
        self.handle = handle
        return True

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _allow_server_foreground(socket):
    if os.name != "nt":
        return
    descriptor = socket.socketDescriptor()
    if descriptor < 0:
        return
    kernel = ctypes.WinDLL("kernel32")
    identify = kernel.GetNamedPipeServerProcessId
    identify.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
    pid = ctypes.c_ulong()
    if identify(descriptor, ctypes.byref(pid)) and pid.value:
        ctypes.WinDLL("user32").AllowSetForegroundWindow(pid.value)


class InstanceGuard(QObject):
    activated = Signal()

    def __init__(self, profile):
        super().__init__()
        self.profile = Path(profile).resolve()
        self.name = _profile_key(self.profile)
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.setMaxPendingConnections(8)
        self.server.newConnection.connect(self._receive)
        self.mutex = _WindowsMutex(self.name) if os.name == "nt" else None
        self.lock = None if self.mutex else QLockFile(str(self.profile / ".instance.lock"))

    def acquire(self, timeout=7):
        """Return False after the owner acknowledges activation, before creating a backend."""
        if self.lock:
            self.profile.mkdir(parents=True, exist_ok=True)
            self.lock.setStaleLockTime(0)
        until = time.monotonic() + timeout
        while True:
            owned = self.mutex.try_lock() if self.mutex else self.lock.tryLock(0)
            if owned:
                if self.lock:
                    QLocalServer.removeServer(self.name)
                if self.server.listen(self.name):
                    return True
                error = self.server.errorString()
                self.close()
                raise RuntimeError(f"Не удалось открыть канал активации PySufler. {error}")
            if self._activate_owner():
                return False
            if time.monotonic() >= until:
                raise RuntimeError("Профиль уже открыт, но окно пока не ответило. Повторите запуск позднее.")
            time.sleep(.08)

    def try_reserve(self):
        """Hold profile ownership during a read-only migration, without activating a window."""
        return self.mutex.try_lock() if self.mutex else self.lock.tryLock(0)

    def _activate_owner(self):
        socket = QLocalSocket()
        socket.connectToServer(self.name)
        try:
            if not socket.waitForConnected(200):
                return False
            _allow_server_foreground(socket)
            socket.write(_ACTIVATE)
            socket.flush()
            if not socket.canReadLine():
                socket.waitForReadyRead(600)
            return bytes(socket.readLine()) == _ACK
        finally:
            socket.abort()

    def _receive(self):
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            socket.setReadBufferSize(32)
            socket.readyRead.connect(lambda peer=socket: self._dispatch(peer))
            socket.disconnected.connect(socket.deleteLater)
            timer = QTimer(socket)
            timer.setSingleShot(True)
            timer.timeout.connect(socket.abort)
            timer.start(800)
            self._dispatch(socket)

    def _dispatch(self, socket):
        if not socket.canReadLine():
            return
        if bytes(socket.readLine(32)) == _ACTIVATE and not socket.bytesAvailable():
            self.activated.emit()
            socket.write(_ACK)
            socket.flush()
        socket.disconnectFromServer()

    def close(self):
        self.server.close()
        if self.mutex:
            self.mutex.close()
        elif self.lock.isLocked():
            self.lock.unlock()


def show_existing(window):
    if window.isMinimized():
        window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
    window.show()
    window.raise_()
    window.activateWindow()
    if os.name == "nt":
        foreground = ctypes.WinDLL("user32").SetForegroundWindow
        foreground.argtypes = (ctypes.c_void_p,)
        if foreground(int(window.winId())):
            return
    if not window.isActiveWindow():
        QApplication.alert(window, 1500)


def run_desktop(app, profile, factory):
    guard = InstanceGuard(profile)
    try:
        try:
            primary = guard.acquire()
        except (OSError, RuntimeError) as exc:
            QMessageBox.warning(None, "PySufler", str(exc))
            return 2
        if not primary:
            return 0
        window = factory()
        if window is None:
            return 0
        guard.activated.connect(lambda: show_existing(window))
        window.show()
        return app.exec()
    finally:
        guard.close()
