# ESIBD Explorer Plugins

Ready-to-use plugin bundle for [ESIBD Explorer](https://github.com/ioneater/ESIBD-Explorer).

13 device plugins, two standalone scan plugins, an overview of the beamline and a copy of the lab data to the
network (17 folders).

## Available Plugins

| Plugin   | Description |
|----------|-------------|
| `ampr_a` | Controls AMPR_A high-voltage modules |
| `ampr_b` | Controls AMPR_B high-voltage modules |
| `psu_a`  | Controls PSU_A power-supply modules |
| `psu_b`  | Controls PSU_B power-supply modules |
| `psu_c`  | Controls PSU_C power-supply modules |
| `psu_d`  | Controls PSU_D power-supply modules |
| `psu_e`  | Controls PSU_E power-supply modules |
| `dmmr`   | Monitors DMMR picoammeter modules |
| `esi`    | Controls ESI heater and paired +/- HVPS-3kB modules |
| `amx_a`  | Controls AMX_A timing and displays expected CH0–CH3 signals |
| `amx_b`  | Controls AMX_B timing and displays expected CH0–CH3 signals |
| `amx_hd` | Controls AMX_HD timing and displays expected CH0–CH3 signals |
| `mscan`  | Scans quadrupole amplitude through AMX-linked PSU channels |
| `transmission` | Optimizes ion transmission through the beamline, stage by stage, on the detector current |
| `tpg366` | Reads six Pfeiffer TPG 366 pressure inputs over USB |
| `sync`   | Copies Explorer's `conf` and `data` folders to a network folder, one way, every hour |
| `overview` | Shows the beamline on one page, one card per chamber, and turns every device ON or OFF |

## Quick Start

1. **Download the latest release** `esibd-explorer-plugins-v0.6.5.zip` from the
   [Releases page](https://github.com/odurif0/esibd-explorer-plugins/releases).

2. **Extract the zip** into your ESIBD Explorer `plugins` folder.
   The extracted directory structure should look like this:

   ```
   <ESIBD Explorer>/plugins/
   ├── ampr_a/
   ├── ampr_b/
   ├── psu_a/
   ├── psu_b/
   ├── psu_c/
   ├── psu_d/
   ├── psu_e/
   ├── dmmr/
   ├── esi/
   ├── amx_a/
   ├── amx_b/
   ├── amx_hd/
   ├── mscan/
   ├── overview/
   ├── sync/
   ├── tpg366/
   ├── transmission/
   └── LICENSE
   ```

   Put only these plugin folders and the LICENSE there, never a copy of this repository: Explorer
   imports every `.py` file of every folder in its plugin path, including `tools/`
   and `tests/`.

3. **Enable** the plugins you need in the Plugin Manager.

4. **Select the correct COM port** in the plugin settings for each device
   you want to control. That's it!

For amplitude scans and maps of the quadrupole, see [MScan](mscan/README.md). Its axis is the RF
amplitude in volts, or m/z. **Stopping a scan does not turn the HV outputs off.**

To optimize the transmission through the inlet, funnel and quadrupoles, see
[Transmission](transmission/README.md). It drives only the mapped channels, in small verified
steps, and measures only while the spray current is stable.

To see the beamline on one page, see [Overview](overview/README.md): one card per chamber with its
pressure, **All ON** and **All OFF**, presets of the setpoints, alarms, and a pressure interlock that turns
the supplies OFF and refuses their start above a limit set in Settings.

To copy the lab data to a network folder (`\\hive\esi` by default), see [Sync](sync/README.md):
one way, `conf` and `data`, every hour and after each new scan file; nothing is ever deleted.

## ON / OFF

- **ON** connects and runs the device's startup sequence. Check each output's readback: ON does
  not necessarily enable every channel.
- **OFF** requests and verifies the shutdown, then closes communication (**Disconnected**).
- **Shutdown unconfirmed**: the shutdown could not be verified; communication stays open for
  another OFF.
- **Disconnected: shutdown unconfirmed**: the device's worker was released, which says nothing
  about the outputs. Make the instrument safe locally before reconnecting or touching it.

For TPG366, ON/OFF only starts or stops the pressure readings.

A verified disable is not proof of a complete electrical discharge. ESI checks both HV polarities
against 10 V before disconnecting (see [ESI](esi/README.md)); this is not a safe-access
certification.

Each device runs in its own process, so stopping or losing one plugin does not stop the others,
and a write is never replayed after a failure. While a device is connected, its plugin keeps
Windows from sleeping on idle; disable sleep in the power plan of the lab PC as well. Worker logs
are written to `<Explorer data path>/logs/<device>/`.

A numeric field is applied with Enter, Tab or a click outside it.

Live plots show the last 30 min. The mouse wheel over the time axis zooms it, as over a y axis;
the plot then stops following the clock until you click **Scale x automatically** in its title bar.

### After an Explorer crash

The instruments keep running. At the next start, each device that was ON reconnects by itself and
adopts the hardware state unchanged: no startup sequence, no forced OFF, no ramp. A device that was
OFF is not contacted, and a normal start keeps every device OFF.

## Requirements

- ESIBD Explorer `1.0.2` on Windows 10 or later (x86-64). No additional Python or Rust
  installation is needed: each plugin folder brings its own worker executable.
- Recommended: [ESIBD Explorer `1.0.2+od.7`](https://github.com/odurif0/ESIBD-Explorer/releases/tag/v1.0.2%2Bod.7),
  1.0.2 with fixes that long recordings need (no GUI freeze during the hourly save, live plots that
  do not slow down as the history grows, settings read as UTF-8), on Python 3.14 and Qt 6.12.1; the
  plugins are tested with it. Run its setup, or unzip it and start `ESIBD Explorer.exe`; settings and
  data are kept. With 1.0.2+od.5 and od.6 (Qt 6.12.0), the values of the channel tables and of the
  AMX pulser fields do not show.
- Linux x86-64 workers are also supplied for TPG366, MScan and Transmission (glibc 2.35 or later).

## Notebooks

The hardware probes and characterization notebooks are in [`notebooks/`](notebooks/README.md).
They are not part of the release ZIP.

## Development

Tests run locally (no CI), on the lab's Explorer: 1.0.2+od.7 of the fork, on Python 3.14 and Qt 6.12.1,
with the package versions of its Windows executable (`requirements-dev.txt`):

```bash
uv venv --python 3.14 .venv-explorer && uv pip install --python .venv-explorer/bin/python -r requirements-dev.txt
.venv-explorer/bin/python -m pytest -q -m "not slow"      # after a change, before v0.X.Y: a few minutes
.venv-explorer/bin/python -m pytest -q tests/test_mscan_map.py   # or only the files of the change
.venv-explorer/bin/python -m pytest -q                    # before v0.X only: 20 to 50 minutes
.venv-explorer/bin/python -m pytest -q --all-siblings     # the same on every sibling copy
```

A v0.X.Y release is validated by the tests that are not `slow`; the whole suite runs before a
v0.X release only.

The tests marked `slow` start the real Explorer and Qt in a subprocess, run in real time, or build
archives. A real-Qt probe that fails an assertion or does not end is run a second time (a busy
machine makes these probes late); a crash is not. The session ends with the list of the probes
that needed their second run, and says when the machine was busy.

`ampr_b`, `amx_b` and `psu_b`–`psu_e` are copies of `ampr_a`, `amx_a` and `psu_a`: edit the
canonical plugin, then run `python3 tools/sync_family_siblings.py`. The code AMX and AMX HD share
word for word is `amx_a/_runtime/_amx_common.py`; the same tool copies it into `amx_b` and `amx_hd`,
and each plugin runs its own copy.

Native workers:

```bash
cargo test --locked --offline --manifest-path native/Cargo.toml --features test-backend
python3 tools/build_native_workers.py --target x86_64-pc-windows-gnu --deploy
python3 tools/build_native_workers.py --check
python3 tools/build_release.py X.Y.Z
```

Each plugin carries its native sources and third-party notices; see
[native/LICENSES.md](native/LICENSES.md).

## License

MIT for the whole repository: see [LICENSE](LICENSE), which the release ZIP carries at its root.
Third-party components keep their own terms: the CGC files of each device plugin (`COM-*.h`
headers and DLLs under `vendor/`), the Python runtime embedded in `esi/vendor/python` (PSF), and
the Rust dependencies listed in each `native/THIRD_PARTY_NOTICES.txt`.
