import ast
import sys
import threading
import time
from pathlib import Path

from pchub.core.input_helper import EventGate
from pchub.core.input_hooks import HookService, WM_XBUTTONDOWN

FAKE_HELPER = Path(__file__).with_name("fake_input_helper.py")


def test_gate_returns_the_apps_verdict():
    sent = []
    gate = EventGate(sent.append, timeout=1.0)
    threading.Timer(0.05, lambda: gate.answer(1, True)).start()
    assert gate.ask("k", 0x41, 30, True, False) is True
    assert sent[0][:2] == ("k", 1)


def test_gate_lets_the_event_pass_when_the_app_is_slow():
    gate = EventGate(lambda message: None, timeout=0.03, backoff=0.3)
    started = time.monotonic()
    assert gate.ask("k", 1) is False
    assert time.monotonic() - started < 0.2
    started = time.monotonic()
    assert gate.ask("k", 2) is False
    assert time.monotonic() - started < 0.02, "right after a timeout nothing waits any more"
    time.sleep(0.35)
    threading.Timer(0.01, lambda: gate.answer(2, True)).start()      # the skipped event used no id
    assert gate.ask("k", 3) is True, "after the pause the app is asked again"


def test_gate_survives_a_broken_connection():
    def broken(message):
        raise OSError("closed")
    assert EventGate(broken).ask("k", 1) is False


def test_service_talks_to_the_helper_process(tmp_path):
    out = tmp_path / "answers.txt"
    service = HookService(platformOk=True)
    service.helperCommand = lambda port: [sys.executable, str(FAKE_HELPER), str(port), str(out)]
    keys, clicks = [], []

    def onKey(event):
        keys.append((event.virtualKey, event.isDown))
        return event.virtualKey == 0x41          # swallow only "A"

    def onMouse(event):
        clicks.append((event.message, event.button))
        return True

    before = service.lastRealInput
    try:
        service.subscribe("test", keyboardCallback=onKey, mouseCallback=onMouse)
        assert service.isActive() and not service.inProcess
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (out.exists() and len(ast.literal_eval(out.read_text())) == 3):
            time.sleep(0.02)
        assert ast.literal_eval(out.read_text()) == [(1, True), (2, False), (3, True)]
        assert keys == [(0x41, True), (0x42, True)]
        assert clicks == [(WM_XBUTTONDOWN, "x1")]
        assert service.lastRealInput > before
    finally:
        service.shutdown()
    assert not service.isActive()


def test_helper_is_not_started_without_subscribers_or_platform():
    assert HookService(platformOk=False).isActive() is False
    service = HookService(platformOk=True)
    service.helperCommand = lambda port: [sys.executable, "-c", "raise SystemExit(1)"]
    service.subscribe("x")          # nothing to hook: the helper must not start
    assert service.process is None
