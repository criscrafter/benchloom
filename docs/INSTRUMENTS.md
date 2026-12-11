---
hide:
  - toc
---

# Instruments

Every instrument below has a plugin with a simulator, so a test can be written
with `resource = "sim://"` and switched to the real instrument later by changing
only the resource. Click an instrument for its connection, commands, sources and
what was tried on the bench.

**Tried on hardware** says how far the driver was tried on a real instrument.
The same is shown in the Add device dialog, the plugin manager and
`benchloom describe`, from the `tested` line of the plugin's `plugin.toml`.
Drivers marked *No* are written from the manuals named on their page and tested
against their simulators; expect small fixes on first contact.

| Instrument | Type | Plugin id | Connection | Tried on hardware |
|---|---|---|---|---|
| [HP 6645A](instruments/hp-664xa-665xa.md) | Power supply | `hp.6645a` | GPIB | <span class="bl-tested partly">Partly</span> no options fitted |
| [HP 6655A](instruments/hp-664xa-665xa.md) | Power supply | `hp.6655a` | GPIB | <span class="bl-tested partly">Partly</span> no options fitted |
| [HP 6634A](instruments/hp-6632a-6633a-6634a.md) | Power supply | `hp.6634a` | GPIB | <span class="bl-tested partly">Partly</span> not sinking current |
| [HP 6633A](instruments/hp-6632a-6633a-6634a.md) | Power supply | `hp.6633a` | GPIB | <span class="bl-tested partly">Partly</span> driver tried on a 6634A |
| [HP 6632A](instruments/hp-6632a-6633a-6634a.md) | Power supply | `hp.6632a` | GPIB | <span class="bl-tested partly">Partly</span> driver tried on a 6634A |
| [Toellner TOE 8951-80](instruments/toellner-toe8951.md) | Power supply | `toellner.toe8951_80` | RS-232 | <span class="bl-tested partly">Partly</span> no load, RS-232 only |
| [Toellner TOE 8951-20](instruments/toellner-toe8951.md) | Power supply | `toellner.toe8951_20` | RS-232 | <span class="bl-tested partly">Partly</span> driver tried on a TOE 8951-80 |
| [Toellner TOE 8951-40](instruments/toellner-toe8951.md) | Power supply | `toellner.toe8951_40` | RS-232 | <span class="bl-tested partly">Partly</span> driver tried on a TOE 8951-80 |
| [Toellner TOE 8951-60](instruments/toellner-toe8951.md) | Power supply | `toellner.toe8951_60` | RS-232 | <span class="bl-tested partly">Partly</span> driver tried on a TOE 8951-80 |
| [Toellner TOE 8951-130](instruments/toellner-toe8951.md) | Power supply | `toellner.toe8951_130` | RS-232 | <span class="bl-tested partly">Partly</span> driver tried on a TOE 8951-80 |
| [Toellner TOE 8952-80](instruments/toellner-toe8951.md) | Power supply (2 outputs) | `toellner.toe8952_80` | RS-232 | <span class="bl-tested no">No</span> |
| [Toellner TOE 8952-20](instruments/toellner-toe8951.md) | Power supply (2 outputs) | `toellner.toe8952_20` | RS-232 | <span class="bl-tested no">No</span> |
| [Toellner TOE 8952-40](instruments/toellner-toe8951.md) | Power supply (2 outputs) | `toellner.toe8952_40` | RS-232 | <span class="bl-tested no">No</span> |
| [Toellner TOE 8952-60](instruments/toellner-toe8951.md) | Power supply (2 outputs) | `toellner.toe8952_60` | RS-232 | <span class="bl-tested no">No</span> |
| [Toellner TOE 8952-130](instruments/toellner-toe8951.md) | Power supply (2 outputs) | `toellner.toe8952_130` | RS-232 | <span class="bl-tested no">No</span> |
| [Kunkin KP184](instruments/kunkin-kp184.md) | Electronic load | `kunkin.kp184` | RS-232, RS-485 | <span class="bl-tested yes">Yes</span> RS-232 and RS-485 |
| [Chroma 6404](instruments/chroma-6404.md) | AC source | `chroma.6404` | GPIB, RS-232 | <span class="bl-tested yes">Yes</span> RS-232 and GPIB |
| [HP 3478A](instruments/hp-3478a.md) | Multimeter | `hp.3478a` | GPIB | <span class="bl-tested yes">Yes</span> |
| [Agilent 34410A / 34411A](instruments/agilent-34410a.md) | Multimeter | `hp.34410a` | GPIB, USB, LAN | <span class="bl-tested partly">Partly</span> a 34410A through an AR488, over USB and over LAN; the 34411A not yet |
| [Keithley 199](instruments/keithley-199.md) | Multimeter / scanner | `keithley.199` | GPIB | <span class="bl-tested yes">Yes</span> with the 1992 scanner |
| [Keysight 3458A](instruments/keysight-3458a.md) | Multimeter | `hp.3458a` | GPIB | <span class="bl-tested no">No</span> |
| [Keysight 34420A](instruments/keysight-34420a.md) | Nanovolt / micro-ohm meter | `hp.34420a` | GPIB, RS-232 | <span class="bl-tested no">No</span> |
| [Fluke 8508A](instruments/fluke-8508a.md) | Reference multimeter | `fluke.8508a` | GPIB | <span class="bl-tested no">No</span> |
| [Wavetek 1281](instruments/wavetek-1281.md) | Reference multimeter | `wavetek.1281` | GPIB | <span class="bl-tested no">No</span> |
| [Wavetek 4950](instruments/wavetek-4950.md) | Transfer standard | `wavetek.4950` | GPIB | <span class="bl-tested no">No</span> |
| [Digitek DT-4000ZC](instruments/digitek-dt4000zc.md) | Handheld multimeter | `fs9721.dt4000zc` | Optical RS-232 cable | <span class="bl-tested yes">Yes</span> AC current not tried |
| [HP / Agilent 53131A / 53132A](instruments/hp-53131a.md) | Counter | `hp.53131a` | GPIB | <span class="bl-tested partly">Partly</span> a 53131A; the 53132A not yet |
| [HP 5384A / 5385A](instruments/hp-5384a.md) | Counter | `hp.5384a` | GPIB | <span class="bl-tested partly">Partly</span> a 5384A; the 5385A not yet |
| [HP 5334A / 5334B](instruments/hp-5334a.md) | Counter | `hp.5334a` | GPIB | <span class="bl-tested partly">Partly</span> a 5334B; the 5334A not yet |
| [Agilent 34970A](instruments/agilent-34970a.md) | Data acquisition / switch unit | `hp.34970a` | GPIB, RS-232 | <span class="bl-tested partly">Partly</span> the mainframe without cards |
| [HP 8164A/B](instruments/hp-8164.md) | Lightwave mainframe | `hp.8164` | GPIB, LAN (B) | <span class="bl-tested partly">Partly</span> an 8164A and 8164B; lasers not yet |
| [HP 8163A/B](instruments/hp-8164.md) | Lightwave mainframe | `hp.8163` | GPIB, LAN (B) | <span class="bl-tested partly">Partly</span> driver tried on an 8164A/B |
| [HP 8166A/B](instruments/hp-8164.md) | Lightwave mainframe | `hp.8166` | GPIB, LAN (B) | <span class="bl-tested partly">Partly</span> driver tried on an 8164A/B |
| [HP 54601A](instruments/hp-54600.md) | Oscilloscope | `hp.54601a` | GPIB | <span class="bl-tested partly">Partly</span> with a 54655A module |
| [HP 54600A](instruments/hp-54600.md) | Oscilloscope | `hp.54600a` | GPIB | <span class="bl-tested partly">Partly</span> nothing on the external trigger input |
| [HP 54602A](instruments/hp-54600.md) | Oscilloscope | `hp.54602a` | GPIB | <span class="bl-tested partly">Partly</span> driver tried on a 54601A, 54600A and 54602B |
| [HP 54602B](instruments/hp-54600.md) | Oscilloscope | `hp.54602b` | GPIB | <span class="bl-tested partly">Partly</span> with a Test Automation Module |
| [Hantek DSO5102P / DSO5000P](instruments/hantek-dso5000p.md) | Oscilloscope | `hantek.dso5000p` | USB | <span class="bl-tested partly">Partly</span> a DSO5102P; other models not yet |
| [HP 33120A](instruments/hp-33120a.md) | Function / arbitrary waveform generator | `hp.33120a` | GPIB | <span class="bl-tested partly">Partly</span> no Option 001; triggers not watched |
| [Feeltech FY6900 / FY6800](instruments/feeltech-fy6900.md) | Function generator | `feeltech.fy6900` | USB (serial) | <span class="bl-tested partly">Partly</span> an FY6900; the FY6800 not yet |
| [Generic SCPI instrument](instruments/generic.md) | Any SCPI instrument | `generic.scpi` | GPIB, serial, network | <span class="bl-tested no">No</span> depends on the instrument |
| [Line-based serial device](instruments/generic.md) | Arduino and similar | `generic.serial` | Serial, network | <span class="bl-tested no">No</span> depends on the device |
| [Demo power supply](instruments/demo-psu.md) | Power supply | `demo.psu` | Simulator only | <span class="bl-tested no">No</span> simulated only |

GPIB works through a Prologix or AR488 adapter, the xyphro UsbGpib adapter or a
VISA library; see [Connecting instruments](instruments/connections.md).

## Outputs at the end of a test

Sources, loads and AC sources switch their output off when a test ends,
including when it fails or is stopped. To keep the output on, add
`leave_output_on = true` to the device entry. A script that does not react to
Stop within three seconds is left behind and its devices are shut down anyway;
only a run whose process hangs completely, and is killed, cannot do this.

## An instrument that is not listed

Try the [generic SCPI instrument](instruments/generic.md) for anything that
speaks SCPI, or [write a plugin](writing-plugins.md) for it.
