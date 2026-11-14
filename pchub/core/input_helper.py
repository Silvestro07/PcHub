"""Hook helper process: it owns the Windows low-level keyboard/mouse hooks for PC Hub.

Why a separate process: Windows calls a low-level hook for EVERY mouse move and the whole system waits for the answer.
Inside the app that answer needs the Python GIL, which the UI and the camera thread often hold, so the mouse
stuttered in games. Here nothing else competes for the GIL, mouse moves are answered right away and never reach the
app. Only key presses, clicks and the wheel are sent to the app, which decides if the event is swallowed. The app
gets EventGate.timeout seconds to answer: when it is slow the event just passes through, so the input never stalls.

Started by the app as `PCHub.exe --input-helper <port>` (see main.py); the secret key comes in PCHUB_HELPER_KEY.

Messages (multiprocessing.connection, pickled tuples, every event ends with a time.monotonic() stamp):
  helper -> app: ("k", id, vk, scan, down, injected, ts)                       key, the app answers
                 ("m", id, message, x, y, wheel, injected, button, ts)        click / wheel, the app answers
                 ("mv", x, y, injected, ts)                                   mouse move, only when asked (cfg)
                 ("t", ts)                                                    a person used the input (max 10/s)
                 ("ready",)                                                   hooks are in place for the first cfg
  app -> helper: ("r", id, swallow) · ("cfg", keyboard, mouse, moves) · ("quit",)
"""
import os
import sys
import threading
import time

from pchub.core.input_constants import (LLKHF_INJECTED, LLMHF_INJECTED, PCHUB_SIGNATURE, WM_KEYDOWN, WM_MOUSEHWHEEL,
                                        WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_SYSKEYDOWN, WM_XBUTTONDOWN, WM_XBUTTONUP)

ASK_TIMEOUT = 0.04          # seconds the app has to answer one event
BACKOFF = 0.5               # after a timeout the next events pass through for this long
REPORT_EVERY = 0.1          # real-input reports to the app
MOVE_EVERY = 0.008          # forwarded mouse moves (only while the app records them)
WM_APP = 0x8000
WM_QUIT = 0x0012


class EventGate:
    """Sends an event to the app and waits a very short time for the verdict (True = swallow).
    After a timeout the following events pass through for `backoff` seconds: a slow app never stalls the input."""

    def __init__(self, send, timeout=ASK_TIMEOUT, backoff=BACKOFF, clock=time.monotonic):
        self.send = send
        self.timeout = timeout
        self.backoff = backoff
        self.clock = clock
        self.pending = {}
        self.nextId = 0
        self.skipUntil = 0.0

    def ask(self, kind, *fields):
        now = self.clock()
        if now < self.skipUntil:
            return False
        self.nextId += 1
        eventId = self.nextId
        waiter = [threading.Event(), False]
        self.pending[eventId] = waiter
        try:
            self.send((kind, eventId) + fields + (now,))
        except (OSError, EOFError, ValueError):
            self.pending.pop(eventId, None)
            return False
        if waiter[0].wait(self.timeout):
            return waiter[1]
        self.pending.pop(eventId, None)
        self.skipUntil = self.clock() + self.backoff
        return False

    def answer(self, eventId, swallow):
        waiter = self.pending.pop(eventId, None)
        if waiter is not None:
            waiter[1] = bool(swallow)
            waiter[0].set()


class HookProcess:
    def __init__(self, connection):
        self.connection = connection
        self.sendLock = threading.Lock()
        self.gate = EventGate(self.send)
        self.wantKeyboard = False
        self.wantMouse = False
        self.wantMoves = False
        self.configured = False
        self.threadId = None
        self.lastReportAt = 0.0
        self.lastMoveAt = 0.0

    def send(self, message):
        with self.sendLock:
            self.connection.send(message)

    def readLoop(self):
        try:
            while True:
                message = self.connection.recv()
                kind = message[0]
                if kind == "r":
                    self.gate.answer(message[1], message[2])
                elif kind == "cfg":
                    self.wantKeyboard, self.wantMouse, self.wantMoves = bool(message[1]), bool(message[2]), bool(message[3])
                    self.configured = True
                    self.post(WM_APP)
                elif kind == "quit":
                    break
        except (EOFError, OSError):
            pass
        self.post(WM_QUIT)      # the app is gone or asked us to stop: leave, which removes the hooks

    def post(self, message):
        import ctypes
        if self.threadId:
            ctypes.windll.user32.PostThreadMessageW(self.threadId, message, 0, 0)

    def reportInput(self, now):
        if now - self.lastReportAt >= REPORT_EVERY:
            self.lastReportAt = now
            self.send(("t", now))

    def run(self):
        import ctypes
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
        keyboardPointer = ctypes.POINTER(KBDLLHOOKSTRUCT)
        mousePointer = ctypes.POINTER(MSLLHOOKSTRUCT)
        callNext = user32.CallNextHookEx
        monotonic = time.monotonic

        def keyboardProc(nCode, wParam, lParam):
            try:
                if nCode == 0:
                    data = ctypes.cast(lParam, keyboardPointer).contents
                    injected = bool(data.flags & LLKHF_INJECTED)
                    if not injected:
                        self.reportInput(monotonic())
                    if data.dwExtraInfo != PCHUB_SIGNATURE:     # PC Hub's own keys are ignored by every plugin
                        if self.gate.ask("k", data.vkCode, data.scanCode, wParam in (WM_KEYDOWN, WM_SYSKEYDOWN), injected):
                            return 1
            except Exception:
                pass
            return callNext(None, nCode, wParam, lParam)

        def mouseProc(nCode, wParam, lParam):
            try:
                if nCode == 0:
                    data = ctypes.cast(lParam, mousePointer).contents
                    injected = bool(data.flags & LLMHF_INJECTED)
                    if wParam == WM_MOUSEMOVE:
                        now = monotonic()
                        if not injected:
                            self.reportInput(now)
                        if self.wantMoves and now - self.lastMoveAt >= MOVE_EVERY and data.dwExtraInfo != PCHUB_SIGNATURE:
                            self.lastMoveAt = now
                            self.send(("mv", data.pt.x, data.pt.y, injected, now))
                    else:
                        if not injected:
                            self.reportInput(monotonic())
                        if data.dwExtraInfo != PCHUB_SIGNATURE:
                            wheel = ctypes.c_short((data.mouseData >> 16) & 0xFFFF).value \
                                if wParam in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL) else 0
                            button = None
                            if wParam in (WM_XBUTTONDOWN, WM_XBUTTONUP):
                                button = "x1" if (data.mouseData >> 16) == 1 else "x2"
                            if self.gate.ask("m", wParam, data.pt.x, data.pt.y, wheel, injected, button):
                                return 1
            except Exception:
                pass
            return callNext(None, nCode, wParam, lParam)

        keyboardCallback = HookProc(keyboardProc)
        mouseCallback = HookProc(mouseProc)
        module = kernel32.GetModuleHandleW(None)
        hooks = {"keyboard": None, "mouse": None}

        def reconcile():
            for name, wanted, hookType, callback in (("keyboard", self.wantKeyboard, 13, keyboardCallback),
                                                     ("mouse", self.wantMouse, 14, mouseCallback)):
                if wanted and not hooks[name]:
                    hooks[name] = user32.SetWindowsHookExW(hookType, callback, module, 0)
                elif not wanted and hooks[name]:
                    user32.UnhookWindowsHookEx(hooks[name])
                    hooks[name] = None

        message = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)       # creates this thread's message queue
        self.threadId = kernel32.GetCurrentThreadId()
        threading.Thread(target=self.readLoop, name="hook-helper-reader", daemon=True).start()
        readySent = False
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if message.message == WM_APP:
                reconcile()
                if self.configured and not readySent:
                    readySent = True
                    self.send(("ready",))
                continue
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))
        for hook in hooks.values():
            if hook:
                user32.UnhookWindowsHookEx(hook)


def main(argv):
    if os.name != "nt":
        return 1
    import ctypes
    from multiprocessing.connection import Client
    try:
        port = int(argv[argv.index("--input-helper") + 1])
        key = bytes.fromhex(os.environ.get("PCHUB_HELPER_KEY", ""))
        connection = Client(("127.0.0.1", port), authkey=key)
    except Exception:
        return 2
    try:
        # the hooks must answer fast even while a game uses the whole CPU
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x8000)   # ABOVE_NORMAL
        ctypes.windll.kernel32.SetThreadPriority(ctypes.windll.kernel32.GetCurrentThread(), 2)        # HIGHEST
    except Exception:
        pass
    HookProcess(connection).run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
