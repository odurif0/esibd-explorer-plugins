"""Overview: one page that shows the beamline and turns every device ON or OFF.

User request (2026-11-22): a unified, simple page with the essential parameters, one card per chamber in beam
order with its pressure, and a general ON/OFF. Only loading a preset writes setpoints. All ON and All OFF
press each device's own ON button, as the operator would in Explorer's device bar. All ON: one device after the
other in beam order, after a confirmation, stopping at the first failure. All OFF: no confirmation; scans and maps
stop first, then every supply's OFF is pressed at once (ESI, AMX, PSU, AMPR), the readers (DMMR, TPG366) once the
supplies are OFF; a device that fails or hangs never holds the others. A device's
lights and states are those its plugin reports. Pressure interlock (user, 2026-12-02): above a pressure limit (Settings:
1e-2 mbar for Q1–Q4, 1 mbar for the funnels) the supplies that are ON are turned OFF and an OFF one may not start.
Logic without Qt in ``_runtime/_overview.py``; events in
<Explorer data path>/logs/overview/overview.log.
SPDX-License-Identifier: MIT
"""
from __future__ import annotations

from collections import deque
import html
import importlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time

from PyQt6.QtCore import QPointF, Qt, QTimer
from PyQt6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPalette, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QDialogButtonBox, QFrame, QGridLayout, QHBoxLayout,
                             QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QStyle,
                             QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget)

from esibd.core import PARAMETERTYPE, PLUGINTYPE, PRINT, parameterDict
from esibd.plugins import Plugin, Scan

_RUNTIME_FILES = ("__init__.py", "_overview.py", "_presets.py", "_alarms.py")


def _load_runtime():
    # Explorer imports every root *.py file without sys.modules registration: the runtime is loaded privately.
    root = Path(__file__).resolve().parent / "_runtime"
    missing = [name for name in _RUNTIME_FILES if not (root / name).is_file()]
    if missing:
        raise ModuleNotFoundError(f"Missing bundled Overview runtime file(s) in {root}: {', '.join(missing)}")
    name = f"_esibd_bundled_overview_{root.parent.name}"
    try:
        if name not in sys.modules:
            spec = importlib.util.spec_from_file_location(name, root / "__init__.py", submodule_search_locations=[str(root)])
            if spec is None or spec.loader is None:
                raise ModuleNotFoundError(f"Cannot load the bundled Overview runtime: {root}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
        return tuple(importlib.import_module(f"{name}.{module}") for module in ("_overview", "_presets", "_alarms"))
    except BaseException:
        for key in [key for key in sys.modules if key == name or key.startswith(name + ".")]:
            sys.modules.pop(key, None)
        raise


_overview, _presets, _alarms = _load_runtime()


def providePlugins():
    return [Overview]


# Status colours (a device, the pressure, Sync, a value outside its window); everything else follows the palette.
LIGHTS = {"on": "#2f855a", "ok": "#2f855a", "busy": "#c05621", "fault": "#c53030", "off": "#718096",
          "unknown": "#718096"}
LIGHTS_DARK = {"on": "#68d391", "ok": "#68d391", "busy": "#f6ad55", "fault": "#fc8181", "off": "#a0aec0",
               "unknown": "#a0aec0"}
WARN = "#dd6b20"
ALL_OFF, ALL_ON = "#c53030", "#2f855a"
SURFACE = "rgba(127, 127, 127, 0.08)"  # Cards and bars: a shade of the window, light or dark theme alike.
LINE = "rgba(127, 127, 127, 0.24)"
HOVER = "rgba(127, 127, 127, 0.16)"
CARD_STYLE = f"QFrame#overviewCard {{ background-color: {SURFACE}; border: 1px solid {LINE}; border-radius: 10px; }}"
BAR_STYLE = f"QFrame#overviewBar {{ background-color: {SURFACE}; border-radius: 10px; }}"
CHIP_STYLE = (f"QToolButton {{ border: 1px solid {LINE}; border-radius: 11px; padding: 2px 10px 2px 6px; }}"
              f"QToolButton:hover {{ background-color: {HOVER}; }}")
MENU_STYLE = (f"QToolButton {{ border: none; border-radius: 7px; padding: 4px 10px; font-weight: 600; }}"
              f"QToolButton:hover {{ background-color: {HOVER}; }} QToolButton::menu-indicator {{ image: none; width: 0; }}")


def _dark(widget):
    return widget.palette().color(QPalette.ColorRole.Window).lightness() < 128


def _color(light, dark):
    return (LIGHTS_DARK if dark else LIGHTS).get(light, LIGHTS["unknown"])


def _rgba(color, alpha):
    color = QColor(color)
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha})"


def _pill(color, radius=11):
    """A rounded label tinted with its status colour (Qt draws square corners for a radius over half the height)."""
    return (f"QLabel {{ background-color: {_rgba(color, 0.16)}; color: {color}; border-radius: {radius}px;"
            f" padding: {max(1, radius - 8)}px {radius}px; font-weight: 600; }}")


def _filled(color):
    """All OFF and All ON: a button filled with its colour."""
    color = QColor(color)
    return (f"QPushButton {{ background-color: {color.name()}; color: white; border: none; border-radius: 7px;"
            " padding: 6px 16px; font-weight: 600; }"
            f"QPushButton:hover {{ background-color: {color.lighter(112).name()}; }}"
            f"QPushButton:pressed {{ background-color: {color.darker(115).name()}; }}"
            "QPushButton:disabled { background-color: rgba(127, 127, 127, 0.35); color: rgba(255, 255, 255, 0.75); }")


def _dot(color, size=10):
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return QIcon(pixmap)


def _dim(label):
    label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    return label


def _fonts():
    """Values in the interface font with tabular digits (they change every second without jumping), the main one large."""
    base = QApplication.font()
    value = QFont(base)
    value.setWeight(QFont.Weight.DemiBold)
    try:  # Qt 6.7 and later.
        value.setFeature(QFont.Tag.fromString("tnum"), 1)
    except (AttributeError, TypeError, ValueError):
        pass
    main = QFont(value)
    main.setPointSizeF(max(base.pointSizeF(), 9.0) * 1.6)
    main.setWeight(QFont.Weight.Bold)
    title = QFont(base)
    title.setPointSizeF(max(base.pointSizeF(), 9.0) * 1.1)
    title.setWeight(QFont.Weight.Bold)
    small = QFont(base)
    small.setPointSizeF(max(base.pointSizeF(), 9.0) * 0.9)
    return {"value": value, "main": main, "title": title, "small": small}


class _Elided(QLabel):
    """One line, cut with … when the room is short; the whole text in its tooltip."""

    def __init__(self, text=""):
        super().__init__(text)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(30)

    def setText(self, text):  # noqa: N802 - Qt
        super().setText(text)
        self.setToolTip(text if self.fontMetrics().horizontalAdvance(text) > self.width() else "")

    def paintEvent(self, event):  # noqa: ARG002, N802 - Qt
        painter = QPainter(self)
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        self.style().drawItemText(painter, self.rect(), int(self.alignment() | Qt.AlignmentFlag.AlignVCenter), self.palette(),
                                  self.isEnabled(), text, self.foregroundRole())
        painter.end()


class _Trend(QWidget):
    """The last 30 minutes of one value, sampled by the Overview itself (never from Explorer's history)."""

    WINDOW_S = 1800.0

    def __init__(self):
        super().__init__()
        self.points = deque(maxlen=4000)
        self.setFixedHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip("Last 30 min.")

    def add(self, when, value):
        self.points.append((when, value))
        while self.points and self.points[0][0] < when - self.WINDOW_S:
            self.points.popleft()
        self.update()

    def paintEvent(self, event):  # noqa: ARG002, N802 - Qt
        values = [v for _, v in self.points if v is not None]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        painter.setPen(palette.color(QPalette.ColorRole.PlaceholderText))
        painter.drawText(self.rect().adjusted(0, 0, -2, 0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
                         "30 min")
        if len(values) < 2:
            painter.end()
            return
        low, high = min(values), max(values)
        span = (high - low) or abs(high) or 1.0
        end = self.points[-1][0]
        width, height = self.width() - 46, self.height() - 4
        color = palette.color(QPalette.ColorRole.Highlight)
        line = QPolygonF()
        lines = []
        for when, value in self.points:
            if value is None:
                if line.size() > 1:
                    lines.append(line)
                line = QPolygonF()
                continue
            line.append(QPointF(width * (1 - (end - when) / self.WINDOW_S), 2 + height * (1 - (value - low) / span)))
        if line.size() > 1:
            lines.append(line)
        for points in lines:  # A soft area under the line, then the line.
            area = QPolygonF(points)
            area.append(QPointF(points.last().x(), height + 2))
            area.append(QPointF(points.first().x(), height + 2))
            fill = QColor(color)
            fill.setAlpha(40)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawPolygon(area)
            pen = QPen(color)
            pen.setWidthF(1.6)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolyline(points)
        painter.end()


class _Card(QFrame):
    """One chamber: its title and pressure badge, then its rows; the main value of the card in large digits."""

    def __init__(self, card, fonts):
        super().__init__()
        self.setObjectName("overviewCard")
        self.setStyleSheet(CARD_STYLE)
        self.base_title = card["title"]
        self.gauge = card.get("pressure")
        self._badge = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(3)
        head = QHBoxLayout()
        self.title = QLabel(card["title"])
        self.title.setFont(fonts["title"])
        self.pressure = QLabel("")
        self.pressure.setFont(fonts["small"])
        self.pressure.setVisible(False)
        head.addWidget(self.title)
        head.addStretch(1)
        head.addWidget(self.pressure)
        layout.addLayout(head)
        layout.addSpacing(4)
        self.rows = []
        for row in card["rows"]:
            line = QHBoxLayout()
            name = _dim(QLabel(row["label"]))
            value = QLabel("—")
            value.setFont(fonts["main"] if row.get("main") else fonts["value"])
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            line.addWidget(name)
            line.addStretch(1)
            line.addWidget(value)
            layout.addLayout(line)
            small = _dim(QLabel(""))
            small.setFont(fonts["small"])
            small.setAlignment(Qt.AlignmentFlag.AlignRight)
            small.setVisible(False)
            layout.addWidget(small)
            trend = None
            if row.get("trend"):
                trend = _Trend()
                layout.addWidget(trend)
            self.rows.append((name, value, small, trend))
        layout.addStretch(1)
        self.setMinimumWidth(_Cards.CARD_W)
        self.setMaximumWidth(_Cards.CARD_MAX_W)  # Compact cards; the label stays near its value.

    def show_view(self, view, when, level="unknown", dark=False):
        """``level``: the pressure against its interlock limit, 'ok', 'fault' (above) or 'unknown'."""
        title = self.base_title + (f" · {view.owner}" if view.owner else "")
        if self.title.text() != title:
            self.title.setText(title)
            self.title.setToolTip(f"{view.owner} drives this quadrupole." if view.owner else "")
        text = view.pressure.replace(" mbar", "") if view.pressure not in ("", "—") else view.pressure
        if self.pressure.text() != text:
            self.pressure.setText(text)
            self.pressure.setVisible(bool(text))
        badge = (level, dark)
        if badge != self._badge:
            self._badge = badge
            self.pressure.setStyleSheet(_pill(_color(level, dark), radius=8))
        self.pressure.setToolTip(f"{view.pressure} — {view.pressure_tip}" if text not in ("", "—") else view.pressure_tip)
        for (name, value, small, trend), row in zip(self.rows, view.rows):
            if value.text() != row.text:
                value.setText(row.text)
            style = f"color: {WARN};" if row.warn else ""
            if value.styleSheet() != style:
                value.setStyleSheet(style)
            value.setToolTip(row.tooltip)
            name.setToolTip(row.tooltip)
            if small.text() != row.small:
                small.setText(row.small)
                small.setVisible(bool(row.small))
            if trend is not None:
                trend.add(when, row.trend)

    def restyle(self):
        self.setStyleSheet("")
        self.setStyleSheet(CARD_STYLE)
        self._badge = None


class _Cards(QWidget):
    """The cards in beam order, left to right then top to bottom; fewer columns when the dock is narrow."""

    CARD_W = 210
    CARD_MAX_W = 340
    MAX_COLUMNS = 4  # Eight cards: two rows of four on a wide dock.

    def __init__(self, cards):
        super().__init__()
        self.cards = cards
        self.grid = QGridLayout(self)
        # Room for the vertical scroll bar: in a short dock the last column slid under it (probe, 2026-11-22).
        self.grid.setContentsMargins(0, 0, self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent) + 2, 0)
        self.grid.setSpacing(10)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.columns = 0
        self._place(self.MAX_COLUMNS)

    def _place(self, columns):
        if columns == self.columns:
            return
        self.columns = columns
        for card in self.cards:
            self.grid.removeWidget(card)
        for index, card in enumerate(self.cards):
            self.grid.addWidget(card, index // columns, index % columns)
        rows = -(-len(self.cards) // columns)
        for row in range(rows + 8):  # The cards keep their height; an empty last row takes the rest.
            self.grid.setRowStretch(row, 1 if row == rows else 0)

    def resizeEvent(self, event):  # noqa: N802 - Qt
        spacing = self.grid.spacing()
        self._place(max(1, min(self.MAX_COLUMNS, (event.size().width() + spacing) // (self.CARD_W + spacing))))
        super().resizeEvent(event)


class Overview(Plugin):
    """The beamline on one page, one card per chamber in beam order, and All ON / All OFF for every device.

    Only loading a preset writes setpoints, through the device plugins. All ON presses each device's own ON button, one
    after the other, All OFF those of every supply at once; a device's state is the one its plugin reports. Pressure interlock (Settings): above its limit on a gauge,
    the supplies (ESI, AMX, PSU, AMPR) are turned OFF and may not start until it is back below.
    """

    name = "Overview"
    pluginType = PLUGINTYPE.CONTROL
    version = "0.6.5"
    supportedVersion = "1.0"
    iconFile = "overview.png"
    CONFIG_FILE = "Overview.json"
    REFRESH_MS = 1000
    SEQUENCE_MS = 250
    INTERLOCK_RETRY_S = 30.0  # A supply still ON above the threshold after an OFF is pressed again.
    # Values without Explorer's Settings (they replace these attributes once it has loaded them).
    pressure_interlock = True
    pressure_limit = _overview.PRESSURE_LIMIT
    funnel_limit = _overview.FUNNEL_LIMIT

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.clock = time.monotonic  # Tests may give their own.
        self._board = None
        self._config = {}
        self._config_broken = False
        self._sequence = None
        self._timer = None
        self._sequence_timer = None
        self._buttons = {}
        self._states = {}
        self._refresh_error = ""
        self._interlock = _overview.Interlock()
        self._guard = _overview.StartGuard(self._start_refusal, self._start_refused, self._start_allowed)
        self._interlock_error = ""
        self._interlock_tried = None  # When the supplies were last pressed OFF by the interlock.
        self._preset = None  # The preset last loaded or saved (its file's content).
        self._preset_load = None  # A Load in progress.
        self._alarms = _alarms.Alarms()
        self._journal = _alarms.Journal()
        self._load_timer = None
        self._interlock_state = None
        self.cards = None

    # ---------------------------------------------------------------- settings
    def getDefaultSettings(self):
        settings = super().getDefaultSettings()
        settings[f"{self.name}/Pressure interlock"] = parameterDict(
            value=True, parameterType=PARAMETERTYPE.BOOL, attr="pressure_interlock",
            toolTip="Turn the supplies (ESI, AMX, PSU, AMPR) OFF above the pressure threshold, and refuse their start.")
        settings[f"{self.name}/Pressure threshold (mbar)"] = parameterDict(
            value=_overview.PRESSURE_LIMIT, minimum=0, maximum=1e3, parameterType=PARAMETERTYPE.EXP,
            attr="pressure_limit", instantUpdate=False, displayDecimals=1,
            toolTip="Q1 to Q4 (P3–P6): above it for 3 s, the supplies go OFF and may not start. 0: not watched.")
        settings[f"{self.name}/Funnel threshold (mbar)"] = parameterDict(
            value=_overview.FUNNEL_LIMIT, minimum=0, maximum=1e3, parameterType=PARAMETERTYPE.EXP,
            attr="funnel_limit", instantUpdate=False, displayDecimals=1,
            toolTip="Funnels (P1, P2), normally at 0.38 mbar: above it for 3 s, the supplies go OFF. 0: not watched.")
        return settings

    # ---------------------------------------------------------------- configuration
    def _config_path(self):
        return Path(self.pluginManager.Settings.configPath) / self.CONFIG_FILE

    def _load_config(self):
        """Layout (default: the lab beamline) and the output addresses already seen for its channel names."""
        path = self._config_path()
        layout = _overview.DEFAULT_LAYOUT
        if not path.is_file():
            return layout, {}
        try:
            self._config = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(self._config, dict):
                raise ValueError("not a JSON object")
            if "cards" in self._config:
                layout = _overview.check_layout(self._config["cards"])
            addresses = self._config.get("addresses", {})
            return layout, addresses if isinstance(addresses, dict) else {}
        except (OSError, ValueError) as exc:
            self._config_broken = True  # Never overwritten: the operator's file is kept as it is.
            self.print(f"{path.name} not used ({exc}); the default layout is shown.", flag=PRINT.WARNING)
            return _overview.DEFAULT_LAYOUT, {}

    def _save_addresses(self):
        resolver = self._board.resolver
        resolver.changed = False
        if self._config_broken:
            return
        self._config["addresses"] = dict(sorted(resolver.bindings.items()))
        path = self._config_path()
        try:
            temporary = path.with_name(path.name + ".tmp")
            temporary.write_text(json.dumps(self._config, indent=1, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, path)
        except OSError as exc:
            self._log(f"Cannot save {path.name}: {exc}")

    # ---------------------------------------------------------------- GUI
    def initGUI(self):
        super().initGUI()
        layout, addresses = self._load_config()
        self._board = _overview.Board(layout, addresses)
        fonts = _fonts()
        # Bar: All OFF, All ON, the pressure, the running sequence, then the preset.
        bar = QFrame()
        bar.setObjectName("overviewBar")
        bar.setStyleSheet(BAR_STYLE)
        top = QHBoxLayout(bar)
        top.setContentsMargins(8, 6, 8, 6)
        top.setSpacing(8)
        self.all_off_button = QPushButton("■  All OFF")
        self.all_off_button.setToolTip("Turn every device OFF now.")
        self.all_off_button.setStyleSheet(_filled(ALL_OFF))
        self.all_on_button = QPushButton("▶  All ON")
        self.all_on_button.setToolTip("Turn every device ON in beam order.")
        self.all_on_button.setStyleSheet(_filled(ALL_ON))
        self.all_off_button.clicked.connect(self.all_off)
        self.all_on_button.clicked.connect(self.all_on)
        self.interlock_label = QLabel("")
        self.sequence_label = _dim(_Elided(""))
        self.preset_combo = QComboBox()
        self.preset_combo.setToolTip("Saved setpoints: AMPR voltages, RF amplitudes, AMX timing.")
        self.preset_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.preset_combo.setMinimumWidth(90)
        self.preset_label = _dim(QLabel(""))
        self.preset_label.setFont(fonts["small"])
        self.load_action = QAction("Load preset…", self)
        self.load_action.setToolTip("Show what the preset changes, then apply it. Nothing is turned ON.")
        self.load_action.triggered.connect(self.load_preset)
        self.save_action = QAction("Save preset…", self)
        self.save_action.triggered.connect(self.save_preset)
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        menu.addAction(self.load_action)
        menu.addAction(self.save_action)
        self.preset_menu = QToolButton()
        self.preset_menu.setText("⋯")
        self.preset_menu.setToolTip("Load or save a preset.")
        self.preset_menu.setMenu(menu)
        self.preset_menu.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.preset_menu.setStyleSheet(MENU_STYLE)
        top.addWidget(self.all_off_button)
        top.addWidget(self.all_on_button)
        top.addSpacing(6)
        top.addWidget(self.interlock_label)
        top.addWidget(self.sequence_label, 1)
        top.addWidget(_dim(QLabel("Preset")))
        top.addWidget(self.preset_combo)
        top.addWidget(self.preset_label)
        top.addWidget(self.preset_menu)
        self._fill_presets()
        # Alarms: shown only while there are some.
        self.alarm_box = QFrame()
        self.alarm_box.setObjectName("overviewAlarms")
        alarms = QHBoxLayout(self.alarm_box)
        alarms.setContentsMargins(12, 6, 8, 6)
        self.alarm_label = QLabel("")
        self.alarm_label.setWordWrap(True)
        self.alarm_label.setTextFormat(Qt.TextFormat.RichText)
        self.alarm_button = QPushButton("Acknowledge")
        self.alarm_button.setToolTip("The alarms have been seen; those still present stay listed.")
        self.alarm_button.clicked.connect(self.acknowledge_alarms)
        alarms.addWidget(self.alarm_label, 1)
        alarms.addWidget(self.alarm_button, 0, Qt.AlignmentFlag.AlignTop)
        self.alarm_box.setVisible(False)
        self._alarm_style = None
        # Device chips, the cards, then one footer line.
        self.device_row = QHBoxLayout()
        self.device_row.setSpacing(6)
        self.device_row.addStretch(1)
        self.cards = _Cards([_Card(card, fonts) for card in self._board.layout])
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)  # Fewer columns instead.
        scroll.setWidget(self.cards)
        self.activity_label = _dim(QLabel(""))
        self.activity_label.setTextFormat(Qt.TextFormat.RichText)
        self.log_label = _dim(_Elided(""))
        self.log_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        footer = QHBoxLayout()
        footer.addWidget(self.activity_label)
        footer.addWidget(self.log_label, 1)
        main = QVBoxLayout()
        main.setSpacing(8)
        main.addWidget(bar)
        main.addWidget(self.alarm_box)
        main.addLayout(self.device_row)
        main.addWidget(scroll, 1)
        main.addLayout(footer)
        self.addContentLayout(main)

    def finalizeInit(self):
        super().finalizeInit()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(self.REFRESH_MS)
        self._sequence_timer = QTimer(self)
        self._sequence_timer.timeout.connect(self._tick_sequence)
        self._load_timer = QTimer(self)
        self._load_timer.timeout.connect(self._tick_load)

    def updateTheme(self):
        super().updateTheme()
        for card in getattr(self.cards, "cards", ()):
            card.restyle()
        self._states = {}  # Lights, pressure and alarms redrawn at the next refresh.
        self._interlock_state = None
        self._alarm_style = None

    def _devices(self):
        return list(self.pluginManager.DeviceManager.getDevices())

    def _plugin(self, name):
        plugin = getattr(self.pluginManager, name, None)
        return plugin if getattr(plugin, "name", None) == name else None

    def refresh(self):
        """Once a second on the Qt thread: the latest values only, never a history, never a call to a device."""
        if self._board is None or self.cards is None:
            return
        self._tick_interlock()
        try:
            devices = self._devices()
            self._board.update(devices, self.pluginManager.DeviceManager.channels())
            if self._board.resolver.changed:
                self._save_addresses()
            self._show_lights(devices)
            when = time.time()
            levels, dark = self._pressure_levels(), _dark(self.cards)
            for card, view in zip(self.cards.cards, self._board.cards(self._quadrupole_owner())):
                card.show_view(view, when, levels.get(card.gauge, "unknown"), dark)
            self._show_activity()
            self._show_preset()
            self._tick_alarms(devices)
            self._refresh_error = ""
        except Exception as exc:  # noqa: BLE001 - said once, never raised into Qt's timer
            text = f"Overview not refreshed: {exc}"
            if text != self._refresh_error:
                self._refresh_error = text
                self._log(text)
                self.print(text, flag=PRINT.WARNING)

    def _show_lights(self, devices):
        shown = _overview.managed(devices, True)
        names = [device.name for device in shown]
        if names != list(self._buttons):
            for button in self._buttons.values():
                self.device_row.removeWidget(button)
                button.deleteLater()
            self._buttons, self._states = {}, {}
            for index, name in enumerate(names):
                button = QToolButton()
                button.setText(name)
                button.setStyleSheet(CHIP_STYLE)
                button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                button.clicked.connect(lambda _checked=False, n=name: self._open(n))
                self.device_row.insertWidget(index, button)
                self._buttons[name] = button
        for device in shown:
            state = _overview.light(device)
            if self._states.get(device.name) == state:
                continue
            previous = self._states.get(device.name)
            self._states[device.name] = state
            button = self._buttons[device.name]
            button.setIcon(_dot(_color(state[0], _dark(button))))
            detail = _overview.main_state(device)
            button.setToolTip(f"{state[1]}" + (f" ({detail})" if detail and detail != state[1] else "") + ". Click: its tab.")
            if previous is not None:
                self._log(f"{device.name}: {previous[1]} → {state[1]}")

    def _open(self, name):
        device = next((d for d in self._devices() if d.name == name), None)
        if device is not None:
            device.raiseDock(True)

    # ---------------------------------------------------------------- activity (MScan, Transmission, Sync)
    def _map_running(self, mscan):
        owns = getattr(mscan, "_map_owns_scans", None)
        try:
            return bool(owns()) if callable(owns) else False
        except Exception:  # noqa: BLE001
            return False

    def _quadrupole_owner(self):
        mscan = self._plugin("MScan")
        if mscan is None:
            return None
        if self._map_running(mscan):
            return str(getattr(mscan, "quadrupole", "") or ""), "MScan map"
        if getattr(mscan, "recording", False):
            return str(getattr(mscan, "quadrupole", "") or ""), "MScan scan"
        return None

    def _transmission_busy(self, transmission):
        busy = getattr(transmission, "_busy", None)
        try:
            return bool(busy()) if callable(busy) else bool(getattr(transmission, "recording", False))
        except Exception:  # noqa: BLE001
            return False

    def _show_activity(self):
        parts = []
        mscan = self._plugin("MScan")
        if mscan is not None:
            if self._map_running(mscan):
                parts.append(html.escape(f"MScan map: {getattr(mscan, 'map_status', '') or 'running'}"))
            elif getattr(mscan, "recording", False):
                parts.append("MScan scan running")
        transmission = self._plugin("Transmission")
        if transmission is not None and self._transmission_busy(transmission):
            parts.append("Transmission running")
        for scan in self.pluginManager.getPluginsByClass(Scan):
            if scan.name not in ("MScan", "Transmission") and getattr(scan, "recording", False):
                parts.append(html.escape(f"{scan.name} running"))
        sync = self._plugin("Sync")
        if sync is not None and callable(getattr(sync, "light_state", None)):
            state, words = sync.light_state()
            parts.append(f"<span style='color:{_color(state, _dark(self.activity_label))}'>●</span> "
                         + html.escape(f"Sync: {words}"))
        text = " · ".join(parts) or "No scan running"
        if self.activity_label.text() != text:
            self.activity_label.setText(text)

    def _activity_running(self):
        """What still runs and must stop before All OFF turns the devices OFF ('' when nothing)."""
        running = []
        mscan = self._plugin("MScan")
        if mscan is not None and self._map_running(mscan):
            running.append("MScan map")
        transmission = self._plugin("Transmission")
        if transmission is not None and self._transmission_busy(transmission):
            running.append("Transmission")
        for scan in self.pluginManager.getPluginsByClass(Scan):
            if getattr(scan, "recording", False) or not getattr(scan, "finished", True):
                running.append(scan.name)
        return ", ".join(dict.fromkeys(running))

    def _stop_activity(self, reason="All OFF pressed."):
        """All OFF or the interlock, first: the map (as its Stop map button), Transmission, then every scan (Explorer's stopScans)."""
        mscan = self._plugin("MScan")
        if mscan is not None and self._map_running(mscan):
            handler = getattr(mscan, "_map_action", None)  # The Map… button: stops a running or starting map.
            if callable(handler):
                handler()
        transmission = self._plugin("Transmission")
        if transmission is not None:
            if getattr(transmission, "_bringup", None) is not None and callable(getattr(transmission, "cancel_bringup", None)):
                transmission.cancel_bringup(reason)
            if self._transmission_busy(transmission) and callable(getattr(transmission, "stop_optimization", None)):
                transmission.stop_optimization()
        self.pluginManager.DeviceManager.stopScans()

    # ---------------------------------------------------------------- alarms and journal
    def _tick_alarms(self, devices):
        conditions = {}
        if self._interlock.tripped:
            conditions["interlock"] = f"Pressure high ({self._interlock.cause}): supplies OFF"
        conditions.update(_alarms.device_faults(devices, self.running()))
        conditions.update(_alarms.spray(self._board))
        conditions.update(_alarms.psu_limits(devices))
        sync = self._plugin("Sync")
        if sync is not None:
            conditions.update(_alarms.sync(sync))
        self._alarms.update(self.clock(), conditions, self._log)
        self._show_alarms()
        outputs = _presets.outputs(self._board)
        quiet = bool(self._activity_running())
        source = "preset" if self._load_busy() else ""
        self._journal.update(self.clock(), _alarms.setpoints(outputs, _presets.amx_devices(self._board)), quiet, source, self._log)

    def acknowledge_alarms(self):
        self._alarms.acknowledge()
        self._log("Alarms acknowledged.")
        self._show_alarms()

    def _show_alarms(self):
        lines = self._alarms.lines()
        dark = _dark(self.alarm_box)
        text = "<br>".join(f"<span style='color:{_color(light, dark)}'>●</span> {html.escape(line)}" for line, light in lines[:4])
        if len(lines) > 4:
            text += f"<br>+{len(lines) - 4} more in the log"
        if self.alarm_label.text() != text:
            self.alarm_label.setText(text)
        style = (bool(self._alarms.unacknowledged), dark)
        if style != self._alarm_style:  # Red while one is not acknowledged, grey once all are.
            self._alarm_style = style
            color = _color("fault" if style[0] else "unknown", dark)
            self.alarm_box.setStyleSheet(f"QFrame#overviewAlarms {{ background-color: {_rgba(color, 0.12)};"
                                         f" border-left: 3px solid {color}; border-radius: 8px; }}")
        self.alarm_box.setVisible(bool(lines))
        self.alarm_button.setVisible(bool(self._alarms.unacknowledged))

    # ---------------------------------------------------------------- presets
    def _presets_folder(self):
        return Path(self.pluginManager.Settings.configPath) / "Overview"

    def _fill_presets(self, select=""):
        names = _presets.stored(self._presets_folder()) if getattr(self, "pluginManager", None) else []
        wanted = select or self.preset_combo.currentText()
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItems(names)
        if wanted in names:
            self.preset_combo.setCurrentText(wanted)
        self.preset_combo.blockSignals(False)
        self.load_action.setEnabled(bool(names))

    def _load_busy(self):
        return self._preset_load is not None and not self._preset_load.finished

    def _show_preset(self):
        if self._load_busy():
            text = f"loading… {len(self._preset_load.pending)} left"
        elif self._preset is None:
            text = ""
        else:
            count = _presets.modified(self._preset, self._board)
            text = "as loaded" if not count else f"modified ({count})"
            if self.preset_combo.currentText() != self._preset["name"]:
                text = f"{self._preset['name']} {text}"
        if self.preset_label.text() != text:
            self.preset_label.setText(text)

    def save_preset(self):
        """Save the present setpoints as a preset; asks for a name and a comment."""
        answer = self._ask_save(self._preset["name"] if self._preset else "")
        if answer is None:
            return
        name, comment = answer
        try:
            path = self._presets_folder() / f"{_presets.check_name(name)}.json"
            if path.exists() and not self._confirm_overwrite(name):
                return
            preset = _presets.capture(self._board, name, comment, self.version)
            _presets.write(path, preset)
        except (OSError, ValueError) as exc:
            self._log(f"Preset not saved: {exc}")
            self.print(f"Preset not saved: {exc}", flag=PRINT.WARNING)
            return
        self._preset = preset
        self._fill_presets(preset["name"])
        self._log(f"Preset {preset['name']} saved ({len(preset['outputs'])} outputs, {len(preset['amx'])} AMX).")

    def load_preset(self):
        """The differences of the selected preset, then, once accepted, the writes."""
        name = self.preset_combo.currentText()
        path = self._presets_folder() / f"{name}.json"
        try:
            preset = _presets.read(path)
            difference = _presets.difference(preset, self._board)
        except (OSError, ValueError) as exc:
            self._log(f"Preset not loaded: {exc}")
            self.print(f"Preset not loaded: {exc}", flag=PRINT.WARNING)
            return
        busy = self._load_refusal()
        if not self._confirm_load(preset, difference, busy):
            return
        busy = self._load_refusal()  # It may have changed while the dialog was open.
        if busy:
            self._log(f"Preset {name} not loaded: {busy}.")
            self.print(f"Preset {name} not loaded: {busy}.", flag=PRINT.WARNING)
            return
        self._preset = preset
        self._preset_load = _presets.Load(difference, self._log)
        self.print(f"Loading preset {name}.")
        self._tick_load()
        if self._load_busy():
            self._load_timer.start(self.SEQUENCE_MS)

    def _load_refusal(self):
        """Why no preset may be loaded now, '' when it may."""
        if self._load_busy():
            return "a preset is already being loaded"
        if self.running():
            return f"{self._sequence.word} is running"
        running = self._activity_running()
        return f"{running} running" if running else ""

    def _tick_load(self):
        if self._preset_load is None:
            return
        self._preset_load.tick(self.clock())
        if self._preset_load.finished and self._load_timer is not None:
            self._load_timer.stop()
            self.print(self._preset_load.summary, flag=PRINT.MESSAGE if self._preset_load.ok else PRINT.WARNING)
        self._show_preset()

    # -- dialogs (replaced by tests)
    def _ask_save(self, name):
        """(name, comment) to save under, or None."""
        dialog = QDialog(self.all_off_button.window())
        dialog.setWindowTitle("Save preset")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Name"))
        name_edit = QLineEdit(name)
        layout.addWidget(name_edit)
        layout.addWidget(QLabel("Comment (optional)"))
        comment_edit = QLineEdit()
        layout.addWidget(comment_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        return (name_edit.text(), comment_edit.text()) if dialog.exec() else None

    def _confirm_overwrite(self, name):
        answer = QMessageBox.question(self.all_off_button.window(), "Save preset", f"Replace the preset {name}?")
        return answer == QMessageBox.StandardButton.Yes

    def _confirm_load(self, preset, difference, busy):
        """The differences, with Apply; True to apply. ``busy``: why it cannot now."""
        dialog = QDialog(self.all_off_button.window())
        dialog.setWindowTitle(f"Load preset: {preset['name']}")
        dialog.resize(620, 420)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(f"{preset['name']}, saved {preset.get('saved', '')}" +
                                (f": {preset['comment']}" if preset.get("comment") else "")))
        table = QTableWidget(len(difference.changes), 3)
        table.setHorizontalHeaderLabels(["Output", "Now", "Preset"])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for row, change in enumerate(difference.changes):
            now = "—" if change.current is None else f"{change.current:g} {change.unit}"
            for column, text in enumerate((change.label, now, f"{change.target:g} {change.unit}")):
                table.setItem(row, column, QTableWidgetItem(text))
        layout.addWidget(table)
        for title, lines in (("Not in this preset (left as they are)", difference.extra),
                             ("Not found now", difference.missing),
                             ("Not applied", [f"{label}: {why}" for label, why in difference.ignored]),
                             ("Problems", difference.problems)):
            if lines:
                label = QLabel(f"<b>{html.escape(title)}:</b> {html.escape(', '.join(lines))}")
                label.setWordWrap(True)
                layout.addWidget(label)
        blocked = busy or bool(difference.problems) or not difference.changes
        note = busy or ("Nothing to change." if not difference.changes else "")
        if note:
            layout.addWidget(QLabel(f"Not loaded now: {note}." if busy else note))
        buttons = QDialogButtonBox()
        apply_button = buttons.addButton("Apply", QDialogButtonBox.ButtonRole.AcceptRole)
        apply_button.setEnabled(not blocked)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        return bool(dialog.exec())

    # ---------------------------------------------------------------- pressure interlock
    def _gauges(self):
        """(watched gauges, TPG366 interval in s, the TPG366 plugin): the settings as they are now."""
        tpg = next((d for d in self._devices() if getattr(d, "name", "") == _overview.PRESSURE_DEVICE), None)
        watched = _overview.limits(self.pressure_limit, self.funnel_limit)
        gauges = _overview.read_gauges(tpg, watched, self._interlock.fresh(tpg, self.clock()))
        interval = _overview.finite(getattr(getattr(tpg, "controller", None), "interval_s", None)) or 1.0
        return gauges, interval, tpg

    def _start_refusal(self, device):
        """Why the interlock does not let this supply start now ('' to go ahead); called by its setOn."""
        if not self.pressure_interlock or (device is not None and not _overview.supplies([device])):
            return ""  # The readers (TPG366, DMMR) always start: the pressure must be read.
        try:
            return self._interlock.refusal(self._gauges()[0])
        except Exception as exc:  # noqa: BLE001 - a fault of the interlock never blocks an ON
            self._interlock_fault(exc)
            return ""

    def _start_refused(self, device, reason):
        self._log(f"{device.name}: ON refused, {reason}.")
        device.print(f"ON refused: {reason}.", flag=PRINT.WARNING)

    def _start_allowed(self, device):
        """Log the readings a start went through on: the proof that the pressure was checked."""
        if self.pressure_interlock:
            text = f"{device.name} ON: {self._interlock.checked(self._gauges()[0])}."
        else:
            text = f"{device.name} ON: pressure interlock disabled."
        self._log(text)
        self.print(text)

    def _start_hold(self, device):
        """All ON: a supply waits for the TPG366's first reading (it was just turned ON), not to start unchecked."""
        if not self.pressure_interlock or not _overview.supplies([device]):
            return ""
        try:
            return "no pressure reading yet" if self._interlock.unread(self._gauges()[0]) else ""
        except Exception as exc:  # noqa: BLE001 - a fault of the interlock never blocks an ON
            self._interlock_fault(exc)
            return ""

    def _interlock_fault(self, exc):
        text = f"Pressure interlock error: {exc}"
        if text != self._interlock_error:
            self._interlock_error = text
            self._log(text)
            self.print(text, flag=PRINT.WARNING)

    def _tick_interlock(self):
        """The interlock, before and independently of the cards: an error there never stops it."""
        try:
            devices = self._devices()
            for device in _overview.supplies(devices):
                self._guard.install(device)
            if self._interlock.titles != self._titles():
                self._interlock.titles = self._titles()
            if not self.pressure_interlock:
                if self._interlock.tripped:
                    self._interlock.clear()
                self._show_interlock(("unknown", "Interlock off", "Disabled in Settings → Overview."))
                return
            gauges, interval, _ = self._gauges()
            change = self._interlock.update(self.clock(), gauges, interval)
            if change == "tripped":
                text = f"Pressure high ({self._interlock.cause}): supplies OFF."
                self._log(text)
                self.print(text, flag=PRINT.WARNING)
                self._interlock_tried = None
            elif change == "released":
                self._log("Pressure normal again. Nothing was turned ON.")
            if self._interlock.tripped:
                self._enforce_interlock(devices)
            self._show_interlock(self._interlock.state(gauges))
            self._interlock_error = ""
        except Exception as exc:  # noqa: BLE001 - said once, never raised into Qt's timer
            self._interlock_fault(exc)

    def _enforce_interlock(self, devices):
        """Press the OFF of every supply that is ON; again every INTERLOCK_RETRY_S while one stays ON."""
        on = [d for d in _overview.supplies(devices) if _overview.live(d)]
        if not on:
            return
        now = self.clock()
        if self.running():
            if not self._sequence.on:
                return  # All OFF (or the interlock's own OFF) is turning them OFF.
            self._sequence.cancel("pressure interlock")
        elif self._interlock_tried is not None and now - self._interlock_tried < self.INTERLOCK_RETRY_S:
            return
        self._interlock_tried = now
        if self._preset_load is not None:
            self._preset_load.cancel("pressure interlock")
        self._start(False, on, title="Interlock OFF", reason="Pressure interlock.")

    def _titles(self):
        return {card["pressure"]: card["title"] for card in self._board.layout if card.get("pressure") is not None}

    def _pressure_levels(self):
        """{TPG366 input: 'ok', 'fault' or 'unknown'} for the badges of the cards, from the interlock's last reading."""
        if not self.pressure_interlock:
            return {}
        try:
            gauges = self._gauges()[0]
        except Exception:  # noqa: BLE001 - a badge is never worth an error
            return {}
        return {g.number: "fault" if g.above() else "unknown" if g.state == "unknown" else "ok" for g in gauges}

    def _show_interlock(self, state):
        """The pill of the bar: a few words; the readings and limits in its tooltip."""
        dark = _dark(self.interlock_label)
        if (state, dark) == self._interlock_state:
            return
        previous = self._interlock_state[0] if self._interlock_state else None
        self._interlock_state = (state, dark)
        light, words, tip = state
        self.interlock_label.setText(("▲ " if light == "fault" else "● ") + words)
        self.interlock_label.setStyleSheet(_pill(_color(light, dark)))
        self.interlock_label.setToolTip(tip)
        if previous is not None and previous[0] != light:
            self._log(f"{words}.")

    # ---------------------------------------------------------------- All ON / All OFF
    def running(self):
        return self._sequence is not None and not self._sequence.finished

    def all_off(self):
        """No confirmation, always available; cancels a running All ON."""
        if self.running():
            if not self._sequence.on and not self._sequence.title:
                self._log("All OFF already running.")
                return
            self._sequence.cancel("All OFF pressed")
        if self._preset_load is not None:
            self._preset_load.cancel("All OFF pressed")
        self._start(False)

    def all_on(self):
        if self.running():
            self._log("A sequence is running: wait for it, or press All OFF.")
            return
        if self._load_busy():
            self._log("A preset is being loaded: wait for it.")
            return
        devices = _overview.managed(self._devices(), True)
        if not devices:
            self._log("All ON: no device to turn ON.")
            self._show_sequence()
            return
        refused = self._start_refusal(None)
        if refused:
            self._log(f"All ON refused: {refused}.")
            self.print(f"All ON refused: {refused}.", flag=PRINT.WARNING)
            return
        if not self._confirm_on(devices):
            self._log("All ON declined.")
            return
        self._start(True)

    def _confirm_on(self, devices):
        """Ask the operator; True to go ahead. Tests replace this method."""
        box = QMessageBox(QMessageBox.Icon.Question, "All ON",
                          f"Turn ON, one after the other: {', '.join(d.name for d in devices)}?\n\n"
                          "Each device starts exactly as with its own ON button: a supply applies the setpoints of "
                          "its plugin, the AMPR ramps to them. The ESI starts with its HV and heater deselected.",
                          parent=self.all_on_button.window())
        go = box.addButton("Turn all ON", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return box.clickedButton() is go

    def _start(self, on, devices=None, title="", reason=""):
        """All ON, All OFF, or the interlock's OFF of the supplies ``devices`` (no wait for the scans it stops)."""
        self._sequence = _overview.Sequence(
            on, self._devices() if devices is None else devices, self.clock(),
            stop_activity=lambda: self._stop_activity(reason or "All OFF pressed."),
            activity=None if title else self._activity_running, log=self._log, title=title,
            refusal=self._start_refusal, hold=self._start_hold)
        self.print(f"{self._sequence.word}: " + (", ".join(s.name for s in self._sequence.steps) or "no device") + ".")
        self._tick_sequence()
        if self.running():
            self._sequence_timer.start(self.SEQUENCE_MS)

    def _tick_sequence(self):
        sequence = self._sequence
        if sequence is None:
            return
        try:
            sequence.tick(self.clock())
        except Exception as exc:  # noqa: BLE001 - reported; no further press
            sequence.cancel(f"error: {exc}")
        if sequence.finished:
            if self._sequence_timer is not None:
                self._sequence_timer.stop()
            self.print(sequence.summary, flag=PRINT.MESSAGE if sequence.ok else PRINT.WARNING)
        self._show_sequence()

    def _show_sequence(self):
        sequence = self._sequence
        self.all_on_button.setEnabled(not self.running())
        if sequence is None:
            return
        tip = ""
        if sequence.finished:
            text, tip = sequence.short(), sequence.summary
            style = "" if sequence.ok else f"color: {_color('fault', _dark(self.sequence_label))};"
        elif sequence.phase == "activity":
            text, style = f"{sequence.word}: stopping scans…", ""
        else:
            pending = sequence.pending()
            waited = self.clock() - min(step.started for step in pending) if pending else 0.0
            text = (f"{sequence.word}: " + ", ".join(f"{step.name} {_overview.light(step.device)[1].lower()}" for step in pending)
                    + f"… {waited:.0f} s") if pending else f"{sequence.word}…"
            style = ""
        if self.sequence_label.text() != text:
            self.sequence_label.setText(text)
        if tip:
            self.sequence_label.setToolTip(tip)
        if self.sequence_label.styleSheet() != style:
            self.sequence_label.setStyleSheet(style)

    # ---------------------------------------------------------------- log
    def _log(self, text):
        line = f"{time.strftime('%H:%M:%S')} {text}"
        if getattr(self, "log_label", None) is not None:
            self.log_label.setText(line)
        try:
            folder = Path(self.pluginManager.Settings.dataPath) / "logs" / "overview"
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / "overview.log").open("a", encoding="utf-8") as log:
                log.write(f"{time.strftime('%Y-%m-%d')} {line}\n")
        except OSError:
            pass  # A log that cannot be written never stops anything.

    def close(self):
        self._guard.remove()  # Every device gets its own setOn back.
        if self._preset_load is not None:
            self._preset_load.cancel("Explorer closing")
        if self._load_timer is not None:
            self._load_timer.stop()
        if self._timer is not None:
            self._timer.stop()
        if self._sequence_timer is not None:
            self._sequence_timer.stop()
        if self.running():
            self._sequence.cancel("Explorer closing")
        return super().close()
