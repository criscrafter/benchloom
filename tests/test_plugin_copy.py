# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""Copying plugins for the plugin creator, and editing the decorators of Python
commands."""

import ast
import os
import time

import pytest

from benchloom import hardware_log as hl
from benchloom import plugin_copy as cp
from benchloom import plugin_creator as pc
from benchloom.config import user_plugin_dir
from benchloom.engine import open_device
from benchloom.plugin import BUILTIN_PLUGIN_DIR, PluginRegistry, read_manifest
from benchloom.project import DeviceConfig
from test_plugin_creator import _no_dialogs

MINI_TOML = """\
[plugin]
id = "mini"
name = "Mini"
version = "1.0.0"

[[device]]
id = "m1"
name = "Mini 1"
driver = "mini:Mini"
category = "psu"
transports = ["serial"]
"""

MINI_PY = '''\
from benchloom import Param, command
from benchloom.scpi import ScpiDevice

LIMIT = 12.5


class Mini(ScpiDevice):
    @command("Set the voltage", params={"volts": Param(unit="V", min=0, max=LIMIT)})
    def set_voltage(self, volts: float) -> None:
        self.send(f"VOLT {volts:.3f}")

    @command("Switch the output on or off")
    def set_output(self, on: bool) -> None:
        self.send("OUTP 1" if on else "OUTP 0")

    @command("The name")
    def get_name(self) -> str:
        return self.ask("NAME?")

    @command("A flag")
    def set_flag(self, on: bool) -> None:
        self.send(f"FLAG {on}")

    @command("The level", unit="V")
    def get_level(self) -> float:
        return self.ask_number("LEV?")

    @command("Twice the level", unit="V")
    def get_twice(self) -> float:
        return 2 * self.get_level()

    @command("The mode", params={"mode": Param(choices=("A", "B"))})
    def set_mode(self, mode: str) -> None:
        self.send(f"MODE {mode}")

    @command("Text with braces")
    def set_braces(self) -> None:
        self.send("DISP '{x}'")

    @command("Set the limit", params={"volts": Param(unit="V", min=0, max=LIMIT)})
    def set_limit(self, volts: float) -> None:
        self.send(f"LIM {volts:.3f}")
        self.send("LIM:STAT ON")


def helper(device):
    return device.set_mode("A")
'''


@pytest.fixture
def mini(tmp_path):
    folder = tmp_path / "plugins" / "mini"
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(MINI_TOML, encoding="utf-8")
    (folder / "mini.py").write_text(MINI_PY, encoding="utf-8")
    return read_manifest(folder)


def _probe(driver, settings=None):
    probe = cp._Probe()
    return probe, driver(probe, settings or {})


# --- copying -------------------------------------------------------------------------
def test_copy_turns_only_exact_commands_into_data(mini):
    copied = cp.copy_plugin(mini, "m1", "mini2", "Mini 2")
    assert copied.draft["plugin"]["id"] == "mini2"
    assert copied.converted == ["get_level", "set_braces", "set_output", "set_voltage"]
    # ask() strips nothing, a bool in an f-string is sent as True, set_mode is used by
    # other code, set_limit sends two lines: all stay Python
    assert sorted(copied.python) == ["get_name", "get_twice", "set_flag", "set_limit",
                                     "set_mode"]
    device = pc.device_of(copied.draft)
    assert device["protocol"] == "scpi"
    by_name = {c["name"]: c for c in device["command"]}
    assert by_name["set_voltage"]["write"] == "VOLT {volts:.3f}"
    assert by_name["set_voltage"]["param"][0]["max"] == 12.5  # the constant's value
    assert by_name["set_output"] == {
        "name": "set_output", "write": "OUTP {on}", "doc": "Switch the output on or off",
        "param": [{"name": "on", "type": "boolean", "true": "1", "false": "0"}]}
    assert by_name["set_braces"]["write"] == "DISP '{{x}}'"
    assert by_name["get_level"] == {"name": "get_level", "query": "LEV?", "returns": "number",
                                    "doc": "The level", "unit": "V"}
    code = copied.files["mini.py"].decode()
    assert "def set_voltage" not in code and "def set_limit" in code
    ast.parse(code)
    # the original is untouched
    assert (mini.path / "mini.py").read_text(encoding="utf-8") == MINI_PY


def test_copy_behaves_like_the_original(mini):
    copied = cp.copy_plugin(mini, "m1", "mini2", "Mini 2")
    old = mini.devices[0].load_driver()
    new = cp.load_spec(copied.draft, copied.files).load_driver()
    assert old.commands() == new.commands()
    for name, args in (("set_voltage", [5]), ("set_output", [True]), ("set_braces", []),
                       ("get_twice", [])):
        lines = []
        for driver in (old, new):
            probe, device = _probe(driver)
            result = device.call(name, *args)
            lines.append((probe.lines, result))
        assert lines[0] == lines[1], name
    probe, device = _probe(new)
    device.set_voltage(volts=2)  # Python code may name the values
    assert probe.lines[0] == "VOLT 2.000"


def test_copy_of_a_built_in_device_with_models():
    registry = PluginRegistry([(BUILTIN_PLUGIN_DIR, "built-in")])
    hp = registry.plugins["hp"]
    copied = cp.copy_plugin(hp, "6645a", "hp_mine", "My HP")
    device = pc.device_of(copied.draft)
    assert [m["id"] for m in device["model"]] == ["6655a", "6645a"]  # all its models
    assert "set_voltage" in copied.converted and "get_mode" in copied.python
    volts = next(c for c in device["command"] if c["name"] == "set_voltage")
    assert volts["param"][0]["max"] == "max_volts"  # still the model's rating
    for model in ("6655a", "6645a"):
        old = next(d for d in hp.devices if d.id == f"hp.{model}").load_driver()
        new = cp.load_spec(copied.draft, copied.files, model).load_driver()
        assert old.commands() == new.commands()
    # a driver that sends through its own helper keeps all of its Python
    assert cp.copy_plugin(hp, "6634a", "hp_mine", "My HP").converted == []
    found = pc.check(copied.draft, copied.files)
    assert found.errors == []
    assert not any("location" in w for w in found.warnings)  # choices limit it
    assert sorted(copied.files) == ["hp6655a.py"]  # not the other HP drivers
    # a device id that starts with its model number can be saved
    dmm = cp.copy_plugin(hp, "3478a", "hp_mine", "My HP")
    assert pc.check(dmm.draft, dmm.files).errors == []


def test_copy_takes_only_the_files_the_device_needs():
    files = {
        "drv.py": b"from .common import helper\nfrom . import tables\n",
        "common.py": b"X = 1\n",
        "tables.py": b"",
        "other.py": b"Y = 2\n",
        "sub/__init__.py": b"",
        "sub/sim.py": b"from ..common import X\n",
        "manual.txt": b"notes",
    }
    entry = {"driver": "drv:Drv", "simulator": "sub.sim:Sim"}
    assert sorted(cp.needed_files(files, entry)) == [
        "common.py", "drv.py", "manual.txt", "sub/__init__.py", "sub/sim.py", "tables.py"]
    # an import that cannot be followed keeps every file
    dynamic = {**files, "common.py": b"import importlib\n"}
    assert sorted(cp.needed_files(dynamic, entry)) == sorted(dynamic)


def test_saved_copy_works_and_reopens():
    registry = PluginRegistry([(BUILTIN_PLUGIN_DIR, "built-in")])
    copied = cp.copy_plugin(registry.plugins["hp"], "6655a", "hp_mine", "My HP")
    folder = user_plugin_dir() / "hp_mine"
    pc.save(copied.draft, folder, copied.files)
    assert sorted(p.name for p in folder.iterdir() if p.suffix == ".py") == sorted(
        rel for rel in copied.files if rel.endswith(".py"))
    psu = open_device(PluginRegistry([user_plugin_dir()]),
                      DeviceConfig("psu", "hp_mine.6655a", "sim://"))
    psu.call("set_voltage", 5)
    assert psu.call("get_voltage_setting") == 5
    with pytest.raises(Exception, match="maximum"):
        psu.call("set_voltage", 500)
    draft, files = pc.open_plugin(folder)
    assert files == copied.files
    assert pc.not_editable(draft) and not pc.not_editable(draft, files)
    # saving again writes only what changed
    before = (folder / "hp6655a.py").stat().st_mtime_ns
    time.sleep(0.01)
    pc.save(draft, folder, files)
    assert (folder / "hp6655a.py").stat().st_mtime_ns == before


# --- decorators ------------------------------------------------------------------------
def _python(copied, name):
    spec = cp.load_spec(copied.draft, copied.files)
    return next(c for c in cp.python_commands(spec, copied.files) if c.name == name)


def _changed_lines(before: bytes, after: bytes) -> list[tuple[str, str]]:
    import difflib
    a, b = before.decode().splitlines(), after.decode().splitlines()
    return [line for line in difflib.unified_diff(a, b, lineterm="", n=0)
            if line[:1] in "+-" and not line.startswith(("+++", "---"))]


def test_decorator_edit_changes_only_the_decorator(mini):
    copied = cp.copy_plugin(mini, "m1", "mini2", "Mini 2")
    limit = _python(copied, "set_limit")
    assert limit.meta["params"]["volts"]["max"] == 12.5 and limit.file == "mini.py"
    fields = {"doc": "Set the limit", "unit": "",
              "params": {"volts": {"unit": "mV", "min": 0, "max": 12.5, "choices": None,
                                   "doc": ""}}}
    files = cp.set_decorator(copied.files, limit, fields)
    assert _changed_lines(copied.files["mini.py"], files["mini.py"]) == [
        '-    @command("Set the limit", params={"volts": Param(unit="V", min=0, max=LIMIT)})',
        '+    @command("Set the limit", params={"volts": Param(unit="mV", min=0, max=LIMIT)})']
    # nothing changed: the same files come back
    assert cp.set_decorator(copied.files, limit, limit.meta) is copied.files

    mode = _python(copied, "set_mode")
    fields = {"doc": "The mode of the instrument, which takes a long description that does "
                     "not fit on one line with the rest of it",
              "unit": "", "params": {"mode": {"choices": ["A", "B", "C"]}}}
    files = cp.set_decorator(copied.files, mode, fields)
    changed = _changed_lines(copied.files["mini.py"], files["mini.py"])
    assert changed[0] == '-    @command("The mode", params={"mode": Param(choices=("A", "B"))})'
    assert all(len(line) <= cp.MAX_LINE + 1 for line in changed)
    new = cp.load_spec(copied.draft, files).load_driver().commands()["set_mode"]
    assert new.doc == fields["doc"] and new.params[0].choices == ("A", "B", "C")


def test_python_commands_say_when_the_decorator_is_not_plain(tmp_path):
    folder = tmp_path / "odd"
    folder.mkdir()
    (folder / "plugin.toml").write_text(MINI_TOML.replace('"mini"', '"odd"', 1), "utf-8")
    (folder / "mini.py").write_text(MINI_PY.replace(
        'params={"mode": Param(choices=("A", "B"))}', "params=MODES").replace(
        "LIMIT = 12.5", 'LIMIT = 12.5\nMODES = {"mode": Param(choices=("A", "B"))}'),
        encoding="utf-8")
    copied = cp.copy_plugin(read_manifest(folder), "m1", "odd2", "Odd")
    mode = _python(copied, "set_mode")
    assert "not written out plainly" in mode.editable
    assert _python(copied, "set_limit").editable == ""


# --- the window ------------------------------------------------------------------------
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _settle(app, dialog, timeout=10):
    deadline = time.monotonic() + timeout
    while (dialog.worker.busy or dialog._job_done is not None) \
            and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()


def _row(dialog, text):
    for row in range(dialog.command_list.count()):
        if dialog.command_list.item(row).text().split()[0] == text:
            return row
    raise AssertionError(text)


def test_window_edits_a_copy_with_python(app, monkeypatch):
    from benchloom.gui.plugin_creator import PluginCreatorDialog
    _no_dialogs(monkeypatch)
    registry = PluginRegistry([(BUILTIN_PLUGIN_DIR, "built-in")])
    copied = cp.copy_plugin(registry.plugins["hp"], "6655a", "hp_mine", "My HP")
    dialog = PluginCreatorDialog(copied.draft, files=copied.files)
    assert dialog.tabs.count() == 4 and dialog.models_note.isVisibleTo(dialog)
    assert not dialog.device_name.isEnabled()  # the models have their names
    labels = [dialog.command_list.item(r).text() for r in range(dialog.command_list.count())]
    assert "set_voltage" in labels and "get_mode   (Python)" in labels

    # a converted command keeps its model rating as its maximum
    dialog.command_list.setCurrentRow(_row(dialog, "set_voltage"))
    assert dialog.editor.values.item(0, 4).text() == "max_volts"
    # a Python command: its decorator is edited in the form
    dialog.command_list.setCurrentRow(_row(dialog, "get_mode"))
    assert dialog.editor.python.name == "get_mode" and dialog.editor.name.isReadOnly()
    dialog.editor.doc.setText("The regulation mode")
    dialog.command_list.setCurrentRow(_row(dialog, "set_voltage"))
    assert b'@command("The regulation mode")' in dialog.files["hp6655a.py"]
    assert '@command("The regulation mode")' in dialog.code.toPlainText()

    # the code page: a change there is read when leaving it
    dialog.tabs.setCurrentWidget(dialog.code_page)
    dialog.code.setPlainText(dialog.code.toPlainText().replace(
        "Measure the output power (voltage × current)", "Power"))
    dialog.tabs.setCurrentIndex(1)
    power = next(c for c in dialog.python_commands if c.name == "measure_power")
    assert power.meta["doc"] == "Power"

    # trying: the driver's connect() runs, then data and Python commands
    dialog.resource.setCurrentText("sim://")
    assert dialog.try_model.isVisibleTo(dialog)
    dialog.toggle_connection()
    _settle(app, dialog)
    assert dialog.tryout is not None, dialog.try_output.toPlainText()
    assert "▶ connect()" in dialog.try_output.toPlainText()
    dialog.command_list.setCurrentRow(_row(dialog, "set_voltage"))
    dialog.try_values.setText("12")
    dialog.run_selected()
    _settle(app, dialog)
    dialog.command_list.setCurrentRow(_row(dialog, "get_mode"))
    dialog.run_selected()
    _settle(app, dialog)
    output = dialog.try_output.toPlainText()
    assert "→ VOLT 12.0000\\n" in output and "▶ get_mode()" in output
    assert output.count("✓ worked") >= 3, output

    assert dialog.save(confirm=False)
    folder = user_plugin_dir() / "hp_mine"
    assert dialog.saved_folder == folder
    code = (folder / "hp6655a.py").read_text(encoding="utf-8")
    assert '@command("The regulation mode")' in code and '@command("Power"' in code
    log = [e["command"] for e in hl.read(folder)]
    assert log[:2] == ["*IDN?", "connect"] and "get_mode" in log
    driver = PluginRegistry([user_plugin_dir()]).plugins["hp_mine"].devices[0].load_driver()
    assert driver.commands()["get_mode"].doc == "The regulation mode"


def test_plugin_manager_copies_a_built_in_plugin(app, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from benchloom.gui import plugin_creator as gui_creator
    from benchloom.gui import plugins as gui_plugins
    _no_dialogs(monkeypatch)
    manager = gui_plugins.PluginManagerDialog()
    manager.tree.setCurrentItem(manager.item_for("kunkin"))
    assert manager.copy_button.isEnabled() and not manager.edit_button.isEnabled()

    def fake_copy_exec(dialog):
        assert dialog.plugin_id.text() == "kunkin_mine"
        dialog.plugin_id.setText("kunkin")
        assert "already a plugin" in dialog.problem()
        dialog.plugin_id.setText("myload")
        return QDialog.DialogCode.Accepted

    def fake_exec(dialog):
        assert dialog.code_page is not None
        return dialog.save(confirm=False)

    monkeypatch.setattr(gui_plugins.CopyPluginDialog, "exec", fake_copy_exec)
    monkeypatch.setattr(gui_creator.PluginCreatorDialog, "exec", fake_exec)
    manager.copy_selected()
    assert manager.changed
    assert manager.selected().id == "myload"
    assert manager.edit_button.isEnabled()  # a copy can be edited again
