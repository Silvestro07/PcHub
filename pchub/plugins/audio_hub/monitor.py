"""Local copy of the soundboard on the user's own output (headphones/speakers).

The output stream is opened when a sound starts and closed shortly after the last one ends."""
import threading
from .soundboard import SoundMixer

IDLE_BLOCKS = 30            # ~0.3 s of silence before the stream closes.


class Monitor:
    def __init__(self, on_error=None):
        self.mixer = SoundMixer()
        self.lock = threading.Lock()
        self.running = False
        self.on_error = on_error

    def play(self, sound_id, samples, gain, device_name):
        self.mixer.play(sound_id, samples, gain)
        with self.lock:
            if self.running:
                return
            self.running = True
        threading.Thread(target=self._run, args=(device_name,), daemon=True, name='audio-hub-soundboard-monitor').start()

    def stop(self, sound_id=None):
        self.mixer.stop(sound_id)

    def _run(self, device_name):
        from .processing import PortAudio, StreamParams, C, RATE, FRAME
        import numpy as np
        audio, stream, error = None, C.c_void_p(), None
        try:
            audio = PortAudio()
            index, info = audio.device(device_name, 'output')
            channels = min(2, info.maxOutputChannels)
            parameters = StreamParams(index, channels, 1, .03, None)
            audio.check(audio.lib.Pa_OpenStream(C.byref(stream), None, C.byref(parameters), RATE, FRAME, 0, None, None))
            audio.check(audio.lib.Pa_StartStream(stream))
            idle = 0
            while True:
                block = self.mixer.mix(FRAME)
                if block is None:
                    idle += 1
                    with self.lock:
                        if idle >= IDLE_BLOCKS and not self.mixer.playing():
                            self.running = False
                            break
                    block = np.zeros(FRAME, np.float32)
                else:
                    idle = 0
                block = np.clip(block, -.98, .98).astype(np.float32)
                rendered = np.ascontiguousarray(np.repeat(block[:, None], channels, axis=1).reshape(-1)) if channels > 1 else block
                code = audio.lib.Pa_WriteStream(stream, rendered.ctypes.data, FRAME)
                if code not in (0, -9980):      # output underflow recovers on the next block.
                    audio.check(code)
        except Exception as exc:
            error = str(exc)
            self.mixer.stop()
            with self.lock:
                self.running = False
        finally:
            if audio and stream.value:
                audio.lib.Pa_AbortStream(stream)
                audio.lib.Pa_CloseStream(stream)
            if audio:
                audio.close()
        if error and self.on_error:
            try:
                self.on_error('Soundboard in cuffia: ' + error)
            except RuntimeError:
                pass
