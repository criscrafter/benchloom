# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""The plugin creator: drafts, checks, saving, and its window."""

import os
import tomllib

import pytest

from benchloom import plugin_creator as pc
from benchloom.config import user_plugin_dir
from benchloom.engine import open_device
from benchloom.plugin import BUILTIN_PLUGIN_DIR, PluginError, PluginRegistry
from benchloom.project import DeviceConfig


def _psu_draft(plugin_id="acme"):
    draft = pc.new_draft()
    draft["plugin"].update(id=plugin_id, name="ACME")
    device = pc.device_of(draft)
    device.update(id="ps3005", name="ACME PS-3005", category="psu",
                  on_close={"command": "set_output", "args": [False]})
    messages = {"set_voltage": "VOLT {volts:.3f}", "set_output": "OUTP {on}",
                "measure_voltage": "MEAS:VOLT?"}
    for ready in pc.ready_commands("psu"):
        if ready.name in messages:
            cmd = pc.command_from_ready(ready)
            cmd["write" if "write" in cmd else "query"] = messages[ready.name]
            device["command"].append(cmd)
    device["command"][0]["param"][0].update(min=0, max=30)
    return draft


# --- drafts ---------------------------------------------------------------------------
def test_toml_round_trip_keeps_everything():
    draft = _psu_draft()
    device = pc.device_of(draft)
    device["description"] = 'Says "hi"\nand Ω'
    device["command"][0]["values"] = {"two words": "X", "b": 2}
    device["discovery"] = {"idn": "ACME", "serial": {"baud": 9600, "query": "*IDN?",
                                                     "reply": "ACME"}}
    device["setting"] = [{"name": "address", "type": "int", "default": 1, "min": 1}]
    device["future_key"] = 1.5
    text = pc.dumps(draft)
    assert tomllib.loads(text) == draft
    assert text.startswith("[plugin]\nid = \"acme\"")


def test_ready_commands_are_valid_with_their_examples():
    """Every ready-made command, with its example as the message, makes a plugin the
    loader accepts."""
    for kind, commands in pc.READY_COMMANDS.items():
        draft = pc.new_draft()
        draft["plugin"].update(id="t", name="T")
        device = pc.device_of(draft)
        device.update(id="d", name="D", category=kind)
        for ready in commands:
            cmd = pc.command_from_ready(ready)
            cmd["write" if "write" in cmd else "query"] = ready.example
            device["command"].append(cmd)
        names = {c.name for c in commands}
        off = "set_output" if "set_output" in names else "set_input"
        if kind in pc.SOURCE_KINDS:
            device["on_close"] = {"command": off, "args": [False]}
        found = pc.check(draft)
        assert found.errors == [], (kind, found.errors)


def test_ready_commands_leave_the_message_and_limits_to_the_manual():
    cmd = pc.command_from_ready(pc.ready_commands("psu")[0])
    assert cmd == {"name": "set_voltage", "doc": "Set the output voltage", "write": "",
                   "param": [{"name": "volts", "type": "number", "unit": "V"}]}


def test_check_finds_missing_parts():
    draft = pc.new_draft()
    found = pc.check(draft)
    assert "Plugin name is missing" in found.errors
    assert "The device has no commands yet" in found.errors
    draft = _psu_draft()
    pc.device_of(draft)["command"][1]["write"] = ""
    del pc.device_of(draft)["on_close"]
    found = pc.check(draft)
    assert "Command set_output: the message is missing (see the manual)" in found.errors
    assert any(e.startswith("Safety:") for e in found.errors)


def test_check_reports_loader_errors_without_the_temporary_folder():
    draft = _psu_draft()
    pc.device_of(draft)["command"][0]["write"] = "VOLT {amps}"
    (error,) = pc.check(draft).errors
    assert error.startswith("device 'ps3005': command 'set_voltage': {amps}")
    assert "Temp" not in error and "tmp" not in error


def test_check_warns_about_values_without_limits():
    draft = _psu_draft()
    assert pc.check(draft) == pc.Findings()
    del pc.device_of(draft)["command"][0]["param"][0]["max"]
    found = pc.check(draft)
    assert found.errors == []
    assert found.warnings == ["Command set_voltage: value volts has no minimum and "
                              "maximum, so any number is sent"]


def test_saved_plugin_works_and_keeps_other_files(tmp_path):
    folder = tmp_path / "acme"
    folder.mkdir()
    (folder / "hardware-log.jsonl").write_text("{}\n")
    pc.save(_psu_draft(), folder)
    assert (folder / "hardware-log.jsonl").read_text() == "{}\n"
    registry = PluginRegistry([tmp_path])
    psu = open_device(registry, DeviceConfig("psu", "acme.ps3005", "sim://"))
    psu.call("set_voltage", 5)
    assert psu.call("measure_voltage") == 0  # the simulator only answers what was set
    with pytest.raises(Exception, match="maximum"):
        psu.call("set_voltage", 40)
    assert pc.load_draft(folder) == pc._clean(_psu_draft())


def test_save_refuses_a_draft_with_errors(tmp_path):
    draft = _psu_draft()
    draft["plugin"]["name"] = ""
    with pytest.raises(PluginError, match="Plugin name is missing"):
        pc.save(draft, tmp_path / "acme")
    assert not (tmp_path / "acme").exists()


def test_only_data_plugins_with_one_device_are_editable():
    with pytest.raises(PluginError, match="one device"):
        pc.load_draft(BUILTIN_PLUGIN_DIR / "hp")
    with pytest.raises(PluginError, match="Python code"):
        pc.load_draft(BUILTIN_PLUGIN_DIR / "kunkin")


def test_field_parsing():
    assert pc.parse_number("0x0122") == 0x0122
    assert pc.parse_number("30") == 30 and isinstance(pc.parse_number("30"), int)
    assert pc.parse_number("0,5") == 0.5
    assert pc.parse_number(" ") is None
    with pytest.raises(ValueError):
        pc.parse_number("ten")
    assert pc.parse_choices("a, b") == (["a", "b"], None)
    assert pc.parse_choices("front=FRON, rear=REAR") == (None, {"front": "FRON",
                                                                "rear": "REAR"})
    assert pc.parse_choices("CV=0, CC=0x01") == (None, {"CV": 0, "CC": 1})
    with pytest.raises(ValueError):
        pc.parse_choices("a=1, b")
    assert pc.format_choices(None, {"CV": 0, "CC": 1}) == "CV=0, CC=1"
    assert pc.parse_argument("off") is False and pc.parse_argument("On") is True
    assert pc.format_argument(False) == "off" and pc.format_argument(2.0) == "2"
    assert pc.slug("ACME PS-3005") == "acme_ps_3005"


# --- the window -----------------------------------------------------------------------
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _no_dialogs(monkeypatch):
    """Message boxes would wait for a click: answer Yes and record the texts."""
    from PySide6.QtWidgets import QMessageBox
    shown = []
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda parent, title, text: shown.append(text))
    monkeypatch.setattr(QMessageBox, "question",
                        lambda parent, title, text: (shown.append(text),
                                                     QMessageBox.StandardButton.Yes)[1])
    monkeypatch.setattr(QMessageBox, "information",
                        lambda parent, title, text: shown.append(text))
    return shown


def test_creator_window_makes_a_working_plugin(app, monkeypatch):
    from benchloom.gui.plugin_creator import V_MAX, V_MIN, PluginCreatorDialog
    shown = _no_dialogs(monkeypatch)
    dialog = PluginCreatorDialog()
    dialog.plugin_name.setText("ACME")
    dialog._plugin_name_edited("ACME")
    assert dialog.plugin_id.text() == "acme"
    dialog.device_name.setText("ACME PS-3005")
    dialog._device_name_edited("ACME PS-3005")
    assert dialog.device_id.text() == "acme_ps_3005"
    dialog.kind.setCurrentIndex(dialog.kind.findData("psu"))
    dialog.transport_boxes["serial"].setChecked(True)

    ready = {r.name: r for r in pc.ready_commands("psu")}
    dialog.add_ready_command(ready["set_voltage"])
    editor = dialog.editor
    assert "VOLT {volts:.3f}" in editor.message.placeholderText()
    assert editor.message.text() == ""  # the message comes from the manual
    editor.message.setText("VOLT {volts:.2f}")
    editor.values.item(0, V_MIN).setText("0")
    editor.values.item(0, V_MAX).setText("30")
    dialog.add_ready_command(ready["set_output"])
    editor.message.setText("OUTP {on}")
    dialog.add_own_command()
    editor.name.setText("get_voltage")
    editor.kind.setCurrentIndex(editor.kind.findData("query"))
    editor.message.setText("VOLT?")
    editor.returns.setCurrentIndex(editor.returns.findData("number"))
    editor.unit.setText("V")

    assert not dialog.save()  # no safety command yet
    assert "Safety" in shown[-1]
    dialog.tabs.setCurrentIndex(2)
    dialog.safety_command.setCurrentIndex(dialog.safety_command.findData("set_output"))
    assert dialog.safety_argument.text() == "off"
    assert dialog.save()
    folder = dialog.saved_folder
    assert folder == user_plugin_dir() / "acme"

    registry = PluginRegistry.default()
    psu = open_device(registry, DeviceConfig("psu", "acme.acme_ps_3005", "sim://"))
    psu.call("set_voltage", 12)
    assert psu.call("get_voltage") == pytest.approx(12)
    info = psu.commands()["set_voltage"]
    assert (info.params[0].min, info.params[0].max) == (0, 30)
    data = tomllib.loads((folder / "plugin.toml").read_text(encoding="utf-8"))
    assert data["device"][0]["transports"] == ["serial", "sim"]
    assert data["device"][0]["on_close"] == {"command": "set_output", "args": [False]}


def test_creator_window_edits_a_saved_plugin(app, monkeypatch):
    from benchloom.gui.plugin_creator import PluginCreatorDialog
    _no_dialogs(monkeypatch)
    folder = user_plugin_dir() / "acme"
    pc.save(_psu_draft(), folder)
    dialog = PluginCreatorDialog(pc.load_draft(folder), folder)
    assert dialog.plugin_id.isReadOnly()
    assert dialog.command_list.count() == 3
    dialog.command_list.setCurrentRow(0)
    dialog.editor.message.setText("SOUR:VOLT {volts:.3f}")
    dialog.command_list.setCurrentRow(1)  # the edit is kept when another is picked
    assert dialog.save()
    data = pc.load_draft(folder)
    assert pc.device_of(data)["command"][0]["write"] == "SOUR:VOLT {volts:.3f}"
    assert pc.device_of(data)["on_close"] == {"command": "set_output", "args": [False]}


def test_creator_window_refuses_an_installed_id(app, monkeypatch):
    from benchloom.gui.plugin_creator import PluginCreatorDialog
    shown = _no_dialogs(monkeypatch)
    pc.save(_psu_draft(), user_plugin_dir() / "acme")
    dialog = PluginCreatorDialog(_psu_draft())
    assert not dialog.save()
    assert "already installed" in shown[-1]


def test_bad_field_is_reported_not_lost(app, monkeypatch):
    from benchloom.gui.plugin_creator import V_MAX, PluginCreatorDialog
    shown = _no_dialogs(monkeypatch)
    dialog = PluginCreatorDialog(_psu_draft("other"))
    dialog.command_list.setCurrentRow(0)
    dialog.editor.values.item(0, V_MAX).setText("thirty")
    dialog.command_list.setCurrentRow(1)
    assert dialog.command_list.currentRow() == 0  # stays on the command to fix
    assert "'thirty' is not a number" in shown[-1]


def test_plugin_manager_offers_edit_only_for_creator_plugins(app, monkeypatch):
    from benchloom.gui.plugins import PluginManagerDialog
    _no_dialogs(monkeypatch)
    pc.save(_psu_draft(), user_plugin_dir() / "acme")
    manager = PluginManagerDialog()
    manager.tree.setCurrentItem(manager.item_for("acme"))
    assert manager.edit_button.isEnabled()
    manager.tree.setCurrentItem(manager.item_for("hp"))
    assert not manager.edit_button.isEnabled()

    from benchloom.gui import plugin_creator as gui_creator

    def fake_exec(dialog):
        dialog.editor.setEnabled(True)
        dialog.plugin_name.setText("ACME 2")
        return dialog.save(confirm=False)

    monkeypatch.setattr(gui_creator.PluginCreatorDialog, "exec", fake_exec)
    manager.tree.setCurrentItem(manager.item_for("acme"))
    manager.edit_selected()
    assert manager.changed
    assert manager.selected().name == "ACME 2"
