"""Soundboard core without Qt: WAV decoding, trimming, the live mixer and key combinations.

Sounds are mixed into the virtual microphone AFTER the noise filter, so suppression never touches them."""
import struct
import threading

RATE = 48000
MAX_SECONDS = 600          # longer files are refused: decoded audio stays in memory.

# Left/right variants are folded into one key, so "Ctrl" matches both Ctrl keys.
GENERIC = {0xA0: 0x10, 0xA1: 0x10, 0xA2: 0x11, 0xA3: 0x11, 0xA4: 0x12, 0xA5: 0x12, 0x5C: 0x5B}
MODIFIERS = (0x11, 0x12, 0x10, 0x5B)
NAMES = {0x08: 'Backspace', 0x09: 'Tab', 0x0D: 'Invio', 0x13: 'Pausa', 0x14: 'Bloc Maiusc', 0x1B: 'Esc',
         0x20: 'Spazio', 0x21: 'PagSu', 0x22: 'PagGiù', 0x23: 'Fine', 0x24: 'Home', 0x25: 'Sinistra', 0x26: 'Su',
         0x27: 'Destra', 0x28: 'Giù', 0x2C: 'Stamp', 0x2D: 'Ins', 0x2E: 'Canc', 0x5D: 'Menu', 0x6A: 'Num *',
         0x6B: 'Num +', 0x6D: 'Num -', 0x6E: 'Num .', 0x6F: 'Num /', 0x90: 'Bloc Num', 0x91: 'Bloc Scorr',
         0x10: 'Shift', 0x11: 'Ctrl', 0x12: 'Alt', 0x5B: 'Win', 0xAD: 'Muto', 0xAE: 'Volume −', 0xAF: 'Volume +',
         0xB0: 'Traccia succ.', 0xB1: 'Traccia prec.', 0xB2: 'Stop', 0xB3: 'Play/Pausa', 0xBA: 'è', 0xBB: '+',
         0xBC: ',', 0xBD: '-', 0xBE: '.', 0xBF: 'ù', 0xC0: 'ò', 0xDB: "'", 0xDC: '\\', 0xDD: 'ì', 0xDE: 'à',
         0xE2: '<', 0x05: 'Mouse X1', 0x06: 'Mouse X2'}


def generic(vk):
    return GENERIC.get(int(vk), int(vk))


def key_name(vk):
    vk = int(vk)
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk)
    if 0x60 <= vk <= 0x69:
        return f'Num {vk - 0x60}'
    if 0x70 <= vk <= 0x87:
        return f'F{vk - 0x6F}'
    return NAMES.get(vk, f'Tasto {vk:#04x}')


def combo_text(keys):
    """Modifiers first, then the other keys in a stable order."""
    if not keys:
        return 'Nessun tasto'
    keys = {generic(k) for k in keys}
    ordered = [k for k in MODIFIERS if k in keys] + sorted(k for k in keys if k not in MODIFIERS)
    return ' + '.join(key_name(k) for k in ordered)


def decode_wav(data):
    """WAV bytes -> float32 mono at 48 kHz. PCM 8/16/24/32 bit and float 32/64 bit, any channel count/rate."""
    import numpy as np
    if len(data) < 12 or data[:4] != b'RIFF' or data[8:12] != b'WAVE':
        raise ValueError('Il file non è un WAV valido.')
    fmt, pcm, offset = None, None, 12
    while offset + 8 <= len(data):
        chunk, size = data[offset:offset + 4], struct.unpack('<I', data[offset + 4:offset + 8])[0]
        body = data[offset + 8:offset + 8 + size]
        if chunk == b'fmt ' and len(body) >= 16:
            tag, channels, rate, _, align, bits = struct.unpack('<HHIIHH', body[:16])
            if tag == 0xFFFE and len(body) >= 26:
                tag = struct.unpack('<H', body[24:26])[0]
            fmt = (tag, channels, rate, align, bits)
        elif chunk == b'data':
            pcm = body
        offset += 8 + size + (size & 1)
    if not fmt or pcm is None:
        raise ValueError('WAV incompleto: mancano formato o dati audio.')
    tag, channels, rate, align, bits = fmt
    if not channels or not rate or not align:
        raise ValueError('Formato WAV non valido.')
    frames = len(pcm) // align
    if frames / rate > MAX_SECONDS:
        raise ValueError(f'File troppo lungo: massimo {MAX_SECONDS // 60} minuti.')
    pcm = pcm[:frames * align]
    width = align // channels
    if tag == 3 and width in (4, 8):
        samples = np.frombuffer(pcm, '<f4' if width == 4 else '<f8').astype(np.float32)
    elif tag == 1 and width == 1:
        samples = (np.frombuffer(pcm, np.uint8).astype(np.float32) - 128) / 128
    elif tag == 1 and width == 2:
        samples = np.frombuffer(pcm, '<i2').astype(np.float32) / 32768
    elif tag == 1 and width == 3:
        raw = np.frombuffer(pcm, np.uint8).reshape(-1, 3).astype(np.int32)
        value = raw[:, 0] | (raw[:, 1] << 8) | (raw[:, 2] << 16)
        samples = (np.where(value >= 1 << 23, value - (1 << 24), value) / float(1 << 23)).astype(np.float32)
    elif tag == 1 and width == 4:
        samples = (np.frombuffer(pcm, '<i4') / float(1 << 31)).astype(np.float32)
    else:
        raise ValueError(f'Formato WAV non supportato ({bits} bit, codifica {tag}). Usa PCM o float.')
    mono = samples.reshape(-1, channels).mean(axis=1)
    if rate != RATE and len(mono) > 1:
        length = max(1, int(round(len(mono) * RATE / rate)))
        mono = np.interp(np.arange(length) * (rate / RATE), np.arange(len(mono)), mono)
    return np.nan_to_num(np.clip(mono, -1, 1)).astype(np.float32)


def trim(samples, start=0.0, end=0.0):
    """start/end in seconds. end <= 0 or past the file means "until the end"."""
    first = max(0, int(round(float(start or 0) * RATE)))
    last = int(round(float(end or 0) * RATE))
    last = len(samples) if last <= 0 or last > len(samples) else last
    return samples[first:last] if first < last else samples[:0]


class SoundMixer:
    """Sounds queued from the UI thread and consumed block by block by the microphone thread."""

    def __init__(self):
        self.lock = threading.Lock()
        self.voices = {}

    def play(self, sound_id, samples, gain=1.0):
        if len(samples):
            with self.lock:
                self.voices[sound_id] = [samples, 0, float(gain)]   # pressing again restarts the sound.

    def stop(self, sound_id=None):
        with self.lock:
            if sound_id is None:
                self.voices.clear()
            else:
                self.voices.pop(sound_id, None)

    def playing(self):
        with self.lock:
            return set(self.voices)

    def mix(self, count):
        """Next `count` samples of all voices summed, or None when nothing is playing."""
        import numpy as np
        with self.lock:
            if not self.voices:
                return None
            out = np.zeros(count, np.float32)
            for sound_id, voice in list(self.voices.items()):
                samples, position, gain = voice
                chunk = samples[position:position + count]
                out[:len(chunk)] += chunk * gain
                voice[1] = position + count
                if voice[1] >= len(samples):
                    del self.voices[sound_id]
            return out


class KeyTracker:
    """Held-key state from raw key events. press/release return the bindings that start or stop."""

    def __init__(self):
        self.held = set()
        self.bindings = {}          # name -> frozenset of generic keys
        self.active = set()

    def set_bindings(self, bindings):
        self.bindings = {name: frozenset(generic(k) for k in keys) for name, keys in bindings.items() if keys}
        self.active &= set(self.bindings)

    def reset(self):
        self.held.clear()
        self.active.clear()

    def press(self, vk):
        vk = generic(vk)
        if vk in self.held:
            return []           # auto-repeat of a key already down.
        self.held.add(vk)
        started = [name for name, keys in self.bindings.items() if keys == self.held and name not in self.active]
        self.active.update(started)
        return started

    def release(self, vk):
        vk = generic(vk)
        self.held.discard(vk)
        stopped = [name for name in self.active if vk in self.bindings.get(name, ())]
        self.active.difference_update(stopped)
        return stopped
