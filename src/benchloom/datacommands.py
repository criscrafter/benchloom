# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""Commands declared as data in plugin.toml, without Python.

A ``[[device]]`` entry with a ``protocol`` lists its commands under
``[[device.command]]``: what to send or ask, the values it takes with their
units and ranges, and how to read the reply. Benchloom builds the driver class
from them (and, without a ``simulator``, a simple simulator), so the plugin
creator can write such a plugin and open it again for editing.

With a ``driver`` as well, the data commands are added on top of that Python
class: they add commands, or replace ones of the same name, and the class keeps
its other methods.

Protocols:

``scpi``
    text lines; after each setting, ``SYST:ERR?`` is asked, as ``ScpiDevice.send``
    does. ``write = "VOLT {volts:.3f}"``, ``query = "MEAS:VOLT?"``.
``line``
    text lines with no error check: Arduino sketches, older instruments.
``binary``
    frames written as hex bytes with fields and checksums:
    ``write = "AA 01 {volts:u16be} {sum8}"``, ``reply = "AA 81 {value:u16be} {sum8}"``.
``modbus``
    Modbus RTU holding (or input) registers: ``register = 0x0122``,
    ``format = "u32"``, ``scale = 1000``; the device's ``address`` setting is the
    slave address (1 if not given).
"""

from __future__ import annotations

import inspect
import math
import re
import string
import struct
from dataclasses import dataclass, field, replace
from typing import Any

from .modbus import crc16, crc_ok, with_crc
from .plugin import CommandError, Device, Param, PluginError
from .transports import RawSimTransport, SimTransport

PROTOCOLS = ("scpi", "line", "binary", "modbus")

# value types a data command takes or returns, and the Python type behind each
VALUE_TYPES = {"number": float, "integer": int, "boolean": bool, "text": str}
_TYPE_ALIASES = {"float": "number", "int": "integer", "bool": "boolean", "string": "text",
                 "str": "text"}

# fields of a binary frame: format -> (struct format, size)
BINARY_FORMATS = {
    "u8": (">B", 1), "i8": (">b", 1),
    "u16be": (">H", 2), "u16le": ("<H", 2), "i16be": (">h", 2), "i16le": ("<h", 2),
    "u32be": (">I", 4), "u32le": ("<I", 4), "i32be": (">i", 4), "i32le": ("<i", 4),
    "f32be": (">f", 4), "f32le": ("<f", 4),
}
# checksums over every byte before them in the frame: name -> size
CHECKSUMS = {"sum8": 1, "xor8": 1, "crc16": 2, "crc16be": 2}
# Modbus register values: format -> (struct format, registers); 32-bit values are
# sent high word first
MODBUS_FORMATS = {"u16": (">H", 1), "i16": (">h", 1), "u32": (">I", 2), "i32": (">i", 2),
                  "f32": (">f", 2)}

# what a boolean is sent as, if the command or value does not say
_BOOL_TEXT = {"scpi": ("ON", "OFF"), "line": ("1", "0")}
_TRUE_WORDS = {"1", "ON", "TRUE", "YES"}
_FALSE_WORDS = {"0", "OFF", "FALSE", "NO"}

_COMMAND_KEYS = {"name", "doc", "write", "query", "reply", "returns", "unit", "values",
                 "true", "false", "scale", "sim", "param", "register", "format", "input"}
_PARAM_KEYS = {"name", "type", "unit", "min", "max", "choices", "values", "true", "false",
               "scale", "doc", "default"}


@dataclass(frozen=True)
class DataParam:
    """A value a data command takes."""

    name: str
    type: str = "number"
    unit: str = ""
    min: float | str | None = None  # a number, or a field of the driver's model ratings
    max: float | str | None = None
    choices: tuple | None = None
    values: dict | None = None  # choice -> what is sent for it
    true: str = ""  # what is sent for true / false; "" = the protocol's default
    false: str = ""
    scale: float = 1.0  # sent = value * scale (e.g. 1000 for volts sent as millivolts)
    doc: str = ""
    required: bool = True
    default: Any = None


@dataclass(frozen=True)
class DataCommand:
    """One ``[[device.command]]`` entry."""

    name: str
    doc: str = ""
    write: str = ""  # template of what is sent: a setting, nothing comes back
    query: str = ""  # template of what is sent: a question, its reply is read
    reply: str = ""  # template of the reply, with {value}; or of the acknowledgement
    returns: str = ""  # value type of the result; "" for a setting
    unit: str = ""
    values: dict | None = None  # result text -> instrument text, read backwards
    true: str = ""
    false: str = ""
    scale: float = 1.0  # result = what was read / scale
    sim: str = ""  # what the built-in simulator answers (a template of stored values)
    register: int | None = None  # modbus
    format: str = ""  # modbus value format
    input: bool = False  # modbus: an input register (function 4) instead of a holding one
    params: tuple[DataParam, ...] = ()

    @property
    def is_query(self) -> bool:
        return bool(self.returns)


@dataclass(frozen=True)
class OnClose:
    """The command that makes a device safe when a test ends (``on_close``)."""

    command: str
    args: tuple = ()


# --- reading the manifest ------------------------------------------------------------

def _value_type(text: Any, where: str, allow_empty: bool = False) -> str:
    name = str(text or "").strip().lower()
    if not name and allow_empty:
        return ""
    name = _TYPE_ALIASES.get(name, name)
    if name not in VALUE_TYPES:
        raise PluginError(f"{where}: type must be one of {', '.join(VALUE_TYPES)}, not {text!r}")
    return name


def _number(value: Any, where: str, key: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PluginError(f"{where}: {key} must be a number, not {value!r}")
    return float(value)


def _limit(value: Any, where: str, key: str) -> float | str | None:
    """A min or max: a number, or the name of a model rating."""
    if isinstance(value, str):
        return value
    return _number(value, where, key)


def _scale(value: Any, where: str) -> float:
    scale = _number(value, where, "scale")
    if scale is None:
        return 1.0
    if scale == 0 or not math.isfinite(scale):
        raise PluginError(f"{where}: scale must be a number other than 0")
    return scale


def _check_keys(entry: dict, allowed: set, where: str) -> None:
    unknown = sorted(set(entry) - allowed)
    if unknown:
        raise PluginError(f"{where}: unknown key(s) {', '.join(unknown)}")


def _read_param(entry: dict, where: str) -> DataParam:
    if not isinstance(entry, dict) or "name" not in entry:
        raise PluginError(f"{where}: every [[device.command.param]] needs a name")
    where = f"{where}, value '{entry['name']}'"
    _check_keys(entry, _PARAM_KEYS, where)
    if not str(entry["name"]).isidentifier():
        raise PluginError(f"{where}: the name must be a word of letters, digits and _")
    kind = _value_type(entry.get("type", "number"), where)
    values = entry.get("values")
    choices = entry.get("choices")
    if values is not None:
        if not isinstance(values, dict) or not values:
            raise PluginError(f"{where}: values must map each choice to what is sent")
        if choices is not None:
            raise PluginError(f"{where}: give choices or values, not both")
        choices = list(values)
    if choices is not None:
        if not isinstance(choices, list) or not choices:
            raise PluginError(f"{where}: choices must be a list")
        choices = tuple(choices)
    required = "default" not in entry
    return DataParam(
        name=str(entry["name"]), type=kind, unit=str(entry.get("unit", "")),
        min=_limit(entry.get("min"), where, "min"), max=_limit(entry.get("max"), where, "max"),
        choices=choices, values=dict(values) if values else None,
        true=str(entry.get("true", "")), false=str(entry.get("false", "")),
        scale=_scale(entry.get("scale"), where), doc=str(entry.get("doc", "")),
        required=required, default=entry.get("default"))


def read_commands(dev: dict, protocol: str, settings: tuple[str, ...],
                  where: str) -> tuple[DataCommand, ...]:
    """The ``[[device.command]]`` entries of a device, checked against its protocol.

    ``settings`` are the names of the device's settings, which templates may use
    as well as the command's own values (``{address:u8}``, say).
    """
    entries = dev.get("command", [])
    if entries and not protocol:
        raise PluginError(f"{where}: [[device.command]] needs a protocol "
                          f"({', '.join(PROTOCOLS)})")
    if protocol and protocol not in PROTOCOLS:
        raise PluginError(f"{where}: protocol must be one of {', '.join(PROTOCOLS)}, "
                          f"not {protocol!r}")
    commands: list[DataCommand] = []
    for entry in entries:
        if not isinstance(entry, dict) or "name" not in entry:
            raise PluginError(f"{where}: every [[device.command]] needs a name")
        here = f"{where}: command '{entry['name']}'"
        _check_keys(entry, _COMMAND_KEYS, here)
        name = str(entry["name"])
        if not name.isidentifier() or name.startswith("_"):
            raise PluginError(f"{here}: the name must be a word of letters, digits and _, "
                              "not starting with _")
        if any(c.name == name for c in commands):
            raise PluginError(f"{here}: there is already a command of that name")
        params = tuple(_read_param(p, here) for p in entry.get("param", []))
        names = [p.name for p in params]
        if len(set(names)) != len(names):
            raise PluginError(f"{here}: two values have the same name")
        seen_default = False
        for p in params:
            if not p.required:
                seen_default = True
            elif seen_default:
                raise PluginError(f"{here}: value '{p.name}' without a default comes after "
                                  "one with a default")
        values = entry.get("values")
        if values is not None and (not isinstance(values, dict) or not values):
            raise PluginError(f"{here}: values must map each result to what the instrument "
                              "sends")
        cmd = DataCommand(
            name=name, doc=str(entry.get("doc", "")),
            write=str(entry.get("write", "")), query=str(entry.get("query", "")),
            reply=str(entry.get("reply", "")),
            returns=_value_type(entry.get("returns", ""), here, allow_empty=True),
            unit=str(entry.get("unit", "")), values=dict(values) if values else None,
            true=str(entry.get("true", "")), false=str(entry.get("false", "")),
            scale=_scale(entry.get("scale"), here), sim=str(entry.get("sim", "")),
            register=entry.get("register"), format=str(entry.get("format", "")),
            input=bool(entry.get("input", False)), params=params)
        if protocol == "modbus":
            cmd = _check_modbus(cmd, here)
        else:
            cmd = _check_framed(cmd, protocol, set(names) | set(settings), here)
        commands.append(cmd)
    if protocol == "binary":
        kept = {d[0] for c in commands for k, d in parse_frame(c.write or c.query, where)
                if k == "field"}
        for c in commands:
            if c.sim and c.sim not in kept:
                raise PluginError(f"{where}: command '{c.name}': sim must name a field the "
                                  f"simulator keeps from what is sent ({', '.join(sorted(kept))})")
    return tuple(commands)


def _check_framed(cmd: DataCommand, protocol: str, fields: set, where: str) -> DataCommand:
    """Check a scpi, line or binary command; a query returns text if it does not say."""
    if cmd.register is not None or cmd.format or cmd.input:
        raise PluginError(f"{where}: register, format and input are for the modbus protocol")
    if bool(cmd.write) == bool(cmd.query):
        raise PluginError(f"{where}: give either write (a setting) or query (a question)")
    if cmd.query and not cmd.returns:
        cmd = replace(cmd, returns="text")
    if cmd.write and cmd.returns:
        raise PluginError(f"{where}: returns is for a query; a write returns nothing")
    sent = cmd.write or cmd.query
    if protocol == "binary":
        for p in cmd.params:
            if p.type == "text" and p.values is None:
                raise PluginError(f"{where}: value '{p.name}': text goes into a binary frame "
                                  "only through values, which map each choice to a number")
        if cmd.returns == "text" and cmd.values is None:
            raise PluginError(f"{where}: a binary query returns text only through values")
        parts = parse_frame(sent, where)
        for kind, data in parts:
            if kind == "any":
                raise PluginError(f"{where}: ?? (any byte) is for replies, not what is sent")
            if kind == "field" and data[0] not in fields:
                raise PluginError(f"{where}: {{{data[0]}}} is neither a value of the command "
                                  "nor a setting of the device")
        reply = cmd.reply
        if cmd.query and not reply:
            raise PluginError(f"{where}: a binary query needs a reply, such as "
                              "\"AA {value:u16be} {sum8}\"")
        if reply:
            names = [d[0] for k, d in parse_frame(reply, where) if k == "field"]
            if cmd.query and names != ["value"]:
                raise PluginError(f"{where}: the reply needs exactly one field, {{value:...}}")
            if cmd.write and names:
                raise PluginError(f"{where}: the reply of a write is checked byte by byte and "
                                  "has no fields; use ?? for bytes that vary")
    else:
        for name, spec in _text_fields(sent, where):
            if name not in fields:
                raise PluginError(f"{where}: {{{name}}} is neither a value of the command nor "
                                  "a setting of the device")
        _try_format(cmd, protocol, where)
        if cmd.reply:
            if cmd.write:
                raise PluginError(f"{where}: reply is for a query")
            if _text_fields(cmd.reply, where) != [("value", "")]:
                raise PluginError(f"{where}: the reply needs exactly one {{value}}, with no "
                                  "format after it")
    if cmd.sim and cmd.write:
        raise PluginError(f"{where}: sim is for a query")
    if cmd.sim and protocol != "binary" and any(spec for _n, spec in _text_fields(cmd.sim, where)):
        raise PluginError(f"{where}: sim answers the stored text as it was sent, so its "
                          "fields take no format: {volts}, not {volts:.3f}")
    return cmd


def _check_modbus(cmd: DataCommand, where: str) -> DataCommand:
    if cmd.write or cmd.query or cmd.reply:
        raise PluginError(f"{where}: a modbus command gives a register, not write or query")
    if not isinstance(cmd.register, int) or not 0 <= cmd.register <= 0xFFFF:
        raise PluginError(f"{where}: register must be a number from 0 to 65535 (0xFFFF)")
    fmt = cmd.format or "u16"
    if fmt not in MODBUS_FORMATS:
        raise PluginError(f"{where}: format must be one of {', '.join(MODBUS_FORMATS)}")
    cmd = replace(cmd, format=fmt)
    if cmd.returns:
        if cmd.params:
            raise PluginError(f"{where}: a register read takes no values")
    else:
        if len(cmd.params) != 1:
            raise PluginError(f"{where}: a register write takes exactly one value; to read "
                              "the register, give returns")
        if cmd.input:
            raise PluginError(f"{where}: input registers cannot be written")
    return cmd


def read_on_close(dev: dict, where: str) -> OnClose | None:
    entry = dev.get("on_close")
    if entry is None:
        return None
    if not isinstance(entry, dict) or not entry.get("command"):
        raise PluginError(f"{where}: on_close must look like "
                          "{ command = \"set_output\", args = [false] }")
    args = entry.get("args", [])
    if not isinstance(args, list):
        raise PluginError(f"{where}: on_close.args must be a list")
    return OnClose(str(entry["command"]), tuple(args))


# --- text templates ------------------------------------------------------------------

def _text_fields(template: str, where: str) -> list[tuple[str, str]]:
    """The fields of a text template as (name, format spec)."""
    try:
        parts = list(string.Formatter().parse(template))
    except ValueError as exc:
        raise PluginError(f"{where}: {template!r}: {exc}") from None
    fields = []
    for _literal, name, spec, conversion in parts:
        if name is None:
            continue
        if not name.isidentifier() or conversion:
            raise PluginError(f"{where}: {{{name}}} in {template!r} must be a plain name, "
                              "like {volts} or {volts:.3f}")
        fields.append((name, spec or ""))
    return fields


def _bool_text(protocol: str, on: str, off: str) -> tuple[str, str]:
    default_on, default_off = _BOOL_TEXT.get(protocol, ("1", "0"))
    return on or default_on, off or default_off


def _text_value(p: DataParam | None, protocol: str, value: Any) -> Any:
    """A value as it goes into a text template."""
    if p is None:
        return value
    if p.values is not None:
        return p.values[value]
    if p.type == "boolean":
        on, off = _bool_text(protocol, p.true, p.false)
        return on if value else off
    if p.type in ("number", "integer") and p.scale != 1:
        value = value * p.scale
        return int(round(value)) if p.type == "integer" else value
    return value


def _sample(p: DataParam) -> Any:
    if p.choices:
        return p.choices[0]
    return {"number": 1.0, "integer": 1, "boolean": True, "text": "x"}[p.type]


def _try_format(cmd: DataCommand, protocol: str, where: str) -> None:
    """Fill the template once with sample values, so a format that cannot work
    (``{on:.3f}`` for an on/off value, say) is found when the plugin loads."""
    by_name = {p.name: p for p in cmd.params}
    sample = {name: _text_value(by_name.get(name), protocol,
                                _sample(by_name[name]) if name in by_name else 1)
              for name, _spec in _text_fields(cmd.write or cmd.query, where)}
    try:
        (cmd.write or cmd.query).format_map(sample)
    except (ValueError, TypeError) as exc:
        raise PluginError(f"{where}: {cmd.write or cmd.query!r} cannot be filled in: {exc}") \
            from None


def _reply_pattern(template: str) -> re.Pattern:
    """A text reply template as a pattern with the group ``value``."""
    pattern = ""
    for literal, name, _spec, _conv in string.Formatter().parse(template or "{value}"):
        pattern += re.escape(literal)
        if name is not None:
            pattern += r"(?P<value>.*?)"
    return re.compile(pattern, re.DOTALL)


def _parse_result(cmd: DataCommand, protocol: str, raw: Any) -> Any:
    """What a query read, as the value the command returns."""
    if cmd.values is not None:
        text = str(raw).strip()
        for result, sent in cmd.values.items():
            if str(sent).strip().upper() == text.upper():
                return result
        raise CommandError(f"{cmd.name}(): the instrument answered {raw!r}, which is not one "
                           f"of {', '.join(repr(v) for v in cmd.values.values())}")
    if cmd.returns == "boolean":
        if isinstance(raw, (int, float)):
            return bool(raw)
        on, off = _bool_text(protocol, cmd.true, cmd.false)
        text = str(raw).strip().upper()
        if text == on.upper() or (not cmd.true and text in _TRUE_WORDS):
            return True
        if text == off.upper() or (not cmd.false and text in _FALSE_WORDS):
            return False
        raise CommandError(f"{cmd.name}(): {raw!r} is neither on nor off")
    if cmd.returns in ("number", "integer"):
        try:
            value = float(raw) / cmd.scale
        except (TypeError, ValueError):
            raise CommandError(f"{cmd.name}(): the instrument answered {raw!r}, not a "
                               "number") from None
        return int(round(value)) if cmd.returns == "integer" else value
    return str(raw)


# --- binary frames -------------------------------------------------------------------

_FIELD = re.compile(r"\{(\w+)(?::(\w+))?\}")


def parse_frame(template: str, where: str) -> list[tuple[str, Any]]:
    """A binary frame template as parts: ("bytes", b"..."), ("field", (name, format)),
    ("check", name) or ("any", None)."""
    parts: list[tuple[str, Any]] = []
    tokens = template.split()
    if not tokens:
        raise PluginError(f"{where}: the frame is empty")
    for token in tokens:
        match = _FIELD.fullmatch(token)
        if match:
            name, fmt = match.groups()
            if fmt is None:
                if name not in CHECKSUMS:
                    raise PluginError(f"{where}: {token} needs a format, such as "
                                      f"{{{name}:u16be}}; formats: {', '.join(BINARY_FORMATS)}")
                parts.append(("check", name))
            elif fmt not in BINARY_FORMATS:
                raise PluginError(f"{where}: {token}: format must be one of "
                                  f"{', '.join(BINARY_FORMATS)}")
            else:
                parts.append(("field", (name, fmt)))
        elif token == "??":
            parts.append(("any", None))
        elif re.fullmatch(r"(?:[0-9A-Fa-f]{2})+", token):
            parts.append(("bytes", bytes.fromhex(token)))
        else:
            raise PluginError(f"{where}: {token!r} in {template!r} is not hex bytes (\"AA 01\"), "
                              "a field ({volts:u16be}), a checksum ({sum8}) or ?? ")
    return parts


def _part_size(kind: str, data: Any) -> int:
    if kind == "bytes":
        return len(data)
    if kind == "field":
        return BINARY_FORMATS[data[1]][1]
    return CHECKSUMS[data] if kind == "check" else 1


def frame_size(parts: list[tuple[str, Any]]) -> int:
    return sum(_part_size(kind, data) for kind, data in parts)


def checksum(name: str, data: bytes) -> bytes:
    if name == "sum8":
        return bytes([sum(data) & 0xFF])
    if name == "xor8":
        x = 0
        for b in data:
            x ^= b
        return bytes([x])
    crc = crc16(data)
    low, high = crc & 0xFF, crc >> 8
    return bytes([low, high]) if name == "crc16" else bytes([high, low])


def _pack(fmt: str, value: Any, where: str) -> bytes:
    code, _size = BINARY_FORMATS[fmt]
    if not fmt.startswith("f"):
        value = int(round(value))
    try:
        return struct.pack(code, value)
    except struct.error:
        raise CommandError(f"{where}: {value} does not fit into {fmt}") from None


def build_frame(parts: list[tuple[str, Any]], values: dict, where: str) -> bytes:
    out = bytearray()
    for kind, data in parts:
        if kind == "bytes":
            out += data
        elif kind == "field":
            out += _pack(data[1], values.get(data[0], 0), where)
        elif kind == "check":
            out += checksum(data, bytes(out))
        else:
            out += b"\x00"
    return bytes(out)


def read_frame(parts: list[tuple[str, Any]], data: bytes, where: str) -> dict:
    """Check a received frame against its template and return its fields."""
    if len(data) != frame_size(parts):
        raise CommandError(f"{where}: expected {frame_size(parts)} bytes, got {len(data)}: "
                           f"{data.hex(' ')}")
    fields, pos = {}, 0
    for kind, part in parts:
        if kind == "bytes":
            if data[pos:pos + len(part)] != part:
                raise CommandError(f"{where}: unexpected reply {data.hex(' ')}")
            pos += len(part)
        elif kind == "field":
            code, size = BINARY_FORMATS[part[1]]
            fields[part[0]] = struct.unpack(code, data[pos:pos + size])[0]
            pos += size
        elif kind == "check":
            size = CHECKSUMS[part]
            if data[pos:pos + size] != checksum(part, data[:pos]):
                raise CommandError(f"{where}: wrong checksum in the reply {data.hex(' ')}")
            pos += size
        else:
            pos += 1
    return fields


def _binary_value(p: DataParam | None, value: Any) -> Any:
    if p is None:
        return value
    if p.values is not None:
        value = p.values[value]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise CommandError(f"value '{p.name}': in a binary frame, values must map to "
                               "numbers")
        return value
    if p.type == "boolean":
        return 1 if value else 0
    return value * p.scale if p.type in ("number", "integer") else value


# --- running commands ----------------------------------------------------------------

def _scpi_check(device: Device) -> None:
    """Ask for errors the way the driver's ``send`` does: its own ``check_errors``
    when it has one (a Python driver may change it), else the SCPI one."""
    check = getattr(device, "check_errors", None)
    if check is None:
        from .scpi import ScpiDevice
        ScpiDevice.check_errors(device)
    else:
        check()


def _modbus_address(device: Device) -> int:
    address = int(device.settings.get("address", 1))
    if not 0 <= address <= 247:
        raise CommandError(f"address must be 0 to 247, not {address}")
    return address


def _modbus_exchange(device: Device, frame: bytes, reply_size: int, where: str) -> bytes:
    transport = device.transport
    transport.clear_input()
    transport.write_raw(with_crc(frame))
    head = transport.read_raw(5)
    if head[0] != frame[0] or head[1] & 0x7F != frame[1]:
        raise CommandError(f"{where}: unexpected reply {head.hex(' ')}")
    if head[1] & 0x80:
        raise CommandError(f"{where}: the instrument rejected the request "
                           f"(Modbus exception {head[2]})")
    reply = head + transport.read_raw(reply_size - 5)
    if not crc_ok(reply):
        raise CommandError(f"{where}: wrong checksum in the reply {reply.hex(' ')}")
    return reply


def _run_modbus(device: Device, cmd: DataCommand, values: dict) -> Any:
    where = f"{cmd.name}()"
    address = _modbus_address(device)
    code, count = MODBUS_FORMATS[cmd.format]
    reg = cmd.register
    if cmd.is_query:
        function = 0x04 if cmd.input else 0x03
        frame = bytes([address, function, reg >> 8, reg & 0xFF, 0, count])
        reply = _modbus_exchange(device, frame, 5 + 2 * count, where)
        if reply[2] != 2 * count:
            raise CommandError(f"{where}: unexpected reply {reply.hex(' ')}")
        raw = struct.unpack(code, reply[3:3 + 2 * count])[0]
        return _parse_result(cmd, "modbus", raw)
    p = cmd.params[0]
    value = _binary_value(p, values[p.name])
    if not cmd.format.startswith("f"):
        value = int(round(value))
    try:
        data = struct.pack(code, value)
    except struct.error:
        raise CommandError(f"{where}: {value} does not fit into {cmd.format}") from None
    if count == 1:
        frame = bytes([address, 0x06, reg >> 8, reg & 0xFF]) + data
        reply = _modbus_exchange(device, frame, 8, where)
        if reply[:6] != frame:
            raise CommandError(f"{where}: unexpected reply {reply.hex(' ')}")
    else:
        frame = bytes([address, 0x10, reg >> 8, reg & 0xFF, 0, count, 2 * count]) + data
        reply = _modbus_exchange(device, frame, 8, where)
        if reply[:6] != frame[:6]:
            raise CommandError(f"{where}: unexpected reply {reply.hex(' ')}")
    return None


def run_command(device: Device, protocol: str, cmd: DataCommand, values: dict) -> Any:
    """Run a data command with its values (and the device's settings) in ``values``."""
    if protocol == "modbus":
        return _run_modbus(device, cmd, values)
    by_name = {p.name: p for p in cmd.params}
    where = f"{cmd.name}()"
    template = cmd.write or cmd.query
    if protocol == "binary":
        frame = build_frame(parse_frame(template, where),
                            {k: _binary_value(by_name.get(k), v) for k, v in values.items()},
                            where)
        device.transport.clear_input()
        device.transport.write_raw(frame)
        if not cmd.reply:
            return None
        parts = parse_frame(cmd.reply, where)
        fields = read_frame(parts, device.transport.read_raw(frame_size(parts)), where)
        return _parse_result(cmd, protocol, fields["value"]) if cmd.is_query else None
    text = template.format_map({k: _text_value(by_name.get(k), protocol, v)
                                for k, v in values.items()})
    if cmd.write:
        device.transport.write(text)
        if protocol == "scpi":
            _scpi_check(device)
        return None
    reply = device.transport.query(text)
    match = _reply_pattern(cmd.reply).fullmatch(reply.strip())
    if match is None:
        raise CommandError(f"{where}: the reply {reply!r} does not look like {cmd.reply!r}")
    return _parse_result(cmd, protocol, match.group("value"))


def _method(cmd: DataCommand, protocol: str, setting_defaults: dict):
    def method(self, *args, **kwargs):
        # bound like a Python method, so Python code may call it with names or
        # leave out values that have a default
        bound = method.__signature__.bind(self, *args, **kwargs)
        bound.apply_defaults()
        given = dict(list(bound.arguments.items())[1:])
        values = {**setting_defaults, **self.settings, **given}
        return run_command(self, protocol, cmd, values)

    params = [inspect.Parameter("self", inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    annotations: dict[str, Any] = {}
    for p in cmd.params:
        annotations[p.name] = VALUE_TYPES[p.type]
        params.append(inspect.Parameter(
            p.name, inspect.Parameter.POSITIONAL_OR_KEYWORD,
            default=inspect.Parameter.empty if p.required else p.default,
            annotation=VALUE_TYPES[p.type]))
    annotations["return"] = VALUE_TYPES[cmd.returns] if cmd.returns else type(None)
    method.__signature__ = inspect.Signature(params, return_annotation=annotations["return"])
    method.__annotations__ = annotations
    method.__name__ = method.__qualname__ = cmd.name
    method.__doc__ = cmd.doc
    choices_of = {p.name: p.choices for p in cmd.params}
    method.__benchloom_command__ = {
        "doc": cmd.doc, "unit": cmd.unit,
        "params": {p.name: Param(unit=p.unit, min=p.min, max=p.max,
                                 choices=choices_of[p.name], doc=p.doc)
                   for p in cmd.params}}
    return method


def default_base(protocol: str) -> type[Device]:
    """The class a data plugin without a Python driver builds on."""
    if protocol == "scpi":
        from .scpi import ScpiDevice
        return ScpiDevice
    return Device


def build_driver(base: type[Device], protocol: str, commands: tuple[DataCommand, ...],
                 on_close: OnClose | None, setting_defaults: dict, name: str) -> type[Device]:
    """A driver class: ``base`` with the data commands added (or replacing its own)."""
    namespace: dict[str, Any] = {"__module__": base.__module__, "__qualname__": name,
                                 "__doc__": base.__doc__,
                                 "data_protocol": protocol, "data_commands": commands}
    for cmd in commands:
        namespace[cmd.name] = _method(cmd, protocol, setting_defaults)
    if on_close is not None:
        base_close = base.close

        def close(self):
            try:
                if not self.leave_output_on():
                    self.call(on_close.command, *on_close.args)
            finally:
                base_close(self)

        namespace["close"] = close
    cls = type(name, (base,), namespace)
    if on_close is not None and on_close.command not in cls.commands():
        raise PluginError(f"{name}: on_close names the command {on_close.command!r}, which "
                          "the device does not have")
    return cls


# --- the built-in simulator ----------------------------------------------------------

def _write_pattern(template: str) -> tuple[re.Pattern, list[str]]:
    """A text template as a pattern that recognizes what the driver sends, and the
    names of its fields in order."""
    pattern, names = "", []
    for literal, name, _spec, _conv in string.Formatter().parse(template):
        pattern += re.escape(literal).replace(r"\ ", r"\s+")
        if name is not None:
            pattern += f"(?P<f{len(names)}>.+?)"
            names.append(name)
    return re.compile(pattern, re.IGNORECASE | re.DOTALL), names


def _header(template: str) -> str:
    return template.split(" ", 1)[0].split("{", 1)[0].strip().upper().lstrip(":")


class _TextSimMixin:
    """Recognize what the driver sends, keep what was set, answer queries with it."""

    commands_data: tuple[DataCommand, ...] = ()
    protocol: str = "line"

    def _setup(self) -> None:
        self.state: dict[str, str] = {}
        self._matchers = []
        for cmd in self.commands_data:
            template = cmd.write or cmd.query
            if self.protocol == "scpi":
                template = template.lstrip(":")  # the SCPI simulator drops a leading colon
            pattern, names = _write_pattern(template)
            self._matchers.append((cmd, pattern, names))
        # SCPI: VOLT? answers what VOLT set
        self._setters = {_header(c.write): c for c in self.commands_data if c.write}

    def answer(self, line: str) -> tuple[bool, str | None]:
        """(recognized, reply) for one line the driver sent."""
        for cmd, pattern, names in self._matchers:
            match = pattern.fullmatch(line.strip())
            if match is None:
                continue
            for i, name in enumerate(names):
                self.state[name] = match.group(f"f{i}").strip()
            if cmd.write:
                return True, None
            return True, (cmd.reply or "{value}").replace("{value}", self._value(cmd))
        return False, None

    def _value(self, cmd: DataCommand) -> str:
        if cmd.sim:
            return string.Formatter().vformat(cmd.sim, (), _Missing(self.state))
        setter = self._setters.get(_header(cmd.query).rstrip("?"))
        if setter is not None:
            names = _write_pattern(setter.write)[1]
            if names and names[0] in self.state:
                return self.state[names[0]]
        if cmd.values:
            return str(next(iter(cmd.values.values())))
        if cmd.returns == "boolean":
            return _bool_text(self.protocol, cmd.true, cmd.false)[1]
        return "0" if cmd.returns in ("number", "integer") else ""


class _Missing(dict):
    def __init__(self, state: dict):
        super().__init__(state)

    def __missing__(self, key):
        return "0"


def _scpi_sim_base():
    from .scpi import ScpiSimulator

    class DataScpiSim(_TextSimMixin, ScpiSimulator):
        protocol = "scpi"

        def __init__(self, **options):
            self._setup()
            super().__init__(**options)

        def _dispatch(self, header: str, arg: str) -> str | None:
            recognized, reply = self.answer(f"{header} {arg}".strip())
            if recognized:
                return reply
            return super()._dispatch(header, arg)

    return DataScpiSim


class DataLineSim(_TextSimMixin, SimTransport):
    protocol = "line"

    def __init__(self, **options):
        super().__init__(**options)
        self._setup()

    def handle(self, command: str) -> str | None:
        return self.answer(command)[1]


class DataBinarySim(RawSimTransport):
    commands_data: tuple[DataCommand, ...] = ()

    def __init__(self, **options):
        super().__init__(**options)
        self.state: dict[str, Any] = {}
        self._matchers = []
        for cmd in self.commands_data:
            parts = parse_frame(cmd.write or cmd.query, cmd.name)
            pattern, names = b"", []
            for kind, data in parts:
                if kind == "bytes":
                    pattern += re.escape(data)
                elif kind == "field":
                    pattern += b"(.{%d})" % BINARY_FORMATS[data[1]][1]
                    names.append(data)
                else:
                    pattern += b".{%d}" % CHECKSUMS[data]
            self._matchers.append((cmd, re.compile(pattern, re.DOTALL), names))

    def handle_bytes(self, data: bytes) -> bytes | None:
        for cmd, pattern, names in self._matchers:
            match = pattern.fullmatch(data)
            if match is None:
                continue
            for i, (name, fmt) in enumerate(names, start=1):
                self.state[name] = struct.unpack(BINARY_FORMATS[fmt][0], match.group(i))[0]
            if not cmd.reply:
                return None
            value = self.state.get(cmd.sim, 0) if cmd.sim else 0
            return build_frame(parse_frame(cmd.reply, cmd.name), {"value": value}, cmd.name)
        return None


class DataModbusSim(RawSimTransport):
    """Holding and input registers that keep what is written; every address answers."""

    def __init__(self, **options):
        super().__init__(**options)
        self.registers: dict[int, int] = {}

    def handle_bytes(self, data: bytes) -> bytes | None:
        if len(data) < 8 or not crc_ok(data):
            return None
        address, function = data[0], data[1]
        reg = int.from_bytes(data[2:4], "big")
        if function in (0x03, 0x04):
            count = int.from_bytes(data[4:6], "big")
            words = b"".join(self.registers.get(reg + i, 0).to_bytes(2, "big")
                             for i in range(count))
            return with_crc(bytes([address, function, 2 * count]) + words)
        if function == 0x06:
            self.registers[reg] = int.from_bytes(data[4:6], "big")
            return data[:8]
        if function == 0x10:
            count = int.from_bytes(data[4:6], "big")
            for i in range(count):
                self.registers[reg + i] = int.from_bytes(data[7 + 2 * i:9 + 2 * i], "big")
            return with_crc(data[:6])
        return with_crc(bytes([address, function | 0x80, 0x01]))


def build_simulator(protocol: str, commands: tuple[DataCommand, ...], identity: str,
                    name: str) -> type:
    """The built-in simulator for a data plugin without one of its own."""
    if protocol == "modbus":
        return DataModbusSim
    base = {"scpi": _scpi_sim_base(), "line": DataLineSim, "binary": DataBinarySim}[protocol]
    namespace: dict[str, Any] = {"commands_data": commands}
    if identity:
        namespace["identity"] = identity
    return type(name, (base,), namespace)


@dataclass
class DataDevice:
    """What a device entry says about data commands; kept on its DeviceSpec."""

    protocol: str = ""
    commands: tuple[DataCommand, ...] = ()
    on_close: OnClose | None = None
    identity: str = ""  # the built-in SCPI simulator's *IDN? reply
    _driver: type | None = field(default=None, repr=False, compare=False)
    _simulator: type | None = field(default=None, repr=False, compare=False)
