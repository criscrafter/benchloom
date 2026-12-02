# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""The plugin creator window: make a plugin, or change one made with it, without
writing Python; or change a copy of another plugin.

Three pages: **Basics** (the plugin and its device), **Commands** (ready-made or
own commands with their messages and allowed ranges) and **Safety** (what switches
the output off when a test ends). The draft behind the window is the manifest as a
dict; see :mod:`benchloom.plugin_creator`.

A plugin with Python code (a copy of a built-in one, say) also has a **Code** page.
Its Python commands are listed with the others: the form changes their
``@command(...)`` decorator (see :mod:`benchloom.plugin_copy`), the code page the rest.
"""

from __future__ import annotations

import copy
import html
import re
import threading
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFontDatabase, QSyntaxHighlighter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMenu, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSplitter,
    QTableWidget,
    QTableWidgetItem, QTabWidget, QToolButton, QVBoxLayout, QWidget,
)

from .. import hardware_log as hl
from .. import plugin_copy as cp
from .. import plugin_creator as pc
from .. import plugin_install
from ..config import user_plugin_dir
from ..datacommands import BINARY_FORMATS, MODBUS_FORMATS
from ..plugin import DEVICE_KINDS, PluginError, PluginRegistry, kind_label
from .editor import CodeEditor, is_dark

VALUE_TYPES = {"number": "Number", "integer": "Whole number", "boolean": "On/off",
               "text": "Text"}
SETTING_TYPES = ("int", "float", "bool", "text")

# columns of the values table
V_NAME, V_TYPE, V_UNIT, V_MIN, V_MAX, V_CHOICES, V_DEFAULT, V_SCALE, V_DOC = range(9)
VALUE_COLUMNS = ["Name", "Type", "Unit", "Min", "Max", "Choices", "Default", "Scale",
                 "Description"]
# columns of the settings table
S_NAME, S_LABEL, S_TYPE, S_DEFAULT, S_MIN, S_MAX, S_HELP = range(7)
SETTING_COLUMNS = ["Name", "Label", "Type", "Default", "Min", "Max", "Help"]


def _hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setEnabled(False)
    return label


def _cell(table: QTableWidget, row: int, column: int) -> str:
    item = table.item(row, column)
    return item.text().strip() if item else ""


def _set_cell(table: QTableWidget, row: int, column: int, text: str) -> None:
    table.setItem(row, column, QTableWidgetItem(text))


def _combo_cell(table: QTableWidget, row: int, column: int, items: dict | tuple,
                current: str) -> QComboBox:
    combo = QComboBox()
    for key in items:
        combo.addItem(items[key] if isinstance(items, dict) else key, key)
    index = combo.findData(current)
    combo.setCurrentIndex(max(index, 0))
    table.setCellWidget(row, column, combo)
    return combo


def _combo_value(table: QTableWidget, row: int, column: int) -> str:
    widget = table.cellWidget(row, column)
    return widget.currentData() if isinstance(widget, QComboBox) else ""


class _Worker(QObject):
    """Runs one job in a thread and hands its result to the window's thread."""

    finished = Signal(object, object)  # result, exception

    def __init__(self, parent=None):
        super().__init__(parent)
        self.thread: threading.Thread | None = None

    @property
    def busy(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self, job: Callable[[], Any]) -> None:
        def run():
            try:
                result, error = job(), None
            except Exception as exc:  # noqa: BLE001 - shown to the user
                result, error = None, exc
            self.finished.emit(result, error)

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def wait(self, seconds: float = 30.0) -> None:
        if self.thread is not None:
            self.thread.join(seconds)


def parse_try_values(text: str, params: list[dict]) -> list:
    """The values typed for a try ("5", "5, on", "front") as the command takes them."""
    items = [item.strip() for item in text.split(",")] if text.strip() else []
    if len(items) > len(params):
        raise ValueError(f"the command takes {len(params)} value(s), got {len(items)}")
    values = []
    for item, param in zip(items, params):
        kind = param.get("type", "number")
        if kind == "text":
            values.append(item)
            continue
        value = pc.parse_argument(item)
        if kind == "boolean" and not isinstance(value, bool):
            raise ValueError(f"{param.get('name')}: write on or off, not {item!r}")
        if kind in ("number", "integer") and (isinstance(value, bool)
                                              or not isinstance(value, (int, float))):
            raise ValueError(f"{param.get('name')}: {item!r} is not a number")
        values.append(float(value) if kind == "number" else value)
    return values


def describe_values(params: list[dict]) -> str:
    """'volts (V, 0 to 30), on (on/off)' for the values field's placeholder."""
    parts = []
    for param in params:
        notes = []
        kind = param.get("type", "number")
        if param.get("unit"):
            notes.append(param["unit"])
        if kind == "boolean":
            notes.append("on/off")
        if param.get("min") is not None and param.get("max") is not None:
            notes.append(f"{pc.format_number(param['min'])} to "
                         f"{pc.format_number(param['max'])}")
        choices = param.get("choices") or list(param.get("values") or ())
        if choices:
            notes.append(" / ".join(str(c) for c in choices))
        if "default" in param:
            notes.append(f"default {pc.format_argument(param['default'])}")
        parts.append(f"{param.get('name')} ({', '.join(notes)})" if notes
                     else str(param.get("name")))
    return ", ".join(parts)


def format_attempt(attempt: hl.Attempt) -> str:
    """One try as lines for the output box."""
    args = ", ".join(pc.format_argument(a) if not isinstance(a, str) else repr(a)
                     for a in attempt.args)
    lines = [f"\u25b6 {attempt.command}({args})"]
    lines += [f"   \u2192 {text}" for text in attempt.sent]
    lines += [f"   \u2190 {text}" for text in attempt.received]
    ms = f"{attempt.seconds * 1000:.0f} ms"
    if attempt.ok:
        result = "" if attempt.result is None else f": {attempt.result!r}"
        note = f" ({attempt.error})" if attempt.error else ""
        lines.append(f"   \u2713 worked{result}{note}  [{ms}]")
    else:
        lines.append(f"   \u2717 {attempt.error}  [{ms}]")
    return "\n".join(lines)


def _number(text: str, what: str) -> int | float | None:
    try:
        return pc.parse_number(text)
    except ValueError:
        raise ValueError(f"{what}: {text!r} is not a number") from None


def _limit(text: str, what: str, ratings: bool = True) -> int | float | str | None:
    """A min or max: a number, or (with ``ratings``) the name of a model rating
    (max_volts)."""
    if ratings and re.fullmatch(r"[A-Za-z_]\w*", text.strip()):
        return text.strip()
    return _number(text, what)


# the Python names of value types, for the values of Python commands
_PY_TYPES = {"number": "number", "integer": "integer", "boolean": "boolean",
             "string": "text"}


def python_params(info) -> list[dict]:
    """The values of a Python command (its CommandInfo) the way data commands write
    them, for the Try it box."""
    params = []
    for p in info.params:
        param: dict[str, Any] = {"name": p.name, "type": _PY_TYPES.get(p.type, "text")}
        for key in ("unit", "min", "max", "choices"):
            if getattr(p, key) not in (None, "", ()):
                param[key] = list(p.choices) if key == "choices" else getattr(p, key)
        if not p.required:
            param["default"] = p.default
        params.append(param)
    return params


class PythonHighlighter(QSyntaxHighlighter):
    """Colours for Python code, in the colours of the Lua editor."""

    KEYWORDS = set("""False None True and as assert async await break class continue def
        del elif else except finally for from global if import in is lambda nonlocal not or
        pass raise return try while with yield self""".split())
    _TOKENS = re.compile(
        r"(?P<comment>#.*)"
        r"|(?P<string>[rbfuRBFU]{0,2}(?:\"\"\"|'''|\"(?:\\.|[^\"\\])*\"?|'(?:\\.|[^'\\])*'?))"
        r"|(?P<decorator>@[\w.]+)"
        r"|(?P<number>\b\d+\.?\d*(?:[eE][+-]?\d+)?\b)"
        r"|(?P<word>\b[A-Za-z_]\w*\b)")

    def __init__(self, document, dark: bool):
        super().__init__(document)
        self.formats: dict[str, QTextCharFormat] = {}
        self.set_dark(dark)

    def set_dark(self, dark: bool) -> None:
        colors = ({"keyword": "#c792ea", "decorator": "#82aaff", "number": "#f78c6c",
                   "string": "#c3e88d", "comment": "#7f8c98"} if dark else
                  {"keyword": "#8431c5", "decorator": "#1f5fbf", "number": "#b3541e",
                   "string": "#2f7d32", "comment": "#7a8490"})
        for name, color in colors.items():
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            fmt.setFontItalic(name == "comment")
            self.formats[name] = fmt
        self.rehighlight()

    def highlightBlock(self, text: str) -> None:
        start = 0
        if self.previousBlockState() in (1, 2):  # inside a triple-quoted string
            quote = '"""' if self.previousBlockState() == 1 else "'''"
            end = text.find(quote)
            if end < 0:
                self.setFormat(0, len(text), self.formats["string"])
                self.setCurrentBlockState(self.previousBlockState())
                return
            self.setFormat(0, end + 3, self.formats["string"])
            start = end + 3
        self.setCurrentBlockState(0)
        pos = start
        while pos < len(text):
            match = self._TOKENS.search(text, pos)
            if not match:
                break
            kind = match.lastgroup
            token = match.group()
            if kind == "string" and token.lstrip("rbfuRBFU") in ('"""', "'''"):
                quote = token.lstrip("rbfuRBFU")
                end = text.find(quote, match.end())
                if end < 0:
                    self.setFormat(match.start(), len(text) - match.start(),
                                   self.formats["string"])
                    self.setCurrentBlockState(1 if quote == '"""' else 2)
                    return
                self.setFormat(match.start(), end + 3 - match.start(), self.formats["string"])
                pos = end + 3
                continue
            if kind == "word":
                if token in self.KEYWORDS:
                    self.setFormat(match.start(), len(token), self.formats["keyword"])
            else:
                self.setFormat(match.start(), len(token), self.formats[kind])
            pos = match.end()


class PythonEditor(CodeEditor):
    """The Lua editor's line numbers and markers, with Python colours and without the
    Lua completion."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.highlighter.setDocument(None)
        self.highlighter = PythonHighlighter(self.document(), is_dark(self.palette()))

    def complete(self, force: bool = False) -> None:
        return

    def go_to_line(self, line: int) -> None:
        block = self.document().findBlockByNumber(max(line - 1, 0))
        if block.isValid():
            self.setTextCursor(QTextCursor(block))
            self.centerCursor()
            self.setFocus()


class CommandEditor(QWidget):
    """The fields of one command. ``load`` shows a command, ``store`` writes the fields
    back into it. ``load_python`` and ``store_python`` do the same for the decorator
    of a Python command."""

    show_code = Signal()  # "Show in the code" for a Python command

    def __init__(self, parent=None):
        super().__init__(parent)
        self.protocol = "scpi"
        self.example = ""
        self.python: cp.PyCommand | None = None  # the Python command shown, if one is
        self.ratings = False  # min and max may name a model rating (a Python driver's)
        self.name = QLineEdit()
        self.doc = QLineEdit()
        self.kind = QComboBox()
        self.kind.addItem("Setting: sends, reads nothing back", "write")
        self.kind.addItem("Question: sends, then reads the reply", "query")
        self.message = QLineEdit()
        self.message.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.reply = QLineEdit()
        self.reply.setFont(self.message.font())
        self.returns = QComboBox()
        for key, label in VALUE_TYPES.items():
            self.returns.addItem(label, key)
        self.unit = QLineEdit()
        self.scale = QLineEdit()
        self.scale.setPlaceholderText("1")
        self.result_choices = QLineEdit()
        self.result_choices.setPlaceholderText("e.g. front=FRON, rear=REAR")
        self.sim = QLineEdit()
        self.register = QLineEdit()
        self.register.setPlaceholderText("e.g. 0x0122")
        self.format = QComboBox()
        self.format.addItems(list(MODBUS_FORMATS))
        self.input_register = QCheckBox("Input register (read only, function 4)")

        form = self.form = QFormLayout()
        form.addRow("Name", self.name)
        form.addRow("Description", self.doc)
        form.addRow("Kind", self.kind)
        form.addRow("Message", self.message)
        form.addRow("Register", self.register)
        form.addRow("Format", self.format)
        form.addRow("", self.input_register)
        form.addRow("Reply looks like", self.reply)
        form.addRow("Result", self.returns)
        form.addRow("Result unit", self.unit)
        form.addRow("Scale", self.scale)
        form.addRow("Result choices", self.result_choices)
        form.addRow("Simulator answers", self.sim)

        self.values = QTableWidget(0, len(VALUE_COLUMNS))
        self.values.setHorizontalHeaderLabels(VALUE_COLUMNS)
        self.values.verticalHeader().setVisible(False)
        self.values.horizontalHeader().setSectionResizeMode(
            V_DOC, QHeaderView.ResizeMode.Stretch)
        self.values.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.values.setMinimumHeight(110)
        add_value = self.add_value_button = QPushButton("Add value")
        add_value.clicked.connect(lambda: self.add_value({"name": "", "type": "number"}))
        remove_value = self.remove_value_button = QPushButton("Remove value")
        remove_value.clicked.connect(self._remove_value)
        value_buttons = QHBoxLayout()
        value_buttons.addWidget(add_value)
        value_buttons.addWidget(remove_value)
        value_buttons.addStretch()
        values_box = self.values_box = QGroupBox("Values the command takes")
        values_layout = QVBoxLayout(values_box)
        values_layout.addWidget(_hint(
            "Min and Max are the allowed range: Benchloom refuses anything outside it "
            "before it is sent. Take them from the manual; max_volts and the like name a "
            "rating of the device's model. Choices: a, b, or front=FRON, rear=REAR when "
            "the instrument wants other words (on=ON, off=OFF for an on/off value). "
            "Scale: what is sent is the value times this (1000 for volts sent as "
            "millivolts)."))
        values_layout.addWidget(self.values)
        values_layout.addLayout(value_buttons)

        self.syntax = QLabel()
        self.syntax.setWordWrap(True)
        self.syntax.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.code_button = QPushButton("Show in the code")
        self.code_button.clicked.connect(self.show_code)
        syntax_box = self.syntax_box = QGroupBox("How to write it")
        syntax_layout = QVBoxLayout(syntax_box)
        syntax_layout.addWidget(self.syntax)
        syntax_layout.addWidget(self.code_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.code_button.hide()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(form)
        layout.addWidget(values_box, 1)
        layout.addWidget(syntax_box)
        self.kind.currentIndexChanged.connect(self._update_rows)
        self._update_rows()

    # --- showing ---------------------------------------------------------------------
    def set_protocol(self, protocol: str) -> None:
        self.protocol = protocol
        self._update_rows()

    def _update_rows(self) -> None:
        if self.python is not None:
            returns = self.python.info.returns not in ("nil", "any")
            for widget in (self.kind, self.message, self.register, self.format,
                           self.input_register, self.reply, self.returns, self.scale,
                           self.result_choices, self.sim):
                self.form.setRowVisible(widget, False)
            self.form.setRowVisible(self.unit, returns)
            return
        modbus = self.protocol == "modbus"
        query = self.kind.currentData() == "query"
        for widget, visible in ((self.message, not modbus), (self.register, modbus),
                                (self.format, modbus), (self.input_register, modbus and query),
                                (self.reply, query and not modbus), (self.returns, query),
                                (self.unit, query), (self.scale, query),
                                (self.result_choices, query), (self.sim, query and not modbus)):
            self.form.setRowVisible(widget, visible)
        self.message.setPlaceholderText(
            f"e.g. {self.example}  (check the manual)" if self.example and not modbus
            and self.protocol in ("scpi", "line") else "from the instrument's manual")
        self.reply.setPlaceholderText("AA 82 {value:u16be} {sum8}" if self.protocol == "binary"
                                      else "empty: the whole reply is the result")
        self.sim.setPlaceholderText("e.g. {volts}: what the setting sent; empty: 0 or off")
        text = pc.SYNTAX.get(self.protocol, "")
        if self.example and self.protocol in ("scpi", "line"):
            text += (f"\n\nMany SCPI instruments use: {self.example}\nThis is only an "
                     "example; the manual says what this instrument expects.")
        self.syntax.setText(text)

    def add_value(self, param: dict) -> None:
        row = self.values.rowCount()
        self.values.insertRow(row)
        _set_cell(self.values, row, V_NAME, str(param.get("name", "")))
        _combo_cell(self.values, row, V_TYPE, VALUE_TYPES, param.get("type", "number"))
        _set_cell(self.values, row, V_UNIT, str(param.get("unit", "")))
        _set_cell(self.values, row, V_MIN, pc.format_number(param.get("min")))
        _set_cell(self.values, row, V_MAX, pc.format_number(param.get("max")))
        values = param.get("values")
        if param.get("type") == "boolean" and (param.get("true") or param.get("false")):
            values = {"on": param.get("true", ""), "off": param.get("false", "")}
        _set_cell(self.values, row, V_CHOICES, pc.format_choices(param.get("choices"), values))
        _set_cell(self.values, row, V_DEFAULT, pc.format_argument(param["default"])
                  if "default" in param else "")
        _set_cell(self.values, row, V_SCALE, pc.format_number(param.get("scale")))
        _set_cell(self.values, row, V_DOC, str(param.get("doc", "")))

    def _remove_value(self) -> None:
        row = self.values.currentRow()
        if row >= 0:
            self.values.removeRow(row)

    def _set_python(self, python: cp.PyCommand | None) -> None:
        self.python = python
        for widget in (self.name,):
            widget.setReadOnly(python is not None)
        self.add_value_button.setEnabled(python is None)
        self.remove_value_button.setEnabled(python is None)
        self.code_button.setVisible(python is not None)
        self.syntax_box.setTitle("Python code" if python is not None else "How to write it")

    def load(self, cmd: dict, example: str = "") -> None:
        self._set_python(None)
        self.values_box.show()
        for field in (self.doc, self.unit):
            field.setReadOnly(False)
        self.values.setEnabled(True)
        self.example = example
        self.name.setText(cmd.get("name", ""))
        self.doc.setText(cmd.get("doc", ""))
        query = "query" in cmd or bool(cmd.get("returns"))
        self.kind.setCurrentIndex(self.kind.findData("query" if query else "write"))
        self.message.setText(cmd.get("query", cmd.get("write", "")))
        self.reply.setText(cmd.get("reply", ""))
        self.returns.setCurrentIndex(max(self.returns.findData(cmd.get("returns", "text")), 0))
        self.unit.setText(cmd.get("unit", ""))
        self.scale.setText(pc.format_number(cmd.get("scale")))
        self.result_choices.setText(pc.format_choices(None, cmd.get("values")))
        self.sim.setText(cmd.get("sim", ""))
        register = cmd.get("register")
        self.register.setText(f"0x{register:04X}" if isinstance(register, int) else "")
        self.format.setCurrentText(cmd.get("format", "u16"))
        self.input_register.setChecked(bool(cmd.get("input")))
        self.values.setRowCount(0)
        for param in cmd.get("param", []):
            self.add_value(param)
        self._update_rows()

    def load_python(self, python: cp.PyCommand) -> None:
        """Show a Python command: its decorator's fields can be changed, the rest is
        in the code."""
        self._set_python(python)
        fields = python.meta
        editable = not python.editable
        self.name.setText(python.name)
        self.doc.setText(fields["doc"] if isinstance(fields["doc"], str) else "")
        self.unit.setText(fields["unit"])
        for field in (self.doc, self.unit):
            field.setReadOnly(not editable)
        self.values.setRowCount(0)
        for p in python.info.params:
            given = fields["params"].get(p.name, {})
            param = {"name": p.name, "type": _PY_TYPES.get(p.type, "text"),
                     **{k: v for k, v in given.items() if v not in (None, "", [])}}
            if not p.required:
                param["default"] = p.default
            self.add_value(param)
            row = self.values.rowCount() - 1
            for column in range(len(VALUE_COLUMNS)):
                item = self.values.item(row, column)
                fixed = column in (V_NAME, V_DEFAULT, V_SCALE) or not editable
                if item is not None and fixed:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.values.cellWidget(row, V_TYPE).setEnabled(False)
        self.values.setEnabled(True)
        self.values_box.setVisible(bool(python.info.params))
        note = (f"The form changes its @command(...) only: the description, units, ranges "
                f"and choices. What it sends is in the code: {python.file}, line "
                f"{python.line} (class {python.class_name}).")
        if python.editable:
            note = f"Change this command in the code: {python.editable}. ({python.file}, "\
                   f"line {python.line})"
        self.syntax.setText(note)
        self._update_rows()

    def store_python(self) -> dict:
        """The decorator fields in the form, as :func:`plugin_copy.set_decorator` takes
        them. Raises ValueError for a field that cannot be read."""
        python = self.python
        where = f"Command {python.name}"
        fields = {"doc": self.doc.text().strip(), "unit": self.unit.text().strip(),
                  "params": {}}
        for row in range(self.values.rowCount()):
            name = _cell(self.values, row, V_NAME)
            here = f"{where}, value {name}"
            param: dict[str, Any] = {"unit": _cell(self.values, row, V_UNIT),
                                     "doc": _cell(self.values, row, V_DOC)}
            for column, key in ((V_MIN, "min"), (V_MAX, "max")):
                param[key] = _limit(_cell(self.values, row, column), f"{here}, {key}")
            try:
                choices, values = pc.parse_choices(_cell(self.values, row, V_CHOICES))
            except ValueError as exc:
                raise ValueError(f"{here}: {exc}") from None
            if values:
                raise ValueError(f"{here}: a Python command takes plain choices (a, b); what "
                                 "is sent for each is in the code")
            param["choices"] = choices
            fields["params"][name] = param
        if python.editable:
            return python.meta
        return fields

    # --- storing ---------------------------------------------------------------------
    def store(self, cmd: dict) -> None:
        """Write the fields into ``cmd``, keeping keys the window does not show.
        Raises ValueError for a field that cannot be read."""
        name = self.name.text().strip()
        where = f"Command {name or '(no name)'}"
        modbus = self.protocol == "modbus"
        query = self.kind.currentData() == "query"
        for key in ("write", "query", "reply", "returns", "unit", "scale", "values",
                    "sim", "register", "format", "input", "param"):
            cmd.pop(key, None)
        cmd["name"] = name
        cmd["doc"] = self.doc.text().strip()
        if modbus:
            cmd["register"] = _number(self.register.text(), f"{where}, register")
            cmd["format"] = self.format.currentText()
            if query and self.input_register.isChecked():
                cmd["input"] = True
        else:
            cmd["query" if query else "write"] = self.message.text().strip()
        if query:
            cmd["returns"] = self.returns.currentData()
            if self.reply.text().strip() and not modbus:
                cmd["reply"] = self.reply.text().strip()
            if self.unit.text().strip():
                cmd["unit"] = self.unit.text().strip()
            scale = _number(self.scale.text(), f"{where}, scale")
            if scale is not None:
                cmd["scale"] = scale
            _choices, values = pc.parse_choices(self.result_choices.text())
            if self.result_choices.text().strip() and not values:
                raise ValueError(f"{where}: write the result choices as name=what the "
                                 "instrument answers, such as front=FRON")
            if values:
                cmd["values"] = values
            if self.sim.text().strip() and not modbus:
                cmd["sim"] = self.sim.text().strip()
        params = [self._param(row, where) for row in range(self.values.rowCount())]
        if params:
            cmd["param"] = params

    def _param(self, row: int, where: str) -> dict:
        name = _cell(self.values, row, V_NAME)
        where = f"{where}, value {name or row + 1}"
        param: dict[str, Any] = {"name": name, "type": _combo_value(self.values, row, V_TYPE)}
        if _cell(self.values, row, V_UNIT):
            param["unit"] = _cell(self.values, row, V_UNIT)
        for column, key in ((V_MIN, "min"), (V_MAX, "max"), (V_SCALE, "scale")):
            text = _cell(self.values, row, column)
            if key == "scale":
                value = _number(text, f"{where}, {key}")
            else:
                value = _limit(text, f"{where}, {key}", self.ratings)
            if value is not None:
                param[key] = value
        try:
            choices, values = pc.parse_choices(_cell(self.values, row, V_CHOICES))
        except ValueError as exc:
            raise ValueError(f"{where}: {exc}") from None
        if param["type"] == "boolean" and values:
            # on=ON, off=OFF: what is sent for on and off
            if set(values) - {"on", "off"}:
                raise ValueError(f"{where}: an on/off value takes on=..., off=... as its "
                                 "choices")
            for key, word in (("true", "on"), ("false", "off")):
                if str(values.get(word, "")).strip():
                    param[key] = str(values[word])
            choices = values = None
        if choices:
            param["choices"] = choices
        if values:
            param["values"] = values
        default = _cell(self.values, row, V_DEFAULT)
        if default:
            value = pc.parse_argument(default)
            if param["type"] == "text":
                value = default
            elif param["type"] == "number" and isinstance(value, int) \
                    and not isinstance(value, bool):
                value = float(value)
            param["default"] = value
        if _cell(self.values, row, V_DOC):
            param["doc"] = _cell(self.values, row, V_DOC)
        return param


class PluginCreatorDialog(QDialog):
    """Make a plugin (``folder`` None), or change the one in ``folder``.

    ``files`` are the plugin's other files, its Python code among them: those of a
    copy (see :func:`benchloom.plugin_copy.copy_plugin`), or of the plugin in
    ``folder``. After **Save**, ``saved_folder`` holds where the plugin was written.
    """

    def __init__(self, draft: dict | None = None, folder: Path | None = None, parent=None,
                 files: dict[str, bytes] | None = None):
        super().__init__(parent)
        self.folder = folder
        self.saved_folder: Path | None = None
        self.draft = copy.deepcopy(draft) if draft else pc.new_draft()
        if files is None and folder is not None and pc.has_python(self.draft):
            files = cp.plugin_files(folder)
        self.files: dict[str, bytes] | None = dict(files) if files is not None else None
        self.commands: list[dict] = self.device.setdefault("command", [])
        self.python_commands: list[cp.PyCommand] = []
        self.python_error = ""  # why the Python code does not load, if it does not
        self._refresh_python()
        self._current = -1  # the row the command editor shows
        self._id_edited = bool(self.draft["plugin"].get("id"))
        self._device_id_edited = bool(self.device.get("id"))
        name = self.draft["plugin"].get("name")
        self.setWindowTitle(f"Plugin creator – {name}" if folder and name
                            else "Plugin creator – new plugin")
        self.resize(1100, 900)
        self.tryout: hl.TryOut | None = None
        self.pending_log: list[dict] = []  # tries made before the plugin has a folder
        self.worker = _Worker(self)
        self.worker.finished.connect(self._job_finished)
        self._job_done: Callable[[Any, Exception | None], None] | None = None

        self.tabs = QTabWidget()
        self.tabs.addTab(self._basics_page(), "1  Basics")
        self.tabs.addTab(self._commands_page(), "2  Commands")
        self.tabs.addTab(self._safety_page(), "3  Safety")
        self.code_page = None
        if self.python_files():
            self.code_page = self._code_page()
            self.tabs.addTab(self.code_page, "4  Code")
        self.tabs.currentChanged.connect(self._page_changed)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                        | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        self.check_button = self.buttons.addButton(
            "Check", QDialogButtonBox.ButtonRole.ActionRole)
        self.check_button.clicked.connect(self.show_check)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.buttons)
        self._load_basics()
        self._fill_command_list()
        self._load_safety()

    @property
    def device(self) -> dict:
        return pc.device_of(self.draft)

    @property
    def models(self) -> list[dict]:
        """The device's ``[[device.model]]`` entries."""
        return self.device.get("model") or []

    def python_files(self) -> list[str]:
        return sorted(rel for rel in self.files or {} if rel.endswith(".py"))

    def _refresh_python(self) -> None:
        """Read the Python commands from the code again."""
        self.python_error = ""
        if not self.files or not pc.has_python(self.draft):
            self.python_commands = []
            return
        try:
            spec = cp.load_spec(self.draft, self.files)
            self.python_commands = cp.python_commands(spec, self.files)
        except (PluginError, SyntaxError) as exc:
            self.python_commands = []
            self.python_error = str(exc)

    # --- basics ----------------------------------------------------------------------
    def _basics_page(self) -> QWidget:
        self.plugin_name = QLineEdit()
        self.plugin_name.setPlaceholderText("e.g. ACME instruments")
        self.plugin_id = QLineEdit()
        self.plugin_id.setPlaceholderText("e.g. acme")
        self.manufacturer = QLineEdit()
        self.version = QLineEdit()
        self.plugin_description = QPlainTextEdit()
        self.plugin_description.setFixedHeight(54)
        self.plugin_name.textEdited.connect(self._plugin_name_edited)
        self.plugin_id.textEdited.connect(lambda: setattr(self, "_id_edited", True))
        plugin_box = QGroupBox("Plugin")
        form = QFormLayout(plugin_box)
        form.addRow("Name", self.plugin_name)
        form.addRow("Id", self.plugin_id)
        form.addRow("Manufacturer", self.manufacturer)
        form.addRow("Version", self.version)
        form.addRow("Description", self.plugin_description)
        if self.folder is not None:
            self.plugin_id.setReadOnly(True)
            self.plugin_id.setToolTip("The id of a saved plugin stays: projects use it")

        self.device_name = QLineEdit()
        self.device_name.setPlaceholderText("e.g. ACME PS-3005 power supply")
        self.device_name.textEdited.connect(self._device_name_edited)
        self.device_id = QLineEdit()
        self.device_id.setPlaceholderText("e.g. ps3005")
        self.device_id.textEdited.connect(lambda: setattr(self, "_device_id_edited", True))
        self.kind = QComboBox()
        for key, label in DEVICE_KINDS.items():
            self.kind.addItem(label, key)
        self.protocol = QComboBox()
        if pc.has_python(self.draft):
            self.protocol.addItem("None: only the Python code", "")
        for key, label in pc.PROTOCOL_LABELS.items():
            self.protocol.addItem(label, key)
        self.protocol.currentIndexChanged.connect(self._protocol_changed)
        self.transport_boxes: dict[str, QCheckBox] = {}
        transports = QVBoxLayout()
        transports.setSpacing(2)
        for key, label in pc.TRANSPORTS.items():
            self.transport_boxes[key] = box = QCheckBox(label)
            transports.addWidget(box)
        transports.addWidget(_hint("The simulator (sim://) is offered too, when there "
                                   "is one."))
        self.default_name = QLineEdit()
        self.default_name.setPlaceholderText("e.g. psu")
        self.default_resource = QLineEdit()
        self.default_resource.setPlaceholderText("e.g. serial://COM3?baud=9600")
        self.identity = QLineEdit()
        self.identity.setPlaceholderText("e.g. ACME,PS-3005,SIM,1.0")
        self.device_description = QPlainTextEdit()
        self.device_description.setFixedHeight(54)
        self.tested = QLineEdit()
        self.tested.setPlaceholderText("yes / partly / no, then : and what was tried")
        self.suggest_tested_button = QPushButton("Suggest from the log")
        self.suggest_tested_button.setToolTip(
            "Word it from the commands that worked on an instrument (not the simulator)")
        self.suggest_tested_button.clicked.connect(self.suggest_tested)
        tested = QHBoxLayout()
        tested.addWidget(self.tested, 1)
        tested.addWidget(self.suggest_tested_button)
        device_box = QGroupBox("Device")
        device_box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        device_form = self.device_form = QFormLayout(device_box)
        device_form.addRow("Name", self.device_name)
        device_form.addRow("Id", self.device_id)
        self.models_note = _hint("")
        device_form.addRow("Models", self.models_note)
        device_form.addRow("Kind", self.kind)
        device_form.addRow("Protocol", self.protocol)
        device_form.addRow("Connections", transports)
        device_form.addRow("Name in a project", self.default_name)
        device_form.addRow("Default connection", self.default_resource)
        device_form.addRow("Simulator *IDN? reply", self.identity)
        device_form.addRow("Tried on hardware", tested)
        device_form.addRow("Description", self.device_description)

        self.settings = QTableWidget(0, len(SETTING_COLUMNS))
        self.settings.setHorizontalHeaderLabels(SETTING_COLUMNS)
        self.settings.verticalHeader().setVisible(False)
        self.settings.horizontalHeader().setSectionResizeMode(
            S_HELP, QHeaderView.ResizeMode.Stretch)
        self.settings.setMinimumHeight(90)
        add = QPushButton("Add setting")
        add.clicked.connect(lambda: self._add_setting({"name": "", "type": "int"}))
        remove = QPushButton("Remove setting")
        remove.clicked.connect(lambda: self.settings.removeRow(self.settings.currentRow())
                               if self.settings.currentRow() >= 0 else None)
        buttons = QHBoxLayout()
        buttons.addWidget(add)
        buttons.addWidget(remove)
        buttons.addStretch()
        settings_box = QGroupBox("Settings of the device")
        settings_layout = QVBoxLayout(settings_box)
        settings_layout.addWidget(_hint(
            "Shown as fields when the device is added to a project, such as a bus "
            "address. Messages can use them: {address}."))
        settings_layout.addWidget(self.settings)
        settings_layout.addLayout(buttons)

        left = QVBoxLayout()
        left.addWidget(plugin_box)
        left.addStretch()
        top = QHBoxLayout()
        top.addLayout(left, 1)
        top.addWidget(device_box, 1)
        page = QWidget()
        column = QVBoxLayout(page)
        column.addLayout(top)
        column.addWidget(settings_box, 1)
        return page

    def _tested_per_model(self) -> bool:
        return any("tested" in model for model in self.models)

    def _plugin_name_edited(self, text: str) -> None:
        if not self._id_edited and self.folder is None:
            self.plugin_id.setText(pc.slug(text))

    def _device_name_edited(self, text: str) -> None:
        if not self._device_id_edited:
            self.device_id.setText(pc.slug(text))

    def _add_setting(self, setting: dict) -> None:
        row = self.settings.rowCount()
        self.settings.insertRow(row)
        _set_cell(self.settings, row, S_NAME, str(setting.get("name", "")))
        _set_cell(self.settings, row, S_LABEL, str(setting.get("label", "")))
        _combo_cell(self.settings, row, S_TYPE, SETTING_TYPES, setting.get("type", "text"))
        _set_cell(self.settings, row, S_DEFAULT, pc.format_argument(setting["default"])
                  if "default" in setting else "")
        _set_cell(self.settings, row, S_MIN, pc.format_number(setting.get("min")))
        _set_cell(self.settings, row, S_MAX, pc.format_number(setting.get("max")))
        _set_cell(self.settings, row, S_HELP, str(setting.get("help", "")))

    def _load_basics(self) -> None:
        plugin, device = self.draft["plugin"], self.device
        self.plugin_name.setText(plugin.get("name", ""))
        self.plugin_id.setText(plugin.get("id", ""))
        self.manufacturer.setText(plugin.get("manufacturer", ""))
        self.version.setText(str(plugin.get("version", "1.0.0")))
        self.plugin_description.setPlainText(plugin.get("description", ""))
        self.device_name.setText(device.get("name", ""))
        self.device_id.setText(device.get("id", ""))
        models = self.models
        self.device_form.setRowVisible(self.models_note, bool(models))
        if models:
            self.models_note.setText(
                "Each model has its own name and id: " + ", ".join(
                    f"{m.get('name', m.get('id'))} ({m.get('id')})" for m in models)
                + ". They and the models' ratings are kept as they are (plugin.toml).")
            for field in (self.device_name, self.device_id):
                field.setEnabled(False)
                field.setPlaceholderText("from the models")
            if self._tested_per_model():
                self.models_note.setText(self.models_note.text() + " So are their notes on "
                                         "what was tried on hardware.")
                self.tested.setEnabled(False)
                self.suggest_tested_button.setEnabled(False)
                self.tested.setPlaceholderText("each model says it (plugin.toml)")
        kind = device.get("category", "other")
        if self.kind.findData(kind) < 0:
            self.kind.addItem(kind_label(kind), kind)
        self.kind.setCurrentIndex(self.kind.findData(kind))
        self.protocol.setCurrentIndex(max(self.protocol.findData(device.get("protocol")), 0))
        for key, box in self.transport_boxes.items():
            box.setChecked(key in device.get("transports", ()))
        self.default_name.setText(device.get("default_name", ""))
        self.default_resource.setText(device.get("default_resource", ""))
        self.identity.setText(device.get("identity", ""))
        self.tested.setText(device.get("tested", ""))
        self.device_description.setPlainText(device.get("description", ""))
        for setting in device.get("setting", []):
            self._add_setting(setting)
        self._protocol_changed()

    def _store_basics(self) -> None:
        plugin, device = self.draft["plugin"], self.device
        plugin["name"] = self.plugin_name.text().strip()
        plugin["id"] = self.plugin_id.text().strip()
        plugin["manufacturer"] = self.manufacturer.text().strip()
        plugin["version"] = self.version.text().strip() or "1.0.0"
        plugin["description"] = self.plugin_description.toPlainText().strip()
        if not self.models:
            device["name"] = self.device_name.text().strip()
            device["id"] = self.device_id.text().strip()
        device["category"] = self.kind.currentData()
        device["protocol"] = self.protocol.currentData()
        simulated = device.get("simulator") or device["protocol"]
        device["transports"] = [key for key, box in self.transport_boxes.items()
                                if box.isChecked()] + (["sim"] if simulated else [])
        device["default_name"] = self.default_name.text().strip()
        device["default_resource"] = self.default_resource.text().strip()
        device["identity"] = (self.identity.text().strip()
                              if device["protocol"] == "scpi" else "")
        device["description"] = self.device_description.toPlainText().strip()
        tested = self.tested.text().strip()
        if tested and tested.partition(":")[0].strip().lower() not in ("yes", "partly", "no"):
            raise ValueError("Tried on hardware: start with yes, partly or no")
        if not self._tested_per_model():
            device["tested"] = tested
        settings = []
        for row in range(self.settings.rowCount()):
            name = _cell(self.settings, row, S_NAME)
            if not name:
                continue
            kind = _combo_value(self.settings, row, S_TYPE)
            setting: dict[str, Any] = {"name": name, "type": kind}
            if _cell(self.settings, row, S_LABEL):
                setting["label"] = _cell(self.settings, row, S_LABEL)
            default = _cell(self.settings, row, S_DEFAULT)
            if default:
                value = pc.parse_argument(default)
                if kind == "text":
                    value = default
                elif kind == "float" and not isinstance(value, bool):
                    value = float(_number(default, f"Setting {name}, default"))
                elif kind == "bool" and not isinstance(value, bool):
                    raise ValueError(f"Setting {name}: the default must be on or off")
                elif kind == "int" and (isinstance(value, bool) or not isinstance(value, int)):
                    raise ValueError(f"Setting {name}: the default must be a whole number")
                setting["default"] = value
            for column, key in ((S_MIN, "min"), (S_MAX, "max")):
                value = _number(_cell(self.settings, row, column), f"Setting {name}, {key}")
                if value is not None:
                    setting[key] = value
            if _cell(self.settings, row, S_HELP):
                setting["help"] = _cell(self.settings, row, S_HELP)
            settings.append(setting)
        device["setting"] = settings

    def _protocol_changed(self, *_) -> None:
        protocol = self.protocol.currentData()
        # a device with its own simulator answers *IDN? itself
        self.device_form.setRowVisible(
            self.identity, protocol == "scpi" and not self.device.get("simulator"))
        if hasattr(self, "editor"):
            self.editor.set_protocol(protocol)

    # --- commands --------------------------------------------------------------------
    def _commands_page(self) -> QWidget:
        self.command_list = QListWidget()
        self.command_list.currentRowChanged.connect(self._select_command)
        self.ready_button = QToolButton()
        self.ready_button.setText("Add ready-made")
        self.ready_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.ready_menu = QMenu(self.ready_button)
        self.ready_menu.aboutToShow.connect(self._fill_ready_menu)
        self.ready_button.setMenu(self.ready_menu)
        own = QPushButton("Add own")
        own.clicked.connect(self.add_own_command)
        self.remove_command_button = QPushButton("Remove")
        self.remove_command_button.clicked.connect(self.remove_command)
        up, down = QPushButton("Up"), QPushButton("Down")
        up.clicked.connect(lambda: self._move_command(-1))
        down.clicked.connect(lambda: self._move_command(1))
        buttons = QHBoxLayout()
        for button in (self.ready_button, own, self.remove_command_button):
            buttons.addWidget(button)
        moves = QHBoxLayout()
        moves.addWidget(up)
        moves.addWidget(down)
        moves.addStretch()
        left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(_hint("Each command becomes a Lua function (psu:set_voltage(5)), a "
                               "node and an entry in the Devices panel."))
        column.addWidget(self.command_list, 1)
        self.python_note = _hint("")
        self.python_note.hide()
        column.addWidget(self.python_note)
        column.addLayout(buttons)
        column.addLayout(moves)
        self.editor = CommandEditor()
        self.editor.ratings = bool(self.device.get("driver"))
        self.editor.setEnabled(False)
        self.editor.show_code.connect(self.show_selected_code)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(left)
        # in a scroll area, so a small window scrolls instead of squeezing the fields
        editor_scroll = QScrollArea()
        editor_scroll.setWidget(self.editor)
        editor_scroll.setWidgetResizable(True)
        editor_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        editor_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        splitter.addWidget(editor_scroll)
        splitter.setSizes([280, 800])
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(splitter, 1)
        layout.addWidget(self._try_box())
        return page

    # --- trying commands -------------------------------------------------------------
    def _try_box(self) -> QGroupBox:
        self.resource = QComboBox()
        self.resource.setEditable(True)
        self.resource.setMinimumWidth(300)
        self.resource.lineEdit().setPlaceholderText("sim://, serial://COM8?baud=9600, "
                                                    "prologix://COM17/11")
        self.try_model = QComboBox()
        for model in self.models:
            self.try_model.addItem(str(model.get("model") or model.get("id")), model.get("id"))
        self.try_model.setVisible(bool(self.models))
        self.try_model.setToolTip("The model to try: its limits apply")
        self.connect_button = QPushButton("Connect")
        self.connect_button.clicked.connect(self.toggle_connection)
        self.connection_status = QLabel("Not connected")
        self.connection_status.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.try_values = QLineEdit()
        self.try_values.returnPressed.connect(self.run_selected)
        self.run_button = QPushButton("Run")
        self.run_button.clicked.connect(self.run_selected)
        self.try_output = QPlainTextEdit()
        self.try_output.setReadOnly(True)
        self.try_output.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.try_output.setFixedHeight(130)
        connection = QHBoxLayout()
        connection.addWidget(QLabel("Connection"))
        connection.addWidget(self.resource)
        connection.addWidget(self.try_model)
        connection.addWidget(self.connect_button)
        connection.addWidget(self.connection_status, 1)
        run = QHBoxLayout()
        run.addWidget(QLabel("Values"))
        run.addWidget(self.try_values, 1)
        run.addWidget(self.run_button)
        box = QGroupBox("Try it")
        column = QVBoxLayout(box)
        column.addLayout(connection)
        column.addLayout(run)
        column.addWidget(self.try_output)
        column.addWidget(_hint(
            "Runs the selected command as a script would, with its range checks. Every try "
            f"goes into {hl.LOG_NAME} in the plugin's folder (for a new plugin, once it is "
            "saved). Disconnect runs the Safety command. The simulator knows the messages "
            "as they were when you connected."))
        self._update_try_controls()
        return box

    def _fill_resources(self) -> None:
        current = self.resource.currentText()
        self.resource.clear()
        options = [self.default_resource.text().strip(), "sim://"]
        try:
            from .devices import serial_ports
            options += [f"serial://{port}" for port, _description in serial_ports()]
        except Exception:  # noqa: BLE001 - no serial support: just no ports listed
            pass
        for option in dict.fromkeys(o for o in options if o):
            self.resource.addItem(option)
        self.resource.setCurrentText(current or options[0] or "sim://")

    def _update_try_controls(self) -> None:
        busy = self.worker.busy
        connected = self.tryout is not None
        self.connect_button.setText("Disconnect" if connected else "Connect")
        self.connect_button.setEnabled(not busy)
        self.resource.setEnabled(not connected and not busy)
        self.try_model.setEnabled(not connected and not busy)
        name, params = self._selected_for_trying()
        self.run_button.setEnabled(connected and not busy and name is not None)
        self.run_button.setText(f"Run {name or ''}".strip() if name is not None else "Run")
        self.try_values.setEnabled(name is not None and bool(params))
        self.try_values.setPlaceholderText(
            describe_values(params) if params else "this command takes no values")

    def _selected_for_trying(self) -> tuple[str | None, list[dict]]:
        """The name and values of the command the editor shows, or (None, [])."""
        row = self._current
        if 0 <= row < len(self.commands):
            cmd = self.commands[row]
            return cmd.get("name", ""), cmd.get("param", [])
        python = self._python_at(row)
        if python is not None:
            return python.name, python_params(python.info)
        return None, []

    def _show(self, text: str) -> None:
        self.try_output.appendPlainText(text)
        bar = self.try_output.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _start(self, job: Callable[[], Any], done) -> None:
        self._job_done = done
        self.worker.start(job)
        self._update_try_controls()

    def _job_finished(self, result: Any, error: Exception | None) -> None:
        done, self._job_done = self._job_done, None
        if done is not None:
            done(result, error)
        self._update_try_controls()

    def _record(self, attempt: hl.Attempt | None) -> None:
        if attempt is None:
            return
        self._show(format_attempt(attempt))
        entry = attempt.entry()
        if self.folder is not None:
            try:
                hl.append(self.folder, [entry])
                return
            except OSError as exc:
                self._show(f"   (could not write the log: {exc})")
        self.pending_log.append(entry)

    def _draft_for_trying(self) -> dict | None:
        try:
            return copy.deepcopy(self.collect())
        except (ValueError, PluginError) as exc:
            QMessageBox.warning(self, "Try it", str(exc))
            return None

    def toggle_connection(self) -> None:
        if self.tryout is not None:
            self.disconnect_tryout()
            return
        draft = self._draft_for_trying()
        resource = self.resource.currentText().strip()
        if draft is None or not resource or self.worker.busy:
            return
        self._show(f"Connecting to {resource} \u2026")

        files = dict(self.files) if self.files is not None else None
        model = self.try_model.currentData() or ""

        def job():
            tryout = hl.TryOut(resource, draft, files, model)
            try:
                return tryout, tryout.identify(draft), tryout.connect_driver(draft)
            except BaseException:
                tryout.close()
                raise

        def done(result, error):
            if error is not None:
                self._show(f"\u2717 could not connect: {hl._message(error)}")
                self.connection_status.setText("Not connected")
                return
            self.tryout, attempt, connected = result
            if attempt.error and attempt.ok:  # not asked
                self._show(f"Connected ({attempt.error}).")
            else:
                self._record(attempt)
            self._record(connected)  # the Python driver's connect()
            who = self.tryout.idn or ("simulator" if self.tryout.simulated else resource)
            self.connection_status.setText(f"Connected: {who}")

        self._start(job, done)

    def run_selected(self) -> None:
        if self.tryout is None or self.worker.busy or self._selected_for_trying()[0] is None:
            return
        draft = self._draft_for_trying()
        if draft is None:
            return
        name, params = self._selected_for_trying()  # after collect(): the stored fields
        try:
            values = parse_try_values(self.try_values.text(), params)
        except ValueError as exc:
            QMessageBox.warning(self, "Try it", str(exc))
            return
        tryout = self.tryout
        tryout.files = dict(self.files) if self.files is not None else None

        def done(attempt, error):
            if error is not None:
                self._show(f"\u2717 {hl._message(error)}")
            else:
                self._record(attempt)

        self._start(lambda: tryout.run(draft, name, values), done)

    def disconnect_tryout(self, wait: bool = False) -> None:
        """Run the Safety command, then close the connection. With ``wait``, in this
        thread (the window is closing)."""
        if self.tryout is None:
            return
        tryout = self.tryout
        try:
            draft = copy.deepcopy(self.collect())
        except (ValueError, PluginError):
            draft = copy.deepcopy(self.draft)

        def job():
            try:
                return tryout.run_on_close(draft)
            finally:
                tryout.close()

        def done(attempt, error):
            self.tryout = None
            if error is not None:
                self._show(f"\u2717 {hl._message(error)}")
            elif attempt is not None:
                self._show("Safety command before disconnecting:")
                self._record(attempt)
            self._show("Disconnected.")
            self.connection_status.setText("Not connected")

        if wait:
            self.worker.wait()
            try:
                result, error = job(), None
            except Exception as exc:  # noqa: BLE001 - shown in the output
                result, error = None, exc
            done(result, error)
            self._update_try_controls()
        else:
            self._start(job, done)

    def suggest_tested(self) -> None:
        entries = (hl.read(self.folder) if self.folder is not None else []) + self.pending_log
        names = [c.get("name", "") for c in self.commands if c.get("name")]
        names += [c.name for c in self.python_commands]
        self.tested.setText(hl.suggest_tested(entries, names))

    def done(self, result: int) -> None:
        """Closing the window: wait for a running try, and make the device safe."""
        self.worker.wait()
        self.disconnect_tryout(wait=True)
        super().done(result)

    def _example(self, cmd: dict) -> str:
        ready = {r.name: r for r in pc.ready_commands(self.kind.currentData())}
        return ready[cmd["name"]].example if cmd.get("name") in ready else ""

    def _python_at(self, row: int) -> cp.PyCommand | None:
        index = row - len(self.commands)
        return self.python_commands[index] if 0 <= index < len(self.python_commands) else None

    def _fill_command_list(self, select: int = 0) -> None:
        self.command_list.blockSignals(True)
        self.command_list.clear()
        for cmd in self.commands:
            self.command_list.addItem(QListWidgetItem(cmd.get("name") or "(no name)"))
        for python in self.python_commands:
            item = QListWidgetItem(f"{python.name}   (Python)")
            item.setToolTip(f"Python code in {python.file}, line {python.line}")
            self.command_list.addItem(item)
        self.command_list.blockSignals(False)
        if self.python_error:
            self.python_note.setText(f"The Python code does not load, so its commands are "
                                     f"not listed: {self.python_error}")
        elif self.python_commands:
            self.python_note.setText("(Python): a command in the code. The form changes its "
                                     "description, units and ranges; the Code page the rest.")
        self.python_note.setVisible(bool(self.python_error or self.python_commands))
        self._current = -1
        rows = self.command_list.count()
        if rows:
            self.command_list.setCurrentRow(min(max(select, 0), rows - 1))
        else:
            self.editor.setEnabled(False)

    def store_command(self) -> None:
        """Write the editor's fields into the command it shows: a data command's into
        the draft, a Python command's into its decorator in the code."""
        if 0 <= self._current < len(self.commands):
            self.editor.store(self.commands[self._current])
            item = self.command_list.item(self._current)
            if item is not None:
                item.setText(self.commands[self._current].get("name") or "(no name)")
            return
        python = self._python_at(self._current)
        if python is None or self.editor.python is not python:
            return
        fields = self.editor.store_python()
        try:
            files = cp.set_decorator(self.files, python, fields)
        except (PluginError, SyntaxError) as exc:
            raise ValueError(str(exc)) from None
        if files is not self.files:
            self.files = files
            python.meta = copy.deepcopy(fields)
            self._show_code_file(python.file, keep_view=True)

    def _select_command(self, row: int) -> None:
        if row == self._current:
            return
        try:
            self.store_command()
        except ValueError as exc:
            QMessageBox.warning(self, "Plugin creator", str(exc))
            self.command_list.blockSignals(True)
            self.command_list.setCurrentRow(self._current)
            self.command_list.blockSignals(False)
            return
        self._current = row
        python = self._python_at(row)
        if 0 <= row < len(self.commands):
            self.editor.setEnabled(True)
            self.editor.load(self.commands[row], self._example(self.commands[row]))
        elif python is not None:
            self.editor.setEnabled(True)
            self.editor.load_python(python)
        else:
            self.editor.setEnabled(False)
        self.remove_command_button.setEnabled(python is None)
        self.try_values.clear()
        self._update_try_controls()

    def _fill_ready_menu(self) -> None:
        self.ready_menu.clear()
        kind = self.kind.currentData()
        ready = pc.ready_commands(kind)
        if not ready:
            action = self.ready_menu.addAction(
                f"None for {kind_label(kind)}: add your own")
            action.setEnabled(False)
            return
        have = {cmd.get("name") for cmd in self.commands}
        have |= {python.name for python in self.python_commands}
        for command in ready:
            action = self.ready_menu.addAction(f"{command.name}  –  {command.doc}")
            action.setEnabled(command.name not in have)
            action.triggered.connect(lambda _=False, c=command: self.add_ready_command(c))

    def add_ready_command(self, ready: pc.ReadyCommand) -> None:
        self._add_command(pc.command_from_ready(ready))

    def add_own_command(self) -> None:
        self._add_command({"name": "", "doc": "", "write": ""})
        self.editor.name.setFocus()

    def _add_command(self, cmd: dict) -> None:
        try:
            self.store_command()
        except ValueError as exc:
            QMessageBox.warning(self, "Plugin creator", str(exc))
            return
        self.commands.append(cmd)
        self._fill_command_list(select=len(self.commands) - 1)

    def remove_command(self) -> None:
        row = self.command_list.currentRow()
        if 0 <= row < len(self.commands):
            del self.commands[row]
            self._current = -1
            self._fill_command_list(select=row)

    def _move_command(self, step: int) -> None:
        row = self.command_list.currentRow()
        target = row + step
        if not (0 <= row < len(self.commands) and 0 <= target < len(self.commands)):
            return
        try:
            self.store_command()
        except ValueError as exc:
            QMessageBox.warning(self, "Plugin creator", str(exc))
            return
        self.commands[row], self.commands[target] = self.commands[target], self.commands[row]
        self._fill_command_list(select=target)

    # --- safety ----------------------------------------------------------------------
    def _safety_page(self) -> QWidget:
        self.safety_text = QLabel()  # not greyed out: for sources it is a requirement
        self.safety_text.setWordWrap(True)
        self.safety_command = QComboBox()
        self.safety_argument = QLineEdit()
        self.safety_argument.setPlaceholderText("e.g. off")
        self.safety_command.currentIndexChanged.connect(self._safety_command_changed)
        form = QFormLayout()
        form.addRow("When a test ends, run", self.safety_command)
        form.addRow("With the value", self.safety_argument)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self.safety_text)
        layout.addLayout(form)
        layout.addWidget(_hint(
            "It runs after every test: at the end, after an error and after Stop, unless "
            "the project's device entry asks to leave the output on. Try it on the "
            "instrument before relying on it."))
        layout.addStretch()
        return page

    def _fill_safety_commands(self, keep: str) -> None:
        self.safety_command.blockSignals(True)
        self.safety_command.clear()
        self.safety_command.addItem("(nothing)", "")
        for cmd in self.commands:
            if cmd.get("name") and not cmd.get("returns") and len(cmd.get("param", [])) <= 1:
                self.safety_command.addItem(cmd["name"], cmd["name"])
        for python in self.python_commands:
            if python.info.returns in ("nil", "any") and len(python.info.params) <= 1:
                self.safety_command.addItem(f"{python.name}   (Python)", python.name)
        index = self.safety_command.findData(keep)
        if index < 0 and keep:
            self.safety_command.addItem(f"{keep} (not among the commands)", keep)
            index = self.safety_command.count() - 1
        self.safety_command.setCurrentIndex(max(index, 0))
        self.safety_command.blockSignals(False)
        self.safety_argument.setEnabled(bool(self._safety_param()))

    def _safety_param(self) -> dict | None:
        name = self.safety_command.currentData()
        for cmd in self.commands:
            if cmd.get("name") == name and cmd.get("param"):
                return cmd["param"][0]
        for python in self.python_commands:
            if python.name == name and python.info.params:
                return python_params(python.info)[0]
        return None

    def _safety_command_changed(self, *_) -> None:
        param = self._safety_param()
        self.safety_argument.setEnabled(param is not None)
        if param is None:
            self.safety_argument.clear()
        elif param.get("type") == "boolean":
            self.safety_argument.setText("off")

    def _load_safety(self) -> None:
        on_close = self.device.get("on_close") or {}
        self._fill_safety_commands(on_close.get("command", ""))
        args = on_close.get("args") or []
        self.safety_argument.setText(pc.format_argument(args[0]) if args else "")
        self._update_safety_text()

    def _update_safety_text(self) -> None:
        kind = self.kind.currentData()
        if pc.has_python(self.draft):
            self.safety_text.setText(
                "The Python driver may already make the device safe in its close() (see "
                "the Code page). A command chosen here runs before that.")
        elif kind in pc.SOURCE_KINDS:
            self.safety_text.setText(
                f"A {kind_label(kind).lower()} must make its output safe when a test ends. "
                "Choose the command that switches the output (or the load input) off.")
        else:
            self.safety_text.setText("Optional: a command that puts the device into a safe "
                                     "state when a test ends.")

    def _store_safety(self) -> None:
        name = self.safety_command.currentData()
        if not name:
            self.device.pop("on_close", None)
            return
        on_close: dict[str, Any] = {"command": name}
        if self._safety_param() is not None and self.safety_argument.text().strip():
            on_close["args"] = [pc.parse_argument(self.safety_argument.text())]
        self.device["on_close"] = on_close

    def _page_changed(self, index: int) -> None:
        if self.code_page is not None and index != self.tabs.indexOf(self.code_page) \
                and self._code_shown:
            self._code_left()
        try:
            self.store_command()
        except ValueError:
            pass  # shown when the user saves or picks another command
        if self.tabs.widget(index) is not None and index == 2:
            keep = self.safety_command.currentData() or ""
            self._fill_safety_commands(keep)
            self._update_safety_text()
        if index == 1:
            self.editor.set_protocol(self.protocol.currentData())
            if self.tryout is None:
                self._fill_resources()

    # --- the Python code ---------------------------------------------------------------
    def _code_page(self) -> QWidget:
        self.code_file = QComboBox()
        self.code_file.addItems(self.python_files())
        self.code_file.currentTextChanged.connect(self._code_file_changed)
        self.code = PythonEditor()
        self._code_shown = ""
        self.code_status = _hint("")
        top = QHBoxLayout()
        top.addWidget(QLabel("File"))
        top.addWidget(self.code_file, 1)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addLayout(top)
        layout.addWidget(self.code, 1)
        layout.addWidget(_hint(
            "The plugin's Python code, as it is saved. The Commands page changes the "
            "@command(...) lines; the rest is changed here. Changes are checked when you "
            "leave this page and when you save."))
        layout.addWidget(self.code_status)
        self._show_code_file(self.code_file.currentText())
        return page

    def _store_code(self) -> bool:
        """Take the code page's text into the files; True when it changed."""
        if self.code_page is None or not self._code_shown:
            return False
        data = self.code.toPlainText().encode("utf-8")
        old = self.files.get(self._code_shown, b"")
        if data == old.replace(b"\r\n", b"\n"):
            return False
        self.files[self._code_shown] = data
        return True

    def _show_code_file(self, rel: str, keep_view: bool = False) -> None:
        if self.code_page is None or not rel:
            return
        if rel != self._code_shown:
            self._store_code()
        bar = self.code.verticalScrollBar().value()
        self._code_shown = ""  # no store while the text is replaced
        self.code_file.blockSignals(True)
        self.code_file.setCurrentText(rel)
        self.code_file.blockSignals(False)
        self.code.setPlainText(cp.text_of(self.files, rel).replace("\r\n", "\n"))
        self._code_shown = rel
        if keep_view:
            self.code.verticalScrollBar().setValue(bar)

    def _code_file_changed(self, rel: str) -> None:
        self._show_code_file(rel)

    def show_selected_code(self) -> None:
        """Show the code of the Python command the editor shows."""
        python = self.editor.python
        if python is None or self.code_page is None:
            return
        try:
            self.store_command()  # the decorator as the form has it
        except ValueError as exc:
            QMessageBox.warning(self, "Plugin creator", str(exc))
            return
        self._show_code_file(python.file)
        self.tabs.setCurrentWidget(self.code_page)
        line = python.line
        text = cp.text_of(self.files, python.file)
        match = re.search(rf"^\s*def {re.escape(python.name)}\(", text, re.MULTILINE)
        if match:
            line = text.count("\n", 0, match.start()) + 1
        self.code.go_to_line(line)

    def _code_left(self) -> None:
        """Leaving the code page: read the Python commands from the changed code."""
        if not self._store_code():
            return
        names = (self.editor.python.name if self.editor.python else None)
        self._refresh_python()
        self.code_status.setText(f"The code does not load: {self.python_error}"
                                 if self.python_error else "")
        select = self._current
        if names is not None:
            for index, python in enumerate(self.python_commands):
                if python.name == names:
                    select = len(self.commands) + index
        self._current = -1
        self._fill_command_list(select=select)

    # --- checking and saving ---------------------------------------------------------
    def collect(self) -> dict:
        """The draft with everything in the window. Raises ValueError for a field that
        cannot be read."""
        self.store_command()
        if self._store_code():
            self._refresh_python()
        self._store_basics()
        self._store_safety()
        return self.draft

    def findings(self) -> pc.Findings:
        try:
            draft = self.collect()
        except ValueError as exc:
            return pc.Findings(errors=[str(exc)])
        return pc.check(draft, self.files)

    def show_check(self) -> None:
        found = self.findings()
        if not found.errors and not found.warnings:
            QMessageBox.information(self, "Check", "Nothing to complain about.")
            return
        QMessageBox.warning(self, "Check", self._findings_html(found))

    @staticmethod
    def _findings_html(found: pc.Findings) -> str:
        parts = []
        if found.errors:
            parts.append("<p><b>To fix before saving:</b></p><ul>" + "".join(
                f"<li>{html.escape(e)}</li>" for e in found.errors) + "</ul>")
        if found.warnings:
            parts.append("<p><b>Worth a look:</b></p><ul>" + "".join(
                f"<li>{html.escape(w)}</li>" for w in found.warnings) + "</ul>")
        return "".join(parts)

    def target_folder(self) -> Path:
        return self.folder or user_plugin_dir() / self.draft["plugin"]["id"]

    def save(self, confirm: bool = True) -> bool:
        found = self.findings()
        if found.errors:
            QMessageBox.warning(self, "Save plugin", self._findings_html(found))
            return False
        if found.warnings and confirm:
            answer = QMessageBox.question(
                self, "Save plugin", self._findings_html(found) + "<p>Save anyway?</p>")
            if answer != QMessageBox.StandardButton.Yes:
                return False
        plugin_id = self.draft["plugin"]["id"]
        if self.folder is None:
            installed = plugin_install.installed_folder(plugin_id)
            if installed is not None or self.target_folder().exists():
                QMessageBox.warning(
                    self, "Save plugin",
                    f"A plugin with the id '{plugin_id}' is already installed "
                    f"({installed or self.target_folder()}). Choose another id, or remove "
                    "that plugin first.")
                return False
            known = PluginRegistry.default().plugins.get(plugin_id)
            if known is not None and confirm:
                answer = QMessageBox.question(
                    self, "Save plugin",
                    f"'{plugin_id}' is the id of the plugin {known.name}. Your plugin "
                    "would be used instead of it. Save anyway?")
                if answer != QMessageBox.StandardButton.Yes:
                    return False
        try:
            pc.save(self.draft, self.target_folder(), self.files)
        except (PluginError, OSError) as exc:
            QMessageBox.warning(self, "Save plugin", f"Could not save the plugin: {exc}")
            return False
        self.saved_folder = self.target_folder()
        try:
            hl.append(self.saved_folder, self.pending_log)
            self.pending_log = []
        except OSError:
            pass  # the plugin is saved; the tries made before are lost
        self.folder = self.saved_folder
        self.accept()
        return True
