# Keysight 34420A nanovolt / micro-ohm meter (`hp.34420a`)

- **Connection:** GPIB (`prologix://COM4/22`, `usbtmc://…`, `visa://GPIB0::22::INSTR`)
  or RS-232. Over RS-232 the meter uses DTR/DSR handshake and two stop bits, fixed
  (p. 199): `serial://COM3?baud=9600&dsrdtr=1`, with the parity and data bits set on
  the meter (`&parity=E&bytesize=7` for even parity, 7 bits). The driver sets two stop
  bits itself and sends `SYST:REM` first, as the meter requires (p. 205); a reading
  that does not come is cancelled with Ctrl-C, the RS-232 device clear (p. 211).
- **At the start** the driver checks `*IDN?`, sends `*RST` (DC volts on channel 1,
  autorange, NPLC 10, filters, null and math off) and works with the SENSe commands
  and `READ?`, so each channel's and function's range, NPLC and null stay as set.
- **Commands:**
    - Measurements: `measure_voltage(channel)` (channel 1 to 120 V, channel 2 to
      12 V), `measure_ratio`, `measure_difference`, `measure_resistance`,
      `measure_resistance_4wire`, `measure_temperature`, or `set_function` +
      `measure`; `measure_many(count)` (up to 50000, in one reply).
    - Settings: `set_channel`, `set_range(value)` (the smallest range holding the
      value, to 120 % of the range), `set_channel_range(channel, volts)`,
      `set_autorange`, `set_nplc` (0.02, 0.2, 1, 2, 10, 20, 100, 200, per function),
      `set_offset_compensation`, `set_low_power`, `set_voltage_limit` (20, 100,
      500 mV or 0), `set_null`, `null_next_reading`.
    - Temperature: `set_rtd(rtd_type, r0)` (85 or 91), `set_thermistor`,
      `set_thermocouple(kind, reference, reference_c)`; these also set °C, which the
      meter keeps in non-volatile memory.
    - `display_text` (11 characters), `display_normal`, and the common SCPI commands.
- **Overload** (`9.90000000E+37`) returns infinity.
- **Source:** Keysight 34420A User's Guide, part no. 34420-90001, edition 8 (April
  2026), chapters 3 and 4.
- **Uncertain:**
    - The guide gives no reading rates (they are in a separate data sheet). The driver
      waits twice the integration time at 50 Hz, doubled again with offset
      compensation and for ratio, difference and temperature, plus 2 s.
    - The factory RS-232 setting: none / 8 bits on p. 199, even / 7 bits on p. 219.
    - Thermocouple type N is on pp. 37, 94 and 144, but not in the list on p. 166.
    - The fixed reference junction: 0 to 55 °C remotely (p. 166), -1 to 55 °C from the
      front panel (p. 94); the driver allows 0 to 55 °C.
- **Not covered:** the digital and analog filters (the guide advises against them
  remotely), statistics and scaling, chart output, calibration.
