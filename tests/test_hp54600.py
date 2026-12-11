# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
import pytest

from benchloom.engine import open_device
from benchloom.plugin import CommandError, PluginRegistry
from benchloom.project import DeviceConfig

REGISTRY = PluginRegistry.default()


def open_scope(device="hp.54601a", **settings):
    scope = open_device(REGISTRY, DeviceConfig("scope", device, "sim://", settings))
    sim = scope.transport
    sent = []
    original = sim.write_raw

    def write_raw(data):
        sent.append(bytes(data).decode("latin-1").strip())
        original(data)

    sim.write_raw = write_raw
    return scope, sim, sent


def test_54600_series_is_listed_with_three_models():
    for model in ("54600a", "54601a", "54602a", "54602b"):
        spec = REGISTRY.devices[f"hp.{model}"]
        assert spec.kind == "scope" and spec.transports == ("prologix", "sim")
        assert spec.discovery.idn == f",{model.upper()},"
    assert REGISTRY.devices["hp.54601a"].tested_status == "partly"
    assert "four-channel" in REGISTRY.devices["hp.54601a"].description
    assert "two-channel" in REGISTRY.devices["hp.54600a"].description


def test_54600_connect_checks_the_model_and_resets(monkeypatch):
    scope, sim, sent = open_scope()
    assert scope.model == "54601A" and scope.module == 1
    assert sim.shown == {1: True, 2: False, 3: False, 4: False}
    from benchloom_plugin_hp.hp54600 import HP54600, HP54600Sim

    other = HP54600Sim()
    other.identity = "HEWLETT-PACKARD,54602A,0,3.2"
    with pytest.raises(CommandError, match="this is a 54602A, not a 54601A"):
        HP54600(other).connect()
    other.identity = "HEWLETT-PACKARD,54645A,0,1.0"
    with pytest.raises(CommandError, match="not an HP 54600-series scope"):
        HP54600(other).connect()
    two, _, _ = open_scope("hp.54600a")
    assert two.model == "54600A"
    with pytest.raises(CommandError, match="channels 1 to 2"):
        two.set_channel_display(3, True)


def test_54600_device_clear_and_clean_queue_at_connect(monkeypatch):
    from benchloom_plugin_hp.hp54600 import HP54600, HP54600Sim

    sim = HP54600Sim()
    cleared = []
    sim.device_clear = lambda: cleared.append(True)
    sim.errors.append("-113")
    HP54600(sim).connect()
    assert cleared and sim.errors == []


def test_54600_probe_factors_from_the_device_entry_survive_a_reset():
    scope, sim, sent = open_scope(probe_ch1=10, probe_ch4=100)
    assert sim.probe == {1: 10, 2: 1, 3: 1, 4: 100}
    assert scope.get_range(1) == pytest.approx(8)  # 0.8 V at X1, at the probe tip
    scope.set_probe(1, 1)
    scope.reset()
    assert sim.probe[1] == 10 and sim.probe[4] == 100
    plain, sim2, sent2 = open_scope()
    assert sim2.probe == {1: 1, 2: 1, 3: 1, 4: 1}
    assert not [s for s in sent2 if ":PROB" in s]
    with pytest.raises(CommandError, match="probe_ch2 .* is 5: the probe factor is 1, 10 or 100"):
        open_scope(probe_ch2=5)
    with pytest.raises(CommandError, match="the 54600A has no channel 3"):
        open_scope("hp.54600a", probe_ch3=10)
    open_scope("hp.54600a", probe_ch3=1)  # the default is fine


def test_54600_close_clears_text_unlocks_and_runs():
    scope, sim, sent = open_scope()
    scope.show_message('HELLO "WORLD"')
    assert sim.text == "HELLO WORLD"
    scope.display_text("STAYS", 5, 10)
    assert sim.screen == {5: "          STAYS"}
    scope.set_front_panel_lock(True)
    scope.stop()
    scope.close()
    assert sim.text == "" and sim.screen == {} and not sim.locked and sim.running
    scope, sim, _ = open_scope(leave_stopped=True)
    scope.stop()
    scope.close()
    assert not sim.running


def test_54600_channels():
    scope, sim, sent = open_scope()
    scope.set_channel_display(2, True)
    assert scope.channel_on(2) and ":VIEW CHAN2" in sent
    scope.set_channel_display(2, False)
    assert not scope.channel_on(2)
    scope.set_range(1, 1.6)
    assert scope.get_range(1) == pytest.approx(1.6)
    assert scope.get_volts_per_div(1) == pytest.approx(0.2)
    scope.set_volts_per_div(2, 0.05)
    assert sim.ranges[2] == pytest.approx(0.4)
    scope.set_range(1, 1.1)  # kept as it is, between the steps
    assert scope.get_range(1) == pytest.approx(1.1)
    with pytest.raises(CommandError, match="from 0.016 to 40 V full scale"):
        scope.set_range(1, 50)
    scope.set_probe(1, 10)
    assert scope.get_range(1) == pytest.approx(11)
    scope.set_range(1, 400)
    with pytest.raises(CommandError, match=r"0.16 to 400 V .*X10"):
        scope.set_range(1, 0.1)
    with pytest.raises(CommandError, match="1, 10 or 100"):
        scope.set_probe(1, 5)
    scope.set_probe(1, 1)
    # channels 3 and 4: LOW and HIGH only
    scope.set_range(3, 4)
    assert sim.ranges[3] == "HIGH" and scope.get_range(3) == 4
    scope.set_range(3, 0.8)
    assert sim.ranges[3] == "LOW" and ":CHAN3:RANG LOW" in sent
    with pytest.raises(CommandError, match="two ranges: 0.8 V and 4 V"):
        scope.set_range(3, 2)
    scope.set_probe(4, 10)
    scope.set_range(4, 40)
    assert scope.get_range(4) == 40
    assert sim.errors == []


def test_54600_offset_is_checked_against_what_the_scope_set():
    scope, sim, sent = open_scope()
    scope.set_offset(1, 0.5)
    assert scope.get_offset(1) == 0.5
    with pytest.raises(CommandError, match="offset up to ±2 V"):
        scope.set_offset(1, 100)
    assert scope.get_offset(1) == 0.5  # the old offset is back
    scope.set_offset(3, -1)
    assert sim.offsets[3] == -1


def test_54600_coupling_bandwidth_invert_math():
    scope, sim, sent = open_scope()
    for coupling in ("AC", "GND", "DC"):
        scope.set_coupling(1, coupling)
        assert sim.coupling[1] == coupling
    scope.set_coupling(3, "gnd")
    assert sim.coupling[3] == "GND"
    with pytest.raises(CommandError, match="DC or GND"):
        scope.set_coupling(3, "AC")
    scope.set_bandwidth_limit(2, True)
    assert sim.bwlimit[2]
    with pytest.raises(CommandError, match="only on channels 1 and 2"):
        scope.set_bandwidth_limit(3, True)
    scope.set_invert(1, True)
    assert sim.invert[1]
    with pytest.raises(CommandError, match="only on channels 1 and 2"):
        scope.set_invert(4, True)
    scope.set_math("subtract")
    assert sim.math == "SUBT"
    with pytest.raises(CommandError, match="math is off, plus, subtract"):
        scope.set_math("times")
    assert sim.errors == []


def test_54600_timebase():
    scope, sim, sent = open_scope()
    scope.set_timebase(2e-4)
    assert sim.timebase["RANG"] == pytest.approx(2e-3) and scope.get_timebase() == 2e-4
    with pytest.raises(CommandError, match="2e-09 to 5 s/div"):
        scope.set_timebase(10)
    scope.set_delay(1e-3)
    assert scope.get_delay() == 1e-3
    with pytest.raises(CommandError, match=r"-222 \(data out of range\).*went to"):
        scope.set_delay(1000)
    assert scope.get_delay() == 1e-3  # the scope moved it to the limit; put back
    scope.set_reference("left")
    assert sim.timebase["REF"] == "LEFT"
    for mode, word in (("roll", "ROLL"), ("xy", "XY"), ("delayed", "DEL"), ("normal", "NORM")):
        scope.set_timebase_mode(mode)
        assert sim.timebase["MODE"] == word
    assert sim.errors == []


def test_54600_trigger():
    scope, sim, sent = open_scope()
    scope.set_trigger("CH2", "falling")
    assert sim.trigger["SOUR"] == "CHAN2" and sim.trigger["SLOP"] == "NEG"
    with pytest.raises(CommandError, match="triggers on CH1, CH2, CH3, CH4, LINE"):
        scope.set_trigger("EXT")
    scope.set_trigger("CH1")
    scope.set_trigger_level(0.25)
    assert scope.get_trigger_level() == 0.25
    with pytest.raises(CommandError, match="from -0.6 to 0.6 V"):
        scope.set_trigger_level(0.7)
    scope.set_offset(1, 1)
    scope.set_trigger_level(1.5)  # offset ± 6 divisions
    scope.set_trigger("LINE")
    with pytest.raises(CommandError, match="no level"):
        scope.set_trigger_level(0.1)
    two, sim2, _ = open_scope("hp.54600a")
    two.set_trigger("EXT")
    assert sim2.trigger["SOUR"] == "EXT"
    two.set_trigger_level(-17.5)
    assert two.get_trigger_level() == -17.5
    with pytest.raises(CommandError, match="external trigger level goes from -18 to 18 V"):
        two.set_trigger_level(18.1)
    with pytest.raises(CommandError, match="CH1 or CH2 only"):
        two.set_trigger_mode("tv")
    assert len(two.get_setup()) == 2 * 121 and sim2.errors == []
    scope.set_trigger("CH1")
    for mode, word in TRIGGER_MODES:
        scope.set_trigger_mode(mode)
        assert sim.trigger["MODE"] == word
    scope.set_trigger_coupling("AC")
    scope.set_trigger_reject("LF")
    scope.set_noise_reject(True)
    assert (sim.trigger["COUP"], sim.trigger["REJ"], sim.trigger["NREJ"]) == ("AC", "LF", "ON")
    with pytest.raises(CommandError, match="AC or DC"):
        scope.set_trigger_coupling("LF")
    scope.set_holdoff(1e-3)
    assert scope.get_holdoff() == 1e-3
    with pytest.raises(CommandError, match="200 ns"):
        scope.set_holdoff(1e-9)
    with pytest.raises(CommandError, match="-222"):
        scope.set_holdoff(100)
    scope.set_trigger("CH1")
    scope.set_tv_trigger("field2", "positive")
    assert (sim.trigger["MODE"], sim.trigger["TVM"], sim.trigger["POL"]) == ("TV", "FIELD2", "POS")
    with pytest.raises(CommandError, match="field1, field2, line"):
        scope.set_tv_trigger("vert")
    vert, sim3, _ = open_scope("hp.54602a")
    vert.set_tv_trigger("vert")
    assert sim3.trigger["TVM"] == "VERT"
    assert sim.errors == []


TRIGGER_MODES = (("auto", "AUTO"), ("normal", "NORM"), ("single", "SING"), ("tv", "TV"),
                 ("auto_level", "AUTL"))


def test_54600_roll_mode_switches_channels_3_and_4_off():
    scope, sim, _ = open_scope()
    scope.set_channel_display(3, True)
    scope.set_timebase_mode("roll")
    assert not scope.channel_on(3)
    with pytest.raises(CommandError, match="cannot be on in roll mode"):
        scope.set_channel_display(3, True)
    scope.set_channel_display(2, True)  # channels 1 and 2 still can
    scope.set_timebase_mode("normal")
    assert not scope.channel_on(3)
    scope.set_channel_display(3, True)
    assert sim.errors == []


def test_54600_tv_trigger_only_on_channels_1_and_2():
    scope, sim, _ = open_scope()
    scope.set_trigger("CH3")
    with pytest.raises(CommandError, match="CH1 or CH2 only"):
        scope.set_trigger_mode("tv")
    with pytest.raises(CommandError, match="CH1 or CH2 only"):
        scope.set_tv_trigger("field1")
    scope.set_trigger("LINE")
    with pytest.raises(CommandError, match="CH1 or CH2 only"):
        scope.set_trigger_mode("tv")
    scope.set_trigger("CH2")
    scope.set_tv_trigger("field1")
    with pytest.raises(CommandError, match="CH1 or CH2 only"):
        scope.set_trigger("CH4")
    with pytest.raises(CommandError, match="CH1 or CH2 only"):
        scope.set_trigger("LINE")
    assert sim.trigger["SOUR"] == "CHAN2" and sim.errors == []


def test_54600_acquisition_and_running():
    scope, sim, sent = open_scope()
    scope.set_acquire_mode("peak")
    assert sim.acquire["TYPE"] == "PEAK"
    scope.set_acquire_mode("average")
    scope.set_averages(64)
    assert sim.acquire["COUN"] == 64
    with pytest.raises(CommandError, match="8, 64 or 256"):
        scope.set_averages(10)
    scope.stop()
    assert not sim.running
    scope.run()
    assert sim.running
    scope.single()
    assert sim.trigger["MODE"] == "SING" and sim.running
    scope.digitize()
    assert sim.digitized == {1} and not sim.running and scope.triggered()
    scope.autoscale()
    assert sent[-3:-1] == [":AUT", "*OPC?"]


def test_54600_waits_for_a_digitize_as_long_as_it_needs():
    scope, sim, _ = open_scope(trigger_timeout=5)
    assert scope._dig_seconds() == pytest.approx(0.5 + 2.5e-3 + 2e-7 + 3)
    scope.set_timebase(0.5)  # 5 s full scale
    assert scope._dig_seconds() == pytest.approx(0.5 + 12.5 + 2e-7 + 3)
    scope.set_timebase(1e-4)
    scope.set_acquire_mode("average")
    scope.set_averages(256)
    assert scope._dig_seconds() == pytest.approx(256 * (0.35 + 2.5e-3 + 2e-7) + 3)
    scope.set_channel_display(3, True)  # each channel that is on adds to averaging
    assert scope._dig_seconds() == pytest.approx(256 * (0.7 + 2.5e-3 + 2e-7) + 3)
    scope.set_channel_display(3, False)
    scope.set_acquire_mode("normal")
    scope.set_trigger_mode("normal")  # a trigger may never come: wait for it a while
    assert scope._dig_seconds() == pytest.approx(0.5 + 2.5e-3 + 2e-7 + 5 + 3)


def test_54600_gives_up_on_a_digitize_that_does_not_end(monkeypatch):
    from benchloom_plugin_hp import hp54600

    scope, sim, sent = open_scope()
    expected = scope._dig_seconds()
    cleared = []
    monkeypatch.setattr(sim, "device_clear", lambda: cleared.append(True))
    waits = []

    def never(transport, seconds):
        waits.append(seconds)
        raise TimeoutError

    monkeypatch.setattr(hp54600, "read_line_within", never)
    with pytest.raises(CommandError, match="not done within 4 s .*stopped"):
        scope.digitize()
    assert cleared and sent[-1] == "*CLS"
    assert waits == [pytest.approx(expected)]


def test_54600_device_clear_empties_the_output_like_the_scope():
    scope, sim, _ = open_scope()
    sim.write_raw(b"*OPC?\n")
    sim.device_clear()  # "clear the input and output buffers" (Programmer's Guide, ch. 3)
    assert scope.get_timebase() == pytest.approx(1e-4)


def test_54600_digitizes_only_in_normal_timebase_mode():
    scope, sim, _ = open_scope()
    scope.set_timebase_mode("roll")
    with pytest.raises(CommandError, match="ROLL mode"):
        scope.read_waveform(1)
    assert sim.digitize_count == 0


def test_54600_waveforms():
    scope, sim, sent = open_scope()
    wave = scope.read_waveform(1)
    assert len(wave["volts"]) == 4000 and len(wave["time"]) == 4000
    assert wave["time"][0] == pytest.approx(-5e-4) and wave["time"][1] - wave["time"][0] == \
        pytest.approx(2.5e-7)
    assert max(wave["volts"]) == pytest.approx(0.3, abs=0.004)
    assert min(wave["volts"]) == pytest.approx(-0.3, abs=0.004)
    assert [":WAV:FORM BYTE", ":WAV:POIN 4000", ":DIG CHAN1"] == \
        [s for s in sent if s.startswith((":WAV:FORM", ":WAV:POIN", ":DIG"))]
    assert len(scope.read_waveform(1, 500)["volts"]) == 500
    with pytest.raises(CommandError, match="100, 200, 250"):
        scope.read_waveform(1, 300)
    with pytest.raises(CommandError, match="channel 2 is off"):
        scope.read_waveform(2)
    scope.set_offset(1, 0.1)  # volts are at the probe tip, offset included
    assert max(scope.read_waveform(1)["volts"]) == pytest.approx(0.3, abs=0.004)
    scope.set_timebase(0.01)  # from 10 ms/div: 2000 points, 1000 with channels 1 and 2
    assert len(scope.read_waveform(1)["volts"]) == 2000
    scope.set_channel_display(2, True)
    assert len(scope.read_waveform(1)["volts"]) == 1000
    scope.set_channel_display(2, False)
    scope.set_timebase(1e-4)
    scope.set_channel_display(3, True)
    captured = scope.capture()
    assert set(captured) == {"CH1", "CH3"} and sent.count(":DIG CHAN1,CHAN3") == 1
    assert max(captured["CH3"]["volts"]) == 0
    assert sim.errors == []


def test_54602b_takes_2000_points_and_sends_17_measurements():
    scope, sim, sent = open_scope("hp.54602b")
    assert scope.model == "54602B" and scope.module == 1
    assert len(scope.read_waveform(1)["volts"]) == 2000  # as many as it takes
    assert ":WAV:POIN 2000" in sent
    with pytest.raises(CommandError, match="the 54602B sends 100, .*, 2000 points"):
        scope.read_waveform(1, 4000)
    assert set(scope.capture()) == {"CH1"}
    scope.set_channel_display(2, True)  # channels 1 and 2 on: 1000
    assert len(scope.read_waveform(2)["volts"]) == 1000
    with pytest.raises(CommandError, match="at most 1000 points while channels 1 and 2"):
        scope.read_waveform(1, 2000)
    assert {k: len(v["volts"]) for k, v in scope.capture().items()} == {"CH1": 1000,
                                                                       "CH2": 1000}
    scope.set_channel_display(1, False)
    scope.set_channel_display(2, False)
    scope.set_channel_display(3, True)  # the source is picked before the points
    assert len(scope.read_waveform(3)["volts"]) == 2000
    scope.set_channel_display(1, True)
    scope.set_timebase_mode("roll")
    with pytest.raises(CommandError, match="ROLL mode"):
        scope.read_waveform(1)
    scope.set_timebase_mode("normal")
    everything = scope.measure_all(1)  # 17 values, the first 14 named
    assert len(everything) == 14 and everything["frequency"] == 1000
    assert len(scope.get_setup()) == 2 * 173
    scope.set_tv_trigger("vert")
    assert sim.errors == []


def test_54600_block_reads_check_the_length():
    from benchloom_plugin_hp.hp54600 import _block

    assert _block(b"#800000003abc\n") == b"abc"
    with pytest.raises(CommandError, match="announced 5 bytes and sent 3"):
        _block(b"#800000005abc")
    with pytest.raises(CommandError, match="expected a #-block"):
        _block(b"+0\n")


def test_54600_measurements():
    scope, sim, sent = open_scope()
    assert scope.measure_frequency(1) == 1000
    assert scope.measure_period(1) == pytest.approx(1e-3)
    assert scope.measure_pulse_width(1) == pytest.approx(5e-4)
    assert scope.measure_negative_width(1) == pytest.approx(5e-4)
    assert scope.measure_rise_time(1) == pytest.approx(scope.measure_fall_time(1))
    assert scope.measure_vpp(1) == pytest.approx(0.6)
    assert scope.measure_duty_cycle(1) == 50
    assert scope.measure_vrms(1) == pytest.approx(0.3 / 2 ** 0.5)
    assert scope.measure_vmax(1) == pytest.approx(0.3)
    assert scope.measure_vmin(1) == pytest.approx(-0.3)
    assert scope.measure_vtop(1) == pytest.approx(0.3)
    assert scope.measure_vbase(1) == pytest.approx(-0.3)
    assert scope.measure_vaverage(1) == 0
    assert ":MEAS:RISE?" in sent and ":MEAS:SOUR CHAN1" in sent
    assert sent.count(":DIG CHAN1") == 14  # each measurement acquires first
    assert scope.voltage_at(1, 2.5e-4) == pytest.approx(0.3)
    assert scope.time_at(1, 0.15) == pytest.approx(1 / 12 * 1e-3)
    assert scope.time_at(1, 0.15, "falling", 2) == pytest.approx(5 / 12 * 1e-3 + 1e-3)
    assert ":MEAS:TVOL? 0.15,-2" in sent
    with pytest.raises(CommandError, match="rising or falling"):
        scope.time_at(1, 0.15, "up")
    everything = scope.measure_all(1)
    assert list(everything)[:3] == ["frequency", "period", "pulse_width"]
    assert len(everything) == 14 and everything["vpp"] == pytest.approx(0.6)
    scope.set_channel_display(2, True)
    with pytest.raises(CommandError, match="cannot measure the frequency of channel 2"):
        scope.measure_frequency(2)
    assert scope.measure_vpp(2) == 0
    assert set(scope.measure_all(2)) == {"vpp", "vrms", "vmax", "vmin", "vaverage"}
    scope.set_channel_display(2, False)
    with pytest.raises(CommandError, match="channel 2 is off"):
        scope.measure_vpp(2)
    assert sim.errors == []


def test_54600_display_system_and_setup():
    scope, sim, sent = open_scope()
    scope.show_message("TEST 1")
    assert sim.text == "TEST 1"
    with pytest.raises(CommandError, match="room for 62"):
        scope.show_message("X" * 63)
    scope.display_text("TOP")
    assert sent[-4:-1] == [":DISP:ROW 1", ":DISP:COL 0", ':DISP:LINE "TOP"']
    scope.display_text("X" * 63, 20)
    scope.display_text("MIDDLE", 10, 20)
    assert sim.screen == {1: "TOP", 20: "X" * 63, 10: " " * 20 + "MIDDLE"}
    with pytest.raises(CommandError, match="room for 3 here"):
        scope.display_text("ABCD", 2, 60)
    with pytest.raises(CommandError, match="row is 1 to 20"):
        scope.display_text("A", 21)
    with pytest.raises(CommandError, match="column is 0 to 62"):
        scope.display_text("A", 1, 63)
    with pytest.raises(CommandError, match="printable ASCII"):
        scope.display_text("5 µs")
    scope.display_normal()
    assert sim.text == "" and sim.screen == {} and sent[-2] == ":DISP:TEXT BLAN"
    scope.set_front_panel_lock(True)
    assert sim.locked
    assert scope.self_test() is True
    scope.set_channel_display(2, True)
    setup = scope.get_setup()
    assert len(setup) == 2 * 129
    scope.reset()
    assert not sim.shown[2]
    scope.set_setup(setup)
    assert sim.shown[2]
    with pytest.raises(CommandError, match="hex string"):
        scope.set_setup("xyz")
    assert scope.identify() == "54601A: 0.0001 s/div, trigger auto_level"
    assert scope.idn().startswith("HEWLETT-PACKARD,54601A")
    assert sim.errors == []


def test_54600_test_automation_module():
    scope, sim, sent = open_scope()
    assert scope.mask_test() == "fail_both"
    assert scope.get_sequence_step() == 1
    scope.set_sequence_step(5)
    scope.sequence_next()
    assert scope.get_sequence_step() == 6
    scope.sequence_previous()
    scope.sequence_reset()
    assert sim.sequence_step == 1
    scope.module = 0  # a 54650A HP-IB interface module has no sequencer
    with pytest.raises(CommandError, match="54655A or 54656A"):
        scope.mask_test()


def test_54600_reports_every_error_in_the_queue():
    scope, sim, _ = open_scope()
    scope.write(":CHAN3:RANG 2")
    scope.write(":FOO")
    with pytest.raises(CommandError, match=r"-104 \(data type error\), -113 \(undefined "
                                           r"header\)"):
        scope.check_errors()
    scope.check_errors()  # the queue is empty again
    scope.write(":FOO")
    assert scope.get_error() == "-113 (undefined header)"
    assert scope.get_error() == "+0"


def test_54600_unknown_queries_get_no_reply_like_the_scope():
    scope, sim, _ = open_scope()
    with pytest.raises(TimeoutError):
        scope.query(":MEAS:VAMP?")
    assert sim.errors == ["-113"]
