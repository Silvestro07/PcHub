"""Small, dependency-free Windows Core Audio adapter. All calls on its owning thread."""
import ctypes as C
from ctypes import wintypes as W
import os
import uuid
from contextlib import contextmanager


class GUID(C.Structure):
    _fields_ = [('data', C.c_ubyte * 16)]

    def __init__(self, value):
        super().__init__()
        self.data[:] = uuid.UUID(value).bytes_le


class PropertyKey(C.Structure):
    _fields_ = [('fmtid', GUID), ('pid', W.DWORD)]


class VariantData(C.Union):
    _fields_ = [('text', C.c_void_p), ('alignment', C.c_ulonglong),
                ('storage', C.c_void_p * 2)]


class PropVariant(C.Structure):
    _fields_ = [('vt', C.c_ushort), ('reserved', C.c_ushort * 3), ('value', VariantData)]


ENUMERATOR = 'A95664D2-9614-4F35-A746-DE8DB63617E6'
ENDPOINT = '5CDF2C82-841E-4546-9722-0CF74078229A'
MANAGER = '77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F'
CONTROL2 = 'BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D'
SIMPLE = '87CE5498-68D6-44E5-9215-6DA47EF883D8'


def scalar(percent):
    return max(0.0, min(1.0, float(percent) / 100))


def check(hr):
    if hr < 0:
        raise OSError(f'Windows Audio: HRESULT 0x{hr & 0xffffffff:08X}')


class Com:
    def __init__(self, pointer):
        self.ptr = pointer

    def call(self, slot, types=(), args=(), result=C.c_long):
        table = C.cast(self.ptr, C.POINTER(C.POINTER(C.c_void_p))).contents
        fn = C.WINFUNCTYPE(result, C.c_void_p, *types)(table[slot])
        value = fn(self.ptr, *args)
        if result == C.c_long:
            check(value)
        return value

    def out(self, slot, kind=C.c_void_p, types=(), args=()):
        value = kind()
        self.call(slot, (*types, C.POINTER(kind)), (*args, C.byref(value)))
        return value

    def query(self, iid):
        guid = GUID(iid)
        return Com(self.out(0, types=(C.POINTER(GUID),), args=(C.byref(guid),)))

    def text(self, slot):
        pointer = self.out(slot)
        try:
            return C.wstring_at(pointer) if pointer.value else ''
        finally:
            C.windll.ole32.CoTaskMemFree(pointer)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.ptr:
            self.call(2, result=C.c_ulong)
            self.ptr = None


class WindowsAudio:
    def __init__(self):
        if os.name != 'nt':
            raise OSError('Audio Hub requires Windows 10 or 11.')
        self.ole = C.WinDLL('ole32')
        self.ole.CoInitializeEx.argtypes = [C.c_void_p, W.DWORD]
        self.ole.CoCreateInstance.argtypes = [C.POINTER(GUID), C.c_void_p, W.DWORD,
                                             C.POINTER(GUID), C.POINTER(C.c_void_p)]
        self.ole.CoTaskMemFree.argtypes = [C.c_void_p]
        self.ole.PropVariantClear.argtypes = [C.POINTER(PropVariant)]
        hr = self.ole.CoInitializeEx(None, 2)
        self.initialized = hr in (0, 1)
        if hr != -2147417850:  # RPC_E_CHANGED_MODE: use host's existing apartment.
            check(hr)
        try:
            self.enumerator = self.create('BCDE0395-E52F-467C-8E3D-C4579291692E', ENUMERATOR)
        except Exception:
            if self.initialized:
                self.ole.CoUninitialize()
                self.initialized = False
            raise

    def create(self, clsid, iid):
        result = C.c_void_p()
        check(self.ole.CoCreateInstance(C.byref(GUID(clsid)), None, 1,
                                       C.byref(GUID(iid)), C.byref(result)))
        return Com(result)

    def close(self):
        if getattr(self, 'enumerator', None):
            self.enumerator.__exit__()
            self.enumerator = None
        if self.initialized:
            self.ole.CoUninitialize()
            self.initialized = False

    def device(self, device_id):
        return Com(self.enumerator.out(5, types=(W.LPCWSTR,), args=(device_id,)))

    def activate(self, device, iid):
        return Com(device.out(3, types=(C.POINTER(GUID), W.DWORD, C.c_void_p),
                              args=(C.byref(GUID(iid)), 23, None)))

    def default_id(self, flow, role=1):
        try:
            with Com(self.enumerator.out(4, types=(C.c_int, C.c_int), args=(flow, role))) as dev:
                return dev.text(5)
        except OSError:
            return None

    def name(self, device):
        with Com(device.out(4, types=(W.DWORD,), args=(0,))) as store:
            key = PropertyKey(GUID('A45C254E-DF1C-4EFD-8020-67D146A850E0'), 14)
            value = PropVariant()
            store.call(5, (C.POINTER(PropertyKey), C.POINTER(PropVariant)),
                       (C.byref(key), C.byref(value)))
            try:
                return C.wstring_at(value.value.text) if value.vt == 31 and value.value.text else 'Audio device'
            finally:
                self.ole.PropVariantClear(C.byref(value))

    def endpoints(self, flow):
        result = []
        default = self.default_id(flow)
        with Com(self.enumerator.out(3, types=(C.c_int, W.DWORD), args=(flow, 1))) as devices:
            count = devices.out(3, W.UINT).value
            for index in range(count):
                try:
                    with Com(devices.out(4, types=(W.UINT,), args=(index,))) as dev:
                        device_id = dev.text(5)
                        with self.activate(dev, ENDPOINT) as volume:
                            result.append(dict(id=device_id, name=self.name(dev), default=device_id == default,
                                               volume=round(volume.out(9, C.c_float).value * 100),
                                               muted=bool(volume.out(15, W.BOOL).value)))
                except OSError:
                    continue  # A device may disappear while enumerating.
        return result

    @contextmanager
    def sessions(self, device_id):
        with self.device(device_id) as dev, self.activate(dev, MANAGER) as manager:
            with Com(manager.out(5)) as sessions:
                yield sessions

    def session_rows(self, device):
        rows = []
        with self.sessions(device['id']) as sessions:
            for index in range(sessions.out(3, C.c_int).value):
                try:
                    with Com(sessions.out(4, types=(C.c_int,), args=(index,))) as base:
                        with base.query(CONTROL2) as control, base.query(SIMPLE) as volume:
                            state = control.out(3, C.c_int).value
                            if state == 2:
                                continue
                            pid = control.out(14, W.DWORD).value
                            label = control.text(4)
                            path = process_path(pid)
                            name = os.path.basename(path).removesuffix('.exe') if path else ''
                            rows.append(dict(id=control.text(13), device=device['id'], output=device['name'],
                                             pid=pid, app_key=path.casefold() if path else ('system' if not pid else f'pid:{pid}'),
                                             name=name or label or ('System sounds' if not pid else f'PID {pid}'),
                                             active=state == 1, volume=round(volume.out(4, C.c_float).value * 100),
                                             muted=bool(volume.out(6, W.BOOL).value)))
                except OSError:
                    continue
        return rows

    def snapshot(self):
        outputs, inputs = self.endpoints(0), self.endpoints(1)
        sessions = []
        failures = []
        for device in outputs:
            try:
                sessions.extend(self.session_rows(device))
            except OSError as error:
                failures.append(str(error))
        return dict(outputs=outputs, inputs=inputs, sessions=sessions,
                    mixer_error=failures[0] if outputs and len(failures) == len(outputs) else '')

    def set_endpoint(self, device_id, volume=None, muted=None):
        with self.device(device_id) as dev, self.activate(dev, ENDPOINT) as endpoint:
            if volume is not None:
                endpoint.call(7, (C.c_float, C.c_void_p), (scalar(volume), None))
            if muted is not None:
                endpoint.call(14, (W.BOOL, C.c_void_p), (bool(muted), None))

    def set_session(self, device_id, session_id, volume=None, muted=None):
        with self.sessions(device_id) as sessions:
            for index in range(sessions.out(3, C.c_int).value):
                with Com(sessions.out(4, types=(C.c_int,), args=(index,))) as base:
                    with base.query(CONTROL2) as control:
                        if control.text(13) != session_id:
                            continue
                    with base.query(SIMPLE) as simple:
                        if volume is not None:
                            simple.call(3, (C.c_float, C.c_void_p), (scalar(volume), None))
                        if muted is not None:
                            simple.call(5, (W.BOOL, C.c_void_p), (bool(muted), None))
                    return
        raise OSError('La sessione audio è terminata. Aggiorna il mixer.')

    def set_default(self, device_id):
        # PolicyConfig is the Windows desktop interface also used by audio switchers.
        # It is undocumented; failures are surfaced instead of claiming success.
        with self.create('870AF99C-171D-4F9E-AF0D-E63DF40C2BC9',
                         'F8679F50-850A-41CF-9C72-430F290290C8') as policy:
            for role in (0, 1, 2):
                policy.call(13, (W.LPCWSTR, C.c_int), (device_id, role))

    def rename(self, device_id, name):
        name = str(name).strip()
        if not name or len(name) > 80:
            raise ValueError('Il nome deve contenere da 1 a 80 caratteri.')
        if not device_id.startswith('{0.0.1.'):
            raise ValueError('Seleziona un dispositivo di registrazione.')
        # Windows' policy service owns endpoint names. A property-store write can
        # be refused even after elevation; use the same service as Sound Settings.
        key = PropertyKey(GUID('B3F8FA53-0004-438E-9003-51A46E139BFC'), 6)
        buffer = C.create_unicode_buffer(name)
        value = PropVariant()
        value.vt = 31
        value.value.text = C.cast(buffer, C.c_void_p).value
        with self.create('870AF99C-171D-4F9E-AF0D-E63DF40C2BC9',
                         'F8679F50-850A-41CF-9C72-430F290290C8') as policy:
            policy.call(12, (W.LPCWSTR, W.BOOL, C.POINTER(PropertyKey), C.POINTER(PropVariant)),
                        (device_id, False, C.byref(key), C.byref(value)))
        # AudioSrv updates the composed friendly name asynchronously. The page
        # polls the real device name before confirming success to the user.
        return name


def process_path(pid):
    if not pid:
        return ''
    kernel = C.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    kernel.OpenProcess.restype = W.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)]
    kernel.CloseHandle.argtypes = [W.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return ''
    try:
        size, buffer = W.DWORD(32768), C.create_unicode_buffer(32768)
        if kernel.QueryFullProcessImageNameW(handle, 0, buffer, C.byref(size)):
            return buffer.value
        return ''
    finally:
        kernel.CloseHandle(handle)


def process_name(pid):
    return os.path.basename(process_path(pid)).removesuffix('.exe')
