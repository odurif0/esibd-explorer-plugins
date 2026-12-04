"""Presets of the Overview (logic without Qt): save the setpoints of the cards, then load one after a look at the
differences.

User request (2026-11-22, v2): a saved set of the beamline's setpoints. A preset is a snapshot: the AMPR voltages and
the rails of each RF output that the cards show, and the complete timing of the AMX (frequency, pulse widths, pulsers
enabled). It never holds a current limit, the ESI HV or heater, limits, names or equations, and a load turns nothing ON. Loading
writes the operator's own way, through the channels of the device plugins, so each plugin keeps its ramps, limits and
OFF logic. Outputs are stored by address (device and output), never by name. Measured values are kept as a reference,
never applied.
SPDX-License-Identifier: MIT
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import time

from . import _overview as ov

FORMAT = 1
VOLTS = 0.005  # Two voltages closer than this are the same setpoint.
RAIL_VOLTS = 0.051  # PSU rails are rounded to 0.05 V.
WIDTH_US = 1e-6
KHZ = 1e-6
NAME = re.compile(r"[\w .,()+\-]{1,60}")
# Controller flags of a setpoint being applied by the plugin's own worker: PSU, then AMX frequency and pulsers.
APPLYING = ("_manual_apply_active", "_manual_apply_worker_running", "_global_apply_pending",
            "_global_apply_worker_running", "_channel_apply_worker_running")


def check_name(name):
    """The preset's name, usable as a file name; ValueError otherwise."""
    name = str(name).strip()
    if not NAME.fullmatch(name) or name.startswith(".") or name.endswith((".", " ")):
        raise ValueError("Use 1 to 60 letters, digits, spaces or . , ( ) + - _ (no leading dot).")
    return name


@dataclass
class Output:
    """One setpoint of a card: an AMPR voltage or one rail of an RF output."""

    address: str
    label: str
    name: str
    channel: object
    device: object
    tolerance: float = VOLTS

    @property
    def value(self):
        return ov.finite(self.channel.value)


def outputs(board):
    """The outputs of the cards that a preset holds, in beam order, one per address."""
    found, seen = [], set()

    def add(card, label, channel, tolerance=VOLTS):
        where = ov.address(channel)
        if where is None or where in seen:
            return
        seen.add(where)
        found.append(Output(where, f"{card['title']} {label}", str(channel.name), channel, ov.device_of(channel), tolerance))

    for card in board.layout:
        for row in card["rows"]:
            names = []
            if "channel" in row:
                names = [(row["label"], row["channel"])]
            elif "rods" in row:
                names = [(f"{row['label']} rod {n}", name) for n, name in enumerate(row["rods"], 1)]
            elif "pair" in row:
                names = [(f"{row['label']} {n}", name) for n, name in enumerate(row["pair"], 1)]
            elif "rf" in row:
                for number, rail in enumerate(rails(board, *row["rf"])):
                    add(card, f"RF CH{number}", rail, RAIL_VOLTS)
            for label, name in names:
                channel = board.resolver.find(name)
                device = ov.device_of(channel) if channel is not None else None
                if device is not None and ov.kind(device.name) == "ampr":
                    add(card, label, channel)
    return found


def rails(board, amx_name, pair):
    """The two PSU channels an AMX output switches between (CH0, CH1), or () when not linked."""
    amx = board.devices.get(amx_name)
    link = ov.PAIR_LINKS.get(pair)
    psu = board.devices.get(str(getattr(amx, link, "None") or "None")) if amx is not None and link else None
    if psu is None:
        return ()
    found = {}
    for channel in psu.getChannels():
        number = getattr(channel, "channel_number", None)
        if getattr(channel, "real", True) and callable(number) and number() in (0, 1):
            found[number()] = channel
    return tuple(found[n] for n in (0, 1)) if set(found) == {0, 1} else ()


def amx_devices(board):
    """The AMX devices named on the cards (the RF rows), each once."""
    names = dict.fromkeys(row["rf"][0] for card in board.layout for row in card["rows"] if "rf" in row)
    names.update(dict.fromkeys(row["frequency"] for card in board.layout for row in card["rows"] if "frequency" in row))
    return [board.devices[name] for name in names if name in board.devices]


def timing(amx):
    """The complete timing of an AMX: frequency, and each pulser's width and state (by pulser number)."""
    pulsers = []
    for channel in amx.getChannels():
        number = getattr(channel, "pulser_number", None)
        value = ov.finite(channel.value)
        if getattr(channel, "real", True) and callable(number) and value is not None:
            pulsers.append({"pulser": int(number()), "name": str(channel.name), "width_us": value,
                            "enabled": bool(getattr(channel, "enabled", False))})
    return {"device": amx.name, "frequency_khz": ov.finite(getattr(amx, "frequency_khz", None)),
            "pulsers": sorted(pulsers, key=lambda p: p["pulser"])}


def reference(board):
    """Pressures, detector and spray current at the time of saving: a record, never applied."""
    found = {}
    for card in board.layout:
        for row in card["rows"]:
            if "channel" in row:
                channel = board.resolver.find(row["channel"])
                device = ov.device_of(channel) if channel is not None else None
                if device is not None and ov.kind(device.name) in ("dmmr", "esi"):
                    value = ov.reading(channel)
                    if value is not None:
                        found[row["channel"]] = value
    tpg = board.devices.get(ov.PRESSURE_DEVICE)
    for channel in tpg.getChannels() if tpg is not None else ():
        number, value = getattr(channel, "input", None), ov.reading(channel)
        if number is not None and value is not None:
            found[f"P{int(number)}"] = value
    return found


def capture(board, name, comment="", version=""):
    """A preset of what the outputs are set to now."""
    missing = [output.label for output in outputs(board) if output.value is None]
    if missing:
        raise ValueError(f"No setpoint on {', '.join(missing)}: nothing saved.")
    return {"format": FORMAT, "name": check_name(name), "comment": str(comment).strip(),
            "saved": time.strftime("%Y-%m-%d %H:%M"), "overview_version": version,
            "outputs": [{"address": o.address, "label": o.label, "name": o.name, "value": o.value}
                        for o in outputs(board)],
            "amx": [timing(amx) for amx in amx_devices(board)], "reference": reference(board)}


def read(path):
    """The preset of a file; ValueError when it is not one."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            raise ValueError(f"format {data.get('format') if isinstance(data, dict) else None!r} is not {FORMAT}")
        for entry in data["outputs"]:
            float(entry["value"])
            str(entry["address"])
        for entry in data["amx"]:
            str(entry["device"])
        return data
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{Path(path).name} is not a preset: {exc}") from exc


def write(path, preset):
    """Atomic."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(preset, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def stored(folder):
    """Names of the presets in a folder, newest first."""
    try:
        files = sorted(Path(folder).glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return []
    return [p.stem for p in files]


# ---------------------------------------------------------------------------------------------------- differences
@dataclass
class Change:
    """One setpoint to write. ``apply`` does it, through the device's own channel."""

    label: str
    address: str
    current: float | None
    target: float
    device: object
    channel: object = None
    tolerance: float = VOLTS
    unit: str = "V"
    note: str = ""
    state: str = "waiting"  # waiting, done, refused, failed
    stage: int = 0  # A device's changes of stage 1 are written once those of stage 0 are applied.
    again: bool = False  # Equal to the preset now, written again because another change moves it.

    def write(self):
        self.channel.value = self.target

    def reached(self):
        value = ov.finite(self.channel.value)
        return value is not None and abs(value - self.target) <= self.tolerance

    def accepts(self):
        """'' when the device's own limits allow it."""
        low, high = ov.finite(getattr(self.channel, "min", None)), ov.finite(getattr(self.channel, "max", None))
        if low is not None and self.target < low - 1e-9 or high is not None and self.target > high + 1e-9:
            return f"{self.target:g} {self.unit} outside {low:g} to {high:g} {self.unit}"
        return ""


@dataclass
class FrequencyChange(Change):
    """The AMX frequency, through its own setting: the AMX keeps its duty and rounds to an even period."""

    def write(self):
        self.device.frequency_khz = self.target

    def reached(self):
        value = ov.finite(getattr(self.device, "frequency_khz", None))
        # Rounded by the AMX to an even period of its 100 MHz clock: half a step is f/1e5 (f in kHz) of the frequency.
        return value is not None and abs(value - self.target) <= self.target * max(0.001, 1.1 * self.target / 1e5)

    def accepts(self):
        return "" if 0.001 <= self.target <= 10000.0 else f"{self.target:g} kHz outside 0.001 to 10000 kHz"


@dataclass
class PulserChange(Change):
    """One pulser: its width and whether it is enabled."""

    enabled: bool = True

    def write(self):
        if abs((ov.finite(self.channel.value) or 0.0) - self.target) > WIDTH_US:
            self.channel.value = self.target
        if bool(getattr(self.channel, "enabled", False)) != self.enabled:
            self.channel.enabled = self.enabled

    def reached(self):
        value = ov.finite(self.channel.value)
        return (value is not None and abs(value - self.target) <= 0.02 * max(self.target, 1.0)  # Rounded by the AMX.
                and bool(getattr(self.channel, "enabled", False)) == self.enabled)


@dataclass
class Difference:
    """What loading a preset would change."""

    changes: list = field(default_factory=list)
    missing: list = field(default_factory=list)  # Addresses of the preset that do not exist now.
    extra: list = field(default_factory=list)  # Outputs of the cards the preset does not hold: left as they are.
    ignored: list = field(default_factory=list)  # (label, why) not applied, e.g. an AMX that is OFF.

    @property
    def problems(self):
        return [f"{c.label}: {c.accepts()}" for c in self.changes if c.accepts()]


def by_equation(channel):
    """Explorer evaluates an inactive channel that has an equation: a value written to it would not last."""
    return not bool(getattr(channel, "active", True)) and bool(str(getattr(channel, "equation", "") or "").strip())


def not_writable(output):
    """Why an output is left as it is, '' when it may be written. An AMPR that is OFF ramps to its setpoints at its next
    ON; a PSU proposes what it last held instead, so its rails are only written while it is ON."""
    if by_equation(output.channel):
        return "it follows an equation"
    if ov.kind(output.device.name) == "psu" and not (ov.is_on(output.device) and ov.connected(output.device)):
        return f"{output.device.name} is {ov.light(output.device)[1]}: its rails are only written while it is ON"
    return ""


def difference(preset, board):
    """The changes from the present setpoints to the preset, and what the two do not share."""
    result = Difference()
    now = {o.address: o for o in outputs(board)}
    for entry in preset["outputs"]:
        output = now.get(entry["address"])
        if output is None:
            result.missing.append(f"{entry.get('label') or entry.get('name')} ({entry['address']})")
            continue
        value, target = output.value, float(entry["value"])
        if value is None or abs(value - target) > output.tolerance:
            why = not_writable(output)
            if why:
                result.ignored.append((output.label, why))
            else:
                result.changes.append(Change(output.label, output.address, value, target, output.device, output.channel,
                                             output.tolerance))
    held = {entry["address"] for entry in preset["outputs"]}
    result.extra = [o.label for o in now.values() if o.address not in held]
    devices = {amx.name: amx for amx in amx_devices(board)}
    for entry in preset["amx"]:
        amx = devices.get(entry["device"])
        if amx is None:
            result.missing.append(f"AMX timing ({entry['device']})")
            continue
        current = timing(amx)
        changes = []
        target = ov.finite(entry.get("frequency_khz"))
        if target and current["frequency_khz"] and abs(current["frequency_khz"] - target) > KHZ * target:
            changes.append(FrequencyChange(f"{amx.name} frequency", amx.name, current["frequency_khz"], target, amx,
                                           unit="kHz", tolerance=KHZ * target))
        # The AMX rescales the widths of its pulsers when its frequency changes (they keep their duty): all of them are
        # written again, once the frequency is applied, even those equal to the preset now.
        retimed = bool(changes)
        by_number = {p.pulser_number(): p for p in amx.getChannels() if callable(getattr(p, "pulser_number", None))}
        before = {p["pulser"]: p for p in current["pulsers"]}
        for pulser in entry["pulsers"]:
            channel, present = by_number.get(pulser["pulser"]), before.get(pulser["pulser"])
            if channel is None or present is None:
                result.missing.append(f"{amx.name} pulser {pulser['pulser']}")
                continue
            differs = (abs(present["width_us"] - pulser["width_us"]) > WIDTH_US * 10
                       or present["enabled"] != pulser["enabled"])
            if differs or retimed:
                changes.append(PulserChange(f"{amx.name} {pulser['name']} width/enabled", f"{amx.name} P{pulser['pulser']}",
                                            present["width_us"], float(pulser["width_us"]), amx, channel,
                                            unit="µs", enabled=bool(pulser["enabled"]), stage=1, again=not differs))
        if changes and not (ov.is_on(amx) and ov.connected(amx)):
            result.ignored.append((f"{amx.name} timing", f"{amx.name} is {ov.light(amx)[1]}: its timing is only written while it is ON"))
        else:
            result.changes.extend(changes)
    return result


def modified(preset, board):
    """How many setpoints differ from a loaded preset (for '<name> · modified (n)')."""
    return sum(not change.again for change in difference(preset, board).changes)


# ---------------------------------------------------------------------------------------------------- load
class Load:
    """Writes the changes of a Difference, device by device in beam order, never blocking (``tick``).

    Every limit is checked before the first write: one value the device refuses, and nothing is written. A busy device
    (ramp, transition, setpoint being applied) is waited for, 30 s at most, then its changes are reported as not
    written. Each write is checked: a value the plugin did not take is reported, and the rest goes on.
    """

    WAIT_S = 30.0
    SETTLE_S = 2.0  # Between two devices, for their plugin to apply.

    def __init__(self, difference, log=print):
        self.changes = list(difference.changes)
        self.missing, self.ignored = difference.missing, difference.ignored
        self.log = log
        self.groups = []
        for change in self.changes:
            last = self.groups[-1][-1] if self.groups else None
            if last is None or last.device is not change.device or last.stage != change.stage:
                self.groups.append([])
            self.groups[-1].append(change)
        problems = difference.problems
        self.group = 0
        self.started = None
        self.wrote_at = None
        self.finished = bool(problems) or not self.changes
        self.summary = ""
        if problems:
            self._refuse("; ".join(problems))
        elif not self.changes:
            self.summary = "Nothing to change."
            self.log(self.summary)

    def _refuse(self, reason):
        for change in self.changes:
            change.state = "refused"
        self.finished = True
        self.summary = f"Not loaded, nothing written: {reason}."
        self.log(self.summary)

    @property
    def ok(self):
        return self.finished and all(c.state in ("done",) for c in self.changes) and not self.ignored

    @property
    def pending(self):
        return [c for c in self.changes if c.state == "waiting"]

    @staticmethod
    def busy(device):
        controller = getattr(device, "controller", None)
        return bool(ov.busy(device)) or any(ov._flag(controller, flag) for flag in APPLYING)

    def tick(self, now):
        if self.finished:
            return
        if self.group >= len(self.groups):
            return self._finish()
        group = self.groups[self.group]
        if self.started is None:
            self.started = now
        device = group[0].device
        if self.wrote_at is None:
            if group[0].stage and any(c.device is device and not c.stage and c.state == "failed" for c in self.changes):
                for change in group:  # Widths of another frequency: never written without it.
                    change.state, change.note = "failed", f"{device.name}: its frequency was not taken"
                return self._next()
            if self.busy(device):
                if now - self.started > self.WAIT_S:
                    for change in group:
                        change.state, change.note = "failed", f"{device.name} busy for {self.WAIT_S:.0f} s: not written"
                    self._next()
                return
            for change in group:  # The two rails of an RF output: in the same instant.
                try:
                    change.write()
                except Exception as exc:  # noqa: BLE001 - reported; the other changes are still written
                    change.state, change.note = "failed", f"write failed: {exc}"
            self.wrote_at = now
            return
        if now - self.wrote_at < self.SETTLE_S or self.busy(device) and now - self.wrote_at < self.WAIT_S:
            return
        for change in group:
            if change.state != "waiting":
                continue
            if change.reached():
                change.state = "done"
            else:
                change.state, change.note = "failed", f"not taken by its plugin (now {change_value(change)})"
        self._next()

    def _next(self):
        for change in self.groups[self.group]:
            what = change.label + (f": {change.current:g} → " if change.current is not None else ": ") + f"{change.target:g} {change.unit}"
            self.log(f"Preset: {what}" + ("" if change.state == "done" else f" — {change.state}: {change.note}") + ".")
        self.group += 1
        self.started = self.wrote_at = None
        if self.group >= len(self.groups):
            self._finish()

    def cancel(self, reason):
        if self.finished:
            return
        for change in self.pending:
            change.state, change.note = "refused", reason
        self._finish(reason)

    def _finish(self, cancelled=""):
        self.finished = True
        parts = []
        for state, word in (("done", "applied"), ("failed", "failed"), ("refused", "not written")):
            labels = [c.label for c in self.changes if c.state == state]
            if labels:
                parts.append(f"{word}: {', '.join(labels)}")
        parts += [f"not applied: {label} ({why})" for label, why in self.ignored]
        self.summary = ("Preset " + ("cancelled (" + cancelled + ")" if cancelled else "loaded") + ". "
                        + "; ".join(parts) + "." if parts else "Preset loaded.")
        self.log(self.summary)


def change_value(change):
    value = ov.finite(change.channel.value) if change.channel is not None else None
    return "unknown" if value is None else f"{value:g} {change.unit}"
