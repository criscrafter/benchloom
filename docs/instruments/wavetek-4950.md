# Wavetek 4950 multifunction transfer standard (`wavetek.4950`)

- **Connection:** GPIB (see [Connecting instruments](connections.md)).
- **A transfer standard measures at nominal points.** Each measurement names its
  range and band: `mts:dc_voltage(10)` measures the 10 V point (10 V ±10 %),
  `mts:dc_voltage(10, "zero")` 0 V ±1 V, `mts:dc_voltage(10, "high")` 19 V. A reading
  outside its band is refused with the reason (above or below the band, frequency out
  of its band), unless `set_band_limits(false)`.
- **At the start** the driver sends a device clear, checks `*IDN?` (model 4950), reads
  the fitted assemblies with `*OPT?` (AC, ohms, current), sends `*RST`, external
  triggering and the accuracy mode of the device entry (`accuracy = "high"` by
  default, as the handbook disagrees on the power-on mode). A reading is `*TRG`, then
  `RDG?`, which waits for the mean of the sample.
- **Commands:** `dc_voltage(volts, band)`, `ac_voltage(volts, frequency, band,
  four_wire)` (frequency band centres 10 Hz to 1 MHz, ±10 %), `resistance(ohms, band,
  four_wire)`, `dc_current(amps, band)`, `ac_current(amps, frequency)`, each with an
  optional remote guard; `measure`, `measure_many`; `get_frequency`, `get_quality`
  (standard error of the mean, ppm of range or reading, or absolute),
  `get_sample_size`, `get_warm_up_minutes`; `set_accuracy`, `set_corrections`
  (certified or base), `set_band_limits`, `input_zero`, `self_test`,
  `resume_self_test`, `get_errors`.
- **Waiting:** each conversion integrates for 200 ms (Section 1); a sample has up to
  128 (table of p. 5-39). The driver allows three times the integration per
  conversion plus 5 s, and 10 s more for AC.
- **Errors:** the command, execution and device error queues answer with a code and
  the meter's own text; the driver passes both on.
- **Source:** Wavetek Model 4950 Multifunction Transfer Standard Instrument User's
  Handbook, 850270 Issue 4 (December 1998), Section 5.
- **Uncertain:**
    - Which range takes which frequency band: the table on pp. 5-30 and 5-36 could not
      be read reliably from the PDF, so the driver leaves that check to the meter
      (error 1026).
    - The time between conversions and the AC settling time are not given.
    - The power-on accuracy mode (low on p. 5-39, high in appendix B) and some power-on
      ranges and bands differ within the handbook; the driver always sends them.
- **Not covered:** calibration, entering the 10 A shunt and 2-wire lead serial numbers
  (needed for the 10 A range and 2-wire ohms; use `write`), `TEMP?`, `DATE?`, `TIME?`.
