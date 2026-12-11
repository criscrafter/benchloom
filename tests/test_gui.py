# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("pyqtgraph")

from PySide6.QtCore import QSettings, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from benchloom.gui.devices import DeviceDialog  # noqa: E402
from benchloom.gui.main_window import MainWindow  # noqa: E402
from benchloom.plugin import PluginRegistry  # noqa: E402
from benchloom.project import DeviceConfig, Project, create_project  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def make_window(tmp_path):
    # a settings file of its own keeps tests out of the user's recent-projects list
    return MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))


def wait_for_run(app, window, timeout=30):
    done = []
    window.runner.finished.connect(lambda *args: done.append(args))
    deadline = time.monotonic() + timeout
    while not done and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert done, "run did not finish"
    app.processEvents()
    return done[0]


def test_open_run_and_plot(app, tmp_path):
    project = create_project(tmp_path / "proj")
    window = make_window(tmp_path)
    assert window.open_project(project.path)
    assert "psu:set_voltage" in window.editor.toPlainText()
    assert window.devices.tree.topLevelItem(0).childCount() > 5

    window.run()
    status, error, path = wait_for_run(app, window)
    assert status == "ok", error
    assert "Sweep finished" in window.console.toPlainText()
    assert len(window.plot.rows) == 10 and window.table.model.rowCount() == 10
    assert window.run_action.isEnabled() and not window.stop_action.isEnabled()
    window.close()


def test_error_marks_the_line(app, tmp_path):
    project = create_project(tmp_path / "proj")
    window = make_window(tmp_path)
    window.open_project(project.path)
    window.editor.setPlainText("print('hi')\npsu:set_voltage(99)\n")
    window.run()
    status, error, _ = wait_for_run(app, window)
    assert status == "error"
    assert window.editor._error_line == 2
    assert "above the maximum" in window.console.toPlainText()
    window.close()


def test_stop_ends_an_endless_script(app, tmp_path):
    project = create_project(tmp_path / "proj")
    window = make_window(tmp_path)
    window.open_project(project.path)
    window.editor.setPlainText("while true do sleep(0.05) end\n")
    window.run()
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    window.stop()
    status, _, _ = wait_for_run(app, window)
    assert status == "stopped"
    window.close()


def test_device_dialog_round_trips_resources(app):
    registry = PluginRegistry.default()
    for resource in ("serial://COM7?baud=115200", "tcp://10.0.0.5:5025",
                     "prologix://COM4/12", "visa://GPIB0::5::INSTR",
                     "serial://COM3?baud=9600&term=\\r\\n"):
        dialog = DeviceDialog(registry, set(), DeviceConfig("dmm", "generic.scpi", resource))
        assert dialog.config().resource == resource
    dialog = DeviceDialog(registry, {"psu"})
    assert dialog.config().resource == "sim://"
    for resource in ("usbtmc://03EB:2065/GPIB_22_ABC", "usbtmc://03EB:2065"):
        dialog = DeviceDialog(registry, set(), DeviceConfig("dmm", "hp.3478a", resource))
        assert dialog.connection_box.currentData() == "usbtmc"
        assert dialog.config().resource == resource
    dialog = DeviceDialog(registry, set(), DeviceConfig("dmm", "hp.3478a", "usbgpib://GPIB_23_X"))
    assert dialog.config().resource == "usbtmc://03EB:2065/GPIB_23_X"
    # the scope's USB ID is filled in from its plugin
    dialog = DeviceDialog(registry, set())
    dialog.set_device_type("hantek.dso5000p")
    dialog.connection_box.setCurrentIndex(dialog.connection_box.findData("usb"))
    assert dialog.config().resource == "usb://049F:505A"


def test_project_save_round_trip(tmp_path):
    project = create_project(tmp_path / "proj")
    project.devices["ard"] = DeviceConfig("ard", "generic.serial", "serial://COM3?baud=9600",
                                          {"startup_delay": 0.5})
    project.save()
    loaded = Project.load(project.path)
    assert list(loaded.devices) == ["psu", "ard"]
    assert loaded.devices["ard"].settings == {"startup_delay": 0.5}
    assert loaded.devices["ard"].resource == "serial://COM3?baud=9600"


def test_device_dialog_shows_the_settings_a_plugin_declares(app):
    registry = PluginRegistry.default()
    config = DeviceConfig("eload", "kunkin.kp184", "serial://COM5?baud=9600",
                          {"address": 3, "timeout": 1.0})
    dialog = DeviceDialog(registry, set(), config)
    assert set(dialog._setting_fields) == {"address", "crc_high_byte_first", "leave_output_on"}
    address = dialog._setting_fields["address"][1]
    assert address.value() == 3 and address.maximum() == 247
    dialog._setting_fields["leave_output_on"][1].setChecked(True)
    # undeclared settings (timeout) are kept; defaults are left out of the file
    assert dialog.config().settings == {"address": 3, "timeout": 1.0, "leave_output_on": True}
    address.setValue(1)
    dialog._setting_fields["leave_output_on"][1].setChecked(False)
    assert dialog.config().settings == {"timeout": 1.0}

    dialog.set_device_type("generic.scpi")
    assert not dialog._setting_fields and dialog.settings_box.isHidden()


# --- plugin manager and settings ------------------------------------------------------
def test_plugin_manager_switches_off_installs_and_removes(app, tmp_path, monkeypatch):
    from benchloom.config import AppConfig, user_plugin_dir
    from benchloom.gui import plugins as plugins_module
    from benchloom.gui.plugins import PluginManagerDialog

    project = create_project(tmp_path / "proj")
    window = make_window(tmp_path)
    window.open_project(project.path)
    dialog = PluginManagerDialog(project.path, window)
    assert dialog.tree.topLevelItemCount() == len(dialog.registry.found) >= 6
    item = dialog.item_for("hp")
    item.setCheckState(0, Qt.CheckState.Unchecked)
    assert "hp" in AppConfig.load().disabled_plugins and dialog.changed
    assert dialog.item_for("hp").checkState(0) == Qt.CheckState.Unchecked
    dialog.tree.setCurrentItem(dialog.item_for("hp"))
    assert not dialog.remove_button.isEnabled()  # built-in plugins are not removed
    details = dialog.details
    assert details.status_field.text() == "Switched off"
    assert details.id_field.text() == "hp" and details.source_field.text() == "Built-in"
    assert details.device_list.count() == 21 and details.device_box.title() == "Devices (21)"
    details.device_list.setCurrentRow(6)  # the 53131A: its settings are listed one per line
    assert details.device_type.text() == "hp.53131a"
    assert details.device_default_name.text() == "counter"
    assert "Gate time" in details.device_settings.toPlainText()
    assert details.device_tested.toPlainText().startswith("Partly: a 53131A")
    dialog.tree.setCurrentItem(dialog.item_for("hantek"))
    assert details.device_resource.text() == "usb://049F:505A"
    assert details.device_connections.text() == "usb, sim"

    source = tmp_path / "acme"
    source.mkdir()
    (source / "plugin.toml").write_text(
        '[plugin]\nid = "acme"\nname = "Acme"\n\n[[device]]\nid = "meter"\n'
        'driver = "meter:Meter"\n', encoding="utf-8")
    (source / "meter.py").write_text(
        "from benchloom.plugin import Device\nclass Meter(Device):\n    pass\n")
    installed = dialog.install(source, confirm=False)
    assert installed.path.parent == user_plugin_dir()
    assert dialog.selected().id == "acme" and dialog.remove_button.isEnabled()
    monkeypatch.setattr(plugins_module, "move_to_trash", lambda path: False)
    dialog.remove_selected(confirm=False)
    assert dialog.item_for("acme") is None and not installed.path.exists()

    broken = user_plugin_dir() / "broken"
    broken.mkdir()
    (broken / "plugin.toml").write_text("not toml [")
    dialog.reload()
    dialog.tree.setCurrentItem(dialog.tree.topLevelItem(dialog.tree.topLevelItemCount() - 1))
    assert details.status_field.text() == "Failed to load"
    assert details.description_label.text() == "Error" and not details.device_box.isVisibleTo(dialog)

    window.reload_plugins()  # what the main window does after the dialog
    assert "hp.3478a" not in window.devices.registry.devices


def test_settings_dialog_saves_and_applies(app, tmp_path):
    from benchloom.config import AppConfig
    from benchloom.gui.settings import SettingsDialog

    window = make_window(tmp_path)
    dialog = SettingsDialog(window.prefs, window)
    assert dialog.theme_combo.currentData() == "system"
    dialog.theme_combo.setCurrentIndex(dialog.theme_combo.findData("dark"))
    dialog.projects_edit.setText(str(tmp_path / "projects"))
    dialog.reopen_check.setChecked(True)
    dialog.editor_font.setValue(15)
    dialog.console_font.setValue(12)
    dialog.console_lines.setValue(2000)
    dialog.add_plugin_folder(str(tmp_path / "dev"))
    dialog.add_plugin_folder(str(tmp_path / "dev"))  # listed once
    dialog.accept()
    assert dialog.plugin_folders_changed
    assert AppConfig.load().plugin_paths == [str(tmp_path / "dev")]
    window.set_theme(window.theme())
    window.apply_preferences()
    assert window.theme() == "dark" and window.theme_actions["dark"].isChecked()
    assert window.editor.font().pointSize() == 15
    assert window.console.font().pointSize() == 12
    assert window.console.maximumBlockCount() == 2000
    assert window.prefs.projects_dir() == tmp_path / "projects"
    assert window.prefs.get("reopen_last") is True

    # a fresh window reads the same values back; Restore defaults resets the fields
    again = SettingsDialog(make_window(tmp_path).prefs)
    assert again.editor_font.value() == 15
    again.restore_defaults()
    assert again.editor_font.value() == 11 and again.theme_combo.currentData() == "system"
    assert again.folder_list.count() == 1  # plugin folders are kept
    window.set_theme("system")


def test_device_dialog_offers_the_fixed_baud_rate(app):
    dialog = DeviceDialog(PluginRegistry.default(), set())
    dialog.set_device_type("feeltech.fy6900")
    dialog.connection_box.setCurrentIndex(dialog.connection_box.findData("serial"))
    dialog.serial_port.set_port("COM12")
    assert dialog.name_edit.text() == "gen"
    assert dialog.config().resource == "serial://COM12?baud=115200"


def test_new_project_dialog_offers_templates(app, tmp_path):
    from benchloom.gui.main_window import NewProjectDialog

    dialog = NewProjectDialog(location=tmp_path)
    assert [dialog.template_combo.itemData(i) for i in range(dialog.template_combo.count())] \
        == ["example", "empty", "bode"]
    assert dialog.lua_radio.isEnabled() and "power supply" in dialog.template_info.text()
    dialog.template_combo.setCurrentIndex(1)
    assert dialog.template() == "empty" and dialog.visual_radio.isEnabled()
    dialog.visual_radio.setChecked(True)
    dialog.template_combo.setCurrentIndex(2)
    assert dialog.template() == "bode" and dialog.mode() == "lua"
    assert not dialog.lua_radio.isEnabled() and not dialog.visual_radio.isEnabled()
    assert "scope CH2" in dialog.template_info.text()
    dialog.template_combo.setCurrentIndex(0)
    assert dialog.visual_radio.isEnabled()


def _recent_paths(window):
    return [window.recent_list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(window.recent_list.count())]


def _select_recent(window, path):
    row = _recent_paths(window).index(str(path))
    window.recent_list.setCurrentRow(row)


def test_recent_projects_show_saved_time_and_version(app, tmp_path):
    from benchloom import __version__

    project = create_project(tmp_path / "proj")
    window = make_window(tmp_path)
    window.open_project(project.path)
    window._set_project(None)
    text = window.recent_list.item(0).text()
    assert text.startswith("proj\n") and str(project.path) in text
    assert "Saved today" in text and f"Benchloom {__version__}" in text
    window.close()


def test_recent_click_selects_and_buttons_act(app, tmp_path, monkeypatch):
    from benchloom.gui import main_window as main_window_module
    from benchloom.project import Project

    first = create_project(tmp_path / "first")
    second = create_project(tmp_path / "second")
    window = make_window(tmp_path)
    window.settings.setValue("recent", [str(first.path), str(second.path)])
    window._set_project(None)
    assert not window.recent_open.isEnabled()  # nothing chosen yet

    # a click only selects
    item = window.recent_list.item(0)
    rect = window.recent_list.visualItemRect(item)
    from PySide6.QtTest import QTest
    QTest.mouseClick(window.recent_list.viewport(), Qt.MouseButton.LeftButton,
                     pos=rect.center())
    assert window.project is None and item.isSelected()
    assert window.recent_open.isEnabled() and window.recent_delete.isEnabled()

    # rename
    monkeypatch.setattr(main_window_module.QInputDialog, "getText",
                        lambda *a, **k: ("renamed", True))
    window.settings.setValue(main_window_module._plot_key("plot_log_x", first.path), True)
    window.rename_selected_recent()
    renamed = tmp_path / "renamed"
    assert _recent_paths(window) == [str(renamed), str(second.path)]
    assert Project.load(renamed).name == "renamed"
    assert window._selected_recent() == str(renamed)
    assert window.settings.contains(main_window_module._plot_key("plot_log_x", renamed))

    # move
    monkeypatch.setattr(main_window_module.QFileDialog, "getExistingDirectory",
                        lambda *a, **k: str(tmp_path / "elsewhere"))
    window.move_selected_recent()
    moved = tmp_path / "elsewhere" / "renamed"
    assert moved.is_dir() and _recent_paths(window)[0] == str(moved)

    # delete: asks first, then goes to the Recycle Bin, not deleted for good
    trashed = []
    monkeypatch.setattr(main_window_module.MainWindow, "move_to_trash",
                        staticmethod(lambda path: trashed.append(path) or True))
    monkeypatch.setattr(main_window_module.QMessageBox, "question",
                        lambda *a, **k: main_window_module.QMessageBox.StandardButton.Cancel)
    window.delete_selected_recent()
    assert trashed == [] and len(_recent_paths(window)) == 2
    monkeypatch.setattr(main_window_module.QMessageBox, "question",
                        lambda *a, **k: main_window_module.QMessageBox.StandardButton.Yes)
    _select_recent(window, moved)
    window.delete_selected_recent()
    assert trashed == [str(moved)] and _recent_paths(window) == [str(second.path)]

    # open: the Open button, or a double click
    _select_recent(window, second.path)
    window.open_selected_recent()
    assert window.project is not None and window.project.path == second.path
    window.close()


def test_delete_recent_leaves_the_list_at_once(app, tmp_path, monkeypatch):
    """PySide6's QFile.moveToTrash gives back a plain bool: the deleted project must
    leave the welcome list right away, not only after a restart."""
    import shutil

    from benchloom.gui import main_window as main_window_module
    from benchloom.gui import plugins as plugins_module

    gone = create_project(tmp_path / "gone")
    kept = create_project(tmp_path / "kept")
    window = make_window(tmp_path)
    window.settings.setValue("recent", [str(gone.path), str(kept.path)])
    window.settings.setValue("pinned", [str(gone.path)])
    window._set_project(None)

    class FakeQFile:  # trashes like PySide6 does, without filling the real Recycle Bin
        @staticmethod
        def moveToTrash(path):
            shutil.rmtree(path)
            return True

    monkeypatch.setattr(plugins_module, "QFile", FakeQFile)
    monkeypatch.setattr(main_window_module.QMessageBox, "question",
                        lambda *a, **k: main_window_module.QMessageBox.StandardButton.Yes)
    _select_recent(window, gone.path)
    window.delete_selected_recent()
    assert not gone.path.exists()
    assert _recent_paths(window) == [str(kept.path)]
    assert window._pinned() == []
    window.close()


def test_recent_pin_duplicate_and_show_folder(app, tmp_path, monkeypatch):
    from benchloom.gui import main_window as main_window_module

    paths = [create_project(tmp_path / n).path for n in ("a", "b", "c")]
    window = make_window(tmp_path)
    window.settings.setValue("recent", [str(p) for p in paths])
    window._set_project(None)

    # pin c: it goes to the top, marked, and stays there when others are opened
    _select_recent(window, paths[2])
    assert window.pin_action.text() == "Pin to top"
    window.toggle_pin_selected_recent()
    assert _recent_paths(window)[0] == str(paths[2])
    assert window.recent_list.item(0).text().startswith("c  (pinned)\n")
    assert window.pin_action.text() == "Unpin"
    window._remember(paths[1])
    window._fill_recent()
    assert _recent_paths(window) == [str(paths[2]), str(paths[1]), str(paths[0])]
    assert window._recent()[0] == str(paths[1])  # "reopen last" still means the last one

    # a pinned project keeps its pin when renamed
    monkeypatch.setattr(main_window_module.QInputDialog, "getText",
                        lambda *a, **k: ("c2", True))
    _select_recent(window, paths[2])
    window.rename_selected_recent()
    assert window._pinned() == [str(tmp_path / "c2")]
    window.toggle_pin_selected_recent()
    assert window._pinned() == [] and "(pinned)" not in window.recent_list.item(0).text()

    # duplicate: suggests "<name> copy", lands under the original, selected
    asked = []
    monkeypatch.setattr(main_window_module.QInputDialog, "getText",
                        lambda *a, **k: asked.append(k["text"]) or ("b copy", True))
    _select_recent(window, paths[1])
    window.duplicate_selected_recent()
    assert asked == ["b copy"]
    shown = _recent_paths(window)
    assert shown[shown.index(str(paths[1])) + 1] == str(tmp_path / "b copy")
    assert window._selected_recent() == str(tmp_path / "b copy")

    opened = []
    monkeypatch.setattr(main_window_module.QDesktopServices, "openUrl",
                        lambda url: opened.append(url.toLocalFile()))
    window.show_selected_recent_folder()
    assert [main_window_module.Path(p) for p in opened] == [tmp_path / "b copy"]
    window.close()


def test_saving_notes_the_version(app, tmp_path):
    from benchloom import __version__
    from benchloom.project import PROJECT_FILE, Project

    project = create_project(tmp_path / "proj")
    file = project.path / PROJECT_FILE
    file.write_text(file.read_text(encoding="utf-8").replace(__version__, "0.0.1"),
                    encoding="utf-8")
    window = make_window(tmp_path)
    window.open_project(project.path)
    window.save()
    assert Project.load(project.path).saved_with == __version__
    window.close()


def test_bode_project_plots_on_a_log_scale(app, tmp_path):
    project = create_project(tmp_path / "bode", template="bode")
    window = make_window(tmp_path)
    window.open_project(project.path)
    plot = window.plot
    assert plot.log_x.isChecked() and plot.right_columns == {"phase_deg"}
    window.run()
    status, error, _ = wait_for_run(app, window)
    assert status == "ok", error
    plot._redraw()
    assert plot.x_axis.currentText() == "frequency_Hz"
    assert plot._curves["phase_deg"] in plot.right_view.addedItems
    assert set(plot._curves) == {"gain_dB", "phase_deg"}  # time_s is hidden
    assert plot._curves["gain_dB"].opts["logMode"][0]  # also the curve outside the PlotItem
    assert plot.plot.getPlotItem().getAxis("bottom").logMode

    plot.log_x.setChecked(False)  # the user's choice wins over the project's next time
    assert not plot._curves["gain_dB"].opts["logMode"][0]
    window.close()
    window = make_window(tmp_path)
    window.open_project(project.path)
    assert not window.plot.log_x.isChecked()
    window.close()


def test_numbers_on_the_front_panel_drop_trailing_zeros(app):
    from PySide6.QtCore import QLocale

    from benchloom.gui.panel_view import NumberBox, PanelView, WidgetDialog, format_number
    from benchloom.panel import Panel, Widget

    QLocale.setDefault(QLocale(QLocale.Language.German, QLocale.Country.Germany))
    try:
        box = NumberBox()
        box.setRange(0, 1e6)
        box.setValue(50.0)
        assert box.text() == "50"
        box.setValue(1234.5)
        assert box.text() == "1234,5"  # no thousands separator, the locale's point
        fixed = NumberBox(2)
        fixed.setRange(0, 100)
        fixed.setValue(3)
        assert fixed.text() == "3,00"
        assert format_number(-89.2581, "°") == "-89,26 °"
        assert format_number(5000.0, "Hz", 1) == "5000,0 Hz"
    finally:
        QLocale.setDefault(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))

    panel = Panel(None, [Widget("display", "gain", "Gain", unit="dB")])
    dialog = WidgetDialog(panel, panel.widgets[0])
    assert dialog.decimals_box.currentData() is None  # automatic
    dialog.decimals_box.setCurrentIndex(dialog.decimals_box.findData(1))
    dialog.accept()
    assert panel.widgets[0].decimals == 1
    view = PanelView()
    view.set_panel(panel)
    view.show_value("gain", -3.0127)
    assert view.items["gain"].control.text() == "-3.0 dB"


def test_plot_columns_menu_hides_curves(app):
    from benchloom.gui.plot import PlotPanel

    plot = PlotPanel()
    for n in range(3):
        plot.add_row({"time_s": n, "V": n * 2.0, "I": n / 10})
    plot._redraw()
    assert [a.text() for a in plot.columns_menu.actions()] == ["V", "I"]
    seen = []
    plot.hidden_columns_changed.connect(seen.append)
    plot.columns_menu.actions()[0].setChecked(False)  # hide V
    assert seen == [["V"]] and set(plot._curves) == {"I"}
    assert [a.text() for a in plot.right_menu.actions()] == ["I"]  # V is not offered
    plot.columns_menu.actions()[0].setChecked(True)
    assert set(plot._curves) == {"V", "I"}


def test_run_shows_waveforms_verdict_and_report(app, tmp_path):
    project = create_project(tmp_path / "bode", template="bode")
    window = make_window(tmp_path)
    window.open_project(project.path)
    values = window.panel_view.control_values()
    for name, value in (("start_hz", 50.0), ("stop_hz", 500.0), ("points_per_decade", 2.0),
                        ("check_limits", True)):
        window.panel_view.items[name].show_value(value)
    assert window.panel_view.control_values() != values
    assert not window.report_action.isEnabled()
    window.run()
    status, error, path = wait_for_run(app, window)
    assert status == "ok", error
    names = [name for name, _ in window.waveforms.waveforms]
    assert names == ["50 Hz", "158.1 Hz", "500 Hz"]
    assert window.waveforms.list.currentRow() == 2  # follows the newest
    assert "input" in window.waveforms.info.text() and "Vpp" in window.waveforms.info.text()
    assert window.statusBar().currentMessage().startswith("PASS")
    assert "PASS: 1 of 1 checks passed" in window.console.toPlainText()
    assert window.report_action.isEnabled()
    gain = next(a for a in window.plot.columns_menu.actions() if a.text() == "gain_dB")
    gain.setChecked(False)  # remembered per project
    window.close()
    window = make_window(tmp_path)
    window.open_project(project.path)
    assert "gain_dB" in window.plot.hidden and "time_s" in window.plot.hidden
    window.close()


def test_about_shows_the_licence_and_warranty_notice(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: shown.append(box) or 0)
    window = make_window(tmp_path)
    window.about_action.trigger()
    text = shown[0].informativeText()
    assert "WITHOUT ANY WARRANTY" in text and "Affero General Public License" in text
    assert "assistance from AI tools" in text and "Friedrich-Christer Rosenthal" in text
    assert 'href="https://github.com/criscrafter/benchloom"' in text
    window.close()


def test_command_line_version_shows_the_notice(capsys):
    from benchloom.cli import main

    with pytest.raises(SystemExit):
        main(["--version"])
    out = " ".join(capsys.readouterr().out.split())
    from benchloom import __version__

    assert out.startswith(f"Benchloom {__version__}") and "WITHOUT ANY WARRANTY" in out


def test_data_table_grows_columns_follows_and_copies(app):
    from benchloom.gui.table import DataTable

    table = DataTable()
    table.resize(400, 200)
    table.show()
    for i in range(50):
        table.add_row({"time_s": i * 0.1, "V": i / 3})
    table.add_row({"time_s": 5.0, "V": 1.0, "note": "tab	here", "ok": True})
    table.flush()
    model = table.model
    assert model.columns == ["time_s", "V", "note", "ok"] and model.rowCount() == 51
    assert model.data(model.index(1, 1)) == "0.3333"  # short, like the plot
    assert model.data(model.index(0, 2)) == ""  # not logged in that row
    app.processEvents()
    bar = table.view.verticalScrollBar()
    assert bar.value() == bar.maximum() > 0  # follows the newest row
    bar.setValue(0)
    table.add_row({"time_s": 6.0})
    table.flush()
    app.processEvents()
    assert bar.value() == 0  # scrolled up: stays there
    text = table.selection_text([model.index(1, 0), model.index(1, 1), model.index(50, 2),
                                 model.index(50, 3)])
    assert text.splitlines() == ["time_s	V	note	ok", "0.1	0.3333333333333333		",
                                 "		tab here	true"]
    table.clear()
    assert model.rowCount() == 0 and model.columnCount() == 0 and "show here" in table.status.text()


def test_dialogs_do_not_stay_behind(app, tmp_path, monkeypatch):
    """Dialogs made with the window as parent are deleted after use; left behind, they
    pile up and crash Qt when Python exits on Windows."""
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QDialog

    from benchloom.gui import main_window as main_window_module

    window = make_window(tmp_path)
    for name in ("SettingsDialog", "PluginManagerDialog", "NewProjectDialog"):
        monkeypatch.setattr(getattr(main_window_module, name), "exec", lambda self: 0)
    window.open_settings()
    window.open_plugin_manager()
    window.new_project()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert window.findChildren(QDialog) == []
    window.close()


# --- device type picker in the Add device dialog --------------------------------------
def _third_party_plugin(folder, manifest_devices):
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(
        '[plugin]\nid = "acme"\nname = "ACME instruments"\nversion = "1.0"\n'
        + manifest_devices, encoding="utf-8")
    (folder / "driver.py").write_text(
        "from benchloom.plugin import Device\n\nclass Box(Device):\n    pass\n",
        encoding="utf-8")


def picker_registry():
    from benchloom.config import user_plugin_dir

    # one device with a kind and a manufacturer, one with neither
    _third_party_plugin(user_plugin_dir() / "acme",
                        '[[device]]\nid = "ps3005"\nname = "ACME PS-3005 supply"\n'
                        'driver = "driver:Box"\ncategory = "psu"\nmanufacturer = "Acme"\n\n'
                        '[[device]]\nid = "gizmo"\nname = "Gizmo"\ndriver = "driver:Box"\n')
    return PluginRegistry.default()


def test_device_picker_groups_official_and_third_party_by_manufacturer(app):
    dialog = DeviceDialog(picker_registry(), set())
    picker = dialog.type_picker
    official, third = picker.sections["official"], picker.sections["third_party"]
    assert picker.tree.topLevelItem(0) is official and official.text(0) == "Official"
    assert picker.tree.topLevelItem(1) is third and third.text(0) == "Third party"
    makers = [official.child(i).data(0, Qt.ItemDataRole.UserRole + 1)
              for i in range(official.childCount())]
    assert makers == sorted(makers, key=str.casefold)
    family = "HP / Agilent / Keysight"  # HP and Agilent devices share one group
    assert {family, "Hantek", "Feeltech", "Digitek", "Kunkin"} <= set(makers)
    assert not {"HP", "Agilent"} & set(makers)
    hp = official.child(makers.index(family))
    assert hp.text(0) == f"{family}  (21)"
    assert {hp.child(i).text(1) for i in range(hp.childCount())} == {
        "Counter", "Multimeter", "Power supply", "Data acquisition", "Optical",
        "Signal generator", "Oscilloscope"}
    # a plugin without a manufacturer or kind falls back to its name and "Other"
    third_makers = {third.child(i).data(0, Qt.ItemDataRole.UserRole + 1): third.child(i)
                    for i in range(third.childCount())}
    assert set(third_makers) == {"Acme", "ACME instruments"}
    assert picker.items["acme.gizmo"].text(1) == "Other"
    assert picker.items["acme.gizmo"].parent() is third_makers["ACME instruments"]
    # the dialog starts on the demo supply, and a new device starts with its type
    assert dialog.device_type() == "demo.psu" and dialog.config().device == "demo.psu"
    # but nothing is open or selected yet, not even the demo supply, also once shown
    dialog.show()
    app.processEvents()
    assert [g for g in (official.child(i) for i in range(official.childCount()))
            if g.isExpanded()] == []
    assert picker.tree.currentItem() is None
    dialog.close()


def test_device_picker_opens_only_the_edited_device_types_group(app):
    dialog = DeviceDialog(PluginRegistry.default(), set(),
                          DeviceConfig("eload", "kunkin.kp184", "sim://"))
    official = dialog.type_picker.sections["official"]
    opened = [official.child(i) for i in range(official.childCount())
              if official.child(i).isExpanded()]
    assert opened == [dialog.type_picker.items["kunkin.kp184"].parent()]


def test_device_picker_search_finds_and_picks(app):
    dialog = DeviceDialog(picker_registry(), set())
    picker = dialog.type_picker
    picker.search.setText("HP 3478")
    assert picker.visible_ids() == ["hp.3478a"]
    hp = picker.items["hp.3478a"].parent()
    assert hp.isExpanded() and not hp.isHidden() and hp.text(0) == "HP / Agilent / Keysight  (1)"
    # every other group, and the section left empty, is hidden
    assert picker.sections["third_party"].isHidden()
    others = [picker.sections["official"].child(i) for i in
              range(picker.sections["official"].childCount())]
    assert [g for g in others if not g.isHidden()] == [hp]
    # the demo supply, now hidden, gives way to the match, and the dialog follows it
    assert dialog.device_type() == "hp.3478a" and dialog.name_edit.text() == "dmm"

    picker.search.setText("hewlett-packard")  # the plugin's description
    assert set(picker.visible_ids()) == {"hp.6655a", "hp.6645a", "hp.6634a", "hp.6633a", "hp.6632a", "hp.3478a", "hp.3458a", "hp.34420a", "hp.53131a", "hp.34970a",
                                            "hp.5384a", "hp.5334a", "hp.8163", "hp.8164", "hp.8166", "hp.33120a", "hp.34410a",
                                            "hp.54600a", "hp.54601a", "hp.54602a", "hp.54602b"}
    picker.search.setText("acme")  # the third-party manufacturer and plugin name
    assert set(picker.visible_ids()) == {"acme.ps3005", "acme.gizmo"}
    assert picker.sections["official"].isHidden() and not picker.sections["third_party"].isHidden()
    picker.search.setText("dso5000p")  # the id
    assert picker.visible_ids() == ["hantek.dso5000p"]
    picker.search.setText("no such thing")
    assert picker.visible_ids() == [] and picker.empty_label.isVisibleTo(dialog)
    picker.search.clear()
    assert len(picker.visible_ids()) == len(picker.items)
    assert not picker.empty_label.isVisibleTo(dialog)


def test_device_picker_filters_by_kind(app):
    dialog = DeviceDialog(picker_registry(), set())
    picker = dialog.type_picker
    kinds = [picker.kind_box.itemData(i) for i in range(picker.kind_box.count())]
    assert kinds[0] == "" and kinds[-1] == "other"
    assert {"dmm", "scope", "psu", "load", "generator", "counter"} <= set(kinds)

    picker.set_kind("dmm")
    assert set(picker.visible_ids()) == {"hp.3478a", "hp.3458a", "hp.34410a", "hp.34420a",
                                         "fluke.8508a", "wavetek.1281", "fs9721.dt4000zc",
                                         "keithley.199"}
    assert dialog.device_type() == "fs9721.dt4000zc"  # the first one shown (Digitek)
    picker.set_current("hp.3478a")
    picker.set_kind("counter")
    assert dialog.device_type() == "hp.53131a"
    picker.set_kind("")
    assert dialog.device_type() == "hp.53131a"  # still in view, so it stays
    picker.set_kind("dmm")
    assert picker.sections["third_party"].isHidden()
    picker.set_kind("psu")  # official and third-party supplies alike
    assert set(picker.visible_ids()) == {"hp.6655a", "hp.6645a", "hp.6634a", "hp.6633a", "hp.6632a",
                                         "toellner.toe8951_20", "toellner.toe8951_40",
                                         "toellner.toe8951_60", "toellner.toe8951_80",
                                         "toellner.toe8951_130", "toellner.toe8952_20",
                                         "toellner.toe8952_40", "toellner.toe8952_60",
                                         "toellner.toe8952_80", "toellner.toe8952_130",
                                         "demo.psu", "acme.ps3005"}
    assert not picker.sections["third_party"].isHidden()
    picker.search.setText("acme")  # search and kind together
    assert picker.visible_ids() == ["acme.ps3005"]
    picker.set_kind("other")
    assert picker.visible_ids() == ["acme.gizmo"]
    picker.search.clear()
    picker.set_kind("")
    assert len(picker.visible_ids()) == len(picker.items)


def test_device_picker_shows_the_edited_device_type(app):
    registry = PluginRegistry.default()
    dialog = DeviceDialog(registry, set(), DeviceConfig("eload", "kunkin.kp184", "sim://"))
    item = dialog.type_picker.items["kunkin.kp184"]
    assert dialog.type_picker.tree.currentItem() is item and item.parent().isExpanded()
    assert dialog.config().device == "kunkin.kp184"
    # without third-party plugins that section is left out
    assert dialog.type_picker.sections["third_party"].isHidden()


def test_info_text_boxes_are_as_tall_as_their_text(app):
    from benchloom.gui.plugins import _TextField

    dialog = DeviceDialog(picker_registry(), set())
    dialog.show()
    info = dialog.type_info
    boxes = (info.tested_field, info.settings_field, info.description_field)
    for width in (900, 600):  # narrower: more lines, taller boxes, still no scrolling
        dialog.resize(width, 680)
        for device in ("hp.34970a", "hp.5334a", "feeltech.fy6900", "hp.3478a"):
            dialog.set_device_type(device)
            for _ in range(3):  # the new heights are laid out in later passes
                app.processEvents()
            for box in boxes:
                if box.isVisible():
                    assert box.verticalScrollBar().maximum() == 0, (width, device)
    short, long = _TextField(), _TextField()
    short.setPlainText("Yes")
    long.setPlainText("\n".join(f"line {n}" for n in range(12)))
    assert long.height() > short.height()
    dialog.close()


def test_device_dialog_describes_the_picked_type(app):
    dialog = DeviceDialog(picker_registry(), set())
    info = dialog.type_info
    dialog.set_device_type("hp.3478a")
    assert info.name_field.text() == "HP 3478A multimeter" and info.id_field.text() == "hp.3478a"
    assert info.kind_field.text() == "Multimeter" and info.manufacturer_field.text() == "HP"
    assert info.plugin_field.text() == "HP / Agilent / Keysight 0.6.0 (Built-in)"
    assert info.tested_field.toPlainText() == "Yes: a 3478A through an AR488"
    dialog.set_device_type("toellner.toe8951_80")
    assert info.plugin_field.text() == "Toellner 0.1.0 (Built-in)"
    assert info.kind_field.text() == "Power supply" and info.manufacturer_field.text() == "Toellner"
    dialog.set_device_type("hp.34970a")  # the brand it was sold under, not the group
    assert info.manufacturer_field.text() == "Agilent"
    dialog.set_device_type("hp.3478a")
    assert "Digits at the start" in info.settings_field.toPlainText()
    assert "GPIB" in info.description_field.toPlainText()
    assert info.form.isRowVisible(info.settings_field)
    # a third-party type without settings, description or default address
    dialog.set_device_type("acme.gizmo")
    assert info.kind_field.text() == "Other" and info.manufacturer_field.text() == "ACME instruments"
    assert info.plugin_field.text() == "ACME instruments 1.0 (Installed)"
    assert info.simulator_field.text() == "No" and info.connections_field.text() == "any"
    assert info.tested_field.toPlainText() == "Not stated by the plugin"
    for field in (info.settings_field, info.description_field, info.resource_field):
        assert not info.form.isRowVisible(field)


def test_device_dialog_starts_from_a_found_device(app):
    registry = PluginRegistry.default()
    dialog = DeviceDialog(registry, set(), preset=DeviceConfig("", "hp.3478a",
                                                               "prologix://COM17/1"))
    config = dialog.config()
    assert (config.name, config.device, config.resource) == ("dmm", "hp.3478a",
                                                             "prologix://COM17/1")
    assert dialog.windowTitle() == "Add device"


def test_find_devices_dialog_asks_only_ticked_ports(app, monkeypatch):
    from benchloom import discovery
    from benchloom.gui import discovery as gui_discovery

    ports = [discovery.Port("serial", "COM17", "AR488"),
             discovery.Port("serial", "COM5", "Bluetooth", bluetooth=True)]
    usb = discovery.Found("usb://049F:505A", "USB 049F:505A", "USB id", matches=[
        discovery.Match("hantek.dso5000p", "Hantek", "USB id")])
    monkeypatch.setattr(gui_discovery, "look",
                        lambda registry, resources: discovery.Look(ports, [usb]))
    asked = []

    def fake_ask(port, registry, log, ask_idn, only=None):
        asked.append(port.name)
        log(f"{port.name}: sent ++ver")
        return [discovery.Found("prologix://COM17/1", "COM17, GPIB address 1",
                                "sends readings unasked", "+2.98955E+0",
                                [discovery.Match("hp.3478a", "HP 3478A", "format")])]

    monkeypatch.setattr(gui_discovery, "ask", fake_ask)
    dialog = gui_discovery.DiscoveryDialog(PluginRegistry.default())
    assert not dialog.ask_button.isEnabled()  # nothing ticked, nothing asked
    bluetooth = dialog.ports.topLevelItem(1)
    assert not bluetooth.flags() & Qt.ItemFlag.ItemIsUserCheckable
    dialog.ports.topLevelItem(0).setCheckState(0, Qt.CheckState.Checked)
    dialog.ask()
    deadline = time.monotonic() + 5
    while dialog._thread is not None and time.monotonic() < deadline:
        app.processEvents()
    assert asked == ["COM17"]
    assert "COM17: sent ++ver" in dialog.log.toPlainText()
    found = dialog.results.topLevelItem(1)
    dialog.results.setCurrentItem(found.child(0))
    assert dialog.chosen() == ("hp.3478a", "prologix://COM17/1")


def test_find_in_the_device_dialog_offers_every_one_found(app, monkeypatch):
    """Switching a device from sim to real: Find searches for its type only, lists
    all it finds, and the one picked becomes the connection."""
    from benchloom import discovery
    from benchloom.gui import discovery as gui_discovery

    ports = [discovery.Port("serial", "COM8", "FTDI"), discovery.Port("serial", "COM9", "FTDI"),
             discovery.Port("serial", "COM12", "CH340", in_project="gen"),
             discovery.Port("usbtmc", "0957:0607", "USBTMC instrument")]
    monkeypatch.setattr(gui_discovery, "look",
                        lambda registry, resources: discovery.Look(ports, []))
    asked = []

    def fake_ask(port, registry, log, ask_idn, only=None):
        asked.append((port.name, only))
        return [discovery.Found(f"serial://{port.name}?baud=9600", port.name, "query", "01 03",
                                [discovery.Match("kunkin.kp184", "KP184", "reply")])]

    monkeypatch.setattr(gui_discovery, "ask", fake_ask)
    registry = PluginRegistry.default()
    dialog = DeviceDialog(registry, set(), DeviceConfig("eload", "kunkin.kp184", "sim://"))
    assert dialog.find_button.isEnabled()
    finder = gui_discovery.FindConnectionDialog(registry, registry.devices["kunkin.kp184"])
    names = [finder.ports.topLevelItem(i).text(0) for i in range(finder.ports.topLevelItemCount())]
    assert names == ["COM8", "COM9", "COM12"]  # not the USBTMC device: no use for a KP184
    assert [p.name for p in finder.ticked()] == ["COM8", "COM9"]  # not the project's port
    assert "01 03 01 0E 00 04 24 36 at 9600 baud" in finder.intro.text()
    finder.search()
    deadline = time.monotonic() + 5
    while finder._thread is not None and time.monotonic() < deadline:
        app.processEvents()
    assert asked == [("COM8", "kunkin.kp184"), ("COM9", "kunkin.kp184")]
    assert finder.found() == ["serial://COM8?baud=9600", "serial://COM9?baud=9600"]
    assert "Found 2" in finder.status.text()
    finder.results.setCurrentItem(finder.results.topLevelItem(1))
    assert finder.chosen() == "serial://COM9?baud=9600"

    monkeypatch.setattr(gui_discovery.FindConnectionDialog, "exec", lambda self: True)
    monkeypatch.setattr(gui_discovery.FindConnectionDialog, "chosen",
                        lambda self: "serial://COM9?baud=9600")
    dialog._find()
    assert dialog.config().resource == "serial://COM9?baud=9600"


def test_find_is_off_for_a_type_nothing_recognizes(app):
    dialog = DeviceDialog(PluginRegistry.default(), set(),
                          DeviceConfig("psu", "demo.psu", "sim://"))
    assert not dialog.find_button.isEnabled()
