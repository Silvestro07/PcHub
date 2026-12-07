"""Synchronous DeepFilterNet3 inference through a small, version-pinned C bridge."""
import ctypes as C

class DeepFilter:
    def __init__(self):
        from .processing import verify_binary
        self.lib=C.CDLL(str(verify_binary('deepfilter.dll')))
        lib=self.lib
        lib.dfgui_create.argtypes=[C.c_size_t,C.c_float,C.c_float,C.c_int]
        lib.dfgui_create.restype=C.c_void_p
        lib.dfgui_free.argtypes=[C.c_void_p]
        for name in ('dfgui_get_frame_length','dfgui_get_sample_rate'):
            getattr(lib,name).argtypes=[C.c_void_p]
            getattr(lib,name).restype=C.c_size_t
        lib.dfgui_set_atten_lim.argtypes=[C.c_void_p,C.c_float]
        lib.dfgui_process_frame.argtypes=[C.c_void_p,C.POINTER(C.c_float),C.POINTER(C.c_float)]
        lib.dfgui_process_frame.restype=C.c_float
        self.state=lib.dfgui_create(1,60.0,0.0,0)
        if not self.state: raise OSError('DeepFilterNet3 non inizializzato.')
        if lib.dfgui_get_frame_length(self.state)!=480 or lib.dfgui_get_sample_rate(self.state)!=48000:
            self.close(); raise OSError('Formato DeepFilterNet3 inatteso.')
        self.attenuation=None

    def process(self, samples, strength):
        import numpy as np
        attenuation=max(0,min(60,float(strength)*.6))
        if attenuation!=self.attenuation:
            self.lib.dfgui_set_atten_lim(self.state,attenuation)
            self.attenuation=attenuation
        data=np.ascontiguousarray(samples,dtype=np.float32)
        output=np.empty_like(data)
        self.lib.dfgui_process_frame(self.state,data.ctypes.data_as(C.POINTER(C.c_float)),
                                    output.ctypes.data_as(C.POINTER(C.c_float)))
        if not np.isfinite(output).all(): raise OSError('DeepFilterNet3 ha prodotto un blocco non valido.')
        return output

    def close(self):
        if self.state:
            self.lib.dfgui_free(self.state); self.state=None
