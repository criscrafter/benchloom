# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
import math

import pytest

from benchloom.engine import open_device
from benchloom.plugin import CommandError, PluginRegistry
from benchloom.project import DeviceConfig

REGISTRY = PluginRegistry.default()


def open_psu(device="toellner.toe8951", version="", **settings):
    """A supply on the simulator, a -80 unless ``version`` names another one; the
    driver reads the version from *IDN? at connect."""
    psu = open_device(REGISTRY, DeviceConfig("psu", device, "sim://", settings))
    sim = psu.transport
    if version:
        sim.model = version
        sim.reset()
        psu.connect()
    sent = []
    original = sim.write_raw

    def write_raw(data):
        sent.append(bytes(data).decode("latin-1").strip())
        original(data)

    sim.write_raw = write_raw
    return psu, sim, sent


def driver_classes():
    open_psu()  # loads the plugin
    import benchloom_plugin_toellner.toe8951 as mod

    return mod.TOE8951, mod.TOE8951Sim, mod


def test_toe8951_is_one_device_type_for_all_voltage_versions():
    spec = REGISTRY.devices["toellner.toe8951"]
    assert spec.kind == "psu" and spec.transports == ("serial", "sim")
    assert spec.discovery.idn == "^TOELLNER,TOE8951-"
    assert spec.tested_status == "yes" and "TOE 8951-80" in spec.tested
    assert "-20 (20 V / 40 A)" in spec.description and "-130 (130 V / 6 A)" in spec.description
    assert not [d for d in REGISTRY.devices if d.startswith("toellner.toe8951_")]


def test_connect_clears_goes_remote_checks_the_type_and_resets():
    psu, sim, _ = open_psu()
    assert sim.remote and sim.errors == []
    assert psu.max_volts == 82 and psu.max_amps == 10.1
    assert (psu.min_watts, psu.max_watts) == (20, 410) and (psu.min_ovp, psu.max_ovp) == (3, 88)
    assert psu.identify() == "TOE8951-80 (firmware 1.21-1.20): 0 V, 0 A, output off"
    TOE8951, TOE8951Sim, _ = driver_classes()
    two = TOE8951Sim()
    two.model = "TOE8952-40"
    with pytest.raises(CommandError, match="this is a TOE8952-40: pick the Toellner TOE 8952 "
                                           "device type, not the TOE 8951"):
        type(psu)(two).connect()
    odd = TOE8951Sim()
    odd.model = "TOE8951-99"
    with pytest.raises(CommandError, match="a voltage version this driver does not know"):
        type(psu)(odd).connect()
    with pytest.raises(CommandError, match="not connected"):
        TOE8951(TOE8951Sim()).ratings
    forty, sim40, _ = open_psu(version="TOE8951-40")
    assert forty.model == "TOE8951-40" and forty.max_volts == 41
    assert forty.ratings.amp_step == 0.005


def test_connect_order_device_clear_then_remote_then_clear():
    TOE8951, TOE8951Sim, _ = driver_classes()
    sim = TOE8951Sim()
    sim.errors.append('-113,"Undefined header"')
    sent = []
    original = sim.write_raw
    sim.write_raw = lambda data: (sent.append(bytes(data)), original(data))
    TOE8951(sim).connect()
    assert sent[0] == b"\x03" and sent[1].strip() == b"SYST:REM" and sent[2].strip() == b"*CLS"
    assert sim.errors == []


def test_in_local_every_setting_is_refused_with_201():
    _, TOE8951Sim, _ = driver_classes()
    sim = TOE8951Sim()
    assert sim.query("*IDN?").startswith("TOELLNER,TOE8951-80,")
    sim.write("*CLS")
    sim.write("VOLT 1")
    assert sim.query("SYST:ERR?") == '-201,"Invalid while in local"'
    assert sim.query("SYST:ERR?") == '0,"No error"'  # the same error is queued once
    sim.write("SYST:REM")
    sim.write("VOLT 1")
    assert sim.query("VOLT?") == "001.00"


def test_device_clear_answers_dcl_and_drops_pending_replies():
    _, TOE8951Sim, _ = driver_classes()
    sim = TOE8951Sim()
    sim.write("*IDN?")
    sim.write_raw(b"\x03")
    assert sim.read() == "&DCL"


def test_the_queue_keeps_each_error_once():
    psu, sim, _ = open_psu()
    for _ in range(5):
        sim.write("FOO")
        sim.write("VOLT 99")
    assert sim.errors == ['-113,"Undefined header"', '-222,"Data out of range"']


def test_unknown_query_gets_no_reply_and_raw_query_recovers():
    psu, sim, _ = open_psu()
    with pytest.raises(CommandError, match=r"no reply to '\*OPT\?': -113 Undefined header"):
        psu.query("*OPT?")
    assert sim.errors == []
    assert psu.query("VOLT?") == "000.00"


def test_setpoints_and_steps():
    psu, sim, sent = open_psu()
    psu.set_voltage(12.34)
    psu.set_current(0.05)
    assert psu.get_voltage_setting() == 12.34 and psu.get_current_setting() == 0.05
    assert "VOLT 12.34" in sent
    with pytest.raises(CommandError, match="steps of 0.02 V .* use 12.34 or 12.36 V"):
        psu.set_voltage(12.35)
    with pytest.raises(CommandError, match="steps of 0.002 A .* use 0 or 0.002 A"):
        psu.set_current(0.001)
    with pytest.raises(CommandError, match="takes 0 to 82 V"):
        psu.set_voltage(83)
    with pytest.raises(CommandError, match="takes 0 to 82 V"):
        psu.set_voltage(-1)
    with pytest.raises(CommandError, match="takes 0 to 10.1 A"):
        psu.set_current(10.2)
    psu.set_voltage(82)
    twenty, _, _ = open_psu(version="TOE8951-20")
    twenty.set_voltage(12.345)  # 5 mV steps
    with pytest.raises(CommandError, match="steps of 0.01 A"):
        twenty.set_current(0.005)
    assert sim.errors == []


def test_the_simulator_rounds_and_clamps_like_the_supply():
    psu, sim, _ = open_psu()
    for raw, value in (("12.349", "012.34"), ("12.35", "012.36"), ("-1", "000.00"),
                       ("82.004", "082.00")):
        sim.write(f"VOLT {raw}")
        assert sim.query("VOLT?") == value
    sim.write("CURR 0.001")
    assert sim.query("CURR?") == "00.002"
    sim.write("VOLT 82.01")
    sim.write("VOLT 12V")
    sim.write("VOLT abc")
    assert sim.errors == ['-222,"Data out of range"', '-101,"Invalid character"',
                          '-220,"Parameter error"']
    sim.errors.clear()
    sim.write("VOLT 10")
    sim.write("VOLT:LIM 5")  # lowers the setpoint without a word
    assert sim.query("VOLT?") == "005.00" and sim.errors == []
    sim.write("VOLT 6")
    assert sim.errors == ['552,"Setting limited"']


def test_limits_are_checked_against_the_setpoints():
    psu, sim, _ = open_psu()
    psu.set_voltage(12.34)
    psu.set_voltage_limit(20)
    assert psu.get_voltage_limit() == 20
    with pytest.raises(CommandError, match="above the voltage limit 20 V"):
        psu.set_voltage(25)
    with pytest.raises(CommandError, match="below the voltage setpoint 12.34 V"):
        psu.set_voltage_limit(10)
    psu.set_current(0.5)
    psu.set_current_limit(2)
    with pytest.raises(CommandError, match="above the current limit 2 A"):
        psu.set_current(3)
    with pytest.raises(CommandError, match="below the current setpoint 0.5 A"):
        psu.set_current_limit(0.4)
    assert psu.get_current_limit() == 2 and sim.volts == 12.34
    psu.set_power_limit(100.5)
    assert psu.get_power_limit() == 100.5
    for bad, text in ((19.9, "20 to 410 W"), (411, "20 to 410 W"), (100.05, "100 or 100.1 W")):
        with pytest.raises(CommandError, match=text):
            psu.set_power_limit(bad)


def test_ovp():
    psu, sim, _ = open_psu()
    psu.set_voltage(12.34)
    psu.set_ovp(20)
    psu.set_ovp_enabled(True)
    assert psu.get_ovp() == 20 and psu.is_ovp_enabled()
    with pytest.raises(CommandError, match="would trip the overvoltage protection at 20 V"):
        psu.set_voltage(25)
    with pytest.raises(CommandError, match="not above the voltage setpoint 12.34 V"):
        psu.set_ovp(10)
    with pytest.raises(CommandError, match="3 to 88 V"):
        psu.set_ovp(2.9)
    with pytest.raises(CommandError, match="12.3 or 12.4 V"):
        psu.set_ovp(12.35)
    psu.set_ovp_enabled(False)
    psu.set_ovp(10)
    with pytest.raises(CommandError, match="OVP level 10 V is not above"):
        psu.set_ovp_enabled(True)
    # tripping it behind the driver's back: output off, reported once
    psu.set_ovp(20)
    psu.set_ovp_enabled(True)
    psu.set_current(0.5)
    psu.set_output(True)
    sim.write("VOLT 25")
    assert psu.get_error().startswith("504 Overvoltage detection at output (the "
                                      "overvoltage protection tripped")
    assert not psu.is_output_on() and psu.get_mode() == "OFF"
    assert psu.get_tripped_protections() == "over-voltage"
    assert psu.get_tripped_protections() == ""


def test_output_modes_and_measurements():
    psu, sim, _ = open_psu()  # 100 Ω load
    psu.set_voltage(10)
    psu.set_current(0.5)
    psu.set_output(True)
    assert psu.is_output_on() and psu.get_mode() == "CV"
    assert psu.measure_voltage() == 10 and psu.measure_current() == 0.1
    assert psu.measure_power() == 1.0
    psu.set_current(0.05)  # CC: 5 V across 100 Ω; the wait ends when it stops moving
    assert psu.get_mode() == "CC" and psu.measure_voltage() == 5
    psu.set_current(1)
    psu.set_voltage(80)
    psu.set_power_limit(40)  # CP: 40 W into 100 Ω
    assert psu.get_mode() == "CP" and psu.measure_voltage() == pytest.approx(63.25, abs=0.01)
    psu.set_output(False)
    assert psu.get_mode() == "OFF" and psu.measure_voltage() == 0
    assert sim.errors == []


def test_overflow_reads_as_infinity(monkeypatch):
    psu, sim, _ = open_psu()
    monkeypatch.setattr(sim, "_measure", lambda index: lambda arg: "99999.")
    assert math.isinf(psu.measure_voltage())


def test_wait_runs_out_with_a_device_clear_and_no_error_left(monkeypatch):
    psu, sim, sent = open_psu()
    psu.set_current(0.5)
    psu.set_voltage(10)
    psu.set_output(True)
    monkeypatch.setattr(sim, "_state", lambda: (3.0, 0.0, 1))  # stuck at 3 V in CV
    monkeypatch.setattr(type(psu), "_settle_seconds", lambda self, on, target: 0.1)
    with pytest.raises(CommandError, match="did not settle at 20 V within 0.1 s: it reads 3 V"):
        psu.set_voltage(20)
    assert "\x03" in sent[-6:] or any("\x03" in s for s in sent)
    assert sim.errors == []


def test_wait_time_comes_from_current_slew_and_averaging():
    psu, sim, _ = open_psu()
    psu.set_current(0.1)
    psu.set_voltage(80)
    sim.output = True
    slow = psu._settle_seconds(True, 80)
    assert slow == pytest.approx(((0.2 * 1.5 + 0.1) + 1.1e-3 * 80 / 0.1) * 2 + 1)
    psu.set_fast_slew(True)
    assert psu._settle_seconds(True, 80) == pytest.approx((0.4 + 0.1 + 80 / 1000) * 2 + 1)
    psu.set_fast_slew(False)
    psu.set_averaging(True)
    assert psu._settle_seconds(True, 80) == pytest.approx(slow + 2 * 1.3)
    sim.output = False


def test_waits_can_be_turned_off():
    psu, sim, sent = open_psu(wait_for_output=False)
    psu.set_current(0.5)
    psu.set_output(True)
    sent.clear()
    psu.set_voltage(5)
    assert not [s for s in sent if s == "MEAS:VOLT?"]


def test_reset_reapplies_sense_and_averaging_from_the_device_entry():
    psu, sim, sent = open_psu(remote_sense=True, averaging=True)
    assert sim.sense_ext and sim.averaging
    psu.set_remote_sense(False)
    psu.reset()
    assert sim.sense_ext and sim.averaging
    plain, sim2, _ = open_psu()
    sim2.averaging = True  # *RST keeps averaging: the driver sets it from the entry
    plain.reset()
    assert not sim2.averaging and not sim2.sense_ext


def test_other_settings():
    psu, sim, _ = open_psu()
    for setter, getter in (("set_remote_sense", "is_remote_sense"),
                           ("set_fast_slew", "is_fast_slew"),
                           ("set_external_control", "is_external_control"),
                           ("set_averaging", "is_averaging"),
                           ("set_display", "is_display_on")):
        psu.call(setter, True)
        assert psu.call(getter) is True
        psu.call(setter, False)
        assert psu.call(getter) is False
    psu.set_brightness(0.8)
    assert psu.get_brightness() == 0.8
    with pytest.raises(CommandError, match="0.3 or 0.35"):
        psu.set_brightness(0.33)
    psu.beep()
    psu.set_front_panel_lock(True)
    assert sim.locked
    psu.set_front_panel_lock(False)
    assert not sim.locked and sim.remote
    assert sim.errors == []


def test_stored_settings_and_setup():
    psu, sim, _ = open_psu()
    psu.set_voltage(7.5)
    psu.save_state(99)
    psu.set_voltage(3)
    psu.recall_state(99)
    assert psu.get_voltage_setting() == 7.5
    with pytest.raises(CommandError, match="-314 Save/recall memory lost"):
        psu.recall_state(98)
    psu.recall_state(0)
    assert psu.get_setup() == (
        ":VOLT 000.00;:CURR 00.000;:POW 0410.0;:VOLT:PROT:LEV 0088.0;STAT 0;"
        ":VOLT:LIM 082.00;:CURR:LIM 10.100;:SENS:VOLT:DET INT;:EXT 0;:VOLT:SLEW:STAT 0;"
        ":SENS:AVER 0;:OUTP 0")


def test_self_test_returns_the_errors_of_the_bench_unit():
    psu, sim, _ = open_psu()
    result = psu.self_test()
    assert result.startswith("-330 Self-test failed") and "606 Calibration data failed" in result
    assert sim.errors == []


def test_errors_come_with_their_meaning_from_the_manual():
    psu, sim, _ = open_psu()
    sim.write("VOLT 99")
    sim.write("FOO")
    with pytest.raises(CommandError, match=r"-222 Data out of range \(a numeric parameter "
                                           r"is outside the valid range\); -113 Undefined"):
        psu.check_errors()
    assert psu.get_error() == "0 No error"


def test_close_switches_off_unlocks_and_restores_the_language():
    psu, sim, _ = open_psu()
    psu.set_current(0.5)
    psu.set_voltage(5)
    psu.set_output(True)
    psu.set_display(False)
    psu.set_front_panel_lock(True)
    psu.close()
    assert not sim.output and sim.display_on and not sim.remote and not sim.locked
    kept, sim2, _ = open_psu(leave_output_on=True)
    kept.set_current(0.5)
    kept.set_output(True)
    kept.close()
    assert sim2.output and not sim2.remote
    # a supply set to the Toellner short commands: SCPI for the test, COMP afterwards
    TOE8951, TOE8951Sim, _ = driver_classes()
    comp = TOE8951Sim()
    comp.language = "COMP"
    driver = type(psu)(comp)
    driver.connect()
    assert comp.language == "CIIL"
    driver.close()
    assert comp.language == "COMP"


def test_no_reply_to_the_device_clear_says_what_to_check(monkeypatch):
    _, TOE8951Sim, _ = driver_classes()
    psu, _, _ = open_psu()
    sim = TOE8951Sim()
    monkeypatch.setattr(sim, "reply", lambda data: None)
    with pytest.raises(CommandError, match="null-modem"):
        type(psu)(sim).connect()


# --- TOE 8952: two outputs ---------------------------------------------------------


def test_toe8952_is_one_device_type_with_output_arguments():
    spec = REGISTRY.devices["toellner.toe8952"]
    assert spec.kind == "psu" and spec.discovery.idn == "^TOELLNER,TOE8952-"
    assert spec.tested_status == "no"
    assert "-80 (2x 80 V / 5 A)" in spec.description
    psu, _, _ = open_psu("toellner.toe8952", version="TOE8952-20")
    assert psu.model == "TOE8952-20" and psu.ratings.amp_step == 0.005
    commands = type(psu).commands()
    for name in ("set_voltage", "set_current", "measure_voltage", "get_mode", "set_ovp",
                 "set_averaging", "wait_settled", "set_fast_slew"):
        first = commands[name].params[0]
        assert (first.name, first.type, first.min, first.max) == ("output", "integer", 1, 2)
    for name in ("set_output", "is_output_on", "set_tracking", "save_state", "self_test",
                 "set_display", "get_tripped_protections"):
        assert all(p.name != "output" for p in commands[name].params)
    assert "setting steps of the supply's voltage version" in commands["set_current"].doc
    with pytest.raises(CommandError, match="below the minimum of 1"):
        psu.call("set_voltage", 0, 5)


def test_toe8952_connect_resets_both_outputs_and_refuses_an_8951():
    psu, sim, sent = open_psu("toellner.toe8952", averaging=True, remote_sense_2=True)
    assert psu.max_volts == 82 and psu.max_amps == 5.05
    assert (psu.min_watts, psu.max_watts) == (10, 205)
    first, second = sim.parts
    assert first.averaging and second.averaging
    assert not first.sense_ext and second.sense_ext
    assert psu.identify() == ("TOE8952-80 (firmware 1.21-1.20): 1: 0 V, 0 A; 2: 0 V, 0 A, "
                              "outputs off")
    TOE8951, TOE8951Sim, mod = driver_classes()
    with pytest.raises(CommandError, match="this is a TOE8951-80: pick the Toellner TOE "
                                           "8951 device type, not the TOE 8952"):
        mod.TOE8952(TOE8951Sim()).connect()


def test_toe8952_selects_the_output_before_each_command():
    psu, sim, sent = open_psu("toellner.toe8952")
    sent.clear()
    psu.set_current(2, 0.25)
    assert sent[0] == "INST:NSEL 2" and "CURR 0.25" in sent
    psu.set_voltage(1, 12.34)
    psu.set_voltage(2, 3.5)
    assert psu.get_voltage_setting(1) == 12.34 and psu.get_voltage_setting(2) == 3.5
    assert psu.get_current_setting(1) == 0 and psu.get_current_setting(2) == 0.25
    psu.set_ovp(2, 20)
    assert psu.get_ovp(1) == 88 and psu.get_ovp(2) == 20
    with pytest.raises(CommandError, match="steps of 0.001 A .* use 0.001 or 0.002 A"):
        psu.set_current(1, 0.0015)
    with pytest.raises(CommandError, match="takes 0 to 5.05 A"):
        psu.set_current(1, 5.1)
    with pytest.raises(CommandError, match="10 to 205 W"):
        psu.set_power_limit(1, 9.9)
    with pytest.raises(CommandError, match="the TOE8952-80 has outputs 1 and 2"):
        psu.set_voltage(3, 1)
    assert sim.errors == []


def test_toe8952_one_switch_waits_for_both_outputs_and_modes_per_output():
    psu, sim, sent = open_psu("toellner.toe8952")  # 100 Ω on each output
    psu.set_current(1, 0.5)
    psu.set_voltage(1, 10)
    psu.set_current(2, 0.05)
    psu.set_voltage(2, 20)
    sent.clear()
    psu.set_output(True)
    assert "INST:NSEL 1" in sent and "INST:NSEL 2" in sent
    assert psu.is_output_on()
    assert psu.get_mode(1) == "CV" and psu.get_mode(2) == "CC"
    assert psu.measure_voltage(1) == 10 and psu.measure_voltage(2) == 5
    assert psu.measure_current(1) == 0.1 and psu.measure_power(2) == 0.2  # one decimal
    psu.set_output(False)
    assert psu.get_mode(1) == psu.get_mode(2) == "OFF"


def test_toe8952_tracking():
    psu, sim, _ = open_psu("toellner.toe8952")
    with pytest.raises(CommandError, match="output 1 is set to 0 V"):
        psu.set_tracking(True)
    psu.set_voltage(1, 10)
    psu.set_voltage(2, 5)
    psu.set_tracking(True)
    assert psu.is_tracking()
    psu.set_voltage(1, 20)
    assert psu.get_voltage_setting(2) == 10  # half of output 1, as when switched on
    with pytest.raises(CommandError, match="follows output 1 while tracking is on"):
        psu.set_voltage(2, 7)
    psu.set_voltage_limit(2, 30)
    with pytest.raises(CommandError, match="output 2 to about 35 V .* above its voltage "
                                           "limit 30 V"):
        psu.set_voltage(1, 70)
    psu.set_ovp(2, 25)
    psu.set_ovp_enabled(2, True)
    with pytest.raises(CommandError, match="about 25 V .* trip its overvoltage protection"):
        psu.set_voltage(1, 50)
    psu.set_voltage(1, 40)
    assert psu.get_voltage_setting(2) == 20
    # the supply refuses output 2's voltage while tracking (manual 6.3)
    sim.write("INST:NSEL 2")
    sim.write("VOLT 1")
    assert sim.errors == ['-221,"Settings conflict; illegal setting in track mode"']
    sim.errors.clear()
    psu.set_tracking(False)
    psu.set_voltage(2, 7)
    assert psu.get_voltage_setting(2) == 7 and sim.errors == []


def test_toe8952_trips_and_events_per_output():
    psu, sim, _ = open_psu("toellner.toe8952")
    psu.set_current(2, 0.5)
    psu.set_voltage(2, 10)
    psu.set_ovp(2, 15)
    psu.set_ovp_enabled(2, True)
    psu.set_output(True)
    sim.write("INST:NSEL 2")
    sim.write("VOLT 20")  # behind the driver's back
    assert psu.get_error().startswith("504 Overvoltage detection at output")
    assert not psu.is_output_on()
    assert psu.get_tripped_protections() == "over-voltage on output 2"
    assert psu.get_tripped_protections() == ""


def test_toe8952_stored_settings_setup_and_close():
    psu, sim, _ = open_psu("toellner.toe8952")
    psu.set_voltage(1, 7.5)
    psu.set_voltage(2, 2.5)
    psu.set_tracking(True)
    psu.save_state(5)
    psu.recall_state(0)
    assert psu.get_voltage_setting(1) == 0 and not psu.is_tracking()
    psu.recall_state(5)
    assert psu.get_voltage_setting(2) == 2.5 and psu.is_tracking()
    setup = psu.get_setup()
    assert setup.startswith(":INST OUT1;:VOLT 007.50;") and ";:INST OUT2;:VOLT 002.50;" in setup
    assert setup.endswith(";:SENS:AVER 0;:OUTP:TRAC 1;:OUTP 0")
    for setter, getter in (("set_remote_sense", "is_remote_sense"),
                           ("set_fast_slew", "is_fast_slew"),
                           ("set_external_control", "is_external_control"),
                           ("set_averaging", "is_averaging")):
        psu.call(setter, 2, True)
        assert psu.call(getter, 2) is True and psu.call(getter, 1) is False
        psu.call(setter, 2, False)
    psu.set_current(1, 0.5)
    psu.set_tracking(False)
    psu.set_output(True)
    psu.close()
    assert not sim.output and not sim.remote and sim.errors == []
