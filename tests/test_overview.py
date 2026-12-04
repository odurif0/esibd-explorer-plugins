"""Overview (logic without Qt): device order and lights, All ON / All OFF, channels followed by address, cards.

User request (2026-11-22): one page with the essential parameters, one card per chamber, and a general ON/OFF. v1
reads only; All ON / All OFF press each device's own ON button, one after the other. The fakes behave like the
device plugins as the Overview sees them: an ON button (onAction), a controller with its flags and state text.
"""
from __future__ import annotations

import importlib
import importlib.util
from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _module(name):
    """A module of the Overview runtime, loaded as the plugin does (a private package)."""
    root = ROOT / "overview" / "_runtime"
    package = "_test_overview_runtime"
    if package not in sys.modules:
        spec = importlib.util.spec_from_file_location(package, root / "__init__.py", submodule_search_locations=[str(root)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[package] = module
        spec.loader.exec_module(module)
    return importlib.import_module(f"{package}.{name}")


ov = _module("_overview")
presets = _module("_presets")
alarms = _module("_alarms")


class Clock:
    now = 0.0


class Action:
    """Explorer's StateAction as a click sees it: trigger() toggles the state, then calls setOn(None)."""

    def __init__(self, device):
        self.device, self.state, self.enabled = device, False, True

    def trigger(self):
        if self.enabled:
            self.state = not self.state
            self.device.setOn(None)


class Controller:
    def __init__(self):
        self.initialized = self.initializing = self.transitioning = self.ramping = False
        self.main_state = "Disconnected"


class Device:
    """A device plugin: ON connects after ``start_s``, OFF ends after ``stop_s``; ``fail`` is the state of a failed ON."""

    useOnOffLogic = True

    def __init__(self, name, clock, presses, start_s=2.0, stop_s=1.0, fail="", ignore_off=0):
        self.name, self.clock, self.presses = name, clock, presses
        self.controller, self.onAction = Controller(), Action(self)
        self.start_s, self.stop_s, self.fail, self.ignore_off = start_s, stop_s, fail, ignore_off
        self.until = None
        self.recording = False
        self.channels = []

    def setOn(self, on=None):
        target = self.onAction.state if on is None else on
        self.presses.append((self.name, target, self.clock.now))
        if not target and self.ignore_off:  # DMMR during a transition: ignored, button restored.
            self.ignore_off -= 1
            self.onAction.state = True
            return
        if target:
            self.controller.initializing, self.controller.main_state = True, "Connecting"
        else:
            self.controller.transitioning = True
        self.until = (target, self.clock.now + (self.start_s if target else self.stop_s))

    def advance(self):
        if self.until is None or self.clock.now < self.until[1]:
            return
        target, self.until = self.until[0], None
        controller = self.controller
        controller.initializing = controller.transitioning = False
        if target and self.fail:
            controller.main_state = self.fail
        elif target:
            controller.initialized, controller.main_state = True, "ST_ON"
        else:
            controller.initialized, controller.main_state, self.recording = False, "Disconnected", False

    def toggleRecording(self, on=None, manual=True):
        self.recording = bool(on) and self.controller.initialized

    def getChannels(self):
        return self.channels


def lab(clock, presses, **special):
    names = ("ESI", "AMX_HD", "PSU_A", "PSU_B", "AMPR_A", "DMMR", "TPG366")
    return [Device(name, clock, presses, **special.get(name, {})) for name in names]


def run(sequence, devices, clock, limit_s=900.0, dt=0.25):
    while not sequence.finished and clock.now < limit_s:
        clock.now += dt
        for device in devices:
            device.advance()
        sequence.tick(clock.now)
    return sequence


# ---------------------------------------------------------------------------------------------------- devices
def test_devices_are_turned_on_in_beam_order_and_off_the_other_way():
    clock, presses = Clock(), []
    devices = lab(clock, presses)
    other = Device("Temperature", clock, presses)  # An Explorer device the Overview does not manage.
    no_button = Device("PSU_C", clock, presses)
    no_button.useOnOffLogic = False
    order_on = [d.name for d in ov.managed([*devices, other, no_button], True)]
    assert order_on == ["TPG366", "DMMR", "AMPR_A", "PSU_A", "PSU_B", "AMX_HD", "ESI"]
    assert [d.name for d in ov.managed(devices, False)] == ["ESI", "AMX_HD", "PSU_A", "PSU_B", "AMPR_A", "DMMR", "TPG366"]
    assert [ov.kind(n) for n in ("AMX_HD", "AMX_A", "PSU_E", "AMPR_B", "ESI", "TPG366", "DMMR", "MScan", "ESIX")] == [
        "amx", "amx", "psu", "ampr", "esi", "tpg366", "dmmr", None, None]


def test_lights_show_what_the_plugin_reports():
    clock, presses = Clock(), []
    device = Device("AMPR_A", clock, presses)
    assert ov.light(device) == ("off", "OFF")
    device.onAction.trigger()
    assert ov.light(device) == ("busy", "Starting")
    clock.now = 5
    device.advance()
    assert ov.light(device) == ("on", "ON")
    device.controller.ramping = True
    assert ov.light(device) == ("busy", "Ramping")
    device.controller.ramping = False
    for state in ("Communication lost", "Shutdown unconfirmed", "State error", "Connection pending", "ST_ERR_ILOCK"):
        device.controller.main_state = state
        assert ov.light(device) == ("fault", state)
    esi = Device("ESI", clock, presses)
    esi.controller.main_state = ov.ESI_STOPPING
    assert ov.light(esi) == ("busy", "Stopping: checking HV") and not ov.reached(esi, False)
    esi.controller._discharge_outputs_off = True  # Outputs verified OFF: the discharge check goes on.
    assert ov.light(esi) == ("busy", "OFF: HV discharging") and ov.reached(esi, False)


# ---------------------------------------------------------------------------------------------------- All ON
def test_all_on_presses_each_button_in_beam_order_once_the_previous_device_is_on():
    clock, presses, lines = Clock(), [], []
    devices = lab(clock, presses)
    devices[4].controller.initialized = True  # AMPR_A connected but OFF: pressed like the others.
    sequence = run(ov.Sequence(True, devices, clock.now, log=lines.append), devices, clock)
    assert sequence.ok and [p[:2] for p in presses] == [(n, True) for n in
                                                        ("TPG366", "DMMR", "AMPR_A", "PSU_A", "PSU_B", "AMX_HD", "ESI")]
    times = [p[2] for p in presses]
    assert all(later - earlier >= 2.0 for earlier, later in zip(times, times[1:]))  # Each waited for the previous.
    assert all(d.recording for d in devices)  # Recording started once ON (refused by a plugin until then).
    assert sequence.summary.startswith("All ON finished. turned ON: TPG366, DMMR, AMPR_A")
    assert lines[-1] == sequence.summary and sequence.short() == "All ON done"


def test_all_on_stops_at_the_first_failure_and_presses_nothing_after_it():
    clock, presses = Clock(), []
    devices = lab(clock, presses, PSU_A={"fail": "Connection pending"})
    sequence = run(ov.Sequence(True, devices, clock.now), devices, clock)
    assert not sequence.ok
    assert [p[0] for p in presses] == ["TPG366", "DMMR", "AMPR_A", "PSU_A"]
    states = {s.name: (s.state, s.note) for s in sequence.steps}
    assert states["PSU_A"] == ("failed", "Connection pending")
    assert {states[n][0] for n in ("PSU_B", "AMX_HD", "ESI")} == {"not started"}
    assert "Failed: PSU_A: Connection pending." in sequence.summary  # The log; the page says it in a few words:
    assert sequence.short() == "All ON: PSU_A failed, 3 not started"


def test_all_on_goes_on_past_an_ampr_that_does_not_start():
    clock, presses, lines = Clock(), [], []
    devices = [*lab(clock, presses), Device("AMPR_B", clock, presses)]
    ampr_b = devices[-1]
    ampr_b.setOn = lambda on=None: setattr(ampr_b.onAction, "state", False)  # 2026-12-04: COM14 did not open.
    sequence = run(ov.Sequence(True, devices, clock.now, log=lines.append), devices, clock)
    assert not sequence.ok
    assert [p[0] for p in presses] == ["TPG366", "DMMR", "AMPR_A", "PSU_A", "PSU_B", "AMX_HD", "ESI"]
    states = {s.name: s.state for s in sequence.steps}
    assert states["AMPR_B"] == "failed" and {states[n] for n in ("PSU_A", "PSU_B", "AMX_HD", "ESI")} == {"done"}
    assert "All ON: AMPR_B failed: its ON button went back OFF. The next devices start." in lines
    assert sequence.summary.startswith("All ON finished. turned ON: TPG366, DMMR, AMPR_A, PSU_A")
    assert "failed: AMPR_B" in sequence.summary and sequence.short() == "All ON: AMPR_B failed"


def test_all_on_waits_for_the_first_pressure_reading_before_a_supply():
    clock, presses, lines = Clock(), [], []
    devices = lab(clock, presses)
    tpg = devices[6]
    tpg_read = [1e9]

    def hold(device):  # The plugin's: a supply waits; the readers never do.
        return "no pressure reading from the TPG366 yet" if ov.supplies([device]) and clock.now < tpg_read[0] else ""

    sequence = ov.Sequence(True, devices, clock.now, log=lines.append, hold=hold)
    while not presses or presses[-1][0] != "DMMR" or not devices[5].controller.initialized:
        clock.now += 0.25
        for device in devices:
            device.advance()
        sequence.tick(clock.now)
    tpg_read[0] = clock.now + 5.0  # The TPG366 is ON; its first sample comes 5 s later.
    run(sequence, devices, clock)
    assert sequence.ok and tpg.controller.initialized
    ampr = next(p for p in presses if p[0] == "AMPR_A")
    assert ampr[2] >= tpg_read[0]
    assert "All ON: AMPR_A waits: no pressure reading from the TPG366 yet." in lines


def test_all_on_stops_when_the_pressure_is_never_read_even_at_an_ampr():
    clock, presses = Clock(), []
    devices = lab(clock, presses)
    sequence = run(ov.Sequence(True, devices, clock.now,
                               hold=lambda d: "no pressure reading from the TPG366 yet" if ov.supplies([d]) else ""),
                   devices, clock)
    assert [p[0] for p in presses] == ["TPG366", "DMMR"]
    states = {s.name: (s.state, s.note) for s in sequence.steps}
    assert states["AMPR_A"] == ("failed", "no pressure reading from the TPG366 yet after 20 s")
    assert {states[n][0] for n in ("PSU_A", "PSU_B", "AMX_HD", "ESI")} == {"not started"}


def test_all_on_skips_a_device_already_on_and_waits_for_a_busy_one():
    clock, presses = Clock(), []
    devices = lab(clock, presses)
    tpg, dmmr = devices[6], devices[5]
    tpg.onAction.state, tpg.controller.initialized = True, True
    dmmr.controller.transitioning = True  # Busy: pressing now would be ignored.
    sequence = ov.Sequence(True, devices, clock.now)
    for _ in range(8):
        clock.now += 0.25
        sequence.tick(clock.now)
    assert presses == [] and [step.name for step in sequence.pending()] == ["DMMR"]
    dmmr.controller.transitioning = False
    run(sequence, devices, clock)
    assert sequence.ok and presses[0][0] == "DMMR"
    assert sequence.steps[0].state == "skipped" and sequence.steps[0].note == "already ON"


def test_a_device_that_never_connects_fails_after_the_timeout():
    clock, presses = Clock(), []
    devices = [Device("PSU_A", clock, presses, start_s=1e9), Device("AMX_A", clock, presses)]
    sequence = run(ov.Sequence(True, devices, clock.now), devices, clock)
    assert sequence.steps[0].state == "failed" and sequence.steps[0].note.startswith("not ON after 180 s (Starting)")
    assert 180 <= clock.now < 182 and [p[0] for p in presses] == ["PSU_A"]


def test_an_on_button_that_goes_back_off_is_a_failure():
    clock, presses = Clock(), []
    device = Device("PSU_A", clock, presses)
    device.setOn = lambda on=None: setattr(device.onAction, "state", False)  # The plugin refuses the ON.
    sequence = run(ov.Sequence(True, [device], clock.now), [device], clock)
    assert sequence.steps[0].state == "failed" and sequence.steps[0].note == "its ON button went back OFF"


# ---------------------------------------------------------------------------------------------------- All OFF
def _all_on(devices):
    for device in devices:
        device.onAction.state = True
        device.controller.initialized, device.controller.main_state = True, "ST_ON"


def test_all_off_stops_scans_first_then_esi_rf_dc_and_the_readers_last():
    clock, presses, calls = Clock(), [], []
    devices = lab(clock, presses)
    _all_on(devices)
    running = {"MScan map": 3.0}

    def stop():
        calls.append(("stop", clock.now))

    def activity():
        return ", ".join(name for name, until in running.items() if clock.now < until)
    sequence = run(ov.Sequence(False, devices, clock.now, stop_activity=stop, activity=activity), devices, clock)
    assert sequence.ok and calls == [("stop", 0.25)]
    assert [p[:2] for p in presses] == [(n, False) for n in ("ESI", "AMX_HD", "PSU_A", "PSU_B", "AMPR_A", "DMMR", "TPG366")]
    supplies, readers = {p[2] for p in presses[:5]}, {p[2] for p in presses[5:]}
    assert len(supplies) == 1 and min(supplies) >= 3.0  # All at once (user, 2026-11-22), once the map had stopped.
    assert len(readers) == 1 and min(readers) >= min(supplies) + 1.0  # The readers once the supplies are OFF.
    assert all(not d.onAction.state for d in devices)


def test_all_off_goes_on_after_a_failure_and_presses_again_an_ignored_off():
    clock, presses = Clock(), []
    devices = lab(clock, presses, DMMR={"ignore_off": 1})
    _all_on(devices)
    ampr = devices[4]
    original = ampr.advance

    def unconfirmed():
        original()
        if not ampr.onAction.state and ampr.until is None:
            ampr.controller.main_state = "Shutdown unconfirmed"
    ampr.advance = unconfirmed
    sequence = run(ov.Sequence(False, devices, clock.now), devices, clock)
    states = {s.name: (s.state, s.note) for s in sequence.steps}
    assert states["AMPR_A"] == ("failed", "Shutdown unconfirmed")
    assert states["DMMR"][0] == states["TPG366"][0] == "done"
    assert [p[1] for p in presses if p[0] == "DMMR"] == [False, False]  # Ignored once (transition), pressed again.
    assert not sequence.ok and "Failed: AMPR_A: Shutdown unconfirmed." in sequence.summary


def test_a_hung_device_never_holds_the_others_at_all_off():
    clock, presses = Clock(), []
    devices = lab(clock, presses, ESI={"stop_s": 1e9})  # Stays in its OFF transition.
    _all_on(devices)
    sequence = run(ov.Sequence(False, devices, clock.now), devices, clock)
    states = {s.name: s.state for s in sequence.steps}
    assert states == {"ESI": "failed", "AMX_HD": "done", "PSU_A": "done", "PSU_B": "done", "AMPR_A": "done",
                      "DMMR": "done", "TPG366": "done"}
    off = {d.name: d for d in devices}
    pressed = {p[0]: p[2] for p in presses}
    assert len({pressed[n] for n in ("ESI", "AMX_HD", "PSU_A", "PSU_B", "AMPR_A")}) == 1 and pressed["ESI"] < 1
    assert pressed["DMMR"] > 180  # The readers watched until the ESI was given up.
    assert not any(off[n].onAction.state or off[n].controller.initialized for n in ("AMX_HD", "PSU_A", "AMPR_A"))
    assert sequence.steps[0].note.startswith("not OFF after 180 s")


def test_all_off_moves_on_while_the_esi_discharge_check_goes_on():
    clock, presses = Clock(), []
    esi, amx = Device("ESI", clock, presses), Device("AMX_HD", clock, presses)
    _all_on([esi, amx])

    def esi_off(on=None):
        presses.append(("ESI", esi.onAction.state, clock.now))
        esi.controller.main_state = ov.ESI_STOPPING
        esi.controller._discharge_outputs_off = True  # Outputs verified OFF; ~40 s of discharge check follow.
    esi.setOn = esi_off
    sequence = run(ov.Sequence(False, [esi, amx], clock.now), [esi, amx], clock)
    assert sequence.ok and [p[0] for p in presses] == ["ESI", "AMX_HD"] and presses[1][2] < 2
    assert ov.light(esi) == ("busy", "OFF: HV discharging")


def test_scans_still_running_after_5_s_do_not_hold_all_off():
    clock, presses, lines = Clock(), [], []
    devices = [Device("AMPR_A", clock, presses)]
    _all_on(devices)
    sequence = run(ov.Sequence(False, devices, clock.now, stop_activity=lambda: None, activity=lambda: "MScan scan",
                               log=lines.append), devices, clock)
    assert sequence.ok and 5 <= presses[0][2] < 6
    assert "All OFF: MScan scan still running after 5 s; the devices go OFF anyway." in lines


def test_all_off_cancels_a_running_all_on():
    clock, presses = Clock(), []
    devices = lab(clock, presses)
    sequence = ov.Sequence(True, devices, clock.now)
    for _ in range(12):  # TPG366 ON, DMMR being turned ON.
        clock.now += 0.25
        for device in devices:
            device.advance()
        sequence.tick(clock.now)
    sequence.cancel("All OFF pressed")
    assert sequence.finished and not sequence.ok
    assert {s.name: s.state for s in sequence.steps}["AMPR_A"] == "cancelled"
    assert "All ON cancelled (All OFF pressed)" in sequence.summary
    off = run(ov.Sequence(False, devices, clock.now), devices, clock)
    assert off.ok and not any(d.onAction.state for d in devices)


# ---------------------------------------------------------------------------------------------------- channels and cards
class Channel:
    def __init__(self, device, name, value=0.0, monitor=None, unit="V", module=None, number=None, **extra):
        self.device, self.name, self.value, self.monitor, self.unit = device, name, value, monitor, unit
        self.useMonitors = monitor is not None
        self.real = True
        if module is not None:
            self.module_address = lambda: module
        if number is not None:
            self.channel_number = lambda: number
        for key, item in extra.items():
            setattr(self, key, item)
        device.channels.append(self)

    def getDevice(self):
        return self.device


def connected_device(name, clock=None, **attributes):
    device = Device(name, clock or Clock(), [])
    _all_on([device])
    for key, value in attributes.items():
        setattr(device, key, value)
    return device


def test_a_renamed_channel_is_followed_by_its_output_and_never_replaced_by_its_former_name():
    ampr = connected_device("AMPR_A")
    q1 = Channel(ampr, "Q1_DC", 36.0, 36.0, module=3, number=1)
    resolver = ov.Resolver()
    resolver.index(ampr.channels)
    assert resolver.find("Q1_DC") is q1 and resolver.bindings == {"Q1_DC": "AMPR_A M3 CH1"} and resolver.changed
    q1.name = "Q1 DC (rod)"
    other = Channel(ampr, "Q1_DC", 5.0, 5.0, module=4, number=2)  # Another output given the former name.
    resolver.index(ampr.channels)
    assert resolver.find("Q1_DC") is q1
    assert ov.address(other) == "AMPR_A M4 CH2"
    tpg = connected_device("TPG366")
    gauge = Channel(tpg, "P4", 2.8e-3, unit="mbar", input=4)
    esi = connected_device("ESI")
    current = Channel(esi, "ESI_HV1_I", 3.2e-8, unit="A", module=1, function="HV current")
    assert (ov.address(gauge), ov.address(current)) == ("TPG366 input 4", "ESI M1 HV current")


def lab_board():
    clock = Clock()
    ampr = connected_device("AMPR_A", clock)
    names = {"Inlet_Capillary": 110.0, "Entry_IF1": 130.0, "Middle_IF1": 110.0, "Exit_IF1": 80.0, "Entry_IF2": 79.0,
             "Middle_IF2": 70.0, "Exit_IF2": 40.0, "Ap_IF_Q1": 40.0, "Q1_DC": 36.0, "Ap_Q1_Q2": 34.0,
             "Stub_Entry_Q2": 20.0, "Stub_Exit_Q2": -5.0, "Q2_DC_1": 70.02, "Q2_DC_2": -11.22, "Ap_Q2_Q3": 0.0,
             "Q3_DC": -8.0, "Ap_Q3_Q4": -10.0, "Stub_Entry_Q4": -12.0, "Q4_DC_1": 10.0, "Q4_DC_2": -30.0,
             "Stub_Exit_Q4": -40.0}
    for index, (name, value) in enumerate(names.items()):
        Channel(ampr, name, value, value, module=index // 4, number=index % 4 + 1)
    ampr.channels[2].value = 112.0  # Middle_IF1: setpoint not reached yet.
    psu = connected_device("PSU_A", clock)
    for number in (0, 1):
        Channel(psu, f"PSU_A_CH{number}", 194.73, 194.7, number=number, output_state="ON")
    psu_b = connected_device("PSU_B", clock)  # Q4's RF (AMX_HD CH0-CH1).
    for number in (0, 1):
        Channel(psu_b, f"PSU_B_CH{number}", 120.0, 119.95, number=number, output_state="ON")
    amx = connected_device("AMX_HD", clock, psu_ch23="PSU_A", psu_ch01="PSU_B", frequency_khz=500.0)
    dmmr = connected_device("DMMR", clock)
    Channel(dmmr, "DMMR_M03", 0.0, 4.12e-10, unit="A", module=3)
    tpg = connected_device("TPG366", clock)
    for number, value in enumerate((1.2, 3.4e-2, 1.1e-1, 2.8e-3, float("nan"), float("nan")), start=1):
        Channel(tpg, f"P{number}", value, unit="mbar", input=number, status="OK")
    esi = connected_device("ESI", clock)
    esi.controller.adc_readback = {1: {"state": "ok", "value": 998.4, "requested": "POS"}}
    heat = Channel(esi, "ESI_HEAT", 40.0, unit="°C", module=0, function="Temperature", enabled=False)
    hv = Channel(esi, "ESI_HV1", 1000.0, unit="V", module=1, function="HV voltage", enabled=True)
    spray = Channel(esi, "ESI_HV1_I", 3.23e-8, unit="A", module=1, function="HV current")
    for channel in (heat, hv, spray):
        channel.is_heat_channel = (lambda c=channel: c.module_address() == 0)
    spray.is_current_channel = lambda: True
    heat.is_current_channel = hv.is_current_channel = lambda: False
    devices = [ampr, psu, psu_b, amx, dmmr, tpg, esi]
    board = ov.Board()
    board.update(devices, [c for d in devices for c in d.channels])
    return board, {d.name: d for d in devices}


def texts(board, owner=None):
    return {view.title: (view.pressure, view.owner, [(r.label, r.text, r.small) for r in view.rows])
            for view in board.cards(owner)}


def test_the_cards_show_the_lab_beamline_as_the_devices_read_it():
    board, _ = lab_board()
    cards = texts(board)
    assert list(cards) == ["Source", "Funnel 1", "Funnel 2", "Q1", "Q2", "Q3", "Q4", "Detector"]  # IF1 → … → Q4
    assert cards["Source"] == ("", "", [("Spray", "32.3 nA", "window 30–60 nA"), ("HV1", "998.4 V", "ON · set 1000 V"),
                                        ("Heater", "40 °C", "set · deselected")])
    assert cards["Funnel 1"] == ("1.2e+0 mbar", "", [("Inlet", "110.0 V", ""), ("Entry", "130.0 V", ""),
                                                     ("Middle", "110.0 V", "set 112.0"), ("Exit", "80.0 V", "")])
    assert cards["Q2"] == ("2.8e-3 mbar", "", [("RF", "194.7 V", ""), ("f", "500.0 kHz", ""), ("x / U", "x 29.4  U 40.6", ""),
                                               ("Aperture", "34.0 V", ""), ("Stubs", "20 / -5 V", "")])
    # Q3 built like Q1, Q4 like Q2 (user, 2026-11-22); P5 and P6 read NaN here.
    assert cards["Q3"] == ("—", "", [("Aperture", "0.0 V", ""), ("DC", "-8.0 V", "")])
    assert cards["Q4"] == ("—", "", [("RF", "120.0 V", ""), ("f", "500.0 kHz", ""), ("x / U", "x -10.0  U 20.0", ""),
                                     ("Aperture", "-10.0 V", ""), ("Stubs", "-12 / -40 V", "")])
    assert board.cards()[6].rows[0].tooltip.startswith("AMX_HD CH0-CH1 → PSU_B: CH0 120.0 V")
    assert cards["Detector"] == ("", "", [("M03", "412 pA", "")])
    assert board.cards()[-1].rows[0].trend == pytest.approx(4.12e-10)
    assert texts(board, ("Q2", "MScan map"))["Q2"][1] == "MScan map"
    assert texts(board, ("Q4", "MScan map"))["Q2"][1] == "" and texts(board, ("Q4", "MScan map"))["Q4"][1] == "MScan map"


def test_a_card_never_shows_a_value_its_device_cannot_vouch_for():
    board, devices = lab_board()
    ampr = devices["AMPR_A"]
    ampr.onAction.state, ampr.controller.initialized, ampr.controller.main_state = False, False, "Disconnected"
    devices["PSU_A"].channels[0].output_state = "OFF"
    devices["AMX_HD"].onAction.state = False
    devices["DMMR"].channels[0].monitor = float("nan")
    spray = devices["ESI"].channels[2]
    spray.value = 12e-9
    cards = texts(board)
    assert cards["Funnel 1"][2][1] == ("Entry", "—", "set 130.0 · AMPR_A OFF")
    assert cards["Q2"][2][0] == ("RF", "—", "output OFF")
    assert cards["Q2"][2][1] == ("f", "—", "set 500.0 · AMX_HD OFF")
    assert cards["Q2"][2][2] == ("x / U", "—", "AMPR_A OFF")
    assert cards["Detector"][2][0] == ("M03", "—", "")
    assert cards["Source"][2][0] == ("Spray", "12.0 nA", "window 30–60 nA · below")
    assert board.cards()[0].rows[0].warn
    devices["TPG366"].controller.initialized = False
    assert texts(board)["Q1"][0] == "—"


def test_a_missing_plugin_or_channel_is_said_not_guessed():
    board, devices = lab_board()
    board.update([d for d in devices.values() if d.name not in ("AMX_HD", "TPG366")],
                 [c for d in devices.values() for c in d.channels if c.name != "Q1_DC"])
    q1 = board.cards()[3]
    assert q1.pressure == "" and q1.pressure_tip == "P3: TPG366 not loaded"
    assert (q1.rows[1].text, q1.rows[1].tooltip) == ("—", "Q1_DC: not found (plugin not loaded, or no such channel)")
    assert board.cards()[4].rows[0].tooltip.startswith("AMX_HD: not found")


def test_formats():
    assert [ov.current(v) for v in (3.23e-8, 4.12e-10, -1.5e-12, 1e-3, 0.0, None)] == [
        "32.3 nA", "412 pA", "-1.50 pA", "1.00 mA", "0 A", "—"]
    assert [ov.pressure(v) for v in (1.2, 3.4e-2, 9.96e-4, 1e-3, None)] == [
        "1.2e+0 mbar", "3.4e-2 mbar", "1.0e-3 mbar", "1.0e-3 mbar", "—"]
    assert (ov.volts(-5.0), ov.kilohertz(549.5), ov.celsius(40.2)) == ("-5.0 V", "549.5 kHz", "40 °C")


def test_a_layout_of_overview_json_is_checked():
    assert ov.check_layout([{"title": "Q4", "pressure": 6, "rows": [{"label": "RF", "rf": ["AMX_HD", "CH0-CH1"]}]}])
    for bad in ([], [{"rows": []}], [{"title": "Q4", "rows": [{"label": "RF"}]}], [{"title": "Q4", "rows": [{"rf": []}]}]):
        with pytest.raises(ValueError):
            ov.check_layout(bad)


def test_the_overview_never_writes_a_channel_nor_calls_a_device():
    """No assignment to a channel, no controller call, no Ilim; only the ON buttons are pressed. The pressure interlock
    replaces ``setOn`` on the instance of a supply to refuse a start, and calls the original for everything else."""
    for path in (ROOT / "overview" / "overview_plugin.py", ROOT / "overview" / "_runtime" / "_overview.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\.(value|monitor|enabled|output_state)\s*=[^=]", text), path
        assert not re.search(r"(current_limit|ilim|Ilim)", text), path
        # setOn(False) only: the OFF of a supply connected while its button shows OFF (its button's own OFF path).
        assert re.findall(r"\.setOn\([^)]*\)", text) == ([".setOn(False)"] if path.name == "_overview.py" else []), path
        assert not re.search(r"toggleOnFromThread|\.controller\.\w+\(", text), path
        assert not re.search(r"^\s*(from|import)\s+(ampr_[ab]|amx_[ab]|amx_hd|psu_[a-e]|esi|dmmr|tpg366|mscan|transmission|sync)\b", text,
                             re.M)
    # The presets write by design, through the channels of the plugins, in the write() of a Change only.
    text = (ROOT / "overview" / "_runtime" / "_presets.py").read_text(encoding="utf-8")
    writes = [line.strip() for line in text.splitlines() if re.search(r"\.(value|enabled|frequency_khz)\s*=[^=]", line)]
    assert writes == ["self.channel.value = self.target", "self.device.frequency_khz = self.target", "self.channel.value = self.target",
                      "self.channel.enabled = self.enabled"], writes
    assert not re.search(r"(current_limit|ilim|Ilim|setOn|\.controller\.\w+\()", text)


# ------------------------------------------------------------------------------------------------ pressure interlock
class Gauge:
    """A TPG366 channel as its plugin shows it: the input, the value and the gauge status."""

    def __init__(self, number, value, status="OK"):
        self.input, self.value, self.status, self.name = number, value, status, f"P{number}"


def pressures(clock, values, presses=None):
    """The TPG366 with P1 to P6."""
    tpg = Device("TPG366", clock, [] if presses is None else presses)
    tpg.controller.initialized, tpg.onAction.state = True, True
    tpg.channels = [Gauge(n, v) for n, v in enumerate(values, 1)]
    tpg.controller.values = [0.0]
    return tpg


NORMAL = (3.8e-1, 3.7e-1, 6.7e-3, 1e-5, 5e-4, 2e-6)  # The lab, 2026-11-19 (P1 and P2: funnels).
WATCHED = ov.limits(ov.PRESSURE_LIMIT, ov.FUNNEL_LIMIT)


def watch(tpg, **kwargs):
    return ov.read_gauges(tpg, WATCHED, **kwargs)


def test_the_default_limits_let_the_normal_pressures_start():
    tpg = pressures(Clock(), NORMAL)
    assert WATCHED == {1: 1.0, 2: 1.0, 3: 1e-2, 4: 1e-2, 5: 1e-2, 6: 1e-2}
    interlock = ov.Interlock()
    interlock.titles = {1: "Funnel 1", 3: "Q1"}
    assert interlock.refusal(watch(tpg)) == "" and not any(g.above() for g in watch(tpg))
    light, words, tip = interlock.state(watch(tpg))
    assert (light, words) == ("ok", "Pressure OK")  # A few words on the page (user, 2026-12-04: too verbose)...
    assert tip.splitlines()[:3] == ["Funnel 1 (P1): 3.8e-1 mbar (limit 1.0e+0 mbar)", "P2: 3.7e-1 mbar (limit 1.0e+0 mbar)",
                                    "Q1 (P3): 6.7e-3 mbar (limit 1.0e-2 mbar)"]  # ... the readings in the tooltip.


def test_the_funnels_and_the_quadrupoles_have_their_own_limit():
    tpg = pressures(Clock(), NORMAL)
    interlock = ov.Interlock()
    tpg.channels[0].value = 0.6  # Funnel: above the quadrupoles' limit but not its own.
    assert not any(g.above() for g in watch(tpg))
    tpg.channels[0].value = 1.1
    assert interlock.refusal(watch(tpg)) == "pressure high (P1 1.1e+0 mbar)"
    tpg.channels[0].value, tpg.channels[2].value = 0.38, 1.1e-2
    assert interlock.refusal(watch(tpg)) == "pressure high (P3 1.1e-2 mbar)"
    tpg.channels[3].value, tpg.channels[4].value, tpg.channels[5].value = 1.0, 2.0, 3.0
    assert interlock.refusal(watch(tpg)) == "pressure high (P3 1.1e-2 mbar, P4 1.0e+0 mbar +2)"
    assert interlock.state(watch(tpg))[:2] == ("fault", "Pressure high: P3 1.1e-2 mbar, P4 1.0e+0 mbar +2")


def test_a_limit_of_zero_does_not_watch_its_gauges():
    assert ov.limits(0, 1.0) == {1: 1.0, 2: 1.0} and ov.limits(1e-2, 0) == {3: 1e-2, 4: 1e-2, 5: 1e-2, 6: 1e-2}
    assert ov.limits(float("nan"), -1) == {}
    assert ov.Interlock().state([])[0] == "busy"


def test_a_gauge_over_range_counts_as_above_and_one_that_is_not_read_as_unknown():
    tpg = pressures(Clock(), NORMAL)
    tpg.channels[2] = Gauge(3, float("nan"), "Overrange")
    tpg.channels[3] = Gauge(4, float("nan"), "Underrange")
    tpg.channels[4] = Gauge(5, float("nan"), "Sensor off")
    gauges = {g.number: g for g in watch(tpg)}
    assert [gauges[n].state for n in (3, 4, 5, 6)] == ["over", "under", "unknown", "ok"]
    assert gauges[3].above() and not gauges[4].above() and not gauges[5].above()
    tpg.controller.initialized = False
    assert {g.state for g in watch(tpg)} == {"unknown"}
    assert {g.state for g in ov.read_gauges(None, WATCHED)} == {"unknown"}


def trip(interlock, tpg, clock, seconds, dt=1.0, interval=1.0):
    changes = []
    for _ in range(int(seconds / dt)):
        clock.now += dt
        changes.append(interlock.update(clock.now, watch(tpg), interval))
    return [c for c in changes if c]


def test_the_interlock_trips_after_3_s_above_and_releases_after_3_s_below():
    clock = Clock()
    tpg = pressures(clock, NORMAL)
    interlock = ov.Interlock()
    interlock.titles = {3: "Q1", 4: "Q2"}
    trip(interlock, tpg, clock, 10)
    assert not interlock.tripped
    tpg.channels[3].value = 2.3e-2  # Q2 rises.
    assert trip(interlock, tpg, clock, 3) == [] and not interlock.tripped  # 3 s since the first reading above.
    assert interlock.refusal(watch(tpg)) == "pressure high (Q2 2.3e-2 mbar)"
    assert trip(interlock, tpg, clock, 2) == ["tripped"] and interlock.tripped
    assert interlock.cause == "Q2 2.3e-2 mbar"
    assert interlock.state(watch(tpg))[:2] == ("fault", "Pressure high: Q2 2.3e-2 mbar")
    tpg.channels[3].value = 5e-3
    assert trip(interlock, tpg, clock, 2) == [] and interlock.tripped
    assert interlock.refusal(watch(tpg)) == "interlock tripped, pressure normal for less than 3 s"
    assert interlock.state(watch(tpg))[:2] == ("fault", "Interlock tripped")
    assert trip(interlock, tpg, clock, 2) == ["released"] and not interlock.tripped
    assert interlock.refusal(watch(tpg)) == ""


def test_a_short_excursion_never_trips_and_a_slow_gauge_needs_two_samples():
    clock = Clock()
    tpg = pressures(clock, NORMAL)
    interlock = ov.Interlock()
    tpg.channels[2].value = 5.0
    assert trip(interlock, tpg, clock, 2) == [] and not interlock.tripped
    tpg.channels[2].value = 6.7e-3
    assert trip(interlock, tpg, clock, 5) == [] and not interlock.tripped
    tpg.channels[2].value = 5.0  # Read every 10 s: one sample lasts 10 s, so 15 s (1.5 intervals) are asked for.
    assert trip(interlock, tpg, clock, 14, interval=10.0) == [] and not interlock.tripped
    assert trip(interlock, tpg, clock, 2, interval=10.0) == ["tripped"]


def test_a_pressure_that_is_not_read_neither_trips_nor_releases():
    clock = Clock()
    tpg = pressures(clock, NORMAL)
    interlock = ov.Interlock()
    tpg.controller.initialized = False
    trip(interlock, tpg, clock, 20)
    assert not interlock.tripped and interlock.refusal(watch(tpg)) == ""
    assert interlock.state(watch(tpg))[:2] == ("busy", "No pressure reading")  # Said on the page: it protects nothing now.
    tpg.controller.initialized = True
    tpg.channels[5].value = 1.0
    trip(interlock, tpg, clock, 5)
    assert interlock.tripped
    tpg.controller.initialized = False
    trip(interlock, tpg, clock, 60)
    assert interlock.tripped and interlock.refusal(watch(tpg)) == "interlock tripped, no pressure reading"
    tpg.controller.initialized, tpg.channels[5].value = True, 2e-6
    trip(interlock, tpg, clock, 5)
    assert not interlock.tripped


def test_a_stale_tpg366_reading_is_not_a_reading():
    clock = Clock()
    tpg = pressures(clock, NORMAL)
    interlock = ov.Interlock()
    assert interlock.fresh(tpg, 0.0) and interlock.fresh(tpg, 10.0)
    assert not interlock.fresh(tpg, 30.0)  # The plugin has had no new sample for 30 s.
    tpg.controller.values = [0.0]
    assert interlock.fresh(tpg, 31.0)
    tpg.controller.interval_s = 10.0
    assert interlock.fresh(tpg, 75.0)  # 5 of its intervals.
    assert {g.state for g in ov.read_gauges(tpg, WATCHED, fresh=False)} == {"unknown"}


def guarded_lab(clock, presses, allowed=None):
    devices = lab(clock, presses)
    refused, text = [], {"": ""}
    guard = ov.StartGuard(lambda device: text.get(device.name, text[""]), lambda device, reason: refused.append((device.name, reason)),
                          None if allowed is None else lambda device: allowed.append(device.name))
    for device in ov.supplies(devices):
        guard.install(device)
    return devices, guard, refused, text


def test_every_start_the_guard_lets_through_is_logged_with_the_readings_checked():
    clock, presses, allowed = Clock(), [], []
    devices, guard, refused, text = guarded_lab(clock, presses, allowed)
    psu, ampr = devices[2], devices[4]
    psu.onAction.trigger()
    assert allowed == ["PSU_A"] and presses[-1][:2] == ("PSU_A", True)
    psu.setOn(False)  # An OFF is no start.
    text[""] = "pressure interlock: above"
    ampr.onAction.trigger()
    assert allowed == ["PSU_A"] and refused  # Refused: not allowed.
    ampr.controller.resume_session = True
    ampr.setOn(True)  # A crash resume is not checked, so it is not said to be.
    assert allowed == ["PSU_A"]
    tpg = pressures(clock, NORMAL)
    interlock = ov.Interlock()
    interlock.titles = {1: "Funnel 1", 3: "Q1"}
    assert interlock.checked(watch(tpg)) == "pressure OK"
    tpg.channels[3] = Gauge(4, float("nan"), "Sensor off")
    assert interlock.checked(watch(tpg)) == "pressure OK (P4 not read)"
    assert interlock.state(watch(tpg))[:2] == ("busy", "Not read: P4")
    assert not interlock.unread(watch(tpg)) and interlock.checked([]) == "no pressure watched (Settings)"
    tpg.controller.initialized = False
    assert interlock.unread(watch(tpg)) and not interlock.unread([])


def test_the_guard_refuses_a_start_at_setOn_and_never_an_off():  # noqa: N802
    clock, presses = Clock(), []
    devices, guard, refused, text = guarded_lab(clock, presses)
    psu, tpg = devices[2], devices[6]
    text[""] = "pressure interlock: P3 2e-2 mbar > 1.0e-2 mbar"
    psu.onAction.trigger()  # The click: its button toggles first, then setOn(None).
    assert presses == [] and not psu.onAction.state and refused == [("PSU_A", text[""])]
    psu.setOn(True)  # Transmission's bring-up.
    assert presses == [] and not psu.onAction.state and len(refused) == 2
    tpg.onAction.trigger()  # A reader always starts: the pressure must be read.
    assert presses[-1][:2] == ("TPG366", True)
    text[""] = ""
    psu.onAction.trigger()
    assert presses[-1][:2] == ("PSU_A", True) and psu.onAction.state
    run(ov.Sequence(True, [psu], clock.now), [psu], clock)
    text[""] = "pressure interlock: above"
    psu.onAction.trigger()  # OFF, with the pressure too high: goes through.
    assert presses[-1][:2] == ("PSU_A", False)
    psu.setOn(False)
    assert presses[-1][:2] == ("PSU_A", False)


def test_the_guard_lets_a_crash_resume_and_an_already_on_device_through():
    clock, presses = Clock(), []
    devices, guard, refused, text = guarded_lab(clock, presses)
    ampr = devices[4]
    text[""] = "pressure interlock: above"
    ampr.controller.resume_session = True  # Adopts the running hardware; the interlock turns it OFF afterwards.
    ampr.setOn(True)
    assert presses and presses[-1][:2] == ("AMPR_A", True) and refused == []
    ampr.controller.resume_session = False
    psu = devices[3]
    psu.onAction.state = True  # Already ON: nothing starts.
    psu.setOn(True)
    assert presses[-1][:2] == ("PSU_B", True) and refused == []


def test_the_guard_is_installed_once_and_removed_with_the_overview():
    clock, presses = Clock(), []
    devices, guard, refused, text = guarded_lab(clock, presses)
    wrapped = devices[2].setOn
    guard.install(devices[2])
    assert devices[2].setOn is wrapped
    guard.remove()
    assert "setOn" not in devices[2].__dict__ and devices[2].setOn is not wrapped
    devices[2].setOn(True)
    assert presses[-1][:2] == ("PSU_A", True)


def test_the_interlock_off_presses_every_supply_at_once_and_leaves_the_readers():
    clock, presses, lines = Clock(), [], []
    devices = lab(clock, presses, AMPR_A={"stop_s": 30.0})
    for device in devices:
        device.onAction.state, device.controller.initialized = True, True
        device.controller.main_state = "ST_ON"
    stopped = []
    sequence = ov.Sequence(False, ov.supplies(devices), clock.now, stop_activity=lambda: stopped.append(clock.now),
                           activity=None, log=lines.append, title="Interlock OFF")
    sequence.tick(0.0)
    assert stopped == [0.0] and {p[0] for p in presses} == {"ESI", "AMX_HD", "PSU_A", "PSU_B", "AMPR_A"}
    assert all(p[2] == 0.0 for p in presses)  # Pressed in the same instant, without waiting for the scans.
    run(sequence, devices, clock)
    assert sequence.ok and sequence.summary.startswith("Interlock OFF finished.")
    assert not any(p[0] in ("TPG366", "DMMR") for p in presses)


def test_all_on_fails_with_the_interlock_reason_and_starts_nothing_more():
    clock, presses = Clock(), []
    devices = lab(clock, presses)
    sequence = run(ov.Sequence(True, devices, clock.now,
                               refusal=lambda d: "pressure interlock: P3 2e-2 mbar" if d.name.startswith("AMPR") else ""),
                   devices, clock)
    assert [p[0] for p in presses] == ["TPG366", "DMMR"]
    assert "AMPR_A: pressure interlock: P3 2e-2 mbar" in sequence.summary
    assert {s.state for s in sequence.steps if s.name in ("PSU_A", "PSU_B", "AMX_HD", "ESI")} == {"not started"}


# ---------------------------------------------------------------------------------------------------------- presets
def pulser(amx, number, width, enabled=True, name=""):
    channel = Channel(amx, name or f"P{number}", width, unit="µs", pulser_number=lambda: number, enabled=enabled, min=0.0, max=1000.0)
    return channel


def preset_board():
    board, devices = lab_board()
    amx = devices["AMX_HD"]
    for number, (width, enabled) in enumerate(((1.0, True), (0.5, True), (2.0, False))):
        pulser(amx, number, width, enabled)
    for channel in devices["AMPR_A"].channels:
        channel.min, channel.max = -200.0, 200.0
    for name in ("PSU_A", "PSU_B"):
        for channel in devices[name].channels:
            channel.min, channel.max = 0.0, 10000.0
    return board, devices


def test_a_preset_holds_the_setpoints_of_the_cards_and_never_the_esi_the_detector_or_ilim():
    board, devices = preset_board()
    preset = presets.capture(board, "Q2 549 kHz", "night", "0.6.4")
    assert preset["format"] == 1 and preset["name"] == "Q2 549 kHz" and preset["comment"] == "night"
    names = [o["name"] for o in preset["outputs"]]
    assert names[:4] == ["Inlet_Capillary", "Entry_IF1", "Middle_IF1", "Exit_IF1"]
    assert {"Q2_DC_1", "Q2_DC_2", "Stub_Entry_Q2", "Stub_Exit_Q4", "Q3_DC"} <= set(names)
    assert not any(n.startswith(("ESI", "DMMR", "P1")) for n in names)  # Never written by a preset.
    rf = [o for o in preset["outputs"] if o["name"].startswith("PSU_A")]
    assert [o["value"] for o in rf] == [194.73, 194.73] and {o["address"] for o in rf} == {"PSU_A CH0", "PSU_A CH1"}
    assert next(o["value"] for o in preset["outputs"] if o["name"] == "Middle_IF1") == 112.0  # The setpoint, not the readback.
    assert preset["amx"] == [{"device": "AMX_HD", "frequency_khz": 500.0, "pulsers": [
        {"pulser": 0, "name": "P0", "width_us": 1.0, "enabled": True},
        {"pulser": 1, "name": "P1", "width_us": 0.5, "enabled": True},
        {"pulser": 2, "name": "P2", "width_us": 2.0, "enabled": False}]}]
    assert preset["reference"]["DMMR_M03"] == pytest.approx(4.12e-10) and preset["reference"]["P3"] == 0.11
    assert len({o["address"] for o in preset["outputs"]}) == len(preset["outputs"])
    for bad in ("", ".x", "a/b", "x" * 61, "dot."):
        with pytest.raises(ValueError):
            presets.check_name(bad)


def test_a_preset_is_written_atomically_and_read_back(tmp_path):
    board, _ = preset_board()
    preset = presets.capture(board, "Test")
    presets.write(tmp_path / "Test.json", preset)
    assert presets.read(tmp_path / "Test.json") == preset and presets.stored(tmp_path) == ["Test"]
    assert not list(tmp_path.glob("*.tmp"))
    (tmp_path / "Bad.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="Bad.json is not a preset"):
        presets.read(tmp_path / "Bad.json")


def changed(board, devices, **values):
    preset = presets.capture(board, "Test")
    for name, value in values.items():
        next(o for o in preset["outputs"] if o["name"] == name)["value"] = value
    return preset, presets.difference(preset, board)


def test_the_differences_are_the_values_that_change_and_nothing_else():
    board, devices = preset_board()
    preset, diff = changed(board, devices)
    assert diff.changes == [] and diff.missing == [] and diff.extra == [] and diff.problems == []
    preset, diff = changed(board, devices, Q1_DC=40.0)
    assert [(c.label, c.current, c.target) for c in diff.changes] == [("Q1 DC", 36.0, 40.0)]
    # The PSU's 0.05 V rounding is not a difference.
    preset, diff = changed(board, devices, PSU_A_CH0=194.75)
    assert diff.changes == []
    # A renamed channel is followed by its address; a name that moved to another output is never written there.
    preset, _ = changed(board, devices, Q1_DC=40.0)
    devices["AMPR_A"].channels[8].name = "renamed"
    board.resolver.index([c for d in devices.values() for c in d.channels])
    diff = presets.difference(preset, board)
    assert [(c.label, c.target, c.channel is devices["AMPR_A"].channels[8]) for c in diff.changes] == [("Q1 DC", 40.0, True)]


def test_an_output_missing_from_the_preset_or_from_the_beamline_is_said():
    board, devices = preset_board()
    preset = presets.capture(board, "Test")
    preset["outputs"] = [o for o in preset["outputs"] if o["name"] != "Q1_DC"]
    preset["outputs"][0]["address"] = "AMPR_A M99 CH9"
    diff = presets.difference(preset, board)
    assert diff.extra == ["Funnel 1 Inlet", "Q1 DC"] and diff.missing == ["Funnel 1 Inlet (AMPR_A M99 CH9)"]


def test_one_value_outside_its_limits_and_nothing_is_written():
    board, devices = preset_board()
    preset, diff = changed(board, devices, Q1_DC=40.0, Exit_IF1=500.0)
    assert len(diff.changes) == 2 and diff.problems == ["Funnel 1 Exit: 500 V outside -200 to 200 V"]
    load = presets.Load(diff, lambda *_: None)
    assert load.finished and not load.ok and load.summary.startswith("Not loaded, nothing written")
    assert devices["AMPR_A"].channels[8].value == 36.0  # Q1_DC.
    assert all(c.state == "refused" for c in diff.changes)


def test_loading_writes_the_changes_through_the_channels_in_beam_order():
    board, devices = preset_board()
    preset, diff = changed(board, devices, Entry_IF1=140.0, Q1_DC=40.0, PSU_A_CH0=150.0, PSU_A_CH1=150.0)
    lines = []
    load = presets.Load(diff, lines.append)
    clock = Clock()
    order = []
    for _ in range(40):
        clock.now += 0.5
        for change in diff.changes:
            if change.channel.value != change.current and change.label not in order:
                order.append(change.label)
        load.tick(clock.now)
    assert load.ok, load.summary
    assert devices["AMPR_A"].channels[1].value == 140.0 and devices["AMPR_A"].channels[8].value == 40.0
    assert [c.value for c in devices["PSU_A"].channels[:2]] == [150.0, 150.0]  # Both rails of the RF, together.
    assert order == ["Funnel 1 Entry", "Q1 DC", "Q2 RF CH0", "Q2 RF CH1"]
    assert load.summary.startswith("Preset loaded. applied: Funnel 1 Entry, Q1 DC, Q2 RF CH0, Q2 RF CH1")
    assert any(line == "Preset: Q1 DC: 36 → 40 V." for line in lines)


def test_a_busy_device_is_waited_for_then_reported_and_the_others_still_load():
    board, devices = preset_board()
    preset, diff = changed(board, devices, Entry_IF1=140.0, PSU_A_CH0=150.0, PSU_A_CH1=150.0)
    devices["PSU_A"].controller._manual_apply_active = True  # A setpoint being applied by its own worker.
    load, clock = presets.Load(diff, lambda *_: None), Clock()
    for _ in range(80):
        clock.now += 0.5
        load.tick(clock.now)
    assert load.finished and not load.ok
    states = {c.label: c.state for c in diff.changes}
    assert states["Funnel 1 Entry"] == "done" and states["Q2 RF CH0"] == "failed" and devices["PSU_A"].channels[0].value != 150.0
    assert "busy for 30 s" in next(c.note for c in diff.changes if c.label == "Q2 RF CH0")


def test_a_value_the_plugin_does_not_take_is_reported():
    board, devices = preset_board()
    preset, diff = changed(board, devices, Q1_DC=40.0)

    class Sticky:
        """Keeps its value whatever is written (a plugin that refuses it)."""

        def __init__(self, change):
            self.value = 36.0

        def __setattr__(self, key, value):
            object.__setattr__(self, key, 36.0 if key == "value" else value)

    diff.changes[0].channel = Sticky(None)
    load, clock = presets.Load(diff, lambda *_: None), Clock()
    for _ in range(20):
        clock.now += 0.5
        load.tick(clock.now)
    assert load.finished and not load.ok and diff.changes[0].state == "failed" and "not taken by its plugin" in diff.changes[0].note


class KeepingDuty(Device):
    """An AMX as the plugin: a frequency change rescales the pulser widths at once, and is applied by its own worker."""

    _khz = 500.0

    @property
    def frequency_khz(self):
        return self._khz

    @frequency_khz.setter
    def frequency_khz(self, khz):
        for channel in self.channels:
            channel.value = channel.value * self._khz / khz
        self._khz = khz
        self.controller._global_apply_worker_running = True
        self.applied_at = self.clock.now + 5.0

    def advance(self):
        if getattr(self, "applied_at", None) is not None and self.clock.now >= self.applied_at:
            self.controller._global_apply_worker_running = False


def test_a_preset_gives_its_own_widths_although_the_amx_rescales_them_with_the_frequency():
    board, devices = preset_board()
    amx = devices["AMX_HD"]
    amx.__class__, amx.clock = KeepingDuty, Clock()
    del amx.__dict__["frequency_khz"]
    preset = presets.capture(board, "Test")
    amx._khz = 400.0  # Same widths now as in the preset, another frequency.
    diff = presets.difference(preset, board)
    assert [(c.label, c.stage, c.again) for c in diff.changes] == [
        ("AMX_HD frequency", 0, False), ("AMX_HD P0 width/enabled", 1, True), ("AMX_HD P1 width/enabled", 1, True),
        ("AMX_HD P2 width/enabled", 1, True)]
    assert presets.modified(preset, board) == 1
    load, early = presets.Load(diff, lambda *_: None), []
    for _ in range(60):
        amx.clock.now += 0.5
        amx.advance()
        busy, before = amx.controller.__dict__.get("_global_apply_worker_running", False), [c.value for c in amx.channels]
        load.tick(amx.clock.now)
        if busy and [c.value for c in amx.channels] != before:
            early.append(amx.clock.now)
    assert load.ok, load.summary
    assert amx.frequency_khz == 500.0 and [c.value for c in amx.channels] == [1.0, 0.5, 2.0]
    assert early == [] and presets.modified(preset, board) == 0  # No width written while the frequency is applied.


def test_the_widths_are_not_written_when_the_frequency_is_not_taken():
    board, devices = preset_board()
    preset = presets.capture(board, "Test")
    preset["amx"][0]["frequency_khz"] = 400.0
    preset["amx"][0]["pulsers"][1]["width_us"] = 0.4
    diff = presets.difference(preset, board)
    diff.changes[0].write = lambda: None  # The AMX refuses it.
    load, clock = presets.Load(diff, lambda *_: None), Clock()
    for _ in range(40):
        clock.now += 0.5
        load.tick(clock.now)
    assert load.finished and not load.ok and devices["AMX_HD"].channels[1].value == 0.5
    assert {c.note for c in diff.changes if c.stage} == {"AMX_HD: its frequency was not taken"}


def test_a_psu_that_is_off_and_a_channel_with_an_equation_are_left_as_they_are():
    board, devices = preset_board()
    devices["PSU_A"].onAction.state = False  # At its next ON the PSU proposes what it last held, not these values.
    devices["AMPR_A"].channels[8].active, devices["AMPR_A"].channels[8].equation = False, "Q2_DC_1 + 1"
    preset, diff = changed(board, devices, PSU_A_CH0=150.0, PSU_A_CH1=150.0, Q1_DC=40.0)
    assert diff.changes == [] and [label for label, _ in diff.ignored] == ["Q1 DC", "Q2 RF CH0", "Q2 RF CH1"]
    ampr = devices["AMPR_A"]
    ampr.onAction.state, ampr.controller.initialized = False, False  # OFF: ramps to its setpoints at its next ON.
    preset, diff = changed(board, devices, Entry_IF1=140.0)
    assert [c.label for c in diff.changes] == ["Funnel 1 Entry"]


def test_the_amx_timing_is_changed_only_while_it_is_on():
    board, devices = preset_board()
    amx = devices["AMX_HD"]
    preset = presets.capture(board, "Test")
    preset["amx"][0]["frequency_khz"] = 400.0
    preset["amx"][0]["pulsers"][1]["width_us"] = 0.4
    preset["amx"][0]["pulsers"][2]["enabled"] = True
    diff = presets.difference(preset, board)
    assert [(c.label, c.target) for c in diff.changes] == [
        ("AMX_HD frequency", 400.0), ("AMX_HD P0 width/enabled", 1.0), ("AMX_HD P1 width/enabled", 0.4),
        ("AMX_HD P2 width/enabled", 2.0)]
    amx.onAction.state = False
    off = presets.difference(preset, board)
    assert off.changes == [] and off.ignored[0][0] == "AMX_HD timing"
    amx.onAction.state = True
    load, clock = presets.Load(diff, lambda *_: None), Clock()
    for _ in range(20):
        clock.now += 0.5
        load.tick(clock.now)
    assert load.ok, load.summary
    assert amx.frequency_khz == 400.0 and amx.channels[1].value == 0.4 and amx.channels[2].enabled is True
    # And a frequency outside the AMX's range is refused before anything is written.
    preset["amx"][0]["frequency_khz"] = 20000.0
    assert presets.difference(preset, board).problems


def test_the_changes_to_a_preset_count_the_differences_of_the_page():
    board, devices = preset_board()
    preset = presets.capture(board, "Test")
    assert presets.modified(preset, board) == 0
    devices["AMPR_A"].channels[8].value = 37.0
    devices["AMX_HD"].frequency_khz = 510.0
    assert presets.modified(preset, board) == 2


def test_nothing_of_a_preset_is_written_when_nothing_changes():
    board, devices = preset_board()
    preset, diff = changed(board, devices)
    load = presets.Load(diff, lambda *_: None)
    assert load.finished and load.ok and load.summary == "Nothing to change."


# ------------------------------------------------------------------------------------------------ alarms and journal
def test_an_alarm_needs_5_s_then_stays_until_acknowledged_and_over():
    alarms_, lines = alarms.Alarms(), []
    for now in (0.0, 4.0):
        alarms_.update(now, {"spray": "Spray 12 nA"}, lines.append)
    assert alarms_.alarms == [] and lines == []
    alarms_.update(4.0, {}, lines.append)  # Gone before 5 s: a lost reply raises nothing.
    alarms_.update(20.0, {}, lines.append)
    alarms_.update(21.0, {"spray": "Spray 12 nA"}, lines.append)
    alarms_.update(26.0, {"spray": "Spray 13 nA"}, lines.append)
    assert [a.text for a in alarms_.unacknowledged] == ["Spray 13 nA"] and lines == ["Alarm: Spray 13 nA."]
    alarms_.update(27.0, {}, lines.append)
    assert alarms_.lines()[0][0].endswith("Spray 13 nA (over)") and alarms_.lines()[0][1] == "busy"
    alarms_.update(28.0, {"spray": "Spray 11 nA"}, lines.append)
    alarms_.update(34.0, {"spray": "Spray 11 nA"}, lines.append)
    alarms_.acknowledge()
    assert alarms_.unacknowledged == [] and len(alarms_.alarms) == 1  # Still there: the spray is still wrong.
    alarms_.update(40.0, {}, lines.append)
    assert alarms_.alarms == []


def test_alarms_keep_the_newest_first_and_at_most_50():
    alarms_ = alarms.Alarms()
    for i in range(60):
        alarms_.update(float(i), {f"k{i}": f"fault {i}"}, lambda *_: None)
        alarms_.update(i + 10.0, {f"k{i}": f"fault {i}"}, lambda *_: None)
    assert len(alarms_.alarms) == 50 and alarms_.alarms[0].text == "fault 59"


def test_the_device_faults_are_those_of_the_devices_only_and_never_during_a_sequence():
    clock, presses = Clock(), []
    devices = lab(clock, presses)
    devices[2].controller.main_state = "Communication lost"
    devices[3].controller.main_state = "ST_ERR_ILOCK"  # PSU_B interlock.
    assert alarms.device_faults(devices, False) == {"device PSU_A": "PSU_A: Communication lost",
                                                     "device PSU_B": "PSU_B: ST_ERR_ILOCK"}
    assert alarms.device_faults(devices, True) == {}
    devices[2].controller.initializing = True
    assert "device PSU_A" not in alarms.device_faults(devices, False)


def test_the_spray_alarm_only_while_the_hv_is_selected():
    board, devices = lab_board()
    esi = devices["ESI"]
    current, hv = esi.channels[2], esi.channels[1]
    assert alarms.spray(board) == {}  # 32.3 nA, in 30 to 60.
    current.value = 12e-9
    assert alarms.spray(board) == {"spray": "Spray 12.0 nA outside 30.0 nA to 60.0 nA"}
    hv.enabled = False
    assert alarms.spray(board) == {}
    hv.enabled, esi.controller.initialized = True, False
    assert alarms.spray(board) == {}


def test_the_psu_current_near_its_limit_is_an_alarm_read_only():
    board, devices = lab_board()
    psu = devices["PSU_A"]
    for channel, current, limit in zip(psu.channels, (0.31, 0.1), (0.33, 0.33)):
        channel.current_monitor, channel.current_set = current, limit
    assert list(alarms.psu_limits(list(devices.values()))) == ["limit PSU_A PSU_A_CH0"]
    psu.channels[0].output_state = "OFF"
    assert alarms.psu_limits(list(devices.values())) == {}


def test_sync_stopped_is_an_alarm():
    class Sync:
        def light_state(self):
            return "fault", "Automatic copies stopped"

    assert alarms.sync(Sync()) == {"sync": "Sync: Automatic copies stopped"} and alarms.sync(object()) == {}


def test_the_journal_says_a_setpoint_that_has_settled_and_nothing_during_a_scan():
    journal, lines = alarms.Journal(), []
    outs = lambda v: {"A M1 CH1": ("Q1 DC", v, "V")}  # noqa: E731
    journal.update(0.0, outs(36.0), log=lines.append)
    journal.update(1.0, outs(37.0), log=lines.append)
    journal.update(2.0, outs(38.0), log=lines.append)  # Still being typed or ramping.
    assert lines == []
    journal.update(3.0, outs(38.0), log=lines.append)
    journal.update(4.5, outs(38.0), source="preset", log=lines.append)
    assert lines == ["Change (preset): Q1 DC 36 → 38 V."]
    journal.update(5.0, outs(40.0), quiet=True, log=lines.append)  # A map moves it: nothing is said.
    journal.update(9.0, outs(38.0), log=lines.append)
    assert len(lines) == 1


def test_a_supply_connected_while_its_button_shows_off_is_turned_off_too():
    """Explorer's "Initialize all communication" connects a plugin without its ON: a PSU then lets its outputs be
    switched ON from its panel. All OFF and the interlock give it the OFF of its button (setOn(False))."""
    clock, presses = Clock(), []
    devices = lab(clock, presses)
    psu, tpg = devices[2], devices[6]
    psu.controller.initialized, psu.controller.main_state = True, "ST_ON"  # Connected, button OFF.
    tpg.controller.initialized = True  # A reader connected: left to All OFF's second group, never the interlock.
    assert ov.live(psu) and not ov.reached(psu, False) and not ov.live(tpg)
    interlock = run(ov.Sequence(False, ov.supplies(devices), clock.now, title="Interlock OFF"), devices, clock)
    assert interlock.ok and presses == [("PSU_A", False, 0.25)] and not psu.controller.initialized
    assert tpg.controller.initialized
