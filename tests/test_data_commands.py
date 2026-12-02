# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""Commands declared as data in plugin.toml ([[device.command]])."""

import pytest

from benchloom import CommandError
from benchloom.datacommands import build_frame, parse_frame, read_frame
from benchloom.engine import open_device
from benchloom.modbus import with_crc
from benchloom.plugin import PluginError, PluginRegistry
from benchloom.project import DeviceConfig

SCPI = '''
[plugin]
id = "acme"

[[device]]
id = "psu"
name = "ACME PS-3005"
protocol = "scpi"
category = "psu"
identity = "ACME,PS-3005,SIM,1.0"
on_close = { command = "set_output", args = [false] }

[[device.command]]
name = "set_voltage"
doc = "Set the output voltage"
write = "VOLT {volts:.3f}"
param = [{ name = "volts", unit = "V", min = 0, max = 30 }]

[[device.command]]
name = "get_voltage"
query = "VOLT?"
returns = "number"
unit = "V"

[[device.command]]
name = "set_output"
write = "OUTP {on}"
param = [{ name = "on", type = "boolean" }]

[[device.command]]
name = "is_output_on"
query = "OUTP?"
returns = "boolean"

[[device.command]]
name = "set_input"
write = "INP {source}"
[[device.command.param]]
name = "source"
type = "text"
values = { front = "FRON", rear = "REAR" }

[[device.command]]
name = "get_input"
query = "INP?"
values = { front = "FRON", rear = "REAR" }

[[device.command]]
name = "measure_voltage"
query = "MEAS:VOLT?"
returns = "number"
unit = "V"
sim = "{volts}"
'''


def _registry(tmp_path, manifest, files=None):
    folder = tmp_path / "plugins" / "acme"
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(manifest, encoding="utf-8")
    for name, text in (files or {}).items():
        (folder / name).write_text(text, encoding="utf-8")
    registry = PluginRegistry([tmp_path / "plugins"])
    assert not registry.errors, registry.errors
    return registry


def _open(registry, device="acme.psu", **settings):
    return open_device(registry, DeviceConfig("dev", device, "sim://", settings))


def _spy(device):
    """Record every line the driver sends."""
    sent = []
    write = device.transport.write
    device.transport.write = lambda text: (sent.append(text), write(text))[1]
    return sent


def _spy_frames(device):
    """Record every frame of bytes the driver sends."""
    sent = []
    write_raw = device.transport.write_raw
    device.transport.write_raw = lambda data: (sent.append(bytes(data)), write_raw(data))[1]
    return sent


def test_scpi_commands_run_against_the_built_in_simulator(tmp_path):
    psu = _open(_registry(tmp_path, SCPI))
    sent = _spy(psu)
    psu.call("set_voltage", 5)
    assert sent[:2] == ["VOLT 5.000", "SYST:ERR?"]  # a setting is checked at once
    assert psu.call("get_voltage") == pytest.approx(5)  # VOLT? answers what VOLT set
    assert psu.call("measure_voltage") == pytest.approx(5)  # from sim = "{volts}"
    psu.call("set_output", True)
    assert "OUTP ON" in sent
    assert psu.call("is_output_on") is True
    psu.call("set_input", "rear")
    assert "INP REAR" in sent
    assert psu.call("get_input") == "rear"
    assert psu.call("idn") == "ACME,PS-3005,SIM,1.0"  # SCPI basics come with it


def test_scpi_values_are_checked_before_anything_is_sent(tmp_path):
    psu = _open(_registry(tmp_path, SCPI))
    sent = _spy(psu)
    with pytest.raises(CommandError, match="above the maximum of 30 V"):
        psu.call("set_voltage", 40)
    with pytest.raises(CommandError, match="must be one of"):
        psu.call("set_input", "back")
    with pytest.raises(CommandError, match="true or false"):
        psu.call("set_output", "on")
    assert sent == []


def test_data_commands_carry_their_metadata(tmp_path):
    spec = _registry(tmp_path, SCPI).device("acme.psu")
    infos = spec.load_driver().commands()
    volts = infos["set_voltage"]
    assert volts.doc == "Set the output voltage"
    assert volts.returns == "nil"
    (p,) = volts.params
    assert (p.name, p.type, p.unit, p.min, p.max) == ("volts", "number", "V", 0, 30)
    assert infos["set_input"].params[0].choices == ("front", "rear")
    assert infos["get_voltage"].returns == "number" and infos["get_voltage"].unit == "V"
    assert infos["get_input"].returns == "string"
    assert spec.load_driver() is spec.load_driver()  # built once


def test_on_close_makes_the_device_safe_unless_told_not_to(tmp_path):
    registry = _registry(tmp_path, SCPI)
    psu = _open(registry)
    psu.call("set_output", True)
    sent = _spy(psu)
    psu.close()
    assert "OUTP OFF" in sent
    kept = _open(registry, leave_output_on=True)
    kept.call("set_output", True)
    sent = _spy(kept)
    kept.close()
    assert "OUTP OFF" not in sent


LINE = '''
[plugin]
id = "acme"

[[device]]
id = "box"
protocol = "line"

[[device.setting]]
name = "channel"
type = "int"
default = 1

[[device.command]]
name = "set_relay"
write = "R{channel}={on}"
param = [{ name = "on", type = "boolean" }]

[[device.command]]
name = "read_temperature"
query = "T?"
reply = "T={value}C"
returns = "number"
unit = "°C"
sim = "21.5"

[[device.command]]
name = "set_level"
write = "L {level}"
param = [{ name = "level", type = "integer", min = 0, max = 10, default = 5 }]
'''


def test_line_commands_use_settings_and_reply_templates(tmp_path):
    registry = _registry(tmp_path, LINE)
    box = _open(registry, "acme.box")
    sent = _spy(box)
    box.call("set_relay", True)
    assert sent == ["R1=1"]  # the setting's default, booleans as 1 / 0
    other = _open(registry, "acme.box", channel=3)
    sent = _spy(other)
    other.call("set_relay", False)
    other.call("set_level")  # an optional value takes its default
    assert sent == ["R3=0", "L 5"]
    assert box.call("read_temperature") == pytest.approx(21.5)


def test_a_reply_that_does_not_fit_its_template_is_an_error(tmp_path):
    box = _open(_registry(tmp_path, LINE), "acme.box")
    box.transport.query = lambda text: "ERR"
    with pytest.raises(CommandError, match="does not look like"):
        box.call("read_temperature")


BINARY = '''
[plugin]
id = "acme"

[[device]]
id = "load"
protocol = "binary"

[[device.command]]
name = "set_current"
write = "AA 01 {amps:u16be} {sum8}"
reply = "AA 81 ?? {sum8}"
param = [{ name = "amps", unit = "A", min = 0, max = 30, scale = 1000 }]

[[device.command]]
name = "get_current"
query = "AA 02 {sum8}"
reply = "AA 82 {value:u16be} {sum8}"
returns = "number"
unit = "A"
scale = 1000
sim = "amps"
'''


def test_binary_frames_are_built_and_read_with_checksums(tmp_path):
    load = _open(_registry(tmp_path, BINARY), "acme.load")
    sent = _spy_frames(load)
    load.call("set_current", 1.5)
    assert sent == [bytes.fromhex("AA 01 05 DC") + bytes([(0xAA + 0x01 + 0x05 + 0xDC) & 0xFF])]
    assert load.call("get_current") == pytest.approx(1.5)


def test_binary_reply_checks():
    parts = parse_frame("AA {value:i16le} {crc16}", "t")
    frame = build_frame(parts, {"value": -2}, "t")
    assert frame[:3] == bytes.fromhex("AA FE FF") and len(frame) == 5
    assert read_frame(parts, frame, "t") == {"value": -2}
    with pytest.raises(CommandError, match="checksum"):
        read_frame(parts, frame[:-1] + bytes([frame[-1] ^ 1]), "t")
    with pytest.raises(CommandError, match="unexpected reply"):
        read_frame(parts, b"\xab" + frame[1:], "t")
    with pytest.raises(CommandError, match="expected 5 bytes"):
        read_frame(parts, frame[:4], "t")


MODBUS = '''
[plugin]
id = "acme"

[[device]]
id = "eload"
protocol = "modbus"

[[device.setting]]
name = "address"
type = "int"
default = 1

[[device.command]]
name = "get_status"
register = 0
returns = "integer"

[[device.command]]
name = "set_voltage"
register = 0x0122
format = "u32"
param = [{ name = "volts", unit = "V", min = 0, max = 150, scale = 1000 }]

[[device.command]]
name = "get_voltage"
register = 0x0122
format = "u32"
returns = "number"
scale = 1000

[[device.command]]
name = "set_mode"
register = 0x0110
param = [{ name = "mode", type = "text", values = { CV = 0, CC = 1 } }]

[[device.command]]
name = "get_mode"
register = 0x0110
values = { CV = 0, CC = 1 }
returns = "text"
'''


def test_modbus_registers_read_and_write(tmp_path):
    load = _open(_registry(tmp_path, MODBUS), "acme.eload")
    sent = _spy_frames(load)
    assert load.call("get_status") == 0
    assert sent[0] == bytes.fromhex("01 03 00 00 00 01 84 0A")  # the textbook frame
    load.call("set_voltage", 12.5)
    assert sent[1] == with_crc(bytes.fromhex("01 10 01 22 00 02 04 00 00 30 D4"))
    assert load.call("get_voltage") == pytest.approx(12.5)
    load.call("set_mode", "CC")
    assert sent[-1] == with_crc(bytes.fromhex("01 06 01 10 00 01"))
    assert load.call("get_mode") == "CC"


def test_modbus_exception_reply_is_reported(tmp_path):
    load = _open(_registry(tmp_path, MODBUS), "acme.eload")
    load.transport.handle_bytes = lambda data: with_crc(bytes([1, 0x83, 0x02]))
    with pytest.raises(CommandError, match="Modbus exception 2"):
        load.call("get_status")


DRIVER = '''
from benchloom import ScpiDevice, command

class Psu(ScpiDevice):
    @command("Set the voltage (Python)")
    def set_voltage(self, volts: float) -> None:
        self.send(f"VOLT {volts}")

    @command("Python only")
    def beep(self) -> None:
        self.transport.write("SYST:BEEP")
'''

SIM = '''
from benchloom.scpi import ScpiSimulator

class PsuSim(ScpiSimulator):
    def routes(self):
        return [(r"VOLT", lambda a: None), (r"VOLT\\?", lambda a: "7"),
                (r"SYST:BEEP", lambda a: None), (r"CURR\\?", lambda a: "0.25")]
'''

MIXED = '''
[plugin]
id = "acme"

[[device]]
id = "psu"
driver = "driver:Psu"
simulator = "sim:PsuSim"
protocol = "scpi"

[[device.command]]
name = "set_voltage"
doc = "Set the voltage (data)"
write = "VOLT {volts:.2f}"
param = [{ name = "volts", unit = "V", min = 0, max = 20 }]

[[device.command]]
name = "get_current"
query = "CURR?"
returns = "number"
'''


def test_data_commands_add_to_and_replace_python_commands(tmp_path):
    registry = _registry(tmp_path, MIXED, {"driver.py": DRIVER, "sim.py": SIM})
    infos = registry.device("acme.psu").load_driver().commands()
    assert infos["set_voltage"].doc == "Set the voltage (data)"
    assert infos["set_voltage"].params[0].max == 20
    assert "beep" in infos and "idn" in infos
    psu = _open(registry)
    sent = _spy(psu)
    psu.call("set_voltage", 3)
    psu.call("beep")
    assert sent[0] == "VOLT 3.00" and "SYST:BEEP" in sent
    assert psu.call("get_current") == pytest.approx(0.25)  # the plugin's own simulator


def test_on_close_alone_on_a_python_driver(tmp_path):
    manifest = MIXED.split("[[device.command]]")[0].replace(
        'protocol = "scpi"', 'on_close = { command = "beep" }')
    registry = _registry(tmp_path, manifest, {"driver.py": DRIVER, "sim.py": SIM})
    psu = _open(registry)
    sent = _spy(psu)
    psu.close()
    assert sent == ["SYST:BEEP"]


@pytest.mark.parametrize("change, message", [
    ('write = "VOLT {volts:.3f}"', None),
    ('write = "VOLT {amps}"', "neither a value of the command nor a setting"),
    ('write = "VOLT {volts.real}"', "must be a plain name"),
    ('write = "OUTP {on:.3f}"\nquery = "X?"', "either write"),
    ('write = "VOLT {volts:d}"', "cannot be filled in"),
    ('write = "VOLT {volts}"\nreturns = "number"', "returns is for a query"),
    ('write = "VOLT {volts}"\nbogus = 1', "unknown key"),
])
def test_manifest_mistakes_are_found_when_the_plugin_loads(tmp_path, change, message):
    manifest = SCPI.replace('write = "VOLT {volts:.3f}"', change, 1)
    folder = tmp_path / "plugins" / "acme"
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(manifest, encoding="utf-8")
    registry = PluginRegistry([tmp_path / "plugins"])
    if message is None:
        assert not registry.errors
    else:
        assert len(registry.errors) == 1 and message in registry.errors[0]


@pytest.mark.parametrize("manifest, message", [
    (SCPI.replace('protocol = "scpi"', 'protocol = "can"'), "protocol must be one of"),
    (SCPI.replace('protocol = "scpi"\n', ""), "give a driver (Python) or a protocol"),
    (BINARY.replace('query = "AA 02 {sum8}"', 'query = "AA ?? {sum8}"'), "for replies"),
    (BINARY.replace('reply = "AA 82 {value:u16be} {sum8}"', 'reply = "AA 82 {sum8}"'),
     "exactly one field"),
    (BINARY.replace('sim = "amps"', 'sim = "volts"'), "sim must name a field"),
    (BINARY.replace("{amps:u16be}", "{amps:u24}"), "format must be one of"),
    (MODBUS.replace("register = 0\n", 'register = 0\nwrite = "x"\n'), "gives a register"),
    (MODBUS.replace("register = 0\n", "register = 70000\n"), "register must be a number"),
])
def test_protocol_mistakes_are_found_when_the_plugin_loads(tmp_path, manifest, message):
    folder = tmp_path / "plugins" / "acme"
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(manifest, encoding="utf-8")
    registry = PluginRegistry([tmp_path / "plugins"])
    assert len(registry.errors) == 1 and message in registry.errors[0], registry.errors


def test_on_close_must_name_a_command(tmp_path):
    registry = _registry(tmp_path, SCPI.replace('command = "set_output"', 'command = "off"'))
    with pytest.raises(PluginError, match="on_close names the command 'off'"):
        registry.device("acme.psu").load_driver()
