# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""Agilent (Keysight) 34410A / 34411A 6½-digit multimeter, and a simulator for it.

Commands are from the Agilent 34410A/11A Benutzerhandbuch (German User's Guide,
part no. 34410-90411, third edition, June 2012), chapter 2, and its specifications
(chapter 5). The SCPI reference itself is a separate help file that was not at hand,
so the temperature probe commands and everything below were tried on a 34410A
(firmware 2.06-2.06-0.09-45-6, SCPI 1994.0) through an AR488 at GPIB address 10,
50 Hz mains:

- After *RST: DC volts, autorange, NPLC 1, autozero on, 10 MΩ input, 20 Hz AC
  filter, 0.1 s gate, 4-wire RTD with R0 = 100 Ω, °C, immediate trigger, automatic
  trigger delay, one sample. The beeper and the display's separators are kept.
- The driver asks the meter for ranges and limits (``? MIN``, ``? MAX``) instead of
  keeping a table. They differ from the manual in places: the AC volts range goes
  up to 1000 (the manual says 750 V).
- ``RANG <value>`` picks the smallest range that holds the value up to 120 %
  (1.1 V gives the 1 V range, 1.3 V the 10 V range); the driver sends the value and
  reads back what the meter chose. NPLC values between the listed ones are rounded
  up (0.1 gives 0.2), AC filters down (50 Hz gives 20 Hz), dBm reference
  resistances up (51 Ω gives 75 Ω); the driver only offers the listed values.
- An unknown query (``*OPT?``, ``FRES:ZERO:AUTO?``) logs -113 and -420 and sends
  nothing, so a read waits until it times out: the driver sends only queries the
  meter was seen to answer. 4-wire resistance always autozeroes and has no
  ZERO:AUTO; SYST:REM and SYST:LOC do not exist over GPIB.
- TRIG:DEL? gives the delay actually used: about 0.16 ms for DC volts at 1 NPLC,
  2.5 s with the 3 Hz AC volts filter, 1.66 s for AC current, 1 s for frequency,
  0 for capacitance (the German manual's table says 160 ms for DC volts). The driver
  waits for a reading from it and the integration time.
- Times for one READ? on the bench: 0.13 s at 1 NPLC with autorange, 4.0 s at
  100 NPLC (autozero doubles the 2 s), 3.3 s for AC volts with the 3 Hz filter,
  about 2 s for frequency with no signal (the reading is then 0). 1000 readings
  at 0.006 NPLC came through the AR488 in 1 s (16 kB in one line).
- READ? sends nothing until the last reading of a series is taken, and an AR488
  gives up on a read after 32 s (a Prologix after 3 s). Asking again then got
  only part of the reply (360 of 1000 readings at 1 NPLC, 46 s). So a measurement
  that may outlast one read is started with INIT; the driver asks DATA:POIN? until
  all readings are in memory and fetches them with FETC? (1000 in 47 s).
- Overload and open input read ±9.9E+37; the driver returns infinity.
- Null does not take a value by itself: with NULL:STAT ON and no value it subtracts
  0. null_next_reading takes a reading and stores it.
- A device clear ends a measurement in progress within 20 ms and keeps the
  settings.
- Over USB (USB id 0957:0607, with WinUSB through usbtmc:// and through pyvisa-py's
  visa://) every command behaves the same and READ? has no read limit: 1000
  readings at 1 NPLC came in one reply after 46 s. While a READ? runs the meter
  reads no input over USB, so ABOR does not stop it; a device clear does (60 to
  110 ms), and through pyvisa-py may leave -410 Query INTERRUPTED in the queue.
- Over LAN (fixed address, 100 Mbit/s) every command behaves the same through the
  SCPI socket (port 5025) and VXI-11. ABOR is not read during a READ? there either.
  The control port SYST:COMM:LAN:CONT? names (+5000) is not open on firmware
  2.06; closing the socket and connecting again ends the measurement at once
  (the tcp:// device clear), and VXI-11's device clear takes 3 ms. *TST? takes 7 s, answers +0 on a pass and leaves the meter reset.
- A failed limit test shows only in the STAT:QUES event register (2048 low, 4096
  high), so limits are left out; Benchloom's own checks do that job.
"""

from __future__ import annotations

import math
import re
import time

from benchloom import CommandError, Param, ScpiDevice, command
from benchloom.scpi import ScpiSimulator, SimError, sim_bool, sim_number
from benchloom.transports import read_line_within

# name -> (FUNC string, header prefix of its settings, unit)
FUNCTIONS = {
    "dc_volts": ("VOLT", "VOLT:DC", "V"),
    "ac_volts": ("VOLT:AC", "VOLT:AC", "V"),
    "dc_amps": ("CURR", "CURR:DC", "A"),
    "ac_amps": ("CURR:AC", "CURR:AC", "A"),
    "ohms_2wire": ("RES", "RES", "Ω"),
    "ohms_4wire": ("FRES", "FRES", "Ω"),
    "frequency": ("FREQ", "FREQ", "Hz"),
    "period": ("PER", "PER", "s"),
    "capacitance": ("CAP", "CAP", "F"),
    "temperature": ("TEMP", "TEMP", "°"),
    "continuity": ("CONT", "CONT", "Ω"),
    "diode": ("DIOD", "DIOD", "V"),
}
BY_FUNC = {func: name for name, (func, _, _) in FUNCTIONS.items()}
RANGED = ("dc_volts", "ac_volts", "dc_amps", "ac_amps", "ohms_2wire", "ohms_4wire",
          "capacitance", "frequency", "period")  # frequency, period: the input's AC volts
INTEGRATING = ("dc_volts", "dc_amps", "ohms_2wire", "ohms_4wire", "temperature")
AUTOZERO = ("dc_volts", "dc_amps", "ohms_2wire", "temperature")  # 4-wire: always on
FILTERED = ("ac_volts", "ac_amps", "frequency", "period")
GATED = ("frequency", "period")
NO_NULL = ("continuity", "diode")
NPLC_CHOICES = (0.001, 0.002, 0.006, 0.02, 0.06, 0.2, 1, 2, 10, 100)
NPLC_34411A_ONLY = (0.001, 0.002)
AC_FILTERS = (3, 20, 200)
GATE_TIMES = (0.001, 0.01, 0.1, 1)
DBM_REFERENCES = (50, 75, 93, 110, 124, 125, 135, 150, 250, 300, 500, 600, 800, 900,
                  1000, 1200, 8000)
PROBES = {"rtd_4wire": "FRTD", "rtd_2wire": "RTD", "thermistor_4wire": "FTH",
          "thermistor_2wire": "THER"}
TEMPERATURE_UNITS = ("C", "F", "K")
OVERLOAD = 9.9e37
MAX_SAMPLES = 50000
# no signal: a frequency or period reading gave up after about 2 s on the bench
NO_SIGNAL_WAIT = 2.5
AUTORANGE_WAIT = 1.0
SECONDS_PER_READING_SENT = 0.002  # 1000 readings came through an AR488 in 1 s
LONGEST_POLL = 1.0  # seconds between DATA:POIN? queries while a long series runs


def _quoted(text: str) -> str:
    return '"' + text.replace('"', "").replace("'", "") + '"'


class HP34410A(ScpiDevice):
    # --- life of the device -----------------------------------------------------------
    def connect(self) -> None:
        # end a measurement another program may have left running, then clear old errors
        self.transport.device_clear()
        self.transport.write("*CLS")
        identity = self.transport.query("*IDN?")
        match = re.search(r",\s*(3441[01]A)\s*,", identity)
        if not match:
            raise CommandError(f"this is not a 34410A or 34411A: *IDN? answered {identity!r}")
        self.model_name = match.group(1)
        self.transport.write("*RST")
        self.function = "dc_volts"
        self._timing: float | None = None
        nplc = float(self.settings.get("nplc", 1))
        if nplc != 1:
            self.set_nplc(nplc)
        self.check_errors()

    @command("Reset the meter (*RST): DC volts, autorange, NPLC 1, autozero on, null and "
             "math off, automatic trigger delay")
    def reset(self) -> None:
        self._set("*RST")
        self.function = "dc_volts"

    def close(self) -> None:
        # give the display back to the readings if a test wrote on it
        self.transport.write("DISP ON")
        self.transport.write("DISP:TEXT:CLE")
        self.transport.write("DISP:WIND2:TEXT:CLE")

    def identify(self) -> str:
        return f"{self.model_name}: {self.function}, " + (
            f"range {self.get_range():g} {FUNCTIONS[self.function][2]}"
            if self.function in RANGED and not self._autorange() else "autorange")

    # --- talking to the meter ---------------------------------------------------------
    def _errors(self) -> list[str]:
        found = []
        for _ in range(21):  # the queue holds 20, plus "Queue overflow"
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
        """Read the whole error queue; fail with every error in it."""
        if not self.settings.get("check_errors", True):
            return
        found = self._errors()
        if found:
            raise CommandError("the meter reported: " + "; ".join(found))

    def _set(self, *commands: str) -> None:
        self._timing = None  # the time a reading takes may have changed
        for text in commands:
            self.transport.write(text)
        self.check_errors()

    @command("Send a raw command")
    def write(self, text: str) -> None:
        self._timing = None
        self.transport.write(text)

    @command("Send a raw command and return the reply")
    def query(self, text: str) -> str:
        self._timing = None
        return self.transport.query(text)

    def _prefix(self, allowed: tuple[str, ...], what: str) -> str:
        if self.function not in allowed:
            names = ", ".join(allowed)
            raise CommandError(f"{what} is not available for {self.function} (only {names})")
        return FUNCTIONS[self.function][1]

    def _number(self, text: str) -> float:
        try:
            value = float(text)
        except ValueError:
            raise CommandError(f"unexpected reading from the {self.model_name}: "
                               f"{text!r}") from None
        if abs(value) >= OVERLOAD:
            return math.copysign(math.inf, value)
        return value

    def _autorange(self) -> bool:
        if self.function not in RANGED:
            return False
        prefix = FUNCTIONS[self.function][1]
        if self.function in GATED:
            prefix += ":VOLT"
        return self.transport.query(f"{prefix}:RANG:AUTO?").strip() == "1"

    def _seconds_per_reading(self) -> float:
        """Integration time, settling and trigger delay of one reading, from the meter."""
        if self._timing is None:
            prefix = FUNCTIONS[self.function][1]
            seconds = self.ask_number("TRIG:DEL?")
            if self.function in INTEGRATING:
                cycles = self.ask_number(f"{prefix}:NPLC?")
                integration = cycles / self.ask_number("SYST:LFR?")
                if self.function == "ohms_4wire" or (
                        self.function in AUTOZERO
                        and self.transport.query(f"{prefix}:ZERO:AUTO?").strip() == "1"):
                    integration *= 2  # a zero reading after each reading
                if self.function in ("ohms_2wire", "ohms_4wire") and \
                        self.transport.query(f"{prefix}:OCOM?").strip() == "1":
                    integration *= 2  # a second reading with the current off
                seconds += integration
            elif self.function in GATED:
                seconds += self.ask_number(f"{prefix}:APER?") + NO_SIGNAL_WAIT
            else:
                seconds += 0.1
            if self._autorange():
                seconds += AUTORANGE_WAIT
            self._timing = seconds
        return self._timing

    def _readings(self, count: int) -> list[float]:
        seconds = (self._seconds_per_reading() + SECONDS_PER_READING_SENT) * count + 2.0
        if count != 1:
            self._set(f"SAMP:COUN {count}")
        max_ms = getattr(self.transport, "max_read_ms", None)
        try:
            try:
                if max_ms and seconds > max_ms / 1000:
                    line = self._fetch_when_done(count, seconds)
                else:
                    self.transport.write("READ?")
                    line = read_line_within(self.transport, seconds)
            except TimeoutError:
                self.transport.device_clear()  # ends the measurement (seen within 20 ms)
                self.transport.write("*CLS")  # the meter may log -410 Query INTERRUPTED
                raise CommandError(f"no reading from the {self.model_name} within "
                                   f"{seconds:.0f} s") from None
        finally:
            if count != 1:
                self._set("SAMP:COUN 1")
        readings = [self._number(part) for part in line.split(",")]
        if len(readings) != count:
            raise CommandError(f"asked for {count} readings, the meter sent {len(readings)}")
        return readings

    def _fetch_when_done(self, count: int, seconds: float) -> str:
        """Measure longer than the adapter can wait for one read: INIT, ask how many
        readings are in memory until all are, then fetch them."""
        self.transport.write("INIT")
        deadline = time.monotonic() + seconds
        pause = 0.05
        while int(float(self.transport.query("DATA:POIN?"))) < count:
            if time.monotonic() >= deadline:
                raise TimeoutError
            time.sleep(pause)
            pause = min(pause * 2, LONGEST_POLL)
        self.transport.write("FETC?")
        return read_line_within(self.transport, 2.0 + SECONDS_PER_READING_SENT * count)

    def _select(self, function: str) -> None:
        if function != self.function:
            self.function = function
            self._set(f"FUNC {_quoted(FUNCTIONS[function][0])}")

    # --- measuring --------------------------------------------------------------------
    @command("Take one reading in the current function (infinite on overload or an "
             "open input)")
    def measure(self) -> float:
        return self._readings(1)[0]

    @command("Take several readings in a row (1 to 50000) in the current function; "
             "they come back in one reply", params={"count": Param(min=1, max=MAX_SAMPLES)})
    def measure_many(self, count: int) -> list:
        return self._readings(int(count))

    def _measure_as(self, function: str) -> float:
        self._select(function)
        return self.measure()

    @command("Measure DC voltage", unit="V")
    def measure_dc_voltage(self) -> float:
        return self._measure_as("dc_volts")

    @command("Measure AC voltage (true RMS)", unit="V")
    def measure_ac_voltage(self) -> float:
        return self._measure_as("ac_volts")

    @command("Measure DC current", unit="A")
    def measure_dc_current(self) -> float:
        return self._measure_as("dc_amps")

    @command("Measure AC current (true RMS)", unit="A")
    def measure_ac_current(self) -> float:
        return self._measure_as("ac_amps")

    @command("Measure resistance with two wires", unit="Ω")
    def measure_resistance(self) -> float:
        return self._measure_as("ohms_2wire")

    @command("Measure resistance with four wires (separate sense leads)", unit="Ω")
    def measure_resistance_4wire(self) -> float:
        return self._measure_as("ohms_4wire")

    @command("Measure frequency (0 when there is no signal, after about 2 s)", unit="Hz")
    def measure_frequency(self) -> float:
        return self._measure_as("frequency")

    @command("Measure period (0 when there is no signal, after about 2 s)", unit="s")
    def measure_period(self) -> float:
        return self._measure_as("period")

    @command("Measure capacitance (null the leads first for small values)", unit="F")
    def measure_capacitance(self) -> float:
        return self._measure_as("capacitance")

    @command("Measure temperature with the probe set by set_temperature_probe, in the "
             "unit set by set_temperature_unit (°C after a reset)")
    def measure_temperature(self) -> float:
        return self._measure_as("temperature")

    @command("Continuity test: the resistance up to 1.2 kΩ, infinite above", unit="Ω")
    def measure_continuity(self) -> float:
        return self._measure_as("continuity")

    @command("Diode test: the forward voltage at 1 mA up to 1.2 V, infinite above", unit="V")
    def measure_diode(self) -> float:
        return self._measure_as("diode")

    # --- function and range -----------------------------------------------------------
    @command("Select what to measure; each function keeps its own range, NPLC and null",
             params={"function": Param(choices=tuple(FUNCTIONS))})
    def set_function(self, function: str) -> None:
        self._select(function)

    @command("Read which function the meter measures")
    def get_function(self) -> str:
        reply = self.transport.query("FUNC?").strip().strip('"')
        if reply not in BY_FUNC:
            raise CommandError(f"FUNC? returned {reply!r}")
        self.function = BY_FUNC[reply]
        return self.function

    def _range_header(self) -> str:
        prefix = self._prefix(RANGED, "a range")
        return prefix + ":VOLT:RANG" if self.function in GATED else prefix + ":RANG"

    @command("Fixed range for the current function: the meter picks the smallest range "
             "that holds this value (to 120 % of the range). For frequency and period it "
             "is the input's AC voltage range. Returns the range chosen")
    def set_range(self, value: float) -> float:
        header = self._range_header()
        low, high = self.ask_number(f"{header}? MIN"), self.ask_number(f"{header}? MAX")
        if not 0 <= abs(value) <= high * 1.2:
            raise CommandError(f"no {self.function} range holds {value:g} (ranges "
                               f"{low:g} to {high:g} {FUNCTIONS[self.function][2]})")
        self._set(f"{header} {abs(value):G}")
        return self.ask_number(f"{header}?")

    @command("Choose the range automatically (temperature always autoranges)")
    def set_autorange(self) -> None:
        if self.function in RANGED:
            self._set(f"{self._range_header()}:AUTO ON")

    @command("Read the range in use (with autorange: the one chosen for the last reading)")
    def get_range(self) -> float:
        return self.ask_number(f"{self._range_header()}?")

    # --- integration, filters, zero ---------------------------------------------------
    @command("Integration time in power line cycles for DC volts and current, resistance "
             "and temperature: 0.006, 0.02, 0.06, 0.2, 1, 2, 10 or 100 (34411A also 0.001 "
             "and 0.002); only whole cycles reject mains noise",
             params={"nplc": Param(choices=NPLC_CHOICES)})
    def set_nplc(self, nplc: float) -> None:
        if nplc not in NPLC_CHOICES:  # also the nplc setting, which skips the choices check
            raise CommandError(f"NPLC {nplc:g}: the meter takes "
                               f"{', '.join(f'{n:g}' for n in NPLC_CHOICES)}")
        if self.model_name == "34410A" and nplc in NPLC_34411A_ONLY:
            raise CommandError(f"NPLC {nplc:g} needs a 34411A; the 34410A starts at 0.006")
        prefix = self._prefix(INTEGRATING, "NPLC")
        self._set(f"{prefix}:NPLC {nplc:g}")

    @command("Integration time in seconds instead of power line cycles (100 µs to 1 s on "
             "a 34410A); it does not reject mains noise", params={"seconds": Param(unit="s")})
    def set_aperture(self, seconds: float) -> None:
        prefix = self._prefix(INTEGRATING, "an aperture")
        low, high = self.ask_number(f"{prefix}:APER? MIN"), self.ask_number(f"{prefix}:APER? MAX")
        if not low * 0.99 <= seconds <= high * 1.01:
            raise CommandError(f"the aperture goes from {low:.3g} to {high:.3g} s")
        self._set(f"{prefix}:APER {seconds:.6g}")

    @command("Autozero for DC volts and current, 2-wire resistance and temperature: on "
             "(a zero reading after each reading), off, or once (one zero reading now)",
             params={"mode": Param(choices=("on", "off", "once"))})
    def set_autozero(self, mode: str) -> None:
        prefix = self._prefix(AUTOZERO, "autozero")
        self._set(f"{prefix}:ZERO:AUTO {mode.upper()}")

    @command("DC volts input resistance: high (over 10 GΩ on the 100 mV, 1 V and 10 V "
             "ranges) or 10 MΩ on all ranges (the default)")
    def set_high_impedance(self, on: bool) -> None:
        self._prefix(("dc_volts",), "the input impedance")
        self._set(f"VOLT:DC:IMP:AUTO {'ON' if on else 'OFF'}")

    @command("AC filter: the lowest frequency expected, 3, 20 or 200 Hz; lower is slower "
             "(the 3 Hz filter waits 2.5 s per AC volts reading)",
             params={"hertz": Param(unit="Hz", choices=AC_FILTERS)})
    def set_ac_filter(self, hertz: int) -> None:
        prefix = self._prefix(FILTERED, "the AC filter")
        header = "RANG:LOW" if self.function in GATED else "BAND"
        self._set(f"{prefix}:{header} {hertz:g}")

    @command("Gate time of frequency and period: 0.001, 0.01, 0.1 or 1 s; longer gives "
             "more digits", params={"seconds": Param(unit="s", choices=GATE_TIMES)})
    def set_gate_time(self, seconds: float) -> None:
        prefix = self._prefix(GATED, "a gate time")
        self._set(f"{prefix}:APER {seconds:g}")

    @command("Offset compensation for resistance (100 Ω to 10 kΩ ranges): a second "
             "reading with the current off removes thermal voltages; twice as slow")
    def set_offset_compensation(self, on: bool) -> None:
        prefix = self._prefix(("ohms_2wire", "ohms_4wire"), "offset compensation")
        self._set(f"{prefix}:OCOM {'ON' if on else 'OFF'}")

    # --- null ---------------------------------------------------------------------------
    def _null_prefix(self) -> str:
        if self.function in NO_NULL:
            raise CommandError(f"{self.function} has no null")
        return FUNCTIONS[self.function][1]

    @command("Null for the current function: readings less this value (in the "
             "function's unit); each function keeps its own")
    def set_null(self, value: float) -> None:
        prefix = self._null_prefix()
        self._set(f"{prefix}:NULL:VAL {value:.10g}", f"{prefix}:NULL:STAT ON")

    @command("Take a reading and use it as the null of the current function, e.g. with "
             "the leads shorted (resistance) or open (capacitance); returns it")
    def null_next_reading(self) -> float:
        prefix = self._null_prefix()
        self._set(f"{prefix}:NULL:STAT OFF")
        value = self.measure()
        if math.isinf(value):
            raise CommandError("the reading is an overload: nothing to null")
        self.set_null(value)
        return value

    @command("Switch the null of the current function off (its value is kept)")
    def null_off(self) -> None:
        self._set(f"{self._null_prefix()}:NULL:STAT OFF")

    # --- temperature --------------------------------------------------------------------
    @command("Temperature probe: rtd_4wire (the default), rtd_2wire (with R0, 49 Ω to "
             "2.1 kΩ), thermistor_4wire or thermistor_2wire (5 kΩ)",
             params={"probe": Param(choices=tuple(PROBES)),
                     "r0": Param(unit="Ω", min=49, max=2100)})
    def set_temperature_probe(self, probe: str, r0: float = 100.0) -> None:
        kind = PROBES[probe]
        commands = [f"TEMP:TRAN:TYPE {kind}"]
        if kind in ("FRTD", "RTD"):
            commands.append(f"TEMP:TRAN:{kind}:RES {r0:g}")
        self._set(*commands)

    @command("Unit of temperature readings: C, F or K",
             params={"unit": Param(choices=TEMPERATURE_UNITS)})
    def set_temperature_unit(self, unit: str) -> None:
        self._set(f"UNIT:TEMP {unit}")

    # --- math -----------------------------------------------------------------------------
    @command("dBm readings of DC or AC volts: power into a reference resistance",
             params={"reference_ohms": Param(unit="Ω", choices=DBM_REFERENCES)})
    def set_dbm(self, reference_ohms: int = 600) -> None:
        self._prefix(("dc_volts", "ac_volts"), "dBm")
        self._set("CALC:FUNC DBM", f"CALC:DBM:REF {reference_ohms:g}", "CALC:STAT ON")

    @command("dB readings of DC or AC volts: dBm less a reference in dBm (with 600 Ω)",
             params={"reference_dbm": Param(unit="dBm", min=-200, max=200)})
    def set_db(self, reference_dbm: float = 0.0) -> None:
        self._prefix(("dc_volts", "ac_volts"), "dB")
        self._set("CALC:FUNC DB", f"CALC:DB:REF {reference_dbm:g}", "CALC:STAT ON")

    @command("Start collecting statistics of the readings (cleared again by a change of "
             "function); read them with get_statistics")
    def start_statistics(self) -> None:
        self._set("CALC:FUNC AVER", "CALC:STAT ON", "CALC:AVER:CLE")

    @command("Statistics since start_statistics: count, average, min, max, standard "
             "deviation and peak to peak")
    def get_statistics(self) -> dict:
        fields = {"count": "COUN", "average": "AVER", "min": "MIN", "max": "MAX",
                  "sdev": "SDEV", "peak_to_peak": "PTP"}
        stats = {name: self.ask_number(f"CALC:AVER:{header}?") for name, header in
                 fields.items()}
        stats["count"] = int(stats["count"])
        return stats

    @command("Switch dB, dBm and statistics off: plain readings again")
    def math_off(self) -> None:
        self._set("CALC:STAT OFF")

    # --- trigger --------------------------------------------------------------------------
    @command("Wait this long before each reading (0 to 3600 s), for all functions; "
             "set_trigger_delay_auto goes back to the meter's own delays",
             params={"seconds": Param(unit="s", min=0, max=3600)})
    def set_trigger_delay(self, seconds: float) -> None:
        self._set(f"TRIG:DEL {seconds:.6g}")

    @command("Automatic trigger delay: as long as the function and its settings need "
             "(2.5 s for AC volts with the 3 Hz filter, 1 s for frequency)")
    def set_trigger_delay_auto(self) -> None:
        self._set("TRIG:DEL:AUTO ON")

    # --- display and system ---------------------------------------------------------------
    @command("Show text on the display: line 1 (the reading's line) or line 2",
             params={"line": Param(min=1, max=2)})
    def display_text(self, text: str, line: int = 1) -> None:
        window = "" if line == 1 else ":WIND2"
        self._set(f"DISP{window}:TEXT {_quoted(text)}")

    @command("Clear text from both display lines: show readings again")
    def display_normal(self) -> None:
        self._set("DISP:TEXT:CLE", "DISP:WIND2:TEXT:CLE")

    @command("Switch the display on or off (off is a little faster)")
    def set_display(self, on: bool) -> None:
        self._set(f"DISP {'ON' if on else 'OFF'}")

    @command("Is the front-panel Front/Rear switch set to the front terminals?")
    def front_terminals(self) -> bool:
        return self.transport.query("ROUT:TERM?").strip().upper().startswith("FRON")

    @command("Run the full self-test (about 7 s); true when it passes. The meter is "
             "reset afterwards")
    def self_test(self) -> bool:
        reply = self._query_slow("*TST?", 15.0)
        self.function = "dc_volts"
        self._timing = None
        return int(float(reply)) == 0

    def _query_slow(self, text: str, seconds: float) -> str:
        self.transport.write(text)
        return read_line_within(self.transport, seconds)


class HP34410ASim(ScpiSimulator):
    """A 34410A on a bench (as seen on one through an AR488): 1.2345 V DC, 0.5 V AC,
    12.3 mA, 1 kΩ, 1 kHz, 100 nF, 23.4 °C, a silicon diode."""

    identity = "Agilent Technologies,34410A,MY00000000,2.06-2.06-0.09-45-6"
    INPUTS = {"VOLT": 1.2345, "VOLT:AC": 0.5, "CURR": 0.0123, "CURR:AC": 0.01,
              "RES": 1000.12, "FRES": 1000.05, "FREQ": 1000.0, "PER": 1e-3,
              "CAP": 1e-7, "TEMP": 23.4, "CONT": OVERLOAD, "DIOD": 0.6}
    RANGES = {"VOLT:DC": (0.1, 1, 10, 100, 1000), "VOLT:AC": (0.1, 1, 10, 100, 1000),
              "CURR:DC": (1e-4, 1e-3, 1e-2, 0.1, 1, 3), "CURR:AC": (1e-4, 1e-3, 1e-2, 0.1, 1, 3),
              "RES": (100, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9),
              "FRES": (100, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9),
              "CAP": (1e-9, 1e-8, 1e-7, 1e-6, 1e-5),
              "FREQ:VOLT": (0.1, 1, 10, 100, 1000), "PER:VOLT": (0.1, 1, 10, 100, 1000)}
    NPLC = (0.006, 0.02, 0.06, 0.2, 1, 2, 10, 100)
    AUTO_DELAY = {"VOLT": 1.6e-4, "CURR": 1.5e-3, "RES": 0.0016, "FRES": 0.1,
                  "TEMP": 1.5e-3, "CAP": 0.0, "FREQ": 1.0, "PER": 1.0, "CONT": 0.0,
                  "DIOD": 0.0}
    AC_DELAY = {"VOLT:AC": {3: 2.5, 20: 0.625, 200: 0.025},
                "CURR:AC": {3: 1.66, 20: 0.25, 200: 0.025}}
    LINE_HZ = 50

    def reset(self) -> None:
        self.function = "VOLT"
        self.ranges = {key: None for key in self.RANGES}  # None = autorange
        self.nplc = {p: 1.0 for p in ("VOLT:DC", "CURR:DC", "RES", "FRES", "TEMP")}
        self.aperture = {"FREQ": 0.1, "PER": 0.1}
        self.zero = {p: "1" for p in ("VOLT:DC", "CURR:DC", "RES", "TEMP")}
        self.ocomp = {"RES": False, "FRES": False}
        self.band = {"VOLT:AC": 20, "CURR:AC": 20, "FREQ": 20, "PER": 20}
        self.high_z = False
        self.null = {}  # prefix -> [on, value]
        self.calc_func, self.calc_on = "NULL", False
        self.dbm_ref, self.db_ref = 600.0, 0.0
        self.stats: list[float] = []
        self.delay: float | None = None  # None = automatic
        self.samples = 1
        self.probe = {"TYPE": "FRTD", "FRTD": 100.0, "RTD": 100.0}
        self.temp_unit = "C"
        self.display = {1: "", 2: ""}
        self.display_on = True
        self.reads = 0
        self.memory: list[float] = []

    # --- helpers ------------------------------------------------------------------------
    def _prefix(self) -> str:
        return {"VOLT": "VOLT:DC", "CURR": "CURR:DC"}.get(self.function, self.function)

    @staticmethod
    def _min_max(arg: str, low: float, high: float) -> str | None:
        arg = arg.strip().upper()
        if arg in ("MIN", "MINIMUM"):
            return f"{low:+.8E}"
        if arg in ("MAX", "MAXIMUM"):
            return f"{high:+.8E}"
        return None

    def _reading(self) -> float:
        value = self.INPUTS[self.function]
        key = self._prefix() if self.function not in ("FREQ", "PER") else self.function + ":VOLT"
        limit = self.ranges.get(key)
        if limit is not None and self.function not in ("FREQ", "PER") and \
                abs(value) > limit * 1.2:
            return OVERLOAD
        null = self.null.get(self._prefix())
        if null and null[0] and abs(value) < OVERLOAD:
            value -= null[1]
        if self.calc_on and self.calc_func == "DBM" and self.function in ("VOLT", "VOLT:AC"):
            value = 10 * math.log10(value ** 2 / self.dbm_ref / 1e-3)
        elif self.calc_on and self.calc_func == "DB" and self.function in ("VOLT", "VOLT:AC"):
            value = 10 * math.log10(value ** 2 / 600 / 1e-3) - self.db_ref
        if self.function == "TEMP" and self.temp_unit == "K":
            value += 273.15
        elif self.function == "TEMP" and self.temp_unit == "F":
            value = value * 9 / 5 + 32
        return value

    # --- handlers -----------------------------------------------------------------------
    def _init(self, arg):
        self.reads += 1
        self.memory = [self._reading() for _ in range(self.samples)]
        if self.calc_on and self.calc_func == "AVER":
            self.stats += self.memory

    def _fetch(self, arg):
        if not self.memory:
            raise SimError(-230, "Data corrupt or stale")
        return ",".join(f"{v:+.8E}" for v in self.memory)

    def _read(self, arg):
        self._init(arg)
        return self._fetch(arg)

    def _function(self, arg):
        name = arg.strip().strip('"').upper()
        name = {"VOLT:DC": "VOLT", "CURR:DC": "CURR"}.get(name, name)
        if name not in self.INPUTS:
            raise SimError(-224, "Illegal parameter value")
        if name != self.function:
            self.stats.clear()
        self.function = name

    def _range(self, key):
        ranges = self.RANGES[key]

        def handler(arg):
            value = sim_number(arg, 0, max(ranges) * 1.2)
            self.ranges[key] = next((r for r in ranges if value <= r * 1.2), max(ranges))
        return handler

    def _range_query(self, key):
        ranges = self.RANGES[key]

        def handler(arg):
            limits = self._min_max(arg, min(ranges), max(ranges))
            if limits:
                return limits
            current = self.ranges[key]
            return f"{(current if current is not None else ranges[1]):+.8E}"
        return handler

    def _auto(self, key):
        def handler(arg):
            if sim_bool(arg):
                self.ranges[key] = None
            elif self.ranges[key] is None:
                self.ranges[key] = self.RANGES[key][1]
        return handler

    def _nplc(self, prefix):
        def handler(arg):
            value = sim_number(arg, min(self.NPLC), max(self.NPLC))
            self.nplc[prefix] = next(n for n in self.NPLC if value <= n * 1.0001)  # rounds up
        return handler

    def _nplc_query(self, prefix):
        return lambda arg: (self._min_max(arg, min(self.NPLC), max(self.NPLC))
                            or f"{self.nplc[prefix]:+.8E}")

    def _band(self, prefix):
        def handler(arg):
            value = sim_number(arg, 3, 300e3)
            self.band[prefix] = max(f for f in AC_FILTERS if f <= value)  # rounds down
        return handler

    def _aperture(self, prefix):
        def handler(arg):
            value = sim_number(arg, 0.001, 1)
            self.aperture[prefix] = min(GATE_TIMES, key=lambda g: abs(g - value))
        return handler

    def _null(self, prefix, part):
        def handler(arg):
            state = self.null.setdefault(prefix, [False, 0.0])
            if part == "STAT":
                state[0] = sim_bool(arg)
            else:
                state[1] = sim_number(arg, -1.2e9, 1.2e9)
        return handler

    def _delay_query(self, arg):
        if self.delay is not None:
            return f"{self.delay:+.8E}"
        if self.function in self.AC_DELAY:
            return f"{self.AC_DELAY[self.function][self.band[self.function]]:+.8E}"
        return f"{self.AUTO_DELAY[self.function]:+.8E}"

    def _dbm_ref(self, arg):
        value = sim_number(arg, 50, 8000)
        self.dbm_ref = float(next(r for r in DBM_REFERENCES if value <= r))

    def _calc_func(self, arg):
        name = arg.strip().upper()
        name = {"AVERAGE": "AVER", "LIMIT": "LIM"}.get(name, name)
        if name not in ("NULL", "DB", "DBM", "AVER", "LIM"):
            raise SimError(-224, "Illegal parameter value")
        self.calc_func = name
        if self.calc_on:
            self.stats.clear()

    def _stat(self, what):
        def handler(arg):
            s = self.stats
            if what == "COUN":
                return f"{len(s):+.8E}"
            if not s:
                return f"{0:+.8E}"
            mean = sum(s) / len(s)
            values = {"AVER": mean, "MIN": min(s), "MAX": max(s),
                      "PTP": max(s) - min(s),
                      "SDEV": (math.sqrt(sum((x - mean) ** 2 for x in s) / (len(s) - 1))
                               if len(s) > 1 else 0.0)}
            return f"{values[what]:+.8E}"
        return handler

    def _set(self, name, convert):
        def handler(arg):
            setattr(self, name, convert(arg))
        return handler

    def _probe_type(self, arg):
        if arg.upper() not in PROBES.values():
            raise SimError(-224, "Illegal parameter value")
        self.probe["TYPE"] = arg.upper()

    def _probe_r0(self, kind):
        def handler(arg):
            self.probe[kind] = sim_number(arg, 49, 2100)
        return handler

    def _unit(self, arg):
        if arg.upper() not in TEMPERATURE_UNITS:
            raise SimError(-224, "Illegal parameter value")
        self.temp_unit = arg.upper()

    def _display(self, window):
        def handler(arg):
            self.display[window] = arg.strip().strip('"')
        return handler

    def _clear_display(self, window):
        def handler(arg):
            self.display[window] = ""
        return handler

    def _selftest(self, arg):
        self.reset()
        return "+0"

    def routes(self):
        routes = []
        for key in self.RANGES:
            k = re.escape(key)
            routes += [(rf"{k}:RANG", self._range(key)), (rf"{k}:RANG\?", self._range_query(key)),
                       (rf"{k}:RANG:AUTO", self._auto(key)),
                       (rf"{k}:RANG:AUTO\?",
                        lambda arg, key=key: "1" if self.ranges[key] is None else "0")]
        for prefix in self.nplc:
            p = re.escape(prefix)
            routes += [(rf"{p}:NPLC", self._nplc(prefix)),
                       (rf"{p}:NPLC\?", self._nplc_query(prefix)),
                       (rf"{p}:APER\?", lambda arg: self._min_max(arg, 9.97647059e-05, 1.00000151)
                        or f"{1 / self.LINE_HZ:+.8E}"),
                       (rf"{p}:APER", lambda arg: sim_number(arg, 9.9e-5, 1.01) and None)]
        for prefix in self.zero:
            p = re.escape(prefix)
            routes += [(rf"{p}:ZERO:AUTO",
                        lambda arg, prefix=prefix: self.zero.__setitem__(
                            prefix, {"ON": "1", "OFF": "0", "ONCE": "0", "1": "1",
                                     "0": "0"}[arg.upper()]) if arg.upper() in
                        ("ON", "OFF", "ONCE", "1", "0") else self._bad()),
                       (rf"{p}:ZERO:AUTO\?", lambda arg, prefix=prefix: self.zero[prefix])]
        for prefix in self.ocomp:
            routes += [(rf"{prefix}:OCOM", lambda arg, prefix=prefix: self.ocomp.__setitem__(
                           prefix, sim_bool(arg))),
                       (rf"{prefix}:OCOM\?", lambda arg, prefix=prefix:
                        "1" if self.ocomp[prefix] else "0")]
        for prefix in ("VOLT:AC", "CURR:AC"):
            routes += [(rf"{prefix}:BAND", self._band(prefix)),
                       (rf"{prefix}:BAND\?", lambda arg, prefix=prefix: f"{self.band[prefix]:+.8E}")]
        for prefix in ("FREQ", "PER"):
            routes += [(rf"{prefix}:RANG:LOW", self._band(prefix)),
                       (rf"{prefix}:APER", self._aperture(prefix)),
                       (rf"{prefix}:APER\?", lambda arg, prefix=prefix: self._min_max(
                           arg, 0.001, 1) or f"{self.aperture[prefix]:+.8E}")]
        for prefix in ("VOLT:DC", "VOLT:AC", "CURR:DC", "CURR:AC", "RES", "FRES", "FREQ",
                       "PER", "CAP", "TEMP"):
            p = re.escape(prefix)
            routes += [(rf"{p}:NULL:STAT", self._null(prefix, "STAT")),
                       (rf"{p}:NULL:VAL", self._null(prefix, "VAL"))]
        return routes + [
            (r"READ\?", self._read),
            (r"INIT", self._init),
            (r"FETC\?", self._fetch),
            (r"DATA:POIN\?", lambda arg: f"{len(self.memory):+d}"),
            (r"FUNC", self._function),
            (r"FUNC\?", lambda arg: f'"{self.function}"'),
            (r"VOLT:DC:IMP:AUTO", self._set("high_z", sim_bool)),
            (r"SAMP:COUN", self._set("samples", lambda a: int(sim_number(a, 1, MAX_SAMPLES)))),
            (r"TRIG:DEL", self._set("delay", lambda a: sim_number(a, 0, 3600))),
            (r"TRIG:DEL\?", self._delay_query),
            (r"TRIG:DEL:AUTO", lambda arg: setattr(self, "delay", None) if sim_bool(arg)
             else None),
            (r"SYST:LFR\?", lambda arg: f"+{self.LINE_HZ}"),
            (r"CALC:FUNC", self._calc_func),
            (r"CALC:STAT", self._set("calc_on", sim_bool)),
            (r"CALC:DBM:REF", self._dbm_ref),
            (r"CALC:DB:REF", self._set("db_ref", lambda a: sim_number(a, -200, 200))),
            (r"CALC:AVER:CLE", lambda arg: self.stats.clear()),
            *[(rf"CALC:AVER:{w}\?", self._stat(w))
              for w in ("COUN", "AVER", "MIN", "MAX", "SDEV", "PTP")],
            (r"TEMP:TRAN:TYPE", self._probe_type),
            (r"TEMP:TRAN:FRTD:RES", self._probe_r0("FRTD")),
            (r"TEMP:TRAN:RTD:RES", self._probe_r0("RTD")),
            (r"UNIT:TEMP", self._unit),
            (r"DISP", self._set("display_on", sim_bool)),
            (r"DISP:TEXT", self._display(1)),
            (r"DISP:WIND2:TEXT", self._display(2)),
            (r"DISP:TEXT:CLE", self._clear_display(1)),
            (r"DISP:WIND2:TEXT:CLE", self._clear_display(2)),
            (r"ROUT:TERM\?", lambda arg: "FRON"),
            (r"\*TST\?", self._selftest),
        ]

    @staticmethod
    def _bad():
        raise SimError(-224, "Illegal parameter value")
