"""Overview in the complete ESIBD Explorer application (isolated HOME, offscreen, isolated process).

User request (2026-11-22): one page with the essential parameters and a general ON/OFF. The application starts as a
user would, with two stand-in device plugins named AMPR_A and TPG366 (Explorer's own example device, test mode:
fake readings): the cards, the device lights, All ON (confirmed) pressing each ON button in beam order, a card
showing the value read back, All OFF, the log, and closing. Pressure interlock (user, 2026-12-02): its settings in
Explorer's Settings, All ON waiting for the first pressure reading, each start logged with the readings checked, a
trip turning the supply OFF, its ON refused by its own button and All ON refused, then allowed again once the pressure
is back below the threshold.
"""
from __future__ import annotations

import html
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import traceback
import types

import pytest

import explorer_host
from support.qt import EXPLORER_QT_ENV, fatal_stack

ROOT = Path(__file__).resolve().parents[1]
STAND_INS = '''
from esibd.examples.custom_device.custom_device import CustomDevice
from esibd.plugins import Device


def providePlugins():
    return [AMPR, Gauges]


class AMPR(CustomDevice):
    name = "AMPR_A"

    def setOn(self, on=None):
        Device.setOn(self, on)  # Without the example's message box.
        if not self.isOn() and self.controller.initialized and not getattr(self, "closing_now", False):
            self.closing_now = True  # Explorer's closeCommunication calls setOn(False) again.
            try:
                self.closeCommunication()  # As the lab's plugins: OFF ends with the communication closed.
            finally:
                self.closing_now = False


class Gauges(AMPR):
    name = "TPG366"
'''


def test_overview_turns_the_devices_on_and_off_in_the_complete_explorer_application(tmp_path):
    python = os.environ.get("ESIBD_QT_PYTHON", sys.executable)
    version = explorer_host.interpreter_version(python)
    if not explorer_host.is_target(version):
        pytest.skip(f"the complete-application test needs ESIBD Explorer {explorer_host.TARGET_VERSION}; found {version}")
    env = dict(os.environ, **EXPLORER_QT_ENV, PYTHONUNBUFFERED="1", PYTHONFAULTHANDLER="1",
               HOME=str(tmp_path / "home"), XDG_CONFIG_HOME=str(tmp_path / "home" / ".config"))
    result = subprocess.run([python, str(Path(__file__)), str(tmp_path)], env=env, text=True, capture_output=True,
                            timeout=300)
    output = result.stdout[-6000:] + result.stderr[-6000:] + fatal_stack(result.stderr)
    assert (tmp_path / "report.json").is_file(), output  # A crash leaves no report.
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert result.returncode == 0 and report["code"] == 0, (report, output)
    assert "Traceback" not in result.stdout + result.stderr, output
    assert {"Overview", "AMPR_A", "TPG366"} <= set(report["plugins"])
    assert report["titles"] == ["Source", "Funnel 1", "Funnel 2", "Q1", "Q2", "Q3", "Q4", "Detector"]
    assert report["lights_before"] == {"TPG366": ["off", "OFF"], "AMPR_A": ["off", "OFF"]}
    assert report["entry_before"] == "—"
    assert report["confirmed"] == ["TPG366", "AMPR_A"]
    on = report["on"]
    assert on["ok"] and on["summary"] == "All ON finished. turned ON: TPG366, AMPR_A.", on
    assert on["buttons"] == {"TPG366": True, "AMPR_A": True} and on["lights"] == {"TPG366": ["on", "ON"], "AMPR_A": ["on", "ON"]}
    assert on["entry"] not in ("", "—")  # Read back by the device once ON.
    interlock = report["interlock"]
    assert interlock["settings"] == {"enabled": True, "threshold": 0.01, "funnel": 1.0, "minimum": 0.0}
    assert interlock["trip"]["tripped"] and interlock["trip"]["buttons"] == {"TPG366": True, "AMPR_A": False}, interlock
    assert "Q1 (P3) 2.0e-2 mbar > 1.0e-2 mbar" in interlock["trip"]["label"]
    assert interlock["trip"]["sequence"] == "Interlock OFF finished. turned OFF: AMPR_A."
    assert interlock["refused"] == {"AMPR_A": False, "lines": ["AMPR_A: ON refused by the pressure interlock: Q1 (P3) 2.0e-2 mbar > 1.0e-2 mbar."]}
    assert interlock["all_on"] == ["All ON refused: pressure interlock: Q1 (P3) 2.0e-2 mbar > 1.0e-2 mbar."], interlock
    assert interlock["released"]["on"] is True and interlock["released"]["label"].endswith("≤ 1.0e-2 mbar")
    preset = report["preset"]
    assert preset["file"] == "Probe.json" and preset["outputs"] == ["Entry_IF1"] and preset["value"] == 12.0, preset
    assert preset["combo"] == "Probe" and preset["label_changed"] == "Probe · modified (1)"
    assert preset["seen"] == {"changes": [["Funnel 1 Entry", 7.0, 12.0]], "busy": ""}
    assert preset["value_after"] == 12.0 and preset["ok"] and preset["loaded"].startswith("Preset loaded. applied: Funnel 1 Entry")
    assert preset["label_loaded"] == "Probe · as loaded"
    assert report["guards"] == {"installed": True, "removed": True}
    off = report["off"]
    assert off["ok"] and off["summary"] == "All OFF finished. turned OFF: AMPR_A, TPG366.", off
    assert off["buttons"] == {"TPG366": False, "AMPR_A": False} and off["lights"] == {"TPG366": ["off", "OFF"], "AMPR_A": ["off", "OFF"]}
    log = report["log"]
    assert [line.split(" ", 2)[2] for line in log if "pressed" in line] == [
        "All ON: TPG366 ON pressed.", "All ON: AMPR_A ON pressed.", "Interlock OFF: AMPR_A OFF pressed.",
        "All OFF: AMPR_A OFF pressed.", "All OFF: TPG366 OFF pressed."]
    assert any(line.endswith("AMPR_A: OFF → Connecting") or line.endswith("AMPR_A: OFF → ON") for line in log), log
    texts = [line.split(" ", 2)[2] for line in log]
    waited = texts.index("All ON: AMPR_A waits: no pressure reading from the TPG366 yet.")  # Its first sample.
    checked = [i for i, text in enumerate(texts) if text.startswith("AMPR_A ON: pressure checked")]
    assert [texts[i] for i in checked] == ["AMPR_A ON: pressure checked: Q1 (P3) 1.0e-5 mbar, Q2 (P4) 1.0e-5 mbar ≤ 1.0e-2 mbar."] * 2
    assert waited < checked[0] < texts.index("All ON: AMPR_A ON pressed."), texts  # All ON, then the start after release.
    assert report["close_s"] < 10 and "close_error" not in report


def main(work):
    """Run the application; write report.json in ``work``."""
    home = Path(os.environ["HOME"])
    home.mkdir(parents=True, exist_ok=True)
    sys.modules.setdefault("pyautogui", types.ModuleType("pyautogui"))
    from esibd import const
    const.qSet.setValue(f"{const.GENERAL}/{const.TESTMODE}", True)
    plugins = Path(const.defaultPluginPath)
    assert plugins.is_relative_to(home), plugins
    shutil.copytree(ROOT / "overview", plugins / "overview", ignore=shutil.ignore_patterns("__pycache__"))
    stand_ins = plugins / "stand_ins"
    stand_ins.mkdir(parents=True)
    (stand_ins / "stand_ins.py").write_text(STAND_INS, encoding="utf-8")
    import esibd.examples.custom_device as example
    shutil.copy(Path(example.__file__).parent / "cookie.png", stand_ins / "cookie.png")
    Path(const.defaultConfigPath).mkdir(parents=True, exist_ok=True)
    (Path(const.defaultConfigPath) / "plugins.ini").write_text(
        "[Overview]\nenabled = True\n[AMPR_A]\nenabled = True\n[TPG366]\nenabled = True\n", encoding="utf-8")

    from PyQt6.QtCore import QTimer

    from esibd.core import Application, EsibdExplorer, SplashScreen

    app = Application(sys.argv[:1])
    app.setStyle("Fusion")
    app.splashScreen = SplashScreen(app=app)
    window = EsibdExplorer(app=app)
    app.mainWindow = window
    window.resize(1400, 900)
    window.show()
    report = {"code": None}
    state = {"phase": "load", "deadline": time.monotonic() + 240}

    def finish(code):
        report["code"] = code
        started = time.monotonic()
        try:
            window.closeApplication(confirm=False)
        except Exception:  # noqa: BLE001 - reported
            report["close_error"] = traceback.format_exc()
        report["close_s"] = time.monotonic() - started
        if "guards" in report:  # The Overview gives every device its own setOn back.
            report["guards"]["removed"] = "setOn" not in state["devices"][1].__dict__
        (work / "report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        app.exit(code)

    def snapshot(plugin, devices):
        plugin.refresh()
        module = state["module"]
        return dict(buttons={d.name: bool(d.onAction.state) for d in devices},
                    lights={d.name: list(module.light(d)) for d in devices},
                    entry=plugin.cards.cards[1].rows[1][1].text(),
                    ok=plugin._sequence.ok, summary=plugin._sequence.summary)

    def tick():
        try:
            if time.monotonic() > state["deadline"]:
                report["timeout"] = state["phase"]
                return finish(2)
            manager = getattr(window, "pluginManager", None)
            if state["phase"] == "load":
                if (manager is None or manager.loading or getattr(manager, "finalizing", True)
                        or not getattr(manager, "pluginNames", ())):
                    return
                report["plugins"] = [p.name for p in manager.plugins]
                plugin = getattr(manager, "Overview", None)
                if plugin is None:
                    return finish(3)
                module = types.SimpleNamespace(**type(plugin).__init__.__globals__)._overview  # Not in sys.modules.
                ampr, gauges = manager.AMPR_A, manager.TPG366
                ampr.getChannels()[0].name = "Entry_IF1"  # The lab's name for the funnel entry.
                state.update(plugin=plugin, module=module, devices=[gauges, ampr], gauges=1e-5, log_start=0)
                state["log"] = lambda: (Path(manager.Settings.dataPath) / "logs" / "overview" / "overview.log")

                def read():  # As the TPG366: no reading while OFF, the first sample 2 s after it is ON.
                    limit = float(plugin.pressure_limit)
                    if not getattr(gauges.controller, "initialized", False):
                        state["read_at"] = None
                    elif state.get("read_at") is None:
                        state["read_at"] = time.monotonic() + 2.0
                    if state.get("read_at") is None or time.monotonic() < state["read_at"]:
                        return [module.Gauge(3, limit), module.Gauge(4, 1e-2)], 1.0, gauges
                    return [module.Gauge(3, limit, "ok", state["gauges"]), module.Gauge(4, 1e-2, "ok", 1e-5)], 1.0, gauges  # P3 = Q1.
                plugin._gauges = read
                settings = manager.Settings.settings
                report["interlock"] = {"settings": {
                    "enabled": bool(plugin.pressure_interlock), "threshold": float(plugin.pressure_limit),
                    "funnel": float(plugin.funnel_limit),
                    "minimum": float(settings["Overview/Pressure threshold (mbar)"].min)}}
                plugin.refresh()
                report["titles"] = [card.base_title for card in plugin.cards.cards]
                report["lights_before"] = {d.name: list(module.light(d)) for d in (gauges, ampr)}
                report["entry_before"] = plugin.cards.cards[1].rows[1][1].text()

                def confirm(devices):
                    report["confirmed"] = [d.name for d in devices]
                    return True
                plugin._confirm_on = confirm
                plugin.all_on_button.click()
                state["phase"] = "on"
            elif state["phase"] == "preset":
                plugin, ampr = state["plugin"], state["devices"][1]
                if plugin._load_busy():
                    return
                plugin.refresh()
                report["preset"].update(value_after=ampr.getChannels()[0].value, loaded=plugin._preset_load.summary,
                                        ok=plugin._preset_load.ok, label_loaded=plugin.preset_label.text())
                plugin.all_off_button.click()
                state["phase"] = "off"
            elif state["phase"] in ("trip", "refuse", "release", "recover"):
                plugin, module = state["plugin"], state["module"]
                gauges, ampr = state["devices"]
                if state["phase"] == "trip":
                    if not plugin._interlock.tripped or plugin.running() or ampr.onAction.state:
                        return
                    report["interlock"]["trip"] = {
                        "tripped": plugin._interlock.tripped, "buttons": {d.name: bool(d.onAction.state) for d in state["devices"]},
                        "label": html.unescape(plugin.interlock_label.text()), "sequence": plugin._sequence.summary}
                    window.grab().save(str(work / "explorer_interlock.png"))
                    ampr.onAction.trigger()  # The operator's click on its ON button.
                    state["phase"] = "refuse"
                    return
                if state["phase"] == "refuse":
                    lines = [line.split(" ", 2)[2] for line in state["log"]().read_text(encoding="utf-8").splitlines()]
                    report["interlock"]["refused"] = {"AMPR_A": bool(ampr.onAction.state),
                                                      "lines": [x for x in lines if x.startswith("AMPR_A: ON refused")]}
                    plugin.all_on()
                    lines = [line.split(" ", 2)[2] for line in state["log"]().read_text(encoding="utf-8").splitlines()]
                    report["interlock"]["all_on"] = [x for x in lines if x.startswith("All ON refused")]
                    state["gauges"], state["phase"] = 1e-5, "release"
                    return
                if state["phase"] == "release":
                    if plugin._interlock.tripped:
                        return
                    plugin.refresh()
                    ampr.onAction.trigger()
                    state["phase"] = "recover"
                    return
                if ampr.controller is not None and not ampr.controller.initialized:
                    return
                plugin.refresh()
                report["interlock"]["released"] = {"on": bool(ampr.onAction.state), "label": html.unescape(plugin.interlock_label.text())}
                channel = ampr.getChannels()[0]  # The lab's Entry_IF1, with the address an AMPR channel has.
                channel.module_address, channel.channel_number = (lambda: 1), (lambda: 2)
                plugin.refresh()
                plugin._ask_save = lambda name: ("Probe", "saved by the probe")
                channel.value = 12.0
                plugin.save_preset()
                preset_file = Path(manager.Settings.configPath) / "Overview" / "Probe.json"
                preset = json.loads(preset_file.read_text(encoding="utf-8"))
                report["preset"] = {"file": preset_file.name, "outputs": [o["name"] for o in preset["outputs"]],
                                    "value": preset["outputs"][0]["value"], "combo": plugin.preset_combo.currentText(),
                                    "label_saved": None}
                channel.value = 7.0
                plugin.refresh()
                report["preset"]["label_changed"] = plugin.preset_label.text()
                seen = {}

                def confirm_load(preset, difference, busy):
                    seen.update(changes=[(c.label, c.current, c.target) for c in difference.changes], busy=busy)
                    return True
                plugin._confirm_load = confirm_load
                plugin.load_preset()
                report["preset"]["seen"] = seen
                state["phase"] = "preset"
                return
            elif state["phase"] in ("on", "off"):
                plugin = state["plugin"]
                if plugin.running():
                    return
                devices = state["devices"]
                if state["phase"] == "on":
                    if plugin.cards.cards[1].rows[1][1].text() == "—" and time.monotonic() < state["deadline"] - 200:
                        plugin.refresh()
                        return  # The first fake readings.
                    report["on"] = snapshot(plugin, devices)
                    plugin.raiseDock(True)
                    app.processEvents()
                    window.grab().save(str(work / "explorer_on.png"))
                    state["gauges"], state["phase"] = 2e-2, "trip"  # Above the threshold from now on.
                    return
                report["off"] = snapshot(plugin, devices)
                report["guards"] = {"installed": "setOn" in state["devices"][1].__dict__}
                log = Path(manager.Settings.dataPath) / "logs" / "overview" / "overview.log"
                report["log"] = log.read_text(encoding="utf-8").splitlines()
                window.grab().save(str(work / "explorer_off.png"))
                state["phase"] = "done"
                QTimer.singleShot(300, lambda: finish(0))
        except Exception:  # noqa: BLE001 - reported
            report["exception"] = traceback.format_exc()
            finish(1)

    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(200)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
