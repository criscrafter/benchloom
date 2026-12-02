# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""Copying a plugin for the plugin creator, built-in ones included, and the Python
commands of a plugin.

:func:`copy_plugin` copies one device of a plugin under a new plugin id: its
``[[device]]`` entry and the files of the plugin folder it needs (see
:func:`needed_files`). Simple Python commands
are turned into data commands (``[[device.command]]``) on the way, so the creator's
forms edit them:

* ``self.send(f"VOLT {volts:.4f}")`` and ``self.send("OUTP ON" if on else "OUTP OFF")``
  in a SCPI driver,
* ``return self.ask_number("MEAS:VOLT?")`` in a SCPI driver,
* ``self.transport.write(...)`` in a driver of a line instrument.

A command is turned into data only when that is exact: the new command must have the
same name, values, limits, texts and result type, and send the same lines with the
same results on a test connection, for every value tried. Anything else stays Python.

The remaining commands are Python code (:func:`python_commands`). The creator edits
their ``@command(...)`` decorator (texts, units, limits, choices) with
:func:`set_decorator`, which rewrites only the decorator and leaves the rest of the
file as it is; the code itself is edited as text.
"""

from __future__ import annotations

import ast
import copy
import json
import re
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .datacommands import _BOOL_TEXT
from .hardware_log import LOG_NAME
from .plugin import CommandInfo, DeviceSpec, PluginError, PluginInfo, read_manifest
from .transports import SimTransport

# files of a plugin folder that are not copied
_SKIP_DIRS = {"__pycache__", ".git"}
_SKIP_FILES = {"plugin.toml", LOG_NAME}

# the value types of data commands for the type names of commands
_DATA_TYPES = {"number": "number", "integer": "integer", "boolean": "boolean",
               "string": "text"}

MAX_LINE = 100  # the longest line a rewritten decorator gets


# --- files ---------------------------------------------------------------------------

def plugin_files(folder: Path) -> dict[str, bytes]:
    """Every file of a plugin folder but plugin.toml and the hardware log, by its path
    in the folder (``"hp6655a.py"``)."""
    files = {}
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder)
        if not path.is_file() or set(rel.parts[:-1]) & _SKIP_DIRS:
            continue
        if rel.as_posix() in _SKIP_FILES or path.suffix == ".pyc":
            continue
        files[rel.as_posix()] = path.read_bytes()
    return files


_DYNAMIC = ("importlib", "__import__", "pkgutil", "__path__")


def _relative_imports(rel: str, tree: ast.Module, files: dict[str, bytes]) -> set[str] | None:
    """The plugin files that ``rel`` imports with relative imports, or None when it
    may import plugin files in a way that cannot be followed."""
    found: set[str] = set()
    here = rel.split("/")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in _DYNAMIC:
            return None
        if isinstance(node, ast.Attribute) and node.attr in _DYNAMIC:
            return None
        if isinstance(node, ast.Import) and any(a.name.split(".")[0] in _DYNAMIC
                                                for a in node.names):
            return None
        if not isinstance(node, ast.ImportFrom) or not node.level:
            continue
        if node.level - 1 > len(here):
            return None
        base = here[:len(here) - (node.level - 1)]
        parts = base + (node.module.split(".") if node.module else [])
        names = [parts] + [parts + [a.name] for a in node.names]
        for path in names:
            for candidate in ("/".join(path) + ".py", "/".join(path + ["__init__.py"])):
                if candidate.lstrip("/") in files:
                    found.add(candidate.lstrip("/"))
        for i in range(len(parts)):  # the packages on the way
            init = "/".join(parts[:i] + ["__init__.py"])
            if init in files:
                found.add(init)
    return found


def needed_files(files: dict[str, bytes], entry: dict) -> dict[str, bytes]:
    """The files of a plugin that one ``[[device]]`` entry needs: the modules of its
    driver and simulator, the plugin modules they import, and every file that is not
    Python. All files, when an import cannot be followed."""
    start = []
    for ref in (entry.get("driver"), entry.get("simulator")):
        if ref:
            start.append(str(ref).split(":", 1)[0].replace(".", "/"))
    todo = [f for m in start for f in (m + ".py", m + "/__init__.py") if f in files]
    if len(todo) < len(start):
        return dict(files)
    keep: set[str] = set()
    while todo:
        rel = todo.pop()
        if rel in keep:
            continue
        keep.add(rel)
        parts = rel.split("/")
        keep.update(i for i in ("/".join(parts[:n] + ["__init__.py"])
                                for n in range(len(parts))) if i in files)
        try:
            imported = _relative_imports(rel, ast.parse(text_of(files, rel)), files)
        except (SyntaxError, UnicodeDecodeError):
            imported = None
        if imported is None:
            return dict(files)
        todo += sorted(imported - keep)
    return {rel: data for rel, data in files.items()
            if not rel.endswith(".py") or rel in keep}


def write_files(folder: Path, files: dict[str, bytes]) -> None:
    for rel, data in files.items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def text_of(files: dict[str, bytes], rel: str) -> str:
    return files[rel].decode("utf-8")


def load_spec(draft: dict, files: dict[str, bytes], device_id: str = "") -> DeviceSpec:
    """The device of ``draft``, read from a temporary folder with ``files``, with its
    driver loaded (so its code is imported while the folder exists).

    ``device_id`` picks one model of a device with ``[[device.model]]`` entries;
    otherwise it is the first.
    """
    from . import plugin_creator as pc
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / (draft["plugin"].get("id") or "draft")
        pc.write(draft, folder)
        write_files(folder, files)
        try:
            devices = read_manifest(folder).devices
            spec = next((d for d in devices if d.id.split(".", 1)[-1] == device_id),
                        devices[0])
            spec.load_driver()
            spec.load_simulator()
        except PluginError as exc:
            raise PluginError(pc._short(str(exc), folder)) from None
        except StopIteration:
            raise PluginError("the plugin has no device") from None
    return spec


# --- the Python commands of a driver ------------------------------------------------

@dataclass
class PyCommand:
    """A command of the driver that is Python code."""

    name: str
    file: str  # the source file in the plugin folder, e.g. "hp6655a.py"
    class_name: str  # the class it is defined in
    line: int  # the line of its ``def``
    meta: dict  # doc, unit and params as the decorator gives them (see edit_fields)
    info: CommandInfo  # as the app sees it, with the model's limits filled in
    editable: str = ""  # why its decorator cannot be edited in the form, or ""


def _module_file(module: str, package: str) -> str | None:
    if not module.startswith(package + "."):
        return None
    return module[len(package) + 1:].replace(".", "/") + ".py"


def _class_node(tree: ast.Module, qualname: str) -> ast.ClassDef | None:
    body = tree.body
    node = None
    for part in qualname.split("."):
        node = next((n for n in body if isinstance(n, ast.ClassDef) and n.name == part), None)
        if node is None:
            return None
        body = node.body
    return node


def _function_node(cls_node: ast.ClassDef, name: str) -> ast.FunctionDef | None:
    return next((n for n in cls_node.body
                 if isinstance(n, ast.FunctionDef) and n.name == name), None)


@dataclass
class _Source:
    """The plugin's own classes of a driver, from its MRO, with their syntax trees."""

    package: str
    trees: dict[str, ast.Module] = field(default_factory=dict)
    classes: list[tuple[type, str, ast.ClassDef]] = field(default_factory=list)

    @classmethod
    def of(cls, driver: type, package: str, files: dict[str, bytes]) -> "_Source":
        source = cls(package)
        for klass in driver.__mro__:
            rel = _module_file(klass.__module__, package)
            if rel is None or rel not in files:
                continue
            if rel not in source.trees:
                source.trees[rel] = ast.parse(text_of(files, rel))
            node = _class_node(source.trees[rel], klass.__qualname__)
            if node is not None:
                source.classes.append((klass, rel, node))
        return source

    def definition(self, name: str) -> tuple[type, str, ast.ClassDef, ast.FunctionDef] | None:
        """Where the driver's method ``name`` comes from, if from the plugin's code."""
        for klass, rel, node in self.classes:
            if name in klass.__dict__:
                fdef = _function_node(node, name)
                return (klass, rel, node, fdef) if fdef is not None else None
        return None


def _meta(fn: Any) -> dict:
    meta = getattr(fn, "__benchloom_command__", {})
    params = {}
    for pname, p in (meta.get("params") or {}).items():
        params[pname] = {"unit": p.unit, "min": p.min, "max": p.max,
                         "choices": list(p.choices) if p.choices else None, "doc": p.doc}
    return {"doc": meta.get("doc", ""), "unit": meta.get("unit", ""), "params": params}


def python_commands(spec: DeviceSpec, files: dict[str, bytes]) -> list[PyCommand]:
    """The driver's commands that are Python code in the plugin's files, in the order
    of the code. Commands of Benchloom's own base classes (``idn``, say) are left out."""
    cls = spec.load_driver()
    data = {c.name for c in spec.data.commands} if spec.data else set()
    source = _Source.of(cls, spec.plugin.package, files)
    found = []
    for name, info in cls.commands().items():
        if name in data:
            continue
        where = source.definition(name)
        if where is None:
            continue
        klass, rel, node, fdef = where
        meta = _meta(klass.__dict__[name])
        reason = ""
        if _decorator(fdef) is None:
            reason = "its @command(...) is not written out plainly; change it in the code"
        elif not isinstance(meta["doc"], str):
            reason = "its description is not plain text; change it in the code"
        found.append(PyCommand(name, rel, klass.__qualname__, fdef.lineno, meta, info,
                               reason))
    found.sort(key=lambda c: (c.file, c.line))
    return found


# --- the @command decorator -----------------------------------------------------------

_PARAM_KEYS = ("unit", "min", "max", "choices", "doc")


def _is_name(node: ast.AST, name: str) -> bool:
    return (isinstance(node, ast.Name) and node.id == name) or \
        (isinstance(node, ast.Attribute) and node.attr == name)


@dataclass
class _Decorator:
    node: ast.Call
    doc_positional: bool
    order: list[str]  # the keywords of @command, as written
    params: dict[str, dict[str, ast.AST]] | None  # Param keywords per value, as written
    nodes: dict[str, ast.AST]  # doc, unit, params


def _decorator(fdef: ast.FunctionDef) -> _Decorator | None:
    """The ``@command(...)`` of a method, when it is written out plainly: a text,
    ``unit=``, and ``params={"name": Param(unit=..., min=..., ...)}``."""
    for node in fdef.decorator_list:
        if isinstance(node, ast.Call) and _is_name(node.func, "command"):
            break
    else:
        return None
    if len(node.args) > 1 or any(k.arg not in ("doc", "unit", "params") for k in node.keywords):
        return None
    nodes = {k.arg: k.value for k in node.keywords}
    if node.args:
        nodes["doc"] = node.args[0]
    params = None
    if "params" in nodes:
        value = nodes["params"]
        if not isinstance(value, ast.Dict):
            return None
        params = {}
        for key, item in zip(value.keys, value.values):
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                return None
            if not (isinstance(item, ast.Call) and _is_name(item.func, "Param")
                    and not item.args and all(k.arg in _PARAM_KEYS for k in item.keywords)):
                return None
            params[key.value] = {k.arg: k.value for k in item.keywords}
    return _Decorator(node, bool(node.args), [k.arg for k in node.keywords], params, nodes)


def _py(value: Any) -> str:
    """A value as Python source."""
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        items = ", ".join(_py(v) for v in value)
        return f"({items},)" if len(value) == 1 else f"({items})"
    return repr(value)


def _wrap_text(text: str, width: int) -> list[str]:
    """A text as string literals of at most ``width`` characters, split at spaces."""
    pieces, current = [], ""
    for word in re.split(r"(?<= )", text):
        if current and len(_py(current + word)) > width:
            pieces.append(current)
            current = ""
        current += word
    pieces.append(current)
    return [_py(p) for p in pieces]


def _segment(lines: list[str], node: ast.AST) -> str:
    return ast.get_source_segment("".join(lines), node, padded=False)


def render_decorator(text: str, fdef: ast.FunctionDef, old: dict, new: dict) -> str:
    """The ``@command(...)`` for the fields ``new`` (doc, unit, params as from
    :func:`python_commands`), keeping the source of each field that did not change
    (a constant's name, say)."""
    dec = _decorator(fdef)
    if dec is None:
        raise PluginError(f"{fdef.name}: its @command(...) is not written out plainly")
    lines = text.splitlines(keepends=True)
    # the call starts after the @, which stays where it is
    start = _byte_col(lines[dec.node.lineno - 1], dec.node.col_offset)
    cont = " " * (start + len("command("))
    width = MAX_LINE - len(cont)

    def literal(value: Any, node: ast.AST | None, before: Any) -> str:
        if node is not None and value == before:
            return _segment(lines, node)
        return _py(value)

    parts: list[str] = []
    doc_node = dec.nodes.get("doc")
    if new["doc"]:
        if doc_node is not None and new["doc"] == old["doc"]:
            doc = _segment(lines, doc_node)
        elif len(_py(new["doc"])) > width:
            doc = ("\n" + cont).join(_wrap_text(new["doc"], width))
        else:
            doc = _py(new["doc"])
        parts.append(doc if dec.doc_positional or doc_node is None else f"doc={doc}")
    keys = [k for k in dec.order if k != "doc"]
    keys += [k for k in ("unit", "params") if k not in keys]
    for key in keys:
        if key == "unit" and new["unit"]:
            parts.append("unit=" + literal(new["unit"], dec.nodes.get("unit"),
                                           old["unit"]))
        elif key == "params":
            entries = []
            for pname, fields in new["params"].items():
                written = (dec.params or {}).get(pname, {})
                before = old["params"].get(pname, {})
                keywords = [k for k in written] + [k for k in _PARAM_KEYS if k not in written]
                args = []
                for k in keywords:
                    value = fields.get(k)
                    if value in (None, "", []):
                        continue
                    args.append(f"{k}=" + literal(value, written.get(k), before.get(k)))
                if args:
                    entries.append(f"{_py(pname)}: Param({', '.join(args)})")
            if entries:
                one = "params={" + ", ".join(entries) + "}"
                if len(cont) + len(one) + 2 > MAX_LINE:
                    one = "params={" + (",\n" + cont + " " * len("params={")).join(entries) + "}"
                parts.append(one)
    single = "command(" + ", ".join(parts) + ")"
    if "\n" not in single and start + len(single) <= MAX_LINE:
        return single
    return "command(" + (",\n" + cont).join(parts) + ")"


def _byte_col(line: str, col: int) -> int:
    """A character position in ``line`` for ast's UTF-8 byte offset ``col``."""
    return len(line.encode("utf-8")[:col].decode("utf-8", errors="ignore"))


def _replace(text: str, node: ast.AST, new: str) -> str:
    lines = text.splitlines(keepends=True)
    first, last = node.lineno - 1, node.end_lineno - 1
    start = _byte_col(lines[first], node.col_offset)
    end = _byte_col(lines[last], node.end_col_offset)
    lines[first:last + 1] = [lines[first][:start] + new + lines[last][end:]]
    return "".join(lines)


def set_decorator(files: dict[str, bytes], cmd: PyCommand, new: dict) -> dict[str, bytes]:
    """``files`` with the ``@command(...)`` of ``cmd`` written for the fields ``new``;
    nothing else in the file changes. The same files come back when nothing changed."""
    if _same_fields(cmd.meta, new):
        return files
    if cmd.editable:
        raise PluginError(f"{cmd.name}: {cmd.editable}")
    text = text_of(files, cmd.file)
    tree = ast.parse(text)
    cls_node = _class_node(tree, cmd.class_name)
    fdef = _function_node(cls_node, cmd.name) if cls_node else None
    if fdef is None:
        raise PluginError(f"{cmd.name}: not found in {cmd.file} any more")
    dec = _decorator(fdef)
    text = _replace(text, dec.node, render_decorator(text, fdef, cmd.meta, new))
    ast.parse(text)  # still Python
    return {**files, cmd.file: text.encode("utf-8")}


def _same_fields(old: dict, new: dict) -> bool:
    def norm(fields: dict) -> dict:
        params = {n: {k: v for k, v in p.items() if v not in (None, "", [])}
                  for n, p in fields.get("params", {}).items()}
        return {"doc": fields.get("doc") or "", "unit": fields.get("unit") or "",
                "params": {n: p for n, p in params.items() if p}}
    return norm(old) == norm(new)


# --- turning Python commands into data ----------------------------------------------

def _escape(text: str) -> str:
    return text.replace("{", "{{").replace("}", "}}")


def _template(node: ast.AST, params: dict[str, Any]) -> tuple[str, set[str]] | None:
    """A message in a str or f-string as a data command template, with the values it
    uses; None when it is anything else."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _escape(node.value), set()
    if not isinstance(node, ast.JoinedStr):
        return None
    template, used = "", set()
    for part in node.values:
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            template += _escape(part.value)
            continue
        if not isinstance(part, ast.FormattedValue) or part.conversion != -1:
            return None
        if not isinstance(part.value, ast.Name) or part.value.id not in params:
            return None
        if params[part.value.id].type not in ("number", "integer", "string"):
            return None  # True would be sent as "True", a data value as ON
        spec = ""
        if part.format_spec is not None:
            if not all(isinstance(v, ast.Constant) for v in part.format_spec.values):
                return None
            spec = "".join(v.value for v in part.format_spec.values)
            if "{" in spec or "}" in spec:
                return None
        template += "{" + part.value.id + (":" + spec if spec else "") + "}"
        used.add(part.value.id)
    return template, used


def _either(node: ast.IfExp, params: dict[str, Any]) -> tuple[str, str, str, str] | None:
    """``"OUTP ON" if on else "OUTP OFF"`` as (template, value, on text, off text)."""
    if not (isinstance(node.test, ast.Name) and node.test.id in params
            and params[node.test.id].type == "boolean"):
        return None
    texts = [n.value for n in (node.body, node.orelse)
             if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    if len(texts) != 2 or texts[0] == texts[1]:
        return None
    on, off = texts
    head = 0
    while head < min(len(on), len(off)) - 1 and on[head] == off[head]:
        head += 1
    while head and on[head - 1].isalnum():
        head -= 1  # split between words: "OUTP " + ON/OFF, not "OUTP O" + N/FF
    tail = 0
    while tail < min(len(on), len(off)) - head - 1 and on[-1 - tail] == off[-1 - tail]:
        tail += 1
    while tail and on[len(on) - tail].isalnum():
        tail -= 1
    end = len(on) - tail
    template = _escape(on[:head]) + "{" + node.test.id + "}" + _escape(on[end:])
    return template, node.test.id, on[head:end], off[head:len(off) - tail]


def _self_call(node: ast.AST, *path: str) -> ast.AST | None:
    """The one argument of ``self.<path>(arg)``, or None."""
    if not (isinstance(node, ast.Call) and len(node.args) == 1 and not node.keywords):
        return None
    func = node.func
    for name in reversed(path):
        if not (isinstance(func, ast.Attribute) and func.attr == name):
            return None
        func = func.value
    return node.args[0] if isinstance(func, ast.Name) and func.id == "self" else None


def _data_param(p: Any, meta: dict) -> dict | None:
    if p.type not in _DATA_TYPES:
        return None
    entry: dict[str, Any] = {"name": p.name, "type": _DATA_TYPES[p.type]}
    fields = meta["params"].get(p.name, {})
    for key in _PARAM_KEYS:
        if fields.get(key) not in (None, "", []):
            entry[key] = fields[key]
    if not p.required:
        if not isinstance(p.default, (bool, int, float, str)):
            return None
        entry["default"] = p.default
    return entry


def convert(driver: type, fdef: ast.FunctionDef, info: CommandInfo, meta: dict,
            protocol: str) -> dict | None:
    """The data command (a ``[[device.command]]`` entry) a Python command is, when it
    is one of the simple kinds; None otherwise."""
    from .scpi import ScpiDevice
    if not isinstance(meta["doc"], str):
        return None
    body = list(fdef.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    if len(body) != 1:
        return None
    args = fdef.args
    if args.vararg or args.kwarg or args.kwonlyargs or args.posonlyargs:
        return None
    params = {p.name: p for p in info.params}
    statement = body[0]
    entry: dict[str, Any] = {"name": info.name}
    message = None
    scpi = protocol == "scpi" and issubclass(driver, ScpiDevice)
    if isinstance(statement, ast.Expr):
        if scpi and driver.send is ScpiDevice.send:
            message = _self_call(statement.value, "send")
        elif protocol == "line":
            message = _self_call(statement.value, "transport", "write")
        key = "write"
    elif isinstance(statement, ast.Return) and statement.value is not None:
        if scpi and driver.ask_number is ScpiDevice.ask_number and info.returns == "number":
            message = _self_call(statement.value, "ask_number")
            entry["returns"] = "number"
        key = "query"
    if message is None:
        return None
    param_entries = []
    for p in info.params:
        param = _data_param(p, meta)
        if param is None:
            return None
        param_entries.append(param)
    if isinstance(message, ast.IfExp) and key == "write":
        either = _either(message, params)
        if either is None:
            return None
        template, name, on, off = either
        used = {name}
        param = param_entries[[p["name"] for p in param_entries].index(name)]
        default_on, default_off = _BOOL_TEXT.get(protocol, ("1", "0"))
        if (on, off) != (default_on, default_off):
            param.update(true=on, false=off)
    else:
        found = _template(message, params)
        if found is None:
            return None
        template, used = found
    if used != set(params):
        return None  # a value the message does not use
    entry[key] = template
    doc = meta["doc"] or (ast.get_docstring(fdef) or "")
    if doc:
        entry["doc"] = doc
    if meta["unit"]:
        entry["unit"] = meta["unit"]
    if param_entries:
        entry["param"] = param_entries
    return entry


def _subclasses(trees: dict[str, ast.Module], driver_classes: list[ast.ClassDef]) -> set:
    """The classes of the plugin that inherit from the driver's classes but are not
    the driver's own (another device's driver, say), as syntax nodes."""
    names = {node.name for node in driver_classes}
    mine = {id(node) for node in driver_classes}
    classes = [n for tree in trees.values() for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    found: set[int] = set()
    grown = True
    while grown:
        grown = False
        for node in classes:
            if id(node) in mine or id(node) in found:
                continue
            bases = {b.id if isinstance(b, ast.Name) else getattr(b, "attr", "")
                     for b in node.bases}
            if bases & names:
                found.add(id(node))
                names.add(node.name)
                grown = True
    return {n for n in classes if id(n) in found}


def _used_outside(trees: dict[str, ast.Module], driver_classes: list[ast.ClassDef]) -> set:
    """The names used other than as ``self.<name>`` in the driver's own classes: a
    method of that name is used by other code too. ``self.<name>`` in classes that do
    not inherit from the driver (a simulator, another device's driver) is another
    object's method and does not count."""
    others = _subclasses(trees, driver_classes)
    allowed = set()
    for tree in trees.values():
        for cls_node in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            if cls_node in others:
                continue
            for node in ast.walk(cls_node):
                is_self = isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                if is_self and node.value.id == "self":
                    allowed.add(id(node))
    for cls_node in others:  # a self.<name> there would lose the method
        for node in ast.walk(cls_node):
            allowed.discard(id(node))
    used = set()
    for tree in trees.values():
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and id(node) not in allowed:
                used.add(node.attr)
            elif isinstance(node, ast.Name):
                used.add(node.id)
    return used


def _remove(text: str, fdefs: list[ast.FunctionDef]) -> str:
    """``text`` without the methods ``fdefs`` (decorators included)."""
    lines = text.splitlines(keepends=True)
    for fdef in sorted(fdefs, key=lambda f: f.lineno, reverse=True):
        start = min([fdef.lineno] + [d.lineno for d in fdef.decorator_list]) - 1
        end = fdef.end_lineno
        if 0 < start and end < len(lines) and not lines[start - 1].strip() \
                and not lines[end].strip():
            end += 1  # one blank line between the neighbours, not two
        del lines[start:end]
    return "".join(lines)


class _Probe(SimTransport):
    """A test connection that notes every line and answers queries with a number."""

    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def handle(self, command: str) -> str | None:
        self.lines.append(command)
        if command.upper().startswith("SYST:ERR"):
            return '+0,"No error"'
        return "1.25" if "?" in command else None


def _samples(info: CommandInfo) -> list[list]:
    """Values to try a command with: each value at its limits and in between."""
    def options(p) -> list:
        if p.choices:
            return list(p.choices)
        if p.type == "boolean":
            return [True, False]
        if p.type == "string":
            return ["ABC"]
        low = p.min if p.min is not None else -2.5
        high = p.max if p.max is not None else 7.123456
        values = [low, high, low + (high - low) * 0.3712]
        return [int(round(v)) for v in values] if p.type == "integer" else values
    choices = [options(p) for p in info.params]
    base = [c[0] for c in choices]
    tries = [base]
    for i, values in enumerate(choices):
        tries += [base[:i] + [v] + base[i + 1:] for v in values[1:]]
    return tries


def _behaviour(driver: type, name: str, settings: dict) -> list:
    out = []
    for args in _samples(driver.commands()[name]):
        probe = _Probe()
        device = driver(probe, dict(settings))
        try:
            result: Any = device.call(name, *args)
        except Exception as exc:  # noqa: BLE001 - the same failure counts as the same
            result = f"raised {type(exc).__name__}"
        out.append((args, probe.lines, repr(result)))
    return out


def _same(old: type, new: type, name: str, settings: dict) -> bool:
    try:
        if old.commands()[name] != new.commands()[name]:
            return False
        return _behaviour(old, name, settings) == _behaviour(new, name, settings)
    except Exception:  # noqa: BLE001 - anything unexpected keeps the Python code
        return False


# --- copying ------------------------------------------------------------------------

@dataclass
class Copy:
    """A copied plugin, not written anywhere yet."""

    draft: dict
    files: dict[str, bytes]
    converted: list[str] = field(default_factory=list)  # now data commands
    python: list[str] = field(default_factory=list)  # left as Python code


def _entry_of(manifest: dict, device_id: str) -> dict:
    for entry in manifest.get("device", []):
        ids = [entry.get("id")] + [m.get("id") for m in entry.get("model", [])]
        if device_id in ids:
            return entry
    raise PluginError(f"the plugin has no device '{device_id}'")


def copy_plugin(info: PluginInfo, device_id: str, new_id: str, new_name: str) -> Copy:
    """One device of a plugin as a new plugin ``new_id``: its device entry (with all
    its models) and the plugin files it needs. Simple Python commands become data
    commands where that is exact (see the module's text)."""
    manifest_path = info.path / "plugin.toml"
    try:
        manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PluginError(f"{manifest_path}: {exc}") from exc
    entry = copy.deepcopy(_entry_of(manifest, device_id))
    draft = {key: copy.deepcopy(value) for key, value in manifest.items() if key != "device"}
    draft["plugin"] = {**draft.get("plugin", {}), "id": new_id, "name": new_name}
    draft["device"] = [entry]
    files = needed_files(plugin_files(info.path), entry)
    original = next(d for d in info.devices if d.id == f"{info.id}.{device_id}")
    result = Copy(draft, files)
    if not entry.get("driver"):
        return result  # a data plugin: nothing to turn into data
    old = original.load_driver()
    settings = {s.name: s.default for s in original.settings if s.default is not None}
    candidates = _candidates(old, original, files, entry)
    while candidates:
        draft_try, files_try = _converted(draft, files, old, original, candidates, entry)
        try:
            new = load_spec(draft_try, files_try, device_id).load_driver()
        except (PluginError, SyntaxError):
            candidates = {}
            break
        bad = {n for n in candidates if not _same(old, new, n, settings)}
        if not bad:
            result.draft, result.files = draft_try, files_try
            break
        candidates = {n: c for n, c in candidates.items() if n not in bad}
    result.converted = sorted(candidates)
    spec = load_spec(result.draft, result.files, device_id)
    result.python = [c.name for c in python_commands(spec, result.files)]
    return result


def _protocol(driver: type, entry: dict) -> str:
    from .scpi import ScpiDevice
    if entry.get("protocol"):
        return str(entry["protocol"]).lower()
    return "scpi" if issubclass(driver, ScpiDevice) else "line"


def _candidates(driver: type, spec: DeviceSpec, files: dict[str, bytes],
                entry: dict) -> dict[str, dict]:
    """The Python commands that look like data commands, as data commands."""
    source = _Source.of(driver, spec.plugin.package, files)
    trees = {rel: ast.parse(text_of(files, rel)) for rel in files if rel.endswith(".py")}
    driver_nodes = [node for _k, _r, node in source.classes]
    protocol = _protocol(driver, entry)
    taken = {c.get("name") for c in entry.get("command", [])}
    used = _used_outside(trees, driver_nodes)
    found = {}
    for name, info in driver.commands().items():
        where = source.definition(name)
        if where is None or name in taken:
            continue
        klass, rel, node, fdef = where
        if sum(1 for _k, _r, n in source.classes if _function_node(n, name)) > 1:
            continue  # also defined in a base class of the plugin
        if name in used:
            continue
        entry_ = convert(driver, fdef, info, _meta(klass.__dict__[name]), protocol)
        if entry_ is not None:
            found[name] = entry_
    return found


def _converted(draft: dict, files: dict[str, bytes], driver: type, spec: DeviceSpec,
               commands: dict[str, dict], entry: dict) -> tuple[dict, dict[str, bytes]]:
    """``draft`` and ``files`` with ``commands`` as data and their Python code gone."""
    draft = copy.deepcopy(draft)
    device = draft["device"][0]
    device["protocol"] = _protocol(driver, entry)
    device.setdefault("command", [])
    device["command"] += [copy.deepcopy(c) for c in commands.values()]
    source = _Source.of(driver, spec.plugin.package, files)
    by_file: dict[str, list[ast.FunctionDef]] = {}
    for name in commands:
        _klass, rel, _node, fdef = source.definition(name)
        by_file.setdefault(rel, []).append(fdef)
    files = dict(files)
    for rel, fdefs in by_file.items():
        files[rel] = _remove(text_of(files, rel), fdefs).encode("utf-8")
    return draft, files


__all__ = ["Copy", "PyCommand", "copy_plugin", "load_spec", "plugin_files",
           "python_commands", "render_decorator", "set_decorator", "write_files"]
