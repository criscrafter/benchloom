# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""Trying commands from the plugin creator, and the hardware log."""

import json
import os
import time

import pytest

from benchloom import hardware_log as hl
from benchloom import plugin_creator as pc
from benchloom.config import user_plugin_dir
from benchloom.transports import SimTransport
from test_plugin_creator import _no_dialogs, _psu_draft


def test_show_bytes():
    assert hl.show_bytes(b"*IDN?\n") == "*IDN?\\n"
    assert hl.show_bytes(b"\x01\x03\xff") == "hex 01 03 FF"
    assert hl.show_bytes(b"") == "(nothing)"


class _Echo(SimTransport):
    def handle(self, command):
        return command.upper()


def test_recorder_notes_each_transfer_once():
    transport = _Echo()
    recorder = hl.Recorder(transport)
    assert transport.query("abc") == "ABC"  # write -> write_raw, read -> read_until -> read_raw
    assert recorder.take() == [("sent", b"abc\n"), ("received", b"ABC\n")]
    assert recorder.take() == []
    recorder.detach()
    transport.query("x")
    assert recorder.take() == []


def test_try_out_on_the_simulator():
    draft = _psu_draft()
    pc.device_of(draft)["command"].append({"name": "unfinished", "write": ""})
    tryout = hl.TryOut("sim://", draft)  # an unfinished command does not stop it
    idn = tryout.identify(draft)
    assert idn.ok and tryout.idn == "Benchloom,ACME PS-3005,SIM,0"
    set_v = tryout.run(draft, "set_voltage", [5])
    assert set_v.ok and set_v.sent == ["VOLT 5.000\\n", "SYST:ERR?\\n"]
    assert set_v.received == ['0,"No error"\\n']
    too_high = tryout.run(draft, "set_voltage", [50])
    assert not too_high.ok and "above the maximum of 30 V" in too_high.error
    assert too_high.sent == []  # refused before anything was sent
    unfinished = tryout.run(draft, "unfinished", [])
    assert not unfinished.ok and "give either write" in unfinished.error
    off = tryout.run_on_close(draft)
    assert off.command == "set_output" and off.args == [False] and off.ok
    assert off.sent[0] == "OUTP OFF\\n"
    entry = off.entry()
    assert entry["resource"] == "sim://" and entry["idn"] == tryout.idn
    json.dumps(entry)
    tryout.close()


def test_a_missing_reply_is_reported():
    draft = _psu_draft()
    tryout = hl.TryOut("sim://", draft)
    tryout.transport.handle = lambda line: None  # an instrument that says nothing
    attempt = tryout.run(draft, "measure_voltage", [])
    assert not attempt.ok and attempt.sent == ["MEAS:VOLT?\\n"]
    assert "no reply in time" in attempt.error


def test_log_file(tmp_path):
    hl.append(tmp_path, [{"command": "a", "ok": True}])
    hl.append(tmp_path, [{"command": "b", "ok": False}])
    with (tmp_path / hl.LOG_NAME).open("a", encoding="utf-8") as log:
        log.write("not json\n")
    assert hl.read(tmp_path) == [{"command": "a", "ok": True}, {"command": "b", "ok": False}]
    assert hl.read(tmp_path / "missing") == []


def test_suggest_tested_counts_only_real_instruments():
    commands = ["set_voltage", "set_output", "measure_voltage"]
    sim = {"resource": "sim://", "command": "set_voltage", "ok": True}
    assert hl.suggest_tested([sim], commands) == "no: not tried on an instrument yet"
    real = [{"resource": "serial://COM3", "idn": "ACME,PS-3005,123,1.2", "command": c,
             "ok": ok} for c, ok in (("set_voltage", True), ("set_output", False),
                                     ("measure_voltage", True))]
    assert hl.suggest_tested([sim] + real, commands) == (
        "partly: set_voltage, measure_voltage worked on ACME,PS-3005,123,1.2; "
        "not tried yet: set_output")
    real[1]["ok"] = True
    assert hl.suggest_tested(real, commands) == (
        "yes: every command worked on ACME,PS-3005,123,1.2")


# --- the window -----------------------------------------------------------------------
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
    assert not dialog.worker.busy


def _connect(app, dialog):
    dialog.tabs.setCurrentIndex(1)
    dialog.resource.setCurrentText("sim://")
    dialog.toggle_connection()
    _settle(app, dialog)
    assert dialog.tryout is not None, dialog.try_output.toPlainText()


def test_window_tries_commands_and_logs_them(app, monkeypatch):
    from benchloom.gui.plugin_creator import PluginCreatorDialog
    _no_dialogs(monkeypatch)
    dialog = PluginCreatorDialog(_psu_draft())
    _connect(app, dialog)
    assert "Connected: Benchloom,ACME PS-3005,SIM,0" == dialog.connection_status.text()
    dialog.command_list.setCurrentRow(0)
    assert dialog.run_button.text() == "Run set_voltage"
    assert dialog.try_values.placeholderText() == "volts (V, 0 to 30)"
    dialog.try_values.setText("12.5")
    dialog.run_selected()
    _settle(app, dialog)
    output = dialog.try_output.toPlainText()
    assert "▶ set_voltage(12.5)" in output and "→ VOLT 12.500\\n" in output
    assert "✓ worked" in output
    # an edit of the message counts at once, without saving
    dialog.editor.message.setText("VOLT {volts:.1f}")
    dialog.run_selected()
    _settle(app, dialog)
    assert "→ VOLT 12.5\\n" in dialog.try_output.toPlainText()
    assert [e["command"] for e in dialog.pending_log] == ["*IDN?", "set_voltage",
                                                          "set_voltage"]
    assert dialog.save(confirm=False)  # closing makes the device safe first
    log = hl.read(user_plugin_dir() / "acme")
    assert [e["command"] for e in log] == ["*IDN?", "set_voltage", "set_voltage",
                                           "set_output"]
    assert log[-1]["args"] == [False] and log[-1]["sent"][0] == "OUTP OFF\\n"


def test_window_disconnect_runs_the_safety_command(app, monkeypatch):
    from benchloom.gui.plugin_creator import PluginCreatorDialog
    _no_dialogs(monkeypatch)
    folder = user_plugin_dir() / "acme"
    pc.save(_psu_draft(), folder)
    dialog = PluginCreatorDialog(pc.load_draft(folder), folder)
    _connect(app, dialog)
    dialog.toggle_connection()
    _settle(app, dialog)
    assert dialog.tryout is None
    output = dialog.try_output.toPlainText()
    assert "Safety command before disconnecting:" in output and "OUTP OFF" in output
    # a saved plugin's log is written at once
    assert [e["command"] for e in hl.read(folder)] == ["*IDN?", "set_output"]
    assert dialog.pending_log == []
    dialog.reject()


def test_window_refuses_bad_values(app, monkeypatch):
    from benchloom.gui.plugin_creator import PluginCreatorDialog
    shown = _no_dialogs(monkeypatch)
    dialog = PluginCreatorDialog(_psu_draft())
    _connect(app, dialog)
    dialog.command_list.setCurrentRow(1)  # set_output
    dialog.try_values.setText("maybe")
    dialog.run_selected()
    assert "write on or off" in shown[-1]
    dialog.try_values.setText("on, 2")
    dialog.run_selected()
    assert "takes 1 value(s), got 2" in shown[-1]
    dialog.command_list.setCurrentRow(0)
    dialog.try_values.setText("40")
    dialog.run_selected()
    _settle(app, dialog)
    assert "✗ set_voltage(): argument 'volts' is 40 V, above the maximum" in \
        dialog.try_output.toPlainText()
    dialog.reject()
    assert "OUTP OFF" in dialog.try_output.toPlainText()  # closing made it safe


def test_window_suggests_tested_from_the_log(app, monkeypatch):
    from benchloom.gui.plugin_creator import PluginCreatorDialog
    _no_dialogs(monkeypatch)
    dialog = PluginCreatorDialog(_psu_draft())
    dialog.pending_log = [{"resource": "prologix://COM17/5", "command": "set_voltage",
                           "ok": True, "idn": ""}]
    dialog.suggest_tested()
    assert dialog.tested.text() == ("partly: set_voltage worked; not tried yet: set_output, "
                                    "measure_voltage")
    dialog.tested.setText("maybe")
    assert "start with yes, partly or no" in dialog.findings().errors[0]
    dialog.reject()


def test_connecting_to_nothing_is_reported(app, monkeypatch):
    from benchloom.gui.plugin_creator import PluginCreatorDialog
    _no_dialogs(monkeypatch)
    dialog = PluginCreatorDialog(_psu_draft())
    dialog.tabs.setCurrentIndex(1)
    dialog.resource.setCurrentText("bogus://x")
    dialog.toggle_connection()
    _settle(app, dialog)
    assert dialog.tryout is None
    assert "could not connect: unknown connection type 'bogus://'" in \
        dialog.try_output.toPlainText()
    dialog.reject()
