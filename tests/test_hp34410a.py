# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
import math

import pytest

from benchloom.engine import open_device
from benchloom.plugin import CommandError, PluginRegistry
from benchloom.project import DeviceConfig

REGISTRY = PluginRegistry.default()


def open_dmm(**settings):
    dmm = open_device(REGISTRY, DeviceConfig("dmm", "hp.34410a", "sim://", settings))
    sim = dmm.transport
    sent = []
    original = sim.write_raw

    def write_raw(data):
        sent.append(bytes(data).decode().strip())
        original(data)

    sim.write_raw = write_raw
    return dmm, sim, sent


def test_34410a_is_listed_as_an_agilent_meter():
    spec = REGISTRY.devices["hp.34410a"]
    assert spec.brand == "Agilent" and spec.kind == "dmm"
    assert spec.maker == REGISTRY.devices["hp.3478a"].maker


def test_34410a_connect_checks_the_model_and_resets():
    dmm, sim, _ = open_dmm(nplc=10)
    assert sim.nplc["VOLT:DC"] == 10 and sim.function == "VOLT"
    assert dmm.model_name == "34410A"
    from benchloom_plugin_hp.hp34410a import HP34410A, HP34410ASim  # loaded by now

    other = HP34410ASim()
    other.identity = "Agilent Technologies,34401A,0,1-1-1"
    with pytest.raises(CommandError, match="not a 34410A or 34411A"):
        HP34410A(other).connect()
    with pytest.raises(CommandError, match="the meter takes"):
        open_dmm(nplc=5)  # not one of the meter's values
    with pytest.raises(CommandError, match="needs a 34411A"):
        open_dmm(nplc=0.001)
    big = HP34410ASim()
    big.identity = "Agilent Technologies,34411A,MY1,2.06"
    dmm = HP34410A(big)
    dmm.connect()
    assert dmm.model_name == "34411A"


def test_34410a_measures_each_function():
    dmm, sim, sent = open_dmm()
    assert dmm.measure_dc_voltage() == pytest.approx(1.2345)
    assert sent[-1] == "READ?" and not any(s.startswith("FUNC") for s in sent)
    assert dmm.measure_ac_voltage() == pytest.approx(0.5)
    assert 'FUNC "VOLT:AC"' in sent
    assert dmm.measure_dc_current() == pytest.approx(0.0123)
    assert dmm.measure_ac_current() == pytest.approx(0.01)
    assert dmm.measure_resistance() == pytest.approx(1000.12)
    assert dmm.measure_resistance_4wire() == pytest.approx(1000.05)
    assert dmm.measure_frequency() == pytest.approx(1000.0)
    assert dmm.measure_period() == pytest.approx(1e-3)
    assert dmm.measure_capacitance() == pytest.approx(1e-7)
    assert dmm.measure_temperature() == pytest.approx(23.4)
    assert dmm.measure_continuity() == math.inf  # open leads
    assert dmm.measure_diode() == pytest.approx(0.6)
    assert dmm.get_function() == "diode"
    assert sim.errors == []


def test_34410a_ranges_are_picked_by_the_meter():
    dmm, sim, sent = open_dmm()
    dmm.set_function("dc_volts")
    assert dmm.set_range(1.1) == 1  # a range reads to 120 %
    assert dmm.measure() == math.inf  # 1.2345 V is more than 1.2 V
    assert dmm.set_range(1.3) == 10
    assert dmm.measure() == pytest.approx(1.2345)
    with pytest.raises(CommandError, match="no dc_volts range holds 5000"):
        dmm.set_range(5000)
    dmm.set_autorange()
    assert sent[-2] == "VOLT:DC:RANG:AUTO ON"
    dmm.set_function("frequency")  # the input's AC voltage range
    assert dmm.set_range(5) == 10
    assert "FREQ:VOLT:RANG 5" in sent
    dmm.set_function("temperature")
    with pytest.raises(CommandError, match="not available for temperature"):
        dmm.set_range(1)
    dmm.set_autorange()  # nothing to do


def test_34410a_settings_go_to_the_function_in_use():
    dmm, sim, sent = open_dmm()
    dmm.set_nplc(100)
    assert sim.nplc["VOLT:DC"] == 100 and sim.nplc["RES"] == 1
    dmm.set_autozero("off")
    assert sim.zero["VOLT:DC"] == "0"
    dmm.set_high_impedance(True)
    assert sim.high_z
    with pytest.raises(CommandError):
        dmm.call("set_nplc", 0.1)  # the meter would round it to 0.2
    with pytest.raises(CommandError, match="not available for dc_volts"):
        dmm.set_ac_filter(3)
    dmm.set_aperture(0.02)
    with pytest.raises(CommandError, match="aperture goes from"):
        dmm.set_aperture(5)
    dmm.set_function("ohms_4wire")
    dmm.set_offset_compensation(True)
    assert sim.ocomp["FRES"]
    with pytest.raises(CommandError, match="autozero is not available for ohms_4wire"):
        dmm.set_autozero("on")  # 4-wire always autozeroes; FRES:ZERO:AUTO does not exist
    dmm.set_function("ac_volts")
    dmm.set_ac_filter(3)
    assert sim.band["VOLT:AC"] == 3
    dmm.set_function("period")
    dmm.set_ac_filter(200)
    dmm.set_gate_time(1)
    assert sim.band["PER"] == 200 and sim.aperture["PER"] == 1
    assert "PER:RANG:LOW 200" in sent
    assert sim.errors == []


def test_34410a_waits_as_long_as_the_meter_needs():
    dmm, sim, _ = open_dmm()
    dmm.set_range(10)
    assert dmm._seconds_per_reading() == pytest.approx(1.6e-4 + 2 / 50)  # 1 NPLC, autozero
    dmm.set_nplc(100)
    assert dmm._seconds_per_reading() == pytest.approx(1.6e-4 + 4.0)
    dmm.set_autorange()
    assert dmm._seconds_per_reading() == pytest.approx(5.0, abs=0.01)
    dmm.set_function("ac_volts")
    dmm.set_ac_filter(3)
    assert dmm._seconds_per_reading() >= 2.5
    dmm.set_function("frequency")
    dmm.set_gate_time(1)
    assert dmm._seconds_per_reading() > 1 + 1 + 2  # delay, gate, waiting for no signal
    timing = dmm._seconds_per_reading()
    dmm.measure()
    assert dmm._timing == timing  # kept until a setting changes
    dmm.write("FREQ:APER 0.001")
    assert dmm._timing is None


def test_34410a_gives_up_on_a_reading_that_does_not_come(monkeypatch):
    from benchloom_plugin_hp import hp34410a

    dmm, sim, sent = open_dmm()
    cleared = []
    monkeypatch.setattr(sim, "device_clear", lambda: cleared.append(True))

    def never(transport, seconds):
        raise TimeoutError

    monkeypatch.setattr(hp34410a, "read_line_within", never)
    with pytest.raises(CommandError, match="no reading from the 34410A"):
        dmm.measure()
    assert cleared and sent[-1] == "*CLS"  # drops the -410 Query INTERRUPTED it may cause


def test_34410a_series_of_readings_come_in_one_line():
    dmm, sim, sent = open_dmm()
    assert dmm.measure_many(4) == [pytest.approx(1.2345)] * 4
    assert "SAMP:COUN 4" in sent and sim.samples == 1
    assert sim.reads == 1


def test_34410a_null():
    dmm, sim, _ = open_dmm()
    dmm.set_null(0.2345)
    assert dmm.measure() == pytest.approx(1.0)
    assert dmm.null_next_reading() == pytest.approx(1.2345)  # read with null off
    assert dmm.measure() == pytest.approx(0.0)
    dmm.null_off()
    assert dmm.measure() == pytest.approx(1.2345)
    dmm.measure_continuity()
    with pytest.raises(CommandError, match="continuity has no null"):
        dmm.set_null(1)
    dmm.set_function("dc_volts")
    dmm.set_range(1)
    with pytest.raises(CommandError, match="overload"):
        dmm.null_next_reading()


def test_34410a_math_and_statistics():
    dmm, sim, _ = open_dmm()
    dmm.set_dbm(50)
    assert sim.dbm_ref == 50
    assert dmm.measure() == pytest.approx(10 * math.log10(1.2345 ** 2 / 50 / 1e-3))
    with pytest.raises(CommandError):
        dmm.call("set_dbm", 51)  # the meter would take 75 Ω
    dmm.set_db(10)
    assert dmm.measure() == pytest.approx(10 * math.log10(1.2345 ** 2 / 600 / 1e-3) - 10)
    dmm.math_off()
    dmm.start_statistics()
    dmm.measure_many(5)
    stats = dmm.get_statistics()
    assert stats["count"] == 5 and stats["average"] == pytest.approx(1.2345)
    assert stats["sdev"] == pytest.approx(0) and set(stats) == {
        "count", "average", "min", "max", "sdev", "peak_to_peak"}
    dmm.set_function("ohms_2wire")
    with pytest.raises(CommandError, match="dBm is not available"):
        dmm.set_dbm()


def test_34410a_temperature_probes_and_unit():
    dmm, sim, _ = open_dmm()
    dmm.set_temperature_probe("rtd_2wire", 1000)
    assert sim.probe["TYPE"] == "RTD" and sim.probe["RTD"] == 1000
    dmm.set_temperature_probe("thermistor_4wire")
    assert sim.probe["TYPE"] == "FTH"
    dmm.set_temperature_unit("K")
    assert dmm.measure_temperature() == pytest.approx(296.55)
    with pytest.raises(CommandError):
        dmm.call("set_temperature_probe", "rtd_4wire", 10)  # R0 from 49 Ω


def test_34410a_trigger_delay_display_and_system():
    dmm, sim, _ = open_dmm()
    dmm.set_trigger_delay(0.5)
    assert sim.delay == 0.5
    assert dmm._seconds_per_reading() > 0.5
    dmm.set_trigger_delay_auto()
    assert sim.delay is None
    dmm.display_text('Hello "bench"')
    dmm.display_text("line two", 2)
    assert sim.display == {1: "Hello bench", 2: "line two"}
    dmm.display_normal()
    assert sim.display == {1: "", 2: ""}
    dmm.set_display(False)
    assert not sim.display_on
    assert dmm.front_terminals()
    dmm.measure_resistance()
    assert dmm.self_test() and dmm.function == "dc_volts"
    dmm.display_text("left over")
    dmm.close()
    assert sim.display_on and sim.display[1] == ""
    assert dmm.identify() == "34410A: dc_volts, autorange"


def test_34410a_reports_every_error_in_the_queue():
    dmm, sim, _ = open_dmm()
    dmm.write("VOLT:DC:NPLC 1000")
    dmm.write("FOO")
    with pytest.raises(CommandError, match="Data out of range.*Undefined header"):
        dmm.check_errors()
    dmm.check_errors()  # the queue is empty again


def test_34410a_long_series_are_fetched_when_done(monkeypatch):
    dmm, sim, sent = open_dmm()
    sim.max_read_ms = 3000  # as a Prologix adapter: one read waits at most 3 s
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert dmm.measure_many(200) == [pytest.approx(1.2345)] * 200
    i = sent.index("INIT")
    assert sent[i:i + 3] == ["INIT", "DATA:POIN?", "FETC?"] and "READ?" not in sent
    dmm.set_range(10)
    assert dmm.measure() == pytest.approx(1.2345)  # quick: one READ?
    assert "READ?" in sent
