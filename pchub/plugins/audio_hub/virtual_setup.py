"""User-operated VB-CABLE setup and virtual microphone controls."""
import ctypes
import hashlib
import json
import os
import subprocess
import threading
import urllib.request
import zipfile
from pathlib import Path
from PySide6.QtCore import QObject, Signal, QUrl, QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QComboBox, QLineEdit,
                               QProgressBar, QSizePolicy)
from pchub.ui.widgets import Card, makeButton, makeLabel
from .processing import is_virtual_output

DRIVER_PAGE = 'https://vb-audio.com/Cable/'
DRIVER_URL = 'https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip'


def signature(path):
    # A JSON literal is never used as PowerShell source. Quote the literal path explicitly.
    literal = str(Path(path).resolve()).replace("'", "''")
    command = ("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
               f"$s=Get-AuthenticodeSignature -LiteralPath '{literal}'; "
               "@{status=[string]$s.Status;subject=[string]$s.SignerCertificate.Subject}|ConvertTo-Json -Compress")
    system_root = Path(os.environ.get('SystemRoot', r'C:\Windows'))
    powershell = system_root / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    environment = dict(os.environ)
    environment['PSModulePath'] = str(powershell.parent / 'Modules')
    result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-Command', command],
                            capture_output=True, text=True, encoding='utf-8-sig', timeout=45,
                            creationflags=subprocess.CREATE_NO_WINDOW, check=True, env=environment)
    value = json.loads(result.stdout)
    if value['status'] != 'Valid' or not any(v in value['subject'].casefold() for v in ('vb-audio', 'vincent burel', 'burel vincent')):
        raise OSError(f"Firma dell’installer non valida o editore inatteso: {value['status']} · {value['subject']}")
    return value['subject']


def download_driver(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / 'VBCABLE_Driver_Pack45.zip'
    request = urllib.request.Request(DRIVER_URL, headers={'User-Agent': 'PC-Hub-Audio-Hub/2.0'})
    with urllib.request.urlopen(request, timeout=40) as response:
        if not response.url.startswith('https://') or response.url.split('/')[2].casefold() != 'download.vb-audio.com':
            raise OSError('Il download è stato reindirizzato a un dominio inatteso.')
        content = response.read(16 * 1024 * 1024 + 1)
    if len(content) > 16 * 1024 * 1024:
        raise OSError('Pacchetto driver troppo grande.')
    archive.write_bytes(content)
    target = folder / 'VB-CABLE'
    target.mkdir(exist_ok=True)
    with zipfile.ZipFile(archive) as source:
        if sum(m.file_size for m in source.infolist()) > 80 * 1024 * 1024:
            raise OSError('Archivio driver non valido.')
        for member in source.infolist():
            resolved = (target / member.filename).resolve()
            if not resolved.is_relative_to(target.resolve()):
                raise OSError('Percorso non valido nel pacchetto driver.')
        source.extractall(target)
    candidates = list(target.rglob('VBCABLE_Setup_x64.exe'))
    if len(candidates) != 1:
        raise OSError('Installer Windows x64 non trovato nel pacchetto ufficiale.')
    setup = candidates[0]
    subject = signature(setup)
    return dict(path=str(setup), signer=subject, sha256=hashlib.sha256(setup.read_bytes()).hexdigest())


class SetupWorker(QObject):
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.thread = None

    def run(self, function):
        if self.thread and self.thread.is_alive():
            return False
        def execute():
            try:
                self.completed.emit(function())
            except Exception as error:
                self.failed.emit(str(error))
        self.thread = threading.Thread(target=execute, daemon=True, name='audio-hub-setup')
        self.thread.start()
        return True


class MicrophonePage(QWidget):
    def __init__(self, plugin):
        super().__init__()
        from .ui import scroll_page, PreferencesAdapter
        from pchub.ui.settings_form import SettingsForm
        self.plugin, self.signature, self.installer = plugin, None, None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.area, layout = scroll_page()
        root.addWidget(self.area)
        card = Card(padding=16)
        top = QVBoxLayout(card)
        top.addWidget(makeLabel('Il tuo microfono, più pulito', 'section'))
        top.addWidget(makeLabel('Microfono reale → filtro locale → cavo virtuale → Discord, giochi e altre app.', 'muted', wordWrap=True))
        self.state = makeLabel('Fermo', 'strong', wordWrap=True)
        top.addWidget(self.state)
        self.setupJump = makeButton('Configura il driver del microfono virtuale', 'settings')
        self.setupJump.clicked.connect(lambda: self.area.ensureWidgetVisible(self.setupCard))
        top.addWidget(self.setupJump)
        self.processButton = makeButton('Avvia microfono virtuale', 'mic', 'primary')
        self.processButton.clicked.connect(plugin.toggleProcessing)
        top.addWidget(self.processButton)
        self.meter = QProgressBar()
        self.meter.setRange(0, 100)
        self.meter.setValue(0)
        self.meter.setFormat('Livello elaborato · %p%')
        top.addWidget(self.meter)
        self.signalStatus=makeLabel('Il microfono parte automaticamente con PC Hub quando configurato.','muted',wordWrap=True)
        top.addWidget(self.signalStatus)
        layout.addWidget(card)
        devices = Card(padding=16)
        dev = QVBoxLayout(devices)
        dev.addWidget(makeLabel('1 · Collega il microfono al cavo', 'section'))
        self.source = self.addCombo(dev, 'Microfono reale da elaborare')
        self.output = self.addCombo(dev, 'Invia al cavo · lato riproduzione')
        self.capture = self.addCombo(dev, 'Microfono virtuale da scegliere nelle altre app')
        self.source.activated.connect(lambda i: self.store('sourceId', self.source.itemData(i)))
        self.output.activated.connect(lambda i: self.store('cableOutputId', self.output.itemData(i)))
        self.capture.activated.connect(lambda i: self.store('cableInputId', self.capture.itemData(i)))
        name = QHBoxLayout()
        self.name = QLineEdit(str(plugin.setting('virtualName') or 'Audio Hub Microphone'))
        self.name.setMaxLength(80)
        self.name.setPlaceholderText('Audio Hub Microphone')
        self.name.setAccessibleName('Nome del microfono virtuale')
        name.addWidget(self.name, 1)
        self.renameButton = makeButton('Applica nome in Windows', 'pencil')
        self.renameButton.clicked.connect(self.rename)
        name.addWidget(self.renameButton)
        dev.addLayout(name)
        self.nameNote = makeLabel('Il nome viene applicato al dispositivo del cavo. Windows può chiedere conferma amministratore per questa sola modifica; le app già aperte possono richiedere un riavvio.', 'muted', wordWrap=True)
        dev.addWidget(self.nameNote)
        self.testButton = makeButton('Verifica collegamento del cavo', 'check')
        self.testButton.clicked.connect(self.testCable)
        dev.addWidget(self.testButton)
        self.testStatus = makeLabel('Test non eseguito.', 'muted', wordWrap=True)
        dev.addWidget(self.testStatus)
        layout.addWidget(devices)
        setup = Card(padding=16)
        self.setupCard = setup
        s = QVBoxLayout(setup)
        s.addWidget(makeLabel('Non hai un cavo virtuale? Configura VB-CABLE', 'section'))
        s.addWidget(makeLabel('Il driver espone il microfono alle altre app. Scaricalo dalla fonte ufficiale, verifica la firma e avvia tu l’installer; Windows chiederà i permessi amministratore. Riavvia il PC se richiesto.', 'muted', wordWrap=True))
        row = QHBoxLayout()
        official = makeButton('Sito ufficiale', 'external-link')
        official.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(DRIVER_PAGE)))
        row.addWidget(official)
        self.downloadButton = makeButton('Scarica e verifica', 'download')
        self.downloadButton.clicked.connect(self.download)
        row.addWidget(self.downloadButton)
        self.installButton = makeButton('Apri installer verificato', 'shield-check')
        self.installButton.setEnabled(False)
        self.installButton.clicked.connect(self.openInstaller)
        s.addLayout(row)
        s.addWidget(self.installButton)
        self.downloadStatus = makeLabel('Il driver non è incluso nello ZIP e non viene installato automaticamente.', 'muted', wordWrap=True)
        s.addWidget(self.downloadStatus)
        refresh = makeButton('Ho installato il driver · aggiorna', 'refresh-cw')
        refresh.clicked.connect(self.refreshDevices)
        s.addWidget(refresh)
        layout.addWidget(setup)
        filters = Card(padding=16)
        f = QVBoxLayout(filters)
        f.addWidget(makeLabel('2 · Scegli il filtro e personalizzalo', 'section'))
        f.addWidget(makeLabel('DeepFilterNet3: motore neurale dedicato alla qualità della voce. RNNoise: alternativa leggera. Spettrale: rumore costante. Gate: chiude nelle pause, ma una soglia troppo alta può tagliare la voce. Evita di sovrapporre altri filtri nell’app di chiamata.', 'muted', wordWrap=True))
        from .processing import BIN
        self.aiStatus = makeLabel('DeepFilterNet3 e RNNoise inclusi · elaborazione locale · integrità verificata prima dell’avvio.', 'muted', wordWrap=True)
        f.addWidget(self.aiStatus)
        keys = {'noiseMode', 'suppression', 'strength', 'gateDb', 'micGain', 'bufferMs'}
        self.adapter = PreferencesAdapter(plugin)
        f.addWidget(SettingsForm([s for s in plugin.settingsSchema if getattr(s, 'key', None) in keys], self.adapter))
        f.addWidget(makeLabel('Buffer e dispositivi si applicano al prossimo avvio del flusso. Il nome del filtro non implica un benchmark: usa quello che suona meglio nel tuo ambiente.', 'muted', wordWrap=True))
        layout.addWidget(filters)
        layout.addWidget(makeLabel('3 · Nella tua app scegli il microfono del cavo (Audio Hub Microphone dopo la rinomina). Il filtro agisce su quel flusso, non sui microfoni scelti direttamente dalle app.', 'muted', wordWrap=True))
        layout.addStretch()
        self.worker = SetupWorker(self)
        self.worker.completed.connect(self.downloaded)
        self.worker.failed.connect(self.downloadFailed)
        self.testWorker = SetupWorker(self)
        self.testWorker.completed.connect(lambda result: self.testStatus.setText(str(result)))
        self.testWorker.failed.connect(lambda error: self.testStatus.setText('Test non superato: ' + error))
        self.launchWorker = SetupWorker(self)
        self.launchWorker.completed.connect(self.launchVerified)
        self.launchWorker.failed.connect(self.downloadFailed)
        self.renameWorker = SetupWorker(self)
        self.renameWorker.completed.connect(self.renamed)
        self.renameWorker.failed.connect(lambda error: self.nameNote.setText('Rinomina non riuscita: ' + error))
        self.connectedEngine = None
        self.renamePoll=QTimer(self)
        self.renamePoll.setSingleShot(True)
        self.renamePoll.timeout.connect(self.checkRename)
        plugin.changed.connect(self.sync)
        plugin.settingUpdated.connect(self.settingChanged)
        self.sync()

    def addCombo(self, layout, label):
        layout.addWidget(makeLabel(label, 'muted'))
        combo = QComboBox()
        combo.setMinimumWidth(0)
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(8)
        combo.setAccessibleName(label)
        layout.addWidget(combo)
        return combo

    def store(self, key, value):
        self.plugin.context.setData(key, value or '')
        self.testStatus.setText('Configurazione cambiata: ripeti la verifica del cavo.')
        self.sync()

    def settingChanged(self, key, value):
        if key == 'virtualName' and not self.name.hasFocus():
            self.name.setText(str(value))

    def sync(self):
        data = self.plugin.data
        signature = tuple((d['id'], d['name']) for d in data['outputs'] + data['inputs'])
        context = self.plugin.context
        capture_id = context.getData('cableInputId', '')
        if signature != self.signature:
            self.signature = signature
            cables = [d for d in data['outputs'] if is_virtual_output(d)]
            captures = [d for d in data['inputs'] if d['id'] == capture_id or any(w in d['name'].casefold() for w in
                        ('cable output', 'cable out ', 'virtual cable', 'audio hub microphone'))]
            sources = [d for d in data['inputs'] if d not in captures]
            for combo, items, key in ((self.source, sources, 'sourceId'), (self.output, cables, 'cableOutputId'),
                                       (self.capture, captures, 'cableInputId')):
                saved = context.getData(key, '')
                combo.clear()
                combo.addItem('Scegli un dispositivo' if items else 'Dispositivo non disponibile', '')
                for item in items:
                    combo.addItem(item['name'], item['id'])
                combo.setCurrentIndex(max(0, combo.findData(saved)))
        running = bool(self.plugin.engine and self.plugin.engine.running)
        self.processButton.setText('Sospendi microfono virtuale' if running else 'Riprendi microfono virtuale')
        configured = bool(context.getData('sourceId', '') and context.getData('cableOutputId', ''))
        self.processButton.setEnabled(self.plugin.backend is not None and (running or configured))
        self.setupJump.setVisible(not any(is_virtual_output(d) for d in data['outputs']))
        self.state.setText(self.plugin.processingStatus)
        for combo in (self.source, self.output, self.capture):
            combo.setEnabled(not running and self.plugin.backend is not None)
        self.renameButton.setEnabled(not running and bool(capture_id))
        self.testButton.setEnabled(not running and bool(capture_id) and bool(context.getData('cableOutputId', '')))
        if self.plugin.engine and self.connectedEngine is not self.plugin.engine:
            self.connectedEngine = self.plugin.engine
            self.connectedEngine.meters.connect(self.updateMeters)
        if not running:
            self.meter.setValue(0)

    def refreshDevices(self):
        self.signature = None
        self.plugin.refresh()

    def rename(self):
        value = self.name.text().strip()
        if not value:
            return self.nameNote.setText('Inserisci un nome per il microfono virtuale.')
        device_id = self.plugin.context.getData('cableInputId', '')
        item = next((d for d in self.plugin.data['inputs'] if d['id'] == device_id), None)
        if not item:
            return self.nameNote.setText('Seleziona prima il microfono di registrazione del cavo.')
        try:
            self.plugin.backend.rename(device_id, value)
            self.renamed(value)
        except OSError:
            self.nameNote.setText('Windows chiederà conferma per rinominare il solo dispositivo selezionato…')
            self.renameWorker.run(lambda: elevated_rename(self.plugin.context.dataDir, device_id, value))
        except Exception as error:
            self.nameNote.setText('Rinomina non riuscita: ' + str(error) + '. Puoi rinominare il dispositivo dalle impostazioni Audio di Windows.')

    def renamed(self, result):
        self.pendingRename=str(result)
        self.renameTries=0
        self.nameNote.setText('Windows sta aggiornando il nome…')
        self.checkRename()

    def checkRename(self):
        self.plugin.refresh()
        device_id = self.plugin.context.getData('cableInputId', '')
        actual = next((d for d in self.plugin.data['inputs'] if d['id'] == device_id), None)
        if not actual or self.pendingRename not in actual['name']:
            self.renameTries+=1
            if self.renameTries<12:
                self.renamePoll.start(250)
                return
            return self.nameNote.setText('Windows non ha confermato il nome. Aggiorna i dispositivi e riprova.')
        self.plugin.setSetting('virtualName', self.pendingRename)
        self.nameNote.setText('Nome verificato in Windows: ' + actual['name'])

    def updateMeters(self,before,after):
        import math
        input_db=20*math.log10(max(before,1e-6))
        output_db=20*math.log10(max(after,1e-6))
        self.meter.setValue(max(0,min(100,round((output_db+60)*100/60))))
        message=f'Ingresso {input_db:.0f} dB · uscita {output_db:.0f} dB'
        if input_db < -65:
            message+=' · nessun segnale significativo dal microfono selezionato'
        elif input_db>-55 and output_db<-75 and self.plugin.setting('noiseMode')=='gate':
            message+=' · il gate sta chiudendo: abbassa la soglia o scegli un filtro neurale'
        self.signalStatus.setText(message)

    def download(self):
        self.downloadStatus.setText('Download HTTPS dal sito VB-Audio e verifica della firma in corso…')
        self.downloadButton.setEnabled(False)
        self.installButton.setEnabled(False)
        self.worker.run(lambda: download_driver(Path(self.plugin.context.dataDir) / 'driver-setup'))

    def downloaded(self, result):
        self.installer = result
        self.downloadButton.setEnabled(True)
        self.installButton.setEnabled(True)
        self.downloadStatus.setText('Firma valida · ' + result['signer'] + '\nSHA-256: ' + result['sha256'])

    def downloadFailed(self, error):
        self.downloadButton.setEnabled(True)
        self.installButton.setEnabled(False)
        self.downloadStatus.setText('Download o verifica non riusciti: ' + error)

    def openInstaller(self):
        if not self.installer:
            return
        installer = dict(self.installer)
        def validate():
            path = Path(installer['path'])
            if hashlib.sha256(path.read_bytes()).hexdigest() != installer['sha256']:
                raise OSError('L’installer è stato modificato dopo la verifica.')
            signature(path)
            return str(path)
        self.installButton.setEnabled(False)
        self.downloadStatus.setText('Controllo finale della firma prima dell’apertura…')
        self.launchWorker.run(validate)

    def launchVerified(self, result):
        try:
            path = Path(str(result))
            shell = ctypes.windll.shell32.ShellExecuteW
            shell.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                              ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int]
            shell.restype = ctypes.c_void_p
            result = shell(None, 'runas', str(path), None, str(path.parent), 1)
            if not result or result <= 32:
                raise OSError('Avvio annullato o non riuscito.')
            self.downloadStatus.setText('Installer aperto. Completa l’installazione e riavvia Windows se richiesto, poi aggiorna i dispositivi.')
            self.installButton.setEnabled(True)
        except Exception as error:
            self.downloadFailed(str(error))

    def testCable(self):
        output_id = self.plugin.context.getData('cableOutputId', '')
        input_id = self.plugin.context.getData('cableInputId', '')
        output = next((d for d in self.plugin.data['outputs'] if d['id'] == output_id), None)
        capture = next((d for d in self.plugin.data['inputs'] if d['id'] == input_id), None)
        if not output or not capture:
            return self.testStatus.setText('Seleziona i due lati del cavo.')
        if self.plugin.allMuted:
            return self.testStatus.setText('Disattiva il muto totale prima del test.')
        self.testStatus.setText('Verifica del cavo con segnale sintetico a basso volume. Nessun uso del microfono fisico…')
        self.testWorker.run(lambda: test_cable(output['name'], capture['name']))


def test_cable(output_name, capture_name):
    """Short synthetic loopback only: no physical microphone, no audio files."""
    import numpy as np
    import ctypes as C
    from .processing import PortAudio, StreamParams, RATE, FRAME
    audio, stream = PortAudio(), C.c_void_p()
    try:
        source, si = audio.device(capture_name, 'input')
        target, ti = audio.device(output_name, 'output')
        ic, oc = min(2, si.maxInputChannels), min(2, ti.maxOutputChannels)
        inp, out = StreamParams(source, ic, 1, .06, None), StreamParams(target, oc, 1, .06, None)
        audio.check(audio.lib.Pa_OpenStream(C.byref(stream), C.byref(inp), C.byref(out), RATE, FRAME, 0, None, None))
        audio.check(audio.lib.Pa_StartStream(stream))
        peak = 0.0
        captured = np.empty(FRAME * ic, np.float32)
        tone = (np.sin(np.arange(FRAME) * (2 * np.pi * 1000 / RATE)) * .015).astype(np.float32)
        data = np.repeat(tone[:, None], oc, axis=1).reshape(-1)
        for index in range(70):
            code = audio.lib.Pa_WriteStream(stream, data.ctypes.data, FRAME)
            if code not in (0, -9980): audio.check(code)
            code = audio.lib.Pa_ReadStream(stream, captured.ctypes.data, FRAME)
            if code not in (0, -9981): audio.check(code)
            if index > 20:
                mono = captured.reshape(-1, ic).mean(axis=1)
                peak = max(peak, abs(np.fft.rfft(mono)[10]) * 2 / FRAME)
        if peak < .002:
            raise OSError('Il tono non ritorna dal cavo. Controlla coppia di dispositivi, volume e muto del cavo.')
        return 'Collegamento verificato: il segnale inviato al cavo ritorna dal microfono virtuale.'
    finally:
        if stream.value:
            audio.lib.Pa_AbortStream(stream)
            audio.lib.Pa_CloseStream(stream)
        audio.close()


def elevated_rename(folder, device_id, name):
    """One explicitly clicked rename, via a visible UAC approval; no driver install."""
    import time
    import uuid
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    request = folder / ('rename-' + uuid.uuid4().hex + '.json')
    response = request.with_suffix('.result.json')
    request.write_text(json.dumps(dict(deviceId=device_id, name=name)), encoding='utf-8')
    helper = Path(__file__).with_name('rename_device.ps1')
    parameters = subprocess.list2cmdline(['-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden',
                                         '-ExecutionPolicy', 'Bypass', '-File', str(helper), '-Request', str(request)])
    shell = ctypes.windll.shell32.ShellExecuteW
    shell.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                      ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int]
    shell.restype = ctypes.c_void_p
    try:
        powershell = str(Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe')
        result = shell(None, 'runas', powershell, parameters, str(folder), 0)
        if not result or result <= 32:
            raise OSError('Conferma Windows annullata o avvio non riuscito.')
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if response.exists():
                value = json.loads(response.read_text(encoding='utf-8-sig'))
                if not value.get('ok'):
                    raise OSError(value.get('error', 'Rinomina non riuscita.'))
                return value['name']
            time.sleep(.2)
        raise OSError('Nessuna conferma della rinomina. Controlla la richiesta Windows e aggiorna i dispositivi.')
    finally:
        request.unlink(missing_ok=True)
        response.unlink(missing_ok=True)
