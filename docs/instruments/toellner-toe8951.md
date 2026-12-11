# Toellner TOE 8951 and TOE 8952 power supplies (`toellner.toe8951_20`, `toellner.toe8951_40`, `toellner.toe8951_60`, `toellner.toe8951_80`, `toellner.toe8951_130`, `toellner.toe8952_20`, `toellner.toe8952_40`, `toellner.toe8952_60`, `toellner.toe8952_80`, `toellner.toe8952_130`)

- **Connection:** the RS-232 port on the back, e.g.
  `serial://COM6?baud=57600&rtscts=1`. The baud rate (1200 to 57600), data format,
  stop bits and protocol are set on the supply in MENU, Remote, RS-232 Setting; the
  resource must match: `rtscts=1` for RTS/CTS, nothing extra for Xon/Xoff (the
  factory setting, 9600 baud, 8 bits, 1 stop bit). Both ends are DTEs, so the cable
  must be a null-modem (crossover) one, or a straight cable with a null-modem
  adapter: with a straight cable nothing answers and the PC sees CTS and DSR low.
  MENU, Remote, Interface must be RS-232 (the power-on display names it). The USB,
  LAN and GPIB options were not tried.
- **Models:** one device type per voltage version: TOE 8951-20 (20 V / 40 A),
  -40 (40 V / 20 A), -60 (60 V / 14 A), -80 (80 V / 10 A) and -130 (130 V / 6 A),
  all 400 W. They differ in the setting steps (chapter 10.1: 5 mV / 10 mA,
  10 mV / 5 mA, 10 mV / 2 mA, 20 mV / 2 mA, 20 mV / 1 mA), which the driver checks.
  The limits are read from the supply. A supply whose `*IDN?` names another
  model or version is refused with the device type to pick instead. The
  dual-output TOE 8952 has two outputs of 200 W each: -20 (2x 20 V / 20 A), -40
  (2x 40 V / 10 A), -60 (2x 60 V / 7 A), -80 (2x 80 V / 5 A) and -130
  (2x 130 V / 3 A), with steps of 5 mV / 5 mA, 10 mV / 2 mA, 10 mV / 1 mA,
  20 mV / 1 mA and 20 mV / 1 mA (chapter 10.2).
- **TOE 8952** (written from the manual, not tried on one): every command that
  acts on one output takes the output, 1 or 2, as its first argument, e.g.
  `set_voltage(2, 12)` or `measure_current(1)`; the driver selects it with
  `INST:NSEL` before each such command. `set_output` switches both outputs (the
  supply has one switch) and waits for both. `set_tracking` couples output 2's
  voltage to output 1's in the ratio the two voltages had when tracking was
  switched on (wire + of output 1 to - of output 2 for a symmetrical supply, 2.9);
  while it is on, output 2's voltage is refused (the supply would answer -221),
  tracking is refused while output 1 is at 0 V (no ratio), and a voltage on
  output 1 that would take output 2 above its limit or OVP level is refused.
  After a tracked change the driver waits for output 1 only: what output 2's
  `VOLT?` reports while tracking is not documented. `get_mode(output)` reads
  `STAT:QUES:INST:ISUM<n>:COND?`, `get_tripped_protections` names the output that
  tripped. The device entry has `remote_sense_1` and `remote_sense_2` instead of
  `remote_sense`. The limits (expected 82 V, 5.05 A, 10 to 205 W on the -80) are
  read from output 1; the waits use the TOE 8951's bench figures.
- **At the start** the driver sends ^C, the RS-232 device clear (the supply answers
  `&DCL`), then `SYST:REM` (in local mode the supply refuses every setting, even
  `*CLS`), clears the error queue, checks `*IDN?`, switches a supply set to the
  Toellner short commands (COMP) to SCPI, and resets it (`*RST`): 0 V, 0 A, 410 W,
  OVP 88 V and off, limits at maximum, internal sense, slow slew, output off. The
  reset keeps the averaging mode, so the device entry's `averaging` (off by
  default) is set afterwards, and so is `remote_sense`: the supply cannot tell
  whether sense leads are connected. Then it reads the limits (`VOLT? MAX` and
  the others).
- **Commands:**
    - Output: `set_voltage`, `get_voltage_setting`, `set_current`,
      `get_current_setting`, `set_output`, `is_output_on`, `wait_settled`.
    - Limits: `set_voltage_limit`, `get_voltage_limit`, `set_current_limit`,
      `get_current_limit` (the highest setpoints the supply and its front panel
      accept), `set_power_limit`, `get_power_limit` (CP mode above it, 20 to
      410 W).
    - Overvoltage protection: `set_ovp` (3 to 88 V on the -80, steps of 0.1 V),
      `get_ovp`, `set_ovp_enabled`, `is_ovp_enabled`.
    - Measuring: `measure_voltage`, `measure_current`, `measure_power`,
      `set_averaging`, `is_averaging`, `get_mode` (CV, CC, CP or OFF),
      `get_tripped_protections` (over-voltage, over-temperature since the last
      call).
    - `set_remote_sense`, `is_remote_sense`, `set_fast_slew`, `is_fast_slew`,
      `set_external_control`, `is_external_control` (the ANALOG I/O socket).
    - Stored settings: `save_state(1-99)`, `recall_state(0-99)` (0 is the reset
      setting), `get_setup` (`*LRN?`).
    - `set_display`, `is_display_on`, `set_brightness` (0 to 1 in steps of 0.05),
      `get_brightness`, `set_front_panel_lock` (also the LOCAL key), `beep`,
      `self_test`, `reset`, and the common SCPI commands.
- **Values the supply would round or change without an error** are checked first
  and refused with the values it takes: setpoints off the version's steps (the
  supply rounds to the nearest step: 12.35 V becomes 12.36 V on the -80, 1 mA
  becomes 2 mA), power limit and OVP off 0.1 steps, brightness off 0.05 steps,
  negative values (the supply makes them 0), and a voltage or current limit below
  its setpoint (the supply lowers the setpoint with it). A voltage above the
  voltage limit, or at or above the OVP level while OVP is on (it would trip at
  once), and an OVP level at or below the voltage are refused too.
- **Waiting:** `*OPC?` answers at once, so after each change that moves an output
  that is on (voltage, current, power limit, output on or off, recall, external
  control) the driver reads `MEAS:VOLT?` and `STAT:QUES:COND?` until the voltage
  is within the setting and measuring accuracy of the setpoint twice in a row, or
  the supply is in CC or CP mode and the reading has stopped moving (0 V after
  output off). The device entry's `wait_for_output = false` turns this off. On the
  bench (TOE 8951-80, 34410A as the only load): a rising voltage is limited by the
  current setpoint charging about 1.1 mF, 0 to 80 V took 0.85 s at 0.1 A, 70 ms
  at 1 A, 10 ms at 10.1 A, and 84 ms at 0.1 A with fast slew; falling with no load
  80 to 1 V took 0.19 s, 80 to 0 V 0.27 s, the same after output off. The readings
  change every 40 ms; with averaging on a reading needs 1.3 s after a step. The
  longest wait is worked out from these figures and the setpoints (twice the
  estimate plus 1 s); when it runs out the driver sends a device clear and reports
  the voltage it read; no error is left behind, and the supply goes on towards the
  setpoint.
- **When a test ends** the driver switches the output off (unless the device entry
  has `leave_output_on = true`), switches the display on, puts a COMP language
  back, and gives the front panel back (`SYST:LOC`; checked on the bench: the
  supply is in local and its keys work).
- **Errors:** the driver reads the whole error queue after each setting and
  reports every error with its text and its meaning from the manual's error list,
  e.g. `552 Setting limited (a voltage or current outside the voltage or current
  limit)`. A raw `query` that gets no reply is ended with a device clear and its
  errors are reported.
- **Source:** Toellner TOE 8951 / TOE 8952 Instruction Manual and Programming
  Manual, 8950E-Manual-Rev17: chapter 4 (remote control, the SCPI and IEEE 488.2
  commands), 6.3 (error list) and 10.1 (specifications). Everything was tried on a
  TOE 8951-80 (firmware 1.21-1.20) over RS-232 at 57600 baud with RTS/CTS, through
  a CH340 USB-serial cable and a null-modem adapter, with an Agilent 34410A on the
  output.
- **Seen on the supply, unlike the manual:**
    - The limits are 2.5 % above the rating for voltage (82 V), 1 % for current
      (10.1 A) and 410 W for power; up to half a step beyond them is taken.
    - Setpoints are rounded to the nearest step of the specification, not to the
      digits of the reply (the -80 replies `012.34` but sets 20 mV steps).
    - `*RST` keeps the averaging mode, the brightness and display on/off; the
      manual's table of standard settings seems to list averaging as off.
    - Switching the output on after the OVP tripped is accepted (no -221) and trips
      again at once while the voltage is still above the level.
    - The error queue holds each distinct error only once; 25 equal errors leave
      one entry.
    - `M?` (a short command) separates voltage and current with a comma, not a
      semicolon.
    - In the COMP language `SYST:ERR?` and the SCPI queries get no reply (`ERR?`
      works); `SYST:LANG` works in both.
    - The self-test (`*TST?`, 0.68 s) of the bench unit answers 1 with -330 and 606
      "Calibration data failed" every time; the output switches on all the same and
      was within the specification (80 V read 80.015 V on the 34410A).
    - At a current setpoint of 0 A with the output on the 34410A read about
      -0.28 V.
    - With averaging on, one reading right after a step came back as the new
      setpoint while the following ones were far from it; the driver's wait needs
      two readings in a row.
- **Pitfalls:**
    - With the front panel locked (`set_front_panel_lock(True)`), the LOCAL key
      only shows "550 Remote with Local Lockout" on the display (tried); the error
      is not queued, so a test does not see that someone pressed it.
    - A query the supply does not know or with a wrong parameter (`*OPT?`,
      `VOLT? 5`, `MEAS:VOLT? MAX`) gets no reply, only an error in the queue.
    - `recall_state` keeps the output on or off as it is: with the output on the
      recalled values apply at once.
    - Remote sense without the sense leads connected makes the supply report a
      sense error and switch off; the driver switches it only when told to.
    - Below about 10 mA the output does not rise: the supply draws about 6 mA itself.
    - The bench's CH340 cable refused to open again with the settings it was last
      closed with, and to change the timeout while open (a reply was lost and the
      supply logged an RS-232 framing error); the serial transport retries at other
      baud rates and the driver never changes the timeout.
- **Not tried:** any TOE 8952; a real load (CC from a load, CP mode, thermal
  protection), remote sense with leads, external analog control with a signal,
  the other voltage versions, firmware other than 1.21-1.20, COMP set from the
  front-panel menu (only with `SYST:LANG COMP`), the Xon/Xoff protocol, and the
  USB, LAN and GPIB options.
- **Not covered:** calibration, the status enable and transition registers,
  parallel poll, and the arbitrary-function option (sequences, triggers).
