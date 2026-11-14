"""Low-level keyboard/mouse hooks (WH_KEYBOARD_LL / WH_MOUSE_LL), shared by every plugin.

The hooks live in a small helper PROCESS (core/input_helper.py), not in the app: a low-level hook is called for every
mouse move and Windows waits for the answer, and inside the app that answer needs the Python GIL, which the UI and
the camera often hold. That made the mouse stutter in games. The helper only sends key/click/wheel events to the app
(with a short time limit: when the app is slow the event just passes through) and answers mouse moves by itself.
If the helper cannot run, the service falls back to hooks inside the app (PCHUB_HOOKS_IN_PROCESS=1 forces that).

Callbacks run on a background thread and MUST be fast (no UI work: emit a Qt signal instead). A callback returning
True swallows the event. Events injected by PC Hub itself carry PCHUB_SIGNATURE in dwExtraInfo and are not delivered
to callbacks at all, so plugins never see their own input.
"""
import ctypes
import os
import subprocess
import threading
import time
from multiprocessing.connection import Listener

from pchub.core.input_constants import (LLKHF_INJECTED, LLMHF_INJECTED, PCHUB_SIGNATURE, WM_KEYDOWN, WM_KEYUP,  # noqa: F401
                                        WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP, WM_MOUSEHWHEEL,
                                        WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_RBUTTONDOWN, WM_RBUTTONUP, WM_SYSKEYDOWN,
                                        WM_SYSKEYUP, WM_XBUTTONDOWN, WM_XBUTTONUP)
from pchub.core.logger import getLogger
from pchub.core.paths import executableCommand, isWindows

log = getLogger("hooks")

HELPER_START_TIMEOUT = 8.0      # seconds to wait for the helper process to connect
HELPER_READY_TIMEOUT = 3.0


def defaultHelperCommand(port):
    command, arguments = executableCommand(["--input-helper", str(port)])
    return [command] + arguments


class KeyEvent:
    __slots__ = ("virtualKey", "scanCode", "isDown", "injected", "fromPCHub", "timestamp")

    def __init__(self, virtualKey, scanCode, isDown, injected=False, fromPCHub=False, timestamp=None):
        self.virtualKey = virtualKey
        self.scanCode = scanCode
        self.isDown = isDown
        self.injected = injected
        self.fromPCHub = fromPCHub
        self.timestamp = time.monotonic() if timestamp is None else timestamp


class MouseEvent:
    __slots__ = ("message", "x", "y", "wheelDelta", "button", "isDown", "injected", "fromPCHub", "timestamp")

    def __init__(self, message, x, y, wheelDelta=0, injected=False, fromPCHub=False, timestamp=None):
        self.message = message
        self.x = x
        self.y = y
        self.wheelDelta = wheelDelta
        self.injected = injected
        self.fromPCHub = fromPCHub
        self.timestamp = time.monotonic() if timestamp is None else timestamp
        self.button, self.isDown = {
            WM_LBUTTONDOWN: ("left", True), WM_LBUTTONUP: ("left", False),
            WM_RBUTTONDOWN: ("right", True), WM_RBUTTONUP: ("right", False),
            WM_MBUTTONDOWN: ("middle", True), WM_MBUTTONUP: ("middle", False),
            WM_XBUTTONDOWN: ("x", True), WM_XBUTTONUP: ("x", False),
        }.get(message, (None, False))


class HookService:
    def __init__(self, platformOk=isWindows):
        self.keyboardSubscribers = {}
        self.mouseSubscribers = {}
        self.moveSubscribers = set()
        self.lock = threading.Lock()
        self.available = platformOk
        self.lastRealInput = 0.0
        self.useHelper = os.environ.get("PCHUB_HOOKS_IN_PROCESS") != "1"
        self.helperCommand = defaultHelperCommand       # callable(port) -> argv list (tests replace it)
        self.inProcess = False
        # helper process mode
        self.process = None
        self.connection = None
        self.sendLock = threading.Lock()
        self.generation = 0
        self.stopping = False
        self.readyEvent = threading.Event()
        self.helperFailures = []
        # in-app fallback mode
        self.thread = None
        self.threadId = None
        self.installedHooks = (False, False)
        self.lastFailureLogAt = 0.0

    # subscriptions --------------------------------------------------------
    def subscribe(self, name, keyboardCallback=None, mouseCallback=None, wantsMoves=False):
        """Subscribing again with the same name replaces both callbacks (None = not interested).
        Mouse movement is only delivered to subscribers that ask for it (wantsMoves): every other subscriber gets
        clicks/wheel only, so ordinary use never sends the 1000 Hz mouse moves anywhere."""
        with self.lock:
            self.keyboardSubscribers.pop(name, None)
            self.mouseSubscribers.pop(name, None)
            self.moveSubscribers.discard(name)
            if keyboardCallback:
                self.keyboardSubscribers[name] = keyboardCallback
            if mouseCallback:
                self.mouseSubscribers[name] = mouseCallback
                if wantsMoves:
                    self.moveSubscribers.add(name)
        self._apply()

    def _neededHooks(self):
        return (bool(self.keyboardSubscribers), bool(self.mouseSubscribers))

    def _config(self):
        return (bool(self.keyboardSubscribers), bool(self.mouseSubscribers), bool(self.moveSubscribers))

    def unsubscribe(self, name):
        with self.lock:
            self.keyboardSubscribers.pop(name, None)
            self.mouseSubscribers.pop(name, None)
            self.moveSubscribers.discard(name)
        self._apply()

    def _apply(self):
        """Brings the hooks in line with the subscribers."""
        if not any(self._neededHooks()):
            self._stop()
        elif self.isActive():
            if self.inProcess:
                if self._neededHooks() != self.installedHooks:
                    self._stop()
                    self._ensureRunning()
            else:
                self._sendConfig()
        else:
            self._ensureRunning()

    def isActive(self):
        if self.inProcess:
            return self.thread is not None and self.thread.is_alive()
        return self.connection is not None and self.process is not None and self.process.poll() is None

    # dispatch (also used by tests) -----------------------------------------
    def dispatchKey(self, event):
        if not event.injected:
            self.lastRealInput = event.timestamp
        blocked = False
        for callback in list(self.keyboardSubscribers.values()):
            try:
                if callback(event):
                    blocked = True
            except Exception:
                log.exception("Keyboard hook subscriber failed")
        return blocked

    def dispatchMouse(self, event):
        if not event.injected:
            self.lastRealInput = event.timestamp
        blocked = False
        subscribers = self.mouseSubscribers
        if event.message == WM_MOUSEMOVE:
            subscribers = {name: callback for name, callback in subscribers.items() if name in self.moveSubscribers}
        for callback in list(subscribers.values()):
            try:
                if callback(event):
                    blocked = True
            except Exception:
                log.exception("Mouse hook subscriber failed")
        return blocked

    # helper process ---------------------------------------------------------
    def _ensureRunning(self):
        if not self.available or self.isActive() or not any(self._neededHooks()):
            return
        self.lastRealInput = max(self.lastRealInput, time.monotonic())     # somebody is using the PC right now
        if self.useHelper and self._startHelper():
            return
        self._startInProcess()

    def _startHelper(self):
        key = os.urandom(16)
        try:
            listener = Listener(("127.0.0.1", 0), authkey=key)
            environment = dict(os.environ, PCHUB_HELPER_KEY=key.hex())
            process = subprocess.Popen(self.helperCommand(listener.address[1]), env=environment, close_fds=True,
                                       creationflags=0x08000000 if isWindows else 0)      # CREATE_NO_WINDOW
        except Exception:
            log.exception("Could not start the input helper")
            return False
        accepted = []

        def accept():
            try:
                accepted.append(listener.accept())
            except Exception:
                pass

        acceptThread = threading.Thread(target=accept, name="pchub-hook-accept", daemon=True)
        acceptThread.start()
        acceptThread.join(HELPER_START_TIMEOUT)
        if not accepted:
            log.error("The input helper did not connect")
            process.kill()
            listener.close()
            return False
        listener.close()
        self.generation += 1
        generation = self.generation
        self.stopping = False
        self.process = process
        self.connection = accepted[0]
        self.inProcess = False
        self.readyEvent.clear()
        threading.Thread(target=self._readLoop, args=(accepted[0], generation), name="pchub-hook-reader",
                         daemon=True).start()
        self._sendConfig()
        self.readyEvent.wait(HELPER_READY_TIMEOUT)
        return True

    def _send(self, message):
        connection = self.connection
        if connection is None:
            return False
        try:
            with self.sendLock:
                connection.send(message)
            return True
        except (OSError, EOFError, ValueError):
            return False

    def _sendConfig(self):
        self._send(("cfg",) + self._config())

    def _readLoop(self, connection, generation):
        try:
            while True:
                message = connection.recv()
                kind = message[0]
                if kind == "k":
                    _, eventId, virtualKey, scanCode, isDown, injected, timestamp = message
                    blocked = self.dispatchKey(KeyEvent(virtualKey, scanCode, isDown, injected, False, timestamp))
                    self._send(("r", eventId, bool(blocked)))
                elif kind == "m":
                    _, eventId, mouseMessage, x, y, wheel, injected, button, timestamp = message
                    event = MouseEvent(mouseMessage, x, y, wheel, injected, False, timestamp)
                    if button:
                        event.button = button
                    self._send(("r", eventId, bool(self.dispatchMouse(event))))
                elif kind == "mv":
                    _, x, y, injected, timestamp = message
                    self.dispatchMouse(MouseEvent(WM_MOUSEMOVE, x, y, 0, injected, False, timestamp))
                elif kind == "t":
                    self.lastRealInput = max(self.lastRealInput, message[1])
                elif kind == "ready":
                    self.readyEvent.set()
        except (EOFError, OSError):
            pass
        except Exception:
            log.exception("The input helper reader failed")
        self._helperLost(generation)

    def _helperLost(self, generation):
        if generation != self.generation or self.stopping:
            return
        log.warning("The input helper stopped")
        self._dropHelper()
        if not any(self._neededHooks()):
            return
        now = time.monotonic()
        self.helperFailures = [stamp for stamp in self.helperFailures if now - stamp < 60] + [now]
        if len(self.helperFailures) >= 3:
            log.error("The input helper keeps failing: hooks now run inside the app")
            self.useHelper = False
        self._ensureRunning()

    def _dropHelper(self):
        connection, process = self.connection, self.process
        self.connection = None
        self.process = None
        for resource in (connection,):
            try:
                if resource is not None:
                    resource.close()
            except Exception:
                pass
        if process is not None and process.poll() is None:
            try:
                process.wait(1)
            except Exception:
                process.kill()

    def _stop(self):
        if self.inProcess:
            if self.isActive() and self.threadId:
                ctypes.windll.user32.PostThreadMessageW(self.threadId, 0x0012, 0, 0)
                self.thread.join(2)
            self.thread = None
            self.threadId = None
            self.installedHooks = (False, False)
            self.inProcess = False
            return
        if self.connection is None and self.process is None:
            return
        self.stopping = True
        self._send(("quit",))
        self._dropHelper()

    def shutdown(self):
        with self.lock:
            self.keyboardSubscribers.clear()
            self.mouseSubscribers.clear()
            self.moveSubscribers.clear()
        self._stop()

    # fallback: hooks inside the app ----------------------------------------------
    def _startInProcess(self):
        if not isWindows:
            return
        self.inProcess = True
        readyEvent = threading.Event()
        self._inProcessReady = readyEvent
        self.thread = threading.Thread(target=self._run, name="pchub-input-hooks", daemon=True)
        self.thread.start()
        readyEvent.wait(2)

    def _hookFailed(self, kind):
        now = time.monotonic()
        if now - self.lastFailureLogAt > 60:
            self.lastFailureLogAt = now
            log.exception("The %s hook failed", kind)

    def _run(self):
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ULONG_PTR = ctypes.c_size_t

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

        LRESULT = ctypes.c_ssize_t
        HookProc = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HookProc, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        keyboardStructPointer = ctypes.POINTER(KBDLLHOOKSTRUCT)
        monotonic = time.monotonic
        mouseStructPointer = ctypes.POINTER(MSLLHOOKSTRUCT)
        callNext = user32.CallNextHookEx

        def keyboardProc(nCode, wParam, lParam):
            try:
                if nCode == 0:
                    data = ctypes.cast(lParam, keyboardStructPointer).contents
                    event = KeyEvent(data.vkCode, data.scanCode, wParam in (WM_KEYDOWN, WM_SYSKEYDOWN),
                                     bool(data.flags & LLKHF_INJECTED), data.dwExtraInfo == PCHUB_SIGNATURE)
                    if self.dispatchKey(event):
                        return 1
            except Exception:
                self._hookFailed("keyboard")
            return callNext(None, nCode, wParam, lParam)

        def mouseProc(nCode, wParam, lParam):
            try:
                if wParam == WM_MOUSEMOVE and nCode == 0 and not self.moveSubscribers:
                    # fast path: nobody wants movement, just remember that a real person moved the mouse
                    if not ctypes.cast(lParam, mouseStructPointer).contents.flags & LLMHF_INJECTED:
                        self.lastRealInput = monotonic()
                elif nCode == 0:
                    data = ctypes.cast(lParam, mouseStructPointer).contents
                    wheel = ctypes.c_short((data.mouseData >> 16) & 0xFFFF).value if wParam in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL) else 0
                    event = MouseEvent(wParam, data.pt.x, data.pt.y, wheel, bool(data.flags & LLMHF_INJECTED),
                                       data.dwExtraInfo == PCHUB_SIGNATURE)
                    if wParam in (WM_XBUTTONDOWN, WM_XBUTTONUP):
                        event.button = "x1" if (data.mouseData >> 16) == 1 else "x2"
                    if self.dispatchMouse(event):
                        return 1
            except Exception:
                self._hookFailed("mouse")
            return callNext(None, nCode, wParam, lParam)

        keyboardProcPointer = HookProc(keyboardProc)
        mouseProcPointer = HookProc(mouseProc)
        module = kernel32.GetModuleHandleW(None)
        wantKeyboard, wantMouse = self._neededHooks()
        self.installedHooks = (wantKeyboard, wantMouse)
        keyboardHook = user32.SetWindowsHookExW(13, keyboardProcPointer, module, 0) if wantKeyboard else None
        mouseHook = user32.SetWindowsHookExW(14, mouseProcPointer, module, 0) if wantMouse else None
        if (wantKeyboard and not keyboardHook) or (wantMouse and not mouseHook):
            log.error("Could not install input hooks (error %s)", ctypes.get_last_error())
        self.threadId = kernel32.GetCurrentThreadId()
        message = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
        self._inProcessReady.set()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))
        if keyboardHook:
            user32.UnhookWindowsHookEx(keyboardHook)
        if mouseHook:
            user32.UnhookWindowsHookEx(mouseHook)
        del keyboardProcPointer, mouseProcPointer


_service = None


def hookService():
    global _service
    if _service is None:
        _service = HookService()
    return _service
