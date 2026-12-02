# Benchloom

Open-source lab automation: an alternative to LabVIEW for small labs, makers
and test benches. Connect your instruments (power supplies, loads, scopes,
generators, meters) and build a test either by wiring nodes together or by
writing a Lua script. Each run leaves its data, waveform images and a
PASS/FAIL report behind.

![Benchloom running a Bode plot of an RC filter](images/app.png)

<div class="grid cards" markdown>

- **[Getting started](getting-started.md)**: download, first project, first
  run, on simulators, without hardware.
- **[Lua scripts](lua.md)**: everything a test script can use, with examples.
- **[Visual tests](visual-tests.md)**: tests built from nodes and wires.
- **[Front panel](front-panel.md)**: inputs, switches, gauges, charts and tables for a
  running test.
- **[Instruments](INSTRUMENTS.md)**: the supported instruments and how to
  connect them.
- **[Creating a plugin in the GUI](plugin-creator.md)**: your own instrument
  without Python, tried command by command.
- **[Writing a plugin](writing-plugins.md)**: a driver for your own instrument.

</div>

!!! warning "Safety"
    Benchloom switches real power supplies, loads and generators. A wrong
    script can apply a wrong voltage or current to your circuit. Set current
    limits on the instruments themselves, try new tests on the simulators
    first, and stay near the bench the first time a test runs. Drivers switch
    outputs off when a test ends or is stopped, but that cannot replace a
    hardware limit. See [Safety and security](safety.md).

!!! note "Status: early (0.2)"
    Benchloom works and is used on a real bench, but it is young: it is used on
    Windows 10, the Linux build is new, and interfaces may still change. The
    [roadmap](PLAN.md) lists what is missing.

Benchloom is free software under the AGPL-3.0, provided without warranty; see
[Licence](licence.md). The source is on
[GitHub](https://github.com/criscrafter/benchloom).
