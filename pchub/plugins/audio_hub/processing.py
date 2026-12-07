"""Local streaming DSP. No recordings, network access or virtual-driver installation."""
import ctypes as C
import math
import threading
from pathlib import Path
from PySide6.QtCore import QObject, Signal

BIN = Path(__file__).parent / 'bin'
RATE, FRAME = 48000, 480


def verify_binary(name):
    import hashlib
    import json
    path = BIN / name
    manifest = json.loads((BIN / 'SHA256.json').read_text(encoding='utf-8'))
    expected = manifest.get(name, '')
    if not expected or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise OSError(f'Componente audio non verificato: {name}. Reinstalla lo ZIP originale.')
    return path


class Processor:
    def __init__(self, options):
        import numpy as np
        self.np, self.options = np, dict(options)
        self.rn, self.state, self.gate = None, None, 0.0
        self.previousMode = None
        self.reset_spectral()
        self.dryDelay = []
        self.deepfilter = None
        self.limiterGain = 1.0

    def reset_spectral(self):
        np = self.np
        self.window = np.sqrt(np.hanning(513)[:-1]).astype(np.float32)
        self.pending = np.zeros(0, np.float32)
        self.ready = np.zeros(512, np.float32)
        self.tail = np.zeros(256, np.float32)
        self.noise = None
        self.smoothPower = None

    def load_rnnoise(self):
        if self.rn is None:
            self.rn = C.CDLL(str(verify_binary('rnnoise.dll')))
            self.rn.rnnoise_create.argtypes = [C.c_void_p]
            self.rn.rnnoise_create.restype = C.c_void_p
            self.rn.rnnoise_destroy.argtypes = [C.c_void_p]
            self.rn.rnnoise_process_frame.argtypes = [C.c_void_p, C.POINTER(C.c_float), C.POINTER(C.c_float)]
            self.rn.rnnoise_process_frame.restype = C.c_float
            self.state = self.rn.rnnoise_create(None)
            if not self.state:
                raise OSError('Impossibile inizializzare RNNoise.')

    def close(self):
        if self.deepfilter:
            self.deepfilter.close()
            self.deepfilter = None
        if self.rn and self.state:
            self.rn.rnnoise_destroy(self.state)
            self.state = None

    def spectral(self, samples):
        np = self.np
        self.pending = np.concatenate((self.pending, samples))
        chunks = []
        while len(self.pending) >= 512:
            spectrum = np.fft.rfft(self.pending[:512] * self.window)
            power = np.abs(spectrum) ** 2
            self.smoothPower = power.copy() if self.smoothPower is None else .90 * self.smoothPower + .10 * power
            if self.noise is None:
                self.noise = power.copy()
            else:
                # Slowly rising minimum tracks stationary fan/hiss, quickly falls in pauses.
                self.noise = np.minimum(self.noise * 1.003 + 1e-12, self.smoothPower)
            gain = np.maximum(.10, np.sqrt(np.maximum(0, 1 - 1.25 * self.noise / (power + 1e-12))))
            clean = np.fft.irfft(spectrum * gain, 512).astype(np.float32) * self.window
            chunks.append(self.tail + clean[:256])
            self.tail = clean[256:]
            self.pending = self.pending[256:]
        if chunks:
            self.ready = np.concatenate([self.ready, *chunks])
        result = self.ready[:len(samples)].copy()
        self.ready = self.ready[len(samples):]
        if len(result) != len(samples):
            raise OSError('Buffer del filtro spettrale non valido.')
        return result

    def process(self, samples, options=None):
        np = self.np
        if options is not None:
            self.options = dict(options)
        options = self.options
        raw = np.asarray(samples, np.float32).reshape(-1)
        if len(raw) != FRAME:
            raise ValueError('Il processore richiede blocchi di 480 campioni a 48 kHz.')
        strength = max(0, min(1, float(options.get('strength', 100)) / 100))
        mode = options.get('noiseMode', 'rnnoise') if options.get('suppression', True) and strength > 0 else 'off'
        if mode != self.previousMode:
            self.reset_spectral()
            self.dryDelay = [0.0] * 512 if mode == 'spectral' else []
            self.previousMode = mode
        dry = raw.copy()
        if mode == 'deepfilter':
            if self.deepfilter is None:
                from .deepfilter import DeepFilter
                self.deepfilter = DeepFilter()
            wet = self.deepfilter.process(raw, options.get('strength',100))
            # DF controls attenuation inside the model. Never mix undelayed raw
            # speech over a delayed neural output, which creates comb filtering.
            dry = wet
        elif mode == 'rnnoise':
            self.load_rnnoise()
            scaled = np.ascontiguousarray(raw * 32768, dtype=np.float32)
            output = np.empty(FRAME, np.float32)
            self.rn.rnnoise_process_frame(self.state, output.ctypes.data_as(C.POINTER(C.c_float)),
                                         scaled.ctypes.data_as(C.POINTER(C.c_float)))
            wet = output / 32768
            # Full RNNoise has 20 ms algorithmic delay. Align dry for a valid wet/dry blend.
            self.dryDelay.append(dry)
            dry = self.dryDelay.pop(0) if len(self.dryDelay) > 2 else np.zeros_like(raw)
        elif mode == 'spectral':
            wet = self.spectral(raw)
            self.dryDelay.extend(raw.tolist())
            dry = np.asarray(self.dryDelay[:FRAME], np.float32)
            del self.dryDelay[:FRAME]
        elif mode == 'gate':
            rms = float(np.sqrt(np.mean(raw * raw) + 1e-20))
            threshold = 10 ** (float(options.get('gateDb', -45)) / 20)
            target = 1.0 if rms >= threshold else 0.0
            previous = self.gate
            self.gate += (target - self.gate) * (.8 if target else .12)
            wet = raw * np.linspace(previous, self.gate, FRAME, dtype=np.float32)
        else:
            wet = raw
        output = ((1 - strength) * dry + strength * wet) * 10 ** (float(options.get('micGain', 0)) / 20)
        if options.get('muted'):
            output = np.zeros_like(raw)
        peak = float(np.max(np.abs(output)))
        target = min(1.0, .98 / max(peak, 1e-12))
        self.limiterGain = target if target < self.limiterGain else min(target,self.limiterGain+.02)
        output *= self.limiterGain
        return np.clip(output, -.98, .98).astype(np.float32)


class DeviceInfo(C.Structure):
    _fields_ = [('structVersion', C.c_int), ('name', C.c_char_p), ('hostApi', C.c_int),
                ('maxInputChannels', C.c_int), ('maxOutputChannels', C.c_int),
                ('defaultLowInputLatency', C.c_double), ('defaultLowOutputLatency', C.c_double),
                ('defaultHighInputLatency', C.c_double), ('defaultHighOutputLatency', C.c_double),
                ('defaultSampleRate', C.c_double)]


class StreamParams(C.Structure):
    _fields_ = [('device', C.c_int), ('channelCount', C.c_int), ('sampleFormat', C.c_ulong),
                ('suggestedLatency', C.c_double), ('hostApiSpecificStreamInfo', C.c_void_p)]


class PortAudio:
    def __init__(self):
        self.lib = C.CDLL(str(verify_binary('portaudio.dll')))
        lib = self.lib
        lib.Pa_GetErrorText.argtypes, lib.Pa_GetErrorText.restype = [C.c_int], C.c_char_p
        lib.Pa_GetDeviceInfo.argtypes, lib.Pa_GetDeviceInfo.restype = [C.c_int], C.POINTER(DeviceInfo)
        lib.Pa_HostApiTypeIdToHostApiIndex.argtypes = [C.c_int]
        lib.Pa_OpenStream.argtypes = [C.POINTER(C.c_void_p), C.POINTER(StreamParams), C.POINTER(StreamParams),
                                     C.c_double, C.c_ulong, C.c_ulong, C.c_void_p, C.c_void_p]
        for name in ('Pa_StartStream', 'Pa_StopStream', 'Pa_AbortStream', 'Pa_CloseStream'):
            getattr(lib, name).argtypes = [C.c_void_p]
        for name in ('Pa_ReadStream', 'Pa_WriteStream'):
            getattr(lib, name).argtypes = [C.c_void_p, C.c_void_p, C.c_ulong]
        lib.Pa_IsFormatSupported.argtypes = [C.POINTER(StreamParams), C.POINTER(StreamParams), C.c_double]
        self.check(lib.Pa_Initialize())
        self.initialized = True

    def check(self, error):
        if error < 0:
            raise OSError(self.lib.Pa_GetErrorText(error).decode('utf-8', 'replace'))

    def close(self):
        if self.initialized:
            self.lib.Pa_Terminate()
            self.initialized = False

    def device(self, name, direction):
        host = self.lib.Pa_HostApiTypeIdToHostApiIndex(13)  # WASAPI shared mode only.
        matches = []
        for index in range(self.lib.Pa_GetDeviceCount()):
            info = self.lib.Pa_GetDeviceInfo(index).contents
            if info.hostApi == host and getattr(info, 'maxInputChannels' if direction == 'input' else 'maxOutputChannels'):
                if info.name.decode('utf-8', 'replace').casefold() == name.casefold():
                    matches.append((index, info))
        if len(matches) != 1:
            raise OSError(f'Dispositivo non trovato o nome duplicato: {name}. Aggiorna la configurazione.')
        return matches[0]


def is_virtual_output(device):
    name = device['name'].casefold()
    return any(word in name for word in ('cable input', 'cable in ', 'voicemeeter input', 'virtual cable'))


class AudioEngine(QObject):
    status = Signal(str)
    meters = Signal(float, float)

    def __init__(self, plugin):
        super().__init__(plugin)
        self.plugin = plugin
        self.worker = None
        self.options = {}
        self.cancel = threading.Event()
        self.running = False

    def configure(self, options):
        self.options = dict(options)

    def start(self, source_id, target_id, options):
        if self.worker and self.worker.is_alive():
            raise OSError('Il flusso precedente è ancora in arresto.')
        snapshot = self.plugin.backend.snapshot()
        source = next((d for d in snapshot['inputs'] if d['id'] == source_id), None)
        target = next((d for d in snapshot['outputs'] if d['id'] == target_id), None)
        if not source or not target:
            raise OSError('Microfono o cavo virtuale non disponibile. Aggiorna i dispositivi.')
        if not is_virtual_output(target):
            raise OSError('La destinazione deve essere il lato di riproduzione del cavo virtuale, non le casse.')
        if source_id == self.plugin.context.getData('cableInputId', '') or any(word in source['name'].casefold() for word in ('cable output', 'cable out ', 'audio hub microphone')):
            raise OSError('Scegli il microfono fisico, non il ritorno del cavo virtuale.')
        self.configure(options)
        self.cancel.clear()
        self.running = True
        self.status.emit('Avvio…')
        self.worker = threading.Thread(target=self._run, args=(source['name'], target['name']), daemon=True,
                                       name='audio-hub-microphone')
        self.worker.start()

    def stop(self):
        self.cancel.set()
        if self.worker and self.worker.is_alive():
            self.worker.join(1.0)
        if self.worker and self.worker.is_alive():
            self.status.emit('Arresto del dispositivo in corso…')
            return
        self.running = False
        self.status.emit('Fermo')

    def _run(self, source_name, target_name):
        audio, processor, stream = None, None, C.c_void_p()
        error = None
        try:
            import numpy as np
            audio = PortAudio()
            source, source_info = audio.device(source_name, 'input')
            target, target_info = audio.device(target_name, 'output')
            latency = max(.02, float(self.options.get('bufferMs', 40)) / 1000)
            channels = min(2, target_info.maxOutputChannels)
            input_channels = min(2, source_info.maxInputChannels)
            inp = StreamParams(source, input_channels, 1, latency, None)
            out = StreamParams(target, channels, 1, latency, None)
            audio.check(audio.lib.Pa_IsFormatSupported(C.byref(inp), C.byref(out), RATE))
            processor = Processor(self.options)
            if self.options.get('noiseMode') == 'rnnoise':
                processor.load_rnnoise()
            audio.check(audio.lib.Pa_OpenStream(C.byref(stream), C.byref(inp), C.byref(out), RATE, FRAME, 0, None, None))
            audio.check(audio.lib.Pa_StartStream(stream))
            self.status.emit('In funzione · 48 kHz · elaborazione locale')
            data = np.empty(FRAME * input_channels, np.float32)
            count = 0
            while not self.cancel.is_set():
                code = audio.lib.Pa_ReadStream(stream, data.ctypes.data, FRAME)
                if code not in (0, -9981):  # input overflow can recover on the next block.
                    audio.check(code)
                mono = data.reshape(FRAME, input_channels).mean(axis=1)
                processed = processor.process(mono, self.options)
                # Soundboard: added after the noise filter so suppression never alters it.
                sounds = self.plugin.soundMixer.mix(FRAME)
                if sounds is not None and not self.options.get('muted'):
                    processed = np.clip(processed + sounds, -.98, .98).astype(np.float32)
                rendered = np.repeat(processed[:, None], channels, axis=1).reshape(-1) if channels > 1 else processed
                code = audio.lib.Pa_WriteStream(stream, rendered.ctypes.data, FRAME)
                if code not in (0, -9980):
                    audio.check(code)
                count += 1
                if count % 10 == 0:
                    self.meters.emit(float(np.sqrt(np.mean(mono * mono))), float(np.sqrt(np.mean(processed * processed))))
        except Exception as exc:
            error = str(exc)
        finally:
            if audio and stream.value:
                audio.lib.Pa_AbortStream(stream)
                audio.lib.Pa_CloseStream(stream)
            if processor:
                processor.close()
            if audio:
                audio.close()
            self.running = False
            self.status.emit('Errore: ' + error if error else 'Fermo')
