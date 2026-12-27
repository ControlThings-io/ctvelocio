# ControlThings Velocio

`ctvelocio` controls and programs Velocio PLCs over USB: start, stop,
restart, and load a `.vio` project. It has an interactive terminal UI and a
command-line interface, both built with
[ctui](https://github.com/ControlThings-io/ctui).

Tested on the Ace 11 with firmware 4.04, from Linux, Windows, and macOS. Firmware updates
were tested from Linux only. Other models and expansion modules have not been tried on real
hardware, so test on a PLC that is not controlling anything first.

## Install

```bash
uv tool install .            # or: python -m pip install .
sudo usermod -aG dialout $USER   # Linux only: serial port access; log in again after
ctvelocio sysconfig              # Linux only: keeps ModemManager away from the PLC
```

On Linux, ModemManager checks new serial ports for modems and can send data to a PLC.
`sysconfig` shows a udev rule that prevents this, asks, and installs it with `sudo`. Until
then, ctvelocio warns at startup if ModemManager is running. To undo it, delete
`/etc/udev/rules.d/70-ctvelocio.rules`.

### To load `.vio` projects (Linux only)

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
| `info` | Show model, firmware version, and the program's file name |
| `status` | Show running, stopped, or fault |
| `start` | Start the program |
| `stop` or `pause` | Stop the program |
| `restart` or `reset` | Restart the program |
| `program FILE` | Erase the PLC, load the file, and start it |
| `erase` | Stop the program and erase it |
| `firmware FILE.vbl` | Install Velocio firmware; read the warning below |
| `close` | Disconnect |

Debugging:

| Command | Action |
|---------|--------|
| `mode debug` or `mode run` | Enter or leave debug mode |
| `step into`, `step out`, `step over` | Step through the program |
| `set breakpoints 3,7` | Replace all breakpoints (six at most) |
| `clear breakpoints` | Remove all breakpoints |
| `breakpoints` | List the breakpoints |
| `callstack` | Show the rung and object at each level |
| `errors` | Show the error and warning log |
| `checksum` | Show the program's checksum |

Tags and outputs:

| Command | Action |
|---------|--------|
| `tags`, `subroutine tags` | List tags, with what `read` needs for each |
| `tag count` | Show the number of global tags |
| `read TYPE INDEX [MASK]` | Read one value by its place in memory |
| `output 1 on` | Turn an Ace 11 output on or off (`1` to `6`, or `all`) |
| `write bit INDEX MASK on` | Turn on or off bits at any index |

`output` and `write bit` report that the PLC accepted the request. With some programs it
then changes nothing, so check with `read bit`.

Settings and data:

| Command | Action |
|---------|--------|
| `time` | Show the PLC's clock |
| `set time [DATE TIME]` | Set the clock, by default to this computer's time |
| `ip`, `set ip ADDRESS` | Show or set the IP address |
| `datalog LOG [RECORD or all]` | Show a data log's setup or its records |
| `calibrate CHANNELS CELSIUS first` | Calibrate thermocouples; repeat with `second` |
| `send OPCODE [DATA]` | Send any other command in hex and show the raw reply |

On Windows, put quotes around paths or use forward slashes, because a backslash outside
quotes is dropped: `program 'C:\plc\test.vCompiled'`.

Most commands take a module number at the end, such as `status 1`. Use `help COMMAND` for
details.

`program` compiles the project and checks that the PLC is the model the project was made
for before it changes anything. Keep the project's other files (`.viof`, `.viofs`, and so
on) in the same directory. It also accepts a `.vCompiled` file exported by vBuilder, which
needs no Mono or vBuilder, but then the model is not checked.

Commands that erase, calibrate, or update firmware ask first. From the shell, add `confirm`
to approve them:

```bash
ctvelocio -c connect -c 'program SimpleElevator.vio confirm' -c status
```

### Firmware

`firmware` installs a `.vbl` file from velocio.net on an Ace or Branch. It checks the whole
file and identifies the PLC before it erases anything.

It takes about 12 seconds. The program stays on the PLC but is stopped, so run `start`
afterwards.

> **This can ruin a PLC.** It has installed firmware 4.03 on one Ace 11, from Linux. No other
> model, version, or system has been tried, and it is not known whether a PLC recovers from
> an interrupted update.

On Linux, run `ctvelocio sysconfig` first, because the PLC's port reappears just before the
erase and ModemManager would check it then. Its effect on an update has not been tested.

## Protocol

- [Quick reference](docs/protocol-quickref.md)
- [Full description](docs/protocol.md)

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
