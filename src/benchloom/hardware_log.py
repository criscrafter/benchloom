# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
"""Trying a plugin's commands on an instrument, and the log of every try.

The plugin creator runs one command at a time on a real connection (or on the
simulator). :class:`Recorder` notes what went over the wire, :class:`TryOut`
holds the open connection and runs commands, and every try is appended to
``hardware-log.jsonl`` in the plugin's folder: one JSON object per line with the
time, the connection, the instrument's identity, the command and its values,
what was sent and received, the result, and whether it worked.

From the log, :func:`suggest_tested` words the plugin's ``tested`` field.
"""

from __future__ import annotations

import json
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .plugin import CommandError, Device, PluginError, read_manifest
from .transports import Transport, TransportError, open_transport

LOG_NAME = "hardware-log.jsonl"


def show_bytes(data: bytes, encoding: str = "latin-1") -> str:
    """Bytes for people: text with line ends shown (``*IDN?\\n``), or hex when they
    are not text."""
    printable = all(32 <= b < 127 or b in (9, 10, 13) for b in data)
    if data and printable:
        text = data.decode(encoding)
        return text.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    return "hex " + data.hex(" ").upper() if data else "(nothing)"


class Recorder:
    """Notes the bytes a transport sends and receives, by wrapping its methods on the
    instance. Calls made from inside another recorded call are not noted twice."""

    def __init__(self, transport: Transport):
        self.transport = transport
        self.traffic: list[tuple[str, bytes]] = []  # ("sent" | "received", data)
        self._depth = 0
        self._originals = {}
        for name in ("write_raw", "read_raw", "read_until", "read_some"):
            original = getattr(transport, name)
            self._originals[name] = original
            setattr(transport, name, self._wrap(name, original))

    def _wrap(self, name: str, original):
        direction = "sent" if name == "write_raw" else "received"

        def recorded(*args):
            self._depth += 1
            try:
                result = original(*args)
            finally:
                self._depth -= 1
            if self._depth == 0:
                data = args[0] if direction == "sent" else result
                self.traffic.append((direction, bytes(data or b"")))
            return result

        return recorded

    def take(self) -> list[tuple[str, bytes]]:
        """The traffic since the last call."""
        traffic, self.traffic = self.traffic, []
        return traffic

    def detach(self) -> None:
        for name, original in self._originals.items():
            setattr(self.transport, name, original)


@dataclass
class Attempt:
    """One try of one command."""

    command: str
    args: list
    resource: str
    sent: list[str] = field(default_factory=list)
    received: list[str] = field(default_factory=list)
    result: Any = None
    ok: bool = False
    error: str = ""
    idn: str = ""
    time: str = ""
    seconds: float = 0.0

    def entry(self) -> dict:
        """As a line of the log."""
        return {"time": self.time, "resource": self.resource, "idn": self.idn,
                "command": self.command, "args": self.args, "sent": self.sent,
                "received": self.received, "result": _jsonable(self.result),
                "ok": self.ok, "error": self.error, "seconds": round(self.seconds, 3)}


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return repr(value)


def _complete(cmd: dict) -> bool:
    """Has the command what it needs to be sent: a message, or a register."""
    message = (cmd.get("write") or cmd.get("query") or "").strip()
    return bool(message) or cmd.get("register") is not None


def _load(draft: dict, keep, files: dict | None = None, model: str = "") -> Any:
    """The device spec of a copy of ``draft`` with only the commands ``keep`` accepts
    and no on_close, read the way Benchloom reads plugins, with its driver and
    simulator loaded. ``files`` are the plugin's other files (its Python code);
    ``model`` the id of one of its ``[[device.model]]`` entries."""
    from . import plugin_creator as pc
    draft = json.loads(json.dumps(draft))  # a copy
    device = pc.device_of(draft)
    device["command"] = [c for c in device.get("command", []) if keep(c)]
    device.pop("on_close", None)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / (draft["plugin"].get("id") or "draft")
        pc.write(draft, folder, files)
        try:
            devices = read_manifest(folder).devices
            spec = next((d for d in devices if d.id.split(".", 1)[-1] == model), devices[0])
            # loaded while the folder is there: Python code is imported from it
            try:
                spec.load_driver()
            except PluginError as exc:
                raise PluginError(str(exc).split(": ", 2)[-1]) from None
            spec.load_simulator()
            return spec
        except PluginError as exc:
            raise PluginError(pc._short(str(exc), folder)) from None


def driver_for(draft: dict, command: str, files: dict | None = None,
               model: str = "") -> type[Device]:
    """A driver with just the data command ``command`` of the draft (and its Python
    commands), so one command can be tried while others are still unfinished."""
    return _load(draft, lambda c: c.get("name") == command, files, model).load_driver()


def simulator_for(draft: dict, files: dict | None = None, model: str = "") -> type | None:
    """The simulator of the draft, knowing its complete commands."""
    return _load(draft, _complete, files, model).load_simulator()


class TryOut:
    """An open connection to try commands on. Not thread-safe: one call at a time.

    ``files`` are the plugin's other files (its Python code), ``model`` the id of the
    model to try when the device has ``[[device.model]]`` entries.
    """

    def __init__(self, resource: str, draft: dict, files: dict | None = None,
                 model: str = ""):
        self.resource = resource.strip()
        self.files = files
        self.model = model
        self.simulated = self.resource.startswith("sim://")
        simulator = simulator_for(draft, files, model) if self.simulated else None
        self.transport = open_transport(self.resource, simulator)
        self.recorder = Recorder(self.transport)
        self.idn = ""
        self.state: dict = {}  # what the driver's connect() set up, for every try

    @staticmethod
    def _settings(draft: dict) -> dict:
        from . import plugin_creator as pc
        return {s["name"]: s["default"] for s in pc.device_of(draft).get("setting", [])
                if s.get("name") and "default" in s}

    def identify(self, draft: dict) -> Attempt:
        """Ask a SCPI instrument who it is (``*IDN?``); others are not asked."""
        from . import plugin_creator as pc
        attempt = self._attempt("*IDN?", [])
        if pc.device_of(draft).get("protocol") != "scpi":
            attempt.ok, attempt.error = True, "not asked: not a SCPI instrument"
            return attempt
        start = time.monotonic()
        try:
            self.idn = self.transport.query("*IDN?").strip()
            attempt.result, attempt.ok = self.idn, True
        except Exception as exc:  # noqa: BLE001 - any failure is shown and logged
            attempt.error = _message(exc)
        attempt.idn = self.idn
        return self._finish(attempt, start)

    def connect_driver(self, draft: dict) -> Attempt | None:
        """Run a Python driver's connect(), as when a test starts; None for a plugin
        without Python. What it sets up is kept for the tries that follow."""
        from . import plugin_creator as pc
        if not pc.device_of(draft).get("driver"):
            return None
        attempt = self._attempt("connect", [])
        start = time.monotonic()
        try:
            device = driver_for(draft, "", self.files, self.model)(
                self.transport, self._settings(draft))
            device.connect()
            self.state = {k: v for k, v in vars(device).items()
                          if k not in ("transport", "settings")}
            attempt.ok = True
        except Exception as exc:  # noqa: BLE001 - any failure is shown and logged
            attempt.error = _message(exc)
        return self._finish(attempt, start)

    def run(self, draft: dict, command: str, args: list) -> Attempt:
        """Run one command of the draft with ``args``, as a script would."""
        attempt = self._attempt(command, args)
        start = time.monotonic()
        try:
            driver = driver_for(draft, command, self.files, self.model)
            device = driver(self.transport, self._settings(draft))
            vars(device).update(self.state)
            attempt.result = device.call(command, *args)
            attempt.ok = True
        except Exception as exc:  # noqa: BLE001 - any failure is shown and logged
            attempt.error = _message(exc)
        return self._finish(attempt, start)

    def run_on_close(self, draft: dict) -> Attempt | None:
        """Run the draft's on_close command, as at the end of a test; None if it has
        none."""
        from . import plugin_creator as pc
        on_close = pc.device_of(draft).get("on_close") or {}
        if not on_close.get("command"):
            return None
        return self.run(draft, on_close["command"], list(on_close.get("args", [])))

    def close(self) -> None:
        self.recorder.detach()
        try:
            self.transport.close()
        except Exception:  # noqa: BLE001 - closing a broken connection
            pass

    def _attempt(self, command: str, args: list) -> Attempt:
        self.recorder.take()
        return Attempt(command, list(args), self.resource, idn=self.idn,
                       time=time.strftime("%Y-%m-%dT%H:%M:%S"))

    def _finish(self, attempt: Attempt, start: float) -> Attempt:
        attempt.seconds = time.monotonic() - start
        encoding = getattr(self.transport, "encoding", "latin-1")
        for direction, data in self.recorder.take():
            (attempt.sent if direction == "sent" else attempt.received).append(
                show_bytes(data, encoding))
        return attempt


def _message(exc: Exception) -> str:
    if isinstance(exc, (CommandError, PluginError, TransportError)):
        return str(exc)
    if isinstance(exc, TimeoutError):
        return f"no reply in time ({exc})" if str(exc) else "no reply in time"
    return f"{type(exc).__name__}: {exc}"


# --- the log file ---------------------------------------------------------------------

def append(folder: Path, entries: list[dict]) -> None:
    if not entries:
        return
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / LOG_NAME).open("a", encoding="utf-8") as log:
        for entry in entries:
            log.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read(folder: Path) -> list[dict]:
    """The entries of a plugin's log; lines that cannot be read are skipped."""
    path = folder / LOG_NAME
    entries = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def suggest_tested(entries: list[dict], commands: list[str]) -> str:
    """The ``tested`` field the log supports, for the user to confirm.

    Only tries on a real connection count, not on the simulator. A command counts
    as tried when it worked at least once.
    """
    real = [e for e in entries if not str(e.get("resource", "")).startswith("sim://")]
    worked = {e.get("command") for e in real if e.get("ok")}
    tried = [c for c in commands if c in worked]
    missing = [c for c in commands if c not in worked]
    idns = sorted({str(e.get("idn")) for e in real if e.get("idn")})
    on = f" on {', '.join(idns)}" if idns else ""
    if not tried:
        return "no: not tried on an instrument yet"
    if not missing:
        return f"yes: every command worked{on}"
    return (f"partly: {', '.join(tried)} worked{on}; not tried yet: {', '.join(missing)}")
