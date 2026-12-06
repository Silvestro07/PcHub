"""Soundboard: sounds bound to keys, mixed AFTER the noise filter, plus a key that bypasses the suppression.

Keys come from the PC Hub keyboard hook (key down AND key up, any key or combination). The hook never blocks a key:
everything pressed still reaches the focused app.
"""
import os
import struct
import threading
import time
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal, Slot

RATE = 48000
CONFIRM_SECONDS = 10          # a captured key is discarded if not confirmed within this window
CAPTURE_TIMEOUT = 30          # waiting for a key press
MAX_SECONDS = 120             # longer sounds are cut: they are decoded to RAM
HOOK_NAME = 'audio_hub'
SOUND_FILTER = 'Suoni (*.wav *.mp3);;Tutti i file (*)'

# Left/right variants of a modifier are the same key for the soundboard.
_MODIFIERS = {0x10: 0x10, 0xA0: 0x10, 0xA1: 0x10, 0x11: 0x11, 0xA2: 0x11, 0xA3: 0x11,
              0x12: 0x12, 0xA4: 0x12, 0xA5: 0x12, 0x5B: 0x5B, 0x5C: 0x5B}
_MODIFIER_ORDER = (0x11, 0x12, 0x10, 0x5B)
_NAMES = {
    0x08: 'Backspace', 0x09: 'Tab', 0x0D: 'Invio', 0x13: 'Pausa', 0x14: 'Bloc Maiusc', 0x1B: 'Esc', 0x20: 'Spazio',
    0x21: 'Pag Su', 0x22: 'Pag Giù', 0x23: 'Fine', 0x24: 'Home', 0x25: '←', 0x26: '↑', 0x27: '→', 0x28: '↓',
    0x2C: 'Stamp', 0x2D: 'Ins', 0x2E: 'Canc', 0x5D: 'Menu', 0x6A: 'Num *', 0x6B: 'Num +', 0x6D: 'Num -',
    0x6E: 'Num .', 0x6F: 'Num /', 0x90: 'Bloc Num', 0x91: 'Bloc Scorr', 0xA6: 'Browser indietro',
    0xA7: 'Browser avanti', 0xAD: 'Muto', 0xAE: 'Volume −', 0xAF: 'Volume +', 0xB0: 'Traccia succ.',
    0xB1: 'Traccia prec.', 0xB2: 'Stop media', 0xB3: 'Play/Pausa', 0xBA: ';', 0xBB: '+', 0xBC: ',', 0xBD: '-',
    0xBE: '.', 0xBF: '/', 0xC0: 'ò', 0xDB: "'", 0xDC: '\\', 0xDD: 'ì', 0xDE: 'à',
    0x11: 'Ctrl', 0x12: 'Alt', 0x10: 'Maiusc', 0x5B: 'Win',
}


def newId():
    return os.urandom(4).hex()


def normalizeKey(virtualKey):
    return _MODIFIERS.get(virtualKey, virtualKey)


def keyName(virtualKey):
    if virtualKey in _NAMES:
        return _NAMES[virtualKey]
    if 0x30 <= virtualKey <= 0x39 or 0x41 <= virtualKey <= 0x5A:
        return chr(virtualKey)
    if 0x60 <= virtualKey <= 0x69:
        return f'Num {virtualKey - 0x60}'
    if 0x70 <= virtualKey <= 0x87:
        return f'F{virtualKey - 0x6F}'
    return f'Tasto {virtualKey:#04x}'


def comboText(combo):
    """[0x11, 0x41] -> 'Ctrl + A'. Modifiers first, then the other keys in the order they were pressed."""
    keys = [normalizeKey(int(k)) for k in combo]
    ordered = [k for k in _MODIFIER_ORDER if k in keys] + [k for k in keys if k not in _MODIFIER_ORDER]
    return ' + '.join(keyName(k) for k in ordered)


# --- decoding -----------------------------------------------------------------------------------------------
def _resample(samples, rate):
    if rate == RATE or len(samples) == 0:
        return samples.astype(np.float32)
    length = max(1, int(round(len(samples) * RATE / rate)))
    return np.interp(np.linspace(0, len(samples) - 1, length), np.arange(len(samples)), samples).astype(np.float32)


def _decodeWav(path):
    """Own RIFF reader: the packaged PC Hub does not ship the stdlib 'wave' module."""
    raw = Path(path).read_bytes()
    if raw[:4] != b'RIFF' or raw[8:12] != b'WAVE':
        raise ValueError('Non è un file WAV.')
    position, fmt, data = 12, None, None
    while position + 8 <= len(raw):
        chunk, size = raw[position:position + 4], int.from_bytes(raw[position + 4:position + 8], 'little')
        body = position + 8
        if chunk == b'fmt ' and size >= 16:
            tag, channels, rate, _, _, bits = struct.unpack('<HHIIHH', raw[body:body + 16])
            if tag == 0xFFFE and size >= 26:        # WAVE_FORMAT_EXTENSIBLE
                tag = int.from_bytes(raw[body + 24:body + 26], 'little')
            fmt = (tag, max(1, channels), rate, bits)
        elif chunk == b'data':
            data = raw[body:body + size]
            break
        position = body + size + (size & 1)
    if fmt is None or data is None:
        raise ValueError('WAV non valido.')
    tag, channels, rate, bits = fmt
    width = bits // 8
    data = data[:len(data) // (width * channels) * (width * channels)][:(MAX_SECONDS + 1) * rate * width * channels]
    if tag == 1 and bits == 8:
        values = (np.frombuffer(data, np.uint8).astype(np.float32) - 128) / 128
    elif tag == 1 and bits == 16:
        values = np.frombuffer(data, '<i2').astype(np.float32) / 32768
    elif tag == 1 and bits == 24:
        packed = np.frombuffer(data, np.uint8).reshape(-1, 3).astype(np.int32)
        value = packed[:, 0] | (packed[:, 1] << 8) | (packed[:, 2] << 16)
        values = np.where(value >= 1 << 23, value - (1 << 24), value).astype(np.float32) / (1 << 23)
    elif tag == 1 and bits == 32:
        values = np.frombuffer(data, '<i4').astype(np.float32) / 2147483648
    elif tag == 3 and bits == 32:
        values = np.frombuffer(data, '<f4').astype(np.float32)
    elif tag == 3 and bits == 64:
        values = np.frombuffer(data, '<f8').astype(np.float32)
    else:
        raise ValueError('Formato WAV non supportato.')
    return _resample(values.reshape(-1, channels).mean(axis=1), rate)


def _decodeWithQt(path):
    """MP3 (and anything else the system can decode) through Qt Multimedia. Must run on the GUI thread."""
    from PySide6.QtCore import QEventLoop, QUrl
    try:
        from PySide6.QtMultimedia import QAudioDecoder, QAudioFormat
    except ImportError:
        raise ValueError('Questa versione di PC Hub non può leggere MP3 o altri formati: usa un file WAV.')
    decoder = QAudioDecoder()
    wanted = QAudioFormat()
    wanted.setSampleRate(RATE)
    wanted.setChannelCount(1)
    wanted.setSampleFormat(QAudioFormat.SampleFormat.Float)
    decoder.setAudioFormat(wanted)
    decoder.setSource(QUrl.fromLocalFile(str(path)))
    chunks, problem, loop = [], [], QEventLoop()

    def ready():
        while decoder.bufferAvailable():
            buffer = decoder.read()
            if not buffer.isValid():
                break
            fmt = buffer.format()
            count = buffer.byteCount() // 4
            block = np.frombuffer(bytes(buffer.constData())[:count * 4], np.float32).copy()
            channels = max(1, fmt.channelCount())
            chunks.append(block[:len(block) // channels * channels].reshape(-1, channels).mean(axis=1))

    decoder.bufferReady.connect(ready)
    decoder.finished.connect(loop.quit)
    decoder.error.connect(lambda *args: (problem.append(decoder.errorString() or 'Formato non supportato.'), loop.quit()))
    limit = QTimer()
    limit.setSingleShot(True)
    limit.timeout.connect(loop.quit)
    limit.start(30000)
    decoder.start()
    loop.exec()
    limit.stop()
    decoder.stop()
    if problem and not chunks:
        raise ValueError(problem[0])
    if not chunks:
        raise ValueError('Impossibile leggere il file audio.')
    return np.concatenate(chunks).astype(np.float32)


def loadSound(path):
    """File -> mono float32 at 48 kHz, peak-limited, at most MAX_SECONDS."""
    path = Path(path)
    if not path.is_file():
        raise ValueError('File non trovato.')
    samples = None
    if path.suffix.lower() in ('.wav', '.wave'):
        try:
            samples = _decodeWav(path)
        except Exception:
            samples = None            # float / compressed WAV: let the system decoder try
    if samples is None:
        samples = _decodeWithQt(path)
    samples = samples[:MAX_SECONDS * RATE]
    if len(samples) < RATE // 100:
        raise ValueError('Il file audio è vuoto.')
    peak = float(np.max(np.abs(samples)))
    if peak > 1:
        samples = samples / peak
    return np.ascontiguousarray(samples, np.float32)


# --- playback ------------------------------------------------------------------------------------------------
FADE = 240                    # samples (5 ms) of fade-out when a sound is stopped, to avoid a click
MODES = (('restart', 'Ripartire da capo'), ('toggle', 'Fermare se sta suonando'), ('hold', 'Suona solo tenendo premuto'))


class Mixer:
    """Sounds playing right now. The microphone thread calls mix() once per 10 ms frame."""

    def __init__(self):
        self.lock = threading.Lock()
        self.voices = []          # [soundId, samples, position, gain, fadeLeft or None]

    def play(self, soundId, samples, gain):
        with self.lock:
            self.voices = [v for v in self.voices if v[0] != soundId]   # same sound again = restart
            self.voices.append([soundId, samples, 0, gain, None])

    def isPlaying(self, soundId):
        with self.lock:
            return any(v[0] == soundId and v[4] is None for v in self.voices)

    def stopSound(self, soundId):
        with self.lock:
            for voice in self.voices:
                if voice[0] == soundId and voice[4] is None:
                    voice[4] = FADE

    def stop(self):
        with self.lock:
            self.voices = []

    def mix(self, frame, audible=True):
        """Adds the playing sounds to a processed frame. Never touches the noise filter: it runs after it."""
        with self.lock:
            if not self.voices:
                return frame
            out = frame.copy()
            for voice in self.voices:
                _, samples, position, gain, fade = voice
                count = min(len(frame), len(samples) - position)
                chunk = samples[position:position + count] * gain
                if fade is not None:
                    chunk = chunk * np.clip((fade - np.arange(count)) / FADE, 0, 1).astype(np.float32)
                    voice[4] = fade - count
                    if voice[4] <= 0:
                        count = len(samples) - position           # faded out: finished
                if audible:
                    out[:len(chunk)] += chunk
                voice[2] = position + count
            self.voices = [v for v in self.voices if v[2] < len(v[1])]
        return np.clip(out, -.98, .98).astype(np.float32) if audible else frame


class LocalPlayer:
    """Plays a sound on the real speakers/headphones (monitor)."""

    def __init__(self):
        self.tokens, self.generation, self.active = {}, 0, set()

    def stop(self):
        self.generation += 1

    def stopSound(self, soundId):
        self.tokens[soundId] = None

    def isPlaying(self, soundId):
        return soundId in self.active

    def play(self, soundId, samples, gain, outputName):
        token, generation = object(), self.generation
        self.tokens[soundId] = token
        self.active.add(soundId)

        def worker():
            audio, stream = None, None
            try:
                from .processing import PortAudio, StreamParams, C
                audio, stream = PortAudio(), C.c_void_p()
                index, info = audio.device(outputName, 'output')
                channels = min(2, info.maxOutputChannels)
                audio.check(audio.lib.Pa_OpenStream(C.byref(stream), None, C.byref(StreamParams(index, channels, 1, .03, None)),
                                                    RATE, 0, 0, None, None))
                audio.check(audio.lib.Pa_StartStream(stream))
                step = 1200
                for start in range(0, len(samples), step):
                    if generation != self.generation or self.tokens.get(soundId) is not token:
                        return
                    block = np.clip(samples[start:start + step] * gain, -.98, .98).astype(np.float32)
                    block = np.ascontiguousarray(np.repeat(block[:, None], channels, axis=1).reshape(-1) if channels > 1 else block)
                    audio.check(audio.lib.Pa_WriteStream(stream, block.ctypes.data, len(block) // channels))
                audio.lib.Pa_StopStream(stream)
            except Exception:
                pass      # a failed monitor must never affect the microphone path
            finally:
                if self.tokens.get(soundId) is token:
                    self.active.discard(soundId)
                try:
                    if audio and stream is not None and stream.value:
                        audio.lib.Pa_CloseStream(stream)
                    if audio:
                        audio.close()
                except Exception:
                    pass
        threading.Thread(target=worker, daemon=True, name='audio-hub-soundboard').start()


# --- controller ----------------------------------------------------------------------------------------------
class Soundboard(QObject):
    changed = Signal()
    notice = Signal(str)
    _antiRequest = Signal(str)
    _captured = Signal(object)
    _captureCancelled = Signal()

    def __init__(self, plugin):
        super().__init__(plugin)
        self.plugin = plugin
        data = plugin.context.getData('soundboard', {}) or {}
        self.sounds = [dict(id=str(s.get('id') or newId()), name=str(s.get('name', '')), path=str(s.get('path', '')),
                            volume=int(s.get('volume', 100)), start=float(s.get('start', 0) or 0),
                            end=float(s.get('end', 0) or 0), mode=s.get('mode') if s.get('mode') in dict(MODES) else 'restart', combo=[normalizeKey(int(k)) for k in s.get('combo', [])])
                       for s in data.get('sounds', []) if isinstance(s, dict)]
        self.antiCombo = [normalizeKey(int(k)) for k in data.get('antiNoise', [])]
        self.samples, self.errors = {}, {}
        self.mixer, self.player = Mixer(), LocalPlayer()
        self.lock = threading.RLock()
        self.pressed, self.table = set(), []
        self.capture, self.pending = None, None
        self.holdCombo, self.holdPrev, self.hooked = None, None, False
        self.holdSounds = {}
        self.confirmTimer = QTimer(self)
        self.confirmTimer.setSingleShot(True)
        self.confirmTimer.timeout.connect(self.discard)
        self.captureTimer = QTimer(self)
        self.captureTimer.setSingleShot(True)
        self.captureTimer.timeout.connect(self.cancelCapture)
        self._antiRequest.connect(self._applyAnti)
        self._captured.connect(self._onCaptured)
        self._captureCancelled.connect(self._onCaptureCancelled)

    # lifecycle ---------------------------------------------------------------------------------------------
    def start(self):
        for sound in self.sounds:
            self.load(sound)
        self.refresh()

    def stop(self):
        self.confirmTimer.stop()
        self.captureTimer.stop()
        self.capture = self.pending = None
        self.mixer.stop()
        self.player.stop()
        self._applyAnti('release')
        self._unhook()
        self.changed.emit()

    def refresh(self):
        """Rebuilds the key table and the hook after any change."""
        enabled = self.plugin.setting('soundboardEnabled') is not False
        table = [(frozenset(s['combo']), 'sound', s['id']) for s in self.sounds
                 if enabled and s['combo'] and s['id'] in self.samples]
        if self.antiCombo:
            table.append((frozenset(self.antiCombo), 'anti', None))
        self.table = table
        if self.plugin.backend and (table or self.capture is not None):
            self._hook()
        else:
            self._unhook()
        self.changed.emit()

    def _hook(self):
        from pchub.core.input_hooks import hookService
        if not self.hooked:
            self.pressed.clear()
        hookService().subscribe(HOOK_NAME, self._onKey)
        self.hooked = True

    def _unhook(self):
        if self.hooked:
            from pchub.core.input_hooks import hookService
            hookService().unsubscribe(HOOK_NAME)
            self.hooked = False
            self.pressed.clear()

    # sounds ------------------------------------------------------------------------------------------------
    def load(self, sound):
        try:
            self.samples[sound['id']] = loadSound(sound['path'])
            self.errors.pop(sound['id'], None)
        except Exception as error:
            self.samples.pop(sound['id'], None)
            self.errors[sound['id']] = str(error)

    def find(self, soundId):
        return next((s for s in self.sounds if s['id'] == soundId), None)

    def addSound(self, path):
        sound = dict(id=newId(), name=Path(path).stem, path=str(path), volume=100, start=0.0, end=0.0, mode='restart', combo=[])
        self.load(sound)
        if sound['id'] in self.errors:
            self.notice.emit(f"{sound['name']}: {self.errors[sound['id']]}")
            return None
        self.sounds.append(sound)
        self._save()
        self.refresh()
        return sound

    def removeSound(self, soundId):
        if self.pending and self.pending['target'] == soundId:
            self.discard()
        self.sounds = [s for s in self.sounds if s['id'] != soundId]
        self.samples.pop(soundId, None)
        self.errors.pop(soundId, None)
        self._save()
        self.refresh()

    def setVolume(self, soundId, value):
        sound = self.find(soundId)
        if sound:
            sound['volume'] = max(0, min(100, int(value)))
            self._save()

    def clearKey(self, target):
        if target == 'anti':
            self.antiCombo = []
        elif self.find(target):
            self.find(target)['combo'] = []
        self._save()
        self.refresh()

    def setTrim(self, soundId, start, end):
        sound = self.find(soundId)
        if sound:
            sound['start'], sound['end'] = max(0.0, float(start)), max(0.0, float(end))
            self._save()

    def setMode(self, soundId, mode):
        sound = self.find(soundId)
        if sound and mode in dict(MODES):
            sound['mode'] = mode
            self._save()

    def duration(self, soundId):
        samples = self.samples.get(soundId)
        return len(samples) / RATE if samples is not None else 0.0

    def segment(self, sound):
        """The part of the sound to play: from 'start' to 'end' seconds (end 0 = until the end of the file)."""
        samples = self.samples.get(sound['id'])
        if samples is None:
            return None
        first = int(sound['start'] * RATE)
        last = int(sound['end'] * RATE) if sound['end'] > sound['start'] else len(samples)
        part = samples[first:last]
        return part if len(part) >= RATE // 100 else None

    def isPlaying(self, soundId):
        return self.mixer.isPlaying(soundId) or self.player.isPlaying(soundId)

    def stopSound(self, soundId):
        self.mixer.stopSound(soundId)
        self.player.stopSound(soundId)
        self.holdSounds.pop(soundId, None)

    def stopSounds(self):
        self.holdSounds.clear()
        self.mixer.stop()
        self.player.stop()

    def preview(self, soundId):
        """'Prova' button: plays the selected part, or stops it if it is already playing."""
        if self.isPlaying(soundId):
            self.stopSound(soundId)
        else:
            self.trigger(soundId, force=True)

    def press(self, soundId):
        """The sound's key went down: what happens depends on the sound's mode."""
        sound = self.find(soundId)
        if not sound:
            return
        if sound['mode'] == 'toggle' and self.isPlaying(soundId):
            self.stopSound(soundId)
            return
        if sound['mode'] == 'hold':
            self.holdSounds[soundId] = frozenset(sound['combo'])
        self.trigger(soundId)

    def trigger(self, soundId, force=False):
        """Starts a sound. Called from the hook thread, the UI or the preview button."""
        sound = self.find(soundId)
        samples = self.segment(sound) if sound else None
        if samples is None:
            return
        gain = sound['volume'] / 100 * float(self.plugin.setting('soundboardVolume') or 100) / 100
        engine = self.plugin.engine
        live = bool(engine and engine.running)
        if live:
            self.mixer.play(soundId, samples, gain)
        output = self.plugin.default('outputs')
        monitor = bool(self.plugin.setting('soundboardMonitor')) or not live or force
        if monitor and output and not output.get('muted'):
            from .processing import is_virtual_output
            if not is_virtual_output(output):
                self.player.play(soundId, samples, gain, output['name'])

    # key assignment (capture, then confirm within CONFIRM_SECONDS) -------------------------------------------
    def targetLabel(self, target):
        if target == 'anti':
            return 'Anti-rumore'
        sound = self.find(target)
        return sound['name'] if sound else '?'

    def beginCapture(self, target):
        from pchub.core.input_hooks import hookService
        if not hookService().available:
            self.notice.emit('Le scorciatoie a tasti liberi richiedono Windows.')
            return False
        self.discard()
        with self.lock:
            self.pressed.clear()
            self.capture = dict(target=target, seen=[])
        self.captureTimer.start(CAPTURE_TIMEOUT * 1000)
        self.refresh()
        return True

    def cancelCapture(self):
        with self.lock:
            self.capture = None
        self.captureTimer.stop()
        self.refresh()

    def discard(self):
        self.confirmTimer.stop()
        if self.pending:
            self.pending = None
            self.changed.emit()

    def pendingInfo(self):
        """(target, text, seconds left) of a key waiting for confirmation, or None."""
        if not self.pending:
            return None
        left = max(0.0, self.pending['deadline'] - time.monotonic())
        return self.pending['target'], comboText(self.pending['combo']), left

    def capturing(self):
        return self.capture['target'] if self.capture else None

    def conflict(self, target, combo):
        key = frozenset(combo)
        if target != 'anti' and key == frozenset(self.antiCombo):
            return 'Anti-rumore'
        for sound in self.sounds:
            if sound['id'] != target and sound['combo'] and frozenset(sound['combo']) == key:
                return sound['name']
        return None

    def confirm(self):
        pending = self.pending
        if not pending:
            return False
        if time.monotonic() > pending['deadline']:
            self.discard()
            return False
        other = self.conflict(pending['target'], pending['combo'])
        if other:
            self.notice.emit(f'Questa combinazione è già usata da «{other}».')
            self.discard()
            return False
        if pending['target'] == 'anti':
            self.antiCombo = list(pending['combo'])
        elif self.find(pending['target']):
            self.find(pending['target'])['combo'] = list(pending['combo'])
        self.confirmTimer.stop()
        self.pending = None
        self._save()
        self.refresh()
        return True

    @Slot(object)
    def _onCaptured(self, result):
        self.captureTimer.stop()
        self.pending = dict(target=result['target'], combo=result['combo'], deadline=time.monotonic() + CONFIRM_SECONDS)
        self.confirmTimer.start(CONFIRM_SECONDS * 1000)
        self.refresh()

    @Slot()
    def _onCaptureCancelled(self):
        self.cancelCapture()

    def _save(self):
        self.plugin.context.setData('soundboard', dict(
            sounds=[dict(id=s['id'], name=s['name'], path=s['path'], volume=s['volume'], start=s['start'], end=s['end'], mode=s['mode'],
                                combo=list(s['combo'])) for s in self.sounds],
            antiNoise=list(self.antiCombo)))

    # keyboard hook (runs on the hook thread; never blocks a key) -------------------------------------------
    def _onKey(self, event):
        if event.fromPCHub:
            return False
        key = normalizeKey(event.virtualKey)
        with self.lock:
            if event.isDown:
                if key in self.pressed:
                    return False          # auto-repeat
                self.pressed.add(key)
                if self.capture is not None:
                    seen = self.capture['seen']
                    if key == 0x1B and not seen and self.pressed == {0x1B}:
                        self.capture = None
                        self._captureCancelled.emit()
                    elif key not in seen:
                        seen.append(key)
                    return False
                action = self._match(key)
            else:
                self.pressed.discard(key)
                if self.capture is not None:
                    if not self.pressed and self.capture['seen']:
                        result, self.capture = dict(target=self.capture['target'], combo=self.capture['seen']), None
                        self._captured.emit(result)
                    return False
                for soundId, combo in list(self.holdSounds.items()):
                    if key in combo:
                        self.stopSound(soundId)
                if self.holdCombo is not None and key in self.holdCombo:
                    self.holdCombo = None
                    self._antiRequest.emit('release')
                return False
        if action:
            kind, ref = action
            if kind == 'sound':
                self.press(ref)
            else:
                self._anti()
        return False

    def _match(self, key):
        best = None
        for combo, kind, ref in self.table:
            if key in combo and combo <= self.pressed and (best is None or len(combo) > len(best[0])):
                best = (combo, kind, ref)
        return (best[1], best[2]) if best else None

    def _anti(self):
        if self.plugin.setting('antiNoiseMode') == 'hold':
            with self.lock:
                self.holdCombo = frozenset(self.antiCombo)
            self._antiRequest.emit('hold')
        else:
            self._antiRequest.emit('toggle')

    @Slot(str)
    def _applyAnti(self, action):
        """GUI thread. 'toggle' flips the suppression; 'hold' turns it off until 'release' restores it."""
        plugin = self.plugin
        if action == 'toggle':
            plugin.setSetting('suppression', not bool(plugin.setting('suppression')))
        elif action == 'hold':
            if self.holdPrev is None:
                self.holdPrev = bool(plugin.setting('suppression'))
                plugin.setSetting('suppression', False)
        elif action == 'release' and self.holdPrev is not None:
            previous, self.holdPrev = self.holdPrev, None
            plugin.setSetting('suppression', previous)
