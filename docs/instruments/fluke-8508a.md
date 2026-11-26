# Fluke 8508A reference multimeter (`fluke.8508a`)

- **Connection:** GPIB (see [Connecting instruments](connections.md)); the address is set in the Utility menu.
- **At the start** the driver sends a device clear, checks `*IDN?`, sends `*RST` and
  selects external triggering (`TRG_SRCE EXT`): the manual advises against internal
  triggers under bus control (p. 4-33). Each reading is `X?` (trigger and read).
- **Commands:**
    - Measurements: `measure_dc_voltage`, `measure_ac_voltage` (and `get_frequency`),
      `measure_resistance`, `measure_resistance_4wire`, `measure_true_ohms` (4-wire,
      current reversed, 2 Ω to 20 kΩ), `measure_hv_ohms` (20 MΩ to 2 GΩ, no autorange),
      `measure_dc_current`, `measure_ac_current`, `measure_temperature(identity)` with
      a PRT stored in the meter, `measure`, `measure_many`.
    - Settings, each for the function in use: `set_range` (the smallest range whose
      full scale holds the value: 199.99 mV, 1.9999 V … 1050 V), `set_autorange`,
      `set_resolution` (5 to 8 digits; DC current 5 to 7, AC 5 or 6), `set_fast`,
      `set_filter`, `set_ac_filter` (1, 10, 40, 100 Hz), `set_dc_coupling`,
      `set_transfer`, `set_four_wire`, `set_low_current`.
    - `set_input` (front, rear, ratio, difference, deviation, off), `set_guard`,
      `set_delay`, `set_auto_delay`, `set_fast_gate`, `input_zero`, `self_test`.
- **Waiting:** the default settling delay of the manual's tables (p. 4-35, up to 50 s)
  or the delay set, plus one reading at the read rate of p. 5-14 (down to 1/90
  reading per second), doubled for front-and-rear inputs and for autorange, plus 20 %
  and 2 s.
- **Errors:** after each setting the driver reads `*ESR?`, and on an error the
  execution and device error queues (`EXQ?`, `DDQ?`), with the texts of appendix A.
- **Overload** (`±200.0000E+33`) returns infinity.
- **Source:** Fluke 8508A Reference Multimeter Users Manual, PN 1673798 (July 2002,
  Rev. 6, 3/13): chapter 4, chapter 5 (ranges, read rates), appendix A.
- **Uncertain:**
    - The delay tables name their ranges in decades (1 Ω … 1 GΩ), chapter 5 in 2-and-20
      steps (2 Ω … 2 GΩ); the driver uses the longest delay of a function.
    - High Voltage Ohms has no read rate of its own; the slowest one (PRT / True Ohms)
      is used. The ACI delays are given for 5 digits only; 6 digits uses those of ACV.
    - The manufacturer field of `*IDN?` is not given; the driver checks the model only.
- **Not covered:** math (averaging, M, C, Z, dB), limits, the block memory, entering
  PRT data, spot frequencies, calibration.
