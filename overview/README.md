# Overview Plugin

Shows the beamline on one page, one card per chamber in beam order, and turns every device ON or
OFF with one button. It changes a setpoint only when you load a preset. A pressure interlock turns the supplies OFF when a
chamber pressure rises too high, and refuses their start.

Enable the `Overview` plugin in Explorer's Plugin Manager. When installing or updating,
keep the whole `overview/` directory, including `_runtime/`: the entrypoint loads `_runtime/_overview.py`
privately. The plugin imports no other plugin.

## Page

- **Bar**: **All OFF** and **All ON**, the pressure (`Pressure OK`, red `Pressure high: Q1 2.0e-2 mbar`;
  each gauge and its limit in the tooltip), the running sequence in a few words, then the **Preset** list with
  how many setpoints differ from the loaded one, and **⋯** to load or save one.
- **Alarms**, when there are any, with **Acknowledge**.
- **Devices**: one chip per device plugin, as its plugin reports it: green ON, grey OFF, orange
  while starting, stopping, ramping or while the ESI HV discharges, red when its plugin cannot
  confirm its state (communication lost, shutdown unconfirmed, error). Click a device to open its tab.
- **Cards**, in beam order: Source, Funnel 1, Funnel 2, Q1, Q2, Q3, Q4, Detector. Each chamber shows
  its pressure (TPG366 P1–P6, in mbar; red above its interlock limit) and the values read back by the devices. A setpoint not reached yet is shown in small
  (`set 112.0`). A value the device cannot vouch for (device OFF, output OFF, invalid reading)
  shows `—`, never 0 or an old value.
  - Source: spray current with its window (30–60 nA), HV1 read on the electrospray connector, heater target.
  - Q1 and Q3 (built alike): entry aperture and DC.
  - Q2 and Q4 (built alike): RF amplitude (the two PSU rails of the AMX output: AMX_HD CH2-CH3 for Q2,
    CH0-CH1 for Q4), frequency, x and U of the rod pair, exit aperture, stubs. The title reads
    `Q2 · MScan map` while MScan scans that quadrupole.
  - A channel not created yet (e.g. `Q3_DC`) shows `—`; its tooltip names it.
  - Detector: current, with the last 30 minutes.
- **Footer**: MScan, Transmission and Sync activity, then the last event (the whole line in the log).

## All ON

After a confirmation, each device's own ON button is pressed, in beam order: TPG366, DMMR, AMPR,
PSU, AMX, ESI. The next device waits until the previous one is ON, and the sequence stops at the
first device that fails, except an AMPR: its failure is reported and the next devices start. Each
device starts exactly as with its own button; the ESI starts with its HV and heater deselected.
With the pressure interlock on, a supply waits for the first reading of the TPG366 just turned ON
(20 s at most; All ON stops without one).

## All OFF

No confirmation. Scans, maps and Transmission stop first (5 s at most; a map can be resumed with
Map…). Then the OFF buttons of every supply are pressed at once: ESI, AMX, PSU, AMPR. DMMR and
TPG366 go OFF once the supplies are OFF, so the descent is watched to the end. A device that fails
or hangs never holds the others; it is reported. The ESI counts as OFF once its outputs are
verified OFF; its HV discharge check goes on (orange light). All OFF also cancels a running All ON.
A supply connected while its button shows OFF (Explorer's **Initialize all communication** connects without ON, and a
PSU then lets its outputs be switched ON from its panel) is given the OFF of its button too, as by the interlock.

All OFF is not an emergency stop: the hardware interlocks remain the protection.

## Presets

A preset is a saved set of the beamline's setpoints: the AMPR voltages and both rails of each RF output that
the cards show, and the complete timing of each AMX (frequency, pulse widths, pulsers enabled). It never holds
a current limit, the ESI HV or heater, limits, names or equations, and loading one turns nothing ON. It also records the
pressures, the detector and the spray current at the time of saving, as a reference that is never applied.

- **⋯ → Save preset…** asks for a name and an optional comment, and writes `<Explorer config path>/Overview/<name>.json`.
- **⋯ → Load preset…** shows what would change, output by output. Outputs the preset does not hold are left as they are
  and listed; outputs of the preset that do not exist now are listed. Every value is first checked against the Min and
  Max of its channel: one outside and nothing is written. After **Apply**, the setpoints are written through the device plugins
  in beam order, a device that is ramping or switching is waited for (30 s), and a value its plugin does not take is
  reported. `applied` means that the plugin took the setpoint, not that the output has reached it: watch the cards. An
  AMX is given its frequency first, then all its pulser widths, because it rescales them with the frequency. AMX timings
  and PSU rails are written only while their device is ON; an AMPR that is OFF ramps to its setpoints at its next ON. A
  channel that follows an equation is left as it is.
- It is refused while a scan, a map or Transmission runs, or a sequence is running. All OFF and the pressure
  interlock cancel a load in progress.
- Each output is followed by its address (device and output), so renaming a channel changes nothing.

## Alarms and changes

An alarm is raised when a condition lasts 5 s, and stays listed, with its time, until it is acknowledged and over: the
pressure interlock tripped, a device whose plugin cannot confirm its state (communication lost, shutdown unconfirmed,
interlock of a supply; not while All ON, All OFF or the interlock is switching the devices), the spray current outside its window while the HV
is selected, a PSU output at 90 % or more of its current limit (read only), and a stopped Sync copy. A lost serial
reply raises nothing.

The log (`overview.log`) and the last line of the page say which setpoint of the cards changed, once it has settled
(2 s): `Change: Q1 DC 36 → 38 V`. A preset load says so; nothing is said while a scan, a map or Transmission runs.

## Pressure interlock

In Explorer's Settings, under `Overview`:

| Setting | Default | Meaning |
|---|---|---|
| Pressure interlock | on | Turns the interlock on or off. |
| Pressure threshold (mbar) | 1e-2 | Limit for Q1, Q2, Q3 and Q4 (TPG366 P3–P6). 0: not watched. |
| Funnel threshold (mbar) | 1 | Limit for the two funnels (P1, P2). 0: not watched. |

When a watched gauge is above its limit for 3 s (at least 1.5 TPG366 intervals; one bad reading never
trips), the supplies that are ON (ESI, AMX, PSU, AMPR) are turned OFF at once, after the scans, maps
and Transmission are told to stop. The TPG366 and the DMMR stay ON, so the pressure is watched. While a
reading is above the limit, an OFF supply cannot be turned ON, from its own button, All ON or
Transmission: `ON refused: pressure high (Q1 2.0e-2 mbar).` Every start that goes through is printed:
`AMPR_A ON: pressure OK.` Nothing restarts by itself when the pressure is back below for
3 s on every watched gauge. A gauge over range counts as above. The funnels run at 0.38 mbar, so
they have their own limit.

A gauge that cannot be read (TPG366 OFF, sensor error, no sample for 15 s) neither trips nor releases
the interlock: the bar reads `No pressure reading` (or `Not read: Q2`) in orange. While tripped, a start stays
refused until a reading shows the pressure below. A device left ON by a crash reconnects first, then
goes OFF if the pressure is too high. The interlock needs the Overview to be enabled, and the TPG366 ON.

The interlock is not a hardware protection: its reaction takes a few seconds, and the hardware
interlocks remain the protection.

## Files

- `<Explorer config path>/Overview.json`: the output address of each channel named on the cards,
  so that renaming a channel in its plugin changes nothing. It may also hold a `cards` list that
  replaces the default layout.
- `<Explorer config path>/Overview/<name>.json`: a preset.
- `<Explorer data path>/logs/overview/overview.log`: device state changes and the steps of All ON / All OFF.
