# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
import pytest

from benchloom.engine import open_device
from benchloom.plugin import CommandError, PluginRegistry
from benchloom.project import DeviceConfig
from benchloom.transports import PrologixTransport

REGISTRY = PluginRegistry.default()


def open_gen(resource="sim://", **settings):
    gen = open_device(REGISTRY, DeviceConfig("gen", "hp.33120a", resource, settings))
    return gen, gen.transport


def record(sim):
    sent = []
    original = sim.write
    sim.write = lambda text: (sent.append(text), original(text))
    return sent


def test_connect_checks_the_model_and_sets_vpp():
    gen, sim = open_gen()
    assert sim.unit == "VPP" and not gen.phase_lock
    assert gen.identify().startswith("HEWLETT-PACKARD,33120A")


def test_apply_and_read_back():
    gen, sim = open_gen()
    gen.apply("square", 2000, 2.0, 0.5)
    assert gen.get_setup() == {"waveform": "square", "frequency": 2000.0,
                               "amplitude": 2.0, "offset": 0.5}
    assert gen.get_waveform() == "square"
    assert gen.get_frequency() == 2000 and gen.get_amplitude() == 2.0
    assert gen.get_offset() == 0.5


def test_apply_noise_sends_default_frequency():
    gen, sim = open_gen()
    sent = record(sim)
    gen.apply("noise", 1000, 1.0)
    assert "APPL:NOIS DEF, 1 VPP, 0 V" in sent


def test_set_dc():
    gen, sim = open_gen()
    gen.set_dc(-1.25)
    assert sim.shape == "DC" and sim.offset == -1.25


def test_out_of_range_reports_the_range():
    gen, sim = open_gen()
    gen.set_waveform("triangle")
    with pytest.raises(CommandError, match=r"-222.*allowed now: 0.0001 to 100000"):
        gen.set_frequency(20e6)
    assert sim.freq == 1e3


def test_adjusted_setting_is_reported_with_its_new_value():
    gen, sim = open_gen()
    gen.set_waveform("triangle")
    with pytest.raises(CommandError, match=r"frequency has been adjusted.*now frequency 100000 Hz"):
        gen.set_frequency(1e6)  # as on the bench: adjusted, not refused
    gen.set_waveform("sine")
    gen.set_frequency(1e6)
    with pytest.raises(CommandError, match="frequency has been adjusted"):
        gen.set_waveform("triangle")
    assert sim.freq == 100e3
    assert sim.errors == []  # the whole queue was read


def test_amplitude_units():
    gen, sim = open_gen()
    sent = record(sim)
    gen.set_amplitude(0.5, "vrms")
    assert "VOLT 0.5 VRMS" in sent
    assert gen.get_amplitude() == pytest.approx(1.41421, rel=1e-4)
    with pytest.raises(CommandError, match="above 0"):
        gen.set_amplitude(0)


def test_load_setting():
    gen, sim = open_gen()
    gen.set_load("high_z")
    assert gen.get_load() == "high_z"
    gen.set_load("50")
    assert gen.get_load() == "50"


def test_limits_follow_the_waveform():
    gen, sim = open_gen()
    gen.set_waveform("ramp")
    limits = gen.get_limits()
    assert limits["frequency_max"] == 100e3 and limits["amplitude_max"] == 10.0


def test_one_modulation_at_a_time_without_errors():
    gen, sim = open_gen()
    gen.set_am(80, 200, "triangle")
    assert sim.mod["AM"] and sim.values["AM:DEPT"] == 80
    gen.set_fm(500, 5)
    assert sim.mod["FM"] and not sim.mod["AM"]
    gen.set_burst(3, rate=50)
    assert gen.get_modulation() == "burst" and sim.values["BM:NCYC"] == 3
    gen.set_burst(0)
    assert sim.values["BM:NCYC"] == float("inf")
    gen.set_fsk(5000, 20)
    gen.set_sweep(100, 10e3, 2, "log")
    assert gen.get_modulation() == "sweep" and sim.values["SWE:SPAC"] == "LOG"
    gen.apply("sine", 1000, 1)  # ends modulation without -221
    assert gen.get_modulation() == "none"
    gen.set_am(50)
    gen.stop_modulation()
    assert gen.get_modulation() == "none"


def test_modulation_range_error_names_the_range():
    gen, sim = open_gen()
    with pytest.raises(CommandError, match="allowed now: 0 to 120"):
        gen.set_am(130)


def test_trigger():
    gen, sim = open_gen()
    gen.set_trigger_source("bus")
    gen.trigger()
    assert sim.values["TRIG:SOUR"] == "BUS" and sim.triggers == 1


def test_arb_download_store_select_delete():
    gen, sim = open_gen()
    points = [0, 0.5, 1, 0.5, 0, -0.5, -1, -0.5]
    gen.load_arb(points, "tri_8")
    assert sim.volatile == points and sim.stored["TRI_8"] == points
    gen.select_arb("tri_8")
    assert sim.shape == "USER" and sim.arb == "TRI_8"
    assert "TRI_8" in gen.list_arbs() and gen.get_arb_free() == 3
    with pytest.raises(CommandError, match="787"):
        gen.delete_arb("TRI_8")  # it is being output
    gen.select_arb("sinc")
    gen.delete_arb("TRI_8")
    assert gen.get_arb_free() == 4


def test_arb_checks_before_sending():
    gen, sim = open_gen()
    sent = record(sim)
    with pytest.raises(CommandError, match="8 to 16000 points"):
        gen.load_arb([0, 1, 0])
    with pytest.raises(CommandError, match="not an arb name"):
        gen.load_arb([0] * 8, "1abc")
    with pytest.raises(CommandError, match="not an arb name"):
        gen.load_arb([0] * 8, "toolongname")
    with pytest.raises(CommandError, match="built in"):
        gen.delete_arb("sinc")
    assert sent == []
    with pytest.raises(CommandError, match="-222"):  # the generator refuses it
        gen.load_arb([0] * 7 + [1.5])
    assert sim.volatile == []


def test_arb_ramp_over_the_whole_record_is_reported():
    gen, sim = open_gen()
    ramp = [2 * i / 99 - 1 for i in range(100)]
    with pytest.raises(CommandError, match="0.000244.*instead of 1.*start the points elsewhere"):
        gen.load_arb(ramp, "ramp")
    assert "RAMP" not in sim.stored
    gen.load_arb(ramp[50:] + ramp[:50], "ramp")  # started mid-way: fine
    assert "RAMP" in sim.stored


def test_system_commands():
    gen, sim = open_gen()
    gen.show_text("it's ok")
    assert sim.text == "it's ok"
    gen.clear_text()
    gen.set_display(False)
    assert not sim.display
    gen.save_state(2)
    gen.recall_state(0)
    assert gen.self_test() is True
    assert gen.get_version() == "1993.0"


def test_phase_lock_needs_option_001():
    gen, sim = open_gen()
    with pytest.raises(CommandError, match="Option 001"):
        gen.set_phase(90)
    gen, sim = open_gen("sim://?option=1")
    gen.set_phase(-90)
    assert gen.get_phase() == pytest.approx(-90, abs=1e-3)
    assert gen.is_phase_locked()
    gen.set_phase_reference()
    gen.set_trigger_output(True)
    gen.send_trigger_pulse()


def test_close_ends_modulation_and_sets_0_v():
    gen, sim = open_gen()
    gen.set_am(50)
    gen.close()
    assert sim.shape == "DC" and sim.offset == 0 and not any(sim.mod.values())
    gen, sim = open_gen(leave_output_on=True)
    gen.apply("sine", 1000, 1)
    gen.close()
    assert sim.shape == "SIN"


def test_prologix_write_long_sends_pieces_as_one_message():
    class Port:
        def __init__(self):
            self.data = b""

        def write(self, data):
            self.data += data

    transport = PrologixTransport("COM1", 10)
    transport._serial = Port()
    transport.adapter_version = "AR488"
    text = "DATA VOLATILE, " + ",".join(["0.1234"] * 40)
    transport.write_long(text)
    lines = transport._serial.data.split(b"\n")[:-1]
    assert lines[:2] == [b"++eoi 0", b"++eos 3"]
    assert lines[-3:-1] == [b"++eoi 1", b"++eos 0"]
    pieces = [line for line in lines if not line.startswith(b"++")]
    assert all(len(p) <= 100 for p in pieces)
    assert b"".join(pieces).decode() == text
    transport._serial = Port()
    transport.write_long("*IDN?")
    assert transport._serial.data == b"*IDN?\n"
