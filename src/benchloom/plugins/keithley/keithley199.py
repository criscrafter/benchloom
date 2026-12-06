# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""Keithley 199 System DMM / Scanner, and a simulator for it.

The 199 predates SCPI. It takes letters with a number (F0 = DC volts, R2 = 3 V
range ...) and executes them on an ``X``. Every reading carries a prefix: N
(normal), O (overflow) or Z (zeroed) and the function, e.g. ``NDCV-000.0003E+0``.

The driver puts the meter in "one-shot on talk" (T1): each read triggers one new
reading, so a reading is never older than the call. Status (U0) and error (U1)
words are sent once instead of the next reading.

Source: Keithley Model 199 System DMM/Scanner Instruction Manual, document number
199-901-01 Rev. D (fourth printing, July 1987), section 3: device-dependent
commands (Table 3-8, pp. 3-14 and 3-15), ranges (Table 3-9), data format
(paragraph 3.9.12, Figure 3-6), U0 status word (Figure 3-8), U1 error word
(Figure 3-9), defaults (Table 3-7), scanner commands (Table 3-16); filter and
resolution: paragraph 2.6.3.
"""

from __future__ import annotations

import math
import re

from benchloom import CommandError, Device, Param, command
from benchloom.transports import SimTransport

# function name -> (F code, reading prefix, unit, ranges as (R code, full scale));
# no ranges: autorange only (the dB functions, Table 3-9)
FUNCTIONS = {
    "dc_volts": (0, "DCV", "V", [(1, 0.3), (2, 3.0), (3, 30.0), (4, 300.0)]),
    "ac_volts": (1, "ACV", "V", [(1, 0.3), (2, 3.0), (3, 30.0), (4, 300.0)]),
    "ohms": (2, "OHM", "Ω", [(1, 300.0), (2, 3e3), (3, 30e3), (4, 300e3), (5, 3e6),
                             (6, 30e6), (7, 300e6)]),
    "dc_amps": (3, "DCI", "A", [(1, 0.03), (2, 3.0)]),
    "ac_amps": (4, "ACI", "A", [(1, 0.03), (2, 3.0)]),
    "ac_volts_db": (5, "dBV", "dB", []),
    "ac_amps_db": (6, "dBI", "dB", []),
}
BY_CODE = {f_code: name for name, (f_code, *_rest) in FUNCTIONS.items()}
FILTERS = {"off": 0, "internal": 1, "front_panel": 2}  # P0, P1, P2 (paragraph 3.9.5)
TRIGGERS = ("continuous on talk", "one-shot on talk", "continuous on GET",
            "one-shot on GET", "continuous on X", "one-shot on X",
            "continuous on external trigger", "one-shot on external trigger")
# U1 error word (Figure 3-9): the digits after "199", in order; None = always zero
ERROR_BITS = ("trigger overrun", "interval overrun", "big string (display text over 10 "
              "characters)", "uncalibrated (E²PROM failed)", "no scanner installed",
              "channel 4 max (4-pole mode)", "channel 8 max", "calibration locked",
              "conflict (calibration in a wrong state)", "translator error 9",
              "no remote (REN false)", "illegal command (IDDC)",
              "illegal command option (IDDCO)", None,
              *(f"translator error {n}" for n in range(14, 22)), None, "translator error 23")
# Reading errors: a trigger arriving while a reading is processed. A read that timed
# out leaves this set; it says nothing about the setting just sent.
READING_ERRORS = {"trigger overrun", "interval overrun"}
READING = re.compile(r"^([NOZ])(DCV|ACV|OHM|DCI|ACI|dBV|dBI|RAT)([-+][0-9.]+E[-+]?[0-9]+)")
# A filtered one-shot reading on the 30 MΩ and 300 MΩ ranges took 11.5 s on the bench;
# the AR488 waits at most 32 s
READ_TIMEOUT = 35.0
DISPLAY_CHARS = 10
PREFIXES = ((1e6, "M"), (1e3, "k"), (1.0, ""), (1e-3, "m"))


def format_range(full_scale: float, unit: str) -> str:
    """A range as text, e.g. 300 mV or 3 kΩ."""
    factor, prefix = next((f, p) for f, p in PREFIXES if full_scale >= f or f == 1e-3)
    return f"{full_scale / factor:g} {prefix}{unit}"


def format_value(value: float) -> str:
    """A number for the V command, in the manual's form ±n.nnnnnnE±n."""
    if value == 0:
        return "+0.000000E+0"
    exponent = math.floor(math.log10(abs(value)))
    return f"{value / 10 ** exponent:+.6f}E{exponent:+d}"


def parse_reading(reply: str) -> tuple[str, str, float]:
    """(status N/O/Z, function prefix, value) from a reading such as NDCV-1.234E+0."""
    match = READING.match(reply.strip())
    if match is None:
        raise CommandError(f"unexpected reading from the 199: {reply!r}")
    status, prefix, number = match.groups()
    value = float(number)
    if status == "O":  # overflow: all 9s (paragraph 3.9.12, note 4)
        value = math.copysign(math.inf, value)
    return status, prefix, value


class Keithley199(Device):
    def connect(self) -> None:
        self.check_errors = bool(self.settings.get("check_errors", True))
        # The device clear restores the defaults (Table 3-7) and those saved with L1:
        # A, F, P, Q, I, R, S, W and Z may differ from the factory's. The rest is set
        # here: readings from the A/D converter (B0), with prefix (G0), EOI and bus
        # hold-off (K0), no SRQ (M0), CR LF (Y0), one-shot on talk (T1).
        self.transport.device_clear()
        self.transport.set_timeout(READ_TIMEOUT)
        self._error_word()  # clears errors left from before, which the clear may keep
        self._send("B0G0K0M0Y0T1")
        status = self._status_word()
        self.function = BY_CODE.get(status["F"], "dc_volts")
        self.scanner = status["scanner"] == 1

    # --- talking to the meter ---------------------------------------------------------
    def _send(self, codes: str) -> None:
        """Send codes and execute them; then check the error word if wanted.

        The driver checks its arguments itself, so the meter should never refuse a
        command. The error word is a backstop: on the bench the 199 set an error bit
        only when it showed the error on its display, 0.07 to over 0.8 s after the
        command, so an error may be reported by the next setting instead.
        """
        self.transport.write(codes + "X")
        if self.check_errors:
            errors = [e for e in self._error_word() if e not in READING_ERRORS]
            if errors:
                # an illegal command makes the 199 ignore the whole string (p. 3-28)
                raise CommandError(f"the 199 reports {', '.join(errors)} after {codes} "
                                   "(possibly caused by the setting before)")

    def _word(self, code: str) -> str:
        self.transport.write(code + "X")
        return self.transport.read().strip()

    def _status_word(self) -> dict[str, int]:
        """The U0 machine status word (Figure 3-8) as fields."""
        reply = self._word("U0")
        if not re.fullmatch(r"199\d{31}", reply):
            raise CommandError(f"unexpected status word from the 199: {reply!r}")
        fields, position = {}, 3
        for name, width in (("A", 1), ("B", 1), ("F", 1), ("G", 1), ("J", 1), ("K", 1),
                            ("M", 2), ("N", 2), ("O", 1), ("P", 1), ("Q", 6), ("R", 1),
                            ("S", 1), ("T", 1), ("W", 6), ("Y", 1), ("Z", 1), ("cal", 1),
                            ("scanner", 1)):
            fields[name] = int(reply[position:position + width])
            position += width
        return fields

    def _error_word(self) -> list[str]:
        """The U1 error word (Figure 3-9) as names; reading it clears it."""
        reply = self._word("U1")
        if not re.fullmatch(r"199[01]{24}", reply):
            raise CommandError(f"unexpected error word from the 199: {reply!r}")
        return [name for name, bit in zip(ERROR_BITS, reply[3:]) if bit == "1" and name]

    def _read(self) -> float:
        try:
            reply = self.transport.read()
        except TimeoutError:
            raise CommandError(
                "no reading from the 199 in time. In autorange an open or drifting input "
                "can keep the filter from settling: connect the input, set a fixed "
                "range or switch the filter off.") from None
        return parse_reading(reply)[2]

    # --- configuration ----------------------------------------------------------------
    @command("Select what to measure (ohms are four-wire when the sense leads are "
             "connected)", params={"function": Param(choices=tuple(FUNCTIONS))})
    def set_function(self, function: str) -> None:
        self._send(f"F{FUNCTIONS[function][0]}")
        self.function = function

    @command("Fixed range: the smallest range that holds this value (in the function's unit)")
    def set_range(self, value: float) -> None:
        _, _, unit, ranges = FUNCTIONS[self.function]
        fitting = [code for code, full_scale in ranges if abs(value) <= full_scale]
        if not fitting:
            largest = format_range(ranges[-1][1], unit) if ranges else "none, autorange only"
            raise CommandError(f"no {self.function} range holds {value:g} {unit} "
                               f"(largest fixed range: {largest})")
        self._send(f"R{fitting[0]}")

    @command("Choose the range automatically")
    def set_autorange(self) -> None:
        self._send("R0")

    @command("Resolution: 4 (4½ digits, 2.59 ms integration) or 5 (5½ digits, one line "
             "cycle); 300 kΩ and higher read 5½ digits only",
             params={"digits": Param(choices=(4, 5))})
    def set_digits(self, digits: int) -> None:
        self._send("S1" if digits == 5 else "S0")

    @command("Filter: off, internal (6 to 31 readings averaged, by range) or front_panel "
             "(30 readings); a filtered reading waits until the filter is full",
             params={"mode": Param(choices=tuple(FILTERS))})
    def set_filter(self, mode: str) -> None:
        self._send(f"P{FILTERS[mode]}")

    @command("Zero on: the present input becomes the zero baseline (like the ZERO key); off: "
             "readings absolute again")
    def set_zero(self, on: bool) -> None:
        self._send("Z1" if on else "Z0")
        if on:
            self._read()  # in one-shot mode the zero is taken with the next trigger

    @command("Zero relative to a value: readings become input minus this value")
    def set_zero_value(self, value: float) -> None:
        self._send(f"V{format_value(value)}")
        self._send("Z2")
        self._read()

    @command("Auto/cal multiplexer on (keeps the meter calibrated and zeroed) or off (faster)")
    def set_multiplex(self, on: bool) -> None:
        self._send("A1" if on else "A0")

    @command("Delay from trigger to measurement, 0 to 999.999 s", unit="s",
             params={"seconds": Param(min=0, max=999.999)})
    def set_trigger_delay(self, seconds: float) -> None:
        self._send(f"W{round(seconds * 1000)}")

    # --- measuring --------------------------------------------------------------------
    @command("Take one reading in the present function (infinite on overflow)")
    def measure(self) -> float:
        return self._read()

    def _measure_as(self, function: str) -> float:
        if function != self.function:
            self._send(f"F{FUNCTIONS[function][0]}R0")
            self.function = function
        return self._read()

    @command("Measure DC voltage", unit="V")
    def measure_dc_voltage(self) -> float:
        return self._measure_as("dc_volts")

    @command("Measure AC voltage (true RMS)", unit="V")
    def measure_ac_voltage(self) -> float:
        return self._measure_as("ac_volts")

    @command("Measure resistance (four-wire when the sense leads are connected)", unit="Ω")
    def measure_resistance(self) -> float:
        return self._measure_as("ohms")

    @command("Measure DC current", unit="A")
    def measure_dc_current(self) -> float:
        return self._measure_as("dc_amps")

    @command("Measure AC current (true RMS)", unit="A")
    def measure_ac_current(self) -> float:
        return self._measure_as("ac_amps")

    @command("Measure AC voltage in dB", unit="dB")
    def measure_ac_voltage_db(self) -> float:
        return self._measure_as("ac_volts_db")

    @command("Measure AC current in dB", unit="dB")
    def measure_ac_current_db(self) -> float:
        return self._measure_as("ac_amps_db")

    # --- scanner (option 1992) --------------------------------------------------------
    @command("Close one scanner channel (1 to 8; 1 to 4 in 4-pole mode), opening the others",
             params={"channel": Param(min=1, max=8)})
    def close_channel(self, channel: int) -> None:
        status = self._scanner_status()
        if status["O"] in (1, 3) and channel > 4:
            raise CommandError("the scanner is in 4-pole mode: channels 1 to 4 only")
        self._send(f"N{channel}")

    @command("Open all scanner channels")
    def open_channels(self) -> None:
        self._scanner_status()
        self._send("N0")

    @command("Scanner pole mode: 2 (volts, two-wire ohms) or 4 (four-wire ohms)",
             params={"poles": Param(choices=(2, 4))})
    def set_scanner_poles(self, poles: int) -> None:
        status = self._scanner_status()
        if poles == 4 and status["N"] > 4 and status["N"] not in (10, 20):
            raise CommandError("open the channels above 4 before choosing 4-pole mode")
        self._send("O0" if poles == 2 else "O1")

    def _scanner_status(self) -> dict[str, int]:
        status = self._status_word()
        if not status["scanner"]:
            raise CommandError("the 199 has no scanner (option 1992) installed")
        return status

    # --- display and status -----------------------------------------------------------
    @command(f"Show up to {DISPLAY_CHARS} characters on the display")
    def display_text(self, text: str) -> None:
        text = text.upper()
        if len(text) > DISPLAY_CHARS:
            raise CommandError(f"the display shows at most {DISPLAY_CHARS} characters")
        if not re.fullmatch(r"[ -~]*", text) or "@" in text or "X" in text:
            # spaces are sent as @; an X would end the command
            raise CommandError("the display text may not contain X, @ or non-ASCII "
                               "characters")
        self._send("D" + text.replace(" ", "@"))

    @command("Return the display to showing readings")
    def display_normal(self) -> None:
        self._send("D")

    @command("Are the front input terminals selected (not the rear)?")
    def front_terminals(self) -> bool:
        reply = self._word("U5")
        if reply not in ("RF=0", "RF=1"):
            raise CommandError(f"unexpected reply to U5: {reply!r}")
        return reply == "RF=0"

    @command("Errors since the last check, as text; empty when there are none (reading "
             "them clears them)")
    def get_errors(self) -> str:
        return ", ".join(self._error_word())

    @command("Settings as the meter reports them, e.g. 'dc_volts, range 300 V, 5½ digits'")
    def get_status(self) -> str:
        s = self._status_word()
        name = BY_CODE.get(s["F"], f"function {s['F']}")
        parts = [name]
        if s["R"] == 0 or name not in FUNCTIONS or not FUNCTIONS[name][3]:
            parts.append("autorange")
        else:
            _, _, unit, ranges = FUNCTIONS[name]
            full_scale = dict(ranges).get(s["R"], ranges[-1][1])  # R5-R7 = 300 V, 3 A
            parts.append("range " + format_range(full_scale, unit))
        parts += ["5½ digits" if s["S"] else "4½ digits",
                  f"filter {next(k for k, v in FILTERS.items() if v == s['P'])}"
                  if s["P"] in FILTERS.values() else f"filter {s['P']}",
                  "zero on" if s["Z"] else "zero off",
                  "multiplexer on" if s["A"] else "multiplexer off",
                  f"trigger {TRIGGERS[s['T']]}" if s["T"] < len(TRIGGERS) else f"T{s['T']}"]
        if s["W"]:
            parts.append(f"delay {s['W'] / 1000:g} s")
        parts.append("scanner installed" if s["scanner"] else "no scanner")
        return ", ".join(parts)

    @command("Run the self-test (ROM, RAM, E²PROM); true when it passes")
    def self_test(self) -> bool:
        self.transport.write("J0X")
        result = self._status_word()["J"]
        if result == 2:
            raise CommandError("the 199's self-test failed: E²PROM (calibration invalid)")
        return result == 1

    def identify(self) -> str:
        return "Keithley 199: " + self.get_status()


class Keithley199Sim(SimTransport):
    """A 199 measuring a fixed set of inputs, with the front terminals selected."""

    INPUTS = {0: 1.23456, 1: 0.456789, 2: 1000.21, 3: 0.0123456, 4: 0.00567, 5: -6.8,
              6: -44.9}
    CODE = re.compile(r"[ABFGJKMNOPQRSTUWYZ]\d+|V[-+]?[0-9.]+(E[-+]?\d+)?|D[^X]*|X")

    def __init__(self, **options):
        super().__init__(**options)
        self.state = {"A": 1, "B": 0, "F": 0, "G": 0, "J": 0, "K": 0, "M": 0, "N": 0,
                      "O": 0, "P": 1, "Q": 0, "R": 4, "S": 1, "T": 6, "W": 0, "Y": 0,
                      "Z": 0}
        self.errors = set()
        self.pending = []
        self.word = None  # a status word sent instead of the next reading
        self.display = ""
        self.zero = 0.0
        self.value = 0.0
        self.cleared = 0
        self.scanner = True  # option 1992 fitted, as on the bench

    LIMITS = {"A": 1, "B": 2, "F": 6, "G": 7, "J": 0, "K": 3, "M": 63, "N": 28, "O": 3,
              "P": 2, "Q": 999999, "R": 7, "S": 1, "T": 7, "U": 5, "W": 999999, "Y": 3,
              "Z": 2}

    def _execute(self, codes: list[str]) -> None:
        for code in codes:
            letter, rest = code[0], code[1:]
            if letter == "V":
                self.value = float(rest)
            elif letter == "D":
                if len(rest) > DISPLAY_CHARS:
                    self.errors.add(2)
                else:
                    self.display = rest.replace("@", " ")
            elif letter == "U":
                self.word = self._words(int(rest))
            elif letter == "J":
                self.state["J"] = 1
            else:
                self.state[letter] = int(rest)
                if letter == "Z" and rest == "1":
                    self.zero = self.INPUTS[self.state["F"]]
                elif letter == "Z" and rest == "2":
                    self.zero = self.value

    def _words(self, n: int) -> str:
        if n == 0:
            s = self.state
            return ("199" + "".join(str(s[k]) for k in "ABFGJK") + f"{s['M']:02d}"
                    f"{s['N']:02d}{s['O']}{s['P']}{s['Q']:06d}{s['R']}{s['S']}{s['T']}"
                    f"{s['W']:06d}{s['Y']}{min(s['Z'], 1)}0{int(self.scanner)}")
        if n == 1:
            bits = "".join("1" if i in self.errors else "0" for i in range(24))
            self.errors.clear()
            return "199" + bits
        if n == 5:
            return "RF=0"
        return "199"

    def handle(self, line: str) -> str | None:
        text = line.replace(" ", "")
        position = 0
        while position < len(text):
            match = self.CODE.match(text, position)
            if match is None:
                self.errors.add(11)  # IDDC: the whole string is ignored
                self.pending = []
                return None
            code, position = match.group(), match.end()
            if code == "X":
                codes, self.pending = self.pending, []
                self._execute(codes)
                continue
            letter, rest = code[0], code[1:]
            if letter in self.LIMITS and rest.isdigit() and int(rest) > self.LIMITS[letter]:
                self.errors.add(12)  # IDDCO
                self.pending = []
                return None
            self.pending.append(code)
        return None

    def device_clear(self) -> None:
        self.cleared += 1
        self.state.update(B=0, G=0, K=0, M=0, T=6, Y=0, J=0)
        self.pending, self.word = [], None

    def _reading(self) -> str:
        f_code = self.state["F"]
        name = BY_CODE[f_code]
        _, prefix, _, ranges = FUNCTIONS[name]
        value = self.INPUTS[f_code]
        full_scale = dict(ranges).get(self.state["R"]) if ranges else None
        if full_scale is None and ranges and self.state["R"]:
            full_scale = ranges[-1][1]
        status = "N"
        if self.state["Z"]:
            value -= self.zero
            status = "Z"
        if full_scale is not None and abs(value) > full_scale * 1.01:
            return f"O{prefix}{'-' if value < 0 else '+'}9.999999E+9"
        return f"{status}{prefix}{value:+.6E}"

    def read_until(self, term: bytes) -> bytes:
        if not self._out:
            if self.word is not None:
                self.reply(self.word)
                self.word = None
            elif self.state["T"] in (0, 1):  # on talk
                self.reply(self._reading())
        return super().read_until(term)
