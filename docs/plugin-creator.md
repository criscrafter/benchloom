# Creating a plugin in the GUI

The plugin creator makes a plugin for an instrument without writing Python: you
type the messages from the instrument's manual into forms, try each command on
the instrument, and save. It can also copy any plugin, built-in ones too, so you
can change it.

It is in **Plugins**:

- **New plugin…** starts an empty plugin.
- **Edit…** opens a plugin you made or copied (plugins in the user plugin
  folder with one device).
- **Copy…** copies one device of any plugin into a plugin of your own and opens
  it. Built-in plugins cannot be changed themselves; copy them instead.

A plugin made in the creator is plain `plugin.toml` (see
[Commands without Python](writing-plugins.md#commands-without-python)), so it
can always be opened in the creator again.

## 1  Basics

**Plugin:** its name, id (lower-case letters, digits and `_`, such as `acme`),
manufacturer, version and description.

**Device:** the instrument.

- **Kind:** power supply, load, meter, counter, generator and so on. It decides
  which ready-made commands are offered and whether a Safety command is needed.
- **Protocol:** how the instrument is talked to:
  - **SCPI (text, with error check):** text commands such as `VOLT 5` and
    `MEAS:VOLT?`; after each setting the instrument is asked `SYST:ERR?`, so a
    refused command is an error in your test, not a silent mistake.
  - **Lines of text:** other text commands, over serial, GPIB or TCP.
  - **Binary frames:** messages as bytes (hex), with fields for the values and
    a checksum.
  - **Modbus RTU registers:** as on many cheap supplies and loads.
- **Connections:** the transports it works with (serial, GPIB through an
  adapter, VISA, TCP, the simulator), the **Default connection** and the
  **Name in a project** (`psu`, `load`).
- **Settings of the device:** values the user sets per project, such as a bus
  address or a baud rate.
- **Tried on hardware:** what the plugin was tried on. **Suggest from the log**
  words it from the hardware log (see [Try it](#try-it)).

## 2  Commands

Each command becomes a Lua function (`psu:set_voltage(5)`), a node in visual
tests and an entry in the Devices panel.

- **Add ready-made** offers the usual commands for the kind of device, for a
  power supply `set_voltage`, `set_current`, `set_output`, `measure_voltage`
  and more. You fill in the messages from the manual.
- **Add own** adds a command of your own.

Per command:

- **Message:** what is sent, with the values in braces, such as
  `VOLT {volts:.3f}`. **How to write it** shows the syntax for the protocol.
- **Kind:** a setting that only sends, or a query that reads a reply.
- **Reply looks like** and **Result:** how the reply is read: a number, text,
  on/off, or a pattern.
- **Values the command takes:** each value's type, unit, and minimum and
  maximum or choices. Benchloom refuses values outside them before anything is
  sent, so give the limits of the instrument (or less).
- **Simulator answers:** what the built-in simulator replies, so the plugin
  can be tried without the instrument.

## 3  Safety

Power supplies, loads and generators need a command that makes them safe when
a test ends, normally the one that switches the output off, and the value to
give it (`off`). It runs after every test: at the end, after an error and after
**Stop**. A plugin of these kinds cannot be saved without it.

## Try it

The **Try it** box on the Commands page runs the selected command on the
instrument:

1. Enter the connection, such as `prologix://COM17/11` for an instrument at
   GPIB address 11 behind an AR488 adapter, or `sim://` for the simulator.
   For a device with several models, choose the model too: its limits apply.
2. **Connect**.
3. Select a command, type its values (`5`, or `5, 0.1` for two) and press
   **Run**.

The box shows what was sent, the raw reply and the value read from it. Every
try goes into `hardware-log.jsonl` in the plugin's folder (for a new plugin,
once it is saved), with the time, the connection, the instrument's `*IDN?`
reply, what was sent and received, and whether it worked. **Disconnect** runs
the Safety command.

The log stays on your PC: **Share** leaves it out of the .zip, as it holds your
instruments' serial numbers.

## Copying a plugin

**Copy…** asks for the device to copy (all its models come along), a name and
an id, then opens the copy. Nothing is written until you save it.

On the way, simple Python commands become form commands, such as
`self.send(f"VOLT {volts:.4f}")` or `return self.ask_number("MEAS:VOLT?")`, but
only where the result behaves exactly like the original. The other commands are
marked **(Python)** in the list:

- their description, unit and value limits are still changed in the form;
- **Show in the code** opens their code on the **4  Code** page, where the
  plugin's Python files can be edited.

## Saving

**Check** lists what is missing or doubtful; **Save** checks too. Errors (a
missing message or Safety command, an invalid id) must be fixed; warnings (a
value without limits) can be saved anyway. The plugin is saved in the user
plugin folder and can be used in projects at once.

## Sharing

In **Plugins**, select the plugin and choose **Share**:

- **Save as .zip** makes one file to give to others; they install it with
  **Install from .zip**.
- **Submit to the online list** offers it to everyone through **Browse
  online**; see [the plugin registry](plugin-registry.md).
