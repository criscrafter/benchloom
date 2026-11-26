# Wavetek 1281 selfcal multimeter (`wavetek.1281`)

- **Connection:** GPIB (see [Connecting instruments](connections.md)).
- **At the start** the driver sends a device clear, checks `*IDN?`, reads the fitted
  options with `*OPT?` (AC option 10, resistance option 20, current option 30) and the
  line frequency (`LINEF?`), sends `*RST` and selects external triggering. A function
  whose option is missing is refused before anything is sent. Each reading is `X?`.
- **Commands:** as for the [Fluke 8508A](fluke-8508a.md), with the 1281's own functions and limits:
  `measure_hi_ohms` (100 MΩ and 1 GΩ, no autorange) instead of High Voltage Ohms;
  True Ohms on 10 Ω to 100 kΩ; resolutions DC volts, ohms and True Ohms 5 to 8, Hi
  Ohms 5 or 6, AC volts and DC current 4 to 6, AC current 4 or 5; `set_input`
  (front, rear channels A and B, ratio A/B, difference, deviation, off), `set_guard`
  (local, remote), `input_zero`, `confidence_test`, `self_test`. Ranges follow the
  handbook's tables (0.2 to 1.99999999 selects the 1 V range, and so on, pp. 5-30 to
  5-44), so each range reads to twice its value.
- **Waiting:** the default delay of p. 5-71 (or the delay set), plus twice the A-D
  integration of p. 5-71 (3.3 ms up to 1024 power line cycles, about 20 s at 50 Hz for
  8½ digits), doubled for True Ohms, two channels and autorange, plus 20 % and 2 s.
- **Overload** (`±200.0000E+33`) returns infinity.
- **Source:** Wavetek Model 1281 Selfcal Digital Multimeter User's Handbook, Section 5
  and appendix A to Section 4.
- **Uncertain** (the handbook disagrees with itself; the driver uses only what all of
  it agrees on):
    - Resolutions: the diagrams of DC volts, ohms and True Ohms also show 4½ digits,
      the index does not; Hi Ohms is 4 to 6 in its diagram and the index, 5 to 6 in its
      text.
    - AC filters: 1000, 360, 40 and 10 Hz in the index; 100, 40, 10 and 1 Hz in the
      diagrams and the power-on state, which the driver uses.
    - Hi Ohms: the table says 20 to 199.9999 MΩ selects 100 MΩ, the example says
      100000000 selects 1 GΩ; the driver sends 50000000 for the 100 MΩ range.
    - Ohms: the power-on range is 10 MΩ, but the range table ends at 1 MΩ ("> 2000000
      use HI_OHMS"); the driver starts ohms in autorange and gives no fixed range for
      2 to 20 MΩ.
    - `*IDN?`: the example answers `DATRON INSTRUMENTS,1271,…`; the driver accepts a
      model of 1281 or 1271.
    - Appendix A writes `*EXQ?` and `*DDQ?`, Section 5 `EXQ?` and `DDQ?`; the driver
      uses Section 5's.
    - No read rates are given; the waits come from the A-D modes, doubled.
- **Not covered:** math, limits, the block memory, specification readouts,
  calibration.
