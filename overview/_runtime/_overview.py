"""Overview logic without Qt: the device plugins, their lights, the readings of the cards, All ON and All OFF.

A device is reached only through what its plugin shows in Explorer: its ON button (``onAction`` in the device
bar), the state of its controller and its channels. Nothing here talks to a controller or a worker, and nothing
is ever written to a channel here (only a preset does, in ``_presets.py``): All ON / All OFF press the devices' own
buttons.
The pressure interlock (user, 2026-12-02) turns the supplies OFF by those same buttons above a pressure threshold
and refuses their start, at their public ``setOn``, while the pressure is above it.
SPDX-License-Identifier: MIT
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math

import numpy as np

# Device plugins by name, in beam order for All ON; All OFF runs the other way: ESI first (no more ions), the RF,
# the DC, and the readers last so that the descent is watched to the end (user, 2026-11-22: All OFF turns
# everything OFF). TPG366 OFF only stops reading the gauges; it never switches a gauge.
KINDS = (("TPG366", "tpg366"), ("DMMR", "dmmr"), ("AMPR", "ampr"), ("PSU", "psu"), ("AMX", "amx"), ("ESI", "esi"))
ON_ORDER = tuple(kind for _, kind in KINDS)
OFF_ORDER = tuple(reversed(ON_ORDER))

# Controller flags during which a device plugin ignores or defers a press of its button.
BUSY = (("initializing", "starting"), ("transitioning", "ON/OFF transition"), ("ramping", "ramping"),
        ("_hv_config_loading", "loading its HV configuration"))
# Words of the plugins' state texts that mean the device is not in a state it can confirm.
FAULT_WORDS = ("unconfirmed", "unverified", "lost", "error", "err_", "pending", "fail")
ESI_STOPPING = "Stopping: checking HV"  # ESI: outputs being verified OFF, then the HV discharge check.
PAIR_LINKS = {"CH0-CH1": "psu_ch01", "CH2-CH3": "psu_ch23"}  # AMX output → the Setting naming its PSU.

# The cards of the lab beamline (channel names of 2026-11-18). A name is followed by its output address once seen,
# so that renaming a channel in its plugin changes nothing here. <config>/Overview.json may replace this layout.
DEFAULT_LAYOUT = (
    {"title": "Source", "rows": (
        {"label": "Spray", "channel": "ESI_HV1_I", "main": True, "window_a": (30e-9, 60e-9)},
        {"label": "HV1", "channel": "ESI_HV1"},
        {"label": "Heater", "channel": "ESI_HEAT"})},
    {"title": "Funnel 1", "pressure": 1, "rows": (
        {"label": "Inlet", "channel": "Inlet_Capillary"},
        {"label": "Entry", "channel": "Entry_IF1"},
        {"label": "Middle", "channel": "Middle_IF1"},
        {"label": "Exit", "channel": "Exit_IF1"})},
    {"title": "Funnel 2", "pressure": 2, "rows": (
        {"label": "Entry", "channel": "Entry_IF2"},
        {"label": "Middle", "channel": "Middle_IF2"},
        {"label": "Exit", "channel": "Exit_IF2"})},
    {"title": "Q1", "pressure": 3, "rows": (
        {"label": "Aperture", "channel": "Ap_IF_Q1"},
        {"label": "DC", "channel": "Q1_DC"})},
    {"title": "Q2", "pressure": 4, "quadrupole": "Q2", "rows": (
        {"label": "RF", "rf": ("AMX_HD", "CH2-CH3"), "main": True},
        {"label": "f", "frequency": "AMX_HD"},
        {"label": "x / U", "rods": ("Q2_DC_1", "Q2_DC_2")},
        {"label": "Aperture", "channel": "Ap_Q1_Q2"},
        {"label": "Stubs", "pair": ("Stub_Entry_Q2", "Stub_Exit_Q2")})},
    # Q3 and Q4 are independent quadrupoles; Q3 is built like Q1, Q4 like Q2 (user, 2026-11-22). Q4's RF: AMX_HD
    # CH0-CH1 → PSU_B (lab, 2026-11-20). Names as MScan and Transmission expect them; a missing one shows "—".
    {"title": "Q3", "pressure": 5, "rows": (
        {"label": "Aperture", "channel": "Ap_Q2_Q3"},
        {"label": "DC", "channel": "Q3_DC"})},
    {"title": "Q4", "pressure": 6, "quadrupole": "Q4", "rows": (
        {"label": "RF", "rf": ("AMX_HD", "CH0-CH1"), "main": True},
        {"label": "f", "frequency": "AMX_HD"},
        {"label": "x / U", "rods": ("Q4_DC_1", "Q4_DC_2")},
        {"label": "Aperture", "channel": "Ap_Q3_Q4"},
        {"label": "Stubs", "pair": ("Stub_Entry_Q4", "Stub_Exit_Q4")})},
    {"title": "Detector", "rows": (
        {"label": "M03", "channel": "DMMR_M03", "main": True, "trend": True},)},
)
PRESSURE_DEVICE = "TPG366"
ROW_KINDS = ("channel", "rf", "frequency", "rods", "pair")


# ---------------------------------------------------------------------------------------------------- devices
def _flag(owner, name):
    value = getattr(owner, name, False)
    return isinstance(value, (bool, np.bool_)) and bool(value)


def kind(name):
    """'ampr', 'psu', 'amx', 'dmmr', 'esi', 'tpg366', or None for a device the Overview does not manage."""
    upper = str(name or "").upper()
    return next((k for prefix, k in KINDS if upper == prefix or upper.startswith(prefix + "_")), None)


def managed(devices, on=True):
    """The device plugins All ON (beam order) or All OFF (reverse) presses, each by its own ON button."""
    order = ON_ORDER if on else OFF_ORDER
    found = [d for d in devices if kind(getattr(d, "name", "")) and getattr(d, "useOnOffLogic", False)]
    return sorted(found, key=lambda d: (order.index(kind(d.name)), d.name))


def is_on(device):
    """What the device's ON button shows."""
    return bool(getattr(getattr(device, "onAction", None), "state", False))


def busy(device):
    """What the device plugin is busy with ('' when idle): a press then waits."""
    controller = getattr(device, "controller", None)
    return next((what for flag, what in BUSY if _flag(controller, flag)), "")


def connected(device):
    return _flag(getattr(device, "controller", None), "initialized")


def main_state(device):
    controller = getattr(device, "controller", None)
    for owner in (controller, device):
        state = getattr(owner, "main_state", "")
        if isinstance(state, str) and state:
            return state
    return ""


def fault(device):
    """The plugin's own state text when it cannot confirm its state (lost, unconfirmed, error…), else ''."""
    state = main_state(device)
    if any(word in state.lower() for word in FAULT_WORDS):
        return state
    if _flag(device, "shutdown_unconfirmed"):  # ESI
        return "previous HV/heater shutdown unconfirmed"
    return ""


def _esi_discharging(device):
    """ESI outputs verified OFF; its HV discharge check continues in the background."""
    return main_state(device) == ESI_STOPPING and _flag(getattr(device, "controller", None), "_discharge_outputs_off")


def light(device):
    """(light, words): 'on', 'off', 'busy' or 'fault', as the device plugin reports it."""
    problem = fault(device)
    if problem:
        return "fault", problem
    if main_state(device) == ESI_STOPPING:
        return "busy", "OFF: HV discharging" if _esi_discharging(device) else ESI_STOPPING
    what = busy(device)
    if what:
        return "busy", what[0].upper() + what[1:]
    if is_on(device):
        return ("on", "ON") if connected(device) else ("busy", "Connecting")
    return "off", "OFF"


def reached(device, on):
    """The device is ON (connected) or OFF, and its plugin has finished the transition."""
    if busy(device):
        return False
    if fault(device):  # E.g. "Shutdown unconfirmed": its plugin cannot vouch for OFF, nor for ON.
        return False
    if on:
        return is_on(device) and connected(device)
    if is_on(device):
        return False
    if main_state(device) == ESI_STOPPING:
        return _esi_discharging(device)
    return not live(device)


def live(device):
    """ON, or a supply still connected while its button shows OFF (Explorer's "Initialize all communication"
    connects without ON; a PSU then lets its outputs be switched ON from its panel)."""
    return is_on(device) or (kind(getattr(device, "name", "")) in SUPPLY_KINDS and connected(device))


def press(device, on):
    """Click the device's ON button, as the operator would, when it does not show ``on`` already. A supply connected
    while its button shows OFF is given the OFF its button would give: its own ``setOn(False)``."""
    action = getattr(device, "onAction", None)
    if action is None:
        return False
    if bool(action.state) != on:
        action.trigger()
        return True
    if not on and live(device):
        device.setOn(False)
        return True
    return False


# ---------------------------------------------------------------------------------------------------- All ON / OFF
FINAL = ("done", "skipped", "failed", "not started", "cancelled")
READERS = ("dmmr", "tpg366")  # All OFF: pressed once every supply is OFF (or failed), so the descent is watched.
GOES_ON = ("ampr",)  # All ON goes on past a device of these kinds that fails to start (user, 2026-12-04).


@dataclass
class Step:
    device: object
    name: str
    state: str = "waiting"  # waiting, pressed, then one of FINAL
    started: float | None = None  # When this device's turn came (its timeout counts from there).
    pressed_at: float | None = None
    presses: int = 0
    note: str = ""
    blocks: bool = True  # All ON: its failure stops the sequence.
    held_since: float | None = None  # All ON: since when it waits for ``hold`` (the first pressure reading).


@dataclass
class Sequence:
    """All ON or All OFF (or the interlock's OFF), advanced by ``tick`` on the Qt thread, never blocking.

    All ON presses one ON button at a time, in beam order, once the device is idle, waits until it is connected,
    and stops at the first failure, except that of an AMPR (``GOES_ON``): it is reported and the next device starts.
    A supply waits first, HOLD_S at most, while ``hold`` says so (the TPG366 has not been read yet). All OFF (user, 2026-11-22: in parallel) first stops scans and maps (5 s at
    most), then presses the OFF button of every supply at once (ESI, AMX, PSU, AMPR, in that order within the same
    instant) and, once they are all OFF or failed, those of the readers (DMMR, TPG366). A device that fails or
    hangs never holds the others; it is reported. The ESI counts as OFF once its outputs are verified OFF: its HV
    discharge check goes on in the background.
    """

    on: bool
    devices: list
    now: float
    stop_activity: object = None  # All OFF: stops scans and maps (called once).
    activity: object = None  # All OFF: what still runs ('' when stopped).
    log: object = print
    title: str = ""  # "Interlock OFF"; "" for All ON / All OFF.
    refusal: object = None  # All ON: why this device must not start now ('' to go ahead).
    hold: object = None  # All ON: what this device waits for before its press ('' to go ahead).
    steps: list = field(init=False)
    TIMEOUT_S = 180.0  # Per device: a worker's first launch takes ~30 s, ramps take their time.
    HOLD_S = 20.0  # All ON: the TPG366 is ON; its first sample comes within a few seconds.
    ACTIVITY_S = 5.0  # Scans and maps get this long to stop before the devices go OFF anyway.
    RETRY_S = 3.0  # An OFF ignored during a transition is pressed again, PRESSES times at most.
    PRESSES = 3
    FAULT_S = 10.0  # A fault state still shown this long after the press, the device idle: the press failed.

    def __post_init__(self):
        self.steps = [Step(device, device.name) for device in managed(self.devices, self.on)]
        if self.on:
            self.groups = [[step] for step in self.steps]
        else:
            supplies = [step for step in self.steps if kind(step.name) not in READERS]
            readers = [step for step in self.steps if kind(step.name) in READERS]
            self.groups = [group for group in (supplies, readers) if group]
        self.group = 0
        self.started = self.now
        self.phase = "activity" if not self.on and callable(self.stop_activity) else "devices"
        self.activity_stopped = False
        self.finished = False
        self.summary = ""

    @property
    def word(self):
        return self.title or ("All ON" if self.on else "All OFF")

    def pending(self):
        """The devices being waited for now."""
        if self.finished or self.phase != "devices" or self.group >= len(self.groups):
            return []
        return [step for step in self.groups[self.group] if step.state not in FINAL]

    def tick(self, now):
        if self.finished:
            return
        if self.phase == "activity":
            if not self.activity_stopped:
                self.activity_stopped = True
                self.log(f"{self.word}: stopping scans and maps.")
                self.stop_activity()
            running = self.activity() if callable(self.activity) else ""
            if running and now - self.started < self.ACTIVITY_S:
                return
            if running:
                self.log(f"{self.word}: {running} still running after {self.ACTIVITY_S:.0f} s; the devices go OFF anyway.")
            self.phase = "devices"
        while self.group < len(self.groups):
            steps = self.groups[self.group]
            for step in steps:
                if step.started is None:
                    step.started = now
            for step in steps:  # All OFF: every supply of the group in the same tick.
                if step.state not in FINAL:
                    self._advance(step, now)
            if self.on and any(step.state == "failed" and step.blocks for step in steps):
                for rest in self.steps:
                    if rest.state == "waiting":
                        rest.state = "not started"
                self.group = len(self.groups)
                break
            if any(step.state not in FINAL for step in steps):
                return
            self.group += 1
        self._finish()

    def _advance(self, step, now):
        """Press, check, or close this device's step."""
        device, on = step.device, self.on
        target = "ON" if on else "OFF"
        if reached(device, on):
            step.state = "done" if step.state == "pressed" else "skipped"
            step.note = f"{target}" if step.state == "done" else f"already {target}"
            if on:
                self._record(device)
            self.log(f"{self.word}: {step.name} {step.note}.")
            return
        problem = fault(device)
        if problem and step.pressed_at is not None and now - step.pressed_at > self.FAULT_S and not busy(device):
            return self._fail(step, problem)
        if on:
            if step.pressed_at is None and not busy(device):
                refused = self.refusal(device) if callable(self.refusal) else ""
                if refused:
                    return self._fail(step, refused, blocks=True)
                waiting = self.hold(device) if callable(self.hold) else ""
                if waiting:
                    if step.held_since is None:
                        step.held_since = now
                        self.log(f"{self.word}: {step.name} waits: {waiting}.")
                    if now - step.held_since > self.HOLD_S:
                        return self._fail(step, f"{waiting} after {self.HOLD_S:.0f} s", blocks=True)
                    return
                if press(device, True):
                    step.presses += 1
                    self.log(f"{self.word}: {step.name} ON pressed.")
                step.state, step.pressed_at = "pressed", now  # Or it showed ON already and is connecting.
            elif (step.pressed_at is not None and not is_on(device) and not busy(device)
                  and now - step.pressed_at > self.RETRY_S):
                return self._fail(step, "its ON button went back OFF")
        elif live(device) and (step.presses == 0 and not (busy(device) and not is_on(device))
                               or (not busy(device) and step.presses < self.PRESSES and now - step.pressed_at > self.RETRY_S)):
            press(device, False)
            step.presses += 1
            step.state, step.pressed_at = "pressed", now
            self.log(f"{self.word}: {step.name} OFF pressed" + (f" again ({step.presses})" if step.presses > 1 else "") + ".")
        elif step.pressed_at is None:
            step.state, step.pressed_at = "pressed", now  # Shows OFF already; its plugin finishes the transition.
        if now - step.started > self.TIMEOUT_S:
            return self._fail(step, f"not {target} after {self.TIMEOUT_S:.0f} s ({light(device)[1]})")
        return

    def _fail(self, step, note, blocks=None):
        """``blocks`` None: an AMPR that does not start lets All ON go on; a refusal or a hold always stops it."""
        step.state, step.note = "failed", note
        step.blocks = not (self.on and kind(step.name) in GOES_ON) if blocks is None else blocks
        going_on = self.on and not step.blocks
        self.log(f"{self.word}: {step.name} failed: {note}." + (" The next devices start." if going_on else ""))

    @staticmethod
    def _record(device):
        """Start the device's recording once it is ON (refused by its plugin until it really is)."""
        if getattr(device, "recording", True) is False:
            try:
                device.toggleRecording(on=True, manual=False)
            except Exception:  # noqa: BLE001 - recording is the plugin's; a refusal is not a failure of the ON
                pass

    def cancel(self, reason):
        if self.finished:
            return
        for step in self.steps:
            if step.state not in FINAL:
                step.state, step.note = "cancelled", reason
        self.group = len(self.groups)
        self._finish(cancelled=reason)

    def _finish(self, cancelled=""):
        self.finished = True
        counts = {}
        for step in self.steps:
            counts.setdefault(step.state, []).append(step.name)
        if not self.steps:
            self.summary = f"{self.word}: no device to turn {'ON' if self.on else 'OFF'}."
        else:
            parts = []
            for state, word in (("done", "turned " + ("ON" if self.on else "OFF")), ("skipped", "already " + ("ON" if self.on else "OFF")),
                                ("failed", "failed"), ("not started", "not started"), ("cancelled", "cancelled")):
                if state in counts:
                    parts.append(f"{word}: {', '.join(counts[state])}")
            failed = "; ".join(f"{s.name}: {s.note}" for s in self.steps if s.state == "failed")
            self.summary = f"{self.word} {'cancelled (' + cancelled + ')' if cancelled else 'finished'}. " + "; ".join(parts) + "."
            if failed:
                self.summary += f" Failed: {failed}."
        self.log(self.summary)

    @property
    def ok(self):
        return self.finished and all(step.state in ("done", "skipped") for step in self.steps)

    def short(self):
        """For the page: 'All ON done', 'All ON: AMPR_B failed', 'All ON: PSU_A failed, 3 not started'."""
        failed = [step.name for step in self.steps if step.state == "failed"]
        if failed:
            idle = sum(step.state == "not started" for step in self.steps)
            names = ", ".join(failed[:2]) + (f" +{len(failed) - 2}" if len(failed) > 2 else "")
            return f"{self.word}: {names} failed" + (f", {idle} not started" if idle else "")
        if any(step.state == "cancelled" for step in self.steps):
            return f"{self.word} cancelled"
        return f"{self.word} done"


# ---------------------------------------------------------------------------------------------------- pressure interlock
SUPPLY_KINDS = ("ampr", "psu", "amx", "esi")  # What the interlock turns OFF, and does not let start.
# Two limits (user, 2026-12-02), because the funnels always run above 1e-2. Normal pressures (TPG366 histories of
# 2026-09-25 to 11-19, 152 h): funnels 0.37 to 0.38 mbar (±1.3 %), Q1 6.7e-3, Q2 1e-5, Q3 5e-4, Q4 2e-6 mbar.
# - Q1 to Q4: 1e-2 (the user's). Q1 runs at two thirds of it. Order of magnitude: in N2 no DC discharge sustains itself
#   below about 0.17 mbar·cm (Paschen, textbook constants), i.e. 1.1e-2 mbar over 15 cm. The real gaps are not known
#   here, and an RF discharge does not follow that curve.
# - Funnels: 1 mbar, 2.6 times their normal pressure. An anomaly limit (lost pump, open inlet), NOT a discharge limit:
#   their geometry and RF amplitude are not known here. On 2026-10-05 they read 3.6 and 3.1 mbar with Q1 at 4.5e-2
#   (16 s recorded, pump-down or leak): both limits would have tripped.
PRESSURE_LIMIT = 1e-2  # mbar, TPG366 inputs 3 to 6: Q1 to Q4.
FUNNEL_LIMIT = 1.0  # mbar, TPG366 inputs 1 and 2: the funnels.
PRESSURE_GAUGES = (3, 4, 5, 6)
FUNNEL_GAUGES = (1, 2)


def supplies(devices):
    """The devices the interlock protects: ESI, AMX, PSU, AMPR (those with an ON button)."""
    return [d for d in managed(devices, False) if kind(d.name) in SUPPLY_KINDS]


def limits(pressure_limit, funnel_limit):
    """{TPG366 input: limit in mbar}; a limit of 0 (or less, or not a number) does not watch its gauges."""
    found = {}
    for numbers, value in ((FUNNEL_GAUGES, finite(funnel_limit)), (PRESSURE_GAUGES, finite(pressure_limit))):
        if value is not None and value > 0:
            found.update(dict.fromkeys(numbers, value))
    return found


@dataclass(frozen=True)
class Gauge:
    """One TPG366 input as its channel reports it. ``unknown``: no valid reading (OFF, error, not connected, stale)."""

    number: int
    limit: float
    state: str = "unknown"  # ok, over (gauge overrange), under (underrange), unknown
    value: float | None = None
    status: str = ""

    def above(self):
        return self.state == "over" or (self.state == "ok" and self.value is not None and self.value > self.limit)

    def text(self):
        if self.state == "ok":
            return pressure(self.value)
        return {"over": "over range", "under": "under range"}.get(self.state, self.status or "no reading")


def read_gauges(tpg, watched, fresh=True):
    """The TPG366 inputs of ``watched`` ({input: limit}); all unknown when the TPG366 is not read (``fresh`` False:
    stale). A gauge over range is above any limit, one under range below."""
    channels = {}
    for channel in (tpg.getChannels() if tpg is not None else ()):
        channels.setdefault(getattr(channel, "input", None), channel)
    live = tpg is not None and connected(tpg) and fresh
    gauges = []
    for number, limit in watched.items():
        channel = channels.get(number)
        status = str(getattr(channel, "status", "") or "").strip()
        if channel is None or not live:
            gauges.append(Gauge(number, limit, status=status or "no reading"))
            continue
        value = finite(channel.value)
        if status.lower() == "overrange":
            gauges.append(Gauge(number, limit, "over", status=status))
        elif status.lower() == "underrange":
            gauges.append(Gauge(number, limit, "under", status=status))
        elif status.upper() in ("OK", "") and value is not None:
            gauges.append(Gauge(number, limit, "ok", value, status))
        else:
            gauges.append(Gauge(number, limit, status=status or "no reading"))
    return gauges


class Interlock:
    """Above its limit for TRIP_S: tripped, the supplies are turned OFF and may not start. Back below on every
    watched gauge for RELEASE_S: released; nothing restarts by itself. A pressure that cannot be read neither trips
    nor releases: it is shown, and a start is refused only while a reading says the pressure is too high."""

    TRIP_S = 3.0  # And at least 1.5 TPG366 intervals: one bad sample never trips.
    RELEASE_S = 3.0
    STALE_S = 15.0  # No new TPG366 sample for this long (or 5 of its intervals): its values are not a reading.

    def __init__(self):
        self.titles = {}  # TPG366 input → chamber, from the cards.
        self._values, self._values_at = None, None
        self.clear()

    def clear(self):
        self.tripped = False
        self.cause = ""
        self._above_since = self._below_since = None

    def title(self, number):
        """The chamber of a TPG366 input ('Q1'), or 'P3' when no card names it."""
        return self.titles.get(number) or f"P{number}"

    def detail(self, number):
        """For tooltips: 'Q1 (P3)'."""
        name = self.titles.get(number)
        return f"{name} (P{number})" if name else f"P{number}"

    def fresh(self, tpg, now):
        """False when the TPG366 plugin has had no new sample for too long (its values then mean nothing)."""
        controller = getattr(tpg, "controller", None)
        values = getattr(controller, "values", None)
        if values is None:
            return True
        if values is not self._values:
            self._values, self._values_at = values, now
        interval = finite(getattr(controller, "interval_s", None)) or 1.0
        return now - self._values_at <= max(self.STALE_S, 5 * interval)

    def update(self, now, gauges, interval=1.0):
        """One refresh: '' or the change, 'tripped' or 'released'. ``interval``: the TPG366's reading interval."""
        above = [g for g in gauges if g.above()]
        if above:
            self._below_since = None
            if self._above_since is None:
                self._above_since = now
            if not self.tripped and now - self._above_since >= max(self.TRIP_S, 1.5 * interval):
                self.tripped, self.cause = True, self.describe(above)
                return "tripped"
            return ""
        self._above_since = None
        if self.tripped:
            if any(g.state == "unknown" for g in gauges):
                self._below_since = None  # No proof that it is below: the supplies stay refused.
                return ""
            if self._below_since is None:
                self._below_since = now
            if now - self._below_since >= self.RELEASE_S:
                self.clear()
                return "released"
        return ""

    def describe(self, gauges, values=True, most=2):
        """'Q1 2.0e-2 mbar' ('Q1' without ``values``), the first ``most`` gauges, then '+n'."""
        words = [f"{self.title(g.number)} {g.text()}" if values else self.title(g.number) for g in gauges[:most]]
        return ", ".join(words) + (f" +{len(gauges) - most}" if len(gauges) > most else "")

    def refusal(self, gauges):
        """Why a supply must not start now, '' when it may: short, it is printed as 'ON refused: …'."""
        above = [g for g in gauges if g.above()]
        if above:
            return f"pressure high ({self.describe(above)})"
        if self.tripped:
            if any(g.state == "unknown" for g in gauges):
                return "interlock tripped, no pressure reading"
            return f"interlock tripped, pressure normal for less than {self.RELEASE_S:.0f} s"
        return ""

    def checked(self, gauges):
        """What a start was allowed on, for the log: 'pressure OK', 'pressure OK (Q2 not read)'."""
        if not gauges:
            return "no pressure watched (Settings)"
        missing = [g for g in gauges if g.state == "unknown"]
        if len(missing) == len(gauges):
            return "no pressure reading"
        return "pressure OK" + (f" ({self.describe(missing, values=False)} not read)" if missing else "")

    @staticmethod
    def unread(gauges):
        """True while no watched gauge has a reading (the TPG366 is OFF, connecting, or not read yet)."""
        return bool(gauges) and all(g.state == "unknown" for g in gauges)

    def state(self, gauges):
        """(light, words, tooltip) of the interlock for the page: a few words, the readings in the tooltip."""
        above = [g for g in gauges if g.above()]
        tip = self.readings(gauges)
        if above:
            return "fault", f"Pressure high: {self.describe(above)}", tip + ("\nSupplies OFF; their start is refused." if self.tripped else "")
        if self.tripped:
            return "fault", "Interlock tripped", f"{tip}\nTripped on {self.cause}. Supplies refused until the pressure is normal for {self.RELEASE_S:.0f} s."
        if not gauges:
            return "busy", "No pressure watched", "Both thresholds are 0 in Settings → Overview."
        unknown = [g for g in gauges if g.state == "unknown"]
        if len(unknown) == len(gauges):
            return "busy", "No pressure reading", f"{tip}\nThe TPG366 is not read: the interlock protects nothing."
        if unknown:
            return "busy", f"Not read: {self.describe(unknown, values=False)}", tip
        return "ok", "Pressure OK", tip

    def readings(self, gauges):
        """Tooltip: one line per gauge, 'Q1 (P3)  6.7e-3 mbar  (limit 1.0e-2)'."""
        return "\n".join(f"{self.detail(g.number)}: {g.text()} (limit {pressure(g.limit)})" for g in gauges)


class StartGuard:
    """Refuses the start of a supply while ``refusal()`` says so, at the plugin's public ``setOn`` (its ON button, the
    button of its tab, All ON, Transmission's bring-up all end there). An OFF always goes through, as does a crash
    resume, which only reconnects (the interlock then turns the supply OFF if the pressure is too high). ``allowed``
    is told of every start that goes through, so that the log shows the readings checked. ``remove`` gives every
    device its own ``setOn`` back."""

    def __init__(self, refusal, refused, allowed=None):
        self.refusal, self.refused, self.allowed = refusal, refused, allowed
        self._guarded = []  # (device, wrapper)

    def install(self, device):
        wrapped = device.__dict__.get("setOn")
        if any(d is device and w is wrapped for d, w in self._guarded):
            return
        original = device.setOn

        def guarded(on=None, *args, **kwargs):
            # A click has already toggled the button (setOn(None)); an explicit ON of a device already ON is no start.
            starting = is_on(device) if on is None else bool(on) and not is_on(device)
            if starting and not _flag(getattr(device, "controller", None), "resume_session"):
                reason = self.refusal(device)
                if reason:
                    self._back_off(device)
                    return self.refused(device, reason)
                if callable(self.allowed):
                    try:
                        self.allowed(device)
                    except Exception:  # noqa: BLE001 - a log line never stops a start
                        pass
            return original(on, *args, **kwargs)

        device.setOn = guarded
        self._guarded.append((device, guarded))

    @staticmethod
    def _back_off(device):
        """The button was toggled by the click: show the device OFF again, without any command."""
        action = getattr(device, "onAction", None)
        if action is not None and action.state:
            action.state = False  # StateAction: the setter only redraws the icon; only triggered sends commands.
        sync = getattr(device, "_sync_local_on_action", None)
        if callable(sync):
            sync()

    def remove(self):
        for device, wrapper in self._guarded:
            if device.__dict__.get("setOn") is wrapper:
                del device.setOn
        self._guarded = []


# ---------------------------------------------------------------------------------------------------- channels
def address(channel):
    """The output a channel stands for (device, module, channel), unchanged by a rename; None when unknown."""
    try:
        device = channel.getDevice().name
    except Exception:  # noqa: BLE001 - a channel without its device
        return None

    def number(method):
        function = getattr(channel, method, None)
        try:
            return int(function()) if callable(function) else None
        except Exception:  # noqa: BLE001
            return None

    module, output = number("module_address"), number("channel_number")
    if module is not None and output is not None:
        return f"{device} M{module} CH{output}"  # As MScan writes an AMPR output.
    if output is not None:
        return f"{device} CH{output}"
    if module is not None:
        function = getattr(channel, "function", "")
        return f"{device} M{module}" + (f" {function}" if isinstance(function, str) and function else "")
    gauge = getattr(channel, "input", None)
    if isinstance(gauge, (int, np.integer)) and not isinstance(gauge, bool):
        return f"{device} input {int(gauge)}"
    return None


class Resolver:
    """Finds the channels the layout names; a name seen once is then followed by its output address."""

    def __init__(self, bindings=None):
        self.bindings = dict(bindings or {})
        self.changed = False
        self.channels, self.by_name, self.by_address = [], {}, {}

    def index(self, channels):
        self.channels = [c for c in channels if getattr(c, "real", True)]
        self.by_name, self.by_address = {}, None  # Addresses of all channels only when a name has moved.
        for channel in self.channels:
            self.by_name.setdefault(str(channel.name).strip().lower(), []).append(channel)

    def _addresses(self):
        if self.by_address is None:
            self.by_address = {}
            for channel in self.channels:
                where = address(channel)
                if where:
                    self.by_address.setdefault(where, channel)
        return self.by_address

    def find(self, name):
        bound = self.bindings.get(name)
        found = self.by_name.get(str(name).strip().lower(), [])
        if len(found) == 1 and (not bound or address(found[0]) == bound):
            channel = found[0]  # The usual case: the name is still on its output.
        elif bound and bound in self._addresses():
            return self.by_address[bound]  # Renamed: followed by its output; never the new holder of the name.
        elif len(found) == 1:
            channel = found[0]  # Its output is gone (rewired): the name is followed to its new output.
        else:
            return None
        where = address(channel)
        if where and bound != where:
            self.bindings[name] = where
            self.changed = True
        return channel


def finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def device_of(channel):
    try:
        return channel.getDevice()
    except Exception:  # noqa: BLE001
        return None


def output_off(channel):
    """A supply output reported OFF: its readback is then NaN and would not show it."""
    state = getattr(channel, "output_state", None)
    return isinstance(state, str) and state.strip().upper() == "OFF"


def reading(channel):
    """The value the device reads back (monitor, or the value of a measured channel); None when not connected."""
    device = device_of(channel)
    if device is None or not connected(device) or output_off(channel):
        return None
    return finite(channel.monitor if getattr(channel, "useMonitors", False) else channel.value)


def setpoint(channel):
    """The value asked of a supply (AMPR, PSU) for a channel that also has a readback; None for a measurement."""
    device = device_of(channel)
    if not getattr(channel, "useMonitors", False) or kind(getattr(device, "name", "")) not in ("ampr", "psu"):
        return None
    return finite(channel.value)


# ---------------------------------------------------------------------------------------------------- formats
SCALES = {"A": 1.0, "mA": 1e-3, "µA": 1e-6, "nA": 1e-9, "pA": 1e-12, "fA": 1e-15}


def volts(value):
    return "—" if value is None else f"{value:.1f} V"


def current(value):
    """A current with its SI prefix, three digits: 32.3 nA, 412 pA."""
    if value is None:
        return "—"
    if value == 0:
        return "0 A"
    for unit, scale in SCALES.items():
        if abs(value) >= scale * 0.9995 or unit == "fA":
            number = value / scale
            digits = 0 if abs(number) >= 99.95 else 1 if abs(number) >= 9.995 else 2
            return f"{number:.{digits}f} {unit}"
    return f"{value:g} A"


def _window_text(low, high):
    """window 30–60 nA."""
    unit = current(high).split()[-1]
    return f"window {low / SCALES[unit]:g}–{high / SCALES[unit]:g} {unit}"


def pressure(value):
    """1.2e-3 mbar."""
    if value is None or value <= 0:
        return "—" if value is None else f"{value:g} mbar"
    exponent = math.floor(math.log10(value))
    mantissa = value / 10 ** exponent
    if round(mantissa, 1) >= 10:
        mantissa, exponent = mantissa / 10, exponent + 1
    return f"{mantissa:.1f}e{exponent:+d} mbar"


def kilohertz(value):
    return "—" if value is None else f"{value:.1f} kHz"


def celsius(value):
    return "—" if value is None else f"{value:.0f} °C"


# ---------------------------------------------------------------------------------------------------- cards
@dataclass
class RowView:
    label: str
    text: str = "—"
    small: str = ""
    tooltip: str = ""
    main: bool = False
    warn: bool = False
    trend: float | None = None  # The value plotted by a trend row.


@dataclass
class CardView:
    title: str
    pressure: str = ""
    pressure_tip: str = ""
    owner: str = ""  # MScan when it scans this quadrupole.
    rows: list = field(default_factory=list)


def check_layout(layout):
    """The layout of Overview.json, or ValueError: cards with a title and rows of a known kind."""
    cards = []
    for card in layout:
        if not isinstance(card, dict) or not isinstance(card.get("title"), str) or not isinstance(card.get("rows"), (list, tuple)):
            raise ValueError(f"a card needs a title and rows: {card!r}")
        for row in card["rows"]:
            if not isinstance(row, dict) or not isinstance(row.get("label"), str) or not any(k in row for k in ROW_KINDS):
                raise ValueError(f"{card['title']}: a row needs a label and one of {', '.join(ROW_KINDS)}: {row!r}")
        cards.append(card)
    if not cards:
        raise ValueError("no card")
    return tuple(cards)


class Board:
    """What the cards show, from the Explorer devices and channels; read-only."""

    def __init__(self, layout=DEFAULT_LAYOUT, bindings=None):
        self.layout = check_layout(layout)
        self.resolver = Resolver(bindings)
        self.devices = {}

    def update(self, devices, channels):
        self.devices = {getattr(d, "name", ""): d for d in devices}
        self.resolver.index(channels)

    def cards(self, quadrupole_owner=None):
        """``quadrupole_owner``: (quadrupole name, 'MScan scan' or 'MScan map') while MScan runs one."""
        views = []
        for card in self.layout:
            view = CardView(card["title"])
            if card.get("pressure") is not None:
                view.pressure, view.pressure_tip = self._pressure(card["pressure"])
            if quadrupole_owner and card.get("quadrupole") == quadrupole_owner[0]:
                view.owner = quadrupole_owner[1]
            for row in card["rows"]:
                try:
                    view.rows.append(self._row(row))
                except Exception as exc:  # noqa: BLE001 - one row never hides the others
                    view.rows.append(RowView(row.get("label", "?"), "—", tooltip=f"Not available: {exc}"))
            views.append(view)
        return views

    # -- rows
    def _row(self, row):
        view = RowView(row["label"], main=bool(row.get("main")))
        if "channel" in row:
            self._channel_row(view, row)
        elif "rf" in row:
            self._rf_row(view, *row["rf"])
        elif "frequency" in row:
            self._frequency_row(view, row["frequency"])
        elif "rods" in row:
            self._rods_row(view, row["rods"])
        elif "pair" in row:
            self._pair_row(view, row["pair"])
        return view

    def _missing(self, view, name):
        view.text, view.tooltip = "—", f"{name}: not found (plugin not loaded, or no such channel)"

    def _named(self, view, name, channel):
        renamed = f" (now named {channel.name})" if str(channel.name).strip().lower() != str(name).strip().lower() else ""
        where = address(channel)
        view.tooltip = f"{name}{renamed}" + (f" — {where}" if where else "")

    def _channel_row(self, view, row):
        name = row["channel"]
        channel = self.resolver.find(name)
        if channel is None:
            return self._missing(view, name)
        self._named(view, name, channel)
        device = device_of(channel)
        unit = str(getattr(channel, "unit", "") or "")
        measured = callable(getattr(channel, "is_current_channel", None)) and channel.is_current_channel()
        if getattr(device, "name", "") == "ESI" and callable(getattr(channel, "is_heat_channel", None)) and not measured:
            return self._esi_row(view, channel, device)
        value = reading(channel)
        if unit == "A":
            view.text = current(value)
            window = row.get("window_a")
            if window and value is not None:
                low, high = window
                inside = low <= abs(value) <= high
                view.warn = not inside
                view.small = _window_text(low, high) + ("" if inside else (" · below" if abs(value) < low else " · above"))
            elif window:
                view.small = _window_text(*window)
        else:
            view.text = volts(value) if unit in ("V", "") else ("—" if value is None else f"{value:.3g} {unit}")
        asked = setpoint(channel)
        if asked is not None and (value is None or abs(asked - value) >= 0.05):
            view.small = (view.small + " · " if view.small else "") + f"set {asked:.1f}"
        if output_off(channel):
            view.small = (view.small + " · " if view.small else "") + "output OFF"
        if not connected(device):
            view.small = (view.small + " · " if view.small else "") + f"{device.name} {light(device)[1]}"
        if row.get("trend"):
            view.trend = value

    def _esi_row(self, view, channel, device):
        """ESI HV: the electrospray connector's ADC readback; heater: its target. Each with its selection."""
        selected = bool(getattr(channel, "enabled", False))
        target = finite(channel.value)
        if channel.is_heat_channel():
            view.text = celsius(target)
            view.small = "set · " + ("selected" if selected else "deselected")
            return
        readback = None
        controller = getattr(device, "controller", None)
        module = getattr(channel, "module_address", None)
        if connected(device) and callable(module):
            entry = (getattr(controller, "adc_readback", {}) or {}).get(module())
            if isinstance(entry, dict) and entry.get("state") == "ok":
                readback = finite(entry.get("value"))
        view.text = volts(readback)
        view.small = ("ON" if selected else "OFF") + ("" if target is None else f" · set {target:.0f} V")
        if not connected(device):
            view.small += f" · ESI {light(device)[1]}"

    def _device(self, name):
        return self.devices.get(name)

    def _rf_row(self, view, amx_name, pair):
        amx = self._device(amx_name)
        if amx is None:
            return self._missing(view, amx_name)
        link = PAIR_LINKS.get(pair)
        psu_name = str(getattr(amx, link, "None") or "None") if link else "None"
        psu = self._device(psu_name)
        if psu is None:
            view.tooltip = f"{amx_name} {pair}: no PSU linked in its Settings" if psu_name in ("", "None") else \
                f"{amx_name} {pair}: {psu_name} not loaded"
            return
        rails = {}
        for channel in psu.getChannels():
            number = getattr(channel, "channel_number", None)
            if getattr(channel, "real", True) and callable(number) and number() in (0, 1):
                rails[number()] = channel
        if set(rails) != {0, 1}:
            view.tooltip = f"{psu_name}: CH0 or CH1 missing"
            return
        values = [reading(rails[n]) for n in (0, 1)]
        asked = [setpoint(rails[n]) for n in (0, 1)]
        if None not in values:
            view.text = volts((abs(values[0]) + abs(values[1])) / 2)
        if any(output_off(rails[n]) for n in (0, 1)):
            view.small = "output OFF"
        elif None not in asked and (None in values or abs((abs(asked[0]) + abs(asked[1])) / 2 - (abs(values[0]) + abs(values[1])) / 2) >= 0.05):
            view.small = f"set {(abs(asked[0]) + abs(asked[1])) / 2:.1f}"
        if not connected(psu):
            view.small = (view.small + " · " if view.small else "") + f"{psu_name} {light(psu)[1]}"
        view.tooltip = (f"{amx_name} {pair} → {psu_name}: CH0 {volts(values[0])}, CH1 {volts(values[1])}"
                        f"; {amx_name} {light(amx)[1]}")

    def _frequency_row(self, view, amx_name):
        amx = self._device(amx_name)
        if amx is None:
            return self._missing(view, amx_name)
        asked = finite(getattr(amx, "frequency_khz", None))
        running = is_on(amx) and connected(amx)
        view.text = kilohertz(asked if running else None)
        if not running:
            view.small = ("" if asked is None else f"set {asked:.1f} · ") + f"{amx_name} {light(amx)[1]}"
        view.tooltip = f"{amx_name} frequency"

    def _rods_row(self, view, names):
        rods = [self.resolver.find(name) for name in names]
        if None in rods:
            return self._missing(view, names[rods.index(None)])
        values = [reading(rod) for rod in rods]
        if None not in values:
            x, u = (values[0] + values[1]) / 2, (values[0] - values[1]) / 2
            view.text = f"x {x:.1f}  U {u:.1f}"
        view.tooltip = (f"x = mean, U = half difference of {rods[0].name} ({volts(values[0])}) and "
                        f"{rods[1].name} ({volts(values[1])})")
        device = device_of(rods[0])
        if not connected(device):
            view.small = f"{device.name} {light(device)[1]}"

    def _pair_row(self, view, names):
        channels = [self.resolver.find(name) for name in names]
        if None in channels:
            return self._missing(view, names[channels.index(None)])
        values = [reading(channel) for channel in channels]
        view.text = " / ".join("—" if v is None else f"{v:.0f}" for v in values) + ("" if None in values else " V")
        view.tooltip = ", ".join(f"{c.name} {volts(v)}" for c, v in zip(channels, values))
        device = device_of(channels[0])
        if not connected(device):
            view.small = f"{device.name} {light(device)[1]}"

    def _pressure(self, number):
        tpg = self._device(PRESSURE_DEVICE)
        if tpg is None:
            return "", f"P{number}: {PRESSURE_DEVICE} not loaded"
        for channel in tpg.getChannels():
            if getattr(channel, "input", None) == number:
                value = reading(channel)
                status = str(getattr(channel, "status", "") or "")
                tip = f"P{number} ({channel.name})" + (f": {status}" if status else "")
                if not connected(tpg):
                    tip += f"; {PRESSURE_DEVICE} {light(tpg)[1]}"
                return pressure(value), tip
        return "—", f"P{number}: no {PRESSURE_DEVICE} channel on input {number}"
