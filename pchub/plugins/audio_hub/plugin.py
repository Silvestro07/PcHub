"""Audio Hub: mixer, global controls and local microphone processing for PC Hub."""
from PySide6.QtCore import QTimer, Signal
import time
import uuid
from pathlib import Path
from pchub.core.i18n import T
from pchub.core.plugin_api import PluginBase, HomeWidgetSpec, TrayEntry
from pchub.core.settings_schema import HotkeySetting, Section, Slider, Toggle, Choice, TextInput
from .audio import WindowsAudio
from .soundboard import SoundMixer, KeyTracker, decode_wav, trim, generic, RATE

CONFIRM_SECONDS = 10
SOUND_KEY_MODES = [('stop', 'Ferma il suono'), ('restart', 'Fa ripartire il suono da capo')]
NOISE_KEY_MODES = [('toggle', 'Premi per attivare / disattivare'), ('hold', 'Tieni premuto per disattivare')]

KEYS = [
    ('allHotkey', 'Muto totale / ripristina', 'toggleAll', 'Ctrl+Alt+F10'),
    ('micHotkey', 'Muto microfono', 'toggleMic', 'Ctrl+Alt+M'),
    ('outputHotkey', 'Muto uscita corrente', 'toggleOutput', ''),
    ('volumeUpHotkey', 'Volume uscita +', 'outputUp', ''),
    ('volumeDownHotkey', 'Volume uscita −', 'outputDown', ''),
    ('micUpHotkey', 'Livello microfono +', 'micUp', ''),
    ('micDownHotkey', 'Livello microfono −', 'micDown', ''),
    ('cycleHotkey', 'Prossima uscita audio', 'cycleOutput', ''),
    ('cycleMicHotkey', 'Prossimo microfono', 'cycleInput', ''),
    ('appUpHotkey', 'Volume app selezionata +', 'appUp', ''),
    ('appDownHotkey', 'Volume app selezionata −', 'appDown', ''),
    ('appMuteHotkey', 'Muto app selezionata', 'toggleSelectedApp', ''),
    ('processHotkey', 'Avvia / ferma microfono virtuale', 'toggleProcessing', ''),
    ('suppressHotkey', 'Attiva / escludi soppressione', 'toggleSuppression', ''),
    ('modeHotkey', 'Prossimo filtro rumore', 'cycleMode', ''),
    ('refreshHotkey', 'Aggiorna dispositivi e mixer', 'refresh', ''),
]
MODES = [('deepfilter','DeepFilterNet3 · qualità voce'),('rnnoise', 'RNNoise · CPU leggero'), ('spectral', 'Spettrale · rumore costante'),
         ('gate', 'Gate · base e leggero'), ('off', 'Nessun filtro')]

class Plugin(PluginBase):
    pluginId = 'audio_hub'
    name = T('Audio Hub', 'Audio Hub')
    description = T('Mixer app, controlli rapidi, microfono con riduzione del rumore e soundboard.',
                    'App mixer, quick controls, microphone noise reduction and soundboard.')
    icon, version, author = 'headphones', '2.3.0', 'PC Hub'
    settingsInPage = True
    changed = Signal()
    settingUpdated = Signal(str, object)
    keyEvent = Signal(int, bool)
    monitorError = Signal(str)
    settingsSchema = [
        Section('Controlli e aspetto'),
        Slider('volumeStep', 'Passo volume delle scorciatoie', 1, 20, 5, suffix='%'),
        Slider('refreshMs', 'Aggiornamento mixer', 500, 5000, 1500, step=100, suffix=' ms', pinnable=False),
        Toggle('rememberApps', 'Ricorda volume e muto delle app', True),
        Toggle('showInactive', 'Mostra anche le app in pausa', True),
        Toggle('compact', 'Righe compatte nel mixer', True),
        Toggle('sounds','Suoni di conferma',True),
        Slider('soundVolume','Volume dei suoni',0,100,45,suffix='%'),
        Section('Microfono virtuale'),
        TextInput('virtualName', 'Nome del microfono virtuale', 'Audio Hub Microphone'),
        Toggle('autoMic','Microfono sempre attivo con PC Hub · avvio e riconnessione automatici',True),
        Choice('noiseMode', 'Filtro rumore', MODES, 'deepfilter'),
        Toggle('suppression', 'Soppressione abilitata', True),
        Slider('strength', 'Intensità del filtro', 0, 100, 100, suffix='%'),
        Slider('gateDb', 'Soglia gate', -70, -15, -45, suffix=' dB'),
        Slider('micGain', 'Guadagno microfono elaborato', -12, 18, 0, suffix=' dB'),
        Slider('bufferMs', 'Buffer del microfono', 20, 150, 40, step=10, suffix=' ms'),
        Section('Soundboard e tasto anti-rumore'),
        Slider('soundboardVolume', 'Volume generale della soundboard', 0, 150, 100, suffix='%'),
        Choice('soundKeyMode', 'Premendo di nuovo il tasto di un suono in riproduzione', SOUND_KEY_MODES, 'stop',
               pinnable=False),
        Toggle('soundboardMonitor', 'Senti anche tu i suoni · uscita predefinita di Windows', True),
        Slider('monitorVolume', 'Volume dei suoni in cuffia', 0, 150, 80, suffix='%'),
        Choice('noiseKeyMode', 'Comportamento del tasto anti-rumore', NOISE_KEY_MODES, 'toggle', pinnable=False),
        Section('Scorciatoie globali · lascia vuoto per disabilitare'),
        *[HotkeySetting(key, label, action=action, default=default, icon='keyboard')
          for key, label, action, default in KEYS],
    ]

    def __init__(self, context):
        super().__init__(context)
        self.backend = None
        self.data = dict(outputs=[], inputs=[], sessions=[])
        self.error = ''
        self.allMuted, self.muteRestore, self._refreshing = False, {}, False
        self.engine, self.processingStatus = None, 'Fermo'
        self.appPrefs = context.getData('appPrefs', {})
        self.seenSessions = set()
        self.selectedApp = context.getData('selectedApp', '')
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.feedback=None
        self._mutePending=False
        self.pendingRestore={}
        self._cueToken=0
        self._outputPending={}
        self.manualPause=False
        self.nextReconnect=0
        self._stopping=False
        self._manualEngine=False
        self.soundMixer = SoundMixer()
        from .monitor import Monitor
        self.monitor = Monitor(self.monitorError.emit)
        self.monitorError.connect(self.fail)
        self.keyTracker = KeyTracker()
        self.sounds = [dict(s) for s in context.getData('soundboard', []) if isinstance(s, dict)]
        self.noiseKeys = list(context.getData('noiseKeys', []))
        self.soundCache = {}
        self.suppressionHeld = False
        self.capture = None
        self._capturing = False
        self._hooked = False
        self.captureTimer = QTimer(self)
        self.captureTimer.setInterval(250)
        self.captureTimer.timeout.connect(self._captureTick)
        self.keyEvent.connect(self._handleKey)
        self.keyTracker.set_bindings(self.bindings())

    def start(self):
        if self.backend:
            return
        try:
            self._stopping=False
            self.manualPause=False
            self.nextReconnect=0
            self.backend = WindowsAudio()
            if not self.context.getData('upgrade21',False):
                self.setSetting('noiseMode','deepfilter')
                self.context.setData('upgrade21',True)
            self.seenSessions.clear()
            self.muteRestore = self.context.getData('muteRestore', {})
            if self.muteRestore:
                self.restoreAll()
            self.refresh()
            self.timer.start(int(self.setting('refreshMs') or 1500))
        except Exception as error:
            self.error = str(error)
            self.changed.emit()
        self._syncHook()

    def stop(self):
        self._stopping=True
        self.cancelCapture()
        self._syncHook()
        self.keyTracker.reset()
        self.suppressionHeld = False
        self.soundMixer.stop()
        self.monitor.stop()
        self._cueToken+=1
        self._outputPending.clear()
        if self._mutePending:
            self.muteRestore=self.pendingRestore
        self._mutePending=False
        self.timer.stop()
        if self.engine:
            self.engine.stop()
        if self.backend:
            self.restoreAll()
            self.backend.close()
            self.backend = None
        self.changed.emit()

    def refresh(self):
        if not self.backend or self._refreshing:
            return
        self._refreshing = True
        try:
            self.data = self.backend.snapshot()
            if not self.allMuted and self.muteRestore:
                available = {d['id'] for d in self.data['outputs'] + self.data['inputs']}
                for device_id in list(self.muteRestore):
                    if device_id in available:
                        self.backend.set_endpoint(device_id, muted=self.muteRestore[device_id])
                        for device in self.data['outputs'] + self.data['inputs']:
                            if device['id'] == device_id:
                                device['muted'] = self.muteRestore[device_id]
                        del self.muteRestore[device_id]
                self.context.setData('muteRestore', self.muteRestore)
            if self.allMuted:
                for device in self.data['outputs'] + self.data['inputs']:
                    if device['id'] not in self.muteRestore:
                        self.muteRestore[device['id']] = device['muted']
                        self.context.setData('muteRestore', self.muteRestore)
                    if not device['muted']:
                        self.backend.set_endpoint(device['id'], muted=True)
                        device['muted'] = True
            if self.setting('rememberApps'):
                for session in self.data['sessions']:
                    session_key = (session['device'], session['id'])
                    if session_key in self.seenSessions:
                        continue
                    pref = self.appPrefs.get(session.get('app_key', ''), {})
                    changes = {key: value for key, value in pref.items()
                               if key in ('volume', 'muted') and session.get(key) != value}
                    if changes:
                        try:
                            self.backend.set_session(session['device'], session['id'], **changes)
                            session.update(changes)
                        except OSError:
                            continue
            self.seenSessions = {(s['device'], s['id']) for s in self.data['sessions']}
            self.error = ''
        except Exception as error:
            self.error = str(error)
            self.data = dict(outputs=[], inputs=[], sessions=[])
        finally:
            self._refreshing = False
        self.ensureMicrophone()
        self.changed.emit()

    def perform(self, method, *args, _quiet=False, **kwargs):
        if not self.backend:
            return
        if not _quiet and method=='set_endpoint' and 'muted' in kwargs:
            self._outputPending.pop(args[0],None)
        output=self.default('outputs')
        if not _quiet and method=='set_endpoint' and kwargs.get('muted') is True and output and args[0]==output['id']:
            device_id=args[0]
            token=object()
            backend=self.backend
            self._outputPending[device_id]=token
            def apply():
                if self._stopping or self.backend is not backend or self._outputPending.get(device_id) is not token:
                    return
                del self._outputPending[device_id]
                self.perform(method,*args,_quiet=True,**kwargs)
            self.cue('off',apply)
            QTimer.singleShot(1000,self,apply)
            return
        try:
            getattr(self.backend, method)(*args, **kwargs)
        except Exception as error:
            self.fail(error)
            return
        self.refresh()
        if not _quiet:
            if 'muted' in kwargs: self.cue('off' if kwargs['muted'] else 'on')
            elif method=='set_default': self.cue('change')

    def cue(self,kind,callback=None):
        output=self.default('outputs')
        if not self.setting('sounds') or not self.setting('soundVolume') or not output or output['muted']:
            if callback: callback()
            return
        if self.feedback is None:
            from .feedback import Feedback
            self.feedback=Feedback(self)
        self.feedback.play(kind,int(self.setting('soundVolume')),output['name'],callback)

    def fail(self, error):
        self.error = str(error)
        self.context.notify('Audio Hub', self.error)
        self.changed.emit()

    def default(self, kind):
        return next((d for d in self.data[kind] if d['default']), None)

    def toggle(self, kind):
        if self.allMuted:
            return self.fail('Muto totale attivo: premi Ripristina audio prima di modificare il muto.')
        self.refresh()
        item = self.default(kind)
        if item:
            pending=item['id'] in self._outputPending
            self.perform('set_endpoint', item['id'], muted=False if pending else not item['muted'])
        else:
            self.fail('Nessun dispositivo predefinito disponibile.')

    def toggleMic(self): self.toggle('inputs')
    def toggleOutput(self): self.toggle('outputs')

    def toggleAll(self):
        if not self.backend:
            return
        self._outputPending.clear()
        if self._mutePending:
            self._cueToken+=1
            self._mutePending=False
            self.muteRestore=self.pendingRestore
            self.pendingRestore={}
            self.restoreAll()
            self.refresh()
            self.changed.emit()
            return
        if self.allMuted:
            self.restoreAll()
            self.refresh()
            self.cue('on')
        else:
            self.refresh()
            self._mutePending=True
            self.pendingRestore=self.muteRestore | {d['id']:d['muted'] for d in self.data['outputs']+self.data['inputs']}
            self.context.setData('muteRestore',self.pendingRestore)
            # Microphones are silenced immediately; only speakers wait for the
            # short acknowledgement, so speech never leaks during the cue.
            for device in self.data['inputs']:
                try: self.backend.set_endpoint(device['id'],muted=True)
                except OSError: pass
            self.updateEngine()
            self._cueToken+=1
            token=self._cueToken
            def apply():
                if token!=self._cueToken or not self._mutePending or not self.backend or self._stopping: return
                self._mutePending=False
                self.allMuted = True
                self.muteRestore = self.pendingRestore
                self.pendingRestore={}
                self.context.setData('muteRestore', self.muteRestore)
                self.updateEngine()
                self.refresh()
            self.cue('off',apply)
            QTimer.singleShot(1000,self,apply)
        self.refresh()

    def restoreAll(self):
        pending = {}
        for device_id, muted in self.muteRestore.items():
            try:
                self.backend.set_endpoint(device_id, muted=muted)
            except OSError:
                pending[device_id] = muted
        self.muteRestore = pending
        self.context.setData('muteRestore', pending)
        self.allMuted = False
        self.updateEngine()
        if pending:
            self.context.notify('Audio Hub', 'Dispositivi scollegati: il ripristino verrà ritentato al prossimo avvio.')

    def step(self, kind, direction):
        self.refresh()
        device = self.default(kind)
        if device:
            value = max(0, min(100, device['volume'] + direction * int(self.setting('volumeStep') or 5)))
            self.perform('set_endpoint', device['id'], volume=value)

    def outputUp(self): self.step('outputs', 1)
    def outputDown(self): self.step('outputs', -1)
    def micUp(self): self.step('inputs', 1)
    def micDown(self): self.step('inputs', -1)

    def cycle(self, kind):
        self.refresh()
        devices = self.data[kind]
        if devices:
            index = next((i for i, d in enumerate(devices) if d['default']), -1)
            self.perform('set_default', devices[(index + 1) % len(devices)]['id'])

    def cycleOutput(self): self.cycle('outputs')
    def cycleInput(self): self.cycle('inputs')

    def apps(self):
        groups = {}
        for session in self.data['sessions']:
            key = session.get('app_key') or session['name'].casefold()
            if key not in groups:
                groups[key] = dict(key=key, name=session['name'], sessions=[], active=False)
            group = groups[key]
            group['sessions'].append(session)
            group['active'] |= session['active']
        for group in groups.values():
            group['volume'] = max(s['volume'] for s in group['sessions'])
            group['muted'] = all(s['muted'] for s in group['sessions'])
            group['output'] = ' · '.join(sorted({s['output'] for s in group['sessions']}))
        return sorted(groups.values(), key=lambda g: g['name'].casefold())

    def setApp(self, key, **values):
        if not self.backend:
            return
        if 'volume' in values:
            values['volume'] = max(0, min(100, int(values['volume'])))
        errors, applied = [], 0
        for session in self.data['sessions']:
            if (session.get('app_key') or session['name'].casefold()) == key:
                try:
                    self.backend.set_session(session['device'], session['id'], **values)
                    applied += 1
                except OSError as error:
                    errors.append(str(error))
        if applied:
            self.appPrefs.setdefault(key, {}).update(values)
            self.context.setData('appPrefs', self.appPrefs)
        self.refresh()
        if errors:
            self.fail(errors[0])
        elif 'muted' in values:
            self.cue('off' if values['muted'] else 'on')

    def setAppVolume(self, key, value): self.setApp(key, volume=value)
    def setAppMute(self, key, value): self.setApp(key, muted=value)

    def selectApp(self, key):
        self.selectedApp = key
        self.context.setData('selectedApp', key)
        self.changed.emit()

    def selected(self):
        app = next((g for g in self.apps() if g['key'] == self.selectedApp), None)
        if app is None:
            self.fail('Scegli un’app nel menu "App per le scorciatoie" del mixer.')
        return app

    def appStep(self, direction):
        self.refresh()
        app = self.selected()
        if app:
            self.setAppVolume(app['key'], app['volume'] + direction * int(self.setting('volumeStep') or 5))

    def appUp(self): self.appStep(1)
    def appDown(self): self.appStep(-1)

    def toggleSelectedApp(self):
        self.refresh()
        app = self.selected()
        if app:
            self.setAppMute(app['key'], not app['muted'])

    def engineOptions(self):
        options = {k: self.setting(k) for k in ('noiseMode', 'suppression', 'strength', 'gateDb', 'micGain', 'bufferMs')}
        options['suppression'] = bool(options['suppression']) and not self.suppressionHeld
        return options | {'muted': self.allMuted or self._mutePending}

    def updateEngine(self):
        if self.allMuted or self._mutePending:
            self.monitor.stop()
        if self.engine:
            self.engine.configure(self.engineOptions())

    def onSettingChanged(self, key, value):
        if key == 'refreshMs':
            self.timer.setInterval(int(value))
        self.updateEngine()
        if key=='suppression': self.cue('on' if value else 'off')
        elif key=='noiseMode': self.cue('change')
        if key=='soundboardMonitor' and not value:
            self.monitor.stop()
        if key=='noiseKeyMode' and self.suppressionHeld:
            self.suppressionHeld=False
            self.updateEngine()
        if key=='autoMic':
            self.manualPause=not bool(value)
            self.nextReconnect=0
            if not value and self.engine: self.engine.stop()
            self.ensureMicrophone()
        self.settingUpdated.emit(key, value)
        self.changed.emit()

    def toggleSuppression(self): self.setSetting('suppression', not bool(self.setting('suppression')))

    def cycleMode(self):
        keys = [key for key, _ in MODES]
        current = self.setting('noiseMode')
        self.setSetting('noiseMode', keys[(keys.index(current) + 1) % len(keys)] if current in keys else keys[0])

    def toggleProcessing(self):
        if self.engine and self.engine.running:
            self.manualPause=True
            self.engine.stop()
            self.cue('off')
            return
        self.manualPause=False
        self.startProcessing(manual=True)

    def ensureMicrophone(self):
        if self._stopping or not self.backend or self.manualPause or not self.setting('autoMic'): return
        if self.engine and self.engine.running: return
        if time.monotonic()<self.nextReconnect: return
        source=self.context.getData('sourceId',''); target=self.context.getData('cableOutputId','')
        if not source or not target: return
        ids={d['id'] for d in self.data['inputs']+self.data['outputs']}
        if source not in ids or target not in ids:
            self.processingStatus='In attesa del dispositivo · riconnessione automatica'
            return
        self.nextReconnect=time.monotonic()+5
        self.startProcessing(manual=False)

    def startProcessing(self,manual=False):
        if not self.backend:
            return self.fail('Avvia il plugin prima di attivare il microfono virtuale.')
        source, target = self.context.getData('sourceId', ''), self.context.getData('cableOutputId', '')
        if not source or not target:
            return self.fail('Completa la configurazione nella scheda Microfono e filtri.')
        try:
            self._manualEngine=manual
            if not self.engine:
                from .processing import AudioEngine
                self.engine = AudioEngine(self)
                self.engine.status.connect(self._engineStatus)
            self.engine.start(source, target, self.engineOptions())
        except Exception as error:
            self.processingStatus='In attesa · '+str(error)
            self.nextReconnect=time.monotonic()+5
            log=getattr(self.context,'log',None)
            if log: log.warning('Microphone start failed: %s',error)
            if manual: self.fail(error)

    def _engineStatus(self, status):
        self.processingStatus = status
        if not (self.engine and self.engine.running):
            self.soundMixer.stop()   # never resume an old sound when the microphone restarts.
        log=getattr(self.context,'log',None)
        if log: log.info('Microphone status: %s',status)
        if status.startswith('In funzione') and self._manualEngine:
            self._manualEngine=False
            self.cue('on')
        self.changed.emit()

    # Soundboard and anti-noise key ------------------------------------------
    def bindings(self):
        result = {sound['id']: sound.get('keys') or [] for sound in self.sounds}
        result['noise'] = self.noiseKeys
        return result

    def keysOf(self, target):
        if target == 'noise':
            return self.noiseKeys
        sound = self.sound(target)
        return sound.get('keys', []) if sound else []

    def _syncHook(self):
        need = not self._stopping and (self.capture is not None or any(self.bindings().values()))
        if need == self._hooked:
            return
        from pchub.core.input_hooks import hookService
        if need:
            hookService().subscribe(self.pluginId, self._onKey)
        else:
            hookService().unsubscribe(self.pluginId)
            self.keyTracker.reset()
            if self.suppressionHeld:
                self.suppressionHeld = False
                self.updateEngine()
        self._hooked = need

    def _onKey(self, event):
        # Hook thread: forward to the UI thread. Keys are swallowed only while a combination is being recorded.
        self.keyEvent.emit(int(event.virtualKey), bool(event.isDown))
        return self._capturing

    def _handleKey(self, vk, down):
        if down:
            started, stopped = self.keyTracker.press(vk), []
        else:
            started, stopped = [], self.keyTracker.release(vk)
        capture = self.capture
        if capture and capture['phase'] == 'listen':
            if down:
                capture['keys'].add(generic(vk))
            elif capture['keys'] and not self.keyTracker.held:
                capture['phase'] = 'confirm'
                capture['deadline'] = time.monotonic() + CONFIRM_SECONDS
                self._capturing = False
                self.keyTracker.active.clear()
            self.changed.emit()
            return
        for name in started:
            self._fire(name, True)
        for name in stopped:
            self._fire(name, False)

    def _fire(self, name, pressed):
        if name == 'noise':
            if self.setting('noiseKeyMode') == 'hold':
                self.suppressionHeld = pressed
                self.updateEngine()
                self.changed.emit()
            elif pressed:
                self.toggleSuppression()
        elif pressed:
            self.playSound(name)

    def beginCapture(self, target):
        from pchub.core.input_hooks import hookService
        if not hookService().available:
            return self.fail('La registrazione dei tasti richiede Windows.')
        self.capture = dict(target=target, phase='listen', keys=set(), deadline=0)
        self._capturing = True
        self._syncHook()
        self.captureTimer.start()
        self.changed.emit()

    def captureRemaining(self):
        if not self.capture or self.capture['phase'] != 'confirm':
            return 0
        return max(0, int(self.capture['deadline'] - time.monotonic() + .999))

    def _captureTick(self):
        if not self.capture:
            self.captureTimer.stop()
        elif self.capture['phase'] == 'confirm' and time.monotonic() >= self.capture['deadline']:
            self.cancelCapture()        # not confirmed in time: the previous key stays.
        elif self.capture['phase'] == 'confirm':
            self.changed.emit()

    def cancelCapture(self):
        if self.capture is None:
            return
        self.capture = None
        self._capturing = False
        self.captureTimer.stop()
        self._syncHook()
        self.changed.emit()

    def confirmCapture(self):
        capture = self.capture
        if not capture or capture['phase'] != 'confirm' or time.monotonic() >= capture['deadline']:
            return self.cancelCapture()
        keys = sorted(capture['keys'])
        for name, other in self.bindings().items():
            if name != capture['target'] and other and {generic(k) for k in other} == set(keys):
                self.cancelCapture()
                return self.fail('Combinazione già usata da ' + self.bindingLabel(name) + '.')
        self.capture = None
        self.captureTimer.stop()
        self._setKeys(capture['target'], keys)

    def clearKeys(self, target):
        self._setKeys(target, [])

    def _setKeys(self, target, keys):
        if target == 'noise':
            self.noiseKeys = list(keys)
            self.context.setData('noiseKeys', self.noiseKeys)
            if not keys and self.suppressionHeld:
                self.suppressionHeld = False
                self.updateEngine()
        else:
            sound = self.sound(target)
            if sound:
                sound['keys'] = list(keys)
        self._saveSounds()

    def bindingLabel(self, name):
        if name == 'noise':
            return 'il tasto anti-rumore'
        sound = self.sound(name)
        return '«' + sound['name'] + '»' if sound else 'un altro suono'

    def sound(self, sound_id):
        return next((s for s in self.sounds if s['id'] == sound_id), None)

    def soundFolder(self):
        folder = Path(getattr(self.context, 'dataDir', '') or '.') / 'soundboard'
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _saveSounds(self):
        self.context.setData('soundboard', [dict(s, keys=list(s.get('keys') or [])) for s in self.sounds])
        self.keyTracker.set_bindings(self.bindings())
        self._syncHook()
        self.changed.emit()

    def addSound(self, path):
        try:
            data = Path(path).read_bytes()
            samples = decode_wav(data)
        except (OSError, ValueError) as error:
            return self.fail(f'Suono non aggiunto: {error}')
        sound_id = 's' + uuid.uuid4().hex[:10]
        try:
            (self.soundFolder() / f'{sound_id}.wav').write_bytes(data)
        except OSError as error:
            return self.fail(f'Suono non salvato: {error}')
        self.soundCache[sound_id] = samples
        self.sounds.append(dict(id=sound_id, name=Path(path).stem[:60] or 'Suono', file=f'{sound_id}.wav',
                                start=0.0, end=0.0, volume=100, keys=[], duration=round(len(samples) / RATE, 2)))
        self._saveSounds()
        return sound_id

    def updateSound(self, sound_id, **fields):
        sound = self.sound(sound_id)
        if not sound:
            return
        duration = float(sound.get('duration') or 0)
        if 'name' in fields:
            sound['name'] = str(fields['name']).strip()[:60] or 'Suono'
        if 'start' in fields:
            sound['start'] = round(max(0.0, min(duration, float(fields['start']))), 2)
        if 'end' in fields:
            sound['end'] = round(max(0.0, min(duration, float(fields['end']))), 2)
        if 'volume' in fields:
            sound['volume'] = max(0, min(200, int(fields['volume'])))
        self._saveSounds()

    def removeSound(self, sound_id):
        sound = self.sound(sound_id)
        if not sound:
            return
        if self.capture and self.capture['target'] == sound_id:
            self.cancelCapture()
        self.soundMixer.stop(sound_id)
        self.monitor.stop(sound_id)
        self.soundCache.pop(sound_id, None)
        self.sounds.remove(sound)
        try:
            (self.soundFolder() / sound['file']).unlink(missing_ok=True)
        except OSError:
            pass
        self._saveSounds()

    def soundSamples(self, sound_id):
        if sound_id not in self.soundCache:
            sound = self.sound(sound_id)
            self.soundCache[sound_id] = decode_wav((self.soundFolder() / sound['file']).read_bytes())
        return self.soundCache[sound_id]

    def playSound(self, sound_id):
        sound = self.sound(sound_id)
        if not sound:
            return
        if self.setting('soundKeyMode') == 'stop' and sound_id in self.soundMixer.playing() | self.monitor.mixer.playing():
            self.soundMixer.stop(sound_id)
            self.monitor.stop(sound_id)
            return
        microphone = bool(self.engine and self.engine.running)
        output = self.monitorOutput()
        if not microphone and not output:
            return self.fail('Soundboard: avvia il microfono virtuale, i suoni vengono inviati attraverso di esso.')
        try:
            samples = trim(self.soundSamples(sound_id), sound.get('start', 0), sound.get('end', 0))
        except (OSError, ValueError) as error:
            return self.fail(f'Suono «{sound["name"]}» non riproducibile: {error}')
        if not len(samples):
            return self.fail(f'Suono «{sound["name"]}»: l’inizio è dopo la fine.')
        volume = int(sound.get('volume', 100)) / 100
        if microphone:
            self.soundMixer.play(sound_id, samples, volume * int(self.setting('soundboardVolume') or 0) / 100)
        if output:
            self.monitor.play(sound_id, samples, volume * int(self.setting('monitorVolume') or 0) / 100, output['name'])

    def monitorOutput(self):
        """Default Windows output for the local copy, or None (disabled, muted, or the virtual cable: no loop)."""
        if not self.setting('soundboardMonitor') or not self.setting('monitorVolume') or self.allMuted or self._mutePending:
            return None
        from .processing import is_virtual_output
        output = self.default('outputs')
        if not output or output['muted'] or is_virtual_output(output):
            return None
        return output

    def stopSounds(self):
        self.soundMixer.stop()
        self.monitor.stop()

    def createPage(self):
        from .ui import AudioPage
        return AudioPage(self)

    def trayEntries(self):
        return [TrayEntry('all', 'Muto totale / ripristina', self.toggleAll, icon='volume-x'),
                TrayEntry('mic', 'Muto microfono', self.toggleMic, icon='mic'),
                TrayEntry('cycle', 'Prossima uscita', self.cycleOutput, icon='headphones'),
                TrayEntry('processing', 'Avvia / ferma microfono virtuale', self.toggleProcessing, icon='mic')]

    def homeWidgets(self):
        from .ui import QuickWidget
        return [HomeWidgetSpec('audio_hub.quick', self.name, lambda: QuickWidget(self),
                               'Muto totale, uscita e microfono.', self.icon, 'wide')]
