# ControlThings Velocio

`ctvelocio` controls and programs Velocio PLCs from Linux over USB: start, stop,
restart, and load a `.vio` project. It has an interactive terminal UI and a
command-line interface, both built with
[ctui](https://github.com/ControlThings-io/ctui).

> **Not yet tested on a real PLC.** It has been tested only against a simulated one.
> Try it first on a PLC that is not controlling anything.

## Install

```bash
uv tool install .            # or: python -m pip install .
sudo usermod -aG dialout $USER   # access to the serial port; log in again after
```

### To load `.vio` projects

A `.vio` file is source code, and only Velocio's vBuilder can compile it. ctvelocio runs
vBuilder's compiler for you, without its window, so it needs Mono and your own copy of
`vBuilder.exe`:

```bash
sudo apt install mono-complete xvfb xauth cabextract msitools
```

Download the vBuilder installer from velocio.net and take out the program:

```bash
unzip vbuilder-installer.zip
cabextract vbuilder-installer.exe
msiextract Setup1.msi
mkdir -p ~/.local/share/ctvelocio
cp "$(find . -name vBuilder.exe)" ~/.local/share/ctvelocio/
```

To keep it elsewhere, set `CTVELOCIO_VBUILDER` or use `--vbuilder PATH`. Version 1.9.0.0
is supported.

## Use

```text
ctvelocio> connect
ctvelocio> info
ctvelocio> stop
ctvelocio> start
ctvelocio> restart
ctvelocio> program ~/projects/elevator/SimpleElevator.vio
```

| Command | Action |
|---------|--------|
| `devices` | List serial ports and mark Velocio PLCs |
| `connect [DEVICE]` | Connect; finds the PLC if no device is given |
| `info` | Show model and firmware version |
| `status` | Show running, stopped, or fault |
| `start` | Start the program |
| `stop` or `pause` | Stop the program |
| `restart` or `reset` | Restart the program |
| `program FILE` | Erase the PLC, load the file, and start it |
| `close` | Disconnect |

`program` compiles the project and checks that the PLC is the model the project was made
for before it changes anything. Keep the project's other files (`.viof`, `.viofs`, and so
on) in the same directory. It also accepts a `.vCompiled` file exported by vBuilder, which
needs no Mono or vBuilder, but then the model is not checked.

From the shell, add `confirm` to approve programming:

```bash
ctvelocio -c connect -c 'program SimpleElevator.vio confirm' -c status
```

## Protocol

- [Quick reference](docs/protocol-quickref.md)
- [Full description](docs/protocol.md)

Firmware updates are described there but are not in the tool yet.

## Wireshark dissector

[wireshark/velocio.lua](wireshark/velocio.lua) decodes this protocol in USB captures from
usbmon (Linux) and USBPcap (Windows). It needs no setup beyond copying it to the personal
Lua plugin folder, listed in Wireshark under **Help > About Wireshark > Folders**. To try
it once without installing:

```bash
wireshark -X lua_script:wireshark/velocio.lua
```

The same filters work on both systems:

| Filter | Shows |
|--------|-------|
| `velocio` | All Velocio traffic |
| `velocio.opcode == 0xf1` | Start, stop, step, and restart |
| `velocio.control == 2` | Stop requests |
| `velocio.status == 0x15` | Refused requests |
| `velocio.is_reply == 0` | Requests only |

Without the dissector the bytes are in `usb.capdata`, or, in Wireshark 4.4 and later, in
`usbcom.data.in_payload` and `usbcom.data.out_payload` if the capture includes the PLC's USB
descriptors. Linux captures usually lack them unless the PLC was plugged in while capturing.

Wireshark does not load Lua scripts when it runs as root.

## Tests

```bash
python -m unittest discover -s tests
```

Set `CTVELOCIO_VBUILDER` and `CTVELOCIO_TEST_VIO` (an Ace 22 project) to include a real
compile. The Wireshark tests need `tshark` and do not run as root.

## Previous version

The original scripts are in the git history, last present in commit `5f923bb`.

## License

GPLv3 or later. See [LICENSE](LICENSE).
