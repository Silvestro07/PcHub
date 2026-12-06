"""Compact, host-aware Audio Hub interface. The plugin owns its scrolling."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QScrollArea,
    QTabWidget, QComboBox, QSlider, QSpinBox, QLineEdit, QSizePolicy)
from pchub.ui.widgets import Card, makeButton, makeLabel, setRole
from pchub.ui.settings_form import FormAdapter, SettingsForm


def scroll_page():
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    body = QWidget()
    body.setMinimumWidth(0)
    layout = QVBoxLayout(body)
    layout.setContentsMargins(2, 8, 10, 12)
    layout.setSpacing(10)
    area.setWidget(body)
    return area, layout


class VolumeControl(QWidget):
    def __init__(self, on_volume, on_mute, parent=None):
        super().__init__(parent)
        self.on_volume, self.on_mute = on_volume, on_mute
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setMinimumWidth(60)
        self.slider.setAccessibleName('Volume')
        self.value = QSpinBox()
        self.value.setRange(0, 100)
        self.value.setSuffix('%')
        self.value.setFixedWidth(78)
        self.value.setKeyboardTracking(False)
        self.value.setAccessibleName('Volume percentuale')
        self.mute = makeButton('Muto', 'volume-x', checkable=True)
        self.mute.setMinimumWidth(94)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.value)
        layout.addWidget(self.mute)
        self.slider.valueChanged.connect(self.slider_change)
        self.slider.sliderReleased.connect(lambda: self.on_volume(self.slider.value()))
        self.value.valueChanged.connect(self.number_change)
        self.mute.clicked.connect(on_mute)

    def slider_change(self, value):
        self.value.blockSignals(True)
        self.value.setValue(value)
        self.value.blockSignals(False)
        if not self.slider.isSliderDown():
            self.on_volume(value)

    def number_change(self, value):
        self.slider.blockSignals(True)
        self.slider.setValue(value)
        self.slider.blockSignals(False)
        self.on_volume(value)

    def sync(self, item, enabled=True, mute_enabled=True):
        self.setEnabled(bool(item) and enabled)
        self.mute.setEnabled(bool(item) and enabled and mute_enabled)
        if not item:
            return
        if not self.slider.isSliderDown() and not self.value.hasFocus():
            for widget in (self.slider, self.value):
                widget.blockSignals(True)
                widget.setValue(item['volume'])
                widget.blockSignals(False)
        self.mute.setChecked(item['muted'])
        self.mute.setText('Riattiva' if item['muted'] else 'Muto')


class DeviceCard(Card):
    def __init__(self, plugin, kind, title):
        super().__init__(padding=14)
        self.plugin, self.kind, self.signature = plugin, kind, None
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        header = QHBoxLayout()
        header.addWidget(makeLabel(title, 'strong'), 1)
        self.state = makeLabel('', 'muted')
        header.addWidget(self.state)
        layout.addLayout(header)
        self.combo = QComboBox()
        self.combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setMinimumContentsLength(5)
        self.combo.setMinimumWidth(0)
        self.combo.setAccessibleName(title)
        self.combo.activated.connect(self.choose)
        layout.addWidget(self.combo)
        self.control = VolumeControl(lambda n: self.change(volume=n), lambda m: self.change(muted=m))
        layout.addWidget(self.control)

    def choose(self, index):
        device_id = self.combo.itemData(index)
        if device_id:
            self.plugin.perform('set_default', device_id)

    def change(self, **values):
        item = self.plugin.default(self.kind)
        if item:
            self.plugin.perform('set_endpoint', item['id'], **values)

    def sync(self):
        items = self.plugin.data[self.kind]
        signature = tuple((d['id'], d['name'], d['default']) for d in items)
        if signature != self.signature:
            self.signature = signature
            self.combo.clear()
            if not any(d['default'] for d in items):
                self.combo.addItem('Nessun dispositivo predefinito', None)
            for item in items:
                self.combo.addItem(item['name'], item['id'])
                if item['default']:
                    self.combo.setCurrentIndex(self.combo.count() - 1)
        enabled = self.plugin.backend is not None
        item = self.plugin.default(self.kind)
        self.combo.setEnabled(enabled and bool(items))
        self.control.sync(item, enabled, not self.plugin.allMuted)
        self.state.setText('Non disponibile' if not item else 'Disattivato' if item['muted'] else f"{item['volume']}%")


class AppRow(Card):
    def __init__(self, plugin, item):
        super().__init__(padding=12)
        self.plugin, self.key = plugin, item['key']
        layout = QVBoxLayout(self)
        layout.setSpacing(5)
        header = QHBoxLayout()
        self.title = makeLabel(item['name'], 'strong')
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        header.addWidget(self.title, 1)
        self.state = makeLabel('', 'muted')
        header.addWidget(self.state)
        layout.addLayout(header)
        self.subtitle = makeLabel('', 'muted')
        self.subtitle.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.subtitle)
        self.control = VolumeControl(lambda n: plugin.setAppVolume(self.key, n), lambda m: plugin.setAppMute(self.key, m))
        layout.addWidget(self.control)

    def sync(self, item):
        self.title.setText(item['name'])
        self.title.setToolTip(item['key'])
        self.subtitle.setText(item['output'])
        self.subtitle.setToolTip(item['output'])
        self.subtitle.setVisible(not bool(self.plugin.setting('compact')))
        self.state.setText('In riproduzione' if item['active'] else 'In pausa')
        self.control.sync(item, self.plugin.backend is not None)


class PreferencesAdapter(FormAdapter):
    def __init__(self, plugin):
        super().__init__()
        self.plugin = plugin
        plugin.settingUpdated.connect(self.valueChanged.emit)
        manager = getattr(plugin.context, 'manager', None)
        if manager:
            manager.hotkeyStatusChanged.connect(self.hotkey_changed)

    def hotkey_changed(self, owner):
        prefix = 'plugin:audio_hub:'
        if owner.startswith(prefix):
            self.hotkeyStatusChanged.emit(owner[len(prefix):])

    def get(self, key): return self.plugin.setting(key)
    def set(self, key, value): self.plugin.setSetting(key, value)

    def hotkeyError(self, key):
        manager = getattr(self.plugin.context, 'manager', None)
        if manager:
            from pchub.ui.adapters import hotkeyErrorText
            return hotkeyErrorText(manager.hotkeyStatus.get(f'plugin:audio_hub:{key}'), manager.hotkeys)


class AudioPage(QWidget):
    noScroll = True

    def __init__(self, plugin):
        super().__init__()
        self.plugin, self.rows = plugin, {}
        self.appSignature = None
        self.setMinimumSize(0, 0)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        toolbar = QHBoxLayout()
        self.summary = makeLabel('', 'muted')
        self.summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        toolbar.addWidget(self.summary, 1)
        self.allButton = makeButton('Muto totale', 'volume-x', 'primary', checkable=True)
        self.allButton.clicked.connect(plugin.toggleAll)
        self.allButton.setToolTip('Silenzia tutte le uscite e i microfoni. Premi di nuovo per ripristinare.')
        toolbar.addWidget(self.allButton)
        refresh = makeButton('', 'refresh-cw', tooltip='Aggiorna')
        refresh.clicked.connect(plugin.refresh)
        toolbar.addWidget(refresh)
        root.addLayout(toolbar)
        self.error = makeLabel('', 'danger', wordWrap=True)
        root.addWidget(self.error)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        mixer, layout = scroll_page()
        self.mixerScroll = mixer
        self.deviceGrid = QGridLayout()
        self.output = DeviceCard(plugin, 'outputs', 'Uscita audio')
        self.mic = DeviceCard(plugin, 'inputs', 'Microfono di Windows')
        self.deviceGrid.addWidget(self.output, 0, 0)
        self.deviceGrid.addWidget(self.mic, 0, 1)
        self.deviceGrid.setColumnStretch(0, 1)
        self.deviceGrid.setColumnStretch(1, 1)
        layout.addLayout(self.deviceGrid)
        line = QHBoxLayout()
        line.addWidget(makeLabel('Volume delle applicazioni', 'section'), 1)
        self.count = makeLabel('', 'muted')
        line.addWidget(self.count)
        layout.addLayout(line)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Cerca un’app…')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filterRows)
        layout.addWidget(self.search)
        target = QHBoxLayout()
        target.addWidget(makeLabel('App per le scorciatoie', 'muted'))
        self.target = QComboBox()
        self.target.setMinimumContentsLength(8)
        self.target.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.target.activated.connect(lambda i: plugin.selectApp(self.target.itemData(i) or ''))
        target.addWidget(self.target, 1)
        layout.addLayout(target)
        self.mixerError = makeLabel('', 'danger', wordWrap=True)
        layout.addWidget(self.mixerError)
        self.list = QVBoxLayout()
        self.list.setSpacing(8)
        layout.addLayout(self.list)
        self.empty = makeLabel('Le app compaiono quando riproducono audio. Avvia un video, un gioco o un brano.', 'muted', wordWrap=True)
        layout.addWidget(self.empty)
        layout.addStretch()
        self.tabs.addTab(mixer, 'Mixer app')
        from .virtual_setup import MicrophonePage
        self.microphone = MicrophonePage(plugin)
        self.tabs.addTab(self.microphone, 'Microfono e filtri')
        try:
            from .soundboard_ui import SoundboardPage
            self.tabs.addTab(SoundboardPage(plugin), 'Soundboard')
        except Exception as error:
            # A soundboard problem must never take the mixer and microphone pages down.
            failed = QWidget()
            QVBoxLayout(failed).addWidget(makeLabel(f'Soundboard non disponibile: {error!r}', 'danger', wordWrap=True))
            self.tabs.addTab(failed, 'Soundboard')
        prefs, pref_layout = scroll_page()
        self.adapter = PreferencesAdapter(plugin)
        pref_layout.addWidget(makeLabel('Personalizza i controlli', 'section'))
        pref_layout.addWidget(makeLabel('Le scorciatoie funzionano anche con PC Hub nascosta. Le combinazioni occupate sono segnalate qui.', 'muted', wordWrap=True))
        self.form = SettingsForm(plugin.settingsSchema, self.adapter)
        pref_layout.addWidget(self.form)
        pref_layout.addStretch()
        self.tabs.addTab(prefs, 'Scorciatoie e preferenze')
        plugin.changed.connect(self.sync)
        self.sync()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self.width() < 760
        if getattr(self, '_narrow', None) != narrow:
            self._narrow = narrow
            self.deviceGrid.removeWidget(self.mic)
            self.deviceGrid.addWidget(self.mic, 1 if narrow else 0, 0 if narrow else 1)
            self.deviceGrid.setColumnStretch(1, 0 if narrow else 1)

    def filterRows(self):
        query = self.search.text().strip().casefold()
        visible = 0
        for row in self.rows.values():
            item = row.item
            match = query in (item['name'] + ' ' + item['output']).casefold()
            match &= bool(self.plugin.setting('showInactive')) or item['active']
            row.setVisible(match)
            visible += int(match)
        self.empty.setVisible(not visible)
        self.empty.setText('Nessuna app corrisponde ai filtri.' if self.rows else
                           'Le app compaiono quando riproducono audio. Avvia un video, un gioco o un brano.')

    def sync(self):
        plugin = self.plugin
        enabled = plugin.backend is not None
        self.error.setText(plugin.error or ('Plugin fermo. Avvialo per usare i controlli.' if not enabled else ''))
        self.error.setVisible(bool(self.error.text()))
        self.output.sync()
        self.mic.sync()
        self.allButton.setEnabled(enabled)
        self.allButton.setChecked(plugin.allMuted)
        self.allButton.setText('Ripristina audio' if plugin.allMuted else 'Muto totale')
        self.summary.setText('Attivazione muto…' if plugin._mutePending else 'TUTTO SILENZIATO' if plugin.allMuted else 'Mixer pronto' if enabled else 'Fermo')
        setRole(self.summary, 'danger' if plugin.allMuted else 'muted')
        apps = plugin.apps()
        signature = tuple((a['key'], a['name']) for a in apps)
        if signature != self.appSignature:
            self.appSignature = signature
            self.target.clear()
            self.target.addItem('Scegli un’app', '')
            for app in apps:
                self.target.addItem(app['name'], app['key'])
        index = self.target.findData(plugin.selectedApp)
        self.target.setCurrentIndex(max(0, index))
        keys = {a['key'] for a in apps}
        for key in list(self.rows):
            if key not in keys:
                row = self.rows.pop(key)
                self.list.removeWidget(row)
                row.deleteLater()
        for app in apps:
            key = app['key']
            if key not in self.rows:
                self.rows[key] = AppRow(plugin, app)
                self.list.addWidget(self.rows[key])
            row = self.rows[key]
            row.item = app
            row.sync(app)
        self.count.setText(f'{len(apps)} app · {len(plugin.data["sessions"])} sessioni')
        self.mixerError.setText(plugin.data.get('mixer_error', ''))
        self.mixerError.setVisible(bool(self.mixerError.text()))
        self.filterRows()


class QuickWidget(QWidget):
    def __init__(self, plugin):
        super().__init__()
        self.plugin = plugin
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.label = makeLabel('', 'strong', wordWrap=True)
        layout.addWidget(self.label)
        self.status = makeLabel('', 'muted')
        layout.addWidget(self.status)
        self.allButton = makeButton('Muto totale', 'volume-x', 'primary')
        self.allButton.clicked.connect(plugin.toggleAll)
        layout.addWidget(self.allButton)
        plugin.changed.connect(self.sync)
        self.sync()

    def sync(self):
        out, mic = self.plugin.default('outputs'), self.plugin.default('inputs')
        self.label.setText(out['name'] if out else 'Nessuna uscita')
        self.status.setText('TUTTO SILENZIATO' if self.plugin.allMuted else 'Microfono disattivato' if mic and mic['muted'] else 'Microfono attivo' if mic else 'Nessun microfono')
        self.allButton.setText('Ripristina audio' if self.plugin.allMuted else 'Muto totale')
        self.allButton.setEnabled(self.plugin.backend is not None)
