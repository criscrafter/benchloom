# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""Sharing plugins: saving one as a .zip, and the form that submits it to the online list."""
import urllib.parse
import zipfile

import pytest
from test_plugin_manager import make_plugin

from benchloom import plugin_index, plugin_install
from benchloom.cli import main as cli
from benchloom.config import user_plugin_dir
from benchloom.plugin import PluginError


def test_export_makes_a_zip_that_installs(tmp_path):
    folder = make_plugin(tmp_path / "src" / "whatever", "acme", "1.2")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "meter.cpython-312.pyc").write_bytes(b"x")
    (folder / ".git").mkdir()
    (folder / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    (folder / "docs").mkdir()
    (folder / "docs" / "notes.md").write_text("hi", encoding="utf-8")
    (folder / "hardware-log.jsonl").write_text('{"idn": "ACME,1,SN123,1"}\n', encoding="utf-8")

    info = plugin_install.export(folder, tmp_path / "out" / "acme.zip")
    assert info.id == "acme" and info.path == tmp_path / "out" / "acme.zip"
    with zipfile.ZipFile(info.path) as zf:
        # one folder named after the id, whatever the source folder is called; no caches,
        # and not the creator's hardware log (serial numbers, connections)
        assert sorted(zf.namelist()) == ["acme/docs/notes.md", "acme/meter.py",
                                         "acme/plugin.toml"]
    assert not (tmp_path / "out" / "acme.zip.part").exists()
    assert plugin_install.install(info.path).id == "acme"
    assert plugin_install.archive_name(info) == "acme-1.2.zip"


def test_export_refuses_a_broken_plugin(tmp_path):
    folder = make_plugin(tmp_path / "acme")
    (folder / "meter.py").unlink()
    with pytest.raises(PluginError, match="missing meter.py"):
        plugin_install.export(folder, tmp_path / "acme.zip")
    assert not (tmp_path / "acme.zip").exists()


def test_the_submission_form_is_filled_in(tmp_path):
    info = plugin_install.check_plugin(make_plugin(tmp_path / "acme", "acme", "2.0",
                                                   name="Acme & Co"))
    url = plugin_index.submission_url(info)
    base, _, query = url.partition("?")
    assert base == plugin_index.REGISTRY_REPO + "/issues/new"
    fields = dict(urllib.parse.parse_qsl(query))
    assert fields["template"] == "plugin-submission.yml"
    assert fields["title"] == "Acme & Co 2.0"
    assert fields["plugin-id"] == "acme" and fields["version"] == "2.0"
    assert "devices" not in fields  # the registry reads them from plugin.toml
    assert plugin_index.DEFAULT_INDEX.startswith(
        "https://raw.githubusercontent.com/criscrafter/Benchloom-Plugin-Registry/main/")


def test_cli_export_and_submit(tmp_path, monkeypatch, capsys):
    plugin_install.install(make_plugin(tmp_path / "acme", "acme", "1.0"))
    monkeypatch.chdir(tmp_path)
    assert cli(["plugins", "export", "acme"]) == 0
    assert (tmp_path / "acme-1.0.zip").is_file()
    assert cli(["plugins", "submit", "acme", "--to", str(tmp_path / "out")]) == 0
    out = capsys.readouterr().out
    assert (tmp_path / "out" / "acme-1.0.zip").is_file()
    assert plugin_index.REGISTRY_REPO + "/issues/new?template=plugin-submission.yml" in out
    # a folder works too, and built-in plugins are not exported
    other = make_plugin(tmp_path / "other", "other", "3.1")
    assert cli(["plugins", "export", str(other), "--to", str(tmp_path / "o.zip")]) == 0
    assert plugin_install.peek(tmp_path / "o.zip").version == "3.1"
    assert cli(["plugins", "export", "hp"]) != 0
    assert "built-in" in capsys.readouterr().err


@pytest.fixture
def app():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_share_button(app, tmp_path, monkeypatch):
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QMessageBox

    from benchloom.gui.plugins import PluginManagerDialog

    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: pytest.fail(str(a)))
    plugin_install.install(make_plugin(tmp_path / "acme", "acme", "1.0"))
    dialog = PluginManagerDialog()
    dialog.tree.setCurrentItem(dialog.item_for("hp"))
    assert not dialog.share_button.isEnabled()  # built-in
    assert dialog.export_selected(tmp_path / "x.zip") is None
    dialog.tree.setCurrentItem(dialog.item_for("acme"))
    assert dialog.share_button.isEnabled()
    assert [a.text() for a in dialog.share_button.menu().actions()] == [
        "Save as .zip…", "Submit to the online list…"]

    saved = dialog.export_selected(tmp_path / "saved.zip")
    assert saved == tmp_path / "saved.zip" and plugin_install.peek(saved).id == "acme"
    assert opened == []

    url = dialog.submit_selected(tmp_path / "submit" / "acme-1.0.zip", confirm=False)
    assert url == plugin_index.submission_url(plugin_install.peek(saved))
    assert opened[0].toEncoded().data().decode() == url
    assert opened[1].toLocalFile().rstrip("/").endswith("submit")  # the folder to drag from
    assert (user_plugin_dir() / "acme").is_dir()  # sharing leaves the plugin installed
    dialog.deleteLater()
