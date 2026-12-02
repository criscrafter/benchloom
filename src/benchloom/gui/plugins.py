# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""The plugin manager: see, switch off, install and remove plugins, and find more in
the online plugin list."""

from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import QFile, Qt, QTimer, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
    QHeaderView,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QTextBrowser, QTextEdit, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from .. import plugin_creator, plugin_index, plugin_install
from ..config import AppConfig, user_plugin_dir
from ..plugin import SOURCES, DeviceSpec, PluginError, PluginInfo, PluginRegistry

ERROR_COLOR = QColor("#d9453c")

STATUS = {"enabled": "On", "disabled": "Switched off",
          "replaced": "Not used: a plugin with the same id is loaded after it"}


def move_to_trash(path: str | Path) -> bool:
    """Move a file or folder to the Recycle Bin (the trash elsewhere), never deleting
    it for good. PySide6 gives back a plain bool here, PyQt a (bool, path) pair."""
    if not hasattr(QFile, "moveToTrash"):
        return False
    result = QFile.moveToTrash(str(path))
    return bool(result[0] if isinstance(result, tuple) else result)


class CopyPluginDialog(QDialog):
    """Asks what a copy of a plugin is called, and which of its devices it takes."""

    def __init__(self, info: PluginInfo, taken: set[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Copy {info.name}")
        self.taken = taken
        self.device = QComboBox()
        for dev in info.devices:
            self.device.addItem(dev.name, dev.id.split(".", 1)[1])
        self.name = QLineEdit(f"{info.name} (my copy)")
        self.plugin_id = QLineEdit(self._free_id(f"{info.id}_mine"))
        form = QFormLayout()
        form.addRow("Device", self.device)
        form.addRow("Name of the copy", self.name)
        form.addRow("Id of the copy", self.plugin_id)
        hint = QLabel(
            "The copy is a plugin of its own, with the device and every file of the "
            "plugin. Simple commands become fields you can change; the others stay Python "
            "code, which the plugin creator shows too. Nothing is written until you save "
            "it in the plugin creator.")
        hint.setWordWrap(True)
        hint.setEnabled(False)
        self.error = QLabel()
        self.error.setStyleSheet(f"color: {ERROR_COLOR.name()}")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(hint)
        layout.addWidget(self.error)
        layout.addWidget(buttons)
        self.resize(520, 0)

    def _free_id(self, base: str) -> str:
        candidate, n = base, 2
        while candidate in self.taken:
            candidate, n = f"{base}{n}", n + 1
        return candidate

    def problem(self) -> str:
        import re
        new_id = self.plugin_id.text().strip()
        if not re.fullmatch(r"[a-z][a-z0-9_]*", new_id):
            return "Id: lower-case letters, digits and _, starting with a letter"
        if new_id in self.taken:
            return f"There is already a plugin with the id '{new_id}'"
        if not self.name.text().strip():
            return "The name is missing"
        return ""

    def accept(self) -> None:
        problem = self.problem()
        if problem:
            self.error.setText(problem)
            return
        super().accept()


class _Field(QLineEdit):
    """A read-only one-line field; long values can be scrolled and copied."""

    def __init__(self):
        super().__init__(readOnly=True)

    def show_text(self, text: str) -> None:
        self.setText(text)
        self.setCursorPosition(0)
        self.setToolTip(text if len(text) > 40 else "")


class _TextField(QTextEdit):
    """A read-only multi-line field for descriptions. It is as tall as its wrapped
    text, at any width, so it never needs a scroll bar."""

    def __init__(self, lines: int = 1):
        super().__init__(readOnly=True)
        self.setAcceptRichText(False)
        self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._min_lines = lines
        self._width = -1
        self.document().contentsChanged.connect(self._fit)
        self._fit()

    def _fit(self) -> None:
        document = self.document()
        document.setTextWidth(self.viewport().width())
        lines = self.fontMetrics().lineSpacing() * self._min_lines
        text = max(document.size().height(), lines + 2 * document.documentMargin())
        margins = self.contentsMargins()
        self.setFixedHeight(round(text) + margins.top() + margins.bottom())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.viewport().width() != self._width:  # new wrapping, new height
            self._width = self.viewport().width()
            self._fit()


def setting_text(spec) -> str:
    """'Modbus address (int, 1 to 247, default 1)'."""
    parts = [{"int": "whole number", "float": "number", "bool": "on/off"}.get(spec.type, spec.type)]
    if spec.min is not None and spec.max is not None:
        parts.append(f"{spec.min:g} to {spec.max:g}")
    elif spec.min is not None:
        parts.append(f"at least {spec.min:g}")
    elif spec.max is not None:
        parts.append(f"at most {spec.max:g}")
    if isinstance(spec.default, bool):
        parts.append("default " + ("on" if spec.default else "off"))
    elif spec.default is not None:
        parts.append(f"default {spec.default:g}" if isinstance(spec.default, float)
                     else f"default {spec.default}")
    return f"{spec.label} ({', '.join(parts)})"


class PluginDetails(QWidget):
    """Fields describing one plugin and the device selected in its device list."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.plugin_box = QGroupBox("Plugin")
        self.name_field, self.version_field, self.id_field = _Field(), _Field(), _Field()
        self.status_field, self.source_field, self.folder_field = _Field(), _Field(), _Field()
        self.description_field = _TextField()
        self.open_folder_button = QPushButton("Open")
        self.open_folder_button.clicked.connect(self._open_folder)
        folder = QHBoxLayout()
        folder.addWidget(self.folder_field, 1)
        folder.addWidget(self.open_folder_button)
        form = self.plugin_form = QFormLayout(self.plugin_box)
        form.addRow("Name", self.name_field)
        form.addRow("Version", self.version_field)
        form.addRow("Id", self.id_field)
        form.addRow("Status", self.status_field)
        form.addRow("Source", self.source_field)
        form.addRow("Folder", folder)
        self.description_label = QLabel("Description")
        form.addRow(self.description_label, self.description_field)

        self.device_box = QGroupBox("Devices")
        self.device_list = QListWidget()
        self.device_list.currentItemChanged.connect(self._show_device)
        self.device_name, self.device_type = _Field(), _Field()
        self.device_connections, self.device_default_name = _Field(), _Field()
        self.device_resource, self.device_simulator = _Field(), _Field()
        self.device_tested = _TextField()
        self.device_settings = _TextField()
        self.device_description = _TextField()
        device_form = self.device_form = QFormLayout()
        device_form.addRow("Name", self.device_name)
        device_form.addRow("Device type", self.device_type)
        device_form.addRow("Tried on hardware", self.device_tested)
        device_form.addRow("Connections", self.device_connections)
        device_form.addRow("Default name", self.device_default_name)
        device_form.addRow("Default address", self.device_resource)
        device_form.addRow("Simulator", self.device_simulator)
        device_form.addRow("Settings", self.device_settings)
        device_form.addRow("Description", self.device_description)
        column = QVBoxLayout(self.device_box)
        column.addWidget(self.device_list)
        column.addLayout(device_form)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.plugin_box)
        layout.addWidget(self.device_box)
        layout.addStretch()
        for box in (self.plugin_box, self.device_box):  # spare height goes to the stretch
            box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self._folder: Path | None = None
        self.clear()

    def clear(self) -> None:
        for field in (self.name_field, self.version_field, self.id_field, self.status_field,
                      self.source_field, self.folder_field):
            field.clear()
        self.description_field.clear()
        self.description_label.setText("Description")
        self.status_field.setStyleSheet("")
        self._folder = None
        self.open_folder_button.setEnabled(False)
        self.device_list.clear()
        self.device_box.setVisible(False)
        for row in range(self.plugin_form.rowCount()):
            self.plugin_form.setRowVisible(row, True)

    def _hide_empty_rows(self, form: QFormLayout, optional) -> None:
        """Hide the rows of ``optional`` fields that have nothing to show."""
        for field in optional:
            text = field.text() if isinstance(field, QLineEdit) else field.toPlainText()
            form.setRowVisible(field, bool(text))

    def show_plugin(self, info: PluginInfo, status: str) -> None:
        self.clear()
        self.name_field.show_text(info.name)
        self.version_field.show_text(info.version)
        self.id_field.show_text(info.id)
        self.status_field.show_text(STATUS[status])
        self.source_field.show_text(SOURCES.get(info.source, info.source))
        self._set_folder(Path(info.path))
        self.description_field.setPlainText(info.description)
        self._hide_empty_rows(self.plugin_form, [self.description_field])
        self.device_box.setTitle(f"Devices ({len(info.devices)})")
        self.device_box.setVisible(bool(info.devices))
        for device in info.devices:
            item = QListWidgetItem(device.name)
            item.setData(Qt.ItemDataRole.UserRole, device)
            self.device_list.addItem(item)
        rows = max(len(info.devices), 1)  # every device in view, without scrolling
        self.device_list.setFixedHeight(rows * self.device_list.sizeHintForRow(0)
                                        + 2 * self.device_list.frameWidth() + 2)
        if info.devices:
            self.device_list.setCurrentRow(0)

    def show_broken(self, folder: Path, error: str) -> None:
        self.clear()
        self.name_field.show_text(folder.name)
        self.status_field.show_text("Failed to load")
        self.status_field.setStyleSheet(f"color: {ERROR_COLOR.name()}")
        self._set_folder(folder)
        self.description_label.setText("Error")
        # the folder is shown above, so drop it from the start of the message
        manifest = str(folder / "plugin.toml") + ": "
        self.description_field.setPlainText(error.removeprefix(manifest))
        for field in (self.version_field, self.id_field, self.source_field):
            self.plugin_form.setRowVisible(field, False)

    def _set_folder(self, folder: Path) -> None:
        self._folder = folder
        self.folder_field.show_text(str(folder))
        self.open_folder_button.setEnabled(True)

    def _open_folder(self) -> None:
        if self._folder is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._folder)))

    def _show_device(self, item, _=None) -> None:
        device: DeviceSpec | None = item.data(Qt.ItemDataRole.UserRole) if item else None
        if device is None:
            return
        self.device_name.show_text(device.name)
        self.device_type.show_text(device.id)
        self.device_tested.setPlainText(device.tested_text)
        self.device_connections.show_text(", ".join(device.transports) or "any")
        self.device_default_name.show_text(device.default_name)
        self.device_resource.show_text(device.default_resource)
        self.device_simulator.show_text("Yes" if device.simulator else "No")
        self.device_settings.setPlainText(
            "\n".join(setting_text(spec) for spec in device.settings))
        self.device_description.setPlainText(device.description)
        self._hide_empty_rows(self.device_form, [
            self.device_default_name, self.device_resource, self.device_settings,
            self.device_description])


class PluginManagerDialog(QDialog):
    """Lists every plugin found. ``changed`` is true after the dialog if plugins
    were switched on or off, installed or removed."""

    def __init__(self, project_dir: Path | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Plugins")
        self.resize(1000, 720)
        self.project_dir = project_dir
        self.changed = False
        self.registry: PluginRegistry | None = None
        self._filling = False

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Plugin", "Version", "Devices", "Source"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.itemChanged.connect(self._item_changed)
        self.tree.currentItemChanged.connect(self._show_details)
        self.details = PluginDetails()
        scroll = QScrollArea()
        scroll.setWidget(self.details)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.tree)
        splitter.addWidget(scroll)
        splitter.setSizes([440, 520])

        hint = QLabel("Untick a plugin to switch it off. Its devices disappear from the "
                      "Add device list and from runs until it is switched on again.")
        hint.setWordWrap(True)
        hint.setEnabled(False)

        self.new_button = QPushButton("New plugin…")
        self.new_button.setToolTip("Make a plugin in the plugin creator, without Python")
        self.new_button.clicked.connect(self.new_plugin)
        self.edit_button = QPushButton("Edit…")
        self.edit_button.setToolTip("Change a plugin made with the plugin creator, or a copy")
        self.edit_button.clicked.connect(self.edit_selected)
        self.copy_button = QPushButton("Copy…")
        self.copy_button.setToolTip("Copy a plugin, built-in ones too, to change it in the "
                                    "plugin creator")
        self.copy_button.clicked.connect(self.copy_selected)
        self.share_button = QPushButton("Share")
        share_menu = QMenu(self.share_button)
        self.export_action = share_menu.addAction("Save as .zip…", self.export_selected)
        self.export_action.setToolTip("Save the plugin as one file, to send to others; "
                                      "they install it with Install from .zip")
        self.submit_action = share_menu.addAction("Submit to the online list…",
                                                  self.submit_selected)
        self.submit_action.setToolTip("Offer the plugin for Browse online: it is reviewed "
                                      "before it is listed")
        share_menu.setToolTipsVisible(True)
        self.share_button.setMenu(share_menu)
        self.browse_button = QPushButton("Browse online…")
        self.browse_button.clicked.connect(self.browse_online)
        self.install_folder_button = QPushButton("Install from folder…")
        self.install_zip_button = QPushButton("Install from .zip…")
        self.remove_button = QPushButton("Remove")
        self.open_button = QPushButton("Open plugin folder")
        self.install_folder_button.clicked.connect(self.install_from_folder)
        self.install_zip_button.clicked.connect(self.install_from_zip)
        self.remove_button.clicked.connect(self.remove_selected)
        self.open_button.clicked.connect(self.open_user_folder)
        buttons = QHBoxLayout()
        for button in (self.new_button, self.edit_button, self.copy_button, self.share_button,
                       self.browse_button,
                       self.install_folder_button, self.install_zip_button, self.remove_button):
            buttons.addWidget(button)
        buttons.addStretch()
        buttons.addWidget(self.open_button)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(splitter, 1)
        layout.addWidget(hint)
        layout.addLayout(buttons)
        layout.addWidget(close)
        self.reload()

    # --- list -------------------------------------------------------------
    def reload(self, select: str | None = None) -> None:
        current = self.selected()
        select = select or (str(current.path) if current else None)
        self.registry = PluginRegistry.default(self.project_dir)
        self._filling = True
        self.tree.clear()
        for info in self.registry.found:
            status = self.registry.status(info)
            item = QTreeWidgetItem([info.name, info.version, str(len(info.devices)),
                                    SOURCES.get(info.source, info.source)])
            item.setData(0, Qt.ItemDataRole.UserRole, info)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked if status == "disabled"
                               else Qt.CheckState.Checked)
            if status == "replaced":
                item.setToolTip(0, "Not used: a plugin with the same id is loaded after it")
                for column in range(4):
                    item.setForeground(column, self.palette().placeholderText())
            self.tree.addTopLevelItem(item)
            if select and str(info.path) == select:
                self.tree.setCurrentItem(item)
        for folder, error in self.registry.broken:
            item = QTreeWidgetItem([folder.name, "", "", "Failed to load"])
            item.setData(0, Qt.ItemDataRole.UserRole, (folder, error))
            for column in range(4):
                item.setForeground(column, QBrush(ERROR_COLOR))
            item.setToolTip(0, error)
            self.tree.addTopLevelItem(item)
        self._filling = False
        if self.tree.currentItem() is None and self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self._show_details()

    def selected(self) -> PluginInfo | None:
        item = self.tree.currentItem()
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        return data if isinstance(data, PluginInfo) else None

    def item_for(self, plugin_id: str) -> QTreeWidgetItem | None:
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(data, PluginInfo) and data.id == plugin_id:
                return item
        return None

    def _item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        info = item.data(0, Qt.ItemDataRole.UserRole)
        if self._filling or column != 0 or not isinstance(info, PluginInfo):
            return
        self.set_enabled(info.id, item.checkState(0) == Qt.CheckState.Checked)

    def set_enabled(self, plugin_id: str, enabled: bool) -> None:
        config = AppConfig.load()
        config.set_enabled(plugin_id, enabled)
        config.save()
        self.changed = True
        # update the rows in place: rebuilding the list from inside its own
        # itemChanged signal would delete the item being changed
        self.registry = PluginRegistry.default(self.project_dir)
        self._filling = True
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            info = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(info, PluginInfo) and info.id == plugin_id:
                item.setCheckState(0, Qt.CheckState.Checked if enabled
                                   else Qt.CheckState.Unchecked)
        self._filling = False
        self._show_details()

    def _show_details(self, *_) -> None:
        item = self.tree.currentItem()
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        self.remove_button.setEnabled(isinstance(data, PluginInfo)
                                      and plugin_install.is_removable(data))
        reason = self.not_editable(data) if isinstance(data, PluginInfo) else "Select a plugin"
        self.edit_button.setEnabled(not reason)
        self.edit_button.setToolTip(reason or "Change this plugin in the plugin creator")
        copyable = isinstance(data, PluginInfo) and bool(data.devices)
        self.copy_button.setEnabled(copyable)
        shareable = isinstance(data, PluginInfo) and data.source != "built-in"
        self.share_button.setEnabled(shareable)
        self.share_button.setToolTip(
            "Save this plugin as a .zip, or submit it to the online list" if shareable
            else "Built-in plugins come with Benchloom; copy one to share your own version"
            if isinstance(data, PluginInfo) else "Select a plugin")
        if isinstance(data, tuple):
            self.details.show_broken(*data)
        elif isinstance(data, PluginInfo):
            self.details.show_plugin(data, self.registry.status(data))
        else:
            self.details.clear()

    # --- the plugin creator ---------------------------------------------------
    @staticmethod
    def not_editable(info: PluginInfo) -> str:
        """Why the plugin creator cannot change ``info``, or "" if it can."""
        if info.source != "user":
            return "Only installed plugins can be changed; copy this one to change it"
        try:
            plugin_creator.open_plugin(Path(info.path))
        except PluginError as exc:
            return str(exc)
        return ""

    def new_plugin(self) -> None:
        self._run_creator(None, None)

    def edit_selected(self) -> None:
        info = self.selected()
        if info is None or self.not_editable(info):
            return
        draft, files = plugin_creator.open_plugin(Path(info.path))
        self._run_creator(draft, Path(info.path), files)

    def copy_selected(self) -> None:
        """Copy the selected plugin (one of its devices) and open the copy in the plugin
        creator; it is written when it is saved there."""
        from .. import plugin_copy
        info = self.selected()
        if info is None or not info.devices:
            return
        taken = {i.id for i in self.registry.found} | set(self.registry.plugins)
        if user_plugin_dir().is_dir():
            taken |= {p.name for p in user_plugin_dir().iterdir()}
        ask = CopyPluginDialog(info, taken, self)
        self.copy_dialog = ask  # for tests
        if ask.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            copied = plugin_copy.copy_plugin(info, ask.device.currentData(),
                                             ask.plugin_id.text().strip(),
                                             ask.name.text().strip())
        except (PluginError, OSError, SyntaxError) as exc:
            QMessageBox.warning(self, "Copy plugin", f"Could not copy the plugin: {exc}")
            return
        self._run_creator(copied.draft, None, copied.files)

    def _run_creator(self, draft: dict | None, folder: Path | None,
                     files: dict[str, bytes] | None = None) -> None:
        from .plugin_creator import PluginCreatorDialog
        dialog = PluginCreatorDialog(draft, folder, self, files=files)
        self.creator = dialog  # for tests
        dialog.exec()
        saved = dialog.saved_folder
        dialog.deleteLater()
        self.creator = None
        if saved is not None:
            self.changed = True
            self.reload(select=str(saved))

    # --- install and remove -------------------------------------------------
    def install_from_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Install plugin from folder")
        if folder:
            self.install(Path(folder))

    def install_from_zip(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Install plugin from .zip", "",
                                              "Plugin archives (*.zip)")
        if path:
            self.install(Path(path))

    def install(self, source: Path, confirm: bool = True) -> PluginInfo | None:
        title = "Install plugin"
        try:
            info = plugin_install.peek(source)
        except PluginError as exc:
            QMessageBox.warning(self, title, str(exc))
            return None
        replace = plugin_install.installed_folder(info.id) is not None
        if confirm:
            devices = "".join(f"<li>{html.escape(d.name)}</li>" for d in info.devices)
            what = "Replace the installed copy of" if replace else "Install"
            overrides = [p for p in self.registry.found
                         if p.id == info.id and p.source == "built-in"]
            note = ("<p>It replaces the built-in plugin with the same id.</p>"
                    if overrides else "")
            answer = QMessageBox.question(
                self, title,
                f"<p>{what} <b>{html.escape(info.name)}</b> {html.escape(info.version)}?</p>"
                f"<ul>{devices}</ul>{note}<p>{html.escape(plugin_install.TRUST_WARNING)}</p>")
            if answer != QMessageBox.StandardButton.Yes:
                return None
        try:
            installed = plugin_install.install(source, replace=replace)
        except (PluginError, OSError) as exc:
            QMessageBox.warning(self, title, f"Could not install the plugin: {exc}")
            return None
        self.changed = True
        self.reload(select=str(installed.path))
        return installed

    def remove_selected(self, confirm: bool = True) -> None:
        info = self.selected()
        if info is None or not plugin_install.is_removable(info):
            return
        if confirm:
            answer = QMessageBox.question(
                self, "Remove plugin",
                f"Remove {info.name}? Its folder goes to the recycle bin, and projects that "
                f"use its devices cannot run until it is installed again.\n\n{info.path}")
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            plugin_install.remove(info, trash=move_to_trash)
        except (PluginError, OSError) as exc:
            QMessageBox.warning(self, "Remove plugin", f"Could not remove the plugin: {exc}")
            return
        self.changed = True
        self.reload()

    # --- share ---------------------------------------------------------------
    def _ask_zip_path(self, info: PluginInfo, title: str) -> Path | None:
        start = Path.home() / plugin_install.archive_name(info)
        path, _ = QFileDialog.getSaveFileName(self, title, str(start),
                                              "Plugin archives (*.zip)")
        if not path:
            return None
        return Path(path) if path.lower().endswith(".zip") else Path(path + ".zip")

    def export_selected(self, target: Path | None = None) -> Path | None:
        """Save the selected plugin as a .zip. Returns where, or None."""
        info = self.selected()
        if info is None or info.source == "built-in":
            return None
        target = target or self._ask_zip_path(info, "Save plugin as .zip")
        if target is None:
            return None
        try:
            plugin_install.export(Path(info.path), target)
        except (PluginError, OSError) as exc:
            QMessageBox.warning(self, "Save plugin", f"Could not save the plugin: {exc}")
            return None
        return target

    def submit_selected(self, target: Path | None = None, confirm: bool = True) -> str | None:
        """Save the selected plugin as a .zip and open the submission form in the
        browser, where the .zip is attached. Returns the form's address, or None."""
        title = "Submit to the online list"
        info = self.selected()
        if info is None or info.source == "built-in":
            return None
        if confirm:
            answer = QMessageBox.question(
                self, title,
                f"<p>Offer <b>{html.escape(info.name)}</b> {html.escape(info.version)} "
                "to everyone through <i>Browse online</i>?</p><ol>"
                "<li>Benchloom saves the plugin as a .zip file.</li>"
                "<li>A form opens in your browser, already filled in. You need a free "
                "GitHub account to send it.</li>"
                "<li>Drag the .zip into the form, say which instruments you tried it "
                "with, and send it.</li></ol>"
                "<p>The plugin is reviewed before it is listed; you get the answer on that "
                "page. For a newer version later, submit it the same way.</p>")
            if answer != QMessageBox.StandardButton.Yes:
                return None
        target = self.export_selected(target)
        if target is None:
            return None
        if target.stat().st_size > plugin_index.MAX_SUBMISSION_BYTES:
            QMessageBox.warning(
                self, title,
                f"{target.name} is larger than "
                f"{plugin_index.MAX_SUBMISSION_BYTES // (1024 * 1024)} MB, the most GitHub "
                "takes. Leave out large files the plugin does not need and try again.")
            return None
        url = plugin_index.submission_url(info)
        QDesktopServices.openUrl(QUrl(url))
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.parent)))
        if confirm:
            QMessageBox.information(
                self, title,
                f"<p>The form is open in your browser, and the folder with "
                f"<b>{html.escape(target.name)}</b> is open too.</p>"
                "<p>Drag the file into the form's <i>Plugin file</i> box, fill in the "
                "rest and press <i>Create</i>.</p>"
                f"<p>If no browser opened: <a href=\"{html.escape(url)}\">open the "
                "form</a>.</p>")
        return url

    def browse_online(self) -> None:
        dialog = BrowseDialog(self.registry.found, parent=self)
        dialog.exec()
        changed = dialog.changed
        dialog.deleteLater()
        if changed:
            self.changed = True
            self.reload()

    def open_user_folder(self) -> None:
        folder = user_plugin_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


BROWSE_STATUS = {"new": "", "installed": "Installed", "update": "Update available",
                 "built-in": "Built in"}


class BrowseDialog(QDialog):
    """The online plugin list: what others wrote, with Install and Update."""

    def __init__(self, installed: list[PluginInfo], location: str | None = None,
                 parent=None, fetch=None, read=None):
        super().__init__(parent)
        self.setWindowTitle("Browse plugins")
        self.resize(900, 560)
        self.installed = list(installed)
        self.location = location or plugin_index.index_location()
        self._fetch = fetch or plugin_index.fetch_index
        self._read = read  # how downloads are read; tests pass their own
        self.entries: list[plugin_index.IndexEntry] = []
        self.changed = False

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search by name, instrument or description")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._fill)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Plugin", "Version", "Status"])
        self.tree.setRootIsDecorated(False)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.currentItemChanged.connect(self._show)
        self.details = QTextBrowser()
        self.details.setOpenExternalLinks(True)
        left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.search)
        column.addWidget(self.tree, 1)
        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(self.details)
        splitter.setSizes([420, 480])

        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setOpenExternalLinks(True)
        self.install_button = QPushButton("Install")
        self.install_button.clicked.connect(lambda: self.install_selected())
        self.reload_button = QPushButton("Reload list")
        self.reload_button.clicked.connect(self.load)
        buttons = QHBoxLayout()
        buttons.addWidget(self.install_button)
        buttons.addWidget(self.reload_button)
        buttons.addStretch()
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        buttons.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addWidget(splitter, 1)
        layout.addWidget(self.message)
        layout.addLayout(buttons)
        self.install_button.setEnabled(False)
        self.message.setText("Loading the plugin list…")
        QTimer.singleShot(0, self.load)  # show the window first, then wait for the network

    def load(self) -> bool:
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.entries = self._fetch(self.location)
        except PluginError as exc:
            self.entries = []
            self.message.setText(f"Could not load the plugin list: {html.escape(str(exc))}")
            self._fill()
            return False
        finally:
            QGuiApplication.restoreOverrideCursor()
        self.message.setText(
            f"{len(self.entries)} plugin(s) listed. Plugins are Python code by their "
            "authors; the list checks that you get the listed file, not that it is safe. "
            "Install only plugins you trust." if self.entries else
            "The list has no plugins yet. <a href='https://github.com/criscrafter/benchloom/"
            "tree/main/registry'>Add yours</a>.")
        self._fill()
        return True

    def status(self, entry: plugin_index.IndexEntry) -> str:
        return plugin_index.status(entry, self.installed)

    def _fill(self, *_) -> None:
        current = self.selected()
        words = self.search.text().lower().split()
        self.tree.clear()
        for entry in self.entries:
            text = " ".join([entry.id, entry.name, entry.description, *entry.devices]).lower()
            if not all(word in text for word in words):
                continue
            mark = BROWSE_STATUS[self.status(entry)]
            if not entry.compatible:
                mark = f"Needs Benchloom {entry.benchloom}"
            item = QTreeWidgetItem([entry.name, entry.version, mark])
            item.setData(0, Qt.ItemDataRole.UserRole, entry)
            self.tree.addTopLevelItem(item)
            if current is not None and entry.id == current.id:
                self.tree.setCurrentItem(item)
        if self.tree.currentItem() is None and self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self._show()

    def selected(self) -> plugin_index.IndexEntry | None:
        item = self.tree.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def _show(self, *_) -> None:
        entry = self.selected()
        if entry is None:
            self.details.clear()
            self.install_button.setEnabled(False)
            return
        state = self.status(entry)
        esc = html.escape
        rows = [("Version", entry.version), ("Author", entry.author),
                ("Licence", entry.license), ("Plugin id", entry.id)]
        if entry.benchloom:
            rows.append(("Needs", f"Benchloom {entry.benchloom} or newer"))
        table = "".join(f"<tr><td style='padding-right:12px'><b>{esc(k)}</b></td>"
                        f"<td>{esc(v)}</td></tr>" for k, v in rows if v)
        devices = "".join(f"<li>{esc(d)}</li>" for d in entry.devices)
        link = (f"<p><a href='{esc(entry.homepage, quote=True)}'>{esc(entry.homepage)}</a></p>"
                if entry.homepage.startswith("https://") else "")
        self.details.setHtml(
            f"<h3>{esc(entry.name)}</h3><p>{esc(entry.description)}</p>{link}"
            f"<table>{table}</table>"
            + (f"<p><b>Instruments</b></p><ul>{devices}</ul>" if devices else "")
            + f"<p style='color:gray'>Download: {esc(entry.download)}<br>"
              f"SHA-256: {esc(entry.sha256)}</p>")
        self.install_button.setText({"update": "Update", "installed": "Reinstall"}
                                    .get(state, "Install"))
        self.install_button.setEnabled(entry.compatible and state != "built-in")

    def install_selected(self, confirm: bool = True):
        entry = self.selected()
        if entry is None or not entry.compatible:
            return None
        replace = plugin_install.installed_folder(entry.id) is not None
        if confirm:
            devices = "".join(f"<li>{html.escape(d)}</li>" for d in entry.devices)
            what = "Replace the installed copy with" if replace else "Install"
            answer = QMessageBox.question(
                self, "Install plugin",
                f"<p>{what} <b>{html.escape(entry.name)}</b> {html.escape(entry.version)}"
                f" by {html.escape(entry.author or 'an unnamed author')}?</p><ul>{devices}</ul>"
                f"<p>{html.escape(plugin_install.TRUST_WARNING)}</p>")
            if answer != QMessageBox.StandardButton.Yes:
                return None
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            kwargs = {"read": self._read} if self._read else {}
            info = plugin_index.install(entry, replace=replace, **kwargs)
        except (PluginError, OSError) as exc:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Install plugin", f"Could not install the plugin: {exc}")
            return None
        QGuiApplication.restoreOverrideCursor()
        self.changed = True
        self.installed = [p for p in self.installed if p.path != info.path] + [info]
        self.message.setText(f"Installed {html.escape(info.name)} {html.escape(info.version)}.")
        self._fill()
        return info
