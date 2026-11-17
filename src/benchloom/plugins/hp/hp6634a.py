# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""HP 6632A, 6633A and 6634A DC power supplies (two quadrants), and a simulator.

The 6632A-6634A predate SCPI: short HP-IB commands such as VSET 5 and VOUT?, with
replies of plain numbers. Everything here is from the HP operating manual for the
6632A, 6633A and 6634A (part no. 5957-6360, May 1992 revision, with the 3/23/88
change sheet): commands Table 6-1, ranges Table 6-2, status bits Table 6-4, error
codes Table 6-6, self-test codes Table 6-7. Page numbers below are the manual's. The
three models take the same commands and differ in their ranges (MODELS).

Not included: service requests (SRQ, PON); Benchloom does not receive them, and PON
writes non-volatile memory and is accepted only once per power-on (p. 6-11). Nor
calibration (CMODE, CDATA, CSAVE, appendix A), left out on purpose: wrong constants
spoil the supply's calibration. Note for adding it: on the bench, leaving calibration
mode (CMODE 0) switched the output on, even after OUT 0 in calibration mode.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from benchloom import CommandError, Device, Param, command
from benchloom.transports import SimTransport

@dataclass(frozen=True)
class Ratings:
    max_volts: float  # programmable maximum
    min_amps: float  # below it the supply sets the minimum (Table 6-2, note **)
    max_amps: float
    max_ovp: float
    sink_offset: float  # the sink limit is this much beyond the current limit (A)


# Programmable ranges: Table 6-2 (the same as Table 1-1); the sink offset is the
# "-Current offset" of Table 1-1
MODELS = {
    "6632A": Ratings(max_volts=20.475, min_amps=0.02, max_amps=5.1188, max_ovp=22.0,
                     sink_offset=0.25),
    "6633A": Ratings(max_volts=51.188, min_amps=0.008, max_amps=2.0475, max_ovp=55.0,
                     sink_offset=0.1),
    "6634A": Ratings(max_volts=102.38, min_amps=0.004, max_amps=1.0238, max_ovp=110.0,
                     sink_offset=0.05),
}
MAX_DELAY = 32.767  # DLY, in 4 ms steps (p. 6-10)

# Status, Astatus, Fault and Mask register bits (Table 6-4)
CV, CC_POS, UNR, OV, OT, OC, ERR, INH, CC_NEG, FAST, NORM = (
    1, 2, 4, 8, 16, 64, 128, 256, 512, 1024, 2048)
STATUS_NAMES = {CV: "CV", CC_POS: "+CC", UNR: "unregulated", OV: "over-voltage",
                OT: "over-temperature", OC: "over-current", ERR: "error",
                INH: "remote inhibit", CC_NEG: "-CC", FAST: "FAST", NORM: "NORMAL"}
FAULT_BITS = (OV, OT, OC, UNR, INH)

ERRORS = {  # Table 6-6
    1: "EEPROM save failed", 2: "second PON after power-on",
    4: "second DC PON after power-on", 5: "no relay option present",
    8: "addressed to talk and nothing to say", 10: "header expected",
    11: "unrecognized header", 20: "number expected", 21: "number syntax",
    22: "number out of internal range", 30: "comma expected", 31: "terminator expected",
    41: "parameter out of range", 42: "voltage programming error",
    43: "current programming error", 44: "overvoltage programming error",
    45: "delay programming error", 46: "mask programming error",
    50: "multiple CSAVE commands", 51: "EEPROM checksum",
    52: "calibration mode disabled", 53: "CAL channel out of range",
    54: "CAL full scale out of range", 55: "CAL offset out of range",
    59: "CAL DISABLE jumper in",
}
SELF_TEST = {  # Table 6-7
    1: "HP-IB ROM checksum", 2: "HP-IB RAM test", 3: "HP-IB chip",
    4: "HP-IB microprocessor timer slow", 5: "HP-IB microprocessor timer fast",
    11: "PSI ROM checksum", 12: "PSI RAM test", 14: "PSI microprocessor timer slow",
    15: "PSI microprocessor timer fast", 16: "A/D test reads high",
    17: "A/D test reads low", 18: "CV/CC zero too high", 19: "CV/CC zero too low",
    20: "CV Ref FS too high", 21: "CV Ref FS too low", 22: "CC Ref FS too high",
    23: "CC Ref FS too low", 24: "DAC test failed", 51: "EEROM checksum failed",
}


def _names(bits: int, only=None) -> str:
    return ", ".join(name for bit, name in STATUS_NAMES.items()
                     if bits & bit and (only is None or bit in only))


class HP6634A(Device):
    MODELS = MODELS
    model = "6634A"  # the plugin's [[device.model]] entries pick the others

    @property
    def identity(self) -> str:
        """What ID? answers: the model number (p. 6-13), e.g. HP6634A on the bench."""
        return f"HP{self.model}"

    def _query(self, text: str) -> str:
        return self.transport.query(text).strip()

    def _number(self, text: str) -> float:
        reply = self._query(text)
        try:
            return float(reply)
        except ValueError:
            raise CommandError(f"{text} returned {reply!r}, not a number") from None

    def _error(self) -> int:
        return int(self._number("ERR?"))

    def _send(self, text: str) -> None:
        self.transport.write(text)
        if self.settings.get("check_errors", True):
            code = self._error()
            if code:
                raise CommandError(f"the supply reported error {code} "
                                   f"({ERRORS.get(code, 'unknown')}) after {text!r}")

    def connect(self) -> None:
        try:
            # An error left from before (8 after an empty read, for example) is
            # cleared by reading it (p. 6-13); on the bench it also cost the first
            # ID? reply.
            self._error()
        except (TimeoutError, CommandError):
            pass
        try:
            identity = self._query("ID?")
        except TimeoutError:
            identity = ""
        if identity != self.identity:
            raise CommandError(f"the instrument answers ID? with {identity!r}, "
                               f"not {self.identity!r}")

    # --- output -----------------------------------------------------------------------
    @command("Set the output voltage", params={"volts": Param(unit="V", min=0, max="max_volts")})
    def set_voltage(self, volts: float) -> None:
        self._send(f"VSET {volts:.4f}")

    @command("Set the current limit ({min_amps:g} A minimum: lower values give the "
             "minimum). Also sets the sink limit: about {sink_offset:g} A beyond it, "
             "negative", params={"amps": Param(unit="A", min=0, max="max_amps")})
    def set_current(self, amps: float) -> None:
        self._send(f"ISET {amps:.5f}")

    @command("Switch the output on or off (the supply also switches it on at power-on)")
    def set_output(self, on: bool) -> None:
        self._send("OUT 1" if on else "OUT 0")

    @command("Return to the power-on state (CLR): output ON at 0 V, minimum current, "
             "OVP at its maximum, OCP off; clears the trips")
    def reset(self) -> None:
        self._send("CLR")

    # --- protection ---------------------------------------------------------------------
    @command("Set the over-voltage protection level (trips a crowbar across the output)",
             params={"volts": Param(unit="V", min=0, max="max_ovp")})
    def set_ovp(self, volts: float) -> None:
        self._send(f"OVSET {volts:.2f}")

    @command("Switch over-current protection on or off (trips on a change from CV to CC)")
    def set_ocp(self, on: bool) -> None:
        self._send("OCP 1" if on else "OCP 0")

    @command("Clear a tripped over-voltage or over-current protection (RST); remove the "
             "cause first, or it trips again")
    def clear_protection(self) -> None:
        self._send("RST")

    @command("Set the reprogramming delay: how long after a change CV, CC and "
             "unregulated are kept from the fault register and OCP (4 ms steps; "
             "8 ms FAST, 80 ms NORMAL at power-on)",
             params={"seconds": Param(unit="s", min=0, max=MAX_DELAY)})
    def set_delay(self, seconds: float) -> None:
        self._send(f"DLY {seconds:.3f}")

    # --- measurements and status --------------------------------------------------------
    @command("Measure the output voltage", unit="V")
    def measure_voltage(self) -> float:
        return self._number("VOUT?")

    @command("Measure the output current; negative when the supply sinks current", unit="A")
    def measure_current(self) -> float:
        return self._number("IOUT?")

    @command("Measure the output power (voltage × current); negative when sinking", unit="W")
    def measure_power(self) -> float:
        return self.measure_voltage() * self.measure_current()

    def _status(self) -> int:
        return int(self._number("STS?"))

    @command("Regulation mode: CV, CC (sourcing), -CC (sinking), UNREGULATED or OFF")
    def get_mode(self) -> str:
        bits = self._status()
        for bit, name in ((CV, "CV"), (CC_POS, "CC"), (CC_NEG, "-CC"), (UNR, "UNREGULATED")):
            if bits & bit:
                return name
        return "OFF"

    @command("Active faults, e.g. 'over-voltage', or an empty text when there are none")
    def get_faults(self) -> str:
        return _names(self._status(), FAULT_BITS)

    @command("Faults since the last call (or the connection), also ones gone again "
             "(accumulated status, ASTS?)")
    def get_latched_faults(self) -> str:
        return _names(int(self._number("ASTS?")), FAULT_BITS)

    @command("Everything the status register shows, e.g. 'CV, FAST'")
    def get_status(self) -> str:
        return _names(self._status())

    @command("FAST or NORMAL: the rear-panel switch (FAST responds quicker, with more noise)")
    def get_speed_mode(self) -> str:
        return "FAST" if self._status() & FAST else "NORMAL"

    @command("Choose which conditions set the fault register (UNMASK): the sum of the "
             "bit weights of Table 6-4, e.g. 8 + 64 = over-voltage and over-current",
             params={"mask": Param(min=0, max=4095)})
    def set_fault_mask(self, mask: int) -> None:
        self._send(f"UNMASK {mask}")

    @command("Conditions in the fault register (those of the mask that came on); "
             "reading clears it")
    def get_fault_register(self) -> str:
        return _names(int(self._number("FAULT?")))

    # --- instrument ---------------------------------------------------------------------
    @command("Model number (ID?)")
    def idn(self) -> str:
        return self._query("ID?")

    @command("Firmware versions (ROM?): HP-IB interface, then power supply interface")
    def get_firmware(self) -> str:
        return self._query("ROM?")

    @command("Run the self-test (TEST?): 'passed', or the failure. It leaves the output "
             "as it is")
    def self_test(self) -> str:
        code = int(self._number("TEST?"))
        return "passed" if code == 0 else f"{code}: {SELF_TEST.get(code, 'unknown')}"

    @command("Read and clear the error register: 0 when there is no error")
    def get_error(self) -> int:
        return self._error()

    @command("Switch the display on or off (off speeds up commands and lowers FAST-mode noise)")
    def set_display(self, on: bool) -> None:
        self._send("DSP 1" if on else "DSP 0")

    @command("Send a raw command (no error check)")
    def write(self, text: str) -> None:
        self.transport.write(text)

    @command("Send a raw query and return the reply")
    def query(self, text: str) -> str:
        return self._query(text)

    def close(self) -> None:
        if not self.leave_output_on():
            self.transport.write("OUT 0")


class HP6634ASim(SimTransport):
    """A 6632A, 6633A or 6634A feeding a 100 Ω resistor, rear switch on FAST."""

    MODELS = MODELS
    model = "6634A"
    LOAD_OHMS = 100.0

    def __init__(self, **options):
        self.ratings = MODELS[self.model]
        super().__init__(**options)
        self.power_on()

    def power_on(self) -> None:
        self.volts, self.amps, self.ovp = 0.0, self.ratings.min_amps, self.ratings.max_ovp
        self.output, self.ocp, self.delay, self.display = True, False, 0.008, True
        self.mask, self.fault, self.error, self.tripped = 0, 0, 0, 0
        self.astatus = self._bits()

    def _bits(self) -> int:
        bits = FAST | self.tripped | (ERR if self.error else 0)
        if self.output and not self.tripped:
            bits |= CV if self.volts / self.LOAD_OHMS <= self.amps else CC_POS
        return bits

    def _output(self) -> tuple[float, float]:
        if not self.output or self.tripped:
            return 0.0, 0.0
        amps = self.volts / self.LOAD_OHMS
        if amps <= self.amps:
            return self.volts, amps
        return self.amps * self.LOAD_OHMS, self.amps

    def _update(self) -> None:
        before = self.astatus
        if self.output:
            if self.volts > self.ovp:
                self.tripped |= OV
            if self.ocp and self._bits() & CC_POS:
                self.tripped |= OC
        now = self._bits()
        self.fault |= now & self.mask & ~before
        self.astatus |= now

    def _fail(self, code: int) -> None:
        self.error = code

    def handle(self, line: str) -> str | None:
        replies = []
        for unit in line.split(";"):
            unit = unit.strip().upper()
            if unit:
                reply = self._unit(unit)
                if reply is not None:
                    replies.append(reply)
        return ";".join(replies) if replies else None

    def _unit(self, unit: str) -> str | None:
        match = re.fullmatch(r"([A-Z]+\??)\s*(.*)", unit)
        if not match:
            return self._fail(10)
        header, arg = match.groups()
        numbers = arg.replace(" ", "").split(",") if arg else []
        try:
            values = [float(n) for n in numbers]
        except ValueError:
            return self._fail(21)
        value = values[0] if values else None
        if header in ("VSET", "ISET", "OVSET", "OCP", "OUT", "DLY", "DSP",
                      "UNMASK") and value is None:
            return self._fail(20)
        if header == "VSET":
            if not 0 <= value <= self.ratings.max_volts:
                return self._fail(41)
            self.volts = value
        elif header == "ISET":
            if not 0 <= value <= self.ratings.max_amps:
                return self._fail(42)
            self.amps = max(self.ratings.min_amps, value)
        elif header == "OVSET":
            if not 0 <= value <= self.ratings.max_ovp:
                return self._fail(43)
            self.ovp = value
        elif header in ("OCP", "OUT", "DSP"):
            if value not in (0, 1):
                return self._fail(30)
            setattr(self, {"OCP": "ocp", "OUT": "output", "DSP": "display"}[header],
                    bool(value))
        elif header == "DLY":
            if not 0 <= value <= MAX_DELAY:
                return self._fail(44)
            self.delay = round(value / 0.004) * 0.004
        elif header == "UNMASK":
            if not 0 <= value <= 4095:
                return self._fail(45)
            self.mask = int(value)
        elif header == "RST":
            self.tripped = 0
        elif header == "CLR":
            self.power_on()
        elif header == "VOUT?":
            return f"{self._output()[0]:7.2f}"
        elif header == "IOUT?":
            return f"{self._output()[1]:7.4f}"
        elif header == "STS?":
            self._update()
            return f"{self._bits():6d} "
        elif header == "ASTS?":
            self._update()
            bits, self.astatus = self.astatus, self._bits()
            return f"{bits:6d} "
        elif header == "FAULT?":
            self._update()
            bits, self.fault = self.fault, 0
            return f"{bits:6d} "
        elif header == "ERR?":
            code, self.error = self.error, 0
            return f"{code:6d} "
        elif header == "TEST?":
            return "     0 "
        elif header == "ID?":
            return f"HP{self.model}"
        elif header == "ROM?":
            return "B01 B01"  # as the 6634A on the bench
        else:
            return self._fail(11)
        self._update()
        return None
