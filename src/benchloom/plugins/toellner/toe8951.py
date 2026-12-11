# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""Toellner TOE 8951 single-output 400 W and TOE 8952 dual-output 2x 200 W power
supplies, and simulators for them.

Commands are from the Toellner "TOE 8951 / TOE 8952 Instruction Manual and
Programming Manual" (8950E-Manual-Rev17), chapter 4 (remote control: IEEE 488.2
common commands, the SCPI command set and the error list in 6.3) and chapter 10
(specifications: the setting resolution of each voltage version, 10.1 and 10.2).

The TOE 8952 has the same commands for each of its two outputs (parts I and II),
which are selected first with INST:NSEL 1|2 (4.7, 4.8.3); OUTP switches both
outputs, *LRN? lists both, and OUTP:TRAC couples output II's voltage to output I's
(tracking, 2.3.5 and 2.9). Its CV/CC/CP and OVP bits are in
STAT:QUES:INST:ISUM<n> (4.8.7, 4.8.9). The TOE8952 class below is written from the
manual and the TOE 8951's bench findings; no TOE 8952 was at hand.

Every command was tried on a TOE 8951-80 (serial 80133, firmware 1.21-1.20, the
manual's example shows 3.50-3.50) over its RS-232 port at 57600 baud, 8 data bits,
1 stop bit, RTS/CTS, through a CH340 USB-serial cable and a null-modem adapter,
with an Agilent 34410A (10 MΩ) on the output as the only load:

- RS-232 needs a null-modem (crossover) connection: both ends are DTEs. With a
  straight cable nothing answers and the PC's CTS and DSR stay low. With RTS/CTS
  set on the supply the resource needs ``rtscts=1``.
- ^C (0x03) is the RS-232 device clear: the supply answers "&DCL" (in 25 ms) and
  drops its input and output buffers.
- In local mode every command that is not a query is refused with -201 "Invalid
  while in local", *CLS and *RST included; queries are answered. So the driver
  sends SYST:REM (on its own line, as the manual asks) before anything else, and
  SYST:LOC when the test ends, which gives the front panel back.
- A query the supply does not know (*OPT?, the TOE 8952's INST? and OUTP:TRAC?,
  the short command M? while the language is SCPI) or one with a wrong parameter
  (VOLT? 5, MEAS:VOLT? MAX) gets no reply, only an error in the queue. The driver
  sends only queries the supply answered; a raw query that gets no reply is ended
  with a device clear and its errors are reported.
- The error queue keeps each distinct error once: the same error twice in a row,
  or 25 times, is queued once (the manual speaks of 20 entries and "Queue
  overflow"). Errors come with text, e.g. -222,"Data out of range".
- ``VOLT? MAX`` and the others give the limits: 0 to 82 V, 0 to 10.1 A, 20 to 410 W,
  OVP 3 to 88 V (the ratings are 80 V, 10 A, 400 W). The driver reads them at
  connect instead of keeping a table. Up to half a step above a maximum is taken
  (82.004 V), beyond it -222.
- Values the supply changes without an error, which the driver therefore checks:
  setpoints are rounded to the nearest step of the specification (TOE 8951-80:
  20 mV, 2 mA; 12.35 V gives 12.36, 12.349 gives 12.34, 1 mA gives 2 mA; power and
  OVP 0.1 W / 0.1 V; display brightness 0.05). A negative voltage, current,
  voltage or current limit or brightness becomes 0. Lowering the voltage limit
  below the voltage setpoint lowers the setpoint with it (the same for current).
  The driver refuses values off the steps, negative values and limits below the
  setpoint, and says which values the supply takes.
- Refused with an error: a voltage above the voltage limit (552 "Setting
  limited", unchanged), a power limit below 20 W (-222), OVP outside 3-88 V
  (-222), *SAV 0 (-222), *RCL of an empty location (-314), VOLT:SLEW:STAT ON
  (-220: it takes 0, 1, SLOW or FAST), a unit after a number (-101).
- With OVP on, a voltage above the OVP level trips it at once (504
  "Overvoltage detection at output"): the output goes off, STAT:QUES? shows 512.
  OUTP ON is then accepted (not -221 as the manual says) and trips again while
  the voltage is still above the level. The driver refuses a voltage at or above
  the OVP level while OVP is on, and an OVP level at or below the voltage.
- *RST: 0 V, 0 A, 410 W, OVP 88 V and off, limits 82 V / 10.1 A, internal sense,
  external control off, slow slew, output off. It keeps the averaging mode, the
  display brightness and display on/off (the manual's table of standard settings
  seems to list averaging as off). The supply cannot tell whether sense leads
  are connected, so the device entry's ``remote_sense`` and ``averaging`` are set
  after each reset.
- *TST? takes 0.68 s; on this unit it answers 1 and queues -330 "Self-test
  failed" and 606 "Calibration data failed", every time. The output switches on
  all the same and is within the specification (80 V read 80.016 V on the
  34410A, 1 V 0.993 V). The test changes no setting. The driver returns the errors.
- Waits. *OPC? answers at once, so the driver watches the output instead: after a
  change that moves an output that is on it reads MEAS:VOLT? and STAT:QUES:COND?
  (about 10 ms each) until the voltage is within the setting plus measuring
  accuracy of the setpoint, or the supply is in CC or CP mode and the reading has
  stopped moving. Measured with the 34410A at 1 ms per reading, no load: a rising
  voltage is limited by the current setpoint charging about 1.1 mF (0 to 80 V
  takes 0.85 s at 0.1 A, 70 ms at 1 A, 10 ms at 10.1 A; with FAST slew 84 ms at
  0.1 A); at 10 mA it did not rise at all (the supply draws about 6 mA itself at
  0 V). Falling with no load: 80 to 1 V in 0.19 s, 80 to 0 V in 0.27 s, the same
  after OUTP OFF. The readings change every 40 ms (the display three times a
  second); with averaging on a reading needs 1.3 s after a step to settle. The
  longest wait is worked out from these figures; when it runs out the driver sends
  a device clear and reports the voltage it read.
- *RCL keeps the output on or off as it is (the manual says the output state is
  not stored), so recalling a stored setting with the output on applies it at
  once. On the bench location 1 held 80 V / 10 A.
- The USB-serial cable (CH340) refused to open COM6 with the settings it was last
  closed with; the serial transport's retry at another baud rate handles that.
- SYST:RWL locks the LOCAL key: pressing it shows "550 Remote with Local Lockout"
  on the display only; nothing is queued.
"""

from __future__ import annotations

import inspect
import math
import re
import time
import typing
from contextlib import contextmanager
from dataclasses import dataclass

from benchloom import CommandError, Param, ScpiDevice, command
from benchloom.scpi import ScpiSimulator, SimError
from benchloom.transports import PrologixTransport, SerialTransport


@dataclass(frozen=True)
class Ratings:
    volts: float  # rated, for the texts; the limits are read from the supply
    amps: float
    volt_step: float  # setting resolution, chapter 10.1
    amp_step: float
    volt_tolerance: float  # setting plus measuring accuracy offset, chapter 10.1
    fall_seconds: float  # "VRated -> 1 V no-load", chapter 10.1


# chapter 10.1 "Technical specifications single-output power supply TOE 8951"
MODELS = {
    "TOE8951-20": Ratings(20, 40, 0.005, 0.010, 0.025, 0.030),
    "TOE8951-40": Ratings(40, 20, 0.010, 0.005, 0.050, 0.050),
    "TOE8951-60": Ratings(60, 14, 0.010, 0.002, 0.075, 0.100),
    "TOE8951-80": Ratings(80, 10, 0.020, 0.002, 0.100, 0.200),
    "TOE8951-130": Ratings(130, 6, 0.020, 0.001, 0.140, 1.5),
}
# chapter 10.2 "Technical specifications dual-output power supply TOE 8952", per output
MODELS_8952 = {
    "TOE8952-20": Ratings(20, 20, 0.005, 0.005, 0.025, 0.030),
    "TOE8952-40": Ratings(40, 10, 0.010, 0.002, 0.050, 0.050),
    "TOE8952-60": Ratings(60, 7, 0.010, 0.001, 0.075, 0.100),
    "TOE8952-80": Ratings(80, 5, 0.020, 0.001, 0.100, 0.200),
    "TOE8952-130": Ratings(130, 3, 0.020, 0.001, 0.140, 1.5),
}
POWER_STEP = 0.1
OVP_STEP = 0.1
BRIGHTNESS_STEP = 0.05
OVERFLOW = 99999.0  # "If the measured value exceeds the range limit" (4.8.4)
GAIN_TOLERANCE = 0.002  # 0.1 % setting plus 0.1 % measuring accuracy
OUTPUT_CAPACITANCE = 1.1e-3  # F, from the rise times on the bench (TOE 8951-80)
MIN_CHARGE = 0.05  # A: below this the wait is worked out as if it were 50 mA
AVERAGING_SECONDS = 1.3  # an averaged reading after a step (bench)
POLL = 0.04  # the readings change every 40 ms
WAIT_MARGIN, WAIT_EXTRA = 2.0, 1.0
SELF_TEST_WAIT = 5.0
LOCATIONS = 99
# STAT:QUES:COND? bits (4.8.7): CV 1, CC 2, CP 8, OT 16, OV 512
CV, CC, CP, OT, OV = 1, 2, 8, 16, 512

# Error list, chapter 6.3 of the manual: what each code means
ERRORS = {
    -100: "a command error that cannot be specified in more detail",
    -101: "an invalid character in the command, e.g. #, %, & or $ (or a unit after a "
          "number)",
    -102: "invalid syntax, e.g. a command that does not begin with a letter",
    -108: "a parameter was sent to a command that takes none",
    -109: "a parameter is missing",
    -111: "the separator (usually a space) is missing after the command",
    -113: "the command is not known to the supply",
    -200: "an execution error that cannot be specified in more detail",
    -201: "the supply is in local mode",
    -220: "a wrong or incorrect parameter",
    -221: "settings conflict: the output cannot be switched on (thermal protection, "
          "sensor, OVP tripped, interlock/inhibit, tracking or calibration data)",
    -222: "a numeric parameter is outside the valid range",
    -300: "a device-specific error, or a measurement out of range",
    -314: "saving or recalling a setting failed (e.g. an empty memory location)",
    -330: "the self-test (*TST?) failed",
    -350: "the error queue is full",
    -361: "RS-232 parity error",
    -362: "RS-232 framing error (e.g. a wrong baud rate)",
    -363: "RS-232 input buffer overrun",
    -364: "RS-232 cache buffer overrun",
    -370: "an interface data transmission error",
    -371: "the interface input buffer overran",
    -400: "a query error (a query sent without '?', or '?' on a command that has no "
          "query form)",
    -410: "new commands came before the reply to a query was read; the reply was "
          "dropped",
    -420: "the supply was addressed to talk without a query",
    501: "thermal overload: the output was switched off",
    502: "the temperature sensor failed",
    503: "more than 60 V at the output while it is off",
    504: "the overvoltage protection tripped and switched the output off",
    510: "a primary current overload for more than 2 s",
    511: "the power limit was exceeded for more than 4 s",
    512: "the maximum current was exceeded for more than 10 s",
    513: "the maximum voltage was exceeded for more than 1 s",
    520: "a sense error: the output was switched off (check the sense leads)",
    521: "a command longer than 509 characters",
    522: "replies longer than 510 characters",
    550: "the front panel is locked (local lockout)",
    551: "manual operation is locked (SHIFT LOCK)",
    552: "a voltage or current outside the voltage or current limit",
    600: "a device error found at power-on",
    601: "a control processor was not recognized at power-on",
    602: "different program versions in the control processors",
    603: "a program memory failed",
    604: "a data memory failed",
    605: "the stored device settings are faulty",
    606: "the calibration data are faulty: a recalibration is needed",
    607: "the firmware of the programmable logic does not match the software",
    608: "the calibration security code is faulty and was set to unlocked",
}


def _meaning(reply: str) -> str:
    """'552,"Setting limited"' -> '552 Setting limited (a voltage or current ...)'."""
    code_text, _, text = reply.partition(",")
    try:
        code = int(float(code_text))
    except ValueError:
        return reply
    text = text.strip().strip('"')
    meaning = ERRORS.get(code)
    return f"{code} {text}" + (f" ({meaning})" if meaning else "")


def _on_steps(value: float, step: float) -> bool:
    return abs(round(value / step) * step - value) <= step * 1e-6


def _steps_text(value: float, step: float, unit: str) -> str:
    low = math.floor(value / step + 1e-9) * step
    return f"{low:.4g} or {low + step:.4g} {unit}"


def _read_within(transport, seconds: float) -> str:
    """Read one line, waiting up to ``seconds``, at the port's own timeout: changing
    the timeout re-applies the port settings, and on the bench's CH340 cable that
    lost a reply and left an RS-232 framing error (-362) in the supply."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return transport.read()
        except TimeoutError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)  # a simulator times out at once


class TOE8951(ScpiDevice):
    MODELS = MODELS
    SERIES = "TOE8951"
    model = "TOE8951"  # the voltage version, e.g. TOE8951-80, is read from *IDN? at connect

    @property
    def ratings(self) -> Ratings:
        """The setting steps of the voltage version found at connect."""
        try:
            return self.MODELS[self.model]
        except KeyError:
            raise CommandError("not connected: the voltage version is read from *IDN? "
                               "at connect") from None

    # --- life of the device ---------------------------------------------------------
    def connect(self) -> None:
        self._restore_language = ""
        self._device_clear()
        # in local mode every command but a query is refused (-201): remote first,
        # on its own line (4.8.5)
        self.transport.write("SYST:REM")
        self.transport.write("*CLS")
        identity = self.transport.query("*IDN?").strip()
        match = re.search(r"^TOELLNER,\s*(TOE895\d)-(\d+)\s*,", identity, re.I)
        if not match:
            raise CommandError(f"this is not a Toellner TOE 8951 or TOE 8952: *IDN? "
                               f"answered {identity!r}")
        series = match.group(1).upper()
        found = f"{series}-{match.group(2)}"
        if series != self.SERIES:
            raise CommandError(f"this is a {found}: pick the Toellner TOE {series[3:]} "
                               f"device type, not the TOE {self.SERIES[3:]}")
        if found not in self.MODELS:
            raise CommandError(f"this is a {found}, a voltage version this driver does not "
                               f"know (it knows {', '.join(self.MODELS)})")
        self.model = found
        self.firmware = identity.rsplit(",", 1)[-1].strip()
        language = self.transport.query("SYST:LANG?").strip().upper()
        if language.startswith("COMP"):
            # the Toellner short commands: switch to SCPI, back when the test ends
            self.transport.write("SYST:LANG CIIL")
            self._restore_language = "COMP"
        self._reset()
        self.max_volts = self.ask_number("VOLT? MAX")
        self.max_amps = self.ask_number("CURR? MAX")
        self.min_watts, self.max_watts = self.ask_number("POW? MIN"), self.ask_number(
            "POW? MAX")
        self.min_ovp, self.max_ovp = self.ask_number("VOLT:PROT? MIN"), self.ask_number(
            "VOLT:PROT? MAX")
        self.check_errors()

    def _reset(self) -> None:
        """*RST, then what it changes that the supply cannot know: the sense leads, and
        the averaging it keeps from before."""
        commands = ["*RST", "SENS:AVER " + ("1" if self.settings.get("averaging") else "0")]
        if self.settings.get("remote_sense", False):
            commands.append("SENS:VOLT:DET EXT")
        self._set(*commands)

    def close(self) -> None:
        # output off, display on, language back, and the front panel to the user
        if not self.leave_output_on():
            self.transport.write("OUTP 0")
        self.transport.write("DISP 1")
        if getattr(self, "_restore_language", ""):
            self.transport.write("SYST:LANG " + self._restore_language)
        self.transport.write("SYST:LOC")

    def identify(self) -> str:
        state = "on" if self._output_on() else "off"
        return (f"{self.model} (firmware {self.firmware}): "
                f"{self.ask_number('VOLT?'):g} V, {self.ask_number('CURR?'):g} A, "
                f"output {state}")

    # --- talking to the supply ------------------------------------------------------
    def _device_clear(self) -> None:
        if isinstance(self.transport, PrologixTransport) or not isinstance(
                self.transport, (SerialTransport, TOE8951Sim)):
            self.transport.device_clear()  # GPIB, USB, LAN (not tried)
            return
        # RS-232: ^C resets the interface and answers "&DCL" (4.8.5)
        self.transport.clear_input()
        self.transport.write_raw(b"")
        try:
            reply = _read_within(self.transport, 2.0)
        except TimeoutError:
            raise CommandError(
                "no reply to the device clear (^C): check the port settings against the "
                "supply's Remote menu (baud rate, data bits, stop bits; rtscts=1 for "
                "RTS/CTS), that RS-232 is its interface, and that the cable is a "
                "null-modem (crossover) one") from None
        if reply.strip() != "&DCL":
            raise CommandError(f"the device clear (^C) was answered with {reply!r}, not "
                               "&DCL")

    def _errors(self) -> list[str]:
        found = []
        for _ in range(22):  # 20 entries, "Queue overflow", and the end
            reply = self.transport.query("SYST:ERR?").strip()
            try:
                code = int(float(reply.split(",", 1)[0]))
            except ValueError:
                raise CommandError(f"unexpected reply to SYST:ERR?: {reply!r}") from None
            if code == 0:
                break
            found.append(reply)
        return found

    def check_errors(self) -> None:
        """Read the whole error queue; fail with every error in it and its meaning."""
        if not self.settings.get("check_errors", True):
            return
        found = self._errors()
        if found:
            raise CommandError("the supply reported: " + "; ".join(map(_meaning, found)))

    def _set(self, *commands: str) -> None:
        for text in commands:
            self.transport.write(text)
        self.check_errors()

    def _number(self, text: str) -> float:
        reply = self.transport.query(text).strip()
        try:
            value = float(reply)
        except ValueError:
            raise CommandError(f"{text} returned {reply!r}, not a number") from None
        return math.inf if value >= OVERFLOW else value

    @command("Read the next error of the supply's queue with its meaning from the "
             "manual ('0 No error' when there is none)")
    def get_error(self) -> str:
        return _meaning(self.transport.query("SYST:ERR?").strip())

    @command("Send a raw command and return the reply; a query the supply does not "
             "answer is ended with a device clear and its errors reported")
    def query(self, text: str) -> str:
        self.transport.write(text)
        try:
            return _read_within(self.transport, 2.0)
        except TimeoutError:
            self._device_clear()
            found = self._errors()
            raise CommandError(f"no reply to {text!r}" + (
                ": " + "; ".join(map(_meaning, found)) if found else "")) from None

    @command("Reset the supply (*RST): 0 V, 0 A, OVP off, limits at maximum, output off; "
             "then remote sense and averaging from the device entry")
    def reset(self) -> None:
        self._reset()

    # --- checks of the values the supply would change silently ------------------------
    def _check(self, value: float, low: float, high: float, step: float, unit: str,
               what: str) -> float:
        value = float(value)
        if not low - step / 2 < value < high + step / 2:
            raise CommandError(f"{what} {value:g} {unit}: the {self.model} takes "
                               f"{low:g} to {high:g} {unit}")
        if not _on_steps(value, step):
            raise CommandError(f"{what} {value:g} {unit}: the {self.model} sets it in "
                               f"steps of {step:g} {unit} and would round it: "
                               f"use {_steps_text(value, step, unit)}")
        return round(value / step) * step

    def _output_on(self) -> bool:
        return self.transport.query("OUTP?").strip() == "1"

    def _ovp_on(self) -> bool:
        return self.transport.query("VOLT:PROT:STAT?").strip() == "1"

    def _change_output(self, *commands: str) -> None:
        """Send settings that move the output, then wait for it if it is on."""
        self._set(*commands)
        if self.settings.get("wait_for_output", True) and self._output_on():
            self._wait_settled()

    # --- output -------------------------------------------------------------------------
    @command("Set the output voltage (in the setting steps of the supply's voltage "
             "version, up to the voltage limit); waits until the output has got there if "
             "it is on",
             params={"volts": Param(unit="V", min=0)})
    def set_voltage(self, volts: float) -> None:
        volts = self._check(volts, 0, self.max_volts, self.ratings.volt_step, "V",
                            "voltage")
        limit = self.ask_number("VOLT:LIM?")
        if volts > limit + 1e-9:
            raise CommandError(f"voltage {volts:g} V is above the voltage limit "
                               f"{limit:g} V (set_voltage_limit)")
        if self._ovp_on():
            ovp = self.ask_number("VOLT:PROT?")
            if volts >= ovp:
                raise CommandError(f"voltage {volts:g} V would trip the overvoltage "
                                   f"protection at {ovp:g} V")
        self._change_output(f"VOLT {volts:.6g}")

    @command("The output voltage setpoint (not a measurement)", unit="V")
    def get_voltage_setting(self) -> float:
        return self.ask_number("VOLT?")

    @command("Set the current setpoint: the supply works as a current source at this "
             "current (in the setting steps of the supply's voltage version, up to the "
             "current limit); waits for the "
             "output if it is on", params={"amps": Param(unit="A", min=0)})
    def set_current(self, amps: float) -> None:
        amps = self._check(amps, 0, self.max_amps, self.ratings.amp_step, "A", "current")
        limit = self.ask_number("CURR:LIM?")
        if amps > limit + 1e-9:
            raise CommandError(f"current {amps:g} A is above the current limit "
                               f"{limit:g} A (set_current_limit)")
        self._change_output(f"CURR {amps:.6g}")

    @command("The current setpoint (not a measurement)", unit="A")
    def get_current_setting(self) -> float:
        return self.ask_number("CURR?")

    @command("Switch the output on or off; waits until the output has got to its "
             "setpoint (or to 0 V when off)")
    def set_output(self, on: bool) -> None:
        self._set(f"OUTP {1 if on else 0}")
        if self.settings.get("wait_for_output", True):
            self._wait_settled()

    @command("Is the output switched on? (Off again after a protection tripped)")
    def is_output_on(self) -> bool:
        return self._output_on()

    @command("Wait until the output voltage has reached the setpoint, or the supply "
             "limits current or power and the voltage has stopped moving (0 V when the "
             "output is off). Done after each change that moves the output")
    def wait_settled(self) -> None:
        self._wait_settled()

    def _mode_bits(self) -> int:
        """CV 1, CC 2, CP 8 (and OT 16, OV 512) of the output."""
        return int(self.ask_number("STAT:QUES:COND?"))

    def _wait_settled(self) -> None:
        on = self._output_on()
        target = self.ask_number("VOLT?") if on else 0.0
        seconds = self._settle_seconds(on, target)
        tolerance = GAIN_TOLERANCE * target + self.ratings.volt_tolerance
        deadline = time.monotonic() + seconds
        last, steady, inside = None, 0, 0
        while True:
            volts = self._number("MEAS:VOLT?")
            mode = self._mode_bits() if on else 0
            if on and not mode & (CV | CC | CP) and not self._output_on():
                break  # a protection tripped: the error queue says which
            # two readings in a row: with averaging on, one reading right after a step
            # came back as the new setpoint while the next ones were far from it (bench)
            inside = inside + 1 if abs(volts - target) <= tolerance else 0
            if inside >= 2:
                break
            moved = last is None or abs(volts - last) > self.ratings.volt_step * 1.5
            steady = 0 if moved else steady + 1
            if mode & (CC | CP) and steady >= 3:
                break  # held by the current or power limit
            last = volts
            if time.monotonic() >= deadline:
                self._device_clear()
                self._errors()
                raise CommandError(f"the output did not settle at {target:g} V within "
                                   f"{seconds:.1f} s: it reads {volts:g} V")
            time.sleep(POLL)
        self.check_errors()

    def _settle_seconds(self, on: bool, target: float) -> float:
        """The longest wait: charging the output capacitance at the current setpoint,
        or discharging it, plus the averaging, with margin (figures from the bench)."""
        seconds = self.ratings.fall_seconds * 1.5 + 0.1
        if on:
            amps = max(self.ask_number("CURR?"), MIN_CHARGE)
            fast = self.transport.query("VOLT:SLEW:STAT?").strip() == "1"
            rise = OUTPUT_CAPACITANCE * target / amps
            seconds += min(rise, 0.1 + target / 1000) if fast else rise
        if self.transport.query("SENS:AVER?").strip() == "1":
            seconds += AVERAGING_SECONDS
        return seconds * WAIT_MARGIN + WAIT_EXTRA

    # --- limits ---------------------------------------------------------------------------
    @command("Set the voltage limit: the highest voltage setpoint the supply (and its "
             "front panel) accepts. Not below the voltage setpoint, which the supply "
             "would lower with it", params={"volts": Param(unit="V", min=0)})
    def set_voltage_limit(self, volts: float) -> None:
        volts = self._check(volts, 0, self.max_volts, self.ratings.volt_step, "V",
                            "voltage limit")
        setpoint = self.ask_number("VOLT?")
        if volts < setpoint - 1e-9:
            raise CommandError(f"voltage limit {volts:g} V is below the voltage setpoint "
                               f"{setpoint:g} V, which the supply would lower without a "
                               "word: lower the voltage first")
        self._set(f"VOLT:LIM {volts:.6g}")

    @command("The voltage limit", unit="V")
    def get_voltage_limit(self) -> float:
        return self.ask_number("VOLT:LIM?")

    @command("Set the current limit: the highest current setpoint accepted. Not below "
             "the current setpoint", params={"amps": Param(unit="A", min=0)})
    def set_current_limit(self, amps: float) -> None:
        amps = self._check(amps, 0, self.max_amps, self.ratings.amp_step, "A",
                           "current limit")
        setpoint = self.ask_number("CURR?")
        if amps < setpoint - 1e-9:
            raise CommandError(f"current limit {amps:g} A is below the current setpoint "
                               f"{setpoint:g} A, which the supply would lower without a "
                               "word: lower the current first")
        self._set(f"CURR:LIM {amps:.6g}")

    @command("The current limit", unit="A")
    def get_current_limit(self) -> float:
        return self.ask_number("CURR:LIM?")

    @command("Set the power limit (CP mode above it), in steps of 0.1 W; the supply "
             "takes 5 % to 102.5 % of its rated power", params={"watts": Param(unit="W")})
    def set_power_limit(self, watts: float) -> None:
        watts = self._check(watts, self.min_watts, self.max_watts, POWER_STEP, "W",
                            "power limit")
        self._change_output(f"POW {watts:.1f}")

    @command("The power limit", unit="W")
    def get_power_limit(self) -> float:
        return self.ask_number("POW?")

    # --- overvoltage protection -------------------------------------------------------
    @command("Set the overvoltage protection level (3 V to about 110 % of the rated "
             "voltage, steps of 0.1 V); while OVP is on it must be above the voltage "
             "setpoint", params={"volts": Param(unit="V")})
    def set_ovp(self, volts: float) -> None:
        volts = self._check(volts, self.min_ovp, self.max_ovp, OVP_STEP, "V", "OVP level")
        if self._ovp_on():
            setpoint = self.ask_number("VOLT?")
            if volts <= setpoint:
                raise CommandError(f"OVP level {volts:g} V is not above the voltage "
                                   f"setpoint {setpoint:g} V: OVP would trip")
        self._set(f"VOLT:PROT {volts:.1f}")

    @command("The overvoltage protection level", unit="V")
    def get_ovp(self) -> float:
        return self.ask_number("VOLT:PROT?")

    @command("Switch the overvoltage protection on or off; on only with its level above "
             "the voltage setpoint")
    def set_ovp_enabled(self, on: bool) -> None:
        if on:
            ovp, setpoint = self.ask_number("VOLT:PROT?"), self.ask_number("VOLT?")
            if ovp <= setpoint:
                raise CommandError(f"the OVP level {ovp:g} V is not above the voltage "
                                   f"setpoint {setpoint:g} V: OVP would trip")
        self._set(f"VOLT:PROT:STAT {1 if on else 0}")

    @command("Is the overvoltage protection on?")
    def is_ovp_enabled(self) -> bool:
        return self._ovp_on()

    # --- measuring ----------------------------------------------------------------------
    @command("Measure the output voltage (infinite on overflow)", unit="V")
    def measure_voltage(self) -> float:
        return self._number("MEAS:VOLT?")

    @command("Measure the output current (infinite on overflow)", unit="A")
    def measure_current(self) -> float:
        return self._number("MEAS:CURR?")

    @command("Measure the output power (infinite on overflow)", unit="W")
    def measure_power(self) -> float:
        return self._number("MEAS:POW?")

    @command("Average readings (on, about 1.3 s to settle after a change) or single "
             "samples (off, a new one every 40 ms)")
    def set_averaging(self, on: bool) -> None:
        self._set(f"SENS:AVER {1 if on else 0}")

    @command("Are readings averaged?")
    def is_averaging(self) -> bool:
        return self.transport.query("SENS:AVER?").strip() == "1"

    @command("Regulation mode: CV (constant voltage), CC (current), CP (power limit) or "
             "OFF (output off or tripped)")
    def get_mode(self) -> str:
        bits = self._mode_bits()
        if bits & CP or (bits & CC and bits & CV):
            return "CP"
        if bits & CC:
            return "CC"
        if bits & CV:
            return "CV"
        return "OFF"

    @command("Protections that tripped since the last call (or since connecting): "
             "'over-voltage', 'over-temperature', or an empty text")
    def get_tripped_protections(self) -> str:
        bits = int(self.ask_number("STAT:QUES?"))  # the event register, cleared by reading
        names = [name for bit, name in ((OV, "over-voltage"), (OT, "over-temperature"))
                 if bits & bit]
        return ", ".join(names)

    # --- other output settings --------------------------------------------------------
    @command("Remote sense: regulate at the load through the sense leads on the rear "
             "terminal block (only with them connected: without them the supply "
             "reports a sense error and switches off)")
    def set_remote_sense(self, on: bool) -> None:
        self._set(f"SENS:VOLT:DET {'EXT' if on else 'INT'}")

    @command("Is remote sense on?")
    def is_remote_sense(self) -> bool:
        return self.transport.query("SENS:VOLT:DET?").strip() == "EXT"

    @command("Fast voltage slew with small currents (on) or slow (off, the default): "
             "fast may overshoot")
    def set_fast_slew(self, on: bool) -> None:
        self._set(f"VOLT:SLEW:STAT {'FAST' if on else 'SLOW'}")

    @command("Is the fast voltage slew on?")
    def is_fast_slew(self) -> bool:
        return self.transport.query("VOLT:SLEW:STAT?").strip() == "1"

    @command("External analog control of voltage and current through the ANALOG I/O "
             "socket (on) or the programmed setpoints (off)")
    def set_external_control(self, on: bool) -> None:
        self._change_output(f"EXT {1 if on else 0}")

    @command("Is the external analog control on?")
    def is_external_control(self) -> bool:
        return self.transport.query("EXT?").strip() == "1"

    # --- stored settings ----------------------------------------------------------------
    @command("Store voltage, current, power limit, OVP, limits and modes in location 1 "
             "to 99 (the output on/off is not stored)",
             params={"location": Param(min=1, max=LOCATIONS)})
    def save_state(self, location: int) -> None:
        self._set(f"*SAV {int(location)}")

    @command("Recall a stored setting (0 is the *RST setting); the output stays on or "
             "off as it is, so with it on the recalled values apply at once",
             params={"location": Param(min=0, max=LOCATIONS)})
    def recall_state(self, location: int) -> None:
        self._change_output(f"*RCL {int(location)}")

    @command("All settings as the supply lists them (*LRN?), e.g. ':VOLT 005.00;:CURR "
             "00.100;...'")
    def get_setup(self) -> str:
        return self.transport.query("*LRN?").strip()

    # --- display and system -----------------------------------------------------------
    @command("Switch the display off or on (on again when the test ends)")
    def set_display(self, on: bool) -> None:
        self._set(f"DISP {1 if on else 0}")

    @command("Is the display on?")
    def is_display_on(self) -> bool:
        return self.transport.query("DISP?").strip() == "1"

    @command("Display brightness from 0 to 1 in steps of 0.05 (kept by *RST)",
             params={"level": Param(min=0, max=1)})
    def set_brightness(self, level: float) -> None:
        level = self._check(level, 0, 1, BRIGHTNESS_STEP, "", "brightness")
        self._set(f"DISP:BRIG {level:.2f}")

    @command("Display brightness, 0 to 1")
    def get_brightness(self) -> float:
        return self.ask_number("DISP:BRIG?")

    @command("Lock the front panel's LOCAL key too (on), or remote with LOCAL working "
             "(off); the front panel is given back when the test ends")
    def set_front_panel_lock(self, on: bool) -> None:
        self._set("SYST:RWL" if on else "SYST:REM")

    @command("Beep")
    def beep(self) -> None:
        self._set("SYST:BEEP")

    @command("Run the self-test (about 0.7 s): an empty text when it passes, otherwise "
             "the errors it found; settings and output are kept")
    def self_test(self) -> str:
        self.transport.write("*TST?")
        reply = _read_within(self.transport, SELF_TEST_WAIT).strip()
        found = self._errors()
        if reply == "0" and not found:
            return ""
        return "; ".join(map(_meaning, found)) or f"*TST? answered {reply}"


OUTPUT = Param(min=1, max=2, doc="the output: 1 (part I) or 2 (part II)")
# the commands that act on one output, as the manual's *LRN? lists them for each part
PER_OUTPUT = (
    "get_voltage_setting", "set_current", "get_current_setting", "wait_settled",
    "set_voltage_limit", "get_voltage_limit", "set_current_limit", "get_current_limit",
    "set_power_limit", "get_power_limit", "set_ovp", "get_ovp", "set_ovp_enabled",
    "is_ovp_enabled", "measure_voltage", "measure_current", "measure_power",
    "set_averaging", "is_averaging", "get_mode", "set_remote_sense", "is_remote_sense",
    "set_fast_slew", "is_fast_slew", "set_external_control", "is_external_control")


def _on_one_output(name: str):
    """The TOE 8951 command ``name`` as a TOE 8952 command with the output first."""
    single = getattr(TOE8951, name)

    def run(self, output, *args, **kwargs):
        with self._on(output):
            return single(self, *args, **kwargs)

    signature = inspect.signature(single)
    first, *rest = signature.parameters.values()
    run.__signature__ = signature.replace(parameters=[
        first, inspect.Parameter("output", inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                 annotation=int), *rest])
    run.__annotations__ = {"output": int, **typing.get_type_hints(single)}
    run.__name__ = run.__qualname__ = name
    run.__doc__ = single.__doc__
    meta = single.__benchloom_command__
    run.__benchloom_command__ = {**meta, "params": {"output": OUTPUT, **meta["params"]}}
    return run


class TOE8952(TOE8951):
    """The dual-output TOE 8952: the TOE 8951's commands with the output (1 or 2)
    first, one output switch for both, and tracking. Written from the manual: not
    tried on a TOE 8952."""

    MODELS = MODELS_8952
    SERIES = "TOE8952"
    model = "TOE8952"
    _selected = 0

    @contextmanager
    def _on(self, output: int):
        """Select one output (INST:NSEL, 4.8.3) for the commands sent inside."""
        if output not in (1, 2):
            raise CommandError(f"output {output!r}: the {self.model} has outputs 1 and 2")
        self.transport.write(f"INST:NSEL {int(output)}")
        self._selected = int(output)
        yield

    def _reset(self) -> None:
        commands = ["*RST"]
        averaging = "1" if self.settings.get("averaging") else "0"
        for output in (1, 2):
            commands += [f"INST:NSEL {output}", "SENS:AVER " + averaging]
            if self.settings.get(f"remote_sense_{output}", False):
                commands.append("SENS:VOLT:DET EXT")
        commands.append("INST:NSEL 1")  # the limits are read from output 1
        self._selected = 1
        self._set(*commands)

    def identify(self) -> str:
        parts = []
        for output in (1, 2):
            with self._on(output):
                parts.append(f"{output}: {self.ask_number('VOLT?'):g} V, "
                             f"{self.ask_number('CURR?'):g} A")
        tracking = ", tracking" if self._tracking() else ""
        state = "on" if self._output_on() else "off"
        return (f"{self.model} (firmware {self.firmware}): " + "; ".join(parts)
                + f"{tracking}, outputs {state}")

    def _mode_bits(self) -> int:
        # the CV/CC/CP and OVP bits of each output (4.8.7: STAT:QUES:COND has only OT)
        return int(self.ask_number(f"STAT:QUES:INST:ISUM{self._selected}:COND?"))

    def _tracking(self) -> bool:
        return self.transport.query("OUTP:TRAC?").strip() == "1"

    def _wait_both(self) -> None:
        if self.settings.get("wait_for_output", True):
            for output in (1, 2):
                with self._on(output):
                    self._wait_settled()

    @command("Set the output voltage of one output (in the setting steps of the "
             "supply's voltage version, up to its voltage limit); waits until the output "
             "has got there if it is on. "
             "Not output 2 while tracking is on: then it follows output 1",
             params={"output": OUTPUT, "volts": Param(unit="V", min=0)})
    def set_voltage(self, output: int, volts: float) -> None:
        if output == 2 and self._tracking():
            raise CommandError("output 2's voltage follows output 1 while tracking is on "
                               "(the supply would refuse it with -221): switch tracking "
                               "off first")
        if output == 1 and self._tracking():
            self._check_tracked(float(volts))
        with self._on(output):
            TOE8951.set_voltage(self, volts)

    def _check_tracked(self, volts: float) -> None:
        """Output 2 follows output 1 in the ratio of their setpoints: refuse a voltage
        that would take output 2 above its limit or OVP level."""
        with self._on(1):
            first = self.ask_number("VOLT?")
        with self._on(2):
            second, limit = self.ask_number("VOLT?"), self.ask_number("VOLT:LIM?")
            ovp = self.ask_number("VOLT:PROT?") if self._ovp_on() else math.inf
        if first <= 0:
            return
        follows = volts * second / first
        if follows > limit + 1e-9:
            raise CommandError(f"voltage {volts:g} V on output 1 would take output 2 to "
                               f"about {follows:g} V with tracking, above its voltage "
                               f"limit {limit:g} V")
        if follows >= ovp:
            raise CommandError(f"voltage {volts:g} V on output 1 would take output 2 to "
                               f"about {follows:g} V with tracking and trip its "
                               f"overvoltage protection at {ovp:g} V")

    @command("Switch both outputs on or off (the supply has one switch for both); waits "
             "until both have got to their setpoints (or to 0 V when off)")
    def set_output(self, on: bool) -> None:
        self._set(f"OUTP {1 if on else 0}")
        self._wait_both()

    @command("Are the outputs switched on? (Off again after a protection tripped)")
    def is_output_on(self) -> bool:
        return self._output_on()

    @command("Tracking: output 2's voltage follows output 1's in the ratio the two "
             "voltages had when tracking was switched on (for a symmetrical supply, + of "
             "output 1 wired to - of output 2); while it is on, output 2's voltage cannot "
             "be set. Set both voltages first: not with output 1 at 0 V")
    def set_tracking(self, on: bool) -> None:
        if on:
            with self._on(1):
                volts = self.ask_number("VOLT?")
            if volts <= 0:
                raise CommandError("output 1 is set to 0 V, so there is no ratio for "
                                   "output 2 to follow: set both voltages first, then "
                                   "switch tracking on (manual 2.9)")
        self._set(f"OUTP:TRAC {1 if on else 0}")

    @command("Is tracking on?")
    def is_tracking(self) -> bool:
        return self._tracking()

    @command("Protections that tripped since the last call (or since connecting): e.g. "
             "'over-voltage on output 1', 'over-temperature', or an empty text")
    def get_tripped_protections(self) -> str:
        names = []
        for output in (1, 2):  # event registers, cleared by reading
            if int(self.ask_number(f"STAT:QUES:INST:ISUM{output}?")) & OV:
                names.append(f"over-voltage on output {output}")
        if int(self.ask_number("STAT:QUES?")) & OT:
            names.append("over-temperature")
        return ", ".join(names)

    @command("Recall a stored setting of both outputs (0 is the *RST setting); the "
             "outputs stay on or off as they are, so with them on the recalled values "
             "apply at once", params={"location": Param(min=0, max=LOCATIONS)})
    def recall_state(self, location: int) -> None:
        self._set(f"*RCL {int(location)}")
        if self._output_on():
            self._wait_both()


for _name in PER_OUTPUT:
    setattr(TOE8952, _name, _on_one_output(_name))


class _Part:
    """The settings of one output of the simulator."""

    def __init__(self, **values):
        self.__dict__.update(values)


# the settings each output has (the TOE 8952's *LRN? lists them for both outputs)
PART_FIELDS = ("volts", "amps", "watts", "ovp", "ovp_on", "volt_limit", "amp_limit",
               "sense_ext", "external", "fast", "averaging", "events")


class TOE8951Sim(ScpiSimulator):
    """A TOE 8951 as seen on the bench (a TOE 8951-80, firmware 1.21-1.20) feeding a
    resistive load (100 Ω unless ``load_ohms`` is set on the instance). The settings
    of the selected output are attributes (``volts``, ``amps``, ...); ``parts`` holds
    them for each output."""

    MODELS = MODELS
    model = "TOE8951-80"
    FIRMWARE = "1.21-1.20"
    OUTPUTS = 1
    RATED_WATTS = 400.0
    load_ohms = 100.0

    @property
    def identity(self):
        return f"TOELLNER,{self.model},80133,{self.FIRMWARE}"

    def __init__(self, **options):
        self.remote = self.locked = False
        self.language = "CIIL"
        self.brightness = 0.4
        self.display_on = True
        self.stored: dict[int, dict] = {}
        self.parts = []
        super().__init__(**options)

    @property
    def ratings(self) -> Ratings:
        return self.MODELS[self.model]

    def reset(self) -> None:
        r = self.ratings
        self.max_volts = round(r.volts * 1.025, 2)
        self.max_amps = round(r.amps * 1.01, 3)
        self.max_watts = self.RATED_WATTS * 1.025
        self.min_watts = self.RATED_WATTS * 0.05
        self.max_ovp = round(r.volts * 1.1, 1)
        # *RST keeps the averaging mode (bench)
        averaging = [part.averaging for part in self.parts] or [False] * self.OUTPUTS
        self.parts = [_Part(
            volts=0.0, amps=0.0, watts=self.max_watts, ovp=self.max_ovp, ovp_on=False,
            volt_limit=self.max_volts, amp_limit=self.max_amps, sense_ext=False,
            external=False, fast=False, averaging=averaging[n], events=0)
            for n in range(self.OUTPUTS)]
        self.selected = 0
        self.output = False
        self.tracking, self.ratio = False, 1.0
        self.events = 0  # OT and the summary bits of STAT:QUES

    # --- the output -------------------------------------------------------------------
    def _state(self, part: int | None = None) -> tuple[float, float, int]:
        """Volts, amps and CV/CC/CP bits at the selected output (or ``part``)."""
        p = self.parts[self.selected if part is None else part]
        if not self.output:
            return 0.0, 0.0, 0
        volts, amps = p.volts, p.volts / self.load_ohms
        bits = CV
        if amps > p.amps:
            amps, bits = p.amps, CC
            volts = amps * self.load_ohms
        if volts * amps > p.watts:
            amps = math.sqrt(p.watts / self.load_ohms)
            volts, bits = amps * self.load_ohms, CP
        return volts, amps, bits

    def _check_ovp(self) -> None:
        for p in self.parts:
            if self.output and p.ovp_on and p.volts > p.ovp:
                self.output = False  # one switch for both outputs
                p.events |= OV
                raise SimError(504, "Overvoltage detection at output")

    # --- helpers ----------------------------------------------------------------------
    def write_raw(self, data: bytes) -> None:
        if b"\x03" in data:  # ^C: the RS-232 device clear
            self._out.clear()
            self.reply("&DCL")
            data = data.replace(b"\x03", b"")
        super().write_raw(data)

    def _dispatch(self, header: str, arg: str) -> str | None:
        if not header.endswith("?") and not self.remote and header not in (
                "SYST:REM", "SYST:RWL", "SYST:LOC"):
            self._error(-201, "Invalid while in local")  # even *CLS and *RST
            return None
        if header == "*IDN?":
            return self.identity
        if header == "SYST:ERR?":
            return self.errors.pop(0) if self.errors else '0,"No error"'
        if header == "*CLS":
            self.errors.clear()
            self.events = 0
            for part in self.parts:
                part.events = 0
            return None
        if header == "*RST":
            self.reset()  # keeps averaging, brightness and display on/off (bench)
            return None
        for pattern, handler in self.routes():
            if re.fullmatch(pattern, header):
                try:
                    return handler(arg)
                except SimError as exc:
                    self._error_text(str(exc))
                    return None
        self._error(-113, "Undefined header")
        return None  # an unknown query is not answered

    def _error(self, code: int, text: str) -> None:
        self._error_text(f'{code},"{text}"')

    def _error_text(self, entry: str) -> None:
        if entry not in self.errors and len(self.errors) < 20:  # each error once
            self.errors.append(entry)

    def _value(self, arg: str, low: float, high: float, step: float, negative_to_zero=True,
               current: float | None = None) -> float:
        text = arg.strip().upper()
        if text in ("MIN", "MINIMUM"):
            return low
        if text in ("MAX", "MAXIMUM"):
            return high
        if re.fullmatch(r"[-+]?[0-9.]+(E[-+]?[0-9]+)?[A-Z]+", text):
            raise SimError(-101, "Invalid character")
        try:
            value = float(text)
        except ValueError:
            raise SimError(-220, "Parameter error") from None
        if value < 0 and negative_to_zero:
            value = 0.0
        if not low - step / 2 <= value < high + step / 2:
            raise SimError(-222, "Data out of range")
        return round(math.floor(value / step + 0.5) * step, 6)  # half goes up

    def _query(self, value_of, low, high, fmt):
        def handler(arg):
            text = arg.strip().upper()
            if text in ("MIN", "MINIMUM"):
                return fmt.format(low())
            if text in ("MAX", "MAXIMUM"):
                return fmt.format(high())
            if text:
                raise SimError(-220, "Parameter error")
            return fmt.format(value_of())
        return handler

    @staticmethod
    def _flag(arg: str, words=("OFF", "ON")) -> bool:
        text = arg.strip().upper()
        if text in ("0", words[0]):
            return False
        if text in ("1", words[1]):
            return True
        raise SimError(-220, "Parameter error")

    @staticmethod
    def _no_arg(arg: str) -> None:
        if arg.strip():
            raise SimError(-108, "Parameter not allowed")

    # --- handlers ----------------------------------------------------------------------
    def _volt(self, arg):
        value = self._value(arg, 0, self.max_volts, self.ratings.volt_step)
        if value > self.volt_limit + 1e-9:
            raise SimError(552, "Setting limited")
        self.volts = value
        self._check_ovp()

    def _curr(self, arg):
        value = self._value(arg, 0, self.max_amps, self.ratings.amp_step)
        if value > self.amp_limit + 1e-9:
            raise SimError(552, "Setting limited")
        self.amps = value

    def _volt_limit(self, arg):
        self.volt_limit = self._value(arg, 0, self.max_volts, self.ratings.volt_step)
        self.volts = min(self.volts, self.volt_limit)  # lowered without a word

    def _curr_limit(self, arg):
        self.amp_limit = self._value(arg, 0, self.max_amps, self.ratings.amp_step)
        self.amps = min(self.amps, self.amp_limit)

    def _pow(self, arg):
        self.watts = self._value(arg, self.min_watts, self.max_watts, POWER_STEP, False)

    def _ovp_level(self, arg):
        self.ovp = self._value(arg, 3.0, self.max_ovp, OVP_STEP, False)
        self._check_ovp()

    def _ovp_state(self, arg):
        self.ovp_on = self._flag(arg)
        self._check_ovp()

    def _outp(self, arg):
        self.output = self._flag(arg)
        self._check_ovp()

    def _brightness(self, arg):
        self.brightness = self._value(arg, 0, 1, BRIGHTNESS_STEP)

    def _sense(self, arg):
        text = arg.strip().upper()
        if text in ("0", "INT", "INTERNAL"):
            self.sense_ext = False
        elif text in ("1", "EXT", "EXTERNAL"):
            self.sense_ext = True
        else:
            raise SimError(-220, "Parameter error")

    def _measure(self, index):
        def handler(arg):
            self._no_arg(arg)
            volts, amps, _ = self._state()
            return ("{:06.2f}", "{:06.3f}", "{:06.1f}")[index].format(
                (volts, amps, volts * amps)[index])
        return handler

    def _sav(self, arg):
        location = int(self._value(arg, 1, LOCATIONS, 1, False))
        self.stored[location] = self._settings()

    def _rcl(self, arg):
        location = int(self._value(arg, 0, LOCATIONS, 1, False))
        if location == 0:
            output = self.output  # the output stays on or off (bench)
            self.reset()
            self.output = output
            return
        if location not in self.stored:
            raise SimError(-314, "Save/recall memory lost")
        stored = self.stored[location]
        for part, values in zip(self.parts, stored["parts"]):
            part.__dict__.update(values)
        self.tracking, self.ratio = stored["tracking"], stored["ratio"]
        self._check_ovp()

    def _settings(self) -> dict:
        return {"parts": [{name: getattr(part, name) for name in PART_FIELDS
                           if name != "events"} for part in self.parts],
                "tracking": self.tracking, "ratio": self.ratio}

    def _lrn(self, arg):
        return (f":VOLT {self.volts:06.2f};:CURR {self.amps:06.3f};:POW {self.watts:06.1f};"
                f":VOLT:PROT:LEV {self.ovp:06.1f};STAT {int(self.ovp_on)};"
                f":VOLT:LIM {self.volt_limit:06.2f};:CURR:LIM {self.amp_limit:06.3f};"
                f":SENS:VOLT:DET {'EXT' if self.sense_ext else 'INT'};"
                f":EXT {int(self.external)};:VOLT:SLEW:STAT {int(self.fast)};"
                f":SENS:AVER {int(self.averaging)};:OUTP {int(self.output)}")

    def _selftest(self, arg):
        # the bench unit: the self-test fails on its calibration data, every time
        self._error(-330, "Self-test failed")
        self._error(606, "Calibration data failed")
        return "1"

    def _events(self, arg):
        part = self.parts[0]
        events = self.events | part.events
        self.events = part.events = 0
        return f"{events | self._state()[2]:05d}"

    def _remote(self, lock):
        def handler(arg):
            self.remote = True
            self.locked = lock
        return handler

    def _local(self, arg):
        self.remote = False
        self.locked = False

    def _set(self, name, convert):
        def handler(arg):
            setattr(self, name, convert(arg))
        return handler

    def routes(self):
        volt_fmt, amp_fmt = "{:06.2f}", "{:06.3f}"
        return [
            (r"(SOUR:)?VOLT", self._volt),
            (r"(SOUR:)?VOLT\?", self._query(lambda: self.volts, lambda: 0.0,
                                            lambda: self.max_volts, volt_fmt)),
            (r"(SOUR:)?CURR", self._curr),
            (r"(SOUR:)?CURR\?", self._query(lambda: self.amps, lambda: 0.0,
                                            lambda: self.max_amps, amp_fmt)),
            (r"(SOUR:)?VOLT:LIM", self._volt_limit),
            (r"(SOUR:)?VOLT:LIM\?", self._query(lambda: self.volt_limit, lambda: 0.0,
                                                lambda: self.max_volts, volt_fmt)),
            (r"(SOUR:)?CURR:LIM", self._curr_limit),
            (r"(SOUR:)?CURR:LIM\?", self._query(lambda: self.amp_limit, lambda: 0.0,
                                                lambda: self.max_amps, amp_fmt)),
            (r"(SOUR:)?POW", self._pow),
            (r"(SOUR:)?POW\?", self._query(lambda: self.watts, lambda: self.min_watts,
                                           lambda: self.max_watts, "{:06.1f}")),
            (r"(SOUR:)?VOLT:PROT(:LEV)?", self._ovp_level),
            (r"(SOUR:)?VOLT:PROT(:LEV)?\?", self._query(lambda: self.ovp, lambda: 3.0,
                                                        lambda: self.max_ovp, "{:06.1f}")),
            (r"(SOUR:)?VOLT:PROT:STAT", self._ovp_state),
            (r"(SOUR:)?VOLT:PROT:STAT\?", lambda arg: str(int(self.ovp_on))),
            (r"(SOUR:)?VOLT:SLEW:STAT", self._set("fast", lambda a: self._flag(
                a, ("SLOW", "FAST")))),
            (r"(SOUR:)?VOLT:SLEW:STAT\?", lambda arg: str(int(self.fast))),
            (r"(SOUR:)?EXT", self._set("external", self._flag)),
            (r"(SOUR:)?EXT\?", lambda arg: str(int(self.external))),
            (r"OUTP", self._outp),
            (r"OUTP\?", lambda arg: str(int(self.output))),
            (r"SENS:VOLT:DET", self._sense),
            (r"SENS:VOLT:DET\?", lambda arg: "EXT" if self.sense_ext else "INT"),
            (r"SENS:AVER", self._set("averaging", self._flag)),
            (r"SENS:AVER\?", lambda arg: str(int(self.averaging))),
            (r"MEAS:VOLT\?", self._measure(0)),
            (r"MEAS:CURR\?", self._measure(1)),
            (r"MEAS:POW\?", self._measure(2)),
            (r"STAT:QUES:COND\?", lambda arg: f"{self._state()[2]:05d}"),
            (r"STAT:QUES\?", self._events),
            (r"DISP", self._set("display_on", self._flag)),
            (r"DISP\?", lambda arg: str(int(self.display_on))),
            (r"DISP:BRIG", self._brightness),
            (r"DISP:BRIG\?", lambda arg: f"{self.brightness:.2f}"),
            (r"SYST:REM", self._remote(False)),
            (r"SYST:RWL", self._remote(True)),
            (r"SYST:LOC", self._local),
            (r"SYST:LANG", self._set("language", lambda a: {"COMP": "COMP", "CIIL": "CIIL"}
                                     .get(a.strip().upper()[:4]) or self._bad())),
            (r"SYST:LANG\?", lambda arg: self.language),
            (r"SYST:BEEP", lambda arg: None),
            (r"\*SAV", self._sav),
            (r"\*RCL", self._rcl),
            (r"\*LRN\?", self._lrn),
            (r"\*TST\?", self._selftest),
            (r"\*OPC\?", lambda arg: "1"),
        ]

    @staticmethod
    def _bad():
        raise SimError(-220, "Parameter error")


def _part_attribute(name: str) -> property:
    """A setting of the selected output, as an attribute of the simulator."""
    return property(lambda self: getattr(self.parts[self.selected], name),
                    lambda self, value: setattr(self.parts[self.selected], name, value))


for _name in PART_FIELDS:
    setattr(TOE8951Sim, _name, _part_attribute(_name))


class TOE8952Sim(TOE8951Sim):
    """A TOE 8952 as the manual describes it, with the TOE 8951's bench behaviour
    for each output: INST:NSEL picks the output the settings go to, OUTP switches
    both, tracking keeps output 2 at the ratio its voltage had to output 1's."""

    MODELS = MODELS_8952
    model = "TOE8952-80"
    OUTPUTS = 2
    RATED_WATTS = 200.0

    def _select(self, arg):
        text = arg.strip().upper()
        names = {"1": 0, "2": 1, "OUTP1": 0, "OUTP2": 1, "OUT1": 0, "OUT2": 1,
                 "OUTPUT1": 0, "OUTPUT2": 1}
        if text not in names:
            raise SimError(-220, "Parameter error")
        self.selected = names[text]

    def _volt(self, arg):
        if self.tracking and self.selected == 1:
            raise SimError(-221, "Settings conflict; illegal setting in track mode")
        super()._volt(arg)
        if self.tracking and self.selected == 0:
            second = self.parts[1]
            step = self.ratings.volt_step
            second.volts = min(round(math.floor(self.volts * self.ratio / step + 0.5)
                                     * step, 6), second.volt_limit)
            self._check_ovp()

    def _track(self, arg):
        self.tracking = self._flag(arg)
        if self.tracking:
            first, second = self.parts
            self.ratio = second.volts / first.volts if first.volts else 1.0

    def _isum(self, index):
        def condition(arg):
            return f"{self._state(index)[2]:05d}"

        def event(arg):
            part = self.parts[index]
            events, part.events = part.events, 0
            return f"{events | self._state(index)[2]:05d}"
        return condition, event

    def _events(self, arg):
        events, self.events = self.events, 0
        return f"{events:05d}"  # OT; CV/CC/CP and OVP are in ISUM<n> (4.8.7)

    def _lrn(self, arg):
        parts = []
        for n, p in enumerate(self.parts, start=1):
            parts.append(
                f":INST OUT{n};:VOLT {p.volts:06.2f};:CURR {p.amps:06.3f};"
                f":POW {p.watts:06.1f};:VOLT:PROT:LEV {p.ovp:06.1f};STAT {int(p.ovp_on)};"
                f":VOLT:LIM {p.volt_limit:06.2f};:CURR:LIM {p.amp_limit:06.3f};"
                f":SENS:VOLT:DET {'EXT' if p.sense_ext else 'INT'};:EXT {int(p.external)};"
                f":VOLT:SLEW:STAT {int(p.fast)};:SENS:AVER {int(p.averaging)}")
        return ";".join(parts) + f";:OUTP:TRAC {int(self.tracking)};:OUTP {int(self.output)}"

    def routes(self):
        isum1, isum2 = self._isum(0), self._isum(1)
        return [
            (r"INST:NSEL", self._select),
            (r"INST:NSEL\?", lambda arg: str(self.selected + 1)),
            (r"INST(:SEL)?", self._select),
            (r"INST(:SEL)?\?", lambda arg: f"OUTP{self.selected + 1}"),
            (r"OUTP:TRAC(:STAT)?", self._track),
            (r"OUTP:TRAC(:STAT)?\?", lambda arg: str(int(self.tracking))),
            (r"STAT:QUES:COND\?", lambda arg: f"{self.events:05d}"),
            (r"STAT:QUES:INST:ISUM1:COND\?", isum1[0]),
            (r"STAT:QUES:INST:ISUM1\?", isum1[1]),
            (r"STAT:QUES:INST:ISUM2:COND\?", isum2[0]),
            (r"STAT:QUES:INST:ISUM2\?", isum2[1]),
        ] + super().routes()
