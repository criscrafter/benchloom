# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""HP / Agilent / Keysight 8163A/B, 8164A/B and 8166A/B lightwave mainframes, and a
simulator.

Commands are from the Keysight programming guide for the 8163A/B, 8164A/B and
8166A/B mainframes (part no. 08164-90B65, edition 2.1, October 2020); page numbers
below are the guide's. The user's guide (part no. 08164-90B16, edition 3.1, October
2020) gives the module list (chapter 12) and the A/B specifications (chapter 13).

The mainframes take the same commands and differ in their slots (p. 18): 1 and 2 on
an 8163A/B, 0 to 4 on an 8164A/B (0 is the back-loadable tunable laser slot), 1 to
17 on an 8166A/B. A command names the module by its slot and, for two-channel
modules (dual power sensors, dual switches), its channel; single-channel modules
are channel 1 (p. 18). The driver reads the slots with *OPT? when it connects, so a
command to an empty slot fails with a clear message instead of an instrument error.

Which commands a module takes depends on the module (each command's "affects" line in
the guide). The driver does not keep its own table of modules: a module that lacks a
command answers with -301 "Module doesn't support this command" (p. 203), and the
driver reports that. On the bench, an 8164A answered a failed query with a number
anyway (+3.40282300E+038, or +255) and put the error in the queue, so the driver asks
SYST:ERR? after every query too, not only after settings.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from benchloom import CommandError, Param, ScpiDevice, command
from benchloom.scpi import ScpiSimulator, SimError, sim_bool, sim_number
from benchloom.transports import read_line_within


@dataclass(frozen=True)
class Frame:
    first_slot: int  # p. 18
    last_slot: int


MODELS = {
    "8163A/B": Frame(first_slot=1, last_slot=2),
    "8164A/B": Frame(first_slot=0, last_slot=4),
    "8166A/B": Frame(first_slot=1, last_slot=17),
}

SLOT = Param(min="first_slot", max="last_slot", doc="the module's slot")
CHANNEL = Param(min=1, doc="the module's channel: 1, or 2 on two-channel modules")
NM = Param(unit="nm", min=0)
DBM = Param(unit="dBm")
UNITS = ("dBm", "W")
# power ranges of a power meter: -110 to +30 dBm in 10 dB steps (p. 106)
RANGES = tuple(range(-110, 31, 10))
# :SENS:CORR:COLL:ZERO? results (p. 95); any other number is an error code
ZERO_RESULTS = {0: "", 97: "zero not done", 98: "zero failed", 99: "zero absorbed"}
ZERO_SECONDS = 120  # how long a zero may take; 26 s for an 81576A on the bench
DEFAULT_PASSWORD = 1234  # the lock password from the factory (user's guide p. 67)


def _unit_name(reply: str) -> str:
    """'+0' -> dBm, '+1' -> W (p. 115, 151, 193)."""
    try:
        return UNITS[int(float(reply))]
    except (ValueError, IndexError):
        raise CommandError(f"unexpected power unit {reply!r}") from None


class HP8164(ScpiDevice):
    MODELS = MODELS
    model = "8164A/B"  # the plugin's [[device.model]] entries pick the others

    def connect(self) -> None:
        self.lasers_on: set[tuple[int, int]] = set()  # switched on by this test
        self.shutters_open: set[tuple[int, int]] = set()
        identity = self.transport.query("*IDN?")
        fields = [f.strip() for f in identity.split(",")]
        model = fields[1].upper() if len(fields) >= 4 else ""
        # e.g. HEWLETT-PACKARD,HP8164A,DE40706535,V4.02(1290) on the bench;
        # Keysight Technologies,8164B,... in the guide (p. 50)
        if model.startswith("HP"):
            model = model[2:]
        family = self.model[:4]
        if not re.fullmatch(family + "[AB]", model):
            raise CommandError(f"the instrument answers *IDN? with {identity!r}, "
                               f"not as an {self.model} mainframe")
        self.mainframe = model
        # Errors from before (an empty slot asked about, a bus scan) would fail the
        # first command: *CLS clears the queue and leaves the settings (p. 47).
        self.transport.write("*CLS")
        self.modules = self._read_modules()

    def _read_modules(self) -> dict[int, str]:
        """Slot -> module part number, from *OPT? (p. 51); empty slots left out.

        The reply lists every slot from the lowest; an empty slot is blank:
        ' , 81576A,  , 81592S, 81571A' on the bench (slots 0 and 2 empty)."""
        entries = [e.strip() for e in self.transport.query("*OPT?").split(",")]
        frame = self.ratings
        if len(entries) != frame.last_slot - frame.first_slot + 1:
            raise CommandError(f"*OPT? lists {len(entries)} slots, the {self.model} has "
                               f"{frame.last_slot - frame.first_slot + 1}")
        return {frame.first_slot + i: e for i, e in enumerate(entries) if e}

    # --- helpers -------------------------------------------------------------------
    def _slot(self, slot: int) -> int:
        if slot not in self.modules:
            raise CommandError(f"slot {slot} of the {self.mainframe} is empty")
        return slot

    def _error(self, text: str, power: bool = False) -> None:
        reply = self.transport.query("SYST:ERR?")
        code = reply.split(",", 1)[0].strip()
        try:
            number = int(float(code))
        except ValueError:
            raise CommandError(f"unexpected reply to SYST:ERR?: {reply!r}") from None
        if number == -261 and power:
            raise CommandError(
                f"{text}: the instrument reported {reply}. On the bench this came with no "
                "light at the input, in dBm or dB (a reading of zero or less has no "
                "logarithm); in W it reads")
        if number != 0:
            raise CommandError(f"{text}: the instrument reported {reply}")

    def _send(self, text: str) -> None:
        self.transport.write(text)
        if self.settings.get("check_errors", True):
            self._error(text)

    def _ask(self, text: str) -> str:
        reply = self.transport.query(text)
        self._error(text)  # a failed query still answers, so always check
        return reply.strip()

    def _number(self, text: str) -> float:
        reply = self._ask(text)
        try:
            return float(reply)
        except ValueError:
            raise CommandError(f"{text} returned {reply!r}, not a number") from None

    def _bool(self, text: str) -> bool:
        return self._number(text) == 1

    @staticmethod
    def _m(slot: int, channel: int) -> str:
        return f"{slot}:CHAN{channel}"

    # --- mainframe -----------------------------------------------------------------
    @command("The modules in the slots, e.g. {[1] = \"81576A\", [3] = \"81592S\"}; read "
             "again from the instrument (*OPT?)")
    def get_modules(self) -> dict:
        self.modules = self._read_modules()
        return dict(self.modules)

    @command("A module's identity: maker, part number, serial number, firmware (SLOT:IDN?)",
             params={"slot": SLOT})
    def get_module_identity(self, slot: int) -> str:
        return self._ask(f"SLOT{self._slot(slot)}:IDN?")

    @command("A module's options, e.g. NO CONNECTOR OPTION,NO INSTRUMENT OPTIONS",
             params={"slot": SLOT})
    def get_module_options(self, slot: int) -> str:
        return self._ask(f"SLOT{self._slot(slot)}:OPT?")

    @command("Run the self-test of the mainframe and every module (*TST?); returns the "
             "slots that failed, empty if all passed. Fails if the mainframe failed")
    def self_test(self) -> list:
        base = self.transport.timeout
        self.transport.set_timeout(max(base, 30))
        try:
            bits = int(float(self.transport.query("*TST?")))
        finally:
            self.transport.set_timeout(base)
        if bits < 0:  # bit 31: the mainframe (p. 53)
            raise CommandError("the mainframe failed its self-test; see get_error")
        return [slot for slot in range(18) if bits & (1 << slot)]

    @command("Set the mainframe and every module to their standard settings (SYST:PRES), "
             "as the Preset key does")
    def preset(self) -> None:
        self._send("SYST:PRES")

    @command("Wait until every module has finished its last command (*OPC? until 1)",
             params={"seconds": Param(unit="s", min=0.1, max=600)})
    def wait_complete(self, seconds: float = 60.0) -> None:
        # *OPC? answers 0 while a module is busy, 1 when all are ready (p. 51). While
        # an 81576A zeroed, the 8164A on the bench held the reply until it was done
        # instead, so the reply is waited for as long as the rest of the time allows.
        deadline = time.monotonic() + seconds
        while True:
            self.transport.write("*OPC?")
            try:
                reply = read_line_within(self.transport,
                                         max(deadline - time.monotonic(), 1.0))
            except TimeoutError:
                raise CommandError(f"the modules are still busy after {seconds:g} s") from None
            self._error("*OPC?")
            if reply.strip() in ("1", "+1"):
                return
            if time.monotonic() >= deadline:
                raise CommandError(f"the modules are still busy after {seconds:g} s")
            time.sleep(0.1)

    @command("Lock or unlock the high-power lasers (LOCK). Locking switches them off; "
             "the password is the instrument's, 1234 from the factory",
             params={"password": Param(min=0, max=9999)})
    def set_lock(self, on: bool, password: int = DEFAULT_PASSWORD) -> None:
        self._send(f"LOCK {1 if on else 0},{password:04d}")

    @command("Are the high-power lasers locked? (LOCK?)")
    def is_locked(self) -> bool:
        return self._bool("LOCK?")

    @command("Switch the display on or off (DISP:ENAB); [Local] on the panel switches it on")
    def set_display(self, on: bool) -> None:
        self._send("DISP:ENAB 1" if on else "DISP:ENAB 0")

    # --- power meters (SENSe, READ, FETCh) ------------------------------------------
    @command("Measure the optical power (READ:POW?): in dBm or W, or dB when relative. "
             "Starts its own measurement and waits for it. On a dual sensor, channel 2 is "
             "measured with channel 1 and then fetched",
             params={"slot": SLOT, "channel": CHANNEL})
    def read_power(self, slot: int, channel: int = 1) -> float:
        # READ goes to the primary channel only and triggers the secondary too; the
        # secondary's reading is then fetched (p. 93). An 8164B on the bench answered
        # READ to channel 2 of an 81635A with -306.
        text = f"READ{self._m(self._slot(slot), 1)}:POW?"
        self.transport.write(text)
        # waits one averaging time; longer than a Prologix adapter's 3 s read timeout
        reply = read_line_within(self.transport, 30)
        if channel != 1:
            self._error(text, power=True)
            text = f"FETC{self._m(slot, channel)}:POW?"
            reply = self.transport.query(text)
        self._error(text, power=True)
        return float(reply)

    @command("The power of the last measurement, without a new one (FETC:POW?)",
             params={"slot": SLOT, "channel": CHANNEL})
    def fetch_power(self, slot: int, channel: int = 1) -> float:
        text = f"FETC{self._m(self._slot(slot), channel)}:POW?"
        reply = self.transport.query(text)
        self._error(text, power=True)
        return float(reply)

    @command("Set the power meter's unit: dBm or W (SENS:POW:UNIT)",
             params={"slot": SLOT, "unit": Param(choices=UNITS), "channel": CHANNEL})
    def set_power_unit(self, slot: int, unit: str, channel: int = 1) -> None:
        self._send(f"SENS{self._m(self._slot(slot), channel)}:POW:UNIT {UNITS.index(unit)}")

    @command("The power meter's unit: dBm or W", params={"slot": SLOT, "channel": CHANNEL})
    def get_power_unit(self, slot: int, channel: int = 1) -> str:
        return _unit_name(self._ask(f"SENS{self._m(self._slot(slot), channel)}:POW:UNIT?"))

    @command("Set the wavelength the power meter is calibrated for (SENS:POW:WAV)",
             params={"slot": SLOT, "nm": NM, "channel": CHANNEL})
    def set_power_wavelength(self, slot: int, nm: float, channel: int = 1) -> None:
        self._send(f"SENS{self._m(self._slot(slot), channel)}:POW:WAV {nm:.4f}NM")

    @command("The power meter's wavelength", unit="nm", params={"slot": SLOT, "channel": CHANNEL})
    def get_power_wavelength(self, slot: int, channel: int = 1) -> float:
        return self._number(f"SENS{self._m(self._slot(slot), channel)}:POW:WAV?") * 1e9

    # A dual sensor's averaging time is set and read on channel 1 only and holds for
    # both (p. 106); its channel 2 answered -306 on the bench. So these name no channel.
    @command("Set the averaging time of a power meter or return loss module "
             "(SENS:POW:ATIM); on a dual sensor for both channels",
             params={"slot": SLOT, "seconds": Param(unit="s", min=0)})
    def set_averaging_time(self, slot: int, seconds: float) -> None:
        self._send(f"SENS{self._m(self._slot(slot), 1)}:POW:ATIM {seconds:g}S")

    @command("The averaging time of a power meter", unit="s", params={"slot": SLOT})
    def get_averaging_time(self, slot: int) -> float:
        return self._number(f"SENS{self._m(self._slot(slot), 1)}:POW:ATIM?")

    @command("Set a fixed power range, -110 to +30 dBm in 10 dB steps, and switch "
             "auto-ranging off (SENS:POW:RANG). On an 81635A on the bench, switching "
             "auto-ranging off on channel 1 switched it off on channel 2 too",
             params={"slot": SLOT, "dbm": Param(unit="dBm", choices=RANGES),
                     "channel": CHANNEL})
    def set_range(self, slot: int, dbm: int, channel: int = 1) -> None:
        m = self._m(self._slot(slot), channel)
        self._send(f"SENS{m}:POW:RANG:AUTO 0")
        self._send(f"SENS{m}:POW:RANG {dbm}DBM")

    @command("The power range", unit="dBm", params={"slot": SLOT, "channel": CHANNEL})
    def get_range(self, slot: int, channel: int = 1) -> float:
        return self._number(f"SENS{self._m(self._slot(slot), channel)}:POW:RANG?")

    @command("Switch auto-ranging on or off (SENS:POW:RANG:AUTO)",
             params={"slot": SLOT, "channel": CHANNEL})
    def set_auto_range(self, slot: int, on: bool, channel: int = 1) -> None:
        self._send(f"SENS{self._m(self._slot(slot), channel)}:POW:RANG:AUTO {1 if on else 0}")

    @command("Is auto-ranging on?", params={"slot": SLOT, "channel": CHANNEL})
    def is_auto_range(self, slot: int, channel: int = 1) -> bool:
        return self._bool(f"SENS{self._m(self._slot(slot), channel)}:POW:RANG:AUTO?")

    @command("Show power relative to a fixed reference in dB, or absolute (SENS:POW:REF:STAT); "
             "set the reference with set_reference",
             params={"slot": SLOT, "channel": CHANNEL})
    def set_relative(self, slot: int, on: bool, channel: int = 1) -> None:
        m = self._m(self._slot(slot), channel)
        if on:
            self._send(f"SENS{m}:POW:REF:STAT:RAT TOREF,1")  # to the fixed reference
        self._send(f"SENS{m}:POW:REF:STAT {1 if on else 0}")

    @command("Set the fixed reference for relative readings (SENS:POW:REF TOREF)",
             params={"slot": SLOT, "dbm": DBM, "channel": CHANNEL})
    def set_reference(self, slot: int, dbm: float, channel: int = 1) -> None:
        self._send(f"SENS{self._m(self._slot(slot), channel)}:POW:REF TOREF,{dbm:.4f}DBM")

    @command("Take the power now at the input as the reference (SENS:POW:REF:DISP)",
             params={"slot": SLOT, "channel": CHANNEL})
    def reference_to_present_power(self, slot: int, channel: int = 1) -> None:
        self._send(f"SENS{self._m(self._slot(slot), channel)}:POW:REF:DISP")

    @command("Set a loss correction added to the readings (SENS:CORR), in dB",
             params={"slot": SLOT, "db": Param(unit="dB"), "channel": CHANNEL})
    def set_power_correction(self, slot: int, db: float, channel: int = 1) -> None:
        self._send(f"SENS{self._m(self._slot(slot), channel)}:CORR {db:.4f}DB")

    @command("Zero a power meter or return loss module, with no light at its input, and "
             "wait for it (SENS:CORR:COLL:ZERO)", params={"slot": SLOT, "channel": CHANNEL})
    def zero_power_meter(self, slot: int, channel: int = 1) -> None:
        m = self._m(self._slot(slot), channel)
        self._zero(f"SENS{m}:CORR:COLL:ZERO")
        self._zero_result(int(self._number(f"SENS{m}:CORR:COLL:ZERO?")))

    def _zero(self, text: str) -> None:
        """Start a zero and wait for it. An 81576A on the bench took 26 s and answered
        nothing meanwhile, not even SYST:ERR?: errors are asked for afterwards."""
        self.transport.write(text)
        self.wait_complete(ZERO_SECONDS)
        self._error(text)

    @staticmethod
    def _zero_result(code: int) -> None:
        if code in ZERO_RESULTS:
            if code:
                raise CommandError(ZERO_RESULTS[code])
        else:
            raise CommandError(f"zeroing failed with error {code}")

    @command("Measure the return loss of a return loss module (READ:RET?)", unit="dB",
             params={"slot": SLOT, "channel": CHANNEL})
    def read_return_loss(self, slot: int, channel: int = 1) -> float:
        text = f"READ{self._m(self._slot(slot), channel)}:RET?"
        self.transport.write(text)
        reply = read_line_within(self.transport, 30)
        self._error(text)
        return float(reply)

    # --- laser sources (SOURce, p. 122-157) --------------------------------------------
    @command("Switch a laser on or off (SOUR:POW:STAT); a locked high-power laser stays off",
             params={"slot": SLOT, "channel": CHANNEL})
    def set_laser(self, slot: int, on: bool, channel: int = 1) -> None:
        self._send(f"SOUR{self._m(self._slot(slot), channel)}:POW:STAT {1 if on else 0}")
        (self.lasers_on.add if on else self.lasers_on.discard)((slot, channel))

    @command("Is the laser on?", params={"slot": SLOT, "channel": CHANNEL})
    def is_laser_on(self, slot: int, channel: int = 1) -> bool:
        return self._bool(f"SOUR{self._m(self._slot(slot), channel)}:POW:STAT?")

    @command("Set a laser's output power (SOUR:POW), for tunable and DFB lasers; with a "
             "built-in attenuator, the power mode's power",
             params={"slot": SLOT, "dbm": DBM, "channel": CHANNEL})
    def set_laser_power(self, slot: int, dbm: float, channel: int = 1) -> None:
        self._send(f"SOUR{self._m(self._slot(slot), channel)}:POW {dbm:.3f}DBM")

    @command("A laser's output power, in its unit (get_laser_unit) (SOUR:POW?)",
             params={"slot": SLOT, "channel": CHANNEL})
    def get_laser_power(self, slot: int, channel: int = 1) -> float:
        return self._number(f"SOUR{self._m(self._slot(slot), channel)}:POW?")

    @command("Set a laser's power unit, dBm or W (SOUR:POW:UNIT)",
             params={"slot": SLOT, "unit": Param(choices=UNITS), "channel": CHANNEL})
    def set_laser_unit(self, slot: int, unit: str, channel: int = 1) -> None:
        self._send(f"SOUR{self._m(self._slot(slot), channel)}:POW:UNIT {UNITS.index(unit)}")

    @command("A laser's power unit: dBm or W", params={"slot": SLOT, "channel": CHANNEL})
    def get_laser_unit(self, slot: int, channel: int = 1) -> str:
        return _unit_name(self._ask(f"SOUR{self._m(self._slot(slot), channel)}:POW:UNIT?"))

    @command("Set a tunable or DFB laser's wavelength (SOUR:WAV)",
             params={"slot": SLOT, "nm": NM, "channel": CHANNEL})
    def set_laser_wavelength(self, slot: int, nm: float, channel: int = 1) -> None:
        self._send(f"SOUR{self._m(self._slot(slot), channel)}:WAV {nm:.4f}NM")

    @command("A laser's wavelength", unit="nm", params={"slot": SLOT, "channel": CHANNEL})
    def get_laser_wavelength(self, slot: int, channel: int = 1) -> float:
        return self._number(f"SOUR{self._m(self._slot(slot), channel)}:WAV?") * 1e9

    @command("Set the attenuation of a Fabry-Perot laser, or of a tunable laser's built-in "
             "attenuator in attenuation mode (SOUR:POW:ATT)",
             params={"slot": SLOT, "db": Param(unit="dB", min=0), "channel": CHANNEL})
    def set_laser_attenuation(self, slot: int, db: float, channel: int = 1) -> None:
        self._send(f"SOUR{self._m(self._slot(slot), channel)}:POW:ATT {db:.3f}DB")

    @command("A laser's attenuation", unit="dB", params={"slot": SLOT, "channel": CHANNEL})
    def get_laser_attenuation(self, slot: int, channel: int = 1) -> float:
        return self._number(f"SOUR{self._m(self._slot(slot), channel)}:POW:ATT?")

    @command("Pick the source of a dual-wavelength laser: lower, upper or both (SOUR:POW:WAV)",
             params={"slot": SLOT, "source": Param(choices=("lower", "upper", "both")),
                     "channel": CHANNEL})
    def set_laser_source(self, slot: int, source: str, channel: int = 1) -> None:
        code = {"lower": "LOW", "upper": "UPP", "both": "BOTH"}[source]
        self._send(f"SOUR{self._m(self._slot(slot), channel)}:POW:WAV {code}")

    # --- attenuators (INPut, OUTPut, p. 182-195) ------------------------------------
    @command("Set the attenuation: the filter's attenuation plus the offset (INP:ATT)",
             params={"slot": SLOT, "db": Param(unit="dB"), "channel": CHANNEL})
    def set_attenuation(self, slot: int, db: float, channel: int = 1) -> None:
        self._send(f"INP{self._m(self._slot(slot), channel)}:ATT {db:.3f}DB")

    @command("The attenuation", unit="dB", params={"slot": SLOT, "channel": CHANNEL})
    def get_attenuation(self, slot: int, channel: int = 1) -> float:
        return self._number(f"INP{self._m(self._slot(slot), channel)}:ATT?")

    @command("Set the attenuation offset, -200 to +200 dB, to make up for losses outside "
             "the attenuator (INP:OFFS)",
             params={"slot": SLOT, "db": Param(unit="dB", min=-200, max=200),
                     "channel": CHANNEL})
    def set_attenuation_offset(self, slot: int, db: float, channel: int = 1) -> None:
        self._send(f"INP{self._m(self._slot(slot), channel)}:OFFS {db:.3f}DB")

    @command("The attenuation offset", unit="dB", params={"slot": SLOT, "channel": CHANNEL})
    def get_attenuation_offset(self, slot: int, channel: int = 1) -> float:
        return self._number(f"INP{self._m(self._slot(slot), channel)}:OFFS?")

    @command("Set the wavelength the attenuator corrects for (INP:WAV)",
             params={"slot": SLOT, "nm": NM, "channel": CHANNEL})
    def set_attenuator_wavelength(self, slot: int, nm: float, channel: int = 1) -> None:
        self._send(f"INP{self._m(self._slot(slot), channel)}:WAV {nm:.4f}NM")

    @command("The attenuator's wavelength", unit="nm", params={"slot": SLOT, "channel": CHANNEL})
    def get_attenuator_wavelength(self, slot: int, channel: int = 1) -> float:
        return self._number(f"INP{self._m(self._slot(slot), channel)}:WAV?") * 1e9

    @command("Set how fast the attenuator's filter moves (INP:ATT:SPE)",
             params={"slot": SLOT, "db_per_s": Param(unit="dB/s", min=0), "channel": CHANNEL})
    def set_attenuation_speed(self, slot: int, db_per_s: float, channel: int = 1) -> None:
        self._send(f"INP{self._m(self._slot(slot), channel)}:ATT:SPE {db_per_s:g}")

    @command("How fast the filter moves", unit="dB/s", params={"slot": SLOT, "channel": CHANNEL})
    def get_attenuation_speed(self, slot: int, channel: int = 1) -> float:
        return self._number(f"INP{self._m(self._slot(slot), channel)}:ATT:SPE?")

    @command("Open or close an attenuator's shutter (OUTP:STAT); open lets light through",
             params={"slot": SLOT, "channel": CHANNEL})
    def set_shutter(self, slot: int, open: bool, channel: int = 1) -> None:
        self._send(f"OUTP{self._m(self._slot(slot), channel)}:STAT {1 if open else 0}")
        (self.shutters_open.add if open else self.shutters_open.discard)((slot, channel))

    @command("Is the attenuator's shutter open?", params={"slot": SLOT, "channel": CHANNEL})
    def is_shutter_open(self, slot: int, channel: int = 1) -> bool:
        return self._bool(f"OUTP{self._m(self._slot(slot), channel)}:STAT?")

    @command("Set an attenuator's output power (OUTP:POW). With power control the filter "
             "moves until its power meter reads it; without, it is worked out from the "
             "reference power", params={"slot": SLOT, "dbm": DBM, "channel": CHANNEL})
    def set_output_power(self, slot: int, dbm: float, channel: int = 1) -> None:
        self._send(f"OUTP{self._m(self._slot(slot), channel)}:POW {dbm:.3f}DBM")

    @command("An attenuator's output power setting, in its unit (get_attenuator_unit) "
             "(OUTP:POW?)", params={"slot": SLOT, "channel": CHANNEL})
    def get_output_power(self, slot: int, channel: int = 1) -> float:
        return self._number(f"OUTP{self._m(self._slot(slot), channel)}:POW?")

    @command("Set an attenuator's power unit, dBm or W (OUTP:POW:UN)",
             params={"slot": SLOT, "unit": Param(choices=UNITS), "channel": CHANNEL})
    def set_attenuator_unit(self, slot: int, unit: str, channel: int = 1) -> None:
        self._send(f"OUTP{self._m(self._slot(slot), channel)}:POW:UN {UNITS.index(unit)}")

    @command("An attenuator's power unit: dBm or W", params={"slot": SLOT, "channel": CHANNEL})
    def get_attenuator_unit(self, slot: int, channel: int = 1) -> str:
        return _unit_name(self._ask(f"OUTP{self._m(self._slot(slot), channel)}:POW:UN?"))

    @command("Set the reference power (the power at the input) of an attenuator without "
             "power control (OUTP:POW:REF)", params={"slot": SLOT, "dbm": DBM, "channel": CHANNEL})
    def set_reference_power(self, slot: int, dbm: float, channel: int = 1) -> None:
        self._send(f"OUTP{self._m(self._slot(slot), channel)}:POW:REF {dbm:.3f}DBM")

    @command("The reference power, in the attenuator's unit, of an attenuator without power "
             "control", params={"slot": SLOT, "channel": CHANNEL})
    def get_reference_power(self, slot: int, channel: int = 1) -> float:
        return self._number(f"OUTP{self._m(self._slot(slot), channel)}:POW:REF?")

    @command("Switch power control on or off (OUTP:POW:CONTR): the attenuator then follows "
             "changes of its input power to keep the output power",
             params={"slot": SLOT, "channel": CHANNEL})
    def set_power_control(self, slot: int, on: bool, channel: int = 1) -> None:
        self._send(f"OUTP{self._m(self._slot(slot), channel)}:POW:CONTR {1 if on else 0}")

    @command("Is power control on?", params={"slot": SLOT, "channel": CHANNEL})
    def is_power_control_on(self, slot: int, channel: int = 1) -> bool:
        return self._bool(f"OUTP{self._m(self._slot(slot), channel)}:POW:CONTR?")

    @command("Set the power offset of an attenuator with power control (OUTP:POW:OFFS)",
             params={"slot": SLOT, "db": Param(unit="dB"), "channel": CHANNEL})
    def set_power_offset(self, slot: int, db: float, channel: int = 1) -> None:
        self._send(f"OUTP{self._m(self._slot(slot), channel)}:POW:OFFS {db:.3f}DB")

    @command("The power offset", unit="dB", params={"slot": SLOT, "channel": CHANNEL})
    def get_power_offset(self, slot: int, channel: int = 1) -> float:
        return self._number(f"OUTP{self._m(self._slot(slot), channel)}:POW:OFFS?")

    @command("Set the averaging time of the power meter in an attenuator with power control "
             "(OUTP:ATIM)", params={"slot": SLOT, "seconds": Param(unit="s", min=0),
                                    "channel": CHANNEL})
    def set_attenuator_averaging_time(self, slot: int, seconds: float, channel: int = 1) -> None:
        self._send(f"OUTP{self._m(self._slot(slot), channel)}:ATIM {seconds:g}S")

    @command("The averaging time of an attenuator's power meter", unit="s",
             params={"slot": SLOT, "channel": CHANNEL})
    def get_attenuator_averaging_time(self, slot: int, channel: int = 1) -> float:
        return self._number(f"OUTP{self._m(self._slot(slot), channel)}:ATIM?")

    @command("Zero the power meter of an attenuator with power control, with no light at "
             "its input, and wait for it (OUTP:CORR:COLL:ZERO)",
             params={"slot": SLOT, "channel": CHANNEL})
    def zero_attenuator(self, slot: int, channel: int = 1) -> None:
        m = self._m(self._slot(slot), channel)
        self._zero(f"OUTP{m}:CORR:COLL:ZERO")
        code = int(self._number(f"OUTP{m}:CORR:COLL:ZERO?"))
        if code:  # 0 = OK, otherwise not OK (p. 195)
            raise CommandError(f"zeroing failed with code {code}")

    # --- switches (ROUTe, p. 206-207) --------------------------------------------------
    @command("Connect a switch's left port (A, B, ...) to a right port (1, 2, ...) "
             "(ROUT). On a 2x2 switch this can change the other connection too",
             params={"slot": SLOT, "left": Param(doc="the port letter, e.g. A"),
                     "right": Param(min=1), "channel": CHANNEL})
    def set_route(self, slot: int, left: str, right: int, channel: int = 1) -> None:
        left = left.strip().upper()
        if not re.fullmatch("[A-Z]", left):
            raise CommandError(f"the left port is a letter A to Z, not {left!r}")
        self._send(f"ROUT{self._m(self._slot(slot), channel)} {left},{right}")

    @command("A switch's route, e.g. A,1; on a 2x2 switch both connections, e.g. A,2;B,1",
             params={"slot": SLOT, "channel": CHANNEL})
    def get_route(self, slot: int, channel: int = 1) -> str:
        return self._ask(f"ROUT{self._m(self._slot(slot), channel)}?")

    @command("A switch's ports: first and last left port, lowest and highest right port, "
             "e.g. A,A;1,2 (ROUT:CONF?)", params={"slot": SLOT, "channel": CHANNEL})
    def get_switch_ports(self, slot: int, channel: int = 1) -> str:
        return self._ask(f"ROUT{self._m(self._slot(slot), channel)}:CONF?")

    @command("The routes a switch allows, e.g. {\"A,1\", \"A,2\"} (ROUT:CONF:ROUT?)",
             params={"slot": SLOT, "channel": CHANNEL})
    def get_switch_routes(self, slot: int, channel: int = 1) -> list:
        reply = self._ask(f"ROUT{self._m(self._slot(slot), channel)}:CONF:ROUT?")
        return [state for state in reply.split(".") if state]

    def close(self) -> None:
        """Switch off the lasers and close the shutters this test switched on or opened."""
        if self.leave_output_on():
            return
        for slot, channel in sorted(getattr(self, "lasers_on", ())):
            self.transport.write(f"SOUR{slot}:CHAN{channel}:POW:STAT 0")
        for slot, channel in sorted(getattr(self, "shutters_open", ())):
            self.transport.write(f"OUTP{slot}:CHAN{channel}:STAT 0")


# --- simulator ---------------------------------------------------------------------------
# Kinds of module, for the simulator only, from the user's guide (chapter 12) and the
# programming guide (81560A/1A/6A/7A, p. 202; 8159x switches, p. 206).
POWER_METERS = {"81630B", "81634B", "81635A", "81636B", "81618A", "81619A"}
DUAL = {"81635A", "81619A", "81592S"}
LASERS = {"81655A", "81656A", "81657A", "81663A", "81940A", "81960A", "81980A", "81989A",
          "81949A", "81950A", "81600B", "81606A", "81607A", "81608A", "81609A"}
TUNABLE = {"81663A", "81940A", "81960A", "81980A", "81989A", "81949A", "81950A", "81600B",
           "81606A", "81607A", "81608A", "81609A"}
ATTENUATORS = {"81560A", "81561A", "81566A", "81567A", "81570A", "81571A", "81576A",
               "81577A", "81578A"}
POWER_CONTROL = {"81566A", "81567A", "81576A", "81577A"}
RETURN_LOSS = {"81610A", "81613A"}
SWITCHES = {"81591A", "81591B", "81592S", "81594B", "81595B"}
SWITCH_PORTS = {"81595B": 4}  # right ports; 1x2 otherwise
NOT_A_NUMBER = "+3.40282300E+038"  # what the 8164A on the bench answered a failed query
IDENTITIES = {"8163A/B": "Agilent Technologies,8163B,DE00000000,V5.25(72634)",
              "8164A/B": "HEWLETT-PACKARD,HP8164A,DE40706535,V4.02(1290)",
              "8166A/B": "Keysight Technologies,8166B,DE00000000,V5.25(72634)"}
DEFAULT_MODULES = {"8163A/B": "81635A,81576A",
                   "8164A/B": ",81576A,,81592S,81571A",  # as on the bench
                   "8166A/B": "81635A,81576A,81571A,81595B,81656A"}
HEADER = re.compile(r"(SENS|SOUR|INP|OUTP|READ|FETC|ROUT|SLOT)(\d+)(?::CHAN(\d+))?(.*)")


def _parse_nm(arg: str) -> float:
    """A wavelength argument in metres: 1550.0000NM or 1.55E-6."""
    text = arg.strip().upper()
    scale = 1.0
    if text.endswith("NM"):
        text, scale = text[:-2], 1e-9
    elif text.endswith("M"):
        text = text[:-1]
    return sim_number(text, 0, 1e9) * scale


def _strip_unit(arg: str, *units: str) -> str:
    text = arg.strip().upper()
    for unit in units:
        if unit and text.endswith(unit):
            return text[: -len(unit)]
    return text


class HP8164Sim(ScpiSimulator):
    """A mainframe with modules: ``sim://?modules=,81576A,,81592S,81571A`` lists them by
    slot from the lowest (empty between commas: an empty slot); the default for the
    8164A/B is the bench's. Light of ``input_dbm`` (default -10 dBm) reaches every power
    meter and attenuator input; an attenuator passes it on less its attenuation while
    its shutter is open. Failed queries answer +3.40282300E+038 and queue the error,
    as the 8164A on the bench."""

    MODELS = MODELS
    model = "8164A/B"

    def __init__(self, modules: str | None = None, input_dbm: str = "-10", **options):
        frame = MODELS[self.model]
        listed = (DEFAULT_MODULES[self.model] if modules is None else str(modules)).split(",")
        count = frame.last_slot - frame.first_slot + 1
        listed = (listed + [""] * count)[:count]
        self.slots = {frame.first_slot + i: m.strip().upper() for i, m in enumerate(listed)}
        self.input_dbm = float(input_dbm)
        self.identity = IDENTITIES[self.model]
        super().__init__(**options)

    def reset(self) -> None:
        self.locked = True  # as the bench's 8164A answered LOCK?
        self.opc_busy = 0  # *OPC? answers 0 this many times
        self.state: dict[tuple[int, int], dict] = {}
        for slot, model in self.slots.items():
            for channel in ((1, 2) if model in DUAL else (1,)):
                self.state[(slot, channel)] = {
                    "unit": 0, "wav": 1.55e-6, "atim": 0.2, "range": -10.0, "auto": 1,
                    "rel": 0, "ref": 0.0, "corr": 0.0, "zero": 97,
                    "laser": 0, "power": 0.0, "att": 0.0, "offs": 0.0, "speed": 12.0,
                    "shutter": 0, "pset": -60.0, "pref": 0.0, "contr": 0, "poffs": 0.0,
                    # power-on routes of the bench's 81592S: A,1 and B,2
                    "route": (("A", 1), ("B", 2))[channel - 1] if model in SWITCHES else None,
                }

    # what each kind of module answers to; anything else is -301 (p. 203)
    @staticmethod
    def _kind_allows(model: str, root: str, rest: str, query: bool) -> bool:
        if model in POWER_METERS or model in RETURN_LOSS:
            if root in ("READ", "FETC"):
                return rest in ("POW?", "RET?") if model in RETURN_LOSS else rest == "POW?"
            return root == "SENS" or (root == "SOUR" and model == "81613A")
        if model in LASERS:
            if rest == "WAV" and model not in TUNABLE:  # only tunable and DFB (p. 155)
                return False
            return root == "SOUR"
        if model in ATTENUATORS:
            control = model in POWER_CONTROL
            if root in ("READ", "FETC"):
                return control and rest == "POW?"
            if root == "SENS":
                return control and rest.startswith("POW:ATIM")
            if root == "OUTP" and rest.startswith("POW:REF"):
                return not control
            if root == "OUTP" and rest.split(" ")[0].rstrip("?") in (
                    "POW:CONTR", "POW:OFFS", "ATIM", "CORR:COLL:ZERO"):
                return control
            return root in ("INP", "OUTP")
        if model in SWITCHES:
            return root == "ROUT"
        return False

    def _dispatch(self, header: str, arg: str) -> str | None:
        if header == "*OPT?":
            return ", ".join(m or " " for _, m in sorted(self.slots.items()))
        if header == "*OPC?":
            if self.opc_busy:
                self.opc_busy -= 1
                return "0"
            return "1"
        if header == "*TST?":
            return "+0"
        if header in ("*CLS", "*RST", "*IDN?", "SYST:ERR?"):
            return super()._dispatch(header, arg)
        if header == "SYST:PRES":
            self.reset()
            return None
        if header == "LOCK":
            return self._guard(lambda: self._lock(arg), False)
        if header == "LOCK?":
            return "1" if self.locked else "0"
        if header == "DISP:ENAB":
            return self._guard(lambda: (sim_bool(arg), None)[1], False)
        match = HEADER.fullmatch(header)
        if not match:
            return super()._dispatch(header, arg)
        root, slot, channel, rest = (match.group(1), int(match.group(2)),
                                     int(match.group(3) or 1), match.group(4).lstrip(":"))
        query = header.endswith("?")
        model = self.slots.get(slot)
        if model is None:
            return self._fail(-303, "Module slot empty or slot / channel invalid", query)
        if root == "SLOT":
            if rest == "IDN?":
                return f"Agilent Technologies,{model},DE00000000,V4.04(6757)" if model else " "
            if rest == "OPT?":
                return "NO CONNECTOR OPTION,NO INSTRUMENT OPTIONS" if model else " "
            if rest == "EMPT?":
                return "0" if model else "1"
        if not model or (slot, channel) not in self.state:
            return self._fail(-303, "Module slot empty or slot / channel invalid", query)
        if not self._kind_allows(model, root, rest, query):
            return self._fail(-301, "Module doesn't support this command (StatCmdUnknown)",
                              query)
        s = self.state[(slot, channel)]
        if channel > 1 and model in POWER_METERS and (
                root == "READ" or rest.startswith("POW:ATIM")):
            # the primary channel's commands (p. 86); the bench's 81635A answered so
            return self._fail(-306, "Channel doesn't support this command "
                              "(StatCmdUnknownForSlave)", query)
        try:
            return self._module(model, s, root, rest, arg, query)
        except SimError as exc:
            self.errors.append(str(exc))
            return NOT_A_NUMBER if query else None
        except KeyError:
            return self._fail(-113, "Undefined header", query)

    def _channels_of(self, s: dict) -> list[dict]:
        """The states of every channel of the module that ``s`` belongs to."""
        slot = next(key[0] for key, value in self.state.items() if value is s)
        return [value for key, value in self.state.items() if key[0] == slot]

    def _guard(self, action, query):
        try:
            return action()
        except SimError as exc:
            self.errors.append(str(exc))
            return NOT_A_NUMBER if query else None

    def _lock(self, arg: str) -> None:
        on, _, password = arg.partition(",")
        if int(sim_number(password, 0, 9999)) != DEFAULT_PASSWORD:
            raise SimError(-221, "Settings conflict")
        self.locked = sim_bool(on)

    def _fail(self, code: int, text: str, query: bool) -> str | None:
        self.errors.append(f'{code},"{text}"')
        return NOT_A_NUMBER if query else None

    def _power_dbm(self, model: str, s: dict) -> float | None:
        """The power the module's meter sees, in dBm; None for none at all."""
        if model in ATTENUATORS:
            if not s["shutter"]:
                return None
            return self.input_dbm - s["att"] + s["offs"]
        return self.input_dbm

    def _reading(self, model: str, s: dict) -> str:
        dbm = self._power_dbm(model, s)
        if s["unit"] == 1:  # W; with no light a tiny negative number, as on the bench
            return f"{-8.48e-11 if dbm is None else 10 ** (dbm / 10) / 1000:+.8E}"
        if dbm is None:
            raise SimError(-261, "Math error in expression (StatUnitCalculationError)")
        if s["rel"]:
            return f"{dbm + s['corr'] - s['ref']:+.8E}"
        return f"{dbm + s['corr']:+.8E}"

    def _module(self, model, s, root, rest, arg, query) -> str | None:
        def number(value: float) -> str:
            return f"{value:+.8E}"

        if root in ("READ", "FETC"):
            if rest == "RET?":
                return number(45.0)
            return self._reading(model, s)
        if root == "SENS":
            table = {"POW:UNIT": "unit", "POW:ATIM": "atim", "POW:RANG": "range",
                     "POW:RANG:AUTO": "auto", "POW:REF:STAT": "rel", "CORR": "corr"}
            key = rest.rstrip("?")
            if rest == "POW:WAV?":
                return number(s["wav"])
            if rest == "POW:WAV":
                s["wav"] = _parse_nm(arg)
                return None
            if rest == "CORR:COLL:ZERO":
                s["zero"] = 0
                self.opc_busy = 2
                return None
            if rest == "CORR:COLL:ZERO?":
                return f"+{s['zero']}"
            if rest == "POW:REF":
                kind, _, value = arg.partition(",")
                if kind.strip().upper() != "TOREF":
                    raise SimError(-224, "Illegal parameter value")
                s["ref"] = sim_number(_strip_unit(value, "DBM"), -200, 200)
                return None
            if rest == "POW:REF:STAT:RAT":
                return None
            if rest == "POW:REF:DISP":
                s["ref"] = self._power_dbm(model, s) or 0.0
                return None
            field = table[key]
            if query:
                value = s[field]
                return f"+{int(value)}" if field == "unit" else (
                    str(int(value)) if field in ("auto", "rel") else number(value))
            if field == "unit":
                s["unit"] = int(sim_number(arg, 0, 1))
            elif field in ("auto", "rel"):
                s[field] = int(sim_bool(arg))
                if field == "auto" and s[field]:
                    s["range"] = -10.0
                if field == "auto" and not s[field] and model in DUAL:
                    for other in self._channels_of(s):  # both, as the bench's 81635A
                        other["auto"] = 0
            elif field == "range":
                s["range"] = round(sim_number(_strip_unit(arg, "DBM"), -110, 30) / 10) * 10
            elif field == "atim":
                s["atim"] = sim_number(_strip_unit(arg, "S"), 1e-4, 1e4)
            else:
                s["corr"] = sim_number(_strip_unit(arg, "DB"), -200, 200)
            return None
        if root == "SOUR":
            if rest == "POW:STAT":
                s["laser"] = int(sim_bool(arg))
                return None
            if rest == "POW:STAT?":
                return str(s["laser"])
            if rest == "POW":
                s["power"] = sim_number(_strip_unit(arg, "DBM"), -60, 20)
                return None
            if rest == "POW?":
                return number(s["power"] if s["unit"] == 0 else 10 ** (s["power"] / 10) / 1000)
            if rest == "POW:UNIT":
                s["unit"] = int(sim_number(arg, 0, 1))
                return None
            if rest == "POW:UNIT?":
                return f"+{s['unit']}"
            if rest == "WAV":
                s["wav"] = _parse_nm(arg)
                return None
            if rest == "WAV?":
                return number(s["wav"])
            if rest == "POW:ATT":
                s["att"] = sim_number(_strip_unit(arg, "DB"), 0, 60)
                return None
            if rest == "POW:ATT?":
                return number(s["att"])
            if rest == "POW:WAV":
                if arg.strip().upper() not in ("LOW", "UPP", "BOTH"):
                    raise SimError(-224, "Illegal parameter value")
                return None
            raise KeyError(rest)
        if root == "INP":
            limits = {"ATT": ("att", "DB", -200, 260), "OFFS": ("offs", "DB", -200, 200),
                      "ATT:SPE": ("speed", "", 0.1, 12)}
            if rest == "WAV":
                wav = _parse_nm(arg)
                if not 1.2e-6 <= wav <= 1.7e-6:  # the 81576A's limits on the bench
                    raise SimError(-222, "Data out of range (StatParmTooLarge)")
                s["wav"] = wav
                return None
            if rest == "WAV?":
                return number(s["wav"])
            field, unit, low, high = limits[rest.rstrip("?")]
            if query:
                return number(s[field])
            if rest == "ATT":
                value = sim_number(_strip_unit(arg, unit), low, high)
                if not 0 <= value - s["offs"] <= 60:  # filter 0 to 60 dB on the bench
                    raise SimError(-222, "Data out of range (StatParmTooLarge)")
                s["att"] = value
            elif rest == "OFFS":
                new = sim_number(_strip_unit(arg, unit), low, high)
                s["att"] += new - s["offs"]  # the filter stays where it is (p. 183)
                s["offs"] = new
            else:
                s[field] = sim_number(_strip_unit(arg, unit), low, high)
            return None
        if root == "OUTP":
            if rest in ("STAT", ""):
                s["shutter"] = int(sim_bool(arg))
                return None
            if rest in ("STAT?", "?"):
                return str(s["shutter"])
            fields = {"POW": "pset", "POW:REF": "pref", "POW:OFFS": "poffs", "ATIM": "atim",
                      "POW:CONTR": "contr", "POW:UN": "unit"}
            if rest == "CORR:COLL:ZERO":
                s["zero"] = 0
                self.opc_busy = 2
                return None
            if rest == "CORR:COLL:ZERO?":
                return f"+{0 if s['zero'] == 0 else 4}"  # +4 before a zero, on the bench
            field = fields[rest.rstrip("?")]
            if query:
                if field == "contr":
                    return str(s[field])
                if field == "unit":
                    return f"+{s['unit']}"
                return number(s[field])
            if field == "contr":
                s[field] = int(sim_bool(arg))
            elif field == "unit":
                s[field] = int(sim_number(arg, 0, 1))
            elif field == "atim":
                s[field] = sim_number(_strip_unit(arg, "S"), 1e-3, 10)
            elif field == "poffs":
                s[field] = sim_number(_strip_unit(arg, "DB"), -200, 200)
            else:
                s[field] = sim_number(_strip_unit(arg, "DBM"), -60, 23)
            return None
        if root == "ROUT":
            ports = SWITCH_PORTS.get(model, 2)
            letter = s["route"][0]  # A on channel 1, B on channel 2
            if rest == "?":
                return f"{s['route'][0]},{s['route'][1]}"
            if rest == "CONF?":
                return f"{letter},{letter};1,{ports}"
            if rest == "CONF:ROUT?":
                return ".".join(f"{letter},{n}" for n in range(1, ports + 1))
            if rest == "" and not query:
                left, _, right = arg.partition(",")
                try:
                    number_ = int(right)
                except ValueError:
                    raise SimError(-220, "Parameter error (StatParmError)") from None
                if left.strip().upper() != letter or not 1 <= number_ <= ports:
                    raise SimError(-220, "Parameter error (StatParmError)")
                s["route"] = (letter, number_)
                return None
            raise KeyError(rest)
        raise KeyError(rest)
