# Plugin Creator – plan

Working plan for the branch `feature/plugin-creator`. Fold the result into
`docs/PLAN.md` and the user docs when the branch is merged, then delete this
file.

Goal: a full GUI to create, copy and change plugins, and to try every command
on real hardware with a log of what was sent and received.

**Key decision:** commands made in the GUI are stored as data in
`plugin.toml` and run by built-in drivers, so a plugin made in the creator can
always be opened and edited in it again. Commands that are Python code stay
Python code (see phase 4).

## Phase 1 – Commands as data (no GUI yet)

- A `[[device.command]]` entry in `plugin.toml`: name, description, what to
  send (`write = "VOLT {volts:.3f}"`) or ask (`query = "MEAS:VOLT?"`), how to
  read the reply (number, text, on/off, regex), unit, and per value the type,
  unit, min/max or choices.
- One built-in driver per kind of message: SCPI (with the `SYST:ERR?` check),
  plain text lines (serial/TCP/GPIB), binary (hex bytes with fields and a
  checksum), Modbus registers.
- A simple simulator that works without extra setup: a setting is stored and a
  query returns it.
- Mixed plugins: data commands can run on top of a Python driver class; the
  class keeps its Python methods, and data commands add new commands or
  replace existing ones.

## Phase 2 – The creator window ("Plugins → New plugin…")

1. **Basics:** id, name, manufacturer, version, description, kind of device,
   transports, default resource, settings (such as a bus address).
2. **Commands:** ready-made commands for the chosen kind (for a power supply
   e.g. `set_voltage`, `set_current_limit`, `set_output`, `measure_voltage`)
   or the user's own. Per command: message, reply format, units, allowed
   ranges. Each field shows an example of the syntax for the chosen protocol.
3. **Safety:** for power supplies, loads and generators the command that
   switches the output off when a test ends. This step cannot be skipped.

## Phase 3 – Testing on hardware, with a log

- Choose a resource (COM port, AR488/GPIB address, TCP), press **Run** next
  to a command: the window shows what was sent, the raw reply, and the value
  read from it.
- Every attempt goes into `hardware-log.jsonl` in the plugin folder: time,
  resource, `*IDN?` reply, sent, received, result, OK or error.
- From the log the creator suggests the `tested` field (`yes` /
  `partly: …`); the user confirms it before it is saved.
- Works for data commands and Python commands alike (both go through
  `Device.call`).

## Phase 4 – Copying any plugin, built-in ones included

- **Copy:** the plugin folder is copied under a new id and becomes the user's
  plugin.
- **Basics and settings:** `plugin.toml` is fully editable.
- **Simple Python commands** (a single `self.send(f"…")`, `self.write(…)`,
  `return self.ask_number("…")`, `return self.ask("…")` and the like) are
  turned into data commands on copy and are then fully editable in the forms.
- **All other Python commands** are shown as "Python code":
  - their decorator details (description, unit, ranges, choices) are still
    edited in the form and written back into the `@command(...)` decorator,
    changing only the decorator and keeping the rest of the file as it is
    (`libcst`);
  - their code opens in a code editor tab inside the creator (building on the
    Lua editor).
- Nothing is turned into data unless the conversion is exact; anything
  uncertain stays Python code.

Done, with these choices (`benchloom/plugin_copy.py`):

- One device is copied (with all its models) into a plugin of its own; the copy
  is written only when it is saved in the creator.
- The decorator is rewritten with the standard library's `ast` (positions of the
  decorator), not `libcst`: no new dependency, and the rest of the file stays
  byte for byte.
- `self.ask(...)` is not converted: its reply is not stripped, a data command's
  is. Each conversion is checked by comparing the command's metadata and the
  lines it sends on a test connection with the original's.
- Python drivers run their `connect()` when the Try box connects; a model is
  chosen there for devices with models.

## Phase 5 – Finishing

- Check before saving: every value has a range, output-off is set for
  sources, every command was tried on hardware or is marked untested.
- Save, install, or zip for sharing.
- Tests for each phase; a "Creating a plugin in the GUI" page in the docs.

## Not included for now

- Writing new Python code from the forms.
- Complex replies such as waveform blocks; these stay Python commands.
