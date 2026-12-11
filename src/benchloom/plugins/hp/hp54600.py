# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""HP 54600A / 54601A / 54602A oscilloscopes, and a simulator for them.

The scopes are programmable only through a plug-in module on the back: the 54650A
(HP-IB), 54651A (RS-232), 54652A (parallel), the 54655A/56A Test Automation Modules
(HP-IB / RS-232, with test sequences and mask tests) or the 54657A/58A/59B
Measurement/Storage Modules. Commands are from the Agilent 54600-Series
Oscilloscopes Programmer's Guide (54600-97032, April 2001), chapter 8 "Programmer's
Quick Reference" (the full reference was a Windows help file that was not at hand),
and the HP 54655A and 54656A Test Automation Modules User's Guide (54655-90901),
chapter 4 (the SEQuence commands). The scope's User and Service Guide has no
programming chapter; its performance characteristics give the limits (2 mV/div to
5 V/div on channels 1 and 2, 0.1 and 0.5 V/div on channels 3 and 4, 2 ns/div to
5 s/div, holdoff 200 ns to about 13 s).

Every command was tried on a 54601A (firmware 3.2) with a 54655A HP-IB Test
Automation Module (*OPT? "1,2.0") through an AR488 at GPIB address 1, inputs open,
and the measurements, waveforms and autoscale again with a 1.2 kHz, 0.5 V square
wave on channel 1 (all 14 measurements consistent; MEAS:TVOLt? matched the edges in
the waveform data and counts crossings from the left edge of the screen):

- The 54655A must be set to "Connect to: Computer" in Print/Utility, HP-IB Menu;
  while it was set otherwise no address answered and the AR488 found no listener.
  Factors and Resolution only concern printouts.
- SYST:ERR? answers a bare number ("+0", "-113"), no text, so the driver adds the
  standard meaning (IEEE 488.2/SCPI) of the codes seen on the bench. The error
  texts of this scope were only in the help file.
- A query the scope does not know gets no reply (-113, then -420 when the next
  message comes): the driver sends only queries the scope answered. Not on
  firmware 3.2, though in the quick reference: MEAS:VAMPlitude?, MEAS:OVERshoot?,
  MEAS:PREShoot?, MEAS:PHASe?, MEAS:THResholds, MEAS:UPPer, MEAS:LOWer,
  MEAS:DEFine, MEAS:DELay?, MEAS:SET100, MEAS:SET360, TRIG:STANdard. MEAS:ALL?
  gives 14 values (the quick reference lists 17; the last three, amplitude,
  overshoot and preshoot, are missing).
- The quick reference writes rise time as both RISetime and RISEtime; the scope
  takes RISE (RIS is -113).
- *RST: channel 1 on (0.8 V full scale, DC, X1), channels 2-4 off, 1 ms full
  scale (100 µs/div), delay 0, centre reference, auto-level trigger on channel 1
  at 0 V, rising, DC, holdoff 200 ns, normal acquisition, 4000 waveform points.
- Values the scope changes without an error, which the driver therefore checks:
  CHAN<n>:RANGe outside 16 mV to 40 V full scale (times the probe factor) goes to
  the limit; any value in between is kept as sent (1.1 V stays 1.1 V, VERN? still
  OFF). OFFSet goes to a limit that depends on the range (2 V at 0.8 V full scale,
  40 V at 40 V) and is reduced when the range is made smaller. TRIG:LEVel goes to
  the offset ± 6 divisions (±0.6 V at 0.8 V full scale). TIM:RANGe outside 20 ns
  to 50 s goes to the limit. TRIG:HOLDoff below 200 ns becomes 200 ns. ACQ:COUNt
  rounds down to 8, 64 or 256 (10 gives 8, 300 gives 256). No query takes MIN or
  MAX (CHAN1:RANG? MIN is -108), so the limits come from the manuals and the
  driver sets, reads back and refuses with the value the scope chose.
- Refused with an error: TIM:DELay out of range (-222, but the delay is still set
  to the nearest limit, so the driver puts the old one back), TRIG:HOLDoff 100 s
  (-222, unchanged), WAV:POINts not in the list or 5000 (-222, unchanged),
  CHAN3:RANG with a number (-104: channels 3 and 4 take LOW or HIGH, i.e. 0.8 V or
  4 V full scale), AC coupling on channel 3 (-222), TRIG:SOURce EXTernal on the
  54601A (-222), CHAN3 as trigger source in TV mode (-222), TRIG:TVMode VERT on
  the 54601A (-141), TRIG:COUPling LFR/HFR (-141: that is TRIG:REJect LF/HF).
- A measurement, DIG or WAV:PREamble? on a channel that is off, or MEAS:SOURce
  pointing at one, gives -221 or -222 and no reply, so the driver checks
  STAT? CHAN<n> first. A measurement the scope cannot make returns 9.9E+37.
- DIG with several channels: CHAN1,CHAN2 and CHAN1,CHAN2,CHAN3 work. DIG keeps the
  scope busy; *OPC? sent after it answers when it is done. Times on the bench:
  0.26 s at 1 ms full scale, 0.34 s at 1 µs, 2.2 s at 1 s, 5.7 s at 5 s, 64 s for
  256 averages at 1 ms (0.25 s per acquisition). Averaging takes longer the more
  channels are on (not the more are digitized): per acquisition at 1 ms full
  scale 0.25 s with one channel, 0.43 s with two, 1.16 s with four. The driver works out a wait from
  the timebase, delay, holdoff, averages and trigger mode; a DIG in normal or
  single trigger mode with no trigger never ends: a device clear stops it within
  30 ms and leaves no error.
- Waveforms: WAV:FORMat BYTE gives a #800004000 block (4000 points in 0.33 s
  through the AR488), then a line feed; 0 V reads 128. From 10 ms/div on the scope
  sends at most 2000 points, and 1000 when channels 1 and 2 are both on (channels
  3 and 4 make no difference), whatever WAV:POINts asked; WAV:POINts? and the
  preamble then say so. WAV:YREFerence? answers 127 where the
  preamble says 128 (the data agree with 128), so the driver scales with the
  preamble. In WORD format the bytes come most significant first although
  WAV:BYTeorder? says LSBF; the driver uses BYTE. ASCii data also come as a block.
- ROLL mode switches channels 3 and 4 off, and VIEW CHAN3 is then refused
  (-222); they stay off when the timebase goes back to normal. The manual does
  not say so.
- With channel 3 or 4 or LINE as the trigger source TRIG:MODE TV is refused
  (-222), and in TV mode TRIG:SOUR CHAN3 or LINE is refused.
- In ROLL mode DIG gave no error (the manual says "Settings conflict"); the driver
  still digitizes only in NORMal timebase mode, as the manual asks.
- Text: SYST:DSP puts a message on the advisory line at the bottom of the screen
  for 2 to 4 s, 62 characters at most. DISP:ROW (1-20), DISP:COLumn and DISP:LINE
  write text that stays until DISP:TEXT BLANk; 63 characters fit on a row (the
  manual says columns 0 to 63), row 20 is where the advisory line shows, and after
  DISP:LINE the row moves on by one (20 wraps to 1) and the column goes to 0.
- *RST sets every channel's probe factor to X1, and the 54601A cannot tell which
  probe is fitted: the device entry's probe_ch1 to probe_ch4 are set after each
  reset. With X10 and a 5 V square wave the readings were 5.1 V, autoscale kept X10.
- A 54600A (firmware 2.2, *OPT? "1", a Test Automation Module) through the same
  AR488 behaved the same in every command, with these differences: SYST:SET? gives
  121 bytes; the external trigger level goes to ±18 V, beyond that it is set to
  ±18 V without an error, and it rounds to 1 mV; TRIG:MODE TV with EXT as the
  source, and TRIG:SOUR EXT in TV mode, give -222. Once, in auto-level mode with
  nothing on EXT, a level of 1.2345 read back as 0; it did not happen again.
- A 54602B (firmware A.01.35, *OPT? "1,A.01.35") at GPIB address 11 behaved the
  same, except: WAV:POINts takes at most 2000 (2500 and more give -222), and at
  most 1000 while channels 1 and 2 are both on, at any timebase (the A models take
  the number and send fewer); WAV:POINts is refused (-222) while WAV:SOURce is a
  channel that is off, and in roll mode; MEAS:ALL?
  sends 17 values, the 14 above in the same order and then 3 that the manual does
  not name (9.9E+37 on a square wave; MEAS:VAMP?, OVER?, PRES?, PHAS? and DEL? are
  unknown headers on it too); a measurement whose signal goes off the top of the
  screen gives 9.9E+37 where the A models gave a value; SYST:SET? gives 173 bytes.
  The Programmer's Guide 54600-97032 covers the B models under the same numbers.
  In 2 of 5 full runs of the bench script one setting (a trigger source, once a
  digitize) ended with -410 (query interrupted) in the queue; it did not happen
  in 6 runs of the same steps alone nor in 2 more full runs with the bus logged.
- *TST? answers +0 after 0.25 s. *LRN? and SYST:SET? give a 129-byte block.
  :AUToscale with no signal changes nothing and logs no error.
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass

from benchloom import CommandError, Param, ScpiDevice, command
from benchloom.scpi import ScpiSimulator, SimError, sim_bool, sim_number
from benchloom.transports import PrologixTransport, SerialTransport, read_line_within


@dataclass(frozen=True)
class Ratings:
    channels: int
    trigger_sources: tuple[str, ...]
    tv_modes: tuple[str, ...]
    max_points: int = 4000  # WAV:POINts; the 54602B (firmware A.01.35) takes 2000
    max_points_ch12: int | None = None  # ... and 1000 with channels 1 and 2 both on


# Programmer's Guide, chapter 8: TRIGger:SOURce and TRIGger:TVMode per model
MODELS = {
    "54600A": Ratings(2, ("CH1", "CH2", "EXT", "LINE"), ("FIELD1", "FIELD2", "LINE")),
    "54601A": Ratings(4, ("CH1", "CH2", "CH3", "CH4", "LINE"), ("FIELD1", "FIELD2", "LINE")),
    "54602A": Ratings(4, ("CH1", "CH2", "CH3", "CH4", "LINE"),
                      ("FIELD1", "FIELD2", "LINE", "VERT")),
    # the guide (54600-97032) covers the B models under the same numbers
    "54602B": Ratings(4, ("CH1", "CH2", "CH3", "CH4", "LINE"),
                      ("FIELD1", "FIELD2", "LINE", "VERT"), max_points=2000,
                      max_points_ch12=1000),
}
INFINITE = 9.9e37  # "returned when a measurement cannot be made" (chapter 5)
DIVISIONS = 8  # vertical; the range is full scale (8 divisions)
TIME_DIVISIONS = 10
MIN_RANGE, MAX_RANGE = 0.016, 40.0  # 2 mV/div to 5 V/div (User Guide), times the probe
SMALL_RANGES = {"LOW": 0.8, "HIGH": 4.0}  # channels 3 and 4: 0.1 and 0.5 V/div
MIN_TIMEBASE, MAX_TIMEBASE = 2e-9, 5.0  # s/div: TIMebase:RANGe 20 ns to 50 s (54600/01/02)
MIN_HOLDOFF = 200e-9
EXT_LEVEL = 18.0  # the 54600A's external trigger: ±18 V, beyond that clamped (bench)
LEVEL_DIVISIONS = 6  # the trigger level goes to offset ± 6 divisions (bench)
PROBES = (1, 10, 100)
POINTS = (100, 200, 250, 400, 500, 800, 1000, 2000, 4000)  # 5000: 54615/16 only
AVERAGES = (8, 64, 256)
TRIGGER_MODES = {"auto_level": "AUTL", "auto": "AUTO", "normal": "NORM", "single": "SING",
                 "tv": "TV"}
TIMEBASE_MODES = {"normal": "NORM", "delayed": "DEL", "xy": "XY", "roll": "ROLL"}
ACQUIRE_MODES = {"normal": "NORM", "average": "AVER", "peak": "PEAK"}
MATH = {"off": "OFF", "plus": "PLUS", "subtract": "SUBT"}
SOURCE_HEADERS = {"CH1": "CHAN1", "CH2": "CHAN2", "CH3": "CHAN3", "CH4": "CHAN4",
                  "EXT": "EXT", "LINE": "LINE"}
# MEASure queries the scope answered on the bench, and the order of MEAS:ALL?
MEASUREMENTS = {
    "frequency": "FREQ", "period": "PER", "pulse_width": "PWID",
    "negative_width": "NWID", "rise_time": "RISE", "fall_time": "FALL", "vpp": "VPP",
    "duty_cycle": "DUTY", "vrms": "VRMS", "vmax": "VMAX", "vmin": "VMIN", "vtop": "VTOP",
    "vbase": "VBAS", "vaverage": "VAV",
}
# Standard meanings (IEEE 488.2 / SCPI) of the error numbers SYST:ERR? gives
ERRORS = {
    -100: "command error", -104: "data type error", -108: "parameter not allowed",
    -109: "missing parameter", -113: "undefined header", -141: "invalid character data",
    -200: "execution error", -221: "settings conflict", -222: "data out of range",
    -224: "illegal parameter value", -310: "system error", -350: "queue overflow",
    -400: "query error", -410: "query interrupted", -420: "query unterminated",
}
SEQUENCE_RESULTS = {0: "pass", 1: "fail_min", 2: "fail_max", 3: "fail_both"}
TEST_AUTOMATION = 1  # first field of *OPT?: 0 basic interface, 1 test automation, 2 storage
# a DIG on the bench: 0.25 s per acquisition at fast timebases, 2.2 s at 1 s full
# scale; the driver allows 0.5 s plus 2.5 times the full scale per acquisition.
# Averaging: 0.25 s per acquisition and channel on, so 0.35 s is allowed
DIG_OVERHEAD, DIG_PER_SCREEN, AVERAGE_PER_CHANNEL = 0.5, 2.5, 0.35
DIG_MARGIN = 3.0
TRIGGER_WAIT = 10.0  # extra seconds for a trigger in normal or single mode (setting)
AUTOSCALE_WAIT = 15.0
SELF_TEST_WAIT = 30.0


def _meaning(code: int) -> str:
    text = ERRORS.get(code)
    return f"{code:+d} ({text})" if text else f"{code:+d}"


TEXT_ROWS, TEXT_COLUMNS = 20, 63  # DISP:ROW 1-20; 63 characters seen on a row
MESSAGE_LENGTH = 62  # SYST:DSP: 62 characters seen, shown for 2 to 4 s


def _quoted(text: str) -> str:
    return '"' + text.replace('"', "").replace("'", "") + '"'


def _block(data: bytes) -> bytes:
    """The data of an IEEE 488.2 definite-length block (#<n><length><data>)."""
    if len(data) < 2 or data[:1] != b"#" or not data[1:2].isdigit() or data[1:2] == b"0":
        raise CommandError(f"expected a #-block from the scope, got {data[:12]!r}")
    digits = int(data[1:2])
    length = int(data[2:2 + digits])
    body = data[2 + digits:2 + digits + length]
    if len(body) != length:
        raise CommandError(f"the scope announced {length} bytes and sent {len(body)}")
    return body


class HP54600(ScpiDevice):
    MODELS = MODELS
    model = "54601A"  # the plugin's [[device.model]] entries pick the others

    # --- life of the device ---------------------------------------------------------
    def connect(self) -> None:
        # end a DIG another program may have left waiting, then clear old errors
        self.transport.device_clear()
        self.transport.write("*CLS")
        identity = self.transport.query("*IDN?")
        match = re.search(r",\s*(5460\d[A-Z]?)\s*,", identity)
        if not match:
            raise CommandError(f"this is not an HP 54600-series scope: *IDN? answered "
                               f"{identity!r}")
        if match.group(1) != self.model:
            raise CommandError(f"this is a {match.group(1)}, not a {self.model}: pick the "
                               f"device type for the {match.group(1)}")
        options = self.transport.query("*OPT?").split(",")
        try:
            self.module = int(float(options[0]))
        except ValueError:
            self.module = -1
        self.transport.write("*RST")
        self.check_errors()
        self._apply_probes()

    def _apply_probes(self) -> None:
        """Set the probe factors of the device entry (probe_ch1 ...): *RST sets every
        channel to X1, and the scope cannot tell which probe is fitted."""
        commands = []
        for channel in range(1, 5):
            factor = self.settings.get(f"probe_ch{channel}", 1)
            try:
                factor = int(factor)
            except (TypeError, ValueError):
                factor = -1
            if factor not in PROBES:
                raise CommandError(f"probe_ch{channel} in the device entry is {factor!r}: "
                                   "the probe factor is 1, 10 or 100")
            if factor != 1 and channel > self.ratings.channels:
                raise CommandError(f"probe_ch{channel} in the device entry: the "
                                   f"{self.model} has no channel {channel}")
            if factor != 1:
                commands.append(f":CHAN{channel}:PROB X{factor}")
        if commands:
            self._set(*commands)

    def close(self) -> None:
        # take text off the screen, give the front panel back, and let it run again
        self.transport.write(':SYST:DSP ""')
        self.transport.write(":DISP:TEXT BLAN")
        self.transport.write(":SYST:LOCK OFF")
        if not self.settings.get("leave_stopped", False):
            self.transport.write(":RUN")

    def identify(self) -> str:
        mode = self.transport.query(":TRIG:MODE?").strip()
        name = next((k for k, v in TRIGGER_MODES.items() if v == mode), mode)
        return f"{self.model}: {self.get_timebase():g} s/div, trigger {name}"

    # --- talking to the scope ---------------------------------------------------------
    def _errors(self) -> list[int]:
        found = []
        for _ in range(31):
            reply = self.transport.query(":SYST:ERR?").strip()
            try:
                code = int(float(reply.split(",", 1)[0]))
            except ValueError:
                raise CommandError(f"unexpected reply to SYST:ERR?: {reply!r}") from None
            if code == 0:
                break
            found.append(code)
        return found

    def check_errors(self) -> None:
        """Read the whole error queue; fail with every error in it."""
        if not self.settings.get("check_errors", True):
            return
        found = self._errors()
        if found:
            raise CommandError("the scope reported: " + ", ".join(map(_meaning, found)))

    def _set(self, *commands: str) -> None:
        for text in commands:
            self.transport.write(text)
        self.check_errors()

    @command("Read the next error of the scope's queue, with its standard meaning "
             "('+0' when there is none)")
    def get_error(self) -> str:
        reply = self.transport.query(":SYST:ERR?").strip()
        try:
            code = int(float(reply))
        except ValueError:
            return reply
        return "+0" if code == 0 else _meaning(code)

    @command("Reset the scope (*RST): channel 1 on at 0.8 V full scale, 100 µs/div, "
             "auto-level trigger on channel 1; then the probe factors of the device entry")
    def reset(self) -> None:
        self._set("*RST")
        self._apply_probes()

    def _channel(self, channel: int) -> int:
        channel = int(channel)
        if not 1 <= channel <= self.ratings.channels:
            raise CommandError(f"the {self.model} has channels 1 to {self.ratings.channels}")
        return channel

    def _full_channel(self, channel: int, what: str) -> int:
        channel = self._channel(channel)
        if channel > 2:
            raise CommandError(f"{what} is only on channels 1 and 2")
        return channel

    def _probe(self, channel: int) -> int:
        return int(self.transport.query(f":CHAN{channel}:PROB?").strip().lstrip("X"))

    def _is_on(self, channel: int) -> bool:
        return self.transport.query(f":STAT? CHAN{channel}").strip() == "ON"

    def _need_on(self, channel: int) -> int:
        channel = self._channel(channel)
        if not self._is_on(channel):
            raise CommandError(f"channel {channel} is off: switch it on with "
                               "set_channel_display first")
        return channel

    # --- running ----------------------------------------------------------------------
    @command("Press Autoscale: the scope sets range, timebase and trigger for the "
             "signals it finds (nothing changes with no signal)")
    def autoscale(self) -> None:
        self.transport.write(":AUT")
        self._wait_done(AUTOSCALE_WAIT, "autoscale")
        self.check_errors()

    def _wait_done(self, seconds: float, what: str) -> None:
        self.transport.write("*OPC?")
        try:
            read_line_within(self.transport, seconds)
        except TimeoutError:
            self.transport.device_clear()  # stops a DIG (seen within 30 ms)
            self.transport.write("*CLS")
            raise CommandError(f"{what}: the scope was not done within {seconds:.0f} s "
                               "(no trigger?); stopped") from None

    @command("Start acquiring (Run)")
    def run(self) -> None:
        self._set(":RUN")

    @command("Stop acquiring (Stop)")
    def stop(self) -> None:
        self._set(":STOP")

    @command("Arm a single acquisition: trigger mode single, then Run")
    def single(self) -> None:
        self._set(":TRIG:MODE SING", ":RUN")

    @command("Has the scope triggered since the last time this was asked (TER?)")
    def triggered(self) -> bool:
        return int(float(self.transport.query(":TER?"))) == 1

    def _dig_seconds(self) -> float:
        """How long a DIG may take: acquisitions times screen time, delay and holdoff."""
        screen = self.ask_number(":TIM:RANG?")
        delay = max(self.ask_number(":TIM:DEL?"), 0.0)
        holdoff = self.ask_number(":TRIG:HOLD?")
        count, overhead = 1, DIG_OVERHEAD
        if self.transport.query(":ACQ:TYPE?").strip() == "AVER":
            count = int(self.ask_number(":ACQ:COUN?"))
            shown = sum(self._is_on(c) for c in range(1, self.ratings.channels + 1))
            overhead = AVERAGE_PER_CHANNEL * max(shown, 1)
        seconds = count * (overhead + DIG_PER_SCREEN * screen + delay + holdoff)
        if self.transport.query(":TRIG:MODE?").strip() in ("NORM", "SING", "TV"):
            seconds += float(self.settings.get("trigger_timeout", TRIGGER_WAIT))
        return seconds + DIG_MARGIN

    def _need_normal_timebase(self) -> None:
        mode = self.transport.query(":TIM:MODE?").strip()
        if mode != "NORM":
            raise CommandError(f"the timebase is in {mode} mode: the scope digitizes only "
                               "in normal mode (set_timebase_mode normal)")

    def _digitize(self, channels: list[int]) -> None:
        self._need_normal_timebase()
        seconds = self._dig_seconds()
        self.transport.write(":DIG " + ",".join(f"CHAN{c}" for c in channels))
        self._wait_done(seconds, "digitize")
        self.check_errors()

    @command("Acquire once on the channels that are on (DIG) and stop, with the "
             "acquisition settings (averages, peak detect); measurements and waveforms "
             "then use this data. Waits as long as the timebase and averaging need")
    def digitize(self) -> None:
        shown = [c for c in range(1, self.ratings.channels + 1) if self._is_on(c)]
        if not shown:
            raise CommandError("all channels are off")
        self._digitize(shown)

    # --- channels -----------------------------------------------------------------------
    @command("Switch a channel's trace on or off (VIEW / BLANk)",
             params={"channel": Param(min=1, max="channels")})
    def set_channel_display(self, channel: int, on: bool) -> None:
        channel = self._channel(channel)
        if on and channel > 2 and self.transport.query(":TIM:MODE?").strip() == "ROLL":
            raise CommandError(f"channel {channel} cannot be on in roll mode (the scope "
                               "switches channels 3 and 4 off there)")
        self._set(f":{'VIEW' if on else 'BLAN'} CHAN{channel}")

    @command("Is a channel's trace on?", params={"channel": Param(min=1, max="channels")})
    def channel_on(self, channel: int) -> bool:
        return self._is_on(self._channel(channel))

    @command("Full-scale vertical range (8 divisions) in volts at the probe tip. Channels "
             "1 and 2: 16 mV to 40 V times the probe factor, any value in between. "
             "Channels 3 and 4 (54601A/54602A): 0.8 V or 4 V times the probe factor",
             params={"channel": Param(min=1, max="channels"), "volts": Param(unit="V")})
    def set_range(self, channel: int, volts: float) -> None:
        channel = self._channel(channel)
        probe = self._probe(channel)
        if channel > 2:
            for name, full in SMALL_RANGES.items():
                if math.isclose(volts, full * probe, rel_tol=0.01):
                    self._set(f":CHAN{channel}:RANG {name}")
                    return
            raise CommandError(f"channel {channel} has two ranges: {0.8 * probe:g} V and "
                               f"{4 * probe:g} V full scale (probe X{probe})")
        low, high = MIN_RANGE * probe, MAX_RANGE * probe
        if not low * 0.999 <= volts <= high * 1.001:
            raise CommandError(f"channel {channel} goes from {low:g} to {high:g} V full "
                               f"scale (probe X{probe})")
        self._set(f":CHAN{channel}:RANG {volts:.6G}")

    @command("Read the full-scale vertical range of a channel", unit="V",
             params={"channel": Param(min=1, max="channels")})
    def get_range(self, channel: int) -> float:
        channel = self._channel(channel)
        reply = self.transport.query(f":CHAN{channel}:RANG?").strip()
        if reply in SMALL_RANGES:
            return SMALL_RANGES[reply] * self._probe(channel)
        try:
            return float(reply)
        except ValueError:
            raise CommandError(f"CHAN{channel}:RANG? returned {reply!r}") from None

    @command("Volts per division (the full-scale range / 8); see set_range",
             params={"channel": Param(min=1, max="channels"), "volts": Param(unit="V")})
    def set_volts_per_div(self, channel: int, volts: float) -> None:
        self.set_range(channel, volts * DIVISIONS)

    @command("Read volts per division of a channel", unit="V",
             params={"channel": Param(min=1, max="channels")})
    def get_volts_per_div(self, channel: int) -> float:
        return self.get_range(channel) / DIVISIONS

    @command("The voltage at the centre of the screen. The scope's limit depends on the "
             "range; a value beyond it is refused with the limit",
             params={"channel": Param(min=1, max="channels"), "volts": Param(unit="V")})
    def set_offset(self, channel: int, volts: float) -> None:
        channel = self._channel(channel)
        old = self.ask_number(f":CHAN{channel}:OFFS?")
        self._set(f":CHAN{channel}:OFFS {volts:.6G}")
        got = self.ask_number(f":CHAN{channel}:OFFS?")
        step = self.get_range(channel) / DIVISIONS * 0.02
        if abs(got - volts) > step + 1e-9:
            self._set(f":CHAN{channel}:OFFS {old:.6G}")
            raise CommandError(f"channel {channel} takes an offset up to ±{abs(got):g} V "
                               "at this range")

    @command("Read the offset of a channel", unit="V",
             params={"channel": Param(min=1, max="channels")})
    def get_offset(self, channel: int) -> float:
        return self.ask_number(f":CHAN{self._channel(channel)}:OFFS?")

    @command("Input coupling: AC, DC or GND (channels 3 and 4: DC or GND)",
             params={"channel": Param(min=1, max="channels"),
                     "coupling": Param(choices=("AC", "DC", "GND"))})
    def set_coupling(self, channel: int, coupling: str) -> None:
        channel = self._channel(channel)
        coupling = coupling.upper()
        if coupling not in ("AC", "DC", "GND") or (channel > 2 and coupling == "AC"):
            raise CommandError(f"channel {channel} takes "
                               f"{'DC or GND' if channel > 2 else 'AC, DC or GND'}")
        self._set(f":CHAN{channel}:COUP {coupling}")

    @command("Probe attenuation 1, 10 or 100; ranges, offsets and readings are at the "
             "probe tip. The device entry's probe settings set it at the start", params={"channel": Param(min=1, max="channels"),
                                  "factor": Param(choices=PROBES)})
    def set_probe(self, channel: int, factor: int) -> None:
        channel = self._channel(channel)
        if int(factor) not in PROBES:
            raise CommandError("the probe factor is 1, 10 or 100")
        self._set(f":CHAN{channel}:PROB X{int(factor)}")

    @command("20 MHz bandwidth limit of channel 1 or 2",
             params={"channel": Param(min=1, max=2)})
    def set_bandwidth_limit(self, channel: int, on: bool) -> None:
        channel = self._full_channel(channel, "the bandwidth limit")
        self._set(f":CHAN{channel}:BWL {'ON' if on else 'OFF'}")

    @command("Show channel 1 or 2 upside down", params={"channel": Param(min=1, max=2)})
    def set_invert(self, channel: int, on: bool) -> None:
        channel = self._full_channel(channel, "inverting")
        self._set(f":CHAN{channel}:INV {'ON' if on else 'OFF'}")

    @command("Math trace: off, plus (channel 1 + channel 2) or subtract (1 - 2)",
             params={"function": Param(choices=tuple(MATH))})
    def set_math(self, function: str) -> None:
        if function not in MATH:
            raise CommandError(f"math is {', '.join(MATH)}")
        self._set(f":CHAN:MATH {MATH[function]}")

    # --- timebase -----------------------------------------------------------------------
    @command("Seconds per division, 2 ns to 5 s (the scope keeps values between the "
             "1-2-5 steps too)", params={"seconds": Param(unit="s/div")})
    def set_timebase(self, seconds: float) -> None:
        if not MIN_TIMEBASE * 0.999 <= seconds <= MAX_TIMEBASE * 1.001:
            raise CommandError(f"the timebase goes from {MIN_TIMEBASE:g} to "
                               f"{MAX_TIMEBASE:g} s/div")
        self._set(f":TIM:RANG {seconds * TIME_DIVISIONS:.6G}")

    @command("Read the timebase", unit="s/div")
    def get_timebase(self) -> float:
        return self.ask_number(":TIM:RANG?") / TIME_DIVISIONS

    @command("Time from the trigger to the reference point (left edge or centre); "
             "negative shows more before the trigger. The limits depend on the timebase; "
             "a value beyond them is refused with the limit", params={"seconds": Param(unit="s")})
    def set_delay(self, seconds: float) -> None:
        old = self.ask_number(":TIM:DEL?")
        self.transport.write(f":TIM:DEL {seconds:.6G}")
        found = self._errors()
        if found:
            got = self.ask_number(":TIM:DEL?")
            self._set(f":TIM:DEL {old:.6G}")  # out of range still moves it to the limit
            limit = f" (the scope went to {got:g} s)" if -222 in found else ""
            raise CommandError(f"delay {seconds:g} s: the scope reported "
                               f"{', '.join(map(_meaning, found))}{limit}")

    @command("Read the delay", unit="s")
    def get_delay(self) -> float:
        return self.ask_number(":TIM:DEL?")

    @command("Where the delay is measured to: left edge or centre of the screen",
             params={"where": Param(choices=("left", "center"))})
    def set_reference(self, where: str) -> None:
        if where not in ("left", "center"):
            raise CommandError("the reference is left or center")
        self._set(f":TIM:REF {'LEFT' if where == 'left' else 'CENT'}")

    @command("Timebase mode: normal, delayed (zoomed second sweep), xy or roll. Waveforms "
             "and measurements need normal; roll switches channels 3 and 4 off, and they "
             "stay off afterwards",
             params={"mode": Param(choices=tuple(TIMEBASE_MODES))})
    def set_timebase_mode(self, mode: str) -> None:
        if mode not in TIMEBASE_MODES:
            raise CommandError(f"the timebase mode is {', '.join(TIMEBASE_MODES)}")
        self._set(f":TIM:MODE {TIMEBASE_MODES[mode]}")

    # --- trigger ------------------------------------------------------------------------
    @command("Edge trigger on a source (CH1-CH4 on the 54601A/02A, EXT on the 54600A, "
             "LINE) and slope",
             params={"source": Param(choices=tuple(SOURCE_HEADERS)),
                     "slope": Param(choices=("rising", "falling"))})
    def set_trigger(self, source: str, slope: str = "rising") -> None:
        source = source.upper()
        if source not in self.ratings.trigger_sources:
            raise CommandError(f"the {self.model} triggers on "
                               f"{', '.join(self.ratings.trigger_sources)}")
        if slope not in ("rising", "falling"):
            raise CommandError("the slope is rising or falling")
        if source not in ("CH1", "CH2") and self._trigger_mode() == "TV":
            raise CommandError("in TV trigger mode the scope triggers on CH1 or CH2 only")
        self._set(f":TRIG:SOUR {SOURCE_HEADERS[source]}",
                  f":TRIG:SLOP {'POS' if slope == 'rising' else 'NEG'}")

    @command("Trigger level in volts; on a channel it must lie within the screen "
             "(offset ± 6 divisions)", params={"volts": Param(unit="V")})
    def set_trigger_level(self, volts: float) -> None:
        source = self.transport.query(":TRIG:SOUR?").strip()
        if source == "LINE":
            raise CommandError("the line trigger has no level")
        if source == "EXT" and abs(volts) > EXT_LEVEL:
            raise CommandError(f"the external trigger level goes from -{EXT_LEVEL:g} to "
                               f"{EXT_LEVEL:g} V")
        if source.startswith("CHAN"):
            channel = int(source[4:])
            offset = self.ask_number(f":CHAN{channel}:OFFS?")
            span = self.get_range(channel) / DIVISIONS * LEVEL_DIVISIONS
            if abs(volts - offset) > span * 1.001:
                raise CommandError(f"the trigger level on channel {channel} goes from "
                                   f"{offset - span:g} to {offset + span:g} V (offset ± 6 "
                                   "divisions)")
        self._set(f":TRIG:LEV {volts:.6G}")

    @command("Read the trigger level", unit="V")
    def get_trigger_level(self) -> float:
        return self.ask_number(":TRIG:LEV?")

    @command("Trigger mode: auto_level, auto, normal (waits for a trigger), single or tv",
             params={"mode": Param(choices=tuple(TRIGGER_MODES))})
    def set_trigger_mode(self, mode: str) -> None:
        if mode not in TRIGGER_MODES:
            raise CommandError(f"the trigger mode is {', '.join(TRIGGER_MODES)}")
        if mode == "tv":
            self._need_tv_source()
        self._set(f":TRIG:MODE {TRIGGER_MODES[mode]}")

    def _trigger_mode(self) -> str:
        return self.transport.query(":TRIG:MODE?").strip()

    def _need_tv_source(self) -> None:
        source = self.transport.query(":TRIG:SOUR?").strip()
        if source not in ("CHAN1", "CHAN2"):
            raise CommandError(f"the TV trigger works on CH1 or CH2 only (the source is "
                               f"{source}): set_trigger CH1 first")

    @command("Trigger coupling AC or DC", params={"coupling": Param(choices=("AC", "DC"))})
    def set_trigger_coupling(self, coupling: str) -> None:
        if coupling.upper() not in ("AC", "DC"):
            raise CommandError("the trigger coupling is AC or DC")
        self._set(f":TRIG:COUP {coupling.upper()}")

    @command("Trigger filter: off, LF (low frequencies rejected) or HF (high "
             "frequencies rejected), each about 50 kHz",
             params={"reject": Param(choices=("off", "LF", "HF"))})
    def set_trigger_reject(self, reject: str) -> None:
        if reject.upper() not in ("OFF", "LF", "HF"):
            raise CommandError("the trigger filter is off, LF or HF")
        self._set(f":TRIG:REJ {reject.upper()}")

    @command("Noise reject on the trigger (less sensitive)")
    def set_noise_reject(self, on: bool) -> None:
        self._set(f":TRIG:NREJ {'ON' if on else 'OFF'}")

    @command("Trigger holdoff, 200 ns to about 13 s", params={"seconds": Param(unit="s")})
    def set_holdoff(self, seconds: float) -> None:
        if seconds < MIN_HOLDOFF * 0.999:
            raise CommandError("the holdoff goes from 200 ns to about 13 s")
        self._set(f":TRIG:HOLD {seconds:.6G}")

    @command("Read the trigger holdoff", unit="s")
    def get_holdoff(self) -> float:
        return self.ask_number(":TRIG:HOLD?")

    @command("TV trigger on channel 1 or 2: field1, field2 or line (54602A also vert), "
             "sync polarity; sets trigger mode tv",
             params={"mode": Param(choices=("field1", "field2", "line", "vert")),
                     "polarity": Param(choices=("positive", "negative"))})
    def set_tv_trigger(self, mode: str = "field1", polarity: str = "negative") -> None:
        if mode.upper() not in self.ratings.tv_modes:
            raise CommandError(f"the {self.model} takes TV modes "
                               f"{', '.join(m.lower() for m in self.ratings.tv_modes)}")
        if polarity not in ("positive", "negative"):
            raise CommandError("the polarity is positive or negative")
        self._need_tv_source()
        self._set(":TRIG:MODE TV", f":TRIG:TVM {mode.upper()}",
                  f":TRIG:POL {'POS' if polarity == 'positive' else 'NEG'}")

    # --- acquisition ----------------------------------------------------------------------
    @command("Acquisition: normal, average (see set_averages) or peak (peak detect, "
             "catches 50 ns glitches)", params={"mode": Param(choices=tuple(ACQUIRE_MODES))})
    def set_acquire_mode(self, mode: str) -> None:
        if mode not in ACQUIRE_MODES:
            raise CommandError(f"the acquisition is {', '.join(ACQUIRE_MODES)}")
        self._set(f":ACQ:TYPE {ACQUIRE_MODES[mode]}")

    @command("Number of averages in average mode: 8, 64 or 256 (a digitize then takes "
             "that many acquisitions, about 0.25 s each)",
             params={"count": Param(choices=AVERAGES)})
    def set_averages(self, count: int) -> None:
        if int(count) not in AVERAGES:
            raise CommandError("the scope averages 8, 64 or 256 acquisitions")
        self._set(f":ACQ:COUN {int(count)}")

    # --- waveforms ------------------------------------------------------------------------
    def _read_block(self, channel: int) -> dict:
        self._set(f":WAV:SOUR CHAN{channel}")
        pre = self.transport.query(":WAV:PRE?").split(",")
        try:
            points = int(pre[2])
            xinc, xorig, xref = float(pre[4]), float(pre[5]), float(pre[6])
            yinc, yorig, yref = float(pre[7]), float(pre[8]), float(pre[9])
        except (IndexError, ValueError):
            raise CommandError(f"unexpected waveform preamble: {','.join(pre)!r}") from None
        self.transport.write(":WAV:DATA?")
        data = self._read_reply_block()
        if len(data) != points:
            raise CommandError(f"the preamble says {points} points, the scope sent "
                               f"{len(data)}")
        return {"time": [(i - xref) * xinc + xorig for i in range(points)],
                "volts": [(b - yref) * yinc + yorig for b in data]}

    def _read_reply_block(self) -> bytes:
        """Read a #-block reply and the line feed after it. Over a Prologix or AR488
        the adapter is asked to read once (++read); reading the header and the data
        separately would ask the scope twice."""
        transport = self.transport
        read = transport.read_raw
        if isinstance(transport, PrologixTransport):
            transport._read_command()  # the whole reply comes, up to EOI
            read = lambda size: SerialTransport.read_raw(transport, size)  # noqa: E731
        head = read(2)
        if head[:1] != b"#" or not head[1:2].isdigit() or head[1:2] == b"0":
            raise CommandError(f"expected a #-block from the scope, got {head!r}")
        head += read(int(head[1:2]))
        length = int(head[2:])
        raw = head + read(length + 1)  # and the line feed
        return _block(raw)

    def _set_points(self, points: int | None, channel: int) -> None:
        """Pick the source first: the 54602B refuses WAV:POINts while the source is off."""
        most = self.ratings.max_points
        if self.ratings.max_points_ch12 and self._is_on(1) and self._is_on(2):
            if points is not None and int(points) > self.ratings.max_points_ch12 and                     int(points) <= most:
                raise CommandError(f"the {self.model} sends at most "
                                   f"{self.ratings.max_points_ch12} points while channels 1 "
                                   "and 2 are both on")
            most = self.ratings.max_points_ch12
        points = most if points is None else int(points)
        allowed = [p for p in POINTS if p <= self.ratings.max_points]
        if points not in allowed:
            raise CommandError(f"the {self.model} sends {', '.join(map(str, allowed))} points")
        self._set(f":WAV:SOUR CHAN{channel}", ":WAV:FORM BYTE", f":WAV:POIN {points}")

    @command("Acquire once (DIG) and read a channel's waveform: {time = {...}, volts = "
             "{...}}; 100 to 4000 points, as many as the scope takes when left out (the "
             "54602B takes 2000, 1000 with channels 1 and 2 both on; from 10 ms/div the A "
             "models send at most 2000, or 1000 with channels 1 and 2 both on)",
             params={"channel": Param(min=1, max="channels"), "points": Param(choices=POINTS)})
    def read_waveform(self, channel: int, points: int | None = None) -> dict:
        channel = self._need_on(channel)
        self._need_normal_timebase()  # before WAV:POINts, which the 54602B refuses in roll
        self._set_points(points, channel)
        self._digitize([channel])
        return self._read_block(channel)

    @command("Acquire once and read the waveforms of the channels that are on: {CH1 = "
             "{time = {...}, volts = {...}}, ...}, for save_waveform")
    def capture(self) -> dict:
        shown = [c for c in range(1, self.ratings.channels + 1) if self._is_on(c)]
        if not shown:
            raise CommandError("all channels are off")
        self._need_normal_timebase()
        self._set_points(None, shown[0])
        self._digitize(shown)
        return {f"CH{c}": self._read_block(c) for c in shown}

    # --- measurements ---------------------------------------------------------------------
    def _measure(self, channel: int, query: str, what: str) -> float:
        channel = self._need_on(channel)
        self._set(f":MEAS:SOUR CHAN{channel}")
        self._digitize([channel])
        value = self.ask_number(query)
        if abs(value) >= INFINITE * 0.99:
            raise CommandError(f"the scope cannot measure the {what} of channel {channel} "
                               "(no signal, no edges on screen, or the signal goes off "
                               "the screen?)")
        return value

    def _by_name(name: str, doc: str, unit: str):
        def method(self, channel: int) -> float:
            return self._measure(channel, f":MEAS:{MEASUREMENTS[name]}?",
                                 name.replace("_", " "))
        method.__name__ = f"measure_{name}"
        return command(doc + "; acquires once first (DIG)", unit=unit,
                       params={"channel": Param(min=1, max="channels")})(method)

    measure_frequency = _by_name("frequency", "Frequency of the first full period on screen", "Hz")
    measure_period = _by_name("period", "Period of the first full period on screen", "s")
    measure_pulse_width = _by_name("pulse_width", "Width of the first positive pulse", "s")
    measure_negative_width = _by_name("negative_width", "Width of the first negative pulse",
                                      "s")
    measure_rise_time = _by_name("rise_time", "Rise time, 10 to 90 %", "s")
    measure_fall_time = _by_name("fall_time", "Fall time, 90 to 10 %", "s")
    measure_vpp = _by_name("vpp", "Peak-to-peak voltage", "V")
    measure_duty_cycle = _by_name("duty_cycle", "Duty cycle (positive width / period), as "
                                  "the scope reports it", "")
    measure_vrms = _by_name("vrms", "RMS voltage (AC + DC) over the screen", "V")
    measure_vmax = _by_name("vmax", "Highest voltage", "V")
    measure_vmin = _by_name("vmin", "Lowest voltage", "V")
    measure_vtop = _by_name("vtop", "Voltage of the top of a pulse (its flat part)", "V")
    measure_vbase = _by_name("vbase", "Voltage of the base of a pulse", "V")
    measure_vaverage = _by_name("vaverage", "Average voltage over the screen", "V")
    del _by_name

    @command("All 14 measurements at once (MEAS:ALL?): {frequency = ..., period = ..., "
             "...}; one the scope cannot make is left out. The 54602B sends 3 more values, "
             "which the manual does not name; they are left out",
             params={"channel": Param(min=1, max="channels")})
    def measure_all(self, channel: int) -> dict:
        channel = self._need_on(channel)
        self._set(f":MEAS:SOUR CHAN{channel}")
        self._digitize([channel])
        values = [float(v) for v in self.transport.query(":MEAS:ALL?").split(",")]
        if len(values) < len(MEASUREMENTS):
            raise CommandError(f"MEAS:ALL? gave {len(values)} values, expected "
                               f"{len(MEASUREMENTS)}")
        return {name: value for name, value in zip(MEASUREMENTS, values)
                if abs(value) < INFINITE * 0.99}

    @command("Voltage of a channel at a time from the trigger (MEAS:VTIMe?)", unit="V",
             params={"channel": Param(min=1, max="channels"), "seconds": Param(unit="s")})
    def voltage_at(self, channel: int, seconds: float) -> float:
        return self._measure(channel, f":MEAS:VTIM? {seconds:.6G}", "voltage at that time")

    @command("Time from the trigger at which a channel crosses a voltage (MEAS:TVOLt?): "
             "the given crossing (1, 2, ...) on the rising or falling edge, counted from "
             "the left edge of the screen", unit="s",
             params={"channel": Param(min=1, max="channels"), "volts": Param(unit="V"),
                     "slope": Param(choices=("rising", "falling")),
                     "occurrence": Param(min=1, max=100)})
    def time_at(self, channel: int, volts: float, slope: str = "rising",
                occurrence: int = 1) -> float:
        if slope not in ("rising", "falling"):
            raise CommandError("the slope is rising or falling")
        sign = "+" if slope == "rising" else "-"
        return self._measure(channel, f":MEAS:TVOL? {volts:.6G},{sign}{int(occurrence)}",
                             "time of that crossing")

    # --- display and system ---------------------------------------------------------------
    @staticmethod
    def _text(text: str, room: int) -> str:
        text = str(text)
        if any(not " " <= c <= "~" for c in text):
            raise CommandError("the scope shows printable ASCII characters only")
        if len(text) > room:
            raise CommandError(f"{len(text)} characters do not fit: there is room for "
                               f"{room} here")
        return _quoted(text)

    @command("Write text on the screen at a row (1 at the top to 20, the bottom line, "
             "where the scope's own messages also appear) and column (0 to 62); it stays "
             "until display_normal or the end of the test. 63 characters fit on a row",
             params={"row": Param(min=1, max=TEXT_ROWS),
                     "column": Param(min=0, max=TEXT_COLUMNS - 1)})
    def display_text(self, text: str, row: int = 1, column: int = 0) -> None:
        row, column = int(row), int(column)
        if not 1 <= row <= TEXT_ROWS:
            raise CommandError(f"the row is 1 to {TEXT_ROWS}")
        if not 0 <= column < TEXT_COLUMNS:
            raise CommandError(f"the column is 0 to {TEXT_COLUMNS - 1}")
        self._set(f":DISP:ROW {row}", f":DISP:COL {column}",
                  f":DISP:LINE {self._text(text, TEXT_COLUMNS - column)}")

    @command("Show a short message on the advisory line at the bottom of the screen "
             "(SYST:DSP); the scope clears it after 2 to 4 s. Up to 62 characters")
    def show_message(self, text: str) -> None:
        self._set(f":SYST:DSP {self._text(text, MESSAGE_LENGTH)}")

    @command("Clear text written with display_text and show_message")
    def display_normal(self) -> None:
        self._set(':SYST:DSP ""', ":DISP:TEXT BLAN")

    @command("Lock the front panel (or unlock it) while a test runs")
    def set_front_panel_lock(self, on: bool) -> None:
        self._set(f":SYST:LOCK {'ON' if on else 'OFF'}")

    @command("Run the self-test (*TST?); true when it passes")
    def self_test(self) -> bool:
        self.transport.write("*TST?")
        return int(float(read_line_within(self.transport, SELF_TEST_WAIT))) == 0

    @command("Read the whole front-panel setup (the learn string) as hex, for set_setup")
    def get_setup(self) -> str:
        self.transport.write(":SYST:SET?")
        return self._read_reply_block().hex()

    @command("Restore a front-panel setup read with get_setup")
    def set_setup(self, setup: str) -> None:
        try:
            data = bytes.fromhex(setup)
        except ValueError:
            raise CommandError("the setup is a hex string from get_setup") from None
        text = f":SYST:SET #8{len(data):08d}" + data.decode("latin-1")
        write_long = getattr(self.transport, "write_long", self.transport.write)
        write_long(text)
        self.check_errors()

    # --- Test Automation Module (54655A/56A) ----------------------------------------------
    def _need_sequencer(self) -> None:
        if getattr(self, "module", -1) != TEST_AUTOMATION:
            raise CommandError("this needs a 54655A or 54656A Test Automation Module")

    @command("Mask test of the current sequence step (SEQ:TEST?, Test Automation Module): "
             "pass, fail_min, fail_max or fail_both")
    def mask_test(self) -> str:
        self._need_sequencer()
        code = int(float(self.transport.query(":SEQ:TEST?")))
        return SEQUENCE_RESULTS.get(code, str(code))

    @command("Read the current test sequence step (1 to 100)")
    def get_sequence_step(self) -> int:
        self._need_sequencer()
        return int(float(self.transport.query(":SEQ:STEP?")))

    @command("Go to a test sequence step (1 to 100)", params={"step": Param(min=1, max=100)})
    def set_sequence_step(self, step: int) -> None:
        self._need_sequencer()
        self._set(f":SEQ:STEP {int(step)}")

    @command("Go to the next sequence step, by the branching of the current one")
    def sequence_next(self) -> None:
        self._need_sequencer()
        self._set(":SEQ:NEXT")

    @command("Go back to the step before")
    def sequence_previous(self) -> None:
        self._need_sequencer()
        self._set(":SEQ:PREV")

    @command("Go back to step 1")
    def sequence_reset(self) -> None:
        self._need_sequencer()
        self._set(":SEQ:RES")


class HP54600Sim(ScpiSimulator):
    """A 54601A with a 54655A Test Automation Module, as seen on the bench, with a
    1 kHz sine of 0.6 Vpp on channel 1 and nothing on the other channels (they read
    0 V, and measurements of time on them give 9.9E+37).

    Like the scope it answers SYST:ERR? with a bare number and sends no reply to a
    query it does not know or cannot answer.
    """

    MODELS = MODELS
    model = "54601A"
    SIGNAL_HZ, SIGNAL_PEAK = 1000.0, 0.3
    SETUP_SIZE = 129

    def __init__(self, **options):
        super().__init__(**options)
        version = {"54600A": "2.2", "54602B": "A.01.35"}.get(self.model, "3.2")
        self.identity = f"HEWLETT-PACKARD,{self.model},0,{version}"
        self.options = {"54600A": "1", "54602B": f"1,{version}"}.get(self.model, "1,2.0")
        self.text = ""
        self.screen: dict[int, str] = {}  # row: text written with DISP:LINE
        self.row, self.column = 1, 0
        self.locked = False
        self.sequence_step = 1
        self.digitized: set[int] = set()
        self.digitize_count = 0

    @property
    def channels(self) -> int:
        return MODELS[self.model].channels

    def reset(self) -> None:
        self.shown = {1: True, 2: False, 3: False, 4: False}
        self.ranges = {1: 0.8, 2: 0.8, 3: "LOW", 4: "LOW"}
        self.offsets = {c: 0.0 for c in range(1, 5)}
        self.coupling = {c: "DC" for c in range(1, 5)}
        self.probe = {c: 1 for c in range(1, 5)}
        self.bwlimit = {1: False, 2: False}
        self.invert = {1: False, 2: False}
        self.math = "OFF"
        self.timebase = {"RANG": 1e-3, "DEL": 0.0, "REF": "CENT", "MODE": "NORM"}
        self.trigger = {"MODE": "AUTL", "SOUR": "CHAN1", "LEV": 0.0, "SLOP": "POS",
                        "COUP": "DC", "REJ": "OFF", "NREJ": "OFF", "HOLD": 2e-7,
                        "TVM": "FIELD1", "POL": "POS"}
        self.acquire = {"TYPE": "NORM", "COUN": 8}
        self.wave = {"SOUR": 1, "FORM": "BYTE", "POIN": MODELS[self.model].max_points}
        self.measure_source = 1
        self.running = True
        self.triggered = False
        self.digitized = set()

    # --- the signal -----------------------------------------------------------------------
    def _full_scale(self, channel: int) -> float:
        value = self.ranges[channel]
        return SMALL_RANGES[value] * self.probe[channel] if isinstance(value, str) else value

    def _volts(self, channel: int, t: float) -> float:
        if channel != 1 or self.coupling[channel] == "GND":
            return 0.0
        value = self.SIGNAL_PEAK * math.sin(2 * math.pi * self.SIGNAL_HZ * t)
        return -value if self.invert.get(channel) else value

    def _points(self) -> int:
        # from 10 ms/div: at most 2000, or 1000 with channels 1 and 2 both on (bench)
        if self.timebase["RANG"] >= 0.1 - 1e-12:
            return min(self.wave["POIN"], 1000 if self.shown[1] and self.shown[2] else 2000)
        return self.wave["POIN"]

    def _x_axis(self, points: int) -> tuple[float, float]:
        xinc = self.timebase["RANG"] / points
        start = self.timebase["DEL"] - (self.timebase["RANG"] / 2
                                        if self.timebase["REF"] == "CENT" else 0.0)
        return xinc, start

    def _bytes(self, channel: int) -> bytes:
        points = self._points()
        xinc, start = self._x_axis(points)
        yinc = self._full_scale(channel) / 256
        offset = self.offsets[channel]
        return bytes(max(0, min(255, round((self._volts(channel, start + i * xinc) - offset)
                                            / yinc) + 128)) for i in range(points))

    # --- helpers ----------------------------------------------------------------------------
    @staticmethod
    def _bad(code: int = -222):
        raise SimError(code, "")

    def _channel_of(self, header: str) -> int:
        channel = int(re.match(r"CHAN(\d)", header).group(1))
        if not 1 <= channel <= self.channels:
            self._bad(-113)
        return channel

    def _source(self, arg: str) -> int:
        match = re.fullmatch(r"CHAN(?:NEL)?(\d)", arg.strip().upper())
        if not match or not 1 <= int(match.group(1)) <= self.channels:
            self._bad(-141)
        return int(match.group(1))

    def _choice(self, arg: str, choices: dict | tuple):
        word = arg.strip().upper()
        for key in choices:
            if word == key or (len(word) >= 3 and key.startswith(word)):
                return choices[key] if isinstance(choices, dict) else key
        self._bad(-141)

    # --- handlers ---------------------------------------------------------------------------
    def _channel_command(self, header: str, arg: str):
        channel = self._channel_of(header)
        what = header.split(":", 1)[1]
        query = what.endswith("?")
        what = what.rstrip("?")
        small = channel > 2
        if what == "RANG":
            if query:
                value = self.ranges[channel]
                return value if isinstance(value, str) else f"{value:+.8E}"
            if small:
                if arg.upper() not in SMALL_RANGES:
                    self._bad(-104)
                self.ranges[channel] = arg.upper()
            else:
                probe = self.probe[channel]
                self.ranges[channel] = min(max(sim_number(arg, -1e12, 1e12),
                                               MIN_RANGE * probe), MAX_RANGE * probe)
                self._clamp_offset(channel)
        elif what == "OFFS":
            if query:
                return f"{self.offsets[channel]:+.8E}"
            self.offsets[channel] = sim_number(arg, -1e12, 1e12)
            self._clamp_offset(channel)
        elif what == "COUP":
            if query:
                return self.coupling[channel]
            value = self._choice(arg, ("AC", "DC", "GND"))
            if small and value == "AC":
                self._bad(-222)
            self.coupling[channel] = value
        elif what == "PROB":
            if query:
                return f"X{self.probe[channel]}"
            if arg.upper() not in ("X1", "X10", "X100"):
                self._bad(-104)
            old, self.probe[channel] = self.probe[channel], int(arg[1:])
            if not small:
                self.ranges[channel] *= self.probe[channel] / old
        elif what in ("BWL", "INV") and not small:
            table = self.bwlimit if what == "BWL" else self.invert
            if query:
                return "ON" if table[channel] else "OFF"
            table[channel] = sim_bool(arg)
        else:
            self._bad(-113)
        return None

    def _channel_handler(self, header: str, query: str):
        return lambda arg: self._channel_command(header + ("?" if query else ""), arg)

    def _clamp_offset(self, channel: int) -> None:
        # on the bench: 2 V at 0.8 V full scale, 40 V at 40 V full scale
        limit = max(2.0 * self.probe[channel], self._full_scale(channel))
        self.offsets[channel] = max(-limit, min(limit, self.offsets[channel]))

    def _math(self, arg):
        self.math = self._choice(arg, ("OFF", "PLUS", "SUBT"))

    def _digitize(self, arg: str) -> None:
        if not arg:
            self._bad(-109)
        channels = [self._source(part) for part in arg.split(",")]
        if any(not self.shown[c] for c in channels):
            self._bad(-222)
        self.digitized = set(channels)
        self.digitize_count += 1
        self.running = False
        self.triggered = True

    def _need_data(self, channel: int) -> None:
        if not self.shown[channel] or channel not in self.digitized:
            raise SimError(-221, "")

    def _preamble(self, arg: str) -> str:
        channel = self.wave["SOUR"]
        self._need_data(channel)
        points = self._points()
        xinc, start = self._x_axis(points)
        yinc = self._full_scale(channel) / 256
        return (f"+1,+{ {'NORM': 1, 'AVER': 0, 'PEAK': 2}[self.acquire['TYPE']] },+{points},+1,"
                f"{xinc:+.8E},{start:+.8E},+0,{yinc:+.8E},{self.offsets[channel]:+.8E},+128")

    def _data(self, arg: str) -> bytes:
        self._need_data(self.wave["SOUR"])
        data = self._bytes(self.wave["SOUR"])
        return f"#8{len(data):08d}".encode() + data + b"\n"

    def _measurement(self, name: str, channel: int) -> float:
        if channel != 1 or self.coupling[1] == "GND":
            flat = {"vpp": 0.0, "vrms": 0.0, "vmax": 0.0, "vmin": 0.0, "vaverage": 0.0}
            return flat.get(name, INFINITE)
        peak, period = self.SIGNAL_PEAK, 1 / self.SIGNAL_HZ
        edge = (math.asin(0.8) - math.asin(-0.8)) / (2 * math.pi * self.SIGNAL_HZ)
        return {"frequency": self.SIGNAL_HZ, "period": period, "pulse_width": period / 2,
                "negative_width": period / 2, "rise_time": edge, "fall_time": edge,
                "vpp": 2 * peak, "duty_cycle": 50.0, "vrms": peak / math.sqrt(2),
                "vmax": peak, "vmin": -peak, "vtop": peak, "vbase": -peak,
                "vaverage": 0.0}[name]

    def _measure(self, name: str):
        def handler(arg):
            self._need_data(self.measure_source)
            return f"{self._measurement(name, self.measure_source):+.8E}"
        return handler

    def _measure_all(self, arg):
        self._need_data(self.measure_source)
        values = [f"{self._measurement(n, self.measure_source):+.8E}" for n in MEASUREMENTS]
        if self.model == "54602B":  # 3 more, which the manual does not name (bench)
            values += [f"{INFINITE:+.8E}"] * 3
        return ",".join(values)

    def _voltage_at(self, arg):
        self._need_data(self.measure_source)
        seconds = sim_number(arg, -1e3, 1e3)
        xinc, start = self._x_axis(self._points())
        if not start <= seconds <= start + self.timebase["RANG"]:
            return f"{INFINITE:+.8E}"
        return f"{self._volts(self.measure_source, seconds):+.8E}"

    def _time_at(self, arg):
        self._need_data(self.measure_source)
        level, _, which = arg.partition(",")
        volts = sim_number(level, -1e6, 1e6)
        match = re.fullmatch(r"\s*([+-])(\d+)\s*", which)
        if not match:
            self._bad(-104)
        if self.measure_source != 1 or abs(volts) >= self.SIGNAL_PEAK:
            return f"{INFINITE:+.8E}"
        rising, n = match.group(1) == "+", int(match.group(2))
        phase = math.asin(volts / self.SIGNAL_PEAK)
        first = phase if rising else math.pi - phase
        _, start = self._x_axis(self._points())
        period = 1 / self.SIGNAL_HZ
        t = first / (2 * math.pi * self.SIGNAL_HZ)
        while t < start:
            t += period
        return f"{t + (n - 1) * period:+.8E}"

    def _timebase_range(self, arg):
        self.timebase["RANG"] = min(max(sim_number(arg, -1e12, 1e12), 20e-9), 50.0)

    def _delay(self, arg):
        value = sim_number(arg, -1e12, 1e12)
        low = -self.timebase["RANG"] if self.timebase["REF"] == "LEFT" else \
            -self.timebase["RANG"] / 2
        high = max(256 * self.timebase["RANG"], 0.05)
        self.timebase["DEL"] = max(low, min(high, value))
        if not low <= value <= high:
            self._bad(-222)  # out of range: set to the limit all the same

    def _trigger_level(self, arg):
        value = sim_number(arg, -1e12, 1e12)
        source = self.trigger["SOUR"]
        if source == "EXT":
            value = max(-EXT_LEVEL, min(EXT_LEVEL, value))
        if source.startswith("CHAN"):
            channel = int(source[4:])
            span = self._full_scale(channel) / DIVISIONS * LEVEL_DIVISIONS
            centre = self.offsets[channel]
            value = max(centre - span, min(centre + span, value))
        self.trigger["LEV"] = value

    def _trigger_source(self, arg):
        word = arg.strip().upper()
        sources = {SOURCE_HEADERS[s] for s in MODELS[self.model].trigger_sources}
        word = {"CHANNEL1": "CHAN1", "CHANNEL2": "CHAN2", "CHANNEL3": "CHAN3",
                "CHANNEL4": "CHAN4", "EXTERNAL": "EXT"}.get(word, word)
        if word not in sources or (self.trigger["MODE"] == "TV"
                                   and word not in ("CHAN1", "CHAN2")):
            self._bad(-222)
        self.trigger["SOUR"] = word

    def _text_row(self, arg):
        value = int(sim_number(arg, -1e6, 1e6))
        if not 1 <= value <= 20:
            self._bad(-222)
        self.row = value

    def _text_column(self, arg):
        value = int(sim_number(arg, -1e6, 1e6))
        if not 0 <= value <= 63:
            self._bad(-222)
        self.column = value

    def _text_line(self, arg):
        text = arg.strip().strip('"')
        line = self.screen.get(self.row, "").ljust(self.column)
        self.screen[self.row] = (line[:self.column] + text + line[self.column + len(text):])[:63]
        self.row, self.column = self.row % 20 + 1, 0

    def _blank(self):
        self.text = ""
        self.screen = {}

    def _timebase_mode(self, arg):
        self.timebase["MODE"] = self._choice(arg, ("NORM", "DEL", "XY", "ROLL"))
        if self.timebase["MODE"] == "ROLL":  # channels 3 and 4 go off (bench)
            self.shown[3] = self.shown[4] = False

    def _trigger_mode(self, arg):
        mode = self._choice(arg, ("AUTL", "AUTO", "NORM", "SING", "TV"))
        if mode == "TV" and self.trigger["SOUR"] not in ("CHAN1", "CHAN2"):
            self._bad(-222)
        self.trigger["MODE"] = mode

    def _holdoff(self, arg):
        value = sim_number(arg, -1e12, 1e12)
        if value > 13.0:
            self._bad(-222)
        self.trigger["HOLD"] = max(value, MIN_HOLDOFF)

    def _tv_mode(self, arg):
        modes = MODELS[self.model].tv_modes
        self.trigger["TVM"] = self._choice(arg, modes)

    def _count(self, arg):
        value = sim_number(arg, 1, 1e6)
        self.acquire["COUN"] = max([c for c in AVERAGES if c <= value] or [8])

    def _points_set(self, arg):
        value = int(sim_number(arg, 1, 1e6))
        ratings = MODELS[self.model]
        most = ratings.max_points
        if ratings.max_points_ch12:
            if not self.shown[self.wave["SOUR"]]:
                self._bad(-222)
            if self.shown[1] and self.shown[2]:
                most = ratings.max_points_ch12
        if value not in POINTS or value > most:
            self._bad(-222)
        self.wave["POIN"] = value

    def _setter(self, table: dict, key: str, choices):
        def handler(arg):
            table[key] = self._choice(arg, choices)
        return handler

    def _getter(self, table: dict, key: str, number: bool = False):
        def handler(arg):
            value = table[key]
            return f"{value:+.8E}" if number else str(value)
        return handler

    def _show(self, on: bool):
        def handler(arg):
            word = arg.strip().upper()
            if word.startswith("PMEM"):
                return None
            channel = self._source(word)
            if on and channel > 2 and self.timebase["MODE"] == "ROLL":
                self._bad(-222)
            self.shown[channel] = on
        return handler

    def _status(self, arg):
        return "ON" if self.shown[self._source(arg)] else "OFF"

    def _sequence_step(self, arg):
        self.sequence_step = int(sim_number(arg, 1, 100))

    def _setup_size(self) -> int:
        # bench: 121 bytes on firmware 2.2, 129 on 3.2, 173 on A.01.35
        return {"54600A": 121, "54602B": 173}.get(self.model, self.SETUP_SIZE)

    def _setup(self) -> bytes:
        data = bytearray(self._setup_size())
        data[0] = 1 if self.shown[1] else 0
        data[1] = 1 if self.shown[2] else 0
        return bytes(data)

    def _learn(self, arg) -> bytes:
        data = self._setup()
        return f"#8{len(data):08d}".encode() + data + b"\n"

    def device_clear(self) -> None:
        # DCL/SDC clear the input and output buffers and stop a DIG (Programmer's
        # Guide, chapter 3)
        self.clear_input()

    def write_raw(self, data: bytes) -> None:
        # SYST:SET carries a binary block, which may hold line feeds
        if data.upper().startswith(b":SYST:SET #"):
            body = data[len(b":SYST:SET "):]
            try:
                block = _block(body)
            except CommandError:
                self.errors.append("-104")
                return
            if len(block) != self._setup_size():
                self.errors.append("-222")
                return
            self.shown[1], self.shown[2] = bool(block[0]), bool(block[1])
            return
        super().write_raw(data)

    def handle(self, line: str):
        replies = []
        for unit in line.split(";"):
            unit = unit.strip()
            if unit:
                header, _, arg = unit.partition(" ")
                reply = self._dispatch(header.upper().lstrip(":"), arg.strip())
                if isinstance(reply, bytes):
                    return reply
                if reply is not None:
                    replies.append(reply)
        return ";".join(replies) if replies else None

    def _dispatch(self, header: str, arg: str):
        if header in ("SYST:ERR?", "SYSTEM:ERROR?"):
            return self.errors.pop(0) if self.errors else "+0"
        reply = super()._dispatch(header, arg)
        # errors as the scope gives them: a bare number
        self.errors = [e.split(",", 1)[0] if e.startswith("-") else e for e in self.errors]
        return reply

    def routes(self):
        t, a, w = self.trigger, self.acquire, self.wave
        return [
            (r"\*OPC\?", lambda arg: "+1"),
            (r"\*OPT\?", lambda arg: self.options),
            (r"\*TST\?", lambda arg: "+0"),
            (r"\*LRN\?", self._learn),
            (r"SYST:SET\?", self._learn),
            *[(f"CHAN{c}:{what}{query}", self._channel_handler(f"CHAN{c}:{what}", query))
              for c in range(1, 5) for what in ("RANG", "OFFS", "COUP", "PROB", "BWL", "INV")
              for query in ("", r"\?")],
            (r"CHAN:MATH", self._math),
            (r"CHAN:MATH\?", lambda arg: self.math),
            (r"VIEW", self._show(True)),
            (r"BLAN", self._show(False)),
            (r"STAT\?", self._status),
            (r"AUT", lambda arg: None),
            (r"RUN", lambda arg: setattr(self, "running", True)),
            (r"STOP", lambda arg: setattr(self, "running", False)),
            (r"TER\?", lambda arg: "+1" if self.triggered else "+0"),
            (r"DIG", self._digitize),
            (r"TIM:RANG", self._timebase_range),
            (r"TIM:RANG\?", self._getter(self.timebase, "RANG", True)),
            (r"TIM:DEL", self._delay),
            (r"TIM:DEL\?", self._getter(self.timebase, "DEL", True)),
            (r"TIM:REF", self._setter(self.timebase, "REF", ("LEFT", "CENT"))),
            (r"TIM:REF\?", self._getter(self.timebase, "REF")),
            (r"TIM:MODE", self._timebase_mode),
            (r"TIM:MODE\?", self._getter(self.timebase, "MODE")),
            (r"TRIG:MODE", self._trigger_mode),
            (r"TRIG:MODE\?", self._getter(t, "MODE")),
            (r"TRIG:SOUR", self._trigger_source),
            (r"TRIG:SOUR\?", self._getter(t, "SOUR")),
            (r"TRIG:LEV", self._trigger_level),
            (r"TRIG:LEV\?", self._getter(t, "LEV", True)),
            (r"TRIG:SLOP", self._setter(t, "SLOP", ("POS", "NEG"))),
            (r"TRIG:SLOP\?", self._getter(t, "SLOP")),
            (r"TRIG:COUP", self._setter(t, "COUP", ("AC", "DC"))),
            (r"TRIG:COUP\?", self._getter(t, "COUP")),
            (r"TRIG:REJ", self._setter(t, "REJ", ("OFF", "LF", "HF"))),
            (r"TRIG:REJ\?", self._getter(t, "REJ")),
            (r"TRIG:NREJ", lambda arg: t.__setitem__("NREJ", "ON" if sim_bool(arg) else "OFF")),
            (r"TRIG:NREJ\?", self._getter(t, "NREJ")),
            (r"TRIG:HOLD", self._holdoff),
            (r"TRIG:HOLD\?", self._getter(t, "HOLD", True)),
            (r"TRIG:TVM", self._tv_mode),
            (r"TRIG:TVM\?", self._getter(t, "TVM")),
            (r"TRIG:POL", self._setter(t, "POL", ("POS", "NEG"))),
            (r"TRIG:POL\?", self._getter(t, "POL")),
            (r"ACQ:TYPE", self._setter(a, "TYPE", ("NORM", "AVER", "PEAK"))),
            (r"ACQ:TYPE\?", self._getter(a, "TYPE")),
            (r"ACQ:COUN", self._count),
            (r"ACQ:COUN\?", lambda arg: f"+{a['COUN']}"),
            (r"WAV:SOUR", lambda arg: w.__setitem__("SOUR", self._source(arg))),
            (r"WAV:SOUR\?", lambda arg: f"CHAN{w['SOUR']}"),
            (r"WAV:FORM", self._setter(w, "FORM", ("BYTE", "WORD", "ASC"))),
            (r"WAV:POIN", self._points_set),
            (r"WAV:POIN\?", lambda arg: f"+{w['POIN']}"),
            (r"WAV:PRE\?", self._preamble),
            (r"WAV:DATA\?", self._data),
            (r"MEAS:SOUR", lambda arg: setattr(self, "measure_source", self._source(arg))),
            (r"MEAS:SOUR\?", lambda arg: f"CHAN{self.measure_source}"),
            *[(rf"MEAS:{header}\?", self._measure(name)) for name, header in MEASUREMENTS.items()],
            (r"MEAS:ALL\?", self._measure_all),
            (r"MEAS:VTIM\?", self._voltage_at),
            (r"MEAS:TVOL\?", self._time_at),
            (r"SYST:DSP", lambda arg: setattr(self, "text", arg.strip().strip('"'))),
            (r"DISP:ROW", self._text_row),
            (r"DISP:ROW\?", lambda arg: f"+{self.row}"),
            (r"DISP:COL", self._text_column),
            (r"DISP:COL\?", lambda arg: f"+{self.column}"),
            (r"DISP:LINE", self._text_line),
            (r"DISP:TEXT", lambda arg: self._blank() if arg.upper().startswith(
                "BLAN") else self._bad(-141)),
            (r"SYST:LOCK", lambda arg: setattr(self, "locked", sim_bool(arg))),
            (r"SYST:LOCK\?", lambda arg: "ON" if self.locked else "OFF"),
            (r"SEQ:TEST\?", lambda arg: "+3"),
            (r"SEQ:STEP", self._sequence_step),
            (r"SEQ:STEP\?", lambda arg: f"+{self.sequence_step}"),
            (r"SEQ:NEXT", lambda arg: setattr(self, "sequence_step",
                                              min(self.sequence_step + 1, 100))),
            (r"SEQ:PREV", lambda arg: setattr(self, "sequence_step",
                                              max(self.sequence_step - 1, 1))),
            (r"SEQ:RES", lambda arg: setattr(self, "sequence_step", 1)),
        ]
