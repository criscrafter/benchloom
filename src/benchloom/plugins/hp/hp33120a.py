# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""HP / Agilent 33120A 15 MHz function / arbitrary waveform generator, and a simulator.

Commands are from the Agilent 33120A Quick Reference Guide (part no. 33120-90009,
March 2002: commands, error messages, front-panel menus), the 33120A Option 001
Phase-Lock Assembly User's and Service Guide (33120-90022, edition 2, March 2002:
phase commands, *OPT?, the Questionable Data register) and the application note
"Agilent 33120A and 33220A Programming comparison guide" (05/19/03: the 33120A
cannot switch its output off; it skips burst triggers that come too early). The
full User's Guide was not at hand; ranges, reply formats and behaviour below were
read from a 33120A (firmware 7.0-5.0-1.0, SCPI 1993.0, no Option 001) through an
AR488, with a Hantek DSO5102P on its output:

- The output cannot be switched off. When a test ends the driver ends modulation
  and sets 0 V DC (APPL:DC DEF, DEF, 0) instead, unless leave_output_on is set.
- Limits depend on the waveform, the load setting and each other. With the 50 Ω
  load setting: 100 µHz to 15 MHz for sine, square and noise, to 100 kHz for
  triangle and ramp, to 5 MHz for arb; 50 mVpp to 10 Vpp; offset up to ±5 V on DC
  and so that |offset| + Vpp/2 stays within 5 V otherwise; duty cycle 20-80 %
  (square). High Z doubles the voltages. The driver asks the generator (? MIN, ? MAX)
  instead of keeping a table, and get_limits does the same.
- A value outside the range of every waveform (e.g. 20 MHz) is refused with -222
  "Data out of range" and nothing changes. A value the present waveform or the
  other settings do not allow is set as near as allowed, with -221 "Settings
  conflict; frequency (offset, amplitude) has been adjusted": 1 MHz on a triangle
  becomes 100 kHz, and so does a 1 MHz sine changed to triangle. The driver reports
  both as errors, with the range, or the value the setting was adjusted to.
- dBm (VOLT 4 DBM) is power into 50 Ω: 1.002 Vpp with the 50 Ω and the high-Z
  setting alike.
- The generator beeps on every error; a garbled long command can log 20 errors
  (-103 "Invalid separator") and beep for many seconds.
- Changing the load setting only changes the numbers the generator shows and
  reports (1 Vpp at 50 Ω is reported as 2 Vpp at high Z); the output stays the same.
  The amplitude is reported in the VOLT:UNIT unit; the driver sets it to Vpp at
  the start. "VOLT 0.5 VRMS" and "VOLT 2 DBM" set the amplitude without changing
  VOLT:UNIT.
- Only one of AM, FM, burst, FSK and sweep can be on. Switching one on while another
  is on switches that off with -221 "previous modulation has been disabled", so the
  driver switches the other off first. APPL also ends a modulation.
- Arb downloads (DATA VOLATILE) take values from -1 to +1; 8 to 16000 points (front
  panel menu; 7 points were accepted from remote too). A wrong value refuses the
  whole download (-222) and empties volatile memory. Names: up to 8 characters,
  a letter first, then letters, digits or "_" (error 783 if too long, -128 if it
  starts with a digit). Four slots in non-volatile memory. An AR488 keeps only about
  128 bytes of a line, so the download goes out in pieces (write_long): 2000 points
  (15 kB) took 8.9 s, so 16000 take about 70 s.
- An arb's amplitude is the peak-to-peak of the points as played: VOLT 1 on a
  waveform whose points span -0.5 to +1 gives 0.75 Vpp and VOLT? says 0.75. The
  generator works that out from the points (DATA:ATTR:PTP? gives half their span),
  and selecting another arb keeps the output gain, so VOLT? changes with it.
  For a ramp over the whole record (first point the lowest, last the highest:
  -1 to +1 in 64, 100 or 101 points) it reckoned 0.000244 instead of 1, and 16 for
  -0.9 to +0.9, while the output was right; it then refused amplitudes above
  0.0049 Vpp. The same ramp started mid-way, a ramp with a 10-point fall, a
  square from +1 to -1 and the built-in ramps were reckoned right. load_arb
  checks the reckoned value and says so.
- *TST? takes 5.1 s and answers +0 when it passes.
"""

from __future__ import annotations

import math
import re

from benchloom import CommandError, Param, ScpiDevice, command
from benchloom.scpi import ScpiSimulator, SimError, sim_bool, sim_number

WAVEFORMS = {"sine": "SIN", "square": "SQU", "triangle": "TRI", "ramp": "RAMP",
             "noise": "NOIS", "dc": "DC", "arb": "USER"}
WAVEFORM_NAMES = {code: name for name, code in WAVEFORMS.items()}
MOD_SHAPES = {"sine": "SIN", "square": "SQU", "triangle": "TRI", "ramp": "RAMP",
              "noise": "NOIS", "arb": "USER"}
UNITS = {"vpp": "VPP", "vrms": "VRMS", "dbm": "DBM"}
MODULATIONS = {"am": "AM", "fm": "FM", "burst": "BM", "fsk": "FSK", "sweep": "SWE"}
TRIGGER_SOURCES = {"immediate": "IMM", "external": "EXT", "bus": "BUS"}

MAX_HZ = 15e6
MIN_HZ = 1e-4
MAX_VOLTS = 20.0  # 10 Vpp into 50 Ω is 20 Vpp at high Z
MIN_POINTS, MAX_POINTS = 8, 16000
ARB_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,7}")
BUILT_IN_ARBS = ("SINC", "NEG_RAMP", "EXP_RISE", "EXP_FALL", "CARDIAC")
INFINITE = 9.9e37  # SCPI's infinity
# what a -221 "Settings conflict; <name> has been adjusted" names, and how to read it
ADJUSTED = (("frequency", "FREQ?", "Hz"), ("amplitude", "VOLT?", "Vpp"),
            ("offset", "VOLT:OFFS?", "V"))

HERTZ = Param(unit="Hz", min=MIN_HZ, max=MAX_HZ)
WAVEFORM = Param(choices=tuple(WAVEFORMS))
MOD_SHAPE = Param(choices=tuple(MOD_SHAPES), doc="the modulating waveform")
STATE = Param(min=0, max=3)


def _parse_list(reply: str) -> list[str]:
    """'"SINC","NEG_RAMP"' -> ['SINC', 'NEG_RAMP']; '""' -> []."""
    return [item for item in re.findall(r'"([^"]*)"', reply) if item]


class HP33120A(ScpiDevice):
    def connect(self) -> None:
        self.base_timeout = self.transport.timeout
        self.transport.write("*CLS")  # errors left from before would fail the first setting
        identity = self.transport.query("*IDN?")
        if "33120A" not in identity:
            raise CommandError(f"this is not a 33120A: *IDN? answered {identity!r}")
        self.phase_lock = self.transport.query("*OPT?").strip().startswith("1")
        self.transport.write("VOLT:UNIT VPP")  # get_amplitude then reads Vpp

    def close(self) -> None:
        if self.leave_output_on():
            return
        # the 33120A has no output switch: end modulation and set 0 V instead
        self._modulation_off()
        self.transport.write("APPL:DC DEF, DEF, 0")
        self.check_errors()

    # --- errors -----------------------------------------------------------------------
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

    def check_errors(self, limits: str = "") -> None:
        """Read the whole error queue; fail with every error found.

        ``limits`` is the header of the setting just sent (e.g. "FREQ"): with an out
        of range error, its range for the present waveform is added."""
        if not self.settings.get("check_errors", True):
            return
        found = self._errors()
        if not found:
            return
        text = "; ".join(found)
        adjusted = [name for name, header, unit in ADJUSTED
                    if f"{name} has been adjusted" in text]
        if adjusted:
            text += " (now " + ", ".join(
                f"{name} {self.ask_number(header):g} {unit}" for name, header, unit in ADJUSTED
                if name in adjusted) + ")"
        if limits and any(e.startswith("-222") for e in found):
            low = self.ask_number(f"{limits}? MIN")
            high = self.ask_number(f"{limits}? MAX")
            text += (f" (allowed now: {low:g} to {high:g}; the range depends on the "
                     "waveform, the load setting and the other settings)")
        raise CommandError(f"the generator reported: {text}")

    def _set(self, *commands: str, limits: str = "") -> None:
        for text in commands:
            self.transport.write(text)
        self.check_errors(limits)

    # --- waveform ---------------------------------------------------------------------
    @command("Output a waveform with frequency, amplitude (Vpp) and offset in one go "
             "(APPLy). Ends any modulation. Noise ignores the frequency; for DC use "
             "set_dc",
             params={"waveform": Param(choices=tuple(w for w in WAVEFORMS if w != "dc")),
                     "hertz": HERTZ,
                     "vpp": Param(unit="Vpp", min=0, max=MAX_VOLTS),
                     "offset": Param(unit="V", min=-MAX_VOLTS / 2, max=MAX_VOLTS / 2)})
    def apply(self, waveform: str, hertz: float, vpp: float, offset: float = 0.0) -> None:
        self._modulation_off()  # APPL would end it with a -221 error
        frequency = "DEF" if waveform == "noise" else f"{hertz:.11g}"
        self._set(f"APPL:{WAVEFORMS[waveform]} {frequency}, {vpp:.6g} VPP, {offset:.6g} V")

    @command("Output a DC voltage (APPLy:DC). Ends any modulation",
             params={"volts": Param(unit="V", min=-MAX_VOLTS / 2, max=MAX_VOLTS / 2)})
    def set_dc(self, volts: float) -> None:
        self._modulation_off()
        self._set(f"APPL:DC DEF, DEF, {volts:.6g} V", limits="VOLT:OFFS")

    @command("Select the waveform; frequency, amplitude and offset stay, unless the new "
             "waveform does not allow them (then the generator adjusts them and this "
             "reports it)", params={"waveform": WAVEFORM})
    def set_waveform(self, waveform: str) -> None:
        self._set(f"FUNC:SHAP {WAVEFORMS[waveform]}")

    @command("Read the waveform: sine, square, triangle, ramp, noise, dc or arb")
    def get_waveform(self) -> str:
        reply = self.ask("FUNC:SHAP?").strip()
        if reply not in WAVEFORM_NAMES:
            raise CommandError(f"FUNC:SHAP? returned {reply!r}")
        return WAVEFORM_NAMES[reply]

    @command("Set the frequency (up to 15 MHz for sine and square, 100 kHz for "
             "triangle and ramp, 5 MHz for arb)", params={"hertz": HERTZ})
    def set_frequency(self, hertz: float) -> None:
        self._set(f"FREQ {hertz:.11g}", limits="FREQ")

    @command("Read the frequency", unit="Hz")
    def get_frequency(self) -> float:
        return self.ask_number("FREQ?")

    @command("Set the amplitude in Vpp, Vrms or dBm (into the load set with set_load; "
             "dBm is power into 50 Ω)",
             params={"value": Param(min=-100, max=MAX_VOLTS),
                     "unit": Param(choices=tuple(UNITS))})
    def set_amplitude(self, value: float, unit: str = "vpp") -> None:
        if unit != "dbm" and value <= 0:
            raise CommandError(f"the amplitude must be above 0 {unit}")
        self._set(f"VOLT {value:.6g} {UNITS[unit]}", limits="VOLT")

    @command("Read the amplitude", unit="Vpp")
    def get_amplitude(self) -> float:
        return self.ask_number("VOLT?")

    @command("Set the DC offset", params={"volts": Param(unit="V", min=-MAX_VOLTS / 2,
                                                          max=MAX_VOLTS / 2)})
    def set_offset(self, volts: float) -> None:
        self._set(f"VOLT:OFFS {volts:.6g}", limits="VOLT:OFFS")

    @command("Read the DC offset", unit="V")
    def get_offset(self) -> float:
        return self.ask_number("VOLT:OFFS?")

    @command("Set the duty cycle of the square wave (20 to 80 %)",
             params={"percent": Param(unit="%", min=0, max=100)})
    def set_duty_cycle(self, percent: float) -> None:
        self._set(f"PULS:DCYC {percent:.6g}", limits="PULS:DCYC")

    @command("Read the duty cycle of the square wave", unit="%")
    def get_duty_cycle(self) -> float:
        return self.ask_number("PULS:DCYC?")

    @command("Tell the generator what load it drives: 50 Ω or high Z. Only changes "
             "the voltages it sets and reports (high Z: twice those for 50 Ω), not "
             "what comes out", params={"load": Param(choices=("50", "high_z"))})
    def set_load(self, load: str) -> None:
        self._set(f"OUTP:LOAD {'50' if load == '50' else 'INF'}")

    @command("Read the load setting: 50 or high_z")
    def get_load(self) -> str:
        return "high_z" if self.ask_number("OUTP:LOAD?") > 1e30 else "50"

    @command("Switch the front-panel Sync output on or off")
    def set_sync(self, on: bool) -> None:
        self._set(f"OUTP:SYNC {'ON' if on else 'OFF'}")

    @command("Read waveform, frequency (Hz), amplitude (Vpp) and offset (V) at once "
             "(APPLy?)")
    def get_setup(self) -> dict:
        reply = self.ask("APPL?").strip().strip('"')
        match = re.fullmatch(r"(\w+)\s+([^,]+),([^,]+),([^,]+)", reply)
        if match is None or match.group(1) not in WAVEFORM_NAMES:
            raise CommandError(f"APPL? returned {reply!r}")
        return {"waveform": WAVEFORM_NAMES[match.group(1)],
                "frequency": float(match.group(2)), "amplitude": float(match.group(3)),
                "offset": float(match.group(4))}

    @command("Read the ranges allowed now for frequency (Hz), amplitude (Vpp) and "
             "offset (V); they depend on the waveform, the load setting and each other")
    def get_limits(self) -> dict:
        limits = {}
        for name, header in (("frequency", "FREQ"), ("amplitude", "VOLT"),
                             ("offset", "VOLT:OFFS")):
            limits[f"{name}_min"] = self.ask_number(f"{header}? MIN")
            limits[f"{name}_max"] = self.ask_number(f"{header}? MAX")
        return limits

    # --- modulation and sweep ---------------------------------------------------------
    def _active_modulations(self) -> list[str]:
        return [code for code in MODULATIONS.values()
                if self.ask(f"{code}:STAT?").strip() == "1"]

    def _modulation_off(self, keep: str = "") -> None:
        for code in self._active_modulations():
            if code != keep:
                self.transport.write(f"{code}:STAT OFF")

    def _modulate(self, code: str, *settings: str) -> None:
        self._modulation_off(keep=code)  # else the generator does it, with -221
        for text in settings:
            self._set(text, limits=text.split(" ", 1)[0])
        self._set(f"{code}:STAT ON")

    @command("Amplitude-modulate the output with an internal signal (the rear "
             "AM input is added to it; with external=true only that input is used, "
             "5 Vpeak = 100 %)",
             params={"depth": Param(unit="%", min=0, max=120),
                     "hertz": Param(unit="Hz", min=0.01, max=20e3), "shape": MOD_SHAPE})
    def set_am(self, depth: float, hertz: float = 100.0, shape: str = "sine",
               external: bool = False) -> None:
        self._modulate("AM", f"AM:INT:FUNC {MOD_SHAPES[shape]}", f"AM:INT:FREQ {hertz:.6g}",
                       f"AM:DEPT {depth:.6g}", f"AM:SOUR {'EXT' if external else 'BOTH'}")

    @command("Frequency-modulate the output with an internal signal",
             params={"deviation": Param(unit="Hz", min=0.01, max=7.51e6, doc="peak deviation"),
                     "hertz": Param(unit="Hz", min=0.01, max=10e3), "shape": MOD_SHAPE})
    def set_fm(self, deviation: float, hertz: float = 10.0, shape: str = "sine") -> None:
        self._modulate("FM", f"FM:INT:FUNC {MOD_SHAPES[shape]}", f"FM:INT:FREQ {hertz:.6g}",
                       f"FM:DEV {deviation:.6g}")

    @command("Send bursts of cycles: at a rate (internal), on each trigger (external "
             "source with set_trigger_source external or bus), or gated by the rear "
             "Ext Trig input (source gated). cycles 0 = infinite",
             params={"cycles": Param(min=0, max=50000),
                     "rate": Param(unit="Hz", min=0.01, max=50e3),
                     "phase": Param(unit="°", min=-360, max=360),
                     "source": Param(choices=("internal", "gated"))})
    def set_burst(self, cycles: int, rate: float = 100.0, phase: float = 0.0,
                  source: str = "internal") -> None:
        count = "INF" if cycles == 0 else str(cycles)
        self._modulate("BM", f"BM:NCYC {count}", f"BM:INT:RATE {rate:.6g}",
                       f"BM:PHAS {phase:.6g}",
                       f"BM:SOUR {'INT' if source == 'internal' else 'EXT'}")

    @command("Shift between the frequency and a hop frequency, at a rate (internal) or "
             "by the rear Ext Trig input (external)",
             params={"hop_hertz": HERTZ, "rate": Param(unit="Hz", min=0.01, max=50e3),
                     "source": Param(choices=("internal", "external"))})
    def set_fsk(self, hop_hertz: float, rate: float = 10.0, source: str = "internal") -> None:
        self._modulate("FSK", f"FSK:FREQ {hop_hertz:.11g}", f"FSK:INT:RATE {rate:.6g}",
                       f"FSK:SOUR {'INT' if source == 'internal' else 'EXT'}")

    @command("Sweep the frequency from start to stop, again and again (or once per "
             "trigger with set_trigger_source external or bus)",
             params={"start": Param(unit="Hz", min=0.01, max=MAX_HZ),
                     "stop": Param(unit="Hz", min=0.01, max=MAX_HZ),
                     "seconds": Param(unit="s", min=1e-3, max=500),
                     "spacing": Param(choices=("linear", "log"))})
    def set_sweep(self, start: float, stop: float, seconds: float = 1.0,
                  spacing: str = "linear") -> None:
        self._modulate("SWE", f"FREQ:STAR {start:.11g}", f"FREQ:STOP {stop:.11g}",
                       f"SWE:TIME {seconds:.6g}",
                       f"SWE:SPAC {'LIN' if spacing == 'linear' else 'LOG'}")

    @command("Switch off modulation, burst, FSK or sweep")
    def stop_modulation(self) -> None:
        self._modulation_off()
        self.check_errors()

    @command("Read which modulation is on: none, am, fm, burst, fsk or sweep")
    def get_modulation(self) -> str:
        active = self._active_modulations()
        names = {code: name for name, code in MODULATIONS.items()}
        return names[active[0]] if active else "none"

    @command("Select what starts a burst or sweep: immediate (internal), external (rear "
             "Ext Trig) or bus (the trigger command)",
             params={"source": Param(choices=tuple(TRIGGER_SOURCES))})
    def set_trigger_source(self, source: str) -> None:
        self._set(f"TRIG:SOUR {TRIGGER_SOURCES[source]}")

    @command("Trigger a burst or sweep (*TRG; needs trigger source bus)")
    def trigger(self) -> None:
        self._set("*TRG")

    # --- arbitrary waveforms ----------------------------------------------------------
    @command("Download an arb waveform: 8 to 16000 points from -1 to +1, one period. "
             "With a name it is also stored in non-volatile memory (4 places; up to 8 "
             "letters, digits or _, starting with a letter). Then select it with "
             "select_arb. Through an AR488 16000 points take about 70 s",
             params={"points": Param(min=-1, max=1)})
    def load_arb(self, points: list[float], name: str = "") -> None:
        if not MIN_POINTS <= len(points) <= MAX_POINTS:
            raise CommandError(f"an arb waveform has {MIN_POINTS} to {MAX_POINTS} points, "
                               f"not {len(points)}")
        name = self._arb_name(name) if name else ""
        text = "DATA VOLATILE, " + ",".join(f"{p:.4f}".rstrip("0").rstrip(".") or "0"
                                            for p in points)
        write_long = getattr(self.transport, "write_long", self.transport.write)
        # the AR488 passes on about 1.7 characters per ms
        self.transport.set_timeout(max(self.base_timeout, len(text) / 1000 + 10))
        try:
            write_long(text)
            self.ask("*OPC?")  # waits until the generator has taken it
        finally:
            self.transport.set_timeout(self.base_timeout)
        self.check_errors()
        # The amplitude of an arb is set and read as its peak-to-peak, which the
        # generator works out from the points; for a ramp over the whole record it
        # got that wrong (see the module notes), and then refuses sensible amplitudes.
        expected = (max(points) - min(points)) / 2
        reckoned = self.ask_number("DATA:ATTR:PTP? VOLATILE")
        if expected > 0 and not 0.9 < reckoned / expected < 1.1:
            raise CommandError(
                f"the generator took the waveform, but reckons its peak-to-peak as "
                f"{reckoned:g} instead of {expected:g}, so amplitudes would be wrong. It "
                "does this with a ramp from the lowest point at the start to the highest "
                "at the end: start the points elsewhere in the cycle")
        if name:
            self._set(f"DATA:COPY {name}")

    def _arb_name(self, name: str) -> str:
        upper = name.strip().upper()
        if upper == "VOLATILE":
            return upper
        if not ARB_NAME.fullmatch(upper):
            raise CommandError(f"{name!r} is not an arb name: up to 8 letters, digits "
                               "or _, starting with a letter")
        return upper

    @command("Output an arb waveform: a built-in one (sinc, neg_ramp, exp_rise, "
             "exp_fall, cardiac), one stored with load_arb, or volatile (the last one "
             "downloaded)")
    def select_arb(self, name: str) -> None:
        self._set(f"FUNC:USER {self._arb_name(name)}", "FUNC:SHAP USER")

    @command("List the arb waveforms that can be selected")
    def list_arbs(self) -> list:
        return _parse_list(self.ask("DATA:CAT?"))

    @command("Delete a stored arb waveform from non-volatile memory (not the one "
             "being output, nor a built-in one)")
    def delete_arb(self, name: str) -> None:
        upper = self._arb_name(name)
        if upper in BUILT_IN_ARBS:
            raise CommandError(f"{upper} is built in and cannot be deleted")
        self._set(f"DATA:DEL {upper}")

    @command("How many of the 4 places for arb waveforms in non-volatile memory are free")
    def get_arb_free(self) -> int:
        return int(self.ask_number("DATA:NVOL:FREE?"))

    # --- system -----------------------------------------------------------------------
    @command("Show a text on the display (DISPlay:TEXT)")
    def show_text(self, text: str) -> None:
        self._set(f"DISP:TEXT '{text.replace(chr(39), chr(39) * 2)}'")

    @command("Remove the text and show the normal display again")
    def clear_text(self) -> None:
        self._set("DISP:TEXT:CLE")

    @command("Switch the display on or off")
    def set_display(self, on: bool) -> None:
        self._set(f"DISP {'ON' if on else 'OFF'}")

    @command("Beep once")
    def beep(self) -> None:
        self._set("SYST:BEEP")

    @command("Store the settings in memory 1, 2 or 3 (0 is the power-down state)",
             params={"number": Param(min=1, max=3)})
    def save_state(self, number: int) -> None:
        self._set(f"*SAV {number}")

    @command("Recall the settings from memory 0 to 3 (0: as at the last power-down)",
             params={"number": STATE})
    def recall_state(self, number: int) -> None:
        self._set(f"*RCL {number}")

    @command("Run the self-test (*TST?, about 5 s); true if it passed")
    def self_test(self) -> bool:
        self.transport.set_timeout(max(self.base_timeout, 30.0))
        try:
            reply = self.ask("*TST?")
        finally:
            self.transport.set_timeout(self.base_timeout)
        return int(float(reply)) == 0

    @command("Read the SCPI version (SYSTem:VERSion?)")
    def get_version(self) -> str:
        return self.ask("SYST:VERS?").strip()

    # --- Option 001 phase lock --------------------------------------------------------
    def _need_phase_lock(self) -> None:
        if not self.phase_lock:
            raise CommandError("this needs Option 001 (phase lock); *OPT? says it is "
                               "not fitted")

    @command("Option 001: shift the phase of the output (-360 to +360°). Not with arb, "
             "modulation, or burst with a finite count",
             params={"degrees": Param(unit="°", min=-360, max=360)})
    def set_phase(self, degrees: float) -> None:
        self._need_phase_lock()
        self._set(f"PHAS:ADJ {degrees:.6g} DEG")

    @command("Option 001: read the phase shift", unit="°")
    def get_phase(self) -> float:
        self._need_phase_lock()
        return math.degrees(self.ask_number("PHAS:ADJ?"))

    @command("Option 001: make the present phase the zero-phase reference")
    def set_phase_reference(self) -> None:
        self._need_phase_lock()
        self._set("PHAS:REF")

    @command("Option 001: true while the generator is locked to its reference")
    def is_phase_locked(self) -> bool:
        self._need_phase_lock()
        return int(self.ask_number("STAT:QUES:COND?")) & 64 == 0

    @command("Option 001: let the rear Ext Trig terminal send a trigger pulse with "
             "each burst trigger, to start other generators")
    def set_trigger_output(self, on: bool) -> None:
        self._need_phase_lock()
        self._set(f"OUTP:TRIG:STAT {'ON' if on else 'OFF'}")

    @command("Option 001: send one trigger pulse from the rear Ext Trig terminal now")
    def send_trigger_pulse(self) -> None:
        self._need_phase_lock()
        self._set("OUTP:TRIG:IMM")


# --- simulator ------------------------------------------------------------------------
class HP33120ASim(ScpiSimulator):
    """A 33120A with the limits and the -221/-222 behaviour of the one on the bench.

    ``sim://?option=1`` gives it Option 001 (phase lock)."""

    identity = "HEWLETT-PACKARD,33120A,0,7.0-5.0-1.0"
    MAX_FREQ = {"SIN": 15e6, "SQU": 15e6, "TRI": 100e3, "RAMP": 100e3, "NOIS": 15e6,
                "DC": 15e6, "USER": 5e6}

    def __init__(self, option: str = "0", **options):
        self.option = option == "1"
        self.stored: dict[str, list[float]] = {}
        super().__init__(**options)

    def reset(self) -> None:
        self.shape, self.freq, self.vpp, self.offset = "SIN", 1e3, 0.1, 0.0
        self.unit, self.load, self.sync, self.duty = "VPP", 50.0, True, 50.0
        self.mod = {code: False for code in MODULATIONS.values()}
        self.values: dict[str, float | str] = {
            "AM:DEPT": 100.0, "AM:INT:FREQ": 100.0, "FM:DEV": 100.0, "FM:INT:FREQ": 10.0,
            "BM:NCYC": 1.0, "BM:PHAS": 0.0, "BM:INT:RATE": 100.0, "FSK:FREQ": 100.0,
            "FSK:INT:RATE": 10.0, "FREQ:STAR": 100.0, "FREQ:STOP": 1e3, "SWE:TIME": 1.0,
            "AM:INT:FUNC": "SIN", "FM:INT:FUNC": "SIN", "AM:SOUR": "BOTH",
            "BM:SOUR": "INT", "FSK:SOUR": "INT", "SWE:SPAC": "LIN", "TRIG:SOUR": "IMM"}
        self.volatile: list[float] = []
        self.arb, self.text, self.display, self.phase = "SINC", "", True, 0.0
        self.triggers = 0

    # limits as read from the generator (see the module notes), for the 50 Ω setting
    def _scale(self) -> float:
        return 2.0 if self.load > 1e30 else 1.0

    def _limits(self, header: str) -> tuple[float, float]:
        k = self._scale()
        if header == "FREQ":
            return MIN_HZ, self.MAX_FREQ[self.shape]
        if header == "VOLT":
            peak = 0.6084505 if self.shape == "USER" else 1.0  # an arb's crest factor
            return 0.05 * k * peak, 10.0 * k * peak
        if header == "VOLT:OFFS":
            room = 5.0 * k if self.shape == "DC" else max(0.0, 5.0 * k - self.vpp / 2)
            return -room, room
        if header == "PULS:DCYC":
            return 20.0, 80.0
        ranges = {"AM:DEPT": (0, 120), "AM:INT:FREQ": (0.01, 20e3), "FM:DEV": (0.01, 7.51e6),
                  "FM:INT:FREQ": (0.01, 10e3), "BM:NCYC": (1, 50000), "BM:PHAS": (-360, 360),
                  "BM:INT:RATE": (0.01, 50e3), "FSK:FREQ": (0.01, 15e6),
                  "FSK:INT:RATE": (0.01, 50e3), "FREQ:STAR": (0.01, 15e6),
                  "FREQ:STOP": (0.01, 15e6), "SWE:TIME": (1e-3, 500)}
        return ranges[header]

    def _value(self, header: str, arg: str) -> float:
        low, high = self._limits(header)
        word = arg.strip().upper().split(" ")[0]
        if word in ("MIN", "MINIMUM"):
            return low
        if word in ("MAX", "MAXIMUM"):
            return high
        return sim_number(word, low, high)

    def _adjust(self, what: str) -> None:
        self.errors.append(f'-221,"Settings conflict; {what} has been adjusted"')

    def _fit(self) -> None:
        """Adjust what the present waveform does not allow, as the generator does."""
        if self.freq > self.MAX_FREQ[self.shape]:  # set too high, or a new waveform
            self.freq = self.MAX_FREQ[self.shape]
            self._adjust("frequency")
        low, high = self._limits("VOLT:OFFS")
        if not low <= self.offset <= high:
            self.offset = max(low, min(high, self.offset))
            self._adjust("offset")

    def _set_shape(self, code: str) -> None:
        if code not in WAVEFORM_NAMES:
            raise SimError(-224, "Illegal parameter value")
        self.shape = code
        self._fit()

    def _set_volts(self, arg: str) -> None:
        parts = arg.split()
        unit = parts[1].upper() if len(parts) > 1 else self.unit
        if parts and parts[0].upper() in ("MIN", "MAX"):
            self.vpp = self._value("VOLT", parts[0])
        else:
            value = float(parts[0])
            if unit == "VRMS":
                value *= 2 * math.sqrt(2)
            elif unit == "DBM":
                value = math.sqrt(10 ** (value / 10) * 1e-3 * 50) * 2 * math.sqrt(2)
            low, high = self._limits("VOLT")
            if not low <= value <= high:
                raise SimError(-222, "Data out of range")
            room = 5.0 * self._scale() - abs(self.offset)
            if value / 2 > room:
                value = 2 * room
                self._adjust("amplitude")
            self.vpp = value

    def _set_offset(self, arg: str) -> None:
        word = arg.split()[0]
        value = self._value("VOLT:OFFS", word) if word.upper() in ("MIN", "MAX") else float(word)
        if abs(value) > 5.0 * self._scale():
            raise SimError(-222, "Data out of range")
        self.offset = value
        low, high = self._limits("VOLT:OFFS")
        if not low <= value <= high:
            self.offset = max(low, min(high, value))
            self._adjust("offset")

    def _apply(self, shape: str, arg: str) -> None:
        self._modulation_end()
        parts = [p.strip() for p in arg.split(",")] if arg else []
        self.shape = shape
        if parts and parts[0].upper() != "DEF":
            self.freq = self._value("FREQ", parts[0].split()[0])
        if len(parts) > 1 and parts[1].upper() != "DEF":
            self._set_volts(parts[1])
        if len(parts) > 2:
            self._set_offset(parts[2])

    def _modulation_end(self) -> None:
        if any(self.mod.values()):
            self.mod = {code: False for code in self.mod}
            self.errors.append('-221,"Settings conflict; previous modulation has been '
                               'disabled"')

    def _set_mod(self, code: str, arg: str) -> None:
        on = sim_bool(arg)
        if on and any(state for other, state in self.mod.items() if other != code):
            self._modulation_end()
        self.mod[code] = on

    def _data(self, arg: str) -> None:
        name, _, rest = arg.partition(",")
        if name.strip().upper() != "VOLATILE":
            raise SimError(-224, "Illegal parameter value")
        try:
            points = [float(p) for p in rest.split(",")]
        except ValueError:
            self.volatile = []
            raise SimError(-103, "Invalid separator") from None
        if any(abs(p) > 1 for p in points):
            self.volatile = []
            raise SimError(-222, "Data out of range")
        self.volatile = points

    def _copy(self, arg: str) -> None:
        name = arg.split(",")[0].strip().upper()
        if name[:1].isdigit():
            raise SimError(-128, "Numeric data not allowed")
        if len(name) > 8:
            raise SimError(783, "Arb waveform name too long")
        if not self.volatile:
            raise SimError(780, "VOLATILE arb waveform has not been loaded")
        if name not in self.stored and len(self.stored) >= 4:
            raise SimError(781, "Not enough memory to store new arb waveform")
        self.stored[name] = list(self.volatile)

    def _user(self, arg: str) -> None:
        name = arg.strip().upper()
        known = set(BUILT_IN_ARBS) | set(self.stored) | ({"VOLATILE"} if self.volatile else set())
        if name not in known:
            raise SimError(785, "Specified arb waveform does not exist")
        self.arb = name

    def _delete(self, arg: str) -> None:
        name = arg.strip().upper()
        if name == self.arb and self.shape == "USER":
            raise SimError(787, "Cannot delete the currently selected active arb waveform")
        if name not in self.stored:
            raise SimError(785, "Specified arb waveform does not exist")
        del self.stored[name]

    def _ptp(self, arg: str) -> str:
        name = arg.strip().upper() or self.arb
        points = self.volatile if name == "VOLATILE" else self.stored.get(name)
        if not points:
            return "+1.00000E+00" if name in BUILT_IN_ARBS else "+0.00000E+00"
        rising = all(b > a for a, b in zip(points, points[1:]))
        if rising:  # the generator's fault with a ramp over the whole record
            return "+2.44260E-04"
        return f"{(max(points) - min(points)) / 2:+.5E}"

    def _need_option(self, handler):
        def run(arg):
            if not self.option:
                raise SimError(-113, "Undefined header")
            return handler(arg)
        return run

    def routes(self):
        def number_query(header, get):
            def handler(arg):
                word = arg.strip().upper()
                if word in ("MIN", "MAX"):
                    return f"{self._value(header, word):+.5E}"
                return f"{get():+.5E}"
            return handler

        def stored(header):
            def handler(arg):
                self.values[header] = self._value(header, arg) if not (
                    header == "BM:NCYC" and arg.strip().upper() == "INF") else math.inf
            return handler

        def choice(header, allowed):
            def handler(arg):
                word = arg.strip().upper()
                if word not in allowed:
                    raise SimError(-224, "Illegal parameter value")
                self.values[header] = word
            return handler

        def setter(name, parse):
            def handler(arg):
                setattr(self, name, parse(arg))
            return handler

        def frequency(arg):
            word = arg.strip().upper()
            if word in ("MIN", "MAX"):
                self.freq = self._value("FREQ", word)
            else:  # above the waveform's limit, but within 15 MHz: adjusted, not refused
                self.freq = sim_number(word, MIN_HZ, MAX_HZ)
                self._fit()

        def load(arg):
            word = arg.strip().upper()
            if word in ("50", "MIN"):
                self.load = 50.0
            elif word in ("INF", "MAX"):
                self.load = INFINITE
            else:
                raise SimError(-224, "Illegal parameter value")

        def duty(arg):
            self.duty = self._value("PULS:DCYC", arg)

        def unit(arg):
            word = arg.strip().upper()
            if word not in ("VPP", "VRMS", "DBM", "DEF"):
                raise SimError(-224, "Illegal parameter value")
            self.unit = "VPP" if word == "DEF" else word

        def applied(arg):
            return (f'"{self.shape} {self.freq:.12E},{self.vpp:+.6E},'
                    f'{self.offset:+.6E}"')

        def trigger(arg):
            self.triggers += 1

        def phase(arg):
            parts = arg.split()
            value = float(parts[0])
            if len(parts) > 1 and parts[1].upper() == "DEG":
                value = math.radians(value)
            if abs(value) > 2 * math.pi + 1e-9:
                raise SimError(-222, "Data out of range")
            self.phase = value

        routes = [
            (r"(SOUR:)?FUNC(:SHAP)?", lambda arg: self._set_shape(arg.strip().upper())),
            (r"(SOUR:)?FUNC(:SHAP)?\?", lambda arg: self.shape),
            (r"(SOUR:)?FREQ", frequency),
            (r"(SOUR:)?FREQ\?", number_query("FREQ", lambda: self.freq)),
            (r"(SOUR:)?VOLT", self._set_volts),
            (r"(SOUR:)?VOLT\?", number_query("VOLT", lambda: self.vpp)),
            (r"(SOUR:)?VOLT:OFFS", self._set_offset),
            (r"(SOUR:)?VOLT:OFFS\?", number_query("VOLT:OFFS", lambda: self.offset)),
            (r"(SOUR:)?VOLT:UNIT", unit),
            (r"(SOUR:)?VOLT:UNIT\?", lambda arg: self.unit),
            (r"(SOUR:)?PULS:DCYC", duty),
            (r"(SOUR:)?PULS:DCYC\?", number_query("PULS:DCYC", lambda: self.duty)),
            (r"OUTP:LOAD", load),
            (r"OUTP:LOAD\?", lambda arg: f"{self.load:+.5E}"),
            (r"OUTP:SYNC", setter("sync", sim_bool)),
            (r"OUTP:SYNC\?", lambda arg: "1" if self.sync else "0"),
            (r"APPL\?", applied),
            (r"TRIG:SOUR", choice("TRIG:SOUR", ("IMM", "EXT", "BUS"))),
            (r"TRIG:SOUR\?", lambda arg: self.values["TRIG:SOUR"]),
            (r"\*TRG", trigger),
            (r"\*OPC\?", lambda arg: "1"),
            (r"\*OPT\?", lambda arg: "1:PLL" if self.option else "0"),
            (r"\*TST\?", lambda arg: "+0"),
            (r"\*SAV", lambda arg: (sim_number(arg, 0, 3), None)[1]),
            (r"\*RCL", lambda arg: (sim_number(arg, 0, 3), None)[1]),
            (r"SYST:VERS\?", lambda arg: "1993.0"),
            (r"SYST:BEEP", lambda arg: None),
            (r"DISP", setter("display", sim_bool)),
            (r"DISP\?", lambda arg: "1" if self.display else "0"),
            (r"DISP:TEXT", setter("text", lambda arg: arg.strip().strip("'\"").replace("''", "'"))),
            (r"DISP:TEXT\?", lambda arg: f'"{self.text}"'),
            (r"DISP:TEXT:CLE", setter("text", lambda arg: "")),
            (r"DATA", self._data),
            (r"DATA:COPY", self._copy),
            (r"DATA:DEL", self._delete),
            (r"DATA:CAT\?", lambda arg: ",".join(
                f'"{n}"' for n in (["VOLATILE"] if self.volatile else []) + list(BUILT_IN_ARBS)
                + list(self.stored))),
            (r"DATA:NVOL:CAT\?", lambda arg: ",".join(f'"{n}"' for n in self.stored) or '""'),
            (r"DATA:NVOL:FREE\?", lambda arg: f"{4 - len(self.stored):+d}"),
            (r"DATA:ATTR:POIN\?", lambda arg: f"{len(self.stored.get(arg.strip().upper(), self.volatile)):+.5E}"),
            (r"DATA:ATTR:PTP\?", self._ptp),
            (r"(SOUR:)?FUNC:USER", self._user),
            (r"(SOUR:)?FUNC:USER\?", lambda arg: self.arb),
            (r"PHAS:ADJ", self._need_option(phase)),
            (r"PHAS:ADJ\?", self._need_option(lambda arg: f"{self.phase:+.5E}")),
            (r"PHAS:REF", self._need_option(lambda arg: None)),
            (r"STAT:QUES:COND\?", self._need_option(lambda arg: "+0")),
            (r"OUTP:TRIG:STAT", self._need_option(lambda arg: (sim_bool(arg), None)[1])),
            (r"OUTP:TRIG:IMM", self._need_option(lambda arg: None)),
        ]
        for shape in WAVEFORM_NAMES:
            routes.append((rf"APPL:{shape}", lambda arg, s=shape: self._apply(s, arg)))
        for code in MODULATIONS.values():
            routes += [(rf"(SOUR:)?{code}:STAT", lambda arg, c=code: self._set_mod(c, arg)),
                       (rf"(SOUR:)?{code}:STAT\?",
                        lambda arg, c=code: "1" if self.mod[c] else "0")]
        for header in ("AM:DEPT", "AM:INT:FREQ", "FM:DEV", "FM:INT:FREQ", "BM:NCYC",
                       "BM:PHAS", "BM:INT:RATE", "FSK:FREQ", "FSK:INT:RATE", "FREQ:STAR",
                       "FREQ:STOP", "SWE:TIME"):
            routes += [(rf"(SOUR:)?{header}", stored(header)),
                       (rf"(SOUR:)?{header}\?",
                        number_query(header, lambda h=header: float(self.values[h])))]
        for header, allowed in (("AM:INT:FUNC", tuple(MOD_SHAPES.values())),
                                ("FM:INT:FUNC", tuple(MOD_SHAPES.values())),
                                ("AM:SOUR", ("BOTH", "EXT")), ("BM:SOUR", ("INT", "EXT")),
                                ("FSK:SOUR", ("INT", "EXT")), ("SWE:SPAC", ("LIN", "LOG"))):
            routes += [(rf"(SOUR:)?{header}", choice(header, allowed)),
                       (rf"(SOUR:)?{header}\?", lambda arg, h=header: self.values[h])]
        return routes
