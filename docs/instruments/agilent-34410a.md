# Agilent 34410A / 34411A multimeter (`hp.34410a`)

- **Connection:** GPIB, e.g. `prologix://COM9/10` through an AR488 (22 is the
  factory address) or `visa://GPIB0::22::INSTR`; or USB, USB id 0957:0607
  (`usbtmc://0957:0607`, or `usbtmc://0957:0607/<serial>` when several meters are
  connected; `visa://USB0::0x0957::0x0607::<serial>::INSTR`). Without a vendor VISA,
  USB needs the WinUSB driver on Windows (Zadig, see
  [Connecting instruments](connections.md)); `usbtmc://` and `visa://` then both
  work. Keysight's IO Libraries install their own driver instead, and then only
  `visa://` works. Or LAN: `tcp://<address>:5025` (the SCPI socket) or
  `visa://TCPIP0::<address>::inst0::INSTR` (VXI-11, works with pyvisa-py alone).
  On a direct cable the meter may not get an address from the PC: in Utility, I/O
  Config, LAN Settings, turn DHCP and Auto IP off and give it a fixed address in
  the PC's network (192.168.137.50 next to Windows' connection sharing,
  192.168.137.1).
- **At the start** the driver sends a device clear (ending a measurement another
  program may have left running), clears the error queue, checks `*IDN?` and
  resets the meter (`*RST`): DC volts, autorange, NPLC 1, autozero on, 10 MΩ input,
  20 Hz AC filter, 0.1 s gate, 4-wire RTD with R0 = 100 Ω, °C, automatic trigger
  delay. The device entry's `nplc` sets another integration time.
- **Commands:**
    - Measurements: `measure` (present function), `measure_dc_voltage`,
      `measure_ac_voltage`, `measure_dc_current`, `measure_ac_current`,
      `measure_resistance`, `measure_resistance_4wire`, `measure_frequency`,
      `measure_period`, `measure_capacitance`, `measure_temperature`,
      `measure_continuity`, `measure_diode`; `measure_many(count)` (up to 50000,
      in one reply). Each function keeps its own range, NPLC and null in the meter.
    - Function and range: `set_function`, `get_function`, `set_range(value)` (the
      meter picks the smallest range that holds the value, to 120 %; returns the
      range chosen; for frequency and period it is the input's AC voltage range),
      `set_autorange`, `get_range`.
    - Integration and filters: `set_nplc` (0.006, 0.02, 0.06, 0.2, 1, 2, 10, 100;
      the 34411A also 0.001 and 0.002), `set_aperture(seconds)`, `set_autozero`
      (on, off, once), `set_high_impedance` (over 10 GΩ on the 100 mV to 10 V
      ranges), `set_ac_filter` (3, 20 or 200 Hz, also for frequency and period),
      `set_gate_time` (0.001 to 1 s), `set_offset_compensation`.
    - Null: `set_null(value)`, `null_next_reading` (e.g. with shorted leads),
      `null_off`.
    - Temperature: `set_temperature_probe(probe, r0)` (rtd_4wire, rtd_2wire,
      thermistor_4wire, thermistor_2wire), `set_temperature_unit` (C, F, K).
    - Math: `set_dbm(reference_ohms)`, `set_db(reference_dbm)`,
      `start_statistics`, `get_statistics` (count, average, min, max, sdev,
      peak to peak), `math_off`.
    - `set_trigger_delay`, `set_trigger_delay_auto`, `display_text(text, line)`,
      `display_normal`, `set_display`, `front_terminals`, `self_test`, `reset`,
      and the common SCPI commands.
- **Overload** and an open input (`±9.9E+37`) return infinity. Frequency and period
  read 0 when there is no signal, after about 2 s.
- **Waiting:** the driver works out how long a reading may take from what the meter
  reports: its trigger delay (`TRIG:DEL?`, which in automatic mode is the settling
  time of the function), the integration time (doubled with autozero and offset
  compensation), the gate time, and a second for autoranging. On the bench at
  50 Hz: 0.13 s at 1 NPLC, 4 s at 100 NPLC, 3.3 s for AC volts with the 3 Hz filter;
  1000 readings at 0.006 NPLC came through the AR488 in 1 s. The meter sends a
  series only when its last reading is taken, and an adapter waits at most 32 s
  (AR488) or 3 s (Prologix) for one reply, so anything that may take longer is
  started with `INIT` and fetched once the meter reports all readings in memory
  (1000 readings at 1 NPLC: 48 s). Over USB there is no such limit and the
  driver waits for the reply to `READ?` (the same 1000 readings: 46 s). A reading
  that does not come is ended with a device clear; while a `READ?` runs the meter
  takes no other command over USB or LAN, not even `ABOR`. Over `tcp://` the
  device clear opens a new connection, which ends the measurement too; the control
  port the meter names (`SYST:COMM:LAN:CONT?`, 5000) does not answer on firmware
  2.06.
- **When a test ends** the driver clears any text from the display and switches it
  back on; the meter itself has no output to switch off.
- **Source:** Agilent 34410A/11A Benutzerhandbuch (German User's Guide), part no.
  34410-90411, third edition, June 2012, chapters 2 and 5. The SCPI reference is a
  separate help file; the temperature probe commands, reply formats, rounding and
  timings were read from a 34410A (firmware 2.06) through an AR488.
- **Seen on the meter, unlike the manual:**
    - The AC volts range goes up to 1000 (`VOLT:AC:RANG? MAX`); the manual says
      750 V. The driver asks the meter for its ranges.
    - The automatic trigger delay for DC volts at 1 NPLC is 0.16 ms; the manual's
      table says 160 ms.
- **Pitfalls:**
    - A query the meter does not know (`*OPT?`, `FRES:ZERO:AUTO?`) gets no reply at
      all, so a raw `query` of it waits until the timeout. 4-wire resistance always
      autozeroes.
    - The meter rounds values between its steps: NPLC up, AC filters down, dBm
      reference resistances up. The driver only offers the listed values.
    - Turning null on does not take a value: use `null_next_reading`.
- **Not covered:** limit tests (they only show in a status register; use
  Benchloom's checks), external and bus triggers, the 34411A's level trigger and
  pre-trigger, the data logger and stored states, calibration.
