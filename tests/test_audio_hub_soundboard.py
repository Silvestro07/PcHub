import io
import struct
import wave
from pathlib import Path

import numpy as np

from pchub.core.settings_schema import schemaDefaults
from pchub.plugins.audio_hub import soundboard as sb


def wavBytes(samples, rate=24000, channels=2, width=2):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(width)
        handle.setframerate(rate)
        handle.writeframes(samples)
    return buffer.getvalue()


def test_decode_resample_trim_and_mix():
    frames = np.full((2400, 2), 16384, "<i2")          # 0.1 s stereo at 24 kHz, value 0.5
    decoded = sb.decode_wav(wavBytes(frames.tobytes()))
    assert len(decoded) == 4800 and abs(float(decoded.mean()) - 0.5) < 1e-3
    value = (1 << 22).to_bytes(3, "little", signed=True)     # 24 bit, 0.5
    assert abs(float(sb.decode_wav(wavBytes(value * 480, 48000, 1, 3))[0]) - 0.5) < 1e-6
    floatWav = (b"RIFF" + struct.pack("<I", 36 + 16) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 3, 1, 48000, 192000, 4, 32)
                + b"data" + struct.pack("<I", 16) + np.array([.25] * 4, "<f4").tobytes())
    assert np.allclose(sb.decode_wav(floatWav), .25)
    assert len(sb.trim(decoded, 0.025, 0.075)) == 2400
    assert len(sb.trim(decoded, 0.05, 0)) == 2400              # end 0 = until the end of the file
    assert len(sb.trim(decoded, 0.08, 0.05)) == 0
    mixer = sb.SoundMixer()
    mixer.play("a", np.ones(700, np.float32), 0.5)
    mixer.play("b", np.ones(300, np.float32), 1.0)
    first = mixer.mix(480)
    assert first[0] == 1.5 and first[400] == 0.5
    assert mixer.playing() == {"a"} and mixer.mix(480)[219] == 0.5 and mixer.mix(480) is None


def test_key_tracker_combinations():
    tracker = sb.KeyTracker()
    tracker.set_bindings({"combo": [0x11, 0x4B], "single": [0x70], "pair": [0x41, 0x53]})
    assert tracker.press(0xA2) == [] and tracker.press(0x4B) == ["combo"]       # left Ctrl + K
    assert tracker.press(0x4B) == []                                            # auto-repeat
    assert tracker.release(0x4B) == ["combo"]
    tracker.reset()
    assert tracker.press(0x70) == ["single"] and tracker.release(0x70) == ["single"]
    assert tracker.press(0x41) == [] and tracker.press(0x53) == ["pair"]       # any two normal keys
    assert sb.combo_text([0x4B, 0xA3]) == "Ctrl + K"


class FakeContext:
    def __init__(self, folder, schema):
        self.dataDir = folder
        self.settings = schemaDefaults(schema)
        self.data = {}
        self.notes = []

    def getSetting(self, key): return self.settings.get(key)
    def setSetting(self, key, value): self.settings[key] = value
    def getData(self, key, default=None): return self.data.get(key, default)
    def setData(self, key, value): self.data[key] = value
    def notify(self, title, message=""): self.notes.append(message)


class FakeHooks:
    available = True
    def subscribe(self, *args, **kwargs): self.on = True
    def unsubscribe(self, *args): self.on = False


def test_capture_confirm_expiry_hold_and_play(qtApp, tmp_path, monkeypatch):
    from pchub.core import input_hooks
    from pchub.plugins.audio_hub.plugin import Plugin
    hooks = FakeHooks()
    monkeypatch.setattr(input_hooks, "hookService", lambda: hooks)
    context = FakeContext(tmp_path, Plugin.settingsSchema)
    plugin = Plugin(context)
    source = tmp_path / "boom.wav"
    source.write_bytes(wavBytes(np.full(48000 * 2, 8000, "<i2").tobytes(), 48000, 1))
    soundId = plugin.addSound(str(source))
    assert plugin.sound(soundId)["duration"] == 2.0 and (Path(tmp_path) / "soundboard" / f"{soundId}.wav").exists()

    plugin.beginCapture(soundId)
    assert hooks.on and plugin._capturing
    plugin._handleKey(0xA2, True); plugin._handleKey(0x42, True)
    plugin._handleKey(0x42, False); plugin._handleKey(0xA2, False)
    assert plugin.capture["phase"] == "confirm" and plugin.captureRemaining() == 10 and not plugin._capturing
    plugin.confirmCapture()
    assert plugin.sound(soundId)["keys"] == [0x11, 0x42] and plugin.capture is None

    plugin.beginCapture(soundId)                       # a new key that is never confirmed
    plugin._handleKey(0x71, True); plugin._handleKey(0x71, False)
    plugin.capture["deadline"] = 0
    plugin._captureTick()
    assert plugin.capture is None and plugin.sound(soundId)["keys"] == [0x11, 0x42]

    context.settings["noiseKeyMode"] = "hold"
    plugin.beginCapture("noise")
    plugin._handleKey(0x14, True); plugin._handleKey(0x14, False)
    plugin.confirmCapture()
    plugin._handleKey(0x14, True)
    assert plugin.suppressionHeld and plugin.engineOptions()["suppression"] is False
    plugin._handleKey(0x14, False)
    assert not plugin.suppressionHeld and plugin.engineOptions()["suppression"] is True

    plugin.updateSound(soundId, start=0.5, end=1.5, volume=50)
    plugin._handleKey(0x11, True); plugin._handleKey(0x42, True)
    assert plugin.soundMixer.playing() == set() and context.notes          # microphone off: nothing queued
    plugin.engine = type("Engine", (), {"running": True})()
    plugin._handleKey(0x42, False); plugin._handleKey(0x42, True)
    voice = plugin.soundMixer.voices[soundId]
    assert len(voice[0]) == 48000 and voice[2] == 0.5
    plugin._handleKey(0x42, False); plugin._handleKey(0x42, True)        # same key again: stops (default)
    assert soundId not in plugin.soundMixer.playing()
    context.settings["soundKeyMode"] = "restart"
    plugin._handleKey(0x42, False); plugin._handleKey(0x42, True)
    plugin._handleKey(0x42, False); plugin._handleKey(0x42, True)
    assert soundId in plugin.soundMixer.playing()

    plays = []
    plugin.monitor.play = lambda *args: plays.append(args)
    plugin.engine = None                                                  # microphone off: headphones only
    plugin.data["outputs"] = [dict(id="o", name="Cuffie", default=True, muted=False, volume=50)]
    plugin.playSound(soundId)
    assert plays and plays[-1][3] == "Cuffie" and abs(plays[-1][2] - 0.5 * 0.8) < 1e-9
    plugin.data["outputs"] = [dict(id="c", name="CABLE Input (VB-Audio Virtual Cable)", default=True, muted=False, volume=50)]
    assert plugin.monitorOutput() is None                                 # never into the virtual cable
    plugin.removeSound(soundId)
    assert not plugin.sounds and hooks.on              # noise key still bound: hook stays on
