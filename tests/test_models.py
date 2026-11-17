# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""Model variants: one driver, several models with their own limits."""

import pytest

from benchloom import CommandError, Device, Param, command, model_variant
from benchloom.plugin import PluginError, read_manifest

DRIVER = '''
from benchloom import Device, Param, command

class Psu(Device):
    MODELS = {"P10": {"max_volts": 10.0}, "P20": {"max_volts": 20.0}}
    model = "P10"

    @command("Set the voltage, up to {max_volts:g} V ({model})",
             params={"volts": Param(unit="V", min=0, max="max_volts")})
    def set_voltage(self, volts: float) -> None:
        self.volts = volts
'''

MANIFEST = '''
[plugin]
id = "acme"

[[device]]
driver = "psu:Psu"
category = "psu"
description = "A {rating} supply."

[[device.setting]]
name = "check_errors"
type = "bool"
default = true

[[device.model]]
id = "p10"
model = "P10"
name = "ACME P10"
rating = "10 V"

[[device.model]]
id = "p20"
model = "P20"
name = "ACME P20"
rating = "20 V"
tested = "no: written from the manual"

[device.model.discovery]
idn = "P20"
'''


def _plugin(tmp_path, manifest=MANIFEST):
    folder = tmp_path / "acme"
    folder.mkdir()
    (folder / "plugin.toml").write_text(manifest, encoding="utf-8")
    (folder / "psu.py").write_text(DRIVER, encoding="utf-8")
    return read_manifest(folder)


def test_each_model_is_a_device_with_the_shared_entry_below_it(tmp_path):
    info = _plugin(tmp_path)
    p10, p20 = info.devices
    assert (p10.id, p10.name, p10.model) == ("acme.p10", "ACME P10", "P10")
    assert (p20.id, p20.name, p20.model) == ("acme.p20", "ACME P20", "P20")
    assert p10.description == "A 10 V supply." and p20.description == "A 20 V supply."
    assert p10.category == p20.category == "psu"
    assert p10.settings == p20.settings and p10.settings[0].name == "check_errors"
    assert p10.tested == "" and p20.tested_status == "no"
    assert p10.discovery is None and p20.discovery.idn == "P20"


def test_each_model_has_its_own_limits_and_texts(tmp_path):
    p10, p20 = _plugin(tmp_path).devices
    for spec, limit in ((p10, 10), (p20, 20)):
        cls = spec.load_driver()
        info = cls.commands()["set_voltage"]
        assert info.params[0].max == limit
        assert info.doc == f"Set the voltage, up to {limit} V ({spec.model})"
        device = cls(transport=None)
        assert device.ratings == {"max_volts": float(limit)}
        device.call("set_voltage", limit)
        with pytest.raises(CommandError, match=f"above the maximum of {limit} V"):
            device.call("set_voltage", limit + 1)
    assert p20.load_driver() is p20.load_driver()  # one class per model
    assert p10.load_driver().__name__ == "Psu"  # the class's own model needs no subclass


def test_a_manifest_without_models_is_one_device_as_before(tmp_path):
    info = _plugin(tmp_path, '[plugin]\nid = "acme"\n[[device]]\nid = "p"\ndriver = "psu:Psu"\n'
                             'description = "Uses {braces} as it likes."\n')
    (spec,) = info.devices
    assert spec.id == "acme.p" and spec.model == ""
    assert spec.description == "Uses {braces} as it likes."
    assert spec.load_driver().commands()["set_voltage"].params[0].max == 10


@pytest.mark.parametrize("model, problem", [
    ('id = "x"\nname = "X"', "'model' is missing"),
    ('id = "x"\nmodel = "P30"', "has no model 'P30'.*P10, P20"),
])
def test_model_mistakes_are_reported(tmp_path, model, problem):
    manifest = ('[plugin]\nid = "acme"\n[[device]]\ndriver = "psu:Psu"\n'
                f"[[device.model]]\n{model}\n")
    with pytest.raises(PluginError, match=problem):
        _plugin(tmp_path, manifest).devices[0].load_driver()


def test_a_description_needing_a_missing_model_key_is_refused(tmp_path):
    manifest = MANIFEST.replace('rating = "20 V"\n', "")
    with pytest.raises(PluginError, match="description needs 'rating'"):
        _plugin(tmp_path, manifest)


def test_a_named_limit_needs_a_model():
    class NoModel(Device):
        @command(params={"volts": Param(max="max_volts")})
        def set_voltage(self, volts: float) -> None:
            pass

    with pytest.raises(PluginError, match="names a model rating"):
        NoModel.commands()
    with pytest.raises(PluginError, match="no model 'X'"):
        model_variant(NoModel, "X")
