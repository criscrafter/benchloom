# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""HP 6645A and 6655A DC power supplies (664xA / 665xA series), and a simulator.

Commands and limits are from the Agilent programming guide for the 664xA, 665xA,
667xA, 668xA and 669xA supplies (part no. 5964-8269); page numbers below are the
guide's. The models take the same commands and differ in their limits (MODELS):
Table 3-1 of that guide, also Table 2-3 of the Keysight service manual for the
654xA, 655xA, 664xA and 665xA supplies (p. 13).
Calibration is not included: the guide leaves it to appendix A of the Operating Guide.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass

from benchloom import Param, ScpiDevice, command
from benchloom.plugin import CommandError
from benchloom.scpi import ScpiSimulator, SimError, sim_bool, sim_number


@dataclass(frozen=True)
class Ratings:
    max_volts: float  # programmable maximum (Table 3-1)
    max_amps: float
    max_ovp: float
    rst_amps: float  # the current *RST sets (Table 3-1)


MODELS = {
    "6645A": Ratings(max_volts=122.85, max_amps=1.535, max_ovp=132.0, rst_amps=0.006),
    "6655A": Ratings(max_volts=122.85, max_amps=4.095, max_ovp=132.0, rst_amps=0.016),
}
# OUTP:PROT:DEL maximum: the command summary (p. 47) says 32.767, Table 3-1 32.727; a
# 6645A on the bench answered OUTP:PROT:DEL? MAX with 32.767
MAX_DELAY = 32.767
# *SAV / *RCL locations of the 664xA, 665xA, 667xA (*SAV, p. 31; *RCL lists only 0-3)
LOCATIONS = (0, 1, 2, 3, 4)

# Status Operation register (CV/CC/trigger) and Questionable register (faults) bits
OPER_WTG, OPER_CV, OPER_CC = 32, 256, 1024
QUES_BITS = {1: "over-voltage", 2: "over-current", 16: "over-temperature",
             512: "remote inhibit", 1024: "unregulated"}

# Characters the front panel display shows (DISP:TEXT, p. 36); others show as a
# "starburst". Letters are upper case only.
DISPLAY_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _|\"$<>+-/=?.:,")


def _fault_names(bits: int) -> str:
    return ", ".join(name for bit, name in QUES_BITS.items() if bits & bit)


class HP6655A(ScpiDevice):
    MODELS = MODELS
    model = "6655A"  # the plugin's [[device.model]] entries pick the others

    @property
    def family(self) -> str:
        """*IDN? must name a model of this series: 665 for a 6655A, e.g. 6651A."""
        return self.model[:3]

    def _query_or_nothing(self, text: str) -> str:
        """The reply, or "" when none comes (a GPIB adapter may return an empty line)."""
        try:
            return self.transport.query(text)
        except TimeoutError:
            return ""

    def connect(self) -> None:
        identity = self._query_or_nothing("*IDN?")
        model = identity.split(",")[1].strip() if identity.count(",") >= 3 else ""
        if model.startswith(self.family):
            # STAT:PRES sets every PTR filter bit, so each new fault is latched in the
            # Questionable Event register for get_latched_faults (p. 41). Then *CLS:
            # errors from before (on the bench: -420 after a GPIB scan addressed the
            # supply to talk) would fail the first setting; it clears the error queue
            # and the event registers and leaves the output as it is (p. 27).
            self.transport.write("STAT:PRES")
            self.transport.write("*CLS")
            return
        if not identity.strip():
            # The supply may be set to its ARPS compatibility language (appendix B),
            # which has ID? instead of *IDN? (Table B-1); a 6645A so set answered
            # 'ID HP6645A' on the bench. Ask only now: ID? is no SCPI command.
            other = self._query_or_nothing("ID?")
            if other.strip().upper().startswith("ID HP"):
                raise CommandError(
                    f"the supply answers ID? with {other.strip()!r}: it is set to the "
                    "compatibility language, not SCPI. Send it SYST:LANG TMSL once (the "
                    "choice is kept at power-off; the supply then recalls the state "
                    "saved in location 0, output on/off included) and try again.")
            raise CommandError("the supply does not answer *IDN?")
        raise CommandError(f"the instrument answers *IDN? with {identity!r}, "
                           f"not as a {self.family}xA supply")

    # --- output -------------------------------------------------------------------
    @command("Set the output voltage", params={"volts": Param(unit="V", min=0, max="max_volts")})
    def set_voltage(self, volts: float) -> None:
        self.send(f"VOLT {volts:.4f}")

    @command("Set the current limit", params={"amps": Param(unit="A", min=0, max="max_amps")})
    def set_current(self, amps: float) -> None:
        self.send(f"CURR {amps:.4f}")

    @command("The programmed output voltage (not a measurement)", unit="V")
    def get_voltage_setting(self) -> float:
        return self.ask_number("VOLT?")

    @command("The programmed current limit (not a measurement)", unit="A")
    def get_current_setting(self) -> float:
        return self.ask_number("CURR?")

    @command("Switch the output on or off")
    def set_output(self, on: bool) -> None:
        self.send("OUTP ON" if on else "OUTP OFF")

    @command("Is the output switched on? (Stays true while a protection has tripped)")
    def is_output_on(self) -> bool:
        return self.ask_number("OUTP?") == 1

    @command("Wait until the output has settled after the last changes (*OPC?)")
    def wait_settled(self) -> None:
        if self.ask_number("*OPC?") != 1:  # the 6645A on the bench answers '+1'
            raise CommandError("*OPC? did not return 1")

    # --- protection ---------------------------------------------------------------
    @command("Set the over-voltage protection level",
             params={"volts": Param(unit="V", min=0, max="max_ovp")})
    def set_ovp(self, volts: float) -> None:
        self.send(f"VOLT:PROT {volts:.3f}")

    @command("The over-voltage protection level", unit="V")
    def get_ovp(self) -> float:
        return self.ask_number("VOLT:PROT?")

    @command("Switch over-current protection on or off (trips instead of limiting)")
    def set_ocp(self, on: bool) -> None:
        self.send("CURR:PROT:STAT ON" if on else "CURR:PROT:STAT OFF")

    @command("Is over-current protection on?")
    def is_ocp_on(self) -> bool:
        return self.ask_number("CURR:PROT:STAT?") == 1

    @command("Set the delay before a CV, CC or unregulated state is reported after a "
             "change; it also delays the over-current trip, not the over-voltage one",
             params={"seconds": Param(unit="s", min=0, max=MAX_DELAY)})
    def set_protection_delay(self, seconds: float) -> None:
        self.send(f"OUTP:PROT:DEL {seconds:.3f}")

    @command("The protection delay", unit="s")
    def get_protection_delay(self) -> float:
        return self.ask_number("OUTP:PROT:DEL?")

    @command("Clear a tripped protection; the output returns to its previous state")
    def clear_protection(self) -> None:
        self.send("OUTP:PROT:CLE")

    # --- measurements and status --------------------------------------------------
    @command("Measure the output voltage", unit="V")
    def measure_voltage(self) -> float:
        return self.ask_number("MEAS:VOLT?")

    @command("Measure the output current", unit="A")
    def measure_current(self) -> float:
        return self.ask_number("MEAS:CURR?")

    @command("Measure the output power (voltage × current)", unit="W")
    def measure_power(self) -> float:
        return self.measure_voltage() * self.measure_current()

    @command("Regulation mode: CV (constant voltage), CC (current limit) or OFF")
    def get_mode(self) -> str:
        bits = int(self.ask_number("STAT:OPER:COND?"))
        if bits & OPER_CC:
            return "CC"
        if bits & OPER_CV:
            return "CV"
        return "OFF"

    @command("Active faults, e.g. 'over-voltage', or an empty text when there are none")
    def get_faults(self) -> str:
        return _fault_names(int(self.ask_number("STAT:QUES:COND?")))

    @command("Faults that occurred since the last call (or the connection), even if they "
             "are gone again; reading clears them")
    def get_latched_faults(self) -> str:
        return _fault_names(int(self.ask_number("STAT:QUES?")))

    # --- triggered changes --------------------------------------------------------
    @command("Set the voltage that the next trigger applies",
             params={"volts": Param(unit="V", min=0, max="max_volts")})
    def set_triggered_voltage(self, volts: float) -> None:
        self.send(f"VOLT:TRIG {volts:.4f}")

    @command("Set the current limit that the next trigger applies",
             params={"amps": Param(unit="A", min=0, max="max_amps")})
    def set_triggered_current(self, amps: float) -> None:
        self.send(f"CURR:TRIG {amps:.4f}")

    @command("Arm the trigger for one trigger (INIT); without it triggers are ignored")
    def arm_trigger(self) -> None:
        self.send("INIT")

    @command("Keep the trigger armed after each trigger (on), or arm it only once (off)")
    def set_trigger_continuous(self, on: bool) -> None:
        self.send("INIT:CONT ON" if on else "INIT:CONT OFF")

    @command("Trigger: apply the triggered voltage and current now")
    def trigger(self) -> None:
        self.send("TRIG")

    @command("Cancel the pending triggered levels and disarm the trigger (ABOR)")
    def abort_trigger(self) -> None:
        self.send("ABOR")

    @command("Is the trigger armed and waiting for a trigger?")
    def is_waiting_for_trigger(self) -> bool:
        return bool(int(self.ask_number("STAT:OPER:COND?")) & OPER_WTG)

    # --- stored states ------------------------------------------------------------
    @command("Save voltage, current, protection, output on/off, relay and digital port "
             "settings to a memory location (non-volatile; location 0 may be the "
             "power-on state)", params={"location": Param(choices=LOCATIONS)})
    def save_state(self, location: int) -> None:
        self.send(f"*SAV {location}")

    @command("Recall a saved state. Careful: this can switch the output on at the "
             "saved voltage", params={"location": Param(choices=LOCATIONS)})
    def recall_state(self, location: int) -> None:
        self.send(f"*RCL {location}")

    # --- front panel display ------------------------------------------------------
    @command("Show text on the display: up to 12 characters (15 with . , :), A-Z, 0-9, "
             "space and _ | \" $ < > + - / = ? . : ,  Letters are shown in upper case.")
    def display_text(self, text: str) -> None:
        text = text.upper()
        bad = sorted(set(text) - DISPLAY_CHARS)
        if bad:
            raise CommandError(f"display_text(): the display cannot show {''.join(bad)!r}")
        self.send(f"DISP:TEXT '{text}'")
        self.send("DISP:MODE TEXT")

    @command("Show the readings on the display again")
    def display_normal(self) -> None:
        self.send("DISP:MODE NORM")

    @command("Switch the display on or off (off blanks the characters, not the annunciators)")
    def set_display(self, on: bool) -> None:
        self.send("DISP ON" if on else "DISP OFF")

    # --- output relay option and digital port -------------------------------------
    @command("Close (on) or open (off) the output relay. Needs the relay option; check "
             "get_options() first")
    def set_relay(self, on: bool) -> None:
        self.send("OUTP:REL ON" if on else "OUTP:REL OFF")

    @command("Output relay polarity: NORM (as the output) or REV (reversed). Needs the "
             "relay option", params={"polarity": Param(choices=("NORM", "REV"))})
    def set_relay_polarity(self, polarity: str) -> None:
        self.send(f"OUTP:REL:POL {polarity}")

    @command("Set the digital port (when configured as digital I/O by its internal "
             "jumper): bit 0 = pin 1, bit 1 = pin 2, bit 2 = pin 3 (0 input, 1 output)",
             params={"value": Param(min=0, max=7)})
    def set_digital_port(self, value: int) -> None:
        self.send(f"DIG:DATA {value}")

    @command("Read the digital port: bits 0 and 1 as programmed, bit 2 the level at pin 3")
    def get_digital_port(self) -> int:
        return int(self.ask_number("DIG:DATA?"))

    # --- instrument -----------------------------------------------------------------
    @command("Installed options (*OPT?), '0' when there are none")
    def get_options(self) -> str:
        return self.ask("*OPT?").strip()

    @command("Run the self-test (*TST?): 0 when it passes, else an error code")
    def self_test(self) -> int:
        return int(self.ask_number("*TST?"))

    def close(self) -> None:
        if not self.leave_output_on():
            self.transport.write("OUTP OFF")


class HP6655ASim(ScpiSimulator):
    """A 6655A feeding a 50 Ω resistor, or a 6645A feeding 100 Ω."""

    MODELS = MODELS
    model = "6655A"
    LOAD_OHMS = {"6645A": 100.0, "6655A": 50.0}

    def __init__(self, **options):
        self.ratings = MODELS[self.model]
        # firmware as on the bench (the 6645A and the 6655A had the same)
        self.identity = f"HEWLETT-PACKARD,{self.model},0,fA.02.02sA.01.06pA.02.01"
        self.load_ohms = self.LOAD_OHMS[self.model]
        super().__init__(**options)
    relay_option = False  # set True for a supply with the output relay option
    SAVED = ("volts", "amps", "ocp", "output", "ovp", "delay", "relay", "polarity", "digital")

    def reset(self) -> None:
        self.volts, self.amps, self.output = 0.0, self.ratings.rst_amps, False
        self.ovp, self.ocp, self.delay = self.ratings.max_ovp, False, 0.2
        self.relay, self.polarity, self.digital = False, "NORM", 0
        self.tripped = 0  # questionable bits of a latched protection
        self.ques_events = 0
        if not hasattr(self, "saved"):  # non-volatile: kept through *RST
            self.saved: dict[int, dict] = {}
        self._reset_display_and_trigger()

    def _reset_display_and_trigger(self) -> None:
        self.display, self.display_mode, self.display_text = True, "NORM", ""
        self.continuous = False
        self._abort()

    def _abort(self) -> None:
        self.armed = self.continuous
        self.volts_trig = self.amps_trig = None

    def _dispatch(self, header, arg):
        if header == "*CLS":
            self.ques_events = 0
        return super()._dispatch(header, arg)

    def _state(self) -> tuple[float, float, int]:
        """Output voltage, current and operation bits."""
        wtg = OPER_WTG if self.armed else 0
        if not self.output or self.tripped:
            return 0.0, 0.0, wtg
        amps = self.volts / self.load_ohms
        if amps <= self.amps:
            return self.volts, amps, OPER_CV | wtg
        return self.amps * self.load_ohms, self.amps, OPER_CC | wtg

    def _check_protection(self) -> None:
        before = self.tripped
        if self.output and self.volts > self.ovp:
            self.tripped |= 1
        if self.output and self.ocp and self._state()[2] & OPER_CC:
            self.tripped |= 2
        self.ques_events |= self.tripped & ~before

    def routes(self):
        def setter(attribute, low, high):
            def handler(arg):
                setattr(self, attribute, sim_number(arg, low, high))
                self._check_protection()
            return handler

        def flag(attribute):
            def handler(arg):
                setattr(self, attribute, sim_bool(arg))
                self._check_protection()
            return handler

        def number(value):
            return lambda arg: f"{value():+.5E}"

        def measure(index):
            def handler(arg):
                value = self._state()[index]
                if value:
                    value += random.gauss(0, 0.0005)
                return f"{value:+.5E}"
            return handler

        def clear(arg):
            self.tripped = 0

        def init(arg):
            self.armed = True

        def continuous(arg):
            self.continuous = sim_bool(arg)
            self.armed = self.armed or self.continuous

        def trigger(arg):
            if not self.armed:
                return  # ignored when not initiated (p. 37)
            if self.volts_trig is not None:
                self.volts = self.volts_trig
            if self.amps_trig is not None:
                self.amps = self.amps_trig
            self.volts_trig = self.amps_trig = None
            self.armed = self.continuous
            self._check_protection()

        def abort(arg):
            self._abort()

        def location(arg):
            value = sim_number(arg, 0, 4)
            if value != int(value):
                raise SimError(-224, "Illegal parameter value")
            return int(value)

        def save(arg):
            self.saved[location(arg)] = {name: getattr(self, name) for name in self.SAVED}

        def recall(arg):
            state = self.saved.get(location(arg))
            if state is None:
                raise SimError(-221, "Settings conflict")
            for name, value in state.items():
                setattr(self, name, value)
            self._reset_display_and_trigger()  # also done by *RCL (p. 30)
            self._check_protection()

        def needs_relay(handler):
            def checked(arg):
                if not self.relay_option:
                    raise SimError(-241, "Hardware missing")
                return handler(arg)
            return checked

        def polarity(arg):
            text = arg.strip().upper()
            if text not in ("NORM", "NORMAL", "REV", "REVERSE"):
                raise SimError(-224, "Illegal parameter value")
            self.polarity = text[:3] if text.startswith("REV") else "NORM"

        def digital(arg):
            value = sim_number(arg, 0, 7)
            self.digital = int(value)

        def display_mode(arg):
            text = arg.strip().upper()
            if text not in ("NORM", "NORMAL", "TEXT"):
                raise SimError(-224, "Illegal parameter value")
            self.display_mode = "TEXT" if text == "TEXT" else "NORM"

        def display_text(arg):
            match = re.fullmatch(r"'([^']*)'|\"([^\"]*)\"", arg.strip())
            if not match:
                raise SimError(-151, "Invalid string data")
            self.display_text = match.group(1) if match.group(1) is not None else match.group(2)

        def triggered(attribute, low, high):
            def handler(arg):
                setattr(self, attribute, sim_number(arg, low, high))
            return handler

        def pending(attribute, immediate):
            def handler(arg):
                value = getattr(self, attribute)
                return f"{(immediate() if value is None else value):+.5E}"
            return handler

        def latched(arg):
            bits, self.ques_events = self.ques_events, 0
            return str(bits)

        return [
            (r"(SOUR:)?VOLT(:LEV)?(:IMM)?", setter("volts", 0, self.ratings.max_volts)),
            (r"(SOUR:)?VOLT(:LEV)?(:IMM)?\?", number(lambda: self.volts)),
            (r"(SOUR:)?CURR(:LEV)?(:IMM)?", setter("amps", 0, self.ratings.max_amps)),
            (r"(SOUR:)?CURR(:LEV)?(:IMM)?\?", number(lambda: self.amps)),
            (r"(SOUR:)?VOLT(:LEV)?:TRIG", triggered("volts_trig", 0, self.ratings.max_volts)),
            (r"(SOUR:)?VOLT(:LEV)?:TRIG\?", pending("volts_trig", lambda: self.volts)),
            (r"(SOUR:)?CURR(:LEV)?:TRIG", triggered("amps_trig", 0, self.ratings.max_amps)),
            (r"(SOUR:)?CURR(:LEV)?:TRIG\?", pending("amps_trig", lambda: self.amps)),
            (r"(SOUR:)?VOLT:PROT(:LEV)?", setter("ovp", 0, self.ratings.max_ovp)),
            (r"(SOUR:)?VOLT:PROT(:LEV)?\?", number(lambda: self.ovp)),
            (r"(SOUR:)?CURR:PROT:STAT", flag("ocp")),
            (r"(SOUR:)?CURR:PROT:STAT\?", lambda arg: "1" if self.ocp else "0"),
            (r"OUTP(:STAT)?", flag("output")),
            (r"OUTP(:STAT)?\?", lambda arg: "1" if self.output else "0"),
            (r"OUTP:PROT:CLE", clear),
            (r"OUTP:PROT:DEL", setter("delay", 0, MAX_DELAY)),
            (r"OUTP:PROT:DEL\?", number(lambda: self.delay)),
            (r"OUTP:REL(:STAT)?", needs_relay(flag("relay"))),
            (r"OUTP:REL(:STAT)?\?", needs_relay(lambda arg: "1" if self.relay else "0")),
            (r"OUTP:REL:POL", needs_relay(polarity)),
            (r"OUTP:REL:POL\?", needs_relay(lambda arg: self.polarity)),
            (r"(SOUR:)?DIG:DATA(:VAL)?", digital),
            (r"(SOUR:)?DIG:DATA(:VAL)?\?", lambda arg: str(self.digital)),
            (r"MEAS:VOLT(:DC)?\?", measure(0)),
            (r"MEAS:CURR(:DC)?\?", measure(1)),
            (r"STAT:OPER:COND\?", lambda arg: str(self._state()[2])),
            (r"STAT:QUES:COND\?", lambda arg: str(self.tripped)),
            (r"STAT:QUES(:EVEN)?\?", latched),
            (r"STAT:PRES", lambda arg: None),
            (r"INIT(:IMM)?", init),
            (r"INIT:CONT", continuous),
            (r"INIT:CONT\?", lambda arg: "1" if self.continuous else "0"),
            (r"TRIG(:IMM)?|\*TRG", trigger),
            (r"ABOR", abort),
            (r"\*SAV", save),
            (r"\*RCL", recall),
            (r"DISP(:WIND)?(:STAT)?", flag("display")),
            (r"DISP(:WIND)?(:STAT)?\?", lambda arg: "1" if self.display else "0"),
            (r"DISP(:WIND)?:MODE", display_mode),
            (r"DISP(:WIND)?:MODE\?", lambda arg: self.display_mode),
            (r"DISP(:WIND)?:TEXT(:DATA)?", display_text),
            (r"DISP(:WIND)?:TEXT(:DATA)?\?", lambda arg: f'"{self.display_text}"'),
            (r"\*OPC\?", lambda arg: "+1"),  # as a 6645A on the bench
            (r"\*TST\?", lambda arg: "+0"),
            (r"\*OPT\?", lambda arg: "0"),
        ]
