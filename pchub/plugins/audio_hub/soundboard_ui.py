"""Soundboard tab: sounds with their keys, the anti-noise key and the 10 s confirmation banner."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QComboBox, QSlider, QFileDialog, QSizePolicy,
                               QDoubleSpinBox)
from pchub.ui.widgets import Card, makeButton, makeLabel
from .soundboard import MODES, SOUND_FILTER, comboText
from .ui import scroll_page


class KeyLine(QWidget):
    """Shows a key assignment and lets the user set or clear it."""

    def __init__(self, page, target):
        super().__init__()
        self.page, self.target = page, target
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.text = makeLabel('', 'strong')
        layout.addWidget(self.text, 1)
        self.setButton = makeButton('Imposta tasto', 'keyboard')
        self.setButton.clicked.connect(lambda: page.board() and page.board().beginCapture(target))
        self.clearButton = makeButton('', 'x', tooltip='Rimuovi il tasto')
        self.clearButton.clicked.connect(lambda: page.board() and page.board().clearKey(target))
        layout.addWidget(self.setButton)
        layout.addWidget(self.clearButton)

    def sync(self, combo):
        self.text.setText(comboText(combo) if combo else 'Nessun tasto')
        self.clearButton.setEnabled(bool(combo))
        self.setButton.setEnabled(self.page.board() is not None)


class SoundRow(Card):
    def __init__(self, page, sound):
        super().__init__(padding=12)
        self.page, self.id = page, sound['id']
        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        head = QHBoxLayout()
        self.title = makeLabel(sound['name'], 'strong')
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.title.setToolTip(sound['path'])
        head.addWidget(self.title, 1)
        test = makeButton('Prova', 'play')
        test.clicked.connect(lambda: page.board().preview(self.id))
        test.setToolTip('Riproduce il tratto scelto. Premi di nuovo per fermarlo.')
        remove = makeButton('', 'trash-2', tooltip='Elimina il suono')
        remove.clicked.connect(lambda: page.board().removeSound(self.id))
        head.addWidget(test)
        head.addWidget(remove)
        layout.addLayout(head)
        self.error = makeLabel('', 'danger', wordWrap=True)
        layout.addWidget(self.error)
        self.key = KeyLine(page, self.id)
        layout.addWidget(self.key)
        volume = QHBoxLayout()
        volume.addWidget(makeLabel('Volume', 'muted'))
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(sound['volume'])
        self.slider.setAccessibleName('Volume del suono')
        self.slider.valueChanged.connect(lambda v: (page.board().setVolume(self.id, v), self.value.setText(f'{v}%')))
        self.value = makeLabel(f"{sound['volume']}%", 'muted')
        volume.addWidget(self.slider, 1)
        volume.addWidget(self.value)
        layout.addLayout(volume)
        trim = QHBoxLayout()
        trim.addWidget(makeLabel('Inizio', 'muted'))
        self.start = QDoubleSpinBox()
        self.end = QDoubleSpinBox()
        for box, name in ((self.start, 'Inizio del suono in secondi'), (self.end, 'Fine del suono in secondi')):
            box.setDecimals(2)
            box.setSingleStep(0.1)
            box.setSuffix(' s')
            box.setKeyboardTracking(False)
            box.setAccessibleName(name)
        total = page.board().duration(self.id)
        self.start.setRange(0, max(0.0, total - 0.01))
        self.end.setRange(0, total)
        self.end.setSpecialValueText('Fino alla fine')
        self.start.setValue(sound['start'])
        self.end.setValue(sound['end'])
        trim.addWidget(self.start)
        trim.addWidget(makeLabel('Fine', 'muted'))
        trim.addWidget(self.end)
        trim.addWidget(makeLabel(f'di {total:.2f} s', 'muted'))
        trim.addStretch()
        layout.addLayout(trim)
        self.start.valueChanged.connect(self.trimChanged)
        self.end.valueChanged.connect(self.trimChanged)
        modes = QHBoxLayout()
        modes.addWidget(makeLabel('Premendo di nuovo il tasto', 'muted'))
        self.mode = QComboBox()
        for mode, text in MODES:
            self.mode.addItem(text, mode)
        self.mode.setCurrentIndex(max(0, self.mode.findData(sound['mode'])))
        self.mode.setAccessibleName('Comportamento del tasto')
        self.mode.activated.connect(lambda i: page.board().setMode(self.id, self.mode.itemData(i)))
        modes.addWidget(self.mode, 1)
        layout.addLayout(modes)

    def trimChanged(self):
        start, end = self.start.value(), self.end.value()
        if end and end <= start:
            self.end.blockSignals(True)
            self.end.setValue(0)             # an end before the start means "until the end"
            self.end.blockSignals(False)
            end = 0.0
        self.page.board().setTrim(self.id, start, end)

    def sync(self, sound, error):
        self.key.sync(sound['combo'])
        self.error.setText(error or '')
        self.error.setVisible(bool(error))


class SoundboardPage(QWidget):
    def __init__(self, plugin):
        super().__init__()
        self.plugin, self.rows, self.signature = plugin, {}, None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        area, layout = scroll_page()
        root.addWidget(area)
        layout.addWidget(makeLabel('Soundboard', 'section'))
        layout.addWidget(makeLabel('I suoni vengono aggiunti al microfono virtuale dopo il filtro: la riduzione del rumore non '
                                   'li tocca. I tasti funzionano ovunque e arrivano comunque all’app in primo piano. '
                                   'Dopo aver premuto un tasto hai 10 secondi per confermarlo.', 'muted', wordWrap=True))
        self.banner = Card(padding=12)
        banner = QVBoxLayout(self.banner)
        self.bannerText = makeLabel('', 'strong', wordWrap=True)
        banner.addWidget(self.bannerText)
        buttons = QHBoxLayout()
        self.confirmButton = makeButton('Conferma', 'check', 'primary')
        self.confirmButton.clicked.connect(lambda: self.board() and self.board().confirm())
        self.cancelButton = makeButton('Annulla', 'x')
        self.cancelButton.clicked.connect(self.cancel)
        buttons.addWidget(self.confirmButton)
        buttons.addWidget(self.cancelButton)
        buttons.addStretch()
        banner.addLayout(buttons)
        layout.addWidget(self.banner)
        self.message = makeLabel('', 'danger', wordWrap=True)
        layout.addWidget(self.message)

        anti = Card(padding=14)
        antiLayout = QVBoxLayout(anti)
        antiLayout.setSpacing(8)
        antiLayout.addWidget(makeLabel('Tasto anti-rumore', 'strong'))
        antiLayout.addWidget(makeLabel('Disattiva la soppressione del rumore con un tasto o una combinazione.', 'muted', wordWrap=True))
        self.antiKey = KeyLine(self, 'anti')
        antiLayout.addWidget(self.antiKey)
        self.mode = QComboBox()
        self.mode.addItem('Premi per attivare / disattivare', 'toggle')
        self.mode.addItem('Tieni premuto per disattivare', 'hold')
        self.mode.setAccessibleName('Modalità del tasto anti-rumore')
        self.mode.activated.connect(lambda i: plugin.setSetting('antiNoiseMode', self.mode.itemData(i)))
        antiLayout.addWidget(self.mode)
        layout.addWidget(anti)

        head = QHBoxLayout()
        head.addWidget(makeLabel('Suoni', 'section'), 1)
        stop = makeButton('Ferma suoni', 'square')
        stop.clicked.connect(lambda: self.board() and self.board().stopSounds())
        add = makeButton('Aggiungi suono…', 'plus', 'primary')
        add.clicked.connect(self.addSounds)
        head.addWidget(stop)
        head.addWidget(add)
        layout.addLayout(head)
        self.list = QVBoxLayout()
        self.list.setSpacing(8)
        layout.addLayout(self.list)
        self.empty = makeLabel('Nessun suono. Aggiungi file WAV o MP3.', 'muted', wordWrap=True)
        layout.addWidget(self.empty)
        layout.addStretch()
        self.tick = QTimer(self)
        self.tick.timeout.connect(self.syncBanner)
        self.tick.start(250)
        self.connected = None
        plugin.changed.connect(self.sync)
        plugin.settingUpdated.connect(lambda key, value: key == 'antiNoiseMode' and self.sync())
        self.sync()

    def board(self):
        return self.plugin.soundboard

    def cancel(self):
        board = self.board()
        if board:
            board.cancelCapture()
            board.discard()

    def addSounds(self):
        board = self.board()
        if not board:
            return
        paths, _ = QFileDialog.getOpenFileNames(self, 'Scegli i suoni', '', SOUND_FILTER)
        for path in paths:
            board.addSound(path)

    def syncBanner(self):
        board = self.board()
        pending = board.pendingInfo() if board else None
        capturing = board.capturing() if board else None
        self.banner.setVisible(bool(pending or capturing))
        self.confirmButton.setVisible(bool(pending))
        if pending:
            target, text, left = pending
            self.bannerText.setText(f'«{board.targetLabel(target)}» → {text}\nConferma entro {int(left) + 1} s, altrimenti viene scartato.')
        elif capturing:
            self.bannerText.setText(f'Premi ora il tasto o la combinazione per «{board.targetLabel(capturing)}», poi rilasciali. Esc annulla.')

    def sync(self):
        board = self.board()
        if board and self.connected is not board:
            self.connected = board
            board.notice.connect(self.showNotice)
        self.antiKey.sync(board.antiCombo if board else [])
        self.mode.setCurrentIndex(max(0, self.mode.findData(self.plugin.setting('antiNoiseMode'))))
        sounds = board.sounds if board else []
        signature = tuple((s['id'], s['name']) for s in sounds)
        if signature != self.signature:
            self.signature = signature
            for row in self.rows.values():
                self.list.removeWidget(row)
                row.deleteLater()
            self.rows = {}
            for sound in sounds:
                self.rows[sound['id']] = SoundRow(self, sound)
                self.list.addWidget(self.rows[sound['id']])
        for sound in sounds:
            self.rows[sound['id']].sync(sound, board.errors.get(sound['id']))
        self.empty.setVisible(not sounds)
        self.syncBanner()

    def showNotice(self, text):
        self.message.setText(text)
        self.message.setVisible(bool(text))
        QTimer.singleShot(8000, lambda: self.message.setText('') or self.message.setVisible(False))
