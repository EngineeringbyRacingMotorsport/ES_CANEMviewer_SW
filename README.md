# Storage/Transmission Packet

- Arbitration ID
    - LEB128 Encoded Unsigned Integral
        - Max Value: 0x1FFF_FFFF
- Timestamp
    - LEB128 Encoded Unsigned Integral
        - Max Value: 0xFFFFFFFF
- Length
    - 8 Bit Unsigned Integral
- Data
    - Max length: 8 bytes

Min Packet Size: 1 + 1 + 1 + 0 = 3
Max Packet Size: 5 + 5 + 1 + 8 = 19

# Live CAN

Frames are read from a USB-CAN adapter through [python-can](https://python-can.readthedocs.io)
by `CanBusReceiver` (`src/can.py`). To check the connection, run `just live`
(or `./tasks.sh live`, `.\tasks.ps1 live`):

```
just live --list                                  # connected adapters
just live --message BMS_Status                    # only adapter, show a message
just live --interface vector --channel 0 --bitrate 500000 --save drive.sqlite
```

Without `--bitrate`, Vector adapters keep the bitrate they have, so the
channel can be shared with CANalyzer while it's open; PCAN adapters default to
500 kbit/s. The saved file can be
opened with `just plot`, which also opens CANalyzer (`.blf`, `.asc`), PCAN-View
(`.trc`) and candump (`.log`) logs.

| OS      | Vector VN1610                                                                         | PCAN-USB                                                    |
| ------- | ------------------------------------------------------------------------------------- | ----------------------------------------------------------- |
| Windows | `--interface vector --channel 0`, with the Vector XL Driver Library installed (1)     | `--interface pcan --channel PCAN_USBBUS1`, with PCAN-Basic  |
| macOS   | Not supported by Vector                                                               | `--interface pcan --channel PCAN_USBBUS1`, with PCBUSB (2)  |
| Linux   | Not supported by Vector                                                               | `--interface socketcan --channel can0` (3)                  |

1. The channel is the one assigned to the application in Vector Hardware
   Config, which is CANalyzer's by default.
2. The PCBUSB library from [mac-can.com](https://www.mac-can.com).
3. The kernel driver is built in; bring the interface up first with
   `sudo ip link set can0 up type can bitrate 500000`.

# OK, warning and error values

Configuració > Editar fitxers sets which values of each signal are OK, a warning
or an error in each phase (INIT, PRE, TS, R2D). They colour Traffic light and the
gauges in Gràfics. Signals with a few values have a row for each one; the others,
conditions such as `> 60 i < 300`, which together must cover every value.
In the list, Ctrl+C copies the rules of a signal and Ctrl+V pastes them to all
those selected.

They are saved in the signals JSON in use, so commit it to share them. In the
packaged app they stay in that copy. `python -m tools.dbc_to_json` keeps them.

# Building the .exe

After `just venv`, run `just build` (or `./tasks.sh build`, `.\tasks.ps1 build`).
It leaves the app in `dist/CANEMviewer.zip`, which runs without Python: unzip it
and open `CANEMviewer.exe`, keeping it next to its `_internal` folder. The
signals JSONs in the project's folder go inside, so build it again when they
change. PyInstaller builds only for the OS it runs on.
