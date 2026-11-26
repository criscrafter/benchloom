"""The instrument table on the docs site (docs/INSTRUMENTS.md) against the plugins.

Every built-in device type has a row, the row's "Tried on hardware" badge says what
the device's ``tested`` line in plugin.toml says, and its link leads to a page.
"""

import re
from pathlib import Path

from benchloom.plugin import BUILTIN_PLUGIN_DIR, PluginRegistry

DOCS = Path(__file__).resolve().parent.parent / "docs"
ROW = re.compile(r"^\| \[[^\]]+\]\(([^)]+)\) \|.*?\| `([\w.]+)` \|.*"
                 r'<span class="bl-tested (\w+)">', re.M)


def _rows() -> dict[str, tuple[str, str]]:
    text = (DOCS / "INSTRUMENTS.md").read_text(encoding="utf-8")
    return {dev: (link, status) for link, dev, status in ROW.findall(text)}


def _devices():
    registry = PluginRegistry([(BUILTIN_PLUGIN_DIR, "built-in")])
    return [d for p in registry.plugins.values() for d in p.devices]


def test_every_device_has_a_row_with_its_tested_status():
    rows = _rows()
    devices = _devices()
    assert devices
    for dev in devices:
        assert dev.id in rows, f"{dev.id} is missing from the table in docs/INSTRUMENTS.md"
        assert rows[dev.id][1] == dev.tested_status, (
            f"{dev.id}: the table says {rows[dev.id][1]!r}, plugin.toml {dev.tested_status!r}")
    assert set(rows) == {d.id for d in devices}, "the table lists a device no plugin has"


def test_every_row_links_to_a_page():
    for dev, (link, _) in _rows().items():
        assert (DOCS / link).is_file(), f"{dev}: {link} does not exist"
