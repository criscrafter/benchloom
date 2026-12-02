# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""The plugin creator without its window: drafts, the ready-made commands, saving.

A draft is the manifest of a plugin as a dict, the way ``tomllib`` reads
``plugin.toml``: the creator's window edits it, :func:`check` finds what is
wrong with it, and :func:`save` writes it. Keys the creator does not know are
kept, so a plugin opened for editing loses nothing.

The creator makes plugins with one device whose commands are data (see
:mod:`benchloom.datacommands`). It also edits copies of other plugins
(:mod:`benchloom.plugin_copy`): those come with their files (``files``: the
plugin's other files by their path in the folder, its Python code among them),
which :func:`check` and :func:`save` take along.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .datacommands import PROTOCOLS
from .plugin import PluginError, read_manifest

# kinds of device whose output must be switched off when a test ends
SOURCE_KINDS = ("psu", "load", "generator", "ac_source", "smu")

# connections a creator-made device can offer, with labels
TRANSPORTS = {
    "serial": "Serial port (RS-232, USB serial)",
    "tcp": "Network (TCP socket)",
    "prologix": "GPIB through a Prologix or AR488 adapter",
    "visa": "VISA (GPIB, USB-TMC, LAN)",
    "usbtmc": "USB-TMC",
}

PROTOCOL_LABELS = {
    "scpi": "SCPI (text, with error check)",
    "line": "Lines of text",
    "binary": "Binary frames",
    "modbus": "Modbus RTU registers",
}

# How the messages of each protocol are written, for the help next to the fields.
SYNTAX = {
    "scpi": (
        "Write what is sent as text. {name} puts in a value of the command or a setting "
        "of the device, with an optional format: {volts:.3f} gives 3 decimals. "
        "After each setting Benchloom asks SYST:ERR?, so a command the instrument rejects "
        "fails at once. On/off values are sent as ON and OFF.\n"
        "Setting:  VOLT {volts:.3f}\n"
        "Question: MEAS:VOLT?\n"
        "Reply:    leave empty if the whole reply is the value, or e.g. {value} V"),
    "line": (
        "Write what is sent as text, without error check. {name} puts in a value or "
        "a setting, with an optional format. On/off values are sent as 1 and 0.\n"
        "Setting:  R{channel}={on}\n"
        "Question: T?\n"
        "Reply:    T={value}C   ({value} marks where the result is)"),
    "binary": (
        "Write the frame as hex bytes separated by spaces. A value is {name:format}, "
        "with format u8, i8, u16be, u16le, i16be, i16le, u32be, u32le, i32be, i32le, "
        "f32be or f32le. {sum8}, {xor8}, {crc16} (low byte first) and {crc16be} are "
        "checksums of all bytes before them. In a reply, ?? is any byte.\n"
        "Setting:  AA 01 {amps:u16be} {sum8}\n"
        "Question: AA 02 {sum8}\n"
        "Reply:    AA 82 {value:u16be} {sum8}"),
    "modbus": (
        "Give the register number (decimal, or hex like 0x0122) and its format: u16, "
        "i16, u32, i32 or f32 (32-bit values are two registers, high word first). A "
        "setting writes its one value; a question reads the register. Scale turns "
        "units into register counts: 1000 for volts kept in millivolts."),
}


@dataclass(frozen=True)
class ReadyValue:
    name: str
    type: str = "number"
    unit: str = ""
    choices: tuple = ()
    doc: str = ""
    default: Any = None


@dataclass(frozen=True)
class ReadyCommand:
    """A command many instruments of a kind have. Its name and values are given;
    the message is not: it comes from the instrument's manual. ``example`` shows
    what such a message often looks like in SCPI."""

    name: str
    doc: str
    returns: str = ""  # "" for a setting
    unit: str = ""
    values: tuple[ReadyValue, ...] = ()
    example: str = ""


def _set(name, doc, value, unit, example, type_="number", choices=()):
    return ReadyCommand(name, doc, values=(ReadyValue(value, type_, unit, choices),),
                        example=example)


def _ask(name, doc, returns="number", unit="", example="", values=()):
    return ReadyCommand(name, doc, returns=returns, unit=unit, values=values, example=example)


_ON = ReadyValue("on", "boolean")
_CHANNEL = ReadyValue("channel", "integer", default=1)

READY_COMMANDS: dict[str, tuple[ReadyCommand, ...]] = {
    "psu": (
        _set("set_voltage", "Set the output voltage", "volts", "V", "VOLT {volts:.3f}"),
        _set("set_current", "Set the current limit", "amps", "A", "CURR {amps:.3f}"),
        ReadyCommand("set_output", "Switch the output on or off", values=(_ON,),
                     example="OUTP {on}"),
        _ask("is_output_on", "Is the output on?", "boolean", example="OUTP?"),
        _ask("get_voltage_setting", "Read the voltage setting", unit="V", example="VOLT?"),
        _ask("get_current_setting", "Read the current limit", unit="A", example="CURR?"),
        _ask("measure_voltage", "Measure the output voltage", unit="V",
             example="MEAS:VOLT?"),
        _ask("measure_current", "Measure the output current", unit="A",
             example="MEAS:CURR?"),
        _ask("measure_power", "Measure the output power", unit="W", example="MEAS:POW?"),
    ),
    "load": (
        ReadyCommand("set_input", "Switch the load input on or off", values=(_ON,),
                     example="INP {on}"),
        _ask("is_input_on", "Is the load input on?", "boolean", example="INP?"),
        _set("set_mode", "Select the operating mode", "mode", "", "FUNC {mode}", "text",
             ("CC", "CV", "CR", "CW")),
        _set("set_current", "Set the constant-current setpoint", "amps", "A",
             "CURR {amps:.3f}"),
        _set("set_voltage", "Set the constant-voltage setpoint", "volts", "V",
             "VOLT {volts:.3f}"),
        _set("set_resistance", "Set the constant-resistance setpoint", "ohms", "Ω",
             "RES {ohms:.3f}"),
        _set("set_power", "Set the constant-power setpoint", "watts", "W",
             "POW {watts:.3f}"),
        _ask("measure_voltage", "Measure the input voltage", unit="V",
             example="MEAS:VOLT?"),
        _ask("measure_current", "Measure the input current", unit="A",
             example="MEAS:CURR?"),
        _ask("measure_power", "Measure the input power", unit="W", example="MEAS:POW?"),
    ),
    "dmm": (
        _set("set_function", "Select what to measure", "function", "", "FUNC {function}",
             "text", ("dc_volts", "ac_volts", "ohms", "dc_amps", "ac_amps")),
        _set("set_range", "Fixed range that holds this value", "value", "",
             "VOLT:DC:RANG {value}"),
        ReadyCommand("set_autorange", "Choose the range automatically",
                     example="VOLT:DC:RANG:AUTO ON"),
        _ask("measure", "Take a reading with the present settings", example="READ?"),
        _ask("measure_dc_voltage", "Measure DC voltage", unit="V", example="MEAS:VOLT:DC?"),
        _ask("measure_ac_voltage", "Measure AC voltage (RMS)", unit="V",
             example="MEAS:VOLT:AC?"),
        _ask("measure_resistance", "Measure resistance (2-wire)", unit="Ω",
             example="MEAS:RES?"),
        _ask("measure_resistance_4wire", "Measure resistance (4-wire)", unit="Ω",
             example="MEAS:FRES?"),
        _ask("measure_dc_current", "Measure DC current", unit="A", example="MEAS:CURR:DC?"),
        _ask("measure_ac_current", "Measure AC current (RMS)", unit="A",
             example="MEAS:CURR:AC?"),
        _set("display_text", "Show a text on the display", "text", "", 'DISP:TEXT "{text}"',
             "text"),
    ),
    "generator": (
        _set("set_waveform", "Select the waveform", "shape", "", "FUNC {shape}", "text",
             ("sine", "square", "triangle", "ramp")),
        _set("set_frequency", "Set the frequency", "hertz", "Hz", "FREQ {hertz}"),
        _set("set_amplitude", "Set the amplitude (peak to peak)", "volts", "V",
             "VOLT {volts:.3f}"),
        _set("set_offset", "Set the DC offset", "volts", "V", "VOLT:OFFS {volts:.3f}"),
        _set("set_duty_cycle", "Set the duty cycle of a square wave", "percent", "%",
             "FUNC:SQU:DCYC {percent}"),
        ReadyCommand("set_output", "Switch the output on or off", values=(_ON,),
                     example="OUTP {on}"),
        _ask("is_output_on", "Is the output on?", "boolean", example="OUTP?"),
    ),
    "ac_source": (
        _set("set_voltage", "Set the output voltage (RMS)", "volts", "V",
             "VOLT {volts:.1f}"),
        _set("set_frequency", "Set the output frequency", "hertz", "Hz", "FREQ {hertz:.1f}"),
        ReadyCommand("set_output", "Switch the output on or off", values=(_ON,),
                     example="OUTP {on}"),
        _ask("is_output_on", "Is the output on?", "boolean", example="OUTP?"),
        _ask("measure_voltage", "Measure the output voltage (RMS)", unit="V",
             example="MEAS:VOLT?"),
        _ask("measure_current", "Measure the output current (RMS)", unit="A",
             example="MEAS:CURR?"),
        _ask("measure_power", "Measure the real power", unit="W", example="MEAS:POW?"),
        _ask("measure_frequency", "Measure the output frequency", unit="Hz",
             example="MEAS:FREQ?"),
    ),
    "smu": (
        _set("set_voltage", "Source this voltage", "volts", "V", "SOUR:VOLT {volts:.4f}"),
        _set("set_current", "Source this current", "amps", "A", "SOUR:CURR {amps:.6f}"),
        ReadyCommand("set_output", "Switch the output on or off", values=(_ON,),
                     example="OUTP {on}"),
        _ask("measure_voltage", "Measure voltage", unit="V", example="MEAS:VOLT?"),
        _ask("measure_current", "Measure current", unit="A", example="MEAS:CURR?"),
    ),
    "counter": (
        _ask("measure_frequency", "Measure the frequency", unit="Hz",
             example="MEAS:FREQ? (@{channel})", values=(_CHANNEL,)),
        _ask("measure_period", "Measure the period", unit="s",
             example="MEAS:PER? (@{channel})", values=(_CHANNEL,)),
    ),
    "scope": (
        ReadyCommand("run", "Start acquiring", example="RUN"),
        ReadyCommand("stop", "Stop acquiring", example="STOP"),
        ReadyCommand("autoset", "Set up for the signal automatically", example="AUT"),
        _set("set_trigger_level", "Set the trigger level", "volts", "V",
             "TRIG:LEV {volts:.3f}"),
        _ask("measure_frequency", "Measure the frequency of channel 1", unit="Hz",
             example="MEAS:FREQ? CHAN1"),
    ),
}


def ready_commands(kind: str) -> tuple[ReadyCommand, ...]:
    """The ready-made commands for a kind of device ("psu", ...); none for others."""
    return READY_COMMANDS.get(kind, ())


def command_from_ready(ready: ReadyCommand) -> dict:
    """A draft command from a ready-made one: name, text and values, but no message
    and no limits, which come from the instrument's manual."""
    entry: dict[str, Any] = {"name": ready.name, "doc": ready.doc}
    if ready.returns:
        entry["query"] = ""
        entry["returns"] = ready.returns
    else:
        entry["write"] = ""
    if ready.unit:
        entry["unit"] = ready.unit
    params = []
    for value in ready.values:
        param: dict[str, Any] = {"name": value.name, "type": value.type}
        if value.unit:
            param["unit"] = value.unit
        if value.choices:
            param["choices"] = list(value.choices)
        if value.default is not None:
            param["default"] = value.default
        params.append(param)
    if params:
        entry["param"] = params
    return entry


# --- text in the creator's fields -----------------------------------------------------

def parse_number(text: str) -> int | float | None:
    """A number typed into a field: "30", "0.5", "1e-3", "0x0122"; None if empty."""
    text = text.strip()
    if text.count(",") == 1 and "." not in text:  # a decimal comma: 0,5
        text = text.replace(",", ".")
    if not text:
        return None
    try:
        return int(text, 0)
    except ValueError:
        pass
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{text!r} is not a number") from None
    return value


def format_number(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value)) if abs(value) < 1e15 else repr(value)
    return str(value)


def parse_choices(text: str) -> tuple[list | None, dict | None]:
    """"a, b" -> choices; "front=FRON, rear=REAR" -> values (what is sent for each);
    "CV=0, CC=1" -> values with numbers, for binary and Modbus."""
    items = [item.strip() for item in text.split(",") if item.strip()]
    if not items:
        return None, None
    if not any("=" in item for item in items):
        return items, None
    values: dict[str, Any] = {}
    for item in items:
        name, sep, sent = item.partition("=")
        if not sep or not name.strip():
            raise ValueError(f"{item!r}: write each choice as name=what is sent")
        sent = sent.strip()
        try:
            values[name.strip()] = int(sent, 0)
        except ValueError:
            values[name.strip()] = sent
    return None, values


def format_choices(choices: list | None, values: dict | None) -> str:
    if values:
        return ", ".join(f"{k}={format_number(v) if not isinstance(v, str) else v}"
                         for k, v in values.items())
    return ", ".join(str(c) for c in choices or ())


def parse_argument(text: str) -> Any:
    """A value typed for on_close: off/false -> False, on/true -> True, numbers, text."""
    word = text.strip()
    if word.lower() in ("off", "false", "no"):
        return False
    if word.lower() in ("on", "true", "yes"):
        return True
    try:
        return parse_number(word)
    except ValueError:
        return word


def format_argument(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    return format_number(value)


# --- drafts --------------------------------------------------------------------------

def new_draft() -> dict:
    """An empty plugin with one device."""
    return {
        "plugin": {"id": "", "name": "", "version": "1.0.0", "description": "",
                   "manufacturer": ""},
        "device": [{"id": "", "name": "", "description": "", "category": "other",
                    "protocol": "scpi", "transports": ["serial", "sim"],
                    "tested": "no: made with the plugin creator, not tried yet",
                    "command": []}],
    }


def _read(folder: Path) -> dict:
    manifest = folder / "plugin.toml"
    try:
        return tomllib.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PluginError(f"{manifest}: {exc}") from exc


def load_draft(folder: Path) -> dict:
    """The manifest of a plugin made with the creator, without Python, for editing."""
    draft = _read(folder)
    reason = not_editable(draft)
    if reason:
        raise PluginError(f"{folder.name}: {reason}")
    return draft


def open_plugin(folder: Path) -> tuple[dict, dict[str, bytes]]:
    """The manifest and the other files of a plugin with one device, for editing:
    one made with the creator, or a copy of another plugin (Python code and all)."""
    from .plugin_copy import plugin_files
    draft = _read(folder)
    files = plugin_files(folder)
    reason = not_editable(draft, files)
    if reason:
        raise PluginError(f"{folder.name}: {reason}")
    return draft, files


def has_python(draft: dict) -> bool:
    device = device_of(draft)
    return bool(device.get("driver") or device.get("simulator"))


def not_editable(draft: dict, files: dict | None = None) -> str:
    """Why the creator cannot edit this manifest, or "" if it can. ``files`` are the
    plugin's other files; without them only plugins without Python are editable."""
    devices = draft.get("device", [])
    if len(devices) != 1:
        return ("the plugin creator edits plugins with one device; copy the device you "
                "want into a plugin of its own")
    device = devices[0]
    if has_python(draft):
        return "" if files is not None else "the device has Python code"
    if not device.get("protocol"):
        return "the device has no protocol"
    if "model" in device:
        return "the plugin creator does not edit devices with models without Python"
    return ""


def device_of(draft: dict) -> dict:
    return draft["device"][0]


def slug(text: str) -> str:
    """An id from a name: "ACME PS-3005" -> "acme_ps_3005"."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


@dataclass
class Findings:
    """What :func:`check` found: errors stop saving, warnings are for the user to
    decide."""

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _clean(value: Any) -> Any:
    """The draft without empty optional entries, as it is written."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            item = _clean(item)
            if item in ("", None, [], {}) and key not in ("id", "name", "write", "query"):
                continue
            out[key] = item
        return out
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value


def check(draft: dict, files: dict[str, bytes] | None = None) -> Findings:
    """Everything wrong with a draft (and its ``files``). It is written to a temporary
    folder and read back the way Benchloom reads plugins, so every check of the plugin
    loader runs, and a Python driver is loaded."""
    found = Findings()
    plugin = draft.get("plugin", {})
    device = device_of(draft)
    python = has_python(draft)
    if not re.fullmatch(r"[a-z][a-z0-9_]*", plugin.get("id", "")):
        found.errors.append("Plugin id: lower-case letters, digits and _, starting with a "
                            "letter (such as acme)")
    if not plugin.get("name", "").strip():
        found.errors.append("Plugin name is missing")
    models = device.get("model") or []
    for entry in models or [device]:
        what = f"Model {entry.get('model')}: device" if models else "Device"
        # a model number may come first, as in the built-in plugins: hp.6655a
        if not re.fullmatch(r"[a-z0-9][a-z0-9_]*", str(entry.get("id", device.get("id", "")))):
            found.errors.append(f"{what} id: lower-case letters, digits and _ "
                                "(such as ps3005 or 6655a)")
        if not str(entry.get("name", device.get("name", ""))).strip():
            found.errors.append(f"{what} name is missing")
    commands = device.get("command", [])
    if device.get("protocol") not in PROTOCOLS and (commands or not python):
        found.errors.append("Choose a protocol")
    if not commands and not python:
        found.errors.append("The device has no commands yet")
    protocol = device.get("protocol")
    for cmd in commands:
        name = cmd.get("name") or "(no name)"
        if protocol == "modbus":
            if cmd.get("register") is None:
                found.errors.append(f"Command {name}: the register is missing")
        elif not (cmd.get("write") or cmd.get("query") or "").strip():
            found.errors.append(f"Command {name}: the message is missing (see the manual)")
        for param in cmd.get("param", []):
            numeric = param.get("type", "number") in ("number", "integer")
            limited = param.get("choices") or (param.get("min") is not None
                                                and param.get("max") is not None)
            if numeric and not limited:
                found.warnings.append(f"Command {name}: value {param.get('name')} has no "
                                      "minimum and maximum, so any number is sent")
    kind = device.get("category", "other")
    on_close = device.get("on_close")
    # a Python driver makes itself safe in its own close()
    if kind in SOURCE_KINDS and not python and not (on_close and on_close.get("command")):
        found.errors.append("Safety: choose the command that switches the output off when "
                            "a test ends")
    if found.errors:
        return found
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / plugin["id"]
        try:
            write(draft, folder, files)
            for spec in read_manifest(folder).devices:  # each model
                spec.load_driver()
                spec.load_simulator()
        except PluginError as exc:
            found.errors.append(_short(str(exc), folder))
    return found


def _short(message: str, folder: Path) -> str:
    """A loader message without the temporary folder in it."""
    return message.replace(str(folder / "plugin.toml") + ": ", "").replace(str(folder), "")


def write(draft: dict, folder: Path, files: dict[str, bytes] | None = None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plugin.toml").write_text(dumps(_clean(draft)), encoding="utf-8")
    for rel, data in (files or {}).items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def save(draft: dict, folder: Path, files: dict[str, bytes] | None = None) -> None:
    """Write the plugin into ``folder``: plugin.toml is replaced, and each of ``files``
    whose content differs from the folder's. Other files stay (the hardware log, say).
    The draft is checked first."""
    findings = check(draft, files)
    if findings.errors:
        raise PluginError("; ".join(findings.errors))
    tmp = folder.with_name(folder.name + ".saving")
    if tmp.exists():
        shutil.rmtree(tmp)
    changed = {}
    for rel, data in (files or {}).items():
        try:
            if (folder / rel).read_bytes() == data:
                continue
        except OSError:
            pass
        changed[rel] = data
    write(draft, tmp, changed)
    folder.mkdir(parents=True, exist_ok=True)
    for rel in ["plugin.toml", *changed]:
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp / rel).replace(folder / rel)
    shutil.rmtree(tmp, ignore_errors=True)


# --- writing TOML --------------------------------------------------------------------

_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")

# the order keys are written in, where it helps a reader; others follow
_ORDER = ["plugin", "id", "name", "type", "version", "manufacturer", "description", "category",
          "protocol", "transports", "default_name", "default_resource", "identity",
          "tested", "on_close", "doc", "write", "query", "register", "format", "input",
          "reply", "returns", "unit", "scale", "values", "true", "false", "sim",
          "min", "max", "choices", "default", "label", "help"]


def _key(key: str) -> str:
    return key if _BARE_KEY.fullmatch(key) else json.dumps(key, ensure_ascii=False)


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_scalar(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_key(k)} = {_scalar(v)}" for k, v in value.items()) + " }"
    raise TypeError(f"cannot write {value!r} to TOML")


def _is_table_list(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, dict) for v in value)


def _is_table(value: Any) -> bool:
    """A dict written as a [table] of its own: one holding tables. Dicts of plain values
    (values maps, on_close) are written inline."""
    return isinstance(value, dict) and any(isinstance(v, dict) or _is_table_list(v)
                                           for v in value.values())


def _sorted(table: dict) -> list[tuple[str, Any]]:
    rank = {key: i for i, key in enumerate(_ORDER)}
    return sorted(table.items(), key=lambda kv: rank.get(kv[0], len(_ORDER)))


def _table(table: dict, path: list[str], lines: list[str]) -> None:
    nested = []
    for key, value in _sorted(table):
        if _is_table(value) or _is_table_list(value):
            nested.append((key, value))
        else:
            lines.append(f"{_key(key)} = {_scalar(value)}")
    for key, value in nested:
        sub = path + [_key(key)]
        if _is_table_list(value):
            for item in value:
                lines.extend(["", f"[[{'.'.join(sub)}]]"])
                _table(item, sub, lines)
        else:
            lines.extend(["", f"[{'.'.join(sub)}]"])
            _table(value, sub, lines)


def dumps(data: dict) -> str:
    """``data`` as TOML: plain values first, then tables and lists of tables."""
    lines: list[str] = []
    for key, value in _sorted(data):
        if isinstance(value, dict):
            lines.extend(["", f"[{_key(key)}]"])
            _table(value, [_key(key)], lines)
        elif _is_table_list(value):
            for item in value:
                lines.extend(["", f"[[{_key(key)}]]"])
                _table(item, [_key(key)], lines)
        else:
            lines.insert(0, f"{_key(key)} = {_scalar(value)}")
    return "\n".join(lines).lstrip("\n") + "\n"
