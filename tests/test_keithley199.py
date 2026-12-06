# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
import math

import pytest

from benchloom.engine import open_device
from benchloom.plugin import CommandError, PluginRegistry
from benchloom.plugins.keithley.keithley199 import (format_value, parse_reading)
from benchloom.project import DeviceConfig

REGISTRY = PluginRegistry.default()


def open_meter(**settings):
    meter = open_device(REGISTRY, DeviceConfig("dmm", "keithley.199", "sim://", settings))
    return meter, meter.transport


def record(sim):
    sent = []
    original = sim.write
    sim.write = lambda text: (sent.append(text), original(text))
    return sent


def test_connect_clears_and_sets_one_shot_on_talk():
    meter, sim = open_meter()
    assert sim.cleared == 1
    assert sim.state["T"] == 1 and sim.state["G"] == 0 and sim.state["K"] == 0
    assert meter.function == "dc_volts" and meter.scanner
    assert meter.identify().startswith("Keithley 199: dc_volts, range 300 V, 5½ digits")


def test_each_read_triggers_one_reading():
    meter, sim = open_meter()
    sent = record(sim)
    assert meter.measure() == pytest.approx(1.23456)
    assert meter.measure() == pytest.approx(1.23456)
    assert sent == []  # one-shot on talk: reading is the trigger


def test_measures_every_function_in_autorange():
    meter, sim = open_meter()
    assert meter.measure_ac_voltage() == pytest.approx(0.456789)
    assert sim.state["F"] == 1 and sim.state["R"] == 0
    assert meter.measure_resistance() == pytest.approx(1000.21)
    assert meter.measure_dc_current() == pytest.approx(0.0123456)
    assert meter.measure_ac_current() == pytest.approx(0.00567)
    assert meter.measure_ac_voltage_db() == pytest.approx(-6.8)
    assert meter.measure_ac_current_db() == pytest.approx(-44.9)
    assert meter.measure_dc_voltage() == pytest.approx(1.23456)


def test_sends_a_function_only_when_it_changes():
    meter, sim = open_meter()
    meter.measure_resistance()
    sent = record(sim)
    meter.measure_resistance()
    assert sent == []


def test_range_is_the_smallest_that_holds_the_value():
    meter, sim = open_meter()
    meter.set_function("ohms")
    meter.set_range(2000)
    assert sim.state["R"] == 2
    meter.set_range(300e6)
    assert sim.state["R"] == 7
    with pytest.raises(CommandError, match="largest fixed range: 300 MΩ"):
        meter.set_range(1e9)
    meter.set_function("ac_volts_db")
    with pytest.raises(CommandError, match="autorange only"):
        meter.set_range(1)
    meter.set_autorange()
    assert sim.state["R"] == 0


def test_overflow_reads_infinite():
    meter, sim = open_meter()
    meter.set_range(0.2)  # 300 mV range, 1.23 V on the input
    assert meter.measure() == math.inf
    assert parse_reading("ODCV-9.999999E+9") == ("O", "DCV", -math.inf)


def test_parses_the_formats_seen_on_the_bench():
    assert parse_reading("NDCV-000.0003E+0") == ("N", "DCV", pytest.approx(-0.0003))
    assert parse_reading("NDCV-110.3818E-3")[2] == pytest.approx(-0.1103818)
    assert parse_reading("OOHM+9.999999E+9")[2] == math.inf
    assert parse_reading("ZACV+1.234567E+0") == ("Z", "ACV", pytest.approx(1.234567))
    with pytest.raises(CommandError, match="unexpected reading"):
        parse_reading("199000")


def test_settings_send_their_codes():
    meter, sim = open_meter()
    sent = record(sim)
    meter.set_digits(4)
    meter.set_filter("off")
    meter.set_multiplex(False)
    meter.set_trigger_delay(30.05)
    assert sent == ["S0X", "U1X", "P0X", "U1X", "A0X", "U1X", "W30050X", "U1X"]
    assert (sim.state["S"], sim.state["P"], sim.state["A"], sim.state["W"]) == (0, 0, 0, 30050)
    assert "4½ digits, filter off" in meter.get_status()
    assert "multiplexer off" in meter.get_status() and "delay 30.05 s" in meter.get_status()


def test_without_error_checks_sends_only_the_codes():
    meter, sim = open_meter(check_errors=False)
    sent = record(sim)
    meter.set_digits(5)
    assert sent == ["S1X"]


def test_zero_takes_a_reading_and_zero_value_uses_v():
    meter, sim = open_meter()
    meter.set_zero(True)
    assert sim.state["Z"] == 1
    assert meter.measure() == pytest.approx(0.0)
    sent = record(sim)
    meter.set_zero_value(1.0)
    assert sent[0] == "V+1.000000E+0X" and sent[2] == "Z2X"
    assert meter.measure() == pytest.approx(0.23456)
    meter.set_zero(False)
    assert meter.measure() == pytest.approx(1.23456)


def test_format_value():
    assert format_value(1.0) == "+1.000000E+0"
    assert format_value(-0.0025) == "-2.500000E-3"
    assert format_value(0) == "+0.000000E+0"


def test_refused_command_raises_with_the_error_names():
    meter, sim = open_meter()
    with pytest.raises(CommandError, match="illegal command option"):
        meter._send("K9")
    assert meter.get_errors() == ""  # reading the word cleared it


def test_reading_errors_do_not_fail_a_setting_but_are_reported():
    meter, sim = open_meter()
    sim.errors.add(0)  # trigger overrun, as after a read that timed out
    meter.set_digits(5)
    sim.errors.add(0)
    assert meter.get_errors() == "trigger overrun"


def test_display_text():
    meter, sim = open_meter()
    meter.display_text("Model 199")
    assert sim.display == "MODEL 199"
    with pytest.raises(CommandError, match="at most 10"):
        meter.display_text("12345678901")
    with pytest.raises(CommandError, match="may not contain X"):
        meter.display_text("max")
    meter.display_normal()
    assert sim.display == ""


def test_scanner_channels_and_poles():
    meter, sim = open_meter()
    meter.set_scanner_poles(4)
    meter.close_channel(3)
    assert sim.state["O"] == 1 and sim.state["N"] == 3
    with pytest.raises(CommandError, match="4-pole mode: channels 1 to 4"):
        meter.close_channel(5)
    meter.open_channels()
    assert sim.state["N"] == 0
    meter.set_scanner_poles(2)
    meter.close_channel(8)
    with pytest.raises(CommandError, match="open the channels above 4"):
        meter.set_scanner_poles(4)
    with pytest.raises(CommandError):
        meter.call("close_channel", 9)


def test_scanner_commands_need_the_scanner():
    meter, sim = open_meter()
    sim.scanner = False
    with pytest.raises(CommandError, match="no scanner"):
        meter.close_channel(1)


def test_terminals_and_self_test():
    meter, sim = open_meter()
    assert meter.front_terminals() is True
    assert meter.self_test() is True


def test_discovery_matches_the_reading_format():
    import re
    talk = REGISTRY.devices["keithley.199"].discovery.talk
    assert re.search(talk, "NDCV-000.0003E+0") and re.search(talk, "OOHM+9.999999E+9")
    assert not re.search(talk, "+2.98955E+0")  # an HP 3478A reading
