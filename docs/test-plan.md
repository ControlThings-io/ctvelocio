# Hardware and cross-platform test plan

Goal: find out whether ctvelocio works on real PLCs from Linux, Windows, and macOS, fix
what does not, and correct `protocol.md` wherever a real PLC disagrees with it.

## Machines

| | Linux laptop | Windows laptop | Mac |
|---|---|---|---|
| System | Aurora (Fedora 45), x86-64 | Windows 11, x86-64 | macOS 15.8, arm64 |
| Access | Local | SSH, standard user | SSH, standard user |
| PLC seen on 2026-12-26 | No | Yes, `COM3` | No |
| Already there | uv, podman, tshark, usbmon access | Git, vBuilder 1.9.0.0, Wireshark | Git, Python 3.9 |
| To install (no admin needed) | Mono, in a container | uv, Python | uv, Python |

## Rules

- Each stage must pass on a PLC before the next one starts on it.
- Record the starting state of each PLC first: `info`, `status`, `checksum`, `tags`, `time`,
  `ip`, `errors`. Restore the clock and IP address afterwards.
- Before `erase` or `program`, that PLC must be cleared for overwriting. ctvelocio cannot
  back up a program.
- If a PLC stops answering, stop testing it. Nobody is there to turn it off and on.
- Save every command, its output, and the raw bytes. On Linux also capture with usbmon.

## Stages

### 0. Without a PLC

| Test | Linux | Windows | Mac |
|---|:-:|:-:|:-:|
| Install from a clean copy; `ctvelocio --help` | x | x | x |
| Unit tests | x | x | x |
| Python 3.11 and the newest version | x | x | x |
| Replay the replies in the two 2023 firmware captures through the parser | x | | |
| Dissector tests with `tshark` | x | x | |
| Compile a `.vio` project under Mono, in a Debian or Ubuntu container | x | | |
| Clear error when `.vio` is not supported on this system | | x | x |

### 1. Read only

`devices`, `connect` with and without a device, `info`, `status`, `checksum`, `errors`,
`callstack`, `breakpoints`, `tags`, `subroutine tags`, `tag count`, `read` for each type,
`time`, `ip`, `datalog 0`, `send F3`, `close`.

Also: connect twice, connect to a missing port, a port held by another program, 500 `status`
requests in a row (errors and response time), and reconnecting after `close`.
On Linux, check whether ModemManager holds the port just after it appears.

### 2. Run state and settings that can be restored

- `stop`, `start`, `restart`, and the aliases; confirm each with `status`.
- `mode debug`, `set breakpoints`, `step into`, `step out`, `step over`, `clear breakpoints`,
  `mode run`. This should reveal the unknown layout of the breakpoint reply.
- `set time` and `set ip`, then restore both.

### 3. Outputs

`output 1` to `6` and `all`, on and off, plus `write bit`. Read each one back with
`read bit`. The program may overwrite an output on its next scan, so repeat while stopped.

### 4. Replace the program

- `program` with a `.vCompiled` file from each system; check the checksum and tag names.
- `program` with a `.vio` project from Linux.
- Compare ctvelocio's compiled output with vBuilder's own for the same project.
- `erase`, then `status`, `tags`, and `program` again.
- A project for the wrong model must be refused with the PLC unchanged.

### 5. Firmware: only if approved, on one PLC, last

Reinstall the version already on it, from Linux, while capturing. If it fails, retry once
with `--retry`, then stop.

### Not tested

- An interrupted firmware update. Assume that it ruins the PLC.
- `calibrate`: the old calibration cannot be read, so it could not be restored.
- Terminal UI by eye: only a scripted start, one command, and exit on each system.
- Q1000 and expansion modules, unless one is connected.

## Results, 2026-12-26

Three Ace 11 PLCs with firmware 4.04, one on each computer.

| Stage | Linux | Windows | Mac |
|---|---|---|---|
| Install, unit tests on Python 3.11 and 3.14 | Pass | Pass | Pass |
| Read-only commands | Pass | Pass | Pass |
| 500 `status` requests, then 20 reconnects | No failures, 1.4 ms each | No failures, 49 ms each | No failures, 1.7 ms each |
| Port already in use | Refused | Refused | Refused |
| Start, stop, restart, debug mode, breakpoints, steps, clock | Pass | Pass | Pass |
| `ip`, `set ip` | The Ace 11 refuses them | `ip` refused | The Ace 11 refuses them |
| `output`, `write bit` | Depends on the program | `output 3 on` worked with the factory program | Accepted, no effect in most states |
| Load four `.vCompiled` programs, checksums | Pass | Pass | Pass |
| `erase`, then load again | Pass | Pass | Pass |
| Load `.vio` projects | Pass | Clear error, unit test only | Clear error |
| Project for another model is refused | Pass | | |
| Compiled output compared with vBuilder's | Identical for four projects | | |
| Interactive screen | Pass | Not tested | Pass |
| `firmware`, 4.04 to 4.03 | Pass, 11 s, with `--retry ace` from a waiting bootloader | | Pass, 13 s |
| `firmware`, 4.03 over itself, program running | Pass, 13 s | Pass, 88 s | |

Every firmware update sent the same 1651 records as vBuilder's own update on the Windows PLC
that day, and none was refused. This was checked in USB captures on Linux, and in a log of
requests and replies on Windows and macOS. ModemManager was stopped for the Linux updates.

### Open

- Why `output` and `write bit` have no effect with some programs, although the PLC accepts
  them.
- `firmware` on other models, and with any version except 4.03.
- Whether ModemManager disturbs an update on Linux. At a plug-in it took 4 s to decide that
  the PLC is not a modem.
- Whether the rule from `ctvelocio sysconfig` keeps ModemManager away from a real PLC. The
  command was tested in a container, and `udevadm verify` accepts the rule.
- `calibrate`, data logs, error entries, a live fault, subroutine tags (`0B`), Q1000,
  Branch, and expansion modules.
- ctui drops backslashes that are not in quotes, which affects Windows paths.
- Requests take about 49 ms on Windows, so a firmware update takes 88 s there. vBuilder needs
  about 1 ms per request on the same computer. The check for leftover input in
  `protocol.exchange` causes 16 ms, because Windows rounds its 1 ms wait up. The rest is in
  serialx's reads; a shorter `inter_byte_timeout` does not help.
