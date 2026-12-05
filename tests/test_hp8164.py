# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""HP / Agilent 8163A/B, 8164A/B and 8166A/B lightwave mainframes, on their simulator."""

import pytest

from benchloom.discovery import match_idn
from benchloom.engine import open_device
from benchloom.plugin import CommandError, PluginRegistry, model_variant
from benchloom.project import DeviceConfig

REGISTRY = PluginRegistry.default()


def open_sim(device_id="hp.8164", resource="sim://", **settings):
    device = open_device(REGISTRY, DeviceConfig("optical", device_id, resource, settings))
    return device, device.transport


def test_reads_the_slots_and_refuses_empty_ones():
    frame, _ = open_sim()
    assert frame.call("get_modules") == {1: "81576A", 3: "81592S", 4: "81571A"}
    assert "81592S" in frame.call("get_module_identity", 3)
    with pytest.raises(CommandError, match="slot 2 of the 8164A is empty"):
        frame.call("get_attenuation", 2)
    with pytest.raises(CommandError, match="maximum"):
        frame.call("get_attenuation", 5)  # the 8164A/B has slots 0 to 4


def test_models_have_their_own_slots():
    small, _ = open_sim("hp.8163")
    assert small.call("get_modules") == {1: "81635A", 2: "81576A"}
    with pytest.raises(CommandError, match="minimum"):
        small.call("read_power", 0)  # slot 0 is the 8164's back slot only
    big, _ = open_sim("hp.8166")
    assert big.call("get_modules")[5] == "81656A"
    big.call("get_attenuation", 2)  # within 1 to 17


def test_checks_the_model_and_is_found_by_its_idn():
    from benchloom_plugin_hp.hp8164 import HP8164, HP8164Sim

    HP8163 = model_variant(HP8164, "8163A/B")
    with pytest.raises(CommandError, match="not as an 8163A/B mainframe"):
        HP8163(HP8164Sim()).connect()
    found = match_idn("HEWLETT-PACKARD,HP8164A,DE40706535,V4.02(1290)", REGISTRY)
    assert [m.device_id for m in found] == ["hp.8164"]
    found = match_idn("Keysight Technologies,8164B,DE42100168,V5.25(72634)", REGISTRY)
    assert [m.device_id for m in found] == ["hp.8164"]
    found = match_idn("Agilent Technologies,8166B,DE1,V5.25", REGISTRY)
    assert [m.device_id for m in found] == ["hp.8166"]


def test_connect_clears_old_errors():
    from benchloom_plugin_hp.hp8164 import HP8164, HP8164Sim

    sim = HP8164Sim()
    sim.errors.append('-303,"Module slot empty or slot / channel invalid"')
    frame = HP8164(sim)
    frame.connect()
    frame.set_attenuation(1, 3)  # not failed by the old error


def test_attenuator_settings():
    frame, sim = open_sim()
    frame.call("set_attenuation", 1, 12.345)
    assert frame.call("get_attenuation", 1) == pytest.approx(12.345)
    frame.call("set_attenuation_offset", 1, 1.5)  # moves the attenuation, not the filter
    assert frame.call("get_attenuation", 1) == pytest.approx(13.845)
    frame.call("set_attenuator_wavelength", 1, 1310)
    assert frame.call("get_attenuator_wavelength", 1) == pytest.approx(1310)
    with pytest.raises(CommandError, match="-222"):
        frame.call("set_attenuator_wavelength", 1, 1800)
    frame.call("set_attenuation_speed", 1, 5)
    assert frame.call("get_attenuation_speed", 1) == 5
    frame.call("set_power_control", 1, True)
    assert frame.call("is_power_control_on", 1) is True
    frame.call("set_output_power", 1, -10)
    assert frame.call("get_output_power", 1) == -10
    frame.call("set_attenuator_averaging_time", 1, 0.5)
    assert frame.call("get_attenuator_averaging_time", 1) == 0.5
    # the 81571A has no power control but a reference power; the 81576A the other way
    frame.call("set_reference_power", 4, 3)
    assert frame.call("get_reference_power", 4) == 3
    with pytest.raises(CommandError, match="-301"):
        frame.call("set_reference_power", 1, 3)
    with pytest.raises(CommandError, match="-301"):
        frame.call("set_power_control", 4, True)


def test_a_failed_query_fails_though_it_answers_a_number():
    frame, sim = open_sim()
    sim_frame = sim  # the 81571A has no power meter, and answers 3.4E+38 anyway
    with pytest.raises(CommandError, match="READ4:CHAN1:POW\\?.*-301"):
        frame.call("read_power", 4)
    assert sim_frame.errors == []


def test_attenuator_power_meter_reads_through_the_shutter():
    frame, _ = open_sim(resource="sim://?input_dbm=-10")
    with pytest.raises(CommandError, match="-261.*no light"):
        frame.call("read_power", 1)  # shutter closed: no dBm value, as on the bench
    frame.call("set_attenuator_unit", 1, "W")
    assert frame.call("read_power", 1) < 0
    frame.call("set_attenuator_unit", 1, "dBm")
    frame.call("set_attenuation", 1, 5)
    frame.call("set_shutter", 1, True)
    assert frame.call("is_shutter_open", 1) is True
    assert frame.call("read_power", 1) == pytest.approx(-15)
    assert frame.call("fetch_power", 1) == pytest.approx(-15)


def test_switch_routes():
    frame, _ = open_sim()
    assert frame.call("get_route", 3) == "A,1"
    assert frame.call("get_route", 3, 2) == "B,2"
    assert frame.call("get_switch_ports", 3, 2) == "B,B;1,2"
    assert frame.call("get_switch_routes", 3) == ["A,1", "A,2"]
    frame.call("set_route", 3, "a", 2)
    assert frame.call("get_route", 3) == "A,2"
    with pytest.raises(CommandError, match="-220"):
        frame.call("set_route", 3, "A", 3)
    with pytest.raises(CommandError, match="letter"):
        frame.call("set_route", 3, "AB", 1)


def test_power_meter():
    frame, _ = open_sim("hp.8166", "sim://?input_dbm=-20")
    assert frame.call("read_power", 1) == pytest.approx(-20)
    assert frame.call("read_power", 1, 2) == pytest.approx(-20)  # the dual sensor's 2nd
    frame.call("set_power_unit", 1, "W")
    assert frame.call("get_power_unit", 1) == "W"
    assert frame.call("read_power", 1) == pytest.approx(1e-5)
    frame.call("set_power_unit", 1, "dBm")
    frame.call("set_power_wavelength", 1, 1310)
    assert frame.call("get_power_wavelength", 1) == pytest.approx(1310)
    frame.call("set_averaging_time", 1, 0.5)
    assert frame.call("get_averaging_time", 1) == 0.5
    frame.call("set_range", 1, -30)
    assert frame.call("get_range", 1) == -30
    assert frame.call("is_auto_range", 1) is False
    with pytest.raises(CommandError, match="one of"):
        frame.call("set_range", 1, -35)
    frame.call("set_auto_range", 1, True)
    frame.call("set_reference", 1, -25)
    frame.call("set_relative", 1, True)
    assert frame.call("read_power", 1) == pytest.approx(5)
    frame.call("zero_power_meter", 1)


def test_dual_sensor_channel_2_goes_through_channel_1():
    # as an 81635A in an 8164B on the bench: READ and the averaging time only on
    # channel 1 (-306 on channel 2), and auto-range off on 1 is off on 2 too
    frame, sim = open_sim("hp.8166", "sim://?input_dbm=-20")
    assert frame.call("read_power", 1, 2) == pytest.approx(-20)
    assert frame.call("query", "READ1:CHAN2:POW?") == "+3.40282300E+038"
    assert frame.call("get_error").startswith("-306,")
    frame.call("set_averaging_time", 1, 0.5)
    assert frame.call("get_averaging_time", 1) == 0.5
    frame.call("set_range", 1, -30)
    assert frame.call("is_auto_range", 1, 2) is False
    frame.call("set_range", 1, -20, 2)
    assert frame.call("get_range", 1, 2) == -20 and frame.call("get_range", 1) == -30


def test_lasers_and_what_a_test_leaves_on():
    frame, sim = open_sim("hp.8166")
    frame.call("set_laser", 5, True)
    assert frame.call("is_laser_on", 5) is True
    frame.call("set_laser_power", 5, 3)
    assert frame.call("get_laser_power", 5) == 3
    frame.call("set_laser_attenuation", 5, 2)
    assert frame.call("get_laser_attenuation", 5) == 2
    assert frame.call("get_laser_wavelength", 5) == pytest.approx(1550)
    with pytest.raises(CommandError, match="-301"):
        frame.call("set_laser_wavelength", 5, 1310)  # a Fabry-Perot laser is fixed
    frame.call("set_shutter", 2, True)
    frame.close()
    assert sim.state[(5, 1)]["laser"] == 0
    assert sim.state[(2, 1)]["shutter"] == 0

    frame, sim = open_sim("hp.8166", leave_output_on=True)
    frame.call("set_laser", 5, True)
    frame.close()
    assert sim.state[(5, 1)]["laser"] == 1


def test_mainframe_commands():
    frame, sim = open_sim()
    assert frame.call("is_locked") is True
    frame.call("set_lock", False)
    assert frame.call("is_locked") is False
    with pytest.raises(CommandError, match="-221"):
        frame.call("set_lock", True, 1111)
    assert frame.call("self_test") == []
    frame.call("set_display", False)
    sim.opc_busy = 3
    frame.call("wait_complete")
    frame.call("zero_attenuator", 1)
    frame.call("preset")
