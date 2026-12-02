# Demo power supply (`demo.psu`)

- **Simulated only:** a 20 V / 5 A supply feeding a 10 Ω load, for trying
  Benchloom without hardware. The example project uses it. Its only resource is
  `sim://`.
- **Commands:** `set_voltage` (0 to 20 V), `set_current_limit` (0 to 5 A),
  `set_output`, `measure_voltage`, `measure_current`, plus the common SCPI
  commands. The output is limited by the current limit into the 10 Ω load, and
  readings carry a little noise.
- It is also the reference example in [Writing a plugin](../writing-plugins.md).
