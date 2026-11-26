# Kunkin KP184 electronic load (`kunkin.kp184`)

- **Connection:** the RS-232 or RS-485 port, through a USB serial adapter.
  `resource = "serial://COM5?baud=9600"`; 9600 baud, 8N1 is the factory setting.
- **Device settings** (fields in the Add device dialog): Modbus address (set on
  the load, 1 by default); CRC high byte first (only if commands get no reply on
  newer firmware; some 2020+ firmware is reported to swap the CRC bytes); leave
  the input on after a test. The driver waits 0.5 s for a reply; another wait,
  such as `timeout = 1.0`, can be added to the device entry by hand.
- **RS-485:** use a USB-RS485 adapter on the load's A/B terminals. The protocol
  is the same as on RS-232.
    - **Several loads on one adapter:** give each load its own address on its
      front panel. In Benchloom, add one device per load with the same port and
      baud rate and that load's address. Benchloom opens the port once and the
      loads share it.
    - **Echoing adapters:** some adapters hear their own transmission and pass it
      back before the reply. The driver recognises and skips that echo, so no
      setting is needed.
    - **Wiring:** the KP184's RS485A goes to the adapter's **+** terminal (T/R+,
      D+) and RS485B to **−**. Kunkin labels the lines the opposite way to the
      TIA-485 standard. With A and B swapped the load stays silent, and the
      adapter's RX/TX lamp may stay lit while idle.
    - **Tried on hardware:** a single KP184 through an FTDI USB-RS485 adapter, at
      9600 baud and address 1 (the factory settings), loading a 27.8 V bench
      supply up to 9.4 A and 250 W. A read takes about 90 ms. That adapter does
      not echo. Several loads on one bus and an echoing adapter are tested only
      against simulated loads so far.
- **Commands:** `set_input`, `set_mode` (CV, CC, CR, CW), setpoints per mode,
  `constant_current(amps)` and friends that set mode and value in one step,
  `measure_voltage`, `measure_current`, `measure_power` (computed as V × I),
  `read_raw_register` / `write_raw_register` for anything else.
- **Protocol source:** the open-source drivers
  [tuxmike/KP184](https://github.com/tuxmike/KP184) and
  [markmerz/kunkin-kp184-py](https://github.com/markmerz/kunkin-kp184-py), which
  are based on the EEVblog thread "Serial to usb on Kunkin KP184 electronic load".
  Kunkin's register numbering in its own manual is written for the KP182 family.
- **Not covered:** dynamic test, battery test, compare mode. Those registers are
  reported as unreliable.
- **Tried on hardware:** a KP184 through a CH340 USB-RS232 adapter (9600 baud,
  address 1, normal CRC order), loading a 22.37 V bench supply up to 6 A and
  about 130 W. Covered:
    - all four modes, setpoints and input on/off;
    - Lua test runs, including switching off at the end and on Stop.

  | Mode | Result |
  |---|---|
  | CC, 0.5 to 6 A | within 2 mA |
  | CR, 4 to 10 Ω | within 0.4 % (3.9 % at 100 Ω, i.e. 0.22 A) |
  | CW, 20 to 100 W | within 1 % |
  | CV below the supply voltage | holds the setpoint within a few mV |

- **Timing:** a read takes about 80 ms and a setting about 130 ms. The load
  refreshes its readings about every 0.23 s, so after changing a setpoint or
  switching the input, wait about 0.6 s before measuring. Readings taken sooner
  still show the old value.
- **Found on hardware:**
    - A write is acknowledged with 8 bytes: address, 0x06, register, low 16 bits of
      the value, CRC.
    - Once the load has received a write, bit 28 is set in its status registers;
      the driver ignores it.
    - Writing the undocumented mode values 4 to 7 is accepted and can leave the
      load in its battery test (display shows Ah). While that is active, CV is
      acknowledged but not taken. `set_mode` reads the mode back and reports this.
- **CH340 adapters on Windows** refuse to reopen a port with the settings it was
  last closed with. Benchloom works around it, so no setting is needed.
