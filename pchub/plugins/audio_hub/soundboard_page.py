"""Soundboard tab: sounds on any key or key combination, plus the anti-noise key."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLineEdit, QDoubleSpinBox, QSpinBox, QSlider,
                               QFileDialog, QSizePolicy)
from pchub.ui.widgets import Card, makeButton, makeLabel, setRole
from pchub.ui.settings_form import SettingsForm
from .soundboard import combo_text
from .processing import is_virtual_output


class KeyRow(QWidget):
    """Shows the key of one target ('noise' or a sound id) and runs the record → confirm within 10 s flow."""

    def __init__(self, plugin, target):
        super().__init__()
        self.plugin, self.target = plugin, target
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.label = makeLabel('', 'strong', wordWrap=True)
        self.label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.label, 1)
        self.setButton = makeButton('Imposta tasto', 'keyboard')
        self.setButton.clicked.connect(lambda: plugin.beginCapture(target))
        self.confirmButton = makeButton('Conferma', 'check', 'primary')
        self.confirmButton.clicked.connect(plugin.confirmCapture)
        self.cancelButton = makeButton('Annulla', 'x')
        self.cancelButton.clicked.connect(plugin.cancelCapture)
        self.clearButton = makeButton('', 'x', tooltip='Rimuovi il tasto')
        self.clearButton.clicked.connect(lambda: plugin.clearKeys(target))
        for button in (self.setButton, self.confirmButton, self.cancelButton, self.clearButton):
            layout.addWidget(button)
        self.sync()

    def sync(self):
        capture = self.plugin.capture
        mine = bool(capture) and capture['target'] == self.target
        busy = bool(capture) and not mine
        keys = self.plugin.keysOf(self.target)
        if mine and capture['phase'] == 'listen':
            text = ('Premi il tasto o la combinazione… · ' + combo_text(capture['keys'])) if capture['keys'] \
                else 'Premi il tasto o la combinazione…'
            role = 'muted'
        elif mine:
            text = f"Nuovo: {combo_text(capture['keys'])} · conferma entro {self.plugin.captureRemaining()} s"
            role = 'strong'
        else:
            text, role = combo_text(keys), 'strong' if keys else 'muted'
        self.label.setText(text)
        setRole(self.label, role)
        self.setButton.setVisible(not mine)
        self.setButton.setEnabled(not busy)
        self.setButton.setText('Cambia tasto' if keys else 'Imposta tasto')
        self.confirmButton.setVisible(mine and capture['phase'] == 'confirm')
        self.cancelButton.setVisible(mine)
        self.clearButton.setVisible(not mine and bool(keys))
        self.clearButton.setEnabled(not busy)


def seconds_box(maximum, special=None):
    box = QDoubleSpinBox()
    box.setDecimals(2)
    box.setSingleStep(0.1)
    box.setRange(0, max(0.0, float(maximum)))
    box.setSuffix(' s')
    box.setKeyboardTracking(False)
    if special:
        box.setSpecialValueText(special)
    return box


class SoundRow(Card):
    def __init__(self, plugin, sound):
        super().__init__(padding=12)
        self.plugin, self.soundId = plugin, sound['id']
        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        header = QHBoxLayout()
        self.name = QLineEdit()
        self.name.setMaxLength(60)
        self.name.setAccessibleName('Nome del suono')
        self.name.editingFinished.connect(lambda: plugin.updateSound(self.soundId, name=self.name.text()))
        header.addWidget(self.name, 1)
        self.duration = makeLabel('', 'muted')
        header.addWidget(self.duration)
        play = makeButton('Prova', 'play', tooltip='Invia il suono al microfono virtuale')
        play.clicked.connect(lambda: plugin.playSound(self.soundId))
        header.addWidget(play)
        remove = makeButton('', 'trash-2', 'danger', tooltip='Elimina il suono')
        remove.clicked.connect(lambda: plugin.removeSound(self.soundId))
        header.addWidget(remove)
        layout.addLayout(header)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        duration = float(sound.get('duration') or 0)
        self.start = seconds_box(duration)
        self.end = seconds_box(duration, 'Fine del file')
        self.volume = QSpinBox()
        self.volume.setRange(0, 200)
        self.volume.setSuffix('%')
        self.volume.setKeyboardTracking(False)
        self.start.valueChanged.connect(lambda v: plugin.updateSound(self.soundId, start=v))
        self.end.valueChanged.connect(lambda v: plugin.updateSound(self.soundId, end=v))
        self.volume.valueChanged.connect(lambda v: plugin.updateSound(self.soundId, volume=v))
        for column, (label, widget) in enumerate((('Inizia al secondo', self.start), ('Finisce al secondo', self.end),
                                                  ('Volume', self.volume))):
            grid.addWidget(makeLabel(label, 'muted'), 0, column)
            grid.addWidget(widget, 1, column)
        layout.addLayout(grid)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 200)
        self.slider.setAccessibleName('Volume del suono')
        self.slider.valueChanged.connect(lambda v: self.volume.setValue(v) if self.slider.isSliderDown() else None)
        self.slider.sliderReleased.connect(lambda: self.volume.setValue(self.slider.value()))
        self.slider.actionTriggered.connect(lambda _: None if self.slider.isSliderDown()
                                            else self.volume.setValue(self.slider.sliderPosition()))
        layout.addWidget(self.slider)
        self.keys = KeyRow(plugin, self.soundId)
        layout.addWidget(self.keys)
        self.sync(sound)

    def sync(self, sound):
        if not self.name.hasFocus():
            self.name.setText(sound['name'])
        self.duration.setText(f"{float(sound.get('duration') or 0):.2f} s")
        for box, value in ((self.start, sound.get('start', 0)), (self.end, sound.get('end', 0)),
                           (self.volume, sound.get('volume', 100))):
            if not box.hasFocus() and box.value() != value:
                box.blockSignals(True)
                box.setValue(value)
                box.blockSignals(False)
        if not self.slider.isSliderDown():
            self.slider.blockSignals(True)
            self.slider.setValue(self.volume.value())
            self.slider.blockSignals(False)
        self.keys.sync()


class SoundboardPage(QWidget):
    def __init__(self, plugin):
        super().__init__()
        from .ui import scroll_page, PreferencesAdapter
        self.plugin, self.rows, self.order = plugin, {}, None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        area, layout = scroll_page()
        root.addWidget(area)
        self.adapter = PreferencesAdapter(plugin)
        schema = {s.key: s for s in plugin.settingsSchema}
        top = Card(padding=16)
        t = QVBoxLayout(top)
        t.addWidget(makeLabel('Soundboard', 'section'))
        t.addWidget(makeLabel('I suoni vengono inviati al microfono virtuale dopo il filtro anti-rumore, quindi non '
                              'vengono alterati. Ogni suono può avere un tasto o una combinazione qualsiasi: dopo '
                              'averla premuta hai 10 secondi per confermarla, altrimenti resta il tasto precedente.',
                              'muted', wordWrap=True))
        self.status = makeLabel('', 'muted', wordWrap=True)
        t.addWidget(self.status)
        buttons = QHBoxLayout()
        add = makeButton('Aggiungi suono WAV', 'plus', 'primary')
        add.clicked.connect(self.addSound)
        buttons.addWidget(add)
        stop = makeButton('Ferma tutti i suoni', 'square')
        stop.clicked.connect(plugin.stopSounds)
        buttons.addWidget(stop)
        buttons.addStretch()
        t.addLayout(buttons)
        t.addWidget(SettingsForm([schema[k] for k in ('soundKeyMode', 'soundboardVolume', 'soundboardMonitor', 'monitorVolume')], self.adapter))
        layout.addWidget(top)
        noise = Card(padding=16)
        n = QVBoxLayout(noise)
        n.addWidget(makeLabel('Tasto anti-rumore', 'section'))
        n.addWidget(makeLabel('Disattiva la soppressione del rumore con un tasto: premendolo per attivare/disattivare '
                              'oppure tenendolo premuto (la soppressione torna attiva quando lo rilasci).',
                              'muted', wordWrap=True))
        self.noiseKey = KeyRow(plugin, 'noise')
        n.addWidget(self.noiseKey)
        n.addWidget(SettingsForm([schema['noiseKeyMode']], self.adapter))
        self.noiseState = makeLabel('', 'muted')
        n.addWidget(self.noiseState)
        layout.addWidget(noise)
        self.list = QVBoxLayout()
        self.list.setSpacing(8)
        layout.addLayout(self.list)
        self.empty = makeLabel('Nessun suono. Aggiungi un file WAV per iniziare.', 'muted', wordWrap=True)
        layout.addWidget(self.empty)
        layout.addStretch()
        plugin.changed.connect(self.sync)
        self.sync()

    def addSound(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Scegli un suono', '', 'Audio WAV (*.wav)')
        if path:
            self.plugin.addSound(path)

    def sync(self):
        plugin = self.plugin
        order = tuple(s['id'] for s in plugin.sounds)
        if order != self.order:
            self.order = order
            for sound_id in list(self.rows):
                if sound_id not in order:
                    row = self.rows.pop(sound_id)
                    self.list.removeWidget(row)
                    row.deleteLater()
            for sound in plugin.sounds:
                if sound['id'] not in self.rows:
                    self.rows[sound['id']] = SoundRow(plugin, sound)
                    self.list.addWidget(self.rows[sound['id']])
        for sound in plugin.sounds:
            self.rows[sound['id']].sync(sound)
        self.empty.setVisible(not plugin.sounds)
        self.noiseKey.sync()
        running = bool(plugin.engine and plugin.engine.running)
        local = plugin.monitorOutput()
        if running:
            text = 'Microfono virtuale attivo: la soundboard è pronta.'
        elif local:
            text = 'Microfono virtuale fermo: i suoni si sentono solo in cuffia. Avvialo in Microfono e filtri per inviarli.'
        else:
            text = 'Microfono virtuale fermo: avvialo nella scheda Microfono e filtri per usare i suoni.'
        output = plugin.default('outputs')
        if plugin.setting('soundboardMonitor') and output and is_virtual_output(output):
            text += ' In cuffia non si sentono: l’uscita predefinita di Windows è il cavo virtuale.'
        self.status.setText(text)
        setRole(self.status, 'muted' if running or local else 'danger')
        active = bool(plugin.setting('suppression')) and not plugin.suppressionHeld
        self.noiseState.setText('Soppressione attiva' if active else
                                'Soppressione esclusa · tasto premuto' if plugin.suppressionHeld else 'Soppressione esclusa')
