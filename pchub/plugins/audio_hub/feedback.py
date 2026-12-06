"""Short local confirmation cues, scaled per sound without changing system volume."""
import threading
from PySide6.QtCore import QObject, Signal, Slot

def render_cue(kind, volume):
    import numpy as np
    notes={'on':(550,825),'off':(825,550),'change':(660,),'error':(260,260)}.get(kind,(660,))
    parts=[]
    for frequency in notes:
        length=2400
        t=np.arange(length,dtype=np.float32)/48000
        envelope=np.sin(np.pi*np.arange(length)/length)**2
        parts.append(np.sin(2*np.pi*frequency*t)*envelope*.18*max(0,min(100,volume))/100)
        parts.append(np.zeros(240,np.float32))
    return np.ascontiguousarray(np.concatenate(parts),dtype=np.float32)

class Feedback(QObject):
    finished=Signal(object)
    def __init__(self,parent):
        super().__init__(parent)
        self.lock=threading.Lock()
        self.finished.connect(self._finished)

    @Slot(object)
    def _finished(self,callback):
        if callback: callback()

    def play(self,kind,volume,output_name,callback=None):
        def worker():
            try:
                with self.lock:
                    from .processing import PortAudio,StreamParams,C,RATE
                    import numpy as np
                    audio,stream=None,C.c_void_p()
                    try:
                        audio=PortAudio()
                        index,info=audio.device(output_name,'output')
                        channels=min(2,info.maxOutputChannels)
                        parameter=StreamParams(index,channels,1,.02,None)
                        audio.check(audio.lib.Pa_OpenStream(C.byref(stream),None,C.byref(parameter),RATE,0,0,None,None))
                        audio.check(audio.lib.Pa_StartStream(stream))
                        tone=render_cue(kind,volume)
                        samples=np.repeat(tone[:,None],channels,axis=1).reshape(-1) if channels>1 else tone
                        audio.check(audio.lib.Pa_WriteStream(stream,samples.ctypes.data,len(tone)))
                        audio.lib.Pa_StopStream(stream)
                    finally:
                        if audio and stream.value: audio.lib.Pa_CloseStream(stream)
                        if audio: audio.close()
            except Exception:
                pass  # A failed confirmation must never prevent mute or restore.
            finally:
                try: self.finished.emit(callback)
                except RuntimeError: pass
        threading.Thread(target=worker,daemon=True,name='audio-hub-feedback').start()
