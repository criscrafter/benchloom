# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
import math

import pytest

from benchloom.engine import open_device, run_project
from benchloom.modbus import crc16, crc_ok, with_crc
from benchloom.plugin import CommandError, PluginRegistry, model_variant
from benchloom.plugins.kunkin.simulator import KP184Sim
from benchloom.transports import RawSimTransport
from benchloom.project import DeviceConfig, Project, create_project

REGISTRY = PluginRegistry.default()


def open_sim(device_id, **settings):
    """Open a device on its simulator; also return the simulator for inspection."""
    device = open_device(REGISTRY, DeviceConfig("dev", device_id, "sim://", settings))
    return device, device.transport


def record_writes(transport):
    """Make the transport remember every frame written to it."""
    sent = []
    original = transport.write_raw

    def write_raw(data):
        sent.append(bytes(data))
        original(data)

    transport.write_raw = write_raw
    return sent


# --- Modbus / KP184 ------------------------------------------------------------------
def test_modbus_crc():
    # the textbook example: read one holding register of device 1
    assert with_crc(bytes.fromhex("010300000001")) == bytes.fromhex("01030000000184 0a")
    assert crc16(b"123456789") == 0x4B37
    assert crc_ok(bytes.fromhex("01030000000184 0a"))
    assert crc_ok(bytes.fromhex("0103000000010a84"))  # high byte first is accepted too
    assert not crc_ok(bytes.fromhex("01030000000184 0b"))


def test_kp184_frames_match_the_protocol():
    load, sim = open_sim("kunkin.kp184")
    sent = record_writes(sim)
    load.set_input(True)
    load.set_voltage(12)
    load.measure_voltage()
    assert sent[0] == with_crc(bytes.fromhex("0106010e00010400000001"))
    assert sent[1] == with_crc(bytes.fromhex("010601120001040000 2ee0"))  # 12000 mV
    assert sent[2] == with_crc(bytes.fromhex("010301220004"))



def test_kp184_write_acknowledgement_is_checked():
    # A real KP184 answers a write with 8 bytes: address, 06, register, low 16 bits
    # of the value, CRC. Anything else is reported.
    load, sim = open_sim("kunkin.kp184")
    load.set_current(1.234)
    assert sim.handle_bytes(with_crc(bytes.fromhex("0106011600010400 0004d2"))) ==         with_crc(bytes.fromhex("0106011604d2"))
    sim.handle_bytes = lambda data: with_crc(bytes.fromhex("0106011600 00"))
    with pytest.raises(CommandError, match="unexpected reply"):
        load.set_current(1.234)


def test_kp184_reports_a_mode_it_did_not_take():
    # Seen on hardware with the battery test active: CV is acknowledged, but the load
    # stays in CC.
    load, sim = open_sim("kunkin.kp184")
    original = sim._read
    sim._read = lambda register: 1 if register == 0x0110 else original(register)
    with pytest.raises(CommandError, match="did not switch to CV mode"):
        load.set_mode("CV")


def test_kp184_masks_the_remote_flag():
    load, sim = open_sim("kunkin.kp184")
    load.set_mode("CR")
    assert sim._read(0x0110) & 0x10000000
    assert load.get_mode() == "CR" and not load.is_input_on()


def test_kp184_works_through_an_echoing_rs485_adapter():
    load = open_device(REGISTRY, DeviceConfig("eload", "kunkin.kp184", "sim://?echo=1"))
    load.constant_current(2)
    load.set_input(True)  # writes 1: its acknowledgement begins like the request
    assert load.is_input_on() and load.get_mode() == "CC"
    assert load.measure_current() == pytest.approx(2, abs=0.01)
    assert load.read_raw_register(0x0116) == 2000


def test_kp184_keeps_a_reply_that_only_begins_like_the_request():
    load, sim = open_sim("kunkin.kp184")
    sent = with_crc(bytes.fromhex("0106010e00010400000001"))
    reply = sent[:8]  # same first bytes, but not a copy of the whole request
    assert load._skip_echo(sent, reply, 8) == reply


class Rs485Bus(RawSimTransport):
    """Several simulated KP184s on one RS-485 bus; each answers its own address."""

    scheme = "serial"
    opened = []

    def __init__(self, **options):
        super().__init__(**options)
        self.loads = {n: KP184Sim(address=str(n)) for n in (1, 2)}
        self.closed = 0
        Rs485Bus.opened.append(self)

    def handle_bytes(self, data):
        replies = [load.answer(data) for load in self.loads.values()]
        return next((r for r in replies if r), None)

    def close(self):
        self.closed += 1


def test_two_kp184s_share_one_rs485_port(tmp_path, monkeypatch):
    import benchloom.engine as engine

    monkeypatch.setattr(engine, "open_transport", lambda resource, simulator=None: Rs485Bus())
    Rs485Bus.opened.clear()
    project = create_project(tmp_path / "bus")
    project.devices = {
        "load1": DeviceConfig("load1", "kunkin.kp184", "serial://COM9?baud=9600", {"address": 1}),
        "load2": DeviceConfig("load2", "kunkin.kp184", "serial://COM9?baud=9600", {"address": 2}),
    }
    project.save()
    (project.path / "main.lua").write_text(
        "load1:constant_current(1)\nload2:constant_current(3)\n"
        "load1:set_input(true)\nload2:set_input(true)\n"
        "log { I1 = load1:measure_current(), I2 = load2:measure_current() }\n",
        encoding="utf-8")
    result = run_project(project.path, on_print=lambda line: None)
    assert result.status == "ok", result.error
    assert len(Rs485Bus.opened) == 1  # one port for both
    bus = Rs485Bus.opened[0]
    assert result.rows[0]["I1"] == pytest.approx(1, abs=0.01)
    assert result.rows[0]["I2"] == pytest.approx(3, abs=0.01)
    assert [load.registers[0x010E] for load in bus.loads.values()] == [0, 0]  # both off
    assert bus.closed == 1


def test_devices_on_one_port_need_the_same_settings(tmp_path, monkeypatch):
    import benchloom.engine as engine

    monkeypatch.setattr(engine, "open_transport", lambda resource, simulator=None: Rs485Bus())
    project = create_project(tmp_path / "bus")
    project.devices = {
        "load1": DeviceConfig("load1", "kunkin.kp184", "serial://COM9?baud=9600", {"address": 1}),
        "load2": DeviceConfig("load2", "kunkin.kp184", "serial://COM9?baud=19200", {"address": 2}),
    }
    project.save()
    result = run_project(project.path, on_print=lambda line: None)
    assert result.status == "error"
    assert "COM9 is already open for 'load1' with other settings" in result.error

def test_kp184_modes_and_measurements():
    load, sim = open_sim("kunkin.kp184")
    assert not load.is_input_on()
    assert load.measure_current() == 0
    load.constant_current(5)
    load.set_input(True)
    assert load.get_mode() == "CC" and load.is_input_on()
    assert load.measure_current() == pytest.approx(5, abs=0.01)
    assert load.measure_voltage() == pytest.approx(12.35, abs=0.01)  # 12.6 V − 5 A × 50 mΩ
    assert load.measure_power() == pytest.approx(61.75, abs=0.2)
    load.constant_resistance(2.4)
    assert load.measure_current() == pytest.approx(12.6 / 2.45, abs=0.01)
    load.constant_power(50)
    assert load.measure_power() == pytest.approx(50, abs=0.3)
    load.constant_voltage(12)
    assert load.measure_voltage() == pytest.approx(12, abs=0.01)
    assert load.identify().startswith("KP184 at address 1: input on")


def test_kp184_close_switches_input_off_unless_told_not_to():
    load, sim = open_sim("kunkin.kp184")
    load.set_input(True)
    load.close()
    assert sim.registers[0x010E] == 0
    load, sim = open_sim("kunkin.kp184", leave_output_on=True)
    load.set_input(True)
    load.close()
    assert sim.registers[0x010E] == 1


def test_kp184_wrong_address_reports_no_reply():
    load, _ = open_sim("kunkin.kp184", address=5)
    with pytest.raises(CommandError, match="no reply from the KP184"):
        load.measure_voltage()


def test_kp184_setpoints_are_range_checked():
    load, _ = open_sim("kunkin.kp184")
    with pytest.raises(CommandError, match="above the maximum of 400 W"):
        load.call("set_power", 500)
    with pytest.raises(CommandError, match="must be one of"):
        load.call("set_mode", "XX")


# --- HP 6655A --------------------------------------------------------------------------
def test_6655a_cv_and_cc():
    psu, sim = open_sim("hp.6655a")
    assert psu.idn().startswith("HEWLETT-PACKARD,6655A")
    assert sim.amps == pytest.approx(0.016)  # *RST current (Table 3-1)
    psu.set_voltage(10)
    psu.set_current(1)
    assert psu.get_mode() == "OFF"
    psu.set_output(True)
    assert psu.is_output_on()
    assert psu.measure_voltage() == pytest.approx(10, abs=0.01)
    assert psu.measure_current() == pytest.approx(0.2, abs=0.01)  # 10 V into 50 Ω
    assert psu.get_mode() == "CV"
    psu.set_current(0.1)
    assert psu.get_mode() == "CC"
    assert psu.measure_voltage() == pytest.approx(5, abs=0.01)


def test_6655a_protection():
    psu, sim = open_sim("hp.6655a")
    psu.set_voltage(20)
    psu.set_current(1)
    psu.set_output(True)
    psu.set_ovp(15)
    assert psu.get_faults() == "over-voltage"
    assert psu.measure_voltage() == pytest.approx(0, abs=0.01)
    psu.set_ovp(30)
    psu.clear_protection()
    assert psu.get_faults() == ""
    assert psu.measure_voltage() == pytest.approx(20, abs=0.01)


def test_6655a_instrument_errors_fail_the_command():
    psu, sim = open_sim("hp.6655a")
    with pytest.raises(CommandError, match='-113,"Undefined header"'):
        psu.send("VOLTS 5")
    psu.write("VOLT 500")  # raw write: no error check, the error stays queued
    assert psu.get_error().startswith("-222")
    psu, sim = open_sim("hp.6655a", check_errors=False)
    psu.send("VOLTS 5")  # not checked


def test_6655a_close_switches_output_off():
    psu, sim = open_sim("hp.6655a")
    psu.set_output(True)
    psu.close()
    assert sim.output is False


def test_6655a_limits():
    # Table 3-1 of the programming guide, Table 2-3 of the service manual
    psu, sim = open_sim("hp.6655a")
    psu.set_current(4.0)  # above the 6645A's 1.535 A
    psu.set_triggered_current(4.0)
    psu.set_voltage(122.85)
    psu.set_ovp(132)
    for name, value, limit in (("set_current", 4.1, "4.095 A"),
                               ("set_triggered_current", 4.1, "4.095 A"),
                               ("set_voltage", 123, "122.85 V"),
                               ("set_triggered_voltage", 123, "122.85 V"),
                               ("set_ovp", 133, "132 V"),
                               ("set_protection_delay", 33, "32.767 s")):
        with pytest.raises(CommandError, match=f"above the maximum of {limit}"):
            psu.call(name, value)


def test_6655a_newer_commands_work_on_its_simulator():
    psu, sim = open_sim("hp.6655a")
    psu.set_voltage(10)
    psu.set_current(1)
    psu.set_output(True)
    psu.set_triggered_voltage(20)
    psu.arm_trigger()
    psu.trigger()
    assert psu.get_voltage_setting() == pytest.approx(20)
    psu.save_state(4)
    psu.set_voltage(1)
    psu.recall_state(4)
    assert psu.get_voltage_setting() == pytest.approx(20)
    psu.set_ovp(15)  # trips at 20 V
    psu.set_ovp(30)
    psu.clear_protection()
    assert psu.get_latched_faults() == "over-voltage"
    psu.display_text("6655A")
    assert sim.display_text == "6655A"
    psu.wait_settled()


def test_6655a_checks_the_model_and_is_found_by_its_idn():
    from benchloom.discovery import match_idn
    from benchloom_plugin_hp.hp6655a import HP6655A, HP6655ASim

    with pytest.raises(CommandError, match="not as a 665xA supply"):
        HP6655A(model_variant(HP6655ASim, "6645A")()).connect()
    found = match_idn("HEWLETT-PACKARD,6655A,0,fA.02.02sA.01.06pA.02.01", REGISTRY)
    assert [m.device_id for m in found] == ["hp.6655a"]
    found = match_idn("HEWLETT-PACKARD,6645A,0,fA.02.02sA.01.06pA.02.01", REGISTRY)
    assert [m.device_id for m in found] == ["hp.6645a"]


# --- HP 6645A --------------------------------------------------------------------------
def test_6645a_limits_and_cv_cc():
    psu, sim = open_sim("hp.6645a")
    assert psu.idn().startswith("HEWLETT-PACKARD,6645A")
    assert sim.amps == pytest.approx(0.006)  # *RST current (Table 3-1)
    psu.set_voltage(120)
    psu.set_current(1.5)
    psu.set_output(True)
    assert psu.get_mode() == "CV"
    assert psu.measure_current() == pytest.approx(1.2, abs=0.01)  # 120 V into 100 Ω
    psu.set_current(0.5)
    assert psu.get_mode() == "CC"
    assert psu.measure_voltage() == pytest.approx(50, abs=0.01)
    with pytest.raises(CommandError, match="above the maximum of 1.535 A"):
        psu.call("set_current", 2)  # the 6655A's 4 A is out of range here
    with pytest.raises(CommandError, match="above the maximum of 122.85 V"):
        psu.call("set_voltage", 123)
    with pytest.raises(CommandError, match="above the maximum of 132 V"):
        psu.call("set_ovp", 133)
    psu.close()
    assert sim.output is False


def test_6645a_triggered_changes():
    psu, sim = open_sim("hp.6645a")
    psu.set_voltage(10)
    psu.set_current(1)
    psu.set_output(True)
    psu.set_triggered_voltage(20)
    psu.set_triggered_current(0.5)
    psu.trigger()  # not armed: ignored
    assert psu.get_voltage_setting() == pytest.approx(10)
    assert not psu.is_waiting_for_trigger()
    psu.arm_trigger()
    assert psu.is_waiting_for_trigger()
    psu.trigger()
    assert psu.get_voltage_setting() == pytest.approx(20)
    assert psu.get_current_setting() == pytest.approx(0.5)
    assert not psu.is_waiting_for_trigger()  # armed for one trigger only
    psu.set_trigger_continuous(True)
    assert psu.is_waiting_for_trigger()
    psu.set_triggered_voltage(30)
    psu.abort_trigger()  # drops the pending level, stays armed (continuous)
    psu.trigger()
    assert psu.get_voltage_setting() == pytest.approx(20)
    assert psu.is_waiting_for_trigger()
    with pytest.raises(CommandError, match="above the maximum of 1.535 A"):
        psu.call("set_triggered_current", 2)


def test_6645a_protection_delay_settings_and_latched_faults():
    psu, sim = open_sim("hp.6645a")
    assert psu.get_protection_delay() == pytest.approx(0.2)  # *RST value, Table 3-1
    psu.set_protection_delay(1.5)
    assert psu.get_protection_delay() == pytest.approx(1.5)
    with pytest.raises(CommandError, match="above the maximum of 32.767 s"):
        psu.call("set_protection_delay", 40)
    psu.set_ovp(50)
    psu.set_ocp(True)
    assert psu.get_ovp() == pytest.approx(50) and psu.is_ocp_on()
    psu.set_ocp(False)
    psu.set_voltage(20)
    psu.set_output(True)
    psu.set_ovp(15)  # trips
    psu.set_ovp(30)
    psu.clear_protection()
    assert psu.get_faults() == ""  # gone again ...
    assert psu.get_latched_faults() == "over-voltage"  # ... but latched
    assert psu.get_latched_faults() == ""  # reading cleared it
    psu.wait_settled()
    assert psu.self_test() == 0 and psu.get_options() == "0"


def test_6645a_save_and_recall_states():
    psu, sim = open_sim("hp.6645a")
    psu.set_voltage(12)
    psu.set_current(0.3)
    psu.set_output(True)
    psu.save_state(4)
    psu.set_voltage(1)
    psu.set_output(False)
    psu.display_text("HELLO")
    psu.recall_state(4)
    assert psu.get_voltage_setting() == pytest.approx(12)
    assert psu.get_current_setting() == pytest.approx(0.3)
    assert psu.is_output_on()  # the saved output state comes back
    assert sim.display_mode == "NORM"  # *RCL resets the display (p. 30)
    psu.reset()
    assert sim.saved[4]["volts"] == 12  # kept through *RST: non-volatile
    with pytest.raises(CommandError, match="must be one of"):
        psu.call("save_state", 5)


def test_6645a_display():
    psu, sim = open_sim("hp.6645a")
    psu.display_text("Test 1: 5 V")
    assert sim.display_mode == "TEXT" and sim.display_text == "TEST 1: 5 V"
    psu.display_normal()
    assert sim.display_mode == "NORM"
    psu.set_display(False)
    assert sim.display is False
    with pytest.raises(CommandError, match="cannot show"):
        psu.display_text("50 °C")


def test_6645a_relay_and_digital_port():
    psu, sim = open_sim("hp.6645a")
    with pytest.raises(CommandError, match="-241"):  # no relay option
        psu.set_relay(True)
    sim.relay_option = True
    psu.set_relay(True)
    psu.set_relay_polarity("REV")
    assert sim.relay and sim.polarity == "REV"
    psu.set_digital_port(5)
    assert psu.get_digital_port() == 5
    with pytest.raises(CommandError, match="above the maximum"):
        psu.call("set_digital_port", 8)


# --- HP 6634A --------------------------------------------------------------------------
def test_6634a_cv_cc_and_status():
    psu, sim = open_sim("hp.6634a")
    assert psu.idn() == "HP6634A" and psu.get_firmware() == "B01 B01"
    assert psu.get_mode() == "CV"  # on at power-on, 0 V
    assert psu.get_speed_mode() == "FAST"
    psu.set_voltage(10)
    psu.set_current(0.5)
    assert psu.measure_voltage() == pytest.approx(10)
    assert psu.measure_current() == pytest.approx(0.1)  # 10 V into 100 Ω
    assert psu.measure_power() == pytest.approx(1.0)
    psu.set_current(0.05)
    assert psu.get_mode() == "CC" and psu.measure_voltage() == pytest.approx(5)
    assert psu.get_status() == "+CC, FAST"
    psu.set_current(0)  # below the minimum: the supply takes 0.004 A (Table 6-2)
    assert sim.amps == pytest.approx(0.004)
    psu.set_output(False)
    assert psu.get_mode() == "OFF" and psu.measure_voltage() == 0
    with pytest.raises(CommandError, match="above the maximum of 1.0238 A"):
        psu.call("set_current", 1.1)
    assert psu.self_test() == "passed"
    psu.set_display(False)
    psu.set_delay(0.1)
    assert sim.display is False and sim.delay == pytest.approx(0.1)


def test_6634a_protection_and_faults():
    psu, sim = open_sim("hp.6634a")
    psu.set_voltage(20)
    psu.set_current(1)
    psu.set_fault_mask(8 + 64)  # over-voltage and over-current
    psu.get_latched_faults()
    psu.set_ovp(15)
    assert psu.get_faults() == "over-voltage" and psu.measure_voltage() == 0
    psu.set_ovp(30)
    psu.clear_protection()
    assert psu.get_faults() == "" and psu.measure_voltage() == pytest.approx(20)
    assert psu.get_latched_faults() == "over-voltage"
    assert psu.get_fault_register() == "over-voltage"
    assert psu.get_fault_register() == ""  # reading cleared it
    psu.set_ocp(True)
    psu.set_current(0.1)  # 20 V into 100 Ω needs 0.2 A: CC, OCP trips
    assert psu.get_faults() == "over-current"
    psu.reset()  # CLR: power-on state
    assert psu.get_faults() == "" and sim.output and sim.volts == 0


def test_6634a_errors_fail_the_command():
    psu, sim = open_sim("hp.6634a")
    with pytest.raises(CommandError, match=r"error 11 \(unrecognized header\)"):
        psu._send("VOLT 5")
    psu.write("VSET 500")  # raw: not checked, the error stays
    assert psu.get_error() == 41 and psu.get_error() == 0
    psu, sim = open_sim("hp.6634a", check_errors=False)
    psu._send("VOLT 5")  # not checked


def test_6634a_connect_clears_an_old_error_and_checks_the_model():
    from benchloom_plugin_hp.hp6634a import HP6634A, HP6634ASim

    sim = HP6634ASim()
    sim.error = 8  # as found on the bench
    psu = HP6634A(sim)
    psu.connect()
    psu.set_voltage(1)  # not failed by the old error

    class Other(HP6634ASim):
        def handle(self, line):
            return "HP6632A" if line.strip() == "ID?" else super().handle(line)

    with pytest.raises(CommandError, match="not 'HP6634A'"):
        HP6634A(Other()).connect()
    model_variant(HP6634A, "6632A")(Other()).connect()  # the 6632A's own reply


def test_6632a_and_6633a_have_their_own_ranges():
    # Table 6-2 / Table 1-1 of the operating manual
    for device_id, model, volts, low, amps, ovp, offset in (
            ("hp.6632a", "HP6632A", 20.475, 0.02, 5.1188, 22, 0.25),
            ("hp.6633a", "HP6633A", 51.188, 0.008, 2.0475, 55, 0.1)):
        psu, sim = open_sim(device_id)
        assert psu.idn() == model and sim.ovp == ovp  # OVP at its maximum at power-on
        psu.set_voltage(volts)
        psu.set_current(amps)
        psu.set_ovp(ovp)
        psu.set_current(0)  # below the minimum: the supply takes its minimum
        assert sim.amps == pytest.approx(low)
        for name, value, limit in (("set_voltage", volts + 0.1, f"{volts:g} V"),
                                   ("set_current", amps + 0.01, f"{amps:g} A"),
                                   ("set_ovp", ovp + 1, f"{ovp:g} V")):
            with pytest.raises(CommandError, match=f"above the maximum of {limit}"):
                psu.call(name, value)
        doc = psu.commands()["set_current"].doc
        assert f"{low:g} A minimum" in doc and f"about {offset:g} A beyond" in doc
        spec = REGISTRY.device(device_id)
        assert spec.model == model[2:] and spec.settings == REGISTRY.device("hp.6634a").settings


def test_6634a_close_switches_the_output_off_and_has_no_calibration():
    psu, sim = open_sim("hp.6634a")
    assert not any(name.startswith(("set_calibration", "calibrate", "save_calibration",
                                    "send_calibration")) for name in psu.commands())
    psu.close()
    assert sim.output is False
    psu, sim = open_sim("hp.6634a", leave_output_on=True)
    psu.close()
    assert sim.output is True


def test_664x_665x_check_the_model_when_connecting():
    from benchloom_plugin_hp.hp6655a import HP6655A, HP6655ASim

    HP6645A = model_variant(HP6655A, "6645A")
    HP6645ASim = model_variant(HP6655ASim, "6645A")

    sim = HP6645ASim()
    sim.errors.append('-420,"Query UNTERMINATED"')  # left over from before, as on the bench
    psu = HP6645A(sim)
    psu.connect()
    psu.set_voltage(5)  # not failed by the old error: connect cleared it
    sim.output = True
    psu.connect()
    assert sim.output is True  # *CLS leaves the output alone

    with pytest.raises(CommandError, match="not as a 664xA supply"):
        HP6645A(HP6655ASim()).connect()

    class CompatibilityLanguage(HP6645ASim):
        def handle(self, line):
            return "ID HP6645A" if line.strip() == "ID?" else None  # no *IDN? there

    with pytest.raises(CommandError, match="compatibility language.*SYST:LANG TMSL"):
        HP6645A(CompatibilityLanguage()).connect()

    class Silent(HP6645ASim):
        def handle(self, line):
            return None

    with pytest.raises(CommandError, match="does not answer"):
        HP6645A(Silent()).connect()


# --- HP 3478A --------------------------------------------------------------------------
def test_3478a_reading_format():
    from benchloom_plugin_hp.hp3478a import format_reading  # loaded by the registry

    assert format_reading(5.00123) == "+5.00123E+0"
    assert format_reading(12.3456) == "+12.3456E+0"
    assert format_reading(1000.21) == "+1.00021E+3"
    assert format_reading(0.0123456) == "+12.3456E-3"
    assert format_reading(-0.5) == "-500.000E-3"
    assert format_reading(math.inf) == "+9.99999E+9"


def test_3478a_measurements_and_codes():
    dmm, sim = open_sim("hp.3478a")
    sent = record_writes(sim)
    assert dmm.measure_dc_voltage() == pytest.approx(5.00123)
    assert sent[-1] == b"F1RAZ1N5T3\n"
    assert dmm.measure_resistance() == pytest.approx(1000.21)
    assert dmm.measure_resistance_4wire() == pytest.approx(999.87)
    assert dmm.measure_ac_voltage() == pytest.approx(1.23456)
    assert dmm.measure_dc_current() == pytest.approx(0.0123456)
    assert dmm.measure_ac_current() == pytest.approx(0.0567)
    dmm.set_function("dc_volts")
    assert sent[-1] == b"F1RAZ1N5T4\n"
    dmm.set_digits(4)
    dmm.set_range(0.3)
    assert sent[-1] == b"F1R-1Z1N4T4\n"
    assert dmm.measure() == math.inf  # 5 V on the 300 mV range overloads
    dmm.set_range(25)
    assert dmm.measure() == pytest.approx(5.00123)
    assert sent[-1] == b"F1R1Z1N4T3\n"
    with pytest.raises(CommandError, match="no dc_volts range holds 1000"):
        dmm.set_range(1000)


def test_3478a_status_and_display():
    dmm, sim = open_sim("hp.3478a")
    sent = record_writes(sim)
    dmm.measure_resistance()
    assert dmm.get_status() == "ohms_2wire, 5½ digits, autorange, autozero on, front terminals"
    assert dmm.identify().startswith("HP 3478A: ohms_2wire")
    dmm.display_text("Hello, test~ 1234567890")
    assert sent[-1] == b"D2HELLO, TEST \n"  # 12 characters
    assert dmm.front_terminals() is True
    assert dmm.get_errors() == ""


@pytest.mark.parametrize("function, value, text", [
    ("dc_volts", 0.02, "range 30 mV"),
    ("dc_volts", 20, "range 30 V"),
    ("ac_volts", 2, "range 3 V"),
    ("ohms_2wire", 2000, "range 3 kΩ"),
    ("ohms_4wire", 2e7, "range 30 MΩ"),
    ("dc_amps", 0.2, "range 300 mA"),
    ("ac_amps", 2, "range 3 A"),
])
def test_3478a_status_names_the_fixed_range(function, value, text):
    dmm, sim = open_sim("hp.3478a")
    dmm.set_function(function)
    dmm.set_range(value)
    assert dmm.get_status().split(", ")[2] == text


# --- Chroma 6404 -----------------------------------------------------------------------
def test_6404_output_and_measurements():
    ac, sim = open_sim("chroma.6404")
    assert ac.idn().startswith("CHROMA ATE,6404")
    ac.set_frequency(50)
    ac.set_voltage(120)
    ac.set_output(True)
    assert ac.measure_voltage() == pytest.approx(120, abs=0.2)
    assert ac.measure_current() == pytest.approx(1.2, abs=0.01)  # 100 Ω load
    assert ac.measure_power() == pytest.approx(144, abs=0.5)
    assert ac.measure_frequency() == pytest.approx(50)
    assert ac.measure_power_factor() == pytest.approx(1)
    assert ac.measure_crest_factor() == pytest.approx(1.414, abs=0.001)


def test_6404_ranges_and_protection():
    ac, sim = open_sim("chroma.6404")
    ac.set_current_limit(10)
    with pytest.raises(CommandError, match="-222"):
        ac.set_voltage(230)  # above the 150 V range
    ac.set_range("auto")
    ac.set_voltage(230)
    ac.set_output(True)
    assert ac.get_faults() == "over-power"  # 230 V into 100 Ω is 529 VA > 375 VA
    assert not ac.is_output_on()
    ac.set_voltage(180)
    ac.clear_protection()
    ac.set_output(True)
    assert ac.measure_voltage() == pytest.approx(180, abs=0.3)
    ac.set_voltage(100)
    ac.set_range("150")
    with pytest.raises(CommandError, match="-222"):
        ac.set_current_limit(1)  # 2 A is the least on the 150 V range...
    ac.set_range("300")
    ac.set_current_limit(1)  # ...and 1 A on the 300 V range
    assert ac.get_faults() == "peak current limit"  # 1 A rms is 1.41 A peak


def test_6404_reports_a_clamped_voltage():
    # Found on a real 6404: the source clamps the voltage setting without an error.
    ac, sim = open_sim("chroma.6404")
    ac.set_voltage_limit(50)
    with pytest.raises(CommandError, match="set the voltage to 50.0 V instead of 60.0 V"):
        ac.set_voltage(60)
    ac.set_voltage_limit(300)
    ac.set_range("300")
    ac.set_voltage(200)
    with pytest.raises(CommandError, match="switching to the 150 V range set the voltage "
                                           "to 150.0 V instead of 200.0 V"):
        ac.set_range("150")
    with pytest.raises(CommandError, match="voltage limit of 100.0 V"):
        ac.set_voltage_limit(100)
    ac.set_current_limit(2.5)
    assert ac.query("CURR:PEAK?") == "2.52"  # 0.04 A steps
    with pytest.raises(CommandError, match="must be one of"):
        ac.call("set_range", "200")


def test_6404_rs232_remote_and_local():
    ac, sim = open_sim("chroma.6404")
    sent = record_writes(sim)
    sim.scheme = "serial"  # pretend the connection is RS-232
    ac.connect()
    ac.set_output(True)
    ac.close()
    assert sent[0] == b"SYST:REM\n"
    assert sent[-2:] == [b"OUTP OFF\n", b"SYST:LOC\n"]
    assert sim.output is False


# --- all together ----------------------------------------------------------------------
def test_bench_project_with_every_instrument(tmp_path):
    project = create_project(tmp_path / "bench")
    project.devices = {
        "psu": DeviceConfig("psu", "hp.6655a", "sim://"),
        "dmm": DeviceConfig("dmm", "hp.3478a", "sim://"),
        "eload": DeviceConfig("eload", "kunkin.kp184", "sim://"),
        "ac": DeviceConfig("ac", "chroma.6404", "sim://"),
    }
    project.save()
    (project.path / "main.lua").write_text("""
        psu:set_current(2)
        psu:set_voltage(24)
        psu:set_output(true)
        ac:set_voltage(115)
        ac:set_output(true)
        for amps = 1, 3 do
            eload:constant_current(amps)
            eload:set_input(true)
            sleep(0.01)
            log { set_A = amps, load_V = eload:measure_voltage(), load_A = eload:measure_current(),
                  psu_V = psu:measure_voltage(), dmm_V = dmm:measure_dc_voltage(),
                  ac_W = ac:measure_power() }
        end
        print(psu:get_mode(), eload:get_mode(), dmm:get_status())
    """, encoding="utf-8")
    lines = []
    result = run_project(project.path, on_print=lines.append)
    assert result.status == "ok", result.error
    assert len(result.rows) == 3
    assert result.rows[2]["load_A"] == pytest.approx(3, abs=0.01)
    assert result.rows[0]["psu_V"] == pytest.approx(24, abs=0.02)
    assert result.rows[0]["dmm_V"] == pytest.approx(5.00123)
    assert result.rows[0]["ac_W"] == pytest.approx(132.25, abs=0.5)
    assert lines[0].startswith("CV\tCC\tdc_volts")
    assert Project.load(project.path).devices["eload"].device == "kunkin.kp184"


def test_reserved_device_names_are_refused(tmp_path):
    from benchloom.project import ProjectError, device_name_problem

    for name in ("load", "print", "math", "panel", "sleep", "end", "_x", "2psu"):
        assert device_name_problem(name), name
    assert device_name_problem("eload") is None
    project = create_project(tmp_path / "proj")
    (project.path / "benchloom.toml").write_text(
        '[devices.print]\ndevice = "demo.psu"\n', encoding="utf-8")
    with pytest.raises(ProjectError, match="reserved"):
        Project.load(project.path)


def test_device_names_suggested_by_plugins():
    devices = REGISTRY.devices
    assert devices["hp.6655a"].default_name == "psu"
    assert devices["hp.3478a"].default_name == "dmm"
    assert devices["kunkin.kp184"].default_name == "eload"
    assert devices["chroma.6404"].default_name == "ac"
