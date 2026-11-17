# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""HP 6645A DC power supply (120 V, 1.5 A, 200 W), and a simulator for it.

The 664xA supplies take the same SCPI commands as the 665xA (Agilent programming
guide for the 664xA, 665xA, 667xA, 668xA and 669xA supplies, part no. 5964-8269), so
this driver is the 6655A's with the 6645A's limits: Table 3-1 of that guide, the same
as Table 2-3 of the Keysight service manual for the 654xA, 655xA, 664xA and 665xA
supplies (p. 13).
"""

from __future__ import annotations

from benchloom import Param, command

from .hp6655a import HP6655A, HP6655ASim

MAX_VOLTS = 122.85  # programmable maximum (Table 3-1)
MAX_AMPS = 1.535
MAX_OVP = 132.0
RST_AMPS = 0.006  # *RST current (Table 3-1)


class HP6645A(HP6655A):
    FAMILY = "664"

    @command("Set the output voltage", params={"volts": Param(unit="V", min=0, max=MAX_VOLTS)})
    def set_voltage(self, volts: float) -> None:
        super().set_voltage(volts)

    @command("Set the current limit", params={"amps": Param(unit="A", min=0, max=MAX_AMPS)})
    def set_current(self, amps: float) -> None:
        super().set_current(amps)

    @command("Set the over-voltage protection level",
             params={"volts": Param(unit="V", min=0, max=MAX_OVP)})
    def set_ovp(self, volts: float) -> None:
        super().set_ovp(volts)

    @command("Set the voltage that the next trigger applies",
             params={"volts": Param(unit="V", min=0, max=MAX_VOLTS)})
    def set_triggered_voltage(self, volts: float) -> None:
        super().set_triggered_voltage(volts)

    @command("Set the current limit that the next trigger applies",
             params={"amps": Param(unit="A", min=0, max=MAX_AMPS)})
    def set_triggered_current(self, amps: float) -> None:
        super().set_triggered_current(amps)


class HP6645ASim(HP6655ASim):
    """A 6645A feeding a 100 Ω resistor."""

    identity = "HEWLETT-PACKARD,6645A,0,fA.02.02sA.01.06pA.02.01"  # as on the bench
    LOAD_OHMS = 100.0
    MAX_VOLTS, MAX_AMPS, MAX_OVP = MAX_VOLTS, MAX_AMPS, MAX_OVP
    RST_AMPS = RST_AMPS
