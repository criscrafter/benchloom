# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Friedrich-Christer Rosenthal
import math

import pytest

from benchloom.engine import open_device
from benchloom.plugin import CommandError, PluginRegistry
from benchloom.plugins.hantek.dso5000p import (
    LAYOUT_FILE, TIMEBASES, frame, parse_layout, split_frames,
)
from benchloom.project import DeviceConfig
from benchloom.transports import (
    PrologixTransport, TransportError, UsbBulkTransport, UsbTmcTransport, open_transport,
)

REGISTRY = PluginRegistry.default()


def open_sim(device_id, **settings):
    device = open_device(REGISTRY, DeviceConfig("dev", device_id, "sim://", settings))
    return device, device.transport


# --- HP 53131A ------------------------------------------------------------------------
def test_53131a_measures_every_function():
    counter, sim = open_sim("hp.53131a")
    assert counter.idn().startswith("HEWLETT-PACKARD,53131A")
    assert counter.measure_frequency() == pytest.approx(10e6, rel=1e-6)
    assert counter.measure_frequency(2) == pytest.approx(1e3, rel=1e-6)
    assert counter.measure_period() == pytest.approx(1e-7, rel=1e-6)
    assert counter.measure_ratio() == pytest.approx(1e4)
    assert counter.measure_duty_cycle() == pytest.approx(0.5)
    assert counter.measure_peak_to_peak() == pytest.approx(1.0)
    assert counter.measure_totalize(0.5) == pytest.approx(5e6)


def test_53131a_sends_the_gate_time_and_input_settings():
    counter, sim = open_sim("hp.53131a")
    sent = []
    original = sim.write
    sim.write = lambda text: (sent.append(text), original(text))
    counter.set_gate_time(1)
    counter.measure_frequency(2)
    assert sent[:4] == [":CONF:FREQ (@2)", ":FREQ:ARM:STAR:SOUR IMM",
                        ":FREQ:ARM:STOP:SOUR TIM", ":FREQ:ARM:STOP:TIM 1.000"]
    assert ":READ?" in sent
    counter.set_coupling(1, "DC")
    counter.set_impedance(2, "50")
    counter.set_attenuation(1, "10")
    counter.set_trigger_level(1, 12.5)  # allowed with x10 attenuation
    counter.set_trigger_slope(2, "falling")
    assert sim.inputs[1]["COUP"] == "DC" and sim.inputs[1]["LEV"] == 12.5
    assert sim.inputs[2]["IMP"] == 50 and sim.inputs[2]["SLOP"] == "NEG"
    counter.set_attenuation(1, "1")
    with pytest.raises(CommandError, match="-222"):
        counter.set_trigger_level(1, 12.5)  # ±5.125 V at x1


def test_53131a_clears_the_counter_when_no_signal_arrives():
    counter, sim = open_sim("hp.53131a")
    cleared = []
    sim.device_clear = lambda: cleared.append(True)
    with pytest.raises(CommandError, match="no reading on channel 3"):
        counter.measure_frequency(3)  # nothing on the RF input
    assert cleared == [True]
    assert sim.timeout == counter.base_timeout  # the long read timeout is undone


def test_53131a_measures_again_after_a_missing_signal():
    counter, sim = open_sim("hp.53131a")
    with pytest.raises(CommandError, match="no reading on channel 3"):
        counter.measure_frequency(3)  # the device clear leaves -230 in the queue
    assert counter.measure_frequency(1) == pytest.approx(10e6, rel=1e-6)


def test_53131a_sends_trigger_settings_again_after_configure():
    counter, sim = open_sim("hp.53131a")
    sent = []
    original = sim.write
    sim.write = lambda text: (sent.append(text), original(text))
    counter.set_trigger_level(2, 1.5)
    counter.set_trigger_slope(2, "falling")
    counter.measure_frequency(2)  # :CONF resets level and slope, as on the counter
    assert sent[sent.index(":CONF:FREQ (@2)") + 1:][:2] == [":EVEN2:LEV 1.500",
                                                            ":EVEN2:SLOP NEG"]
    assert sim.inputs[2]["LEV"] == 1.5 and sim.inputs[2]["SLOP"] == "NEG"
    sent.clear()
    counter.measure_frequency(1)  # channel 1 is still on auto trigger
    assert not any(text.startswith(":EVEN") for text in sent)
    counter.measure_time_interval()  # uses both channels
    assert ":EVEN2:LEV 1.500" in sent
    sent.clear()
    counter.measure_pulse_width()  # keeps the counter's own 50 % levels
    assert not any(text.startswith(":EVEN") for text in sent)
    counter.set_auto_trigger(2)
    counter.set_trigger_slope(2, "rising")
    sent.clear()
    counter.measure_frequency(2)
    assert not any(text.startswith(":EVEN") for text in sent)


# --- Hantek DSO5000P ------------------------------------------------------------------
def test_hantek_framing():
    data = frame(0x01)
    assert data == bytes([0x53, 2, 0, 1, (0x53 + 2 + 1) & 0xFF])
    buffer = bytearray(b"\x00junk" + frame(0x80, b"PB") + frame(0x81, b"x" * 300)[:50])
    assert split_frames(buffer) == [(0x80, b"PB")]  # noise skipped, partial frame kept
    assert len(buffer) == 50
    broken = bytearray(frame(0x80, b"PB"))
    broken[-1] ^= 1
    assert split_frames(broken) == []


def test_hantek_layout_is_208_bytes():
    fields = parse_layout(LAYOUT_FILE.read_text(encoding="ascii"))
    assert sum(size for _, _, size in fields) == 208
    assert fields[0] == ("VERT-CH1-DISP", 0, 1)
    assert TIMEBASES[0] == 2e-9 and TIMEBASES[15] == pytest.approx(200e-6)
    assert TIMEBASES[31] == pytest.approx(40)


def test_hantek_reads_and_scales_waveforms():
    scope, sim = open_sim("hantek.dso5000p")
    wave = scope.read_waveform(1)
    assert len(wave["volts"]) == 3200
    assert max(wave["volts"]) == pytest.approx(1.0, abs=0.02)  # 1 V peak at 500 mV/div
    assert wave["time"][1] - wave["time"][0] == pytest.approx(200e-6 * 16 / 3200)
    assert scope.measure_vpp(1) == pytest.approx(2.0, abs=0.04)
    assert scope.measure_vrms(1) == pytest.approx(1 / math.sqrt(2), abs=0.03)
    assert scope.measure_frequency() == pytest.approx(1000)
    with pytest.raises(CommandError, match="no waveform for CH2"):
        scope.read_waveform(2)  # channel off


def test_hantek_settings_and_keys():
    scope, sim = open_sim("hantek.dso5000p")
    scope.set_probe(1, "10")
    scope.set_volts_per_div(1, 5)  # 500 mV on the scope x 10 probe
    scope.set_trigger("CH1", "falling")
    scope.set_trigger_level(2.5)  # half a division at 5 V/div
    values = scope.settings_block()
    assert values["VERT-CH1-VB"] == 8 and values["VERT-CH1-PROBE"] == 1
    assert values["TRIG-EDGE-SLOPE"] == 1 and values["TRIG-VPOS"] == 12
    scope.set_timebase(2e-3)
    assert scope.get_timebase() == pytest.approx(2e-3)
    with pytest.raises(CommandError, match="nearest are 0.0008 or 0.002"):
        scope.set_timebase(1e-3)
    scope.stop()
    assert scope.get_trigger_state() == "stop"
    with pytest.raises(CommandError, match="stopped scope"):
        scope.read_waveform(1)
    scope.run()
    assert scope.get_trigger_state() != "stop"


def test_hantek_never_sends_risky_commands():
    scope, sim = open_sim("hantek.dso5000p")
    with pytest.raises(CommandError, match="untested settings: ACQURIE-STORE-DEPTH"):
        scope._change(**{"ACQURIE-STORE-DEPTH": 2})
    with pytest.raises(CommandError, match="untested settings: HORIZ-TB"):
        scope._change(**{"HORIZ-TB": 3})  # stored but not applied by the scope
    scope.set_channel(2, True)
    scope.set_coupling(1, "AC")
    scope.set_timebase(8e-4)
    scope.autoset()
    scope.read_waveform(1)
    assert {marker for marker, _ in sim.requests} == {0x53}  # never the debug protocol
    assert {cmd for _, cmd in sim.requests} <= {0x00, 0x01, 0x02, 0x10, 0x11, 0x13}


# --- transports -----------------------------------------------------------------------
def test_usb_resources_parse():
    with pytest.raises(TransportError, match="03EB:2065 not found"):
        open_transport("usbgpib://")
    tmc = UsbTmcTransport("03eb:2065/GPIB_22_ABC")
    assert (tmc.vid, tmc.pid, tmc.serial) == (0x03EB, 0x2065, "GPIB_22_ABC")
    bulk = UsbBulkTransport("049F:505A")
    assert (bulk.vid, bulk.pid) == (0x049F, 0x505A)
    with pytest.raises(TransportError, match="must look like"):
        UsbTmcTransport("UsbGpib")


class FakeUsbTmc:
    """Stands in for python-usbtmc's Instrument: one reply per read_raw()."""

    def __init__(self, replies):
        self.replies, self.written, self.pulses, self.cleared = list(replies), [], 0, 0

    def read_raw(self):
        if not self.replies:
            raise OSError("[Errno 10060] Operation timed out")
        return self.replies.pop(0)

    def write_raw(self, data):
        self.written.append(data)

    def write(self, text):
        self.written.append(text)

    def read(self):
        return self.read_raw().decode()

    def pulse(self):
        self.pulses += 1

    def clear(self):
        self.cleared += 1


def test_usbtmc_reads_whole_messages_and_talks_to_the_adapter():
    tmc = UsbTmcTransport("03EB:2065")
    tmc._instrument = FakeUsbTmc([b"+1.23456E+0\r\n", b"AB", b"CD\n", b"2.4\n"])
    assert tmc.query("F1") == "+1.23456E+0"  # one message, no termination needed
    assert tmc.read_raw(3) == b"ABC" and tmc.read_until(b"\n") == b"D\n"
    assert tmc.adapter_command("!ver?") == "2.4"
    assert tmc._instrument.pulses == 1  # '!' commands need the indicator pulse first
    with pytest.raises(TimeoutError):
        tmc.read()
    tmc.device_clear()
    assert tmc._instrument.cleared == 1


def test_prologix_device_clear():
    gpib = PrologixTransport("COM99", 23)
    sent = []
    gpib._serial = type("S", (), {"write": lambda self, data: sent.append(data)})()
    gpib.device_clear()
    assert sent == [b"++clr\n"]


class FakeAdapter:
    """A Prologix-style adapter on a serial port: answers ++ver after `silent` tries."""

    def __init__(self, version, silent=0):
        self.version, self.silent, self.sent = version, silent, []

    def write(self, data):
        self.sent.append(data.decode().strip())

    def reset_input_buffer(self):
        pass

    def read_until(self, term):
        if self.sent[-1] != "++ver":
            return b""
        if self.silent:  # e.g. a Nano still in its bootloader after the port opened
            self.silent -= 1
            return b""
        return self.version.encode() + b"\r\n" if self.version else b""

    def close(self):
        pass


def open_prologix(monkeypatch, adapter, timeout=2.0):
    from benchloom.transports import SerialTransport

    monkeypatch.setattr(SerialTransport, "open", lambda self: setattr(self, "_serial", adapter))
    gpib = PrologixTransport("COM99", 11, timeout=timeout)
    gpib.open()
    return gpib


def read_timeouts(adapter):
    return [s for s in adapter.sent if s.startswith("++read_tmo_ms")]


def test_prologix_sets_the_adapters_read_timeout(monkeypatch):
    # the adapter keeps whatever read timeout the last program set, so it is set here
    ar488 = FakeAdapter("AR488 GPIB controller, ver. 0.53.46, 22/05/2026")
    gpib = open_prologix(monkeypatch, ar488)
    assert gpib.adapter_version.startswith("AR488") and gpib.max_read_ms == 32000
    assert "++addr 11" in ar488.sent and read_timeouts(ar488) == ["++read_tmo_ms 2000"]
    gpib.set_timeout(12.5)  # e.g. the 53131A with a long gate time
    gpib.set_timeout(100)
    assert read_timeouts(ar488)[1:] == ["++read_tmo_ms 12500", "++read_tmo_ms 32000"]

    prologix = FakeAdapter("Prologix GPIB-USB Controller version 6.101")
    gpib = open_prologix(monkeypatch, prologix, timeout=5)
    assert gpib.max_read_ms == 3000 and read_timeouts(prologix) == ["++read_tmo_ms 3000"]


def test_prologix_reads_up_to_the_line_feed_for_instruments_without_eoi(monkeypatch):
    ar488 = FakeAdapter("AR488 GPIB controller, ver. 0.53.46, 22/05/2026")
    gpib = open_prologix(monkeypatch, ar488)
    assert "++eoi 1" in ar488.sent and gpib.read_end == "eoi"
    ar488.sent.clear()
    gpib.read_to_line_end()  # the AR488 reads up to EOI while ++eoi is on
    assert ar488.sent == ["++eoi 0"]
    ar488.sent.clear()
    with pytest.raises(TimeoutError):
        gpib.read()
    assert ar488.sent == ["++read 10"]
    assert PrologixTransport("COM99", 4, read_end="lf").read_end == "lf"
    with pytest.raises(TransportError, match="read_end must be eoi or lf"):
        open_transport("prologix://COM99/4?read_end=cr")


def test_prologix_waits_for_a_restarting_adapter_and_names_a_missing_one(monkeypatch):
    nano = FakeAdapter("AR488 GPIB controller, ver. 0.53.46", silent=2)
    assert open_prologix(monkeypatch, nano).adapter_version.startswith("AR488")
    assert nano.sent.count("++ver") == 3
    with pytest.raises(TransportError, match="no Prologix or AR488 adapter answers on COM99"):
        open_prologix(monkeypatch, FakeAdapter(""))


def test_visa_device_clear_falls_back_to_usbtmc_requests_on_pyvisa_py():
    # pyvisa-py has no device clear for USB instruments; the transport then sends
    # USBTMC INITIATE_CLEAR and CHECK_CLEAR_STATUS itself (seen on a 34410A).
    from types import SimpleNamespace

    from benchloom.transports import VisaTransport

    requests, halts = [], []
    status = iter([[0x02, 0], [0x01, 0]])  # pending once, then done

    class Device:
        def ctrl_transfer(self, kind, request, value, index, length, timeout):
            requests.append((kind, request, index))
            return [0x01] if request == 5 else next(status)

    tmc = SimpleNamespace(usb_dev=Device(), usb_intf=SimpleNamespace(bInterfaceNumber=0),
                          usb_send_ep=SimpleNamespace(clear_halt=lambda: halts.append(1)))

    class Instrument:
        session = 7
        visalib = SimpleNamespace(sessions={7: SimpleNamespace(interface=tmc)})

        def clear(self):
            raise RuntimeError("VI_ERROR_NSUP_OPER")

    transport = VisaTransport("USB0::0x0957::0x0607::MY1::INSTR")
    transport._instrument = Instrument()
    transport.device_clear()
    assert requests == [(0xA1, 5, 0), (0xA1, 6, 0), (0xA1, 6, 0)] and halts == [1]

    Instrument.visalib = SimpleNamespace(sessions={})  # a vendor VISA: nothing to fall back on
    with pytest.raises(TransportError, match="cannot send a device clear"):
        transport.device_clear()


def test_tcp_device_clear_opens_a_new_connection_and_sends_at_once():
    # A raw socket has no device clear; a new connection ended a 34410A's reading.
    import socket
    import threading

    from benchloom.transports import TcpTransport

    server = socket.create_server(("127.0.0.1", 0))
    accepted = []

    def serve():
        for _ in range(2):
            connection, _ = server.accept()
            accepted.append(connection)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    transport = open_transport(f"tcp://127.0.0.1:{server.getsockname()[1]}")
    assert isinstance(transport, TcpTransport)
    assert transport._socket.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
    first = transport._socket
    transport._buffer = b"stale reply\n"
    transport.device_clear()
    thread.join(5)
    assert len(accepted) == 2 and transport._socket is not first
    assert transport._buffer == b"" and first.fileno() == -1  # the old one is closed
    transport.write("*IDN?")
    assert accepted[1].recv(100) == b"*IDN?\n"
    transport.close()
    for connection in accepted:
        connection.close()
    server.close()
