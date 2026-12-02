# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""Plugin system: device drivers, command metadata and plugin discovery.

A plugin is a folder containing a ``plugin.toml`` manifest and Python files.
Each device in the manifest names a driver class (a :class:`Device` subclass)
whose methods are marked with :func:`command`. The metadata collected here is
what the Lua API, the node editor and the device panels are generated from.
"""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import inspect
import math
import re
import sys
import tomllib
import typing
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .config import AppConfig, user_plugin_dir

BUILTIN_PLUGIN_DIR = Path(__file__).parent / "plugins"

# where a plugin was found, as shown in the plugin manager
SOURCES = {"built-in": "Built-in", "user": "Installed", "folder": "Plugin folder",
           "project": "This project"}

# kinds of device a plugin can give in a [[device]] entry's ``category``, with the
# label the Add device dialog shows; a plugin may use others, and devices without
# one count as "other"
DEVICE_KINDS = {
    "dmm": "Multimeter",
    "scope": "Oscilloscope",
    "psu": "Power supply",
    "load": "Electronic load",
    "generator": "Signal generator",
    "counter": "Counter",
    "ac_source": "AC source",
    "smu": "Source measure unit",
    "analyzer": "Analyzer",
    "lcr": "LCR meter",
    "other": "Other",
}


# Names one company's instruments were sold under, by brand (lower case) -> the
# group the Add device dialog shows them in. HP's instrument business became
# Agilent in 1999 and Keysight in 2014, and many models carry all three names.
_HP_FAMILY = "HP / Agilent / Keysight"
MANUFACTURER_FAMILIES = {name: _HP_FAMILY for name in (
    "hp", "hewlett-packard", "hewlett packard", "agilent", "agilent technologies",
    "keysight", "keysight technologies")}


def kind_label(kind: str) -> str:
    """The label of a device kind, also for kinds not in :data:`DEVICE_KINDS`."""
    return DEVICE_KINDS.get(kind) or kind.replace("_", " ").strip().capitalize() or "Other"

_TYPE_NAMES = {
    float: "number",
    int: "integer",
    bool: "boolean",
    str: "string",
    list: "array",
    type(None): "nil",
}


class CommandError(Exception):
    """A device command was called with bad arguments."""


class PluginError(Exception):
    """A plugin could not be found or loaded."""


@dataclass(frozen=True)
class Param:
    """Extra metadata for one command parameter.

    ``min`` and ``max`` may name a field of the driver's model ratings instead of
    giving a number, e.g. ``max="max_volts"``: see :attr:`Device.MODELS`.
    """

    unit: str = ""
    min: float | str | None = None
    max: float | str | None = None
    choices: tuple | None = None
    doc: str = ""


@dataclass(frozen=True)
class ParamInfo:
    name: str
    type: str
    unit: str = ""
    min: float | None = None
    max: float | None = None
    choices: tuple | None = None
    doc: str = ""
    required: bool = True
    default: Any = None
    items: str = ""  # for an array: the type of its items ("number", ..., or "any")


@dataclass(frozen=True)
class CommandInfo:
    name: str
    doc: str
    params: tuple[ParamInfo, ...]
    returns: str
    unit: str


def command(doc: Any = "", *, unit: str = "", params: dict[str, Param] | None = None):
    """Mark a driver method as a command usable from scripts and nodes.

    ``unit`` is the unit of the return value. ``params`` maps parameter names
    to :class:`Param` for units, ranges and choices. Types come from the
    method's annotations.
    """

    def wrap(fn):
        fn.__benchloom_command__ = {"doc": doc, "unit": unit, "params": params or {}}
        return fn

    if callable(doc):  # used as a bare @command
        fn, doc = doc, ""
        return wrap(fn)
    return wrap


def _type_name(hint: Any) -> str:
    if typing.get_origin(hint) is list:
        return "array"
    try:
        return _TYPE_NAMES.get(hint, "any")
    except TypeError:
        return "any"


def _rating(cls: type, value: Any, where: str) -> Any:
    """A Param limit: a number as it is, or the named field of the class's model."""
    if not isinstance(value, str):
        return value
    ratings = model_ratings(cls)
    if ratings is None:
        raise PluginError(f"{cls.__name__}.{where}: the limit {value!r} names a model "
                          "rating, but the class has no model")
    try:
        return ratings[value] if isinstance(ratings, dict) else getattr(ratings, value)
    except (KeyError, AttributeError):
        raise PluginError(f"{cls.__name__}.{where}: model {cls.model!r} has no rating "
                          f"{value!r}") from None


def _model_doc(cls: type, doc: str) -> str:
    """Fill ``{field}`` in a command's text from the class's model ratings."""
    ratings = model_ratings(cls)
    if ratings is None or "{" not in doc:
        return doc
    fields = dict(ratings) if isinstance(ratings, dict) else vars(ratings)
    try:
        return doc.format_map({"model": cls.model, **fields})
    except (KeyError, ValueError, IndexError):
        return doc  # braces that are not fields: leave the text as it is


def _describe(cls: type, name: str, fn) -> CommandInfo:
    meta = fn.__benchloom_command__
    try:
        hints = typing.get_type_hints(fn)
    except Exception:
        hints = {}
    params = []
    for p in list(inspect.signature(fn).parameters.values())[1:]:
        extra = meta["params"].get(p.name, Param())
        required = p.default is inspect.Parameter.empty
        type_name = _type_name(hints[p.name]) if p.name in hints else "any"
        items = ""
        if type_name == "array":  # list[float] -> "number"; a bare list -> "any"
            args = typing.get_args(hints[p.name])
            items = _type_name(args[0]) if args else "any"
        params.append(
            ParamInfo(
                name=p.name,
                type=type_name,
                items=items,
                unit=extra.unit,
                min=_rating(cls, extra.min, f"{name}({p.name}).min"),
                max=_rating(cls, extra.max, f"{name}({p.name}).max"),
                choices=tuple(extra.choices) if extra.choices else None,
                doc=extra.doc,
                required=required,
                default=None if required else p.default,
            )
        )
    doc = _model_doc(cls, meta["doc"] or inspect.getdoc(fn) or "")
    returns = _type_name(hints["return"]) if "return" in hints else "any"
    return CommandInfo(name, doc, tuple(params), returns, meta["unit"])


def _coerce(cmd: str, p: ParamInfo, value: Any) -> Any:
    where = f"{cmd}(): argument '{p.name}'"
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if p.type in ("number", "integer") and is_number and not math.isfinite(value):
        # nan passes every min/max test and would reach the instrument (VOLT nan)
        raise CommandError(f"{where} must be a finite number, got {value!r}")
    if p.type == "number":
        if not is_number:
            raise CommandError(f"{where} must be a number, got {value!r}")
        value = float(value)
    elif p.type == "integer":
        if not is_number or float(value) != int(value):
            raise CommandError(f"{where} must be a whole number, got {value!r}")
        value = int(value)
    elif p.type == "array":
        if not isinstance(value, list):
            raise CommandError(f"{where} must be a list, got {value!r}")
        # each item is checked as a value of its own, with the parameter's limits
        return [_coerce(cmd, replace(p, name=f"{p.name}[{i}]", type=p.items or "any", items=""),
                        item) for i, item in enumerate(value, start=1)]
    elif p.type == "boolean":
        if not isinstance(value, bool):
            raise CommandError(f"{where} must be true or false, got {value!r}")
    elif p.type == "string":
        if not isinstance(value, str):
            raise CommandError(f"{where} must be a string, got {value!r}")
    unit = f" {p.unit}" if p.unit else ""
    if p.min is not None and is_number and value < p.min:
        raise CommandError(f"{where} is {value:g}{unit}, below the minimum of {p.min:g}{unit}")
    if p.max is not None and is_number and value > p.max:
        raise CommandError(f"{where} is {value:g}{unit}, above the maximum of {p.max:g}{unit}")
    if p.choices and value not in p.choices:
        options = ", ".join(repr(c) for c in p.choices)
        raise CommandError(f"{where} must be one of {options}, got {value!r}")
    return value


def model_ratings(cls: type) -> Any:
    """The ratings of the model a driver or simulator class is for, or None."""
    models = getattr(cls, "MODELS", None)
    model = getattr(cls, "model", "")
    return models.get(model) if models and model else None


_VARIANTS: dict[tuple[type, str], type] = {}


def model_variant(cls: type, model: str) -> type:
    """``cls`` for one of its ``MODELS``: a subclass with ``model`` set.

    The same class comes back for the same model, so its command metadata is
    worked out once. Works for simulators too: any class with ``MODELS``.
    """
    if model == getattr(cls, "model", None):
        return cls
    models = getattr(cls, "MODELS", None) or {}
    if model not in models:
        known = ", ".join(models) or "none"
        raise PluginError(f"{cls.__name__} has no model {model!r} (models: {known})")
    key = (cls, model)
    if key not in _VARIANTS:
        name = cls.__name__ + "_" + re.sub(r"\W", "_", model)
        _VARIANTS[key] = type(name, (cls,), {
            "model": model, "__module__": cls.__module__,
            "__qualname__": name, "__doc__": cls.__doc__})
    return _VARIANTS[key]


class Device:
    """Base class for device drivers.

    ``transport`` is an opened :class:`benchloom.transports.Transport`;
    ``settings`` holds the extra keys from the device's project entry.

    One driver can serve several models that differ in their limits: ``MODELS``
    maps a model name to its ratings (a dataclass or a dict), ``model`` names the
    one in use, and ``@command`` limits and texts refer to the ratings by field
    name (``Param(max="max_volts")``, ``"{max_volts:g} V"``). The plugin's
    ``[[device.model]]`` entries pick the model; see :func:`model_variant`.
    """

    MODELS: dict[str, Any] = {}
    model: str = ""

    @property
    def ratings(self) -> Any:
        """The ratings of this driver's model (see ``MODELS``)."""
        ratings = model_ratings(type(self))
        if ratings is None:
            raise PluginError(f"{type(self).__name__} has no model")
        return ratings

    def __init__(self, transport, settings: dict[str, Any] | None = None):
        self.transport = transport
        self.settings = settings or {}

    def connect(self) -> None:
        """Called once after the transport is open."""

    def close(self) -> None:
        """Called before the transport is closed, after a test ends.

        Drivers of sources and loads switch their output off here, unless the
        project's device entry has ``leave_output_on = true``.
        """

    def identify(self) -> str:
        """A short text proving the device answers; used by "Test connection"."""
        if "idn" in type(self).commands():
            return str(self.call("idn"))
        return ""

    def leave_output_on(self) -> bool:
        return bool(self.settings.get("leave_output_on", False))

    @classmethod
    def commands(cls) -> dict[str, CommandInfo]:
        cache = cls.__dict__.get("_benchloom_commands")
        if cache is None:
            cache = {
                name: _describe(cls, name, fn)
                for name, fn in inspect.getmembers(cls, inspect.isfunction)
                if hasattr(fn, "__benchloom_command__")
            }
            cls._benchloom_commands = cache
        return cache

    def call(self, name: str, *args: Any) -> Any:
        """Validate ``args`` against the command metadata and run the command."""
        info = type(self).commands().get(name)
        if info is None:
            raise CommandError(f"unknown command '{name}'")
        if len(args) > len(info.params):
            raise CommandError(
                f"{name}() takes at most {len(info.params)} argument(s), got {len(args)}"
            )
        values = []
        for i, p in enumerate(info.params):
            if i >= len(args) or args[i] is None:
                if p.required:
                    raise CommandError(f"{name}(): missing argument '{p.name}'")
                values.append(p.default)
            else:
                values.append(_coerce(name, p, args[i]))
        return getattr(self, name)(*values)


@dataclass
class PluginInfo:
    id: str
    name: str
    version: str
    path: Path
    description: str = ""
    devices: list["DeviceSpec"] = field(default_factory=list)
    source: str = ""  # a key of SOURCES
    manufacturer: str = ""  # of its devices, unless a device names its own

    @property
    def official(self) -> bool:
        """Shipped with Benchloom, rather than installed or found in a folder."""
        return self.source == "built-in"

    @property
    def package(self) -> str:
        return "benchloom_plugin_" + re.sub(r"\W", "_", self.id)

    def _ensure_package(self) -> None:
        loaded = sys.modules.get(self.package)
        if loaded is not None and list(loaded.__path__) != [str(self.path)]:
            # code of a plugin with the same id from another folder (another project's
            # copy, say): drop it, or this plugin would run that one's drivers
            for name in [n for n in sys.modules
                         if n == self.package or n.startswith(self.package + ".")]:
                del sys.modules[name]
        if self.package not in sys.modules:
            spec = importlib.machinery.ModuleSpec(self.package, None, is_package=True)
            module = importlib.util.module_from_spec(spec)
            module.__path__ = [str(self.path)]
            sys.modules[self.package] = module

    def load(self, ref: str) -> type:
        """Load ``"module:Class"`` from this plugin's folder."""
        module_name, _, attr = ref.partition(":")
        self._ensure_package()
        try:
            module = importlib.import_module(f"{self.package}.{module_name}")
            return getattr(module, attr)
        except Exception as exc:
            raise PluginError(f"plugin '{self.id}': cannot load '{ref}': {exc}") from exc


SETTING_TYPES = ("int", "float", "bool", "text")

# How far a device type was tried on a real instrument: the first word of a device's
# `tested` field in plugin.toml, e.g. tested = "partly: 53131A yes, 53132A not yet"
TESTED = {"yes": "Yes", "partly": "Partly", "no": "No"}


@dataclass
class SettingSpec:
    """A setting of a device entry that the app offers as a field.

    Declared in plugin.toml under ``[[device.setting]]``; the driver reads it from
    ``self.settings``. Settings a plugin does not declare can still be written into
    the device entry by hand.
    """

    name: str
    label: str
    type: str = "text"
    default: Any = None
    min: float | None = None
    max: float | None = None
    help: str = ""


@dataclass(frozen=True)
class DiscoverySpec:
    """How "Find devices" may recognize a device type: the ``[device.discovery]`` table.

    Every field is optional. ``usb`` lists USB ids ("049F:505A") seen without opening
    anything. ``talk`` is a pattern for the line a GPIB instrument sends unasked when
    addressed to talk (older HP instruments measure all the time), ``idn`` a pattern
    for its reply to ``*IDN?``. ``serial`` is a query for a serial port and its
    settings ({baud, bytesize, parity, stopbits, query, reply}); for a binary
    protocol it is instead a fixed frame in hex and a check of the reply
    ({baud, ..., query_hex, recognize}). ``listen`` holds the
    settings for a device that sends by itself ({baud, dtr, rts, recognize}), with
    ``recognize`` a ``"module:function"`` that gets the received bytes and nothing
    else. Patterns are regular expressions, searched in the reply.
    """

    usb: tuple[str, ...] = ()
    talk: str = ""
    idn: str = ""
    serial: dict | None = None
    listen: dict | None = None


_SERIAL_KEYS = {"baud", "bytesize", "parity", "stopbits", "query", "reply", "query_hex",
                "recognize"}
_LISTEN_KEYS = {"baud", "bytesize", "parity", "stopbits", "dtr", "rts", "recognize"}


def _discovery(dev: dict, manifest: Path, default_resource: str) -> DiscoverySpec | None:
    table = dev.get("discovery")
    usb = []
    if default_resource.startswith("usb://"):
        usb.append(default_resource[len("usb://"):].split("?")[0].upper())
    if table is None:
        return DiscoverySpec(usb=tuple(usb)) if usb else None
    where = f"{manifest}: device '{dev.get('id')}': discovery"

    def pattern(text: str, key: str) -> str:
        try:
            re.compile(text)
        except re.error as exc:
            raise PluginError(f"{where}.{key} is not a valid pattern: {exc}") from None
        return text

    for name in table.get("usb", ()):
        if not re.fullmatch(r"[0-9A-Fa-f]{4}:[0-9A-Fa-f]{4}", str(name)):
            raise PluginError(f"{where}.usb: {name!r} is not a USB id like 049F:505A")
        if str(name).upper() not in usb:
            usb.append(str(name).upper())
    binary = bool(table.get("serial", {}).get("query_hex"))
    serial_needed = ("baud", "query_hex", "recognize") if binary else ("baud", "query", "reply")
    for key, keys, needed in (("serial", _SERIAL_KEYS, serial_needed),
                              ("listen", _LISTEN_KEYS, ("baud", "recognize"))):
        entry = table.get(key)
        if entry is None:
            continue
        unknown = set(entry) - keys
        missing = [k for k in needed if not entry.get(k)]
        if unknown or missing:
            raise PluginError(f"{where}.{key}: " + "; ".join(
                ([f"missing {', '.join(missing)}"] if missing else [])
                + ([f"unknown {', '.join(sorted(unknown))}"] if unknown else [])))
        if int(entry["baud"]) == 1200:
            # opening an Arduino Leonardo or Pro Micro at 1200 baud starts its bootloader
            raise PluginError(f"{where}.{key}: 1200 baud is not allowed for discovery")
    serial = table.get("serial")
    if serial and binary:
        if serial.get("query") or serial.get("reply"):
            raise PluginError(f"{where}.serial: give query and reply, or query_hex and "
                              "recognize, not both")
        try:
            bytes.fromhex(serial["query_hex"])
        except (TypeError, ValueError):
            raise PluginError(f"{where}.serial.query_hex is not hex bytes like "
                              "\"01 03 00 00\"") from None
        if ":" not in serial["recognize"]:
            raise PluginError(f"{where}.serial.recognize must look like \"module:function\"")
    elif serial:
        if serial.get("recognize"):
            raise PluginError(f"{where}.serial: recognize goes with query_hex, not query")
        pattern(serial["reply"], "serial.reply")
    if table.get("listen") and ":" not in table["listen"]["recognize"]:
        raise PluginError(f"{where}.listen.recognize must look like \"module:function\"")
    return DiscoverySpec(
        usb=tuple(usb), talk=pattern(str(table.get("talk", "")), "talk"),
        idn=pattern(str(table.get("idn", "")), "idn"),
        serial=dict(table["serial"]) if table.get("serial") else None,
        listen=dict(table["listen"]) if table.get("listen") else None)


@dataclass
class DeviceSpec:
    id: str
    name: str
    plugin: PluginInfo
    driver: str
    simulator: str | None = None
    transports: tuple[str, ...] = ()
    description: str = ""
    default_name: str = ""  # suggested name in a project, e.g. "psu"
    settings: tuple[SettingSpec, ...] = ()
    default_resource: str = ""  # offered when adding the device, e.g. "usb://049F:505A"
    category: str = ""  # a key of DEVICE_KINDS, or a kind of the plugin's own
    manufacturer: str = ""
    tested: str = ""  # "yes", "partly" or "no", then ": details"; "" = not stated
    discovery: DiscoverySpec | None = None  # how "Find devices" recognizes it
    model: str = ""  # a key of the driver's MODELS, from a [[device.model]] entry
    # commands declared as data ([[device.command]]), see benchloom.datacommands
    data: Any = field(default=None, repr=False)

    @property
    def tested_status(self) -> str:
        """yes, partly, no, or "" when the plugin does not say."""
        return self.tested.partition(":")[0].strip().lower()

    @property
    def tested_text(self) -> str:
        """For people, e.g. "Partly: 53131A yes, 53132A not yet"."""
        if not self.tested_status:
            return "Not stated by the plugin"
        note = self.tested.partition(":")[2].strip()
        return TESTED[self.tested_status] + (f": {note}" if note else "")

    @property
    def kind(self) -> str:
        return self.category or "other"

    @property
    def brand(self) -> str:
        """The manufacturer the plugin names for this device, e.g. "Agilent"."""
        return self.manufacturer or self.plugin.manufacturer or self.plugin.name

    @property
    def maker(self) -> str:
        """The manufacturer the Add device dialog groups the device under: the brand,
        or its family when it is one of several names of one company."""
        return MANUFACTURER_FAMILIES.get(self.brand.casefold(), self.brand)

    def _load(self, ref: str) -> type:
        cls = self.plugin.load(ref)
        if not self.model:
            return cls
        try:
            return model_variant(cls, self.model)
        except PluginError as exc:
            raise PluginError(f"plugin '{self.plugin.id}': device '{self.id}': {exc}") from exc

    def load_driver(self) -> type[Device]:
        if self.data is None:
            return self._load(self.driver)
        if self.data._driver is None:
            from .datacommands import build_driver, default_base
            base = self._load(self.driver) if self.driver else default_base(self.data.protocol)
            defaults = {s.name: s.default for s in self.settings if s.default is not None}
            name = re.sub(r"\W", "_", self.id)
            try:
                self.data._driver = build_driver(base, self.data.protocol, self.data.commands,
                                                 self.data.on_close, defaults, name)
            except PluginError as exc:
                raise PluginError(
                    f"plugin '{self.plugin.id}': device '{self.id}': {exc}") from exc
        return self.data._driver

    def load_simulator(self) -> type | None:
        if self.simulator:
            return self._load(self.simulator)
        if self.data is None or not self.data.protocol:
            return None
        if self.data._simulator is None:
            from .datacommands import build_simulator
            self.data._simulator = build_simulator(
                self.data.protocol, self.data.commands,
                self.data.identity or f"Benchloom,{self.name},SIM,0",
                re.sub(r"\W", "_", self.id) + "_sim")
        return self.data._simulator


def _setting(entry: dict) -> SettingSpec:
    kind = entry.get("type", "text")
    if kind not in SETTING_TYPES:
        raise KeyError(f"setting type must be one of {', '.join(SETTING_TYPES)}, not {kind!r}")
    return SettingSpec(
        name=entry["name"], label=entry.get("label", entry["name"]), type=kind,
        default=entry.get("default"), min=entry.get("min"), max=entry.get("max"),
        help=entry.get("help", ""),
    )


def _tested(dev: dict, manifest: Path) -> str:
    text = str(dev.get("tested", "")).strip()
    status = text.partition(":")[0].strip().lower()
    if text and status not in TESTED:
        raise PluginError(f"{manifest}: device '{dev.get('id')}': tested must start with "
                          f"yes, partly or no, not {text!r}")
    return text


def _models(dev: dict, manifest: Path) -> list[dict]:
    """A ``[[device]]`` entry as one device per ``[[device.model]]`` in it.

    Each model is the device entry with the model's own keys on top (its ``id``,
    ``name``, ``tested``, ``discovery``, ...; ``model`` names the driver's MODELS
    key). ``{key}`` in the shared description is filled from the model's text keys.
    Without models the entry is one device, as before.
    """
    models = dev.get("model")
    if models is None:
        return [dev]
    if not isinstance(models, list) or not models:
        raise PluginError(f"{manifest}: device '{dev.get('id', dev.get('driver'))}': "
                          "model must be a list of [[device.model]] tables")
    shared = {key: value for key, value in dev.items() if key != "model"}
    devices = []
    for model in models:
        if "model" not in model:
            raise KeyError("model")
        merged = {**shared, **model}
        texts = {key: value for key, value in model.items() if isinstance(value, str)}
        if "description" not in model and "{" in merged.get("description", ""):
            try:
                merged["description"] = merged["description"].format_map(texts)
            except (KeyError, ValueError, IndexError) as exc:
                raise PluginError(f"{manifest}: device '{model.get('id')}': the "
                                  f"description needs {exc} from [[device.model]]") from None
        devices.append(merged)
    return devices


def _data(dev: dict, manifest: Path) -> Any:
    """The data commands of a device entry, or None for a device with Python only."""
    if not any(key in dev for key in ("protocol", "command", "on_close")):
        if "driver" not in dev:
            raise KeyError("driver")
        return None
    from .datacommands import DataDevice, read_commands, read_on_close
    where = f"{manifest}: device '{dev.get('id')}'"
    protocol = str(dev.get("protocol", "")).strip().lower()
    if not protocol and "driver" not in dev:
        raise PluginError(f"{where}: give a driver (Python) or a protocol for its "
                          "[[device.command]] entries")
    settings = tuple(str(s.get("name")) for s in dev.get("setting", ()))
    return DataDevice(protocol=protocol,
                      commands=read_commands(dev, protocol, settings, where),
                      on_close=read_on_close(dev, where),
                      identity=str(dev.get("identity", "")))


def read_manifest(folder: Path) -> PluginInfo:
    manifest = folder / "plugin.toml"
    try:
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        meta = data["plugin"]
        info = PluginInfo(
            id=meta["id"],
            name=meta.get("name", meta["id"]),
            version=str(meta.get("version", "0")),
            path=folder,
            description=meta.get("description", ""),
            manufacturer=str(meta.get("manufacturer", "")).strip(),
        )
        for entry in data.get("device", []):
            for dev in _models(entry, manifest):
                info.devices.append(
                    DeviceSpec(
                        id=f"{info.id}.{dev['id']}",
                        name=dev.get("name", dev["id"]),
                        plugin=info,
                        driver=dev.get("driver", ""),
                        simulator=dev.get("simulator"),
                        transports=tuple(dev.get("transports", ())),
                        description=dev.get("description", ""),
                        default_name=dev.get("default_name", ""),
                        settings=tuple(_setting(s) for s in dev.get("setting", ())),
                        default_resource=dev.get("default_resource", ""),
                        category=str(dev.get("category", "")).strip().lower(),
                        manufacturer=str(dev.get("manufacturer", "")).strip(),
                        tested=_tested(dev, manifest),
                        discovery=_discovery(dev, manifest, dev.get("default_resource", "")),
                        model=str(dev.get("model", "")),
                        data=_data(dev, manifest),
                    )
                )
    except KeyError as exc:
        raise PluginError(f"{manifest}: invalid manifest: '{exc.args[0]}' is missing") from exc
    except tomllib.TOMLDecodeError as exc:
        raise PluginError(f"{manifest}: invalid manifest: {exc}") from exc
    return info


class PluginRegistry:
    """All plugins found in a list of folders. Later folders override earlier ones.

    ``search_paths`` holds folders, or ``(folder, source)`` pairs where source is a
    key of :data:`SOURCES`. Plugins whose id is in ``disabled`` are found but not
    offered.
    """

    def __init__(self, search_paths: list, disabled=()):
        self.plugins: dict[str, PluginInfo] = {}  # the plugins in use, by id
        self.found: list[PluginInfo] = []  # every plugin found, in load order
        self.disabled = set(disabled)
        self.errors: list[str] = []
        self.broken: list[tuple[Path, str]] = []  # plugin folders that failed to load
        # the project's own plugins, when the user has not allowed them: read, never loaded
        self.blocked: list[PluginInfo] = []
        for entry in search_paths:
            root, source = entry if isinstance(entry, tuple) else (entry, "")
            root = Path(root)
            if not root.is_dir():
                continue
            for folder in sorted(root.iterdir()):
                if (folder / "plugin.toml").is_file():
                    try:
                        info = read_manifest(folder)
                    except PluginError as exc:
                        self.errors.append(str(exc))
                        self.broken.append((folder, str(exc)))
                        continue
                    info.source = source
                    self.found.append(info)
                    if info.id not in self.disabled:
                        self.plugins[info.id] = info

    @classmethod
    def default(cls, project_dir: Path | None = None, config: AppConfig | None = None,
                trust_project: bool | None = None) -> "PluginRegistry":
        """Built-in plugins, installed ones, extra folders from the app config and
        the project's own ``plugins`` folder, minus the plugins switched off.

        A project's plugins are Python code that came with the project, so they are
        used only when the user allowed it for that project (``AppConfig.trusts``;
        ``trust_project`` overrides that). Otherwise they are listed in ``blocked``.
        """
        config = config or AppConfig.load()
        paths = [(BUILTIN_PLUGIN_DIR, "built-in"), (user_plugin_dir(), "user")]
        paths += [(Path(p), "folder") for p in config.plugin_paths]
        blocked = []
        if project_dir is not None:
            if trust_project is None:
                trust_project = config.trusts(project_dir)
            if trust_project:
                paths.append((Path(project_dir) / "plugins", "project"))
            else:
                blocked = project_plugins(project_dir)
        registry = cls(paths, config.disabled_plugins)
        registry.blocked = blocked
        return registry

    def status(self, info: PluginInfo) -> str:
        """'enabled', 'disabled', or 'replaced' (a later plugin has the same id)."""
        if info.id in self.disabled:
            return "disabled"
        active = self.plugins.get(info.id)
        return "enabled" if active is not None and active.path == info.path else "replaced"

    @property
    def devices(self) -> dict[str, DeviceSpec]:
        return {d.id: d for p in self.plugins.values() for d in p.devices}

    def device(self, device_id: str) -> DeviceSpec:
        devices = self.devices
        if device_id not in devices:
            for info in self.found:
                if info.id in self.disabled and any(d.id == device_id for d in info.devices):
                    raise PluginError(f"device type '{device_id}' comes from the plugin "
                                      f"'{info.name}', which is switched off in the plugin "
                                      "manager")
            for info in self.blocked:
                if any(d.id == device_id for d in info.devices):
                    raise PluginError(f"device type '{device_id}' comes from this project's "
                                      f"own plugin '{info.name}', which was not allowed to "
                                      f"load. {PROJECT_PLUGIN_HINT}")
            known = ", ".join(sorted(devices)) or "none"
            raise PluginError(f"unknown device type '{device_id}' (available: {known})")
        return devices[device_id]


PROJECT_PLUGIN_HINT = ("Plugins are Python code and run with your permissions: allow them "
                       "when opening the project in the app, or with --trust-plugins "
                       "('benchloom run' or 'benchloom describe'), if you trust where the "
                       "project comes from.")


def project_plugins(project_dir: str | Path) -> list[PluginInfo]:
    """The plugins in a project's own ``plugins`` folder, from their manifests alone:
    nothing in them is run."""
    root = Path(project_dir) / "plugins"
    found = []
    for folder in sorted(root.iterdir()) if root.is_dir() else []:
        if (folder / "plugin.toml").is_file():
            try:
                info = read_manifest(folder)
            except PluginError:
                # unreadable, but still something the project would have loaded
                info = PluginInfo(folder.name, folder.name, "?", folder)
            info.source = "project"
            found.append(info)
    return found
