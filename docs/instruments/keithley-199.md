# Keithley 199 System DMM / Scanner (`keithley.199`)

- **Connection:** IEEE-488, e.g. `prologix://COM26/26` through an AR488 (26 is the
  factory address), or `visa://`. See [Connecting instruments](connections.md).
  Leave the front-panel menus first: the 199 ignores bus commands while a menu is
  shown (p. 3-14).
- **At the start** the driver sends a device clear, which restores the defaults
  (Table 3-7) and whatever was saved with `L1` (function, range, rate, filter,
  zero, multiplexer, delay). It then sets readings from the A/D converter with
  prefix, EOI, CR LF, no SRQ and **one-shot on talk** (`T1`): each read triggers
  one new reading, so a reading is never older than the call. The factory default
  is `T6` (continuous on external trigger), in which the meter keeps sending
  readings when addressed.
- **Commands:**
    - Measurements: `measure` (present function), `measure_dc_voltage`,
      `measure_ac_voltage`, `measure_resistance`, `measure_dc_current`,
      `measure_ac_current`, `measure_ac_voltage_db`, `measure_ac_current_db`.
      These switch the function and autorange when the function changes.
    - Settings: `set_function`, `set_range` (the smallest range that holds the
      value: 300 mV to 300 V; 30 mA and 3 A; 300 Ω to 300 MΩ; the dB functions
      autorange only), `set_autorange`, `set_digits` (4 or 5), `set_filter` (off,
      internal, front_panel), `set_zero`, `set_zero_value` (`V` and `Z2`),
      `set_multiplex`, `set_trigger_delay`.
    - Scanner (option 1992): `close_channel` (1 to 8, 1 to 4 in 4-pole mode),
      `open_channels`, `set_scanner_poles` (2 or 4). The driver reads the status
      word first and refuses when no scanner is fitted.
    - `display_text` (up to 10 characters; no `X` or `@`), `display_normal`,
      `front_terminals` (`U5`), `get_status` (`U0`), `get_errors` (`U1`),
      `self_test` (`J0`).
- **Resistance** is four-wire when the OHMS SENSE leads are connected, two-wire
  otherwise (paragraph 2.6.6); there is one ohms function.
- **Overflow** (prefix `O`, all 9s) returns infinity with the reading's sign.
- **Waiting:** filtered one-shot readings wait until the filter is full
  (paragraph 2.6.3). On the bench a DC volts reading took 0.7 s with the internal
  filter, 0.1 s with the filter off, 3.7 s with the front-panel filter (30
  readings); an overloaded ohms reading on 300 MΩ 11.5 s. The driver waits up to
  32 s (the AR488's limit; a Prologix waits at most 3 s, too short for filtered
  high ohms).
- **Autorange with an open or drifting input** may never give a reading: the
  filter restarts each time the value moves. On the bench, DC volts in autorange
  with nothing connected gave no reading in 32 s. The driver then says so; set a
  fixed range or switch the filter off.
- **Errors:** after each setting the driver reads the error word (`U1`); trigger
  and interval overruns (left by a read that timed out) do not fail a setting.
  The 199 sets an error bit only when it shows the error on its display: on the
  bench 0.07 to over 0.8 s after the command, later when another error message
  is still showing. So an error may be reported by the next setting. The driver
  checks its arguments itself, so the meter should not refuse anything it sends.
- **Tried on a real 199** (scanner fitted) through an AR488, with nothing
  connected to the input: every function, fixed ranges and autorange, 4½ and
  5½ digits, all three filter settings, multiplexer, trigger delay, zero and
  zero relative to 1 V (read −1.0003 V), display text, status and error words,
  front terminals, self-test, closing and opening scanner channel 1.
- **Measured** from an FY6900 (channel 1, its own offset good to about 1 to 3 %):
    - DC volts in autorange and on fixed ranges: +0.1, ±1, ±5 and +10 V set read
      0.1045, 1.0106 / −1.0070, 5.161 / −5.154 and 10.321 V, the same on every
      range that holds them (10.3186 V on 300 V); 1 V on the 300 mV range read
      infinity (overflow); in autorange a reading took 0.75 to 1.1 s.
    - Zero at 1 V, then 1.5 V set: 0.5058 V; zero relative to 1.0 V: 0.5164 V.
    - AC volts, 1 Vrms sine: 0.9950 V at 100 Hz and 1 kHz, 0.9935 V at 10 kHz,
      0.9891 V at 50 kHz; 0.1 Vrms read 0.1030 V, 3.536 Vrms 3.525 V. A reading
      takes 0.04 s without the filter (AC volts has none), 0.7 s with autorange.
    - AC volts in dB (0 dB = 1 V, p. 2-15): 1, 0.1 and 3.162 Vrms read −0.06,
      −19.76 and +9.95 dB.
    - A 1 kΩ resistor, two-wire: 995.16 Ω in autorange (1.5 s for the first
      reading, then 0.7 s) and on the 3 kΩ range, 995.16 Ω with the filter off
      (0.1 s), 994.93 Ω at 4½ digits, 995.22 Ω on the 30 kΩ range.
    - Display text: `BENCHLOOM` and `MODEL 199` (the space sent as `@`) showed
      as sent, and `display_normal` brought the readings back.
    - A reading taken right after a status or error word, or after a setting,
      followed a source change made in between: it is not left over.
- **Not covered:** the data store (`B1`, `B2`, `I`, `Q`), scan and step modes
  (`N9` to `N28`), ratio (`O2`, `O3`), SRQ masks, front-panel button presses
  (`H`), Translator words, calibration (`V`/`C`) and saving defaults (`L0`, `L1`).
- **Source:** Keithley Model 199 System DMM/Scanner Instruction Manual, document
  number 199-901-01 Rev. D (fourth printing, July 1987): section 3 (Table 3-8
  command summary pp. 3-14 and 3-15, Table 3-9 ranges, Table 3-7 defaults,
  paragraph 3.9.12 and Figure 3-6 data format, Figure 3-7 serial poll byte,
  Figure 3-8 U0 status word, Figure 3-9 U1 error word, Table 3-12 hold-off
  times, Table 3-16 scanner commands), paragraphs 2.6.3 (filter and resolution)
  and 2.6.6 (resistance), p. 2-15 (dB reference).

## Uncertain

- The manual gives readings as `-1.234567E+0`; the tested 199 sends fixed-point
  readings in engineering form, e.g. `NDCV-000.0003E+0` and `NDCV-110.3818E-3`.
  The driver reads both.
- The manual's zero example (`V1X` then `Z1X` giving a 1 V baseline, p. 3-17)
  contradicts its own text (`Z2` uses the value). The driver sends `V` and `Z2`,
  as the text says, and that worked on the bench.
