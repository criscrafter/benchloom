# Benchloom plan

## Goals

- **Fast start.** From download to a running setup in minutes: one portable
  download per OS, no licence fee, no account, no vendor runtime required.
- **Two ways to write a test**, chosen when a project is created: wires
  between nodes (visual) or a Lua script.
- **Plugins** for instruments, written in Python by anyone.
- **Front panels** with live plots, indicators and controls.
- Windows first; Linux and Mac supported.
- Open source under the AGPL-3.0; commercial licences for companies that want
  to build it into closed products. Contributions come with a CLA (`CLA.md`)
  so both stay possible. Project templates are MIT-0, so users' projects are
  their own.

## Decisions

| Topic | Decision |
|---|---|
| Application language | Python 3.11+ |
| UI | Qt (PySide6), native, no browser; pyqtgraph for plots |
| Test scripting | Lua 5.4, embedded with `lupa` |
| Visual tests | Node graph saved as JSON; the graph is the source of truth for visual projects |
| Wire semantics | Two wire kinds: run order ("exec") and values ("data"). Nodes without exec pins are evaluated on demand each time their value is used; a measurement can be switched to "run in sequence" to fix when it happens. |
| Running graphs | Graphs compile to Lua and run on the same engine as scripts; a line map ties runtime errors back to nodes |
| Project mode | `lua` or `visual`, fixed per project. No two-way sync between them. A one-way "export graph as Lua" is possible later. |
| Plugins | Folder with `plugin.toml` + Python driver; commands declared with `@command` carry types, units and ranges. Commands can also be data in `plugin.toml` (`[[device.command]]`), run by built-in SCPI, text-line, binary and Modbus drivers; that is what the plugin creator writes, so its plugins can always be opened in it again. |
| Plugin creator | Forms for the plugin, its commands and the safety command; each command tried on the instrument with a log (`hardware-log.jsonl`, never shared). Copies of other plugins turn simple Python commands into data only where the copy behaves exactly the same (same metadata, same lines sent for every value tried); the rest stays Python, with the `@command(...)` decorator rewritten in place (stdlib `ast` positions, the rest of the file byte for byte). |
| Plugin registry | Its own repository (Benchloom-Plugin-Registry): plugins are submitted as a .zip through an issue form, checked without running their code, and published by a maintainer's `/approve <checksum>`, which ties the approval to the file read. Downloads are checked by SHA-256. |
| Instrument I/O | Core provides transports (serial, TCP, Prologix/AR488 GPIB, VISA, USBTMC including the xyphro UsbGpib adapter, raw USB bulk). Vendor VISA and GPIB adapters are optional, never required. |
| Simulation | Plugins ship wire-level simulators so driver code is exercised without hardware |
| Data | Every run gets a folder: `data.csv`, console log, script copy, metadata, `checks.csv`, `waveforms/` (CSV, SVG, PNG per saved waveform) and `report.html`. Images are drawn as SVG in pure Python; PNG copies come from a short Qt helper process at the end of the run, so the test process never loads Qt. |
| Pass/fail | `check(name, value, low, high, unit)` in Lua and a Check node; a run passes only if every check passed. The verdict is in `run.json`, the status bar and the report. |
| Front panel | Layout in `panel.json`; widgets addressed by name. Control changes are sent to the running test's process, indicator updates come back on the event queue. A button reads true once per click. |
| Output safety | Drivers of sources and loads switch their output off when a test ends (`Device.close`), unless the device entry says `leave_output_on = true`. |
| Project templates | Folders under `src/benchloom/templates`: a finished project plus `template.toml` (title, description, mode). Templates start on simulators; a simulated bench (`simbench`) lets a simulated scope see a simulated generator, so a wired-up test runs without hardware. A project's `[plot]` section sets how the plot starts out. |
| Plugin management | Plugin manager window and `benchloom plugins`: switch off, install from a folder or .zip into `~/.benchloom/plugins`, remove. Switched-off plugins and extra plugin folders live in `~/.benchloom/config.json` so runs and the command line see them too; desktop-only settings stay in QSettings. Nothing in a plugin runs at install time. |
| Device names | Must not shadow Lua keywords, Lua's standard globals or Benchloom's own (`print`, `load`, `panel`, …). |
| Timing | No hard timing needs now. The engine stays separate from the UI so a tighter runner can replace it later. |

## Open design questions

- **Hantek DSO 5102P** uses a proprietary USB protocol and needs a WinUSB
  driver swap on Windows (Zadig); this conflicts with the fast-start goal and
  needs a guided setup step. The same goes for the UsbGpib adapter without a
  VISA.

## Phases

1. **Engine** (done): plugin loader, transports, Lua runner, simulated
   device, run folders, command line.
2. **Desktop shell** (done): project wizard, device manager with serial port
   list and connection test, Lua editor, run/stop in a separate process,
   console, live plot (with a log X axis), data table, plugin manager, Settings window,
   project templates (the example, and a Bode plot for an FY6900 and a
   DSO5102P), device discovery (Find devices). Still to do here: more templates.
3. **Node editor** (done): nodes generated from plugin commands, flow nodes
   (for, while, if), values (math, compare, logic, variables), logging, graph
   to Lua compiler, errors marked on the node, undo/redo, copy/paste and
   duplicate, the running node outlined. Still to do here: comments, sub-graphs.
4. **Front panel** (done): controls (number, switch, button, text) and
   indicators (value, light, bar, chart) laid out by drag and drop, live in both
   directions while a test runs, available as `panel.<name>` in Lua and as nodes.
   Also gauges, tables, charts with several curves or their own X value, and
   renaming a widget along with the nodes and script lines that use it. Still to
   do here: knobs, a full-window panel mode.
5. **Device plugins**, each with a simulator. Done: Arduino line protocol
   (generic) · Kunkin KP184 (Modbus/serial, RS-485) · HP 6645A and 6655A ·
   HP 6632A, 6633A and 6634A · HP 3478A
   (pre-SCPI) · HP 53131A · HP 5384A · HP 5334A/B · Agilent 34970A · Keysight
   3458A · Keysight 34420A · Chroma 6404 · Hantek DSO 5102P (USB) · HP 54600A/01A/02A/02B · Toellner TOE 8951 and 8952 · Feeltech
   FY6900 · Digitek DT-4000ZC (FS9721) · Fluke 8508A · Wavetek 1281 · Wavetek
   4950. GPIB through the xyphro UsbGpib adapter (USBTMC) without a vendor
   VISA. Tried on hardware: KP184, 6404, DT-4000ZC; partly: 6645A, 6655A,
   6634A, FY6900, DSO5102P, 53131A, 5384A, 5334B and the 34970A mainframe
   without cards. See [INSTRUMENTS.md](INSTRUMENTS.md).
6. **Packaging**: portable Windows and Linux builds (done: a zip and a .tar.gz
   built with PyInstaller, self-tested and attached to each release by CI; on
   Linux a menu entry and udev rules for USB instruments come from the command
   line), then Mac. Plugins
   install from a folder, a .zip or the online registry (its own repository
   since 0.3.0; downloads checked by SHA-256).
7. **Plugin creator** (done in 0.3.0): plugins made in forms without Python,
   each command tried on the instrument with a log; copies of any plugin, with
   their Python commands still editable; sharing as a .zip or through the
   online list. Still to do here: replies such as waveform blocks, and writing
   new Python code from the forms.

## Not verified yet

- The serial transport has been used with a real KP184 (CH340 and FTDI
  RS-485 adapters, Windows), a real FY6900 (115200 baud 8N2), a Chroma 6404 and
  a DT-4000ZC (CH340 adapters), and a TOE 8951-80 (CH340 with a null-modem
  adapter, RTS/CTS). The USB transport has been used with a real
  DSO5102P. The Prologix transport has been used through an AR488 with a 6404,
  53131A, 5384A, 5334B and 34970A. The VISA transport has been tested and
  validated by the community. The TCP and USBTMC transports have not been run
  against real hardware.
- The KP184 driver has been tried on a real load, up to 9.4 A and 250 W, and the
  6404 driver on a real source with a 10 W lamp; the 6645A, 6655A and 6634A
  drivers through an AR488 with a KP184 load; the 3478A, the 34410A, the Keithley 199,
  the 33120A, the 54601A, 54600A and 54602B through an AR488; the TOE 8951-80
  over RS-232 with a 34410A on its output. The 6632A, 6633A, 3458A,
  34420A, 8508A, 1281 and 4950 drivers, and the 34970A's cards, are written from
  manuals and are each tested against a simulator written from the same
  sources, so a misread manual would not show up in the tests.
- The desktop app is used on Windows; on Linux its tests run in CI and the
  download passes its self-test, but no instrument has been used from Linux
  yet. Its dialogs (new project, add device) are covered only partly by
  automated tests.
- The node editor is tested through its functions (add, wire, delete, run),
  not by real mouse input.
- The plugin creator's **Try it** box is tested against simulators; it has not
  been used on a real instrument yet.
