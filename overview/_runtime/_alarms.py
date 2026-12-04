"""Alarms and change journal of the Overview (logic without Qt).

An alarm is a condition that lasted a few seconds (a lost serial reply, about four an hour on the CGC devices, raises
none). It stays listed, with its time, until it is acknowledged and over. The journal says which setpoint changed and
from what, once it has settled; scans, maps and Transmission move setpoints all the time, so nothing is said of them.
SPDX-License-Identifier: MIT
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time

from . import _overview as ov


@dataclass
class Alarm:
    key: str
    text: str
    when: str  # When it was raised, as shown.
    active: bool = True
    acknowledged: bool = False


@dataclass
class Alarms:
    """Conditions with their persistence; each alarm is raised once, then listed until acknowledged and over."""

    PERSIST_S = 5.0
    LISTED = 50
    since: dict = field(default_factory=dict)  # key → when the condition began (one that is over is forgotten).
    alarms: list = field(default_factory=list)

    def update(self, now, conditions, log=print):
        """One refresh. ``conditions``: {key: text} of everything that is wrong now."""
        for key in [key for key in self.since if key not in conditions]:
            del self.since[key]
        for key, text in conditions.items():
            self.since.setdefault(key, now)
            if now - self.since[key] < self.PERSIST_S:
                continue
            current = next((a for a in self.alarms if a.key == key), None)
            if current is None:
                self.alarms.insert(0, Alarm(key, text, time.strftime("%H:%M")))
                del self.alarms[self.LISTED:]
                log(f"Alarm: {text}.")
            else:
                if current.text != text:
                    current.text = text
                current.active = True
        for alarm in self.alarms:
            alarm.active = alarm.key in conditions
        self.alarms = [a for a in self.alarms if a.active or not a.acknowledged]

    def acknowledge(self):
        for alarm in self.alarms:
            alarm.acknowledged = True
        self.alarms = [a for a in self.alarms if a.active]

    @property
    def unacknowledged(self):
        return [a for a in self.alarms if not a.acknowledged]

    def lines(self):
        """Newest first, for the page: (text, light)."""
        found = []
        for alarm in self.alarms:
            state = "" if alarm.active else " (over)"
            if alarm.acknowledged:
                state += " (acknowledged)"
            found.append((f"{alarm.when} {alarm.text}{state}", "fault" if alarm.active else "busy"))
        return found


def device_faults(devices, sequence_running):
    """{key: text} of the devices whose plugin cannot confirm its state; none while a sequence moves them."""
    if sequence_running:
        return {}
    found = {}
    for device in ov.managed(devices):
        problem = ov.fault(device)
        if problem and not ov.busy(device):
            found[f"device {device.name}"] = f"{device.name}: {problem}"
    return found


def spray(board):
    """{key: text} when the ESI sprays with its current outside its window."""
    for card in board.layout:
        for row in card["rows"]:
            window = row.get("window_a")
            if not window:
                continue
            channel = board.resolver.find(row["channel"])
            hv = board.resolver.find(row["channel"].removesuffix("_I"))  # ESI_HV1_I: the spray of ESI_HV1.
            device = ov.device_of(channel) if channel is not None else None
            if device is None or hv is None or not ov.connected(device) or not getattr(hv, "enabled", False):
                continue
            value = ov.reading(channel)
            low, high = window
            if value is not None and not low <= abs(value) <= high:
                return {"spray": f"Spray {ov.current(value)} outside {ov.current(low)} to {ov.current(high)}"}
    return {}


def psu_limits(devices):
    """{key: text} of the PSU outputs whose current is at 90 % or more of the limit the operator set (read only)."""
    found = {}
    for device in devices:
        if ov.kind(device.name) != "psu" or not ov.connected(device):
            continue
        for channel in device.getChannels():
            if ov.output_off(channel):
                continue
            current = ov.finite(getattr(channel, "current_monitor", None))
            limit = ov.finite(getattr(channel, "current_set", None))
            if current is not None and limit is not None and limit > 0 and abs(current) >= 0.9 * limit:
                found[f"limit {device.name} {channel.name}"] = (f"{device.name} {channel.name}: current {current:g} at "
                                                                f"{100 * abs(current) / limit:.0f} % of its limit {limit:g}")
    return found


def sync(plugin):
    """{key: text} when the copy to the network has stopped."""
    state = getattr(plugin, "light_state", None)
    if not callable(state):
        return {}
    light, words = state()
    return {"sync": f"Sync: {words}"} if light == "fault" else {}


@dataclass
class Journal:
    """Says which setpoints of the cards changed, once settled; nothing while a scan, a map or Transmission runs."""

    SETTLE_S = 2.0
    seen: dict = field(default_factory=dict)  # address → last settled (label, value, unit)
    pending: dict = field(default_factory=dict)  # address → (value, since)

    def update(self, now, outputs, quiet=False, source="", log=print):
        """``outputs``: {address: (label, value, unit)}. Returns the lines written."""
        lines = []
        if quiet:
            self.seen, self.pending = dict(outputs), {}
            return lines
        for address, entry in outputs.items():
            label, value, unit = entry
            before = self.seen.get(address)
            if before is None or value is None:
                self.seen[address] = entry
                self.pending.pop(address, None)
                continue
            if abs(value - before[1]) <= 1e-9:
                self.pending.pop(address, None)
                continue
            since = self.pending.get(address)
            if since is None or since[0] != value:
                self.pending[address] = (value, now)
                continue
            if now - since[1] >= self.SETTLE_S:
                lines.append(f"Change{' (' + source + ')' if source else ''}: {label} {before[1]:g} → {value:g} {unit}.")
                self.seen[address] = entry
                del self.pending[address]
        for line in lines:
            log(line)
        return lines


def setpoints(outputs, amx_devices):
    """{address: (label, value, unit)} of what the Journal watches: the outputs of the cards and the AMX frequency."""
    found = {}
    for output in outputs:
        value = output.value
        if value is not None:
            found[output.address] = (output.label, value, "V")
    for amx in amx_devices:
        frequency = ov.finite(getattr(amx, "frequency_khz", None))
        if frequency is not None:
            found[f"{amx.name} frequency"] = (f"{amx.name} frequency", frequency, "kHz")
    return found
