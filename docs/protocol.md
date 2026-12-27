# Velocio PLC protocol

The USB protocol that Velocio's vBuilder uses with Ace, Branch, and Q1000
("Raptor") PLCs. For the short version, see
[protocol-quickref.md](protocol-quickref.md).

## Where this comes from

These details were read from the decompiled code of `vBuilder.exe` (version
1.9.0.0, a .NET program, decompiled with ILSpy). This is not Velocio documentation,
and it is not a clean-room description. Names in `code style` such as
`processReceivedData()` are methods in vBuilder's `Form1` class unless noted.

| Evidence | Applies to |
|----------|------------|
| Read from vBuilder's code | Everything, unless a section says otherwise |
| Also checked against real files | `.vCompiled` output for four Velocio tutorial projects; the v4.03 `.vbl` firmware file |
| Reported by ControlThings from earlier work with a PLC | The use of `AC` (§5.6) |
| Captured from vBuilder and an Ace 11 in 2023 and 2026 | The replies during a firmware update (§8) |
| Tested with this tool on three Ace 11 PLCs, in December 2026 | Installing firmware 4.03 (§8), over 4.04 and over itself |
| Tested with this tool on three Ace 11 PLCs, firmware 4.04, in December 2026 | §5.1 to §5.3, reading values, tag names, breakpoints, call stack, clock, erasing and programming (§6). Writing bits gave mixed results; see §5.5 |

---

## 1. Link

| Property | Value |
|----------|-------|
| Connection | USB CDC-ACM virtual serial port |
| USB VID:PID | `1CBE:0002` |
| Port name | `/dev/ttyACM0` on Linux |
| Settings | 115200 baud, 8 data bits, no parity, 1 stop bit, no handshake |

The baud rate normally has no effect on a USB CDC port. The old ctvelocio script
used 9600; vBuilder uses 115200.

vBuilder also has code for the same frames over TCP, port 1025. It is switched off in
the released program, so it is not covered here.

## 2. Frames

Requests and replies share one layout:

| Offset | Size | Field | Notes |
|-------:|-----:|-------|-------|
| 0 | 1 | Magic | Always `56` ("V") |
| 1 | 2 | Routing | Which module; `FFFF` is the main CPU |
| 3 | 1 | Zero | vBuilder forces this to `00` |
| 4 | 1 | Length | Whole frame, including the magic byte |
| 5 | 1 | Opcode | The reply repeats it |
| 6 | … | Payload | In a reply, offset 6 is the status and data starts at 7 |

vBuilder never checks the length in a reply, so do not depend on it alone. The bootloader
uses a different header; see §8.3.

### 2.1 Byte order

- 16-bit fields are big-endian.
- 32-bit values **sent** to the PLC (integers, floats, and the program checksum) go
  low word first, each word big-endian. `0x11223344` is sent as `33 44 11 22`.
- The checksum reply (`F7`) uses that same order.
- 32-bit tag values in a Read Data (`10`) reply are plain big-endian.
- Clock values (`91`, `92`) are plain big-endian.

### 2.2 Routing

Ace and Branch (`getRoutingUInt16()`):

| Module | Routing (hex) | Module | Routing (hex) |
|-------:|:-------------:|-------:|:-------------:|
| 0 (CPU)| `0xFFFF`      | 8      | `0x001F`      |
| 1      | `0x0FFF`      | 9      | `0x010F`      |
| 2      | `0x1FFF`      | 10     | `0x011F`      |
| 3      | `0x00FF`      | 11     | `0x100F`      |
| 4      | `0x01FF`      | 12     | `0x101F`      |
| 5      | `0x10FF`      | 13     | `0x110F`      |
| 6      | `0x11FF`      | 14     | `0x111F`      |
| 7      | `0x000F`      |        |               |

Q1000 (Raptor): module 0 is `FFFF`; modules 1 to 5 are `0000` to `0004`.

## 3. Replies, timing, and retries

| Offset 6 | Meaning |
|----------|---------|
| `06` | Accepted (ACK) |
| `15` | Refused (NAK) |

vBuilder sends one request and waits for the reply before the next. It waits about
500 ms, or 2500 ms for `AA`, `F9`, and `FA`, then sends the request again. After
three or more tries it pauses for 3 s and carries on. A refused request is also
sent again. It ignores received data that does not begin with `56`.

An Ace 11 answers most requests in about 1 to 2 ms. After malformed requests, one was seen
to send the same refusal again and again until it got its next request, so limit how much
old input you discard before sending.

## 4. Opcodes

Names are vBuilder's own. *Italic* names are ours, for opcodes that vBuilder uses but
does not name. "Used" means that vBuilder's code sends it and this document describes it.

| Opcode | Name | Used |
|:------:|------|------|
| `01` | Write Rung | §6 |
| `03` / `04` | Object Data Association Write / Read | |
| `06` | Start Subroutine | §6 |
| `08` | Define Subroutine Tags | §6 |
| `09` / `0A` | Write / Read Tagname | §5.6, §6 |
| `0B` | Read Subroutine Tag Definition | §5.6 |
| `0C` / `0D` | Write / Read Subroutine Data Pointers | §6 |
| `0E` / `0F` | Write / Read Subroutine Data Association | |
| `10` | Read Data | §5.4 |
| `11` | Write Data | §5.5 |
| `12` | Define IO Association | §6 |
| `13` | Read Module Definition | |
| `14` | Read Module Definition (the one vBuilder sends) | §5.3 |
| `20` / `21` | Write / Read Module Configuration | |
| `30` / `31` | Write / Read Object Data Interface | |
| `40` | *Read error log* | §5.7 |
| `50` | *Write input debounce times* | §6 |
| `90` | Define Modbus Association | §6 |
| `91` / `92` | *Set / read real-time clock* | §5.8 |
| `93` | *Define data log* | §6 |
| `94` / `95` | *Read data log setup / record* | §5.10 |
| `98` | *Define CAN association* | §6 |
| `A0` / `A1` / `A2` | Request Remote Data Link / Request Data Push / Push Data | |
| `A7` / `A8` | Define Remote Device IP Address / Remote Data Association | |
| `AA` | Erase Program Memory | §6 |
| `AB` | General Program Data Write | §6 |
| `AC` | General Program Data Read | Not sent by vBuilder; §5.6 |
| `AD` | *Write port configuration* | §6 |
| `BB` | *General program data write, Raptor expansion* | |
| `C9` | Calibration | |
| `CA` | *Run calibration* | §5.8 |
| `E0` / `E1` | Read Module General Definition / Port Definition | |
| `E2` / `E3` | Write Module Name / Definition | |
| `F0` | Set PAC Mode | §5.1 |
| `F1` | PAC Control | §5.1 |
| `F3` | Read Status | §5.2 |
| `F4` | Set/Clear/Read Breakpoints | §5.7 |
| `F5` | Read Call Stack | §5.7 |
| `F6` / `F7` | *Write / read program checksum* | §6 |
| `F8` | Read Number of Global Tagnames | Not sent by vBuilder; §5.6 |
| `F9` | Activate Boot Loader | §8 |
| `FA` | Erase Master Code Memory | §8 |
| `FB` | Write Master Program Data | §8 |
| `FC` | Start Application Program | §8 |
| `FD` | Program Checksum Verify | §8 |
| `FE` | Set/Read IP Address | §5.8 |
| `FF` | *First firmware record* (vBuilder's name: "(used)") | §8 |

## 5. Commands

Offsets in replies count from the start of the frame.

### 5.1 Start, stop, restart, step (`F1`) and mode (`F0`)

```
start      56 FF FF 00 07 F1 01
stop       56 FF FF 00 07 F1 02      (pause)
step into  56 FF FF 00 07 F1 03
step out   56 FF FF 00 07 F1 04
step over  56 FF FF 00 07 F1 05
restart    56 FF FF 00 07 F1 06      (reset)
run mode   56 FF FF 00 07 F0 01
debug mode 56 FF FF 00 07 F0 02
```

### 5.2 Read status (`F3`)

Request: `56 FF FF 00 06 F3`

| Reply offset | Meaning |
|-------------:|---------|
| 7 | `1` run mode, `2` debug mode |
| 8 | Low four bits: `1` running, `2` stopped. Bit `20`: fault |
| 9–10 | Rung, when stopped |
| 13–14 | Object, when stopped |

### 5.3 Identify a module (`14`)

Request: `56 FF FF 00 08 14 <routing of the module>`. For Ace and Branch the header
stays `FFFF`, and only the payload names the module. For Raptor both name it.

| Reply offset | Meaning |
|-------------:|---------|
| 7–8 | Port number or routing |
| 9–10 | `EEAA`: the layout below. `FFFF`: no module there. Otherwise an older layout |
| 11–12 | Board type: `1000` Ace 11/22/222, `1110` Branch 11/22/221 |
| 13–14 | Firmware version |
| 15–18 | Organization and product codes |
| 19–26 | Four detail words |

Major version is the value divided by 16 and minor is the remainder, shown as two
digits: `0043` is 4.03. The first detail word gives the model: `00C6` is an 11,
`018C` a 22, `318C` an Ace 222, and `198C` a Branch 221.
(`ReadModuleDefinitionFromDetails()` in `setupHardwareIOButton` lists the others.)

vBuilder walks the tree of modules, asking for each expansion position in turn.

### 5.4 Read data (`10`)

Request payload (`sendElements()`):

| Size | Field |
|-----:|-------|
| 1 | List index, repeated in the reply (`FF` is the watch window) |
| 2 | Start position |
| 1 | Number of values |
| 2 | Subroutine data base plus object |
| 1 | Length of the element data in 16-bit words |
| … | Elements (§5.9) |

Reply: 7 list index, 8–9 start, 10 count, values from 11. A bit or u8 takes one byte,
u16 and i16 two, i32 and float four.

For one global tag, the element is the type byte from §5.9, `00`, the index, and for a
bit the mask. For example, bit mask `0040` at index 1:
`56 FF FF 00 13 10 FF 00 00 01 00 00 03 01 00 00 01 00 40`.

### 5.5 Write data (`11`)

vBuilder names this opcode, but the code that builds it was not found. The old
ctvelocio script used this frame for the outputs of an Ace 11. It is recorded here
from that script and has not been checked:

```
56 FF FF 00 15 11 01 00 01 00 00 09 01 00 00 01 00 <mask> 00 00 <value>
```

`<mask>`: `01`, `02`, `04`, `08`, `10`, `20` for outputs 1 to 6; `3F` for all.
`<value>`: `01` on, `00` off.

A real Ace 11 accepts this frame, but whether it has any effect depends on the program that
is loaded. With one program, the bits changed and `10` read the new values back, except for
outputs that the running program sets itself. With two others the frame was accepted and
nothing changed, running or stopped. The reason is not known.

The bytes fit the element layout in §5.9: `09` is the length of the rest, then type `01`
(a global bit), `00`, index `0001`, the mask, array size `0000`, and the value. So the same
frame should set any global bit. This is an inference.

### 5.6 Read tag names (`0A`, `0B`)

Payload: tag number, u16, starting at 1. Both replies repeat the tag number in 7–8.

| Reply | Name | After the name |
|-------|------|----------------|
| `0A` | 16 characters, 9–24 | 25–32 element (§5.9) at full length, 33–34 `FFFF`, 35 I/O port, 36 I/O position |
| `0B` | 20 characters, 9–28 | 10 bytes, meaning not known |

The rest of a name is filled with spaces. An unused entry is all `FF`, and the first one
ends the list. This `0A` layout is the one in which tag names are written (`09`).

**The PLC does not check the tag number.** Numbers past the end of the table return other
parts of its memory in the same format. These were found with `0A` on two Ace 11 PLCs with
firmware 4.04, by reading tags 0 to 1199. Other models and firmware may differ.

| Tag | Hex | Reply offset | Contents |
|----:|:---:|:------------:|----------|
| 39–41 | `0027`–`0029` | 9 | Tags of a subroutine, laid out like global tags. Seen with one program, and may move with others |
| 951 | `03B7` | 33 | Board type and firmware version (u16 each), as in §5.3 |
| 952 | `03B8` | 13 | File name of the main program, such as `StackLightSFC.viof`, 24 characters filled with spaces |
| 953 | `03B9` | 9 | `06 06`: probably the number of inputs and of outputs. Other setup data follows |
| 1169 | `0491` | 11 | Number of global tags (u16) |
| 1170 | `0492` | 11 | Number of rungs (u16), then probably the number of subroutines (u16) |
| 1173 | `0495` | 25 | Six zero bytes, possibly the input debounce times |

Tags 951 to 953 hold what the `12` frame wrote, and 1169 and 1170 what `AB` wrote (§6). The
`info` command shows the program name; `send 0A 03B8` shows the raw reply.

`0B` reads the same memory in pieces of another size, so its numbers differ. It returned
nothing for the subroutine above when asked for number 1.

`AC` with no payload returns the number of global tags in 8–9. Byte 7 is left over from an
earlier reply. This matched the table on three PLCs. vBuilder names `AC` "General Program Data Read" and never
sends it. `F8` is refused by firmware 4.04, although vBuilder names it "Read Number of
Global Tagnames".

### 5.7 Debugging (`F4`, `F5`, `40`)

- **Breakpoints `F4`**: `01` set or `00` read, then six entries of rung plus one
  (u16) and `FFFF`. An unused entry is `FFFF FFFF`. Each request replaces all six, so
  clearing one means sending the others again. A read returns six entries from offset 7, in
  the same form. Before any have been set, an unused entry reads `FFFF 0000`.
- **Call stack `F5`**: reply offset 7 is the depth *n*; *n* + 1 entries of rung (u16)
  and object (u16) follow from 8.
- **Error log `40`**: reply 7 is the number of errors, 8 the number of warnings.
  From 9, five-byte entries: rung (u16), object (u16), code.

| Code | Error | Code | Error |
|-----:|-------|-----:|-------|
| 1 | Overflow | 5 | Index |
| 2 | Underflow | 6 | Pass-by-reference index |
| 3 | Divide by zero | 7 | Resource overflow |
| 4 | Range | 8 | Excessive logic time |

### 5.8 Clock, calibration, IP address

- **Set clock `91`**: seconds, u32 big-endian. **Read clock `92`**: seconds in 7–10. Both
  count from 2014-01-01 00:00:00 in local time; the PLC knows no time zone.
- **Calibration `CA`**: channel bitmap (u16, bit 0 is channel 1), temperature in Celsius
  (float, low word first),
  then `00` for the first point or `01` for the second.
- **IP address `FE`**: read with `02 FF FF FF FF FC`. Set with `01 a b c d` and a
  checksum byte: the low byte of 255 plus the four address bytes. Reply offset 6 is `02` and
  the address is in 7–10. An Ace 11 refuses both.

### 5.9 Elements

Tags inside data messages (`addTypeIndexMaskSingle()` in `Solve`). Some messages swap the
first two bytes or leave them out:

| Size | Field |
|-----:|-------|
| 1 | Type |
| 1 | `00` |
| 2 | Index |
| 2 | Bit mask, or the high word of a constant. Only for some elements |
| 2 | Array size. Only for arrays |

| Type of a constant | Data |
|:----:|------|
| `00` | bit |
| `10` | u8 |
| `20` | u16 |
| `30` | i16 |
| `40` | i32 |
| `50` | float |

For a tag, the low four bits of the type say where it is: `1` global, `5` local to a
subroutine, `6` and `8` arrays (global and local), `E` passed by reference. A global i16 is
`31`.

A Modbus entry uses a shorter form: type, then index (u16). For bits the index is
word × 16 + bit. The top bit of the index marks it writable.

### 5.10 Read a data log (`94`, `95`)

`94` with the log number (u8, from 0) returns:

| Reply offset | Meaning |
|-------------:|---------|
| 7 | Log number |
| 8–9 | Number of records |
| 10 | Bytes in a record |
| 11 | Values in a record |
| 12 | `1` if each record begins with a time |

`95` with the log number and the record number (u16, from 0) returns the record number in
8–9 and the record from 10. Unlike everything else here, a record is **little-endian**: the
time (u32, seconds as in §5.8) if there is one, then the values. The types of the values are
known only from the project.

A log that is not set up has `FFFF` records.

## 6. Programming the PLC

vBuilder compiles a project into frames (`programPressed()`) and sends them in
this order:

| Step | Opcodes |
|------|---------|
| Stop and erase each module | `F1 02`, `AA` |
| I/O and tag layout | `12` |
| Input debounce times (firmware 3.7 or later only) | `50` |
| Data log, if used | `93` |
| General program data | `AB` |
| Rungs and subroutines | `01`, `06` |
| Tag names | `09` |
| Modbus and remote data, if used | `90`, `A7`, `A8` |
| Subroutine data | `0C`, `08` |
| Serial, thermocouple, analog, CAN port setup | `AD` with `01`, `02`, `03`, `06` |
| Breakpoints | `F4` |
| Run mode, then status | `F0 01`, `F3` |
| Checksum | `F6` |
| CAN associations, if used | `98` |
| Start | `F1 01` |

**Checksum.** Add up every byte of every frame before the first `F6`, with the
length bytes counted as zero. An erased PLC reports `FFFFFFFF`, and `FFFF` tags. Multiply by 256 and add the module number. Send it low
word first. This matched all four compiled tutorial projects.

**Checks before programming.** vBuilder identifies the PLC first. It refuses to go on
if the model differs from the project or the firmware is older than 2.03. The firmware
version is also written into the `12` frame.

## 7. Program files

### 7.1 `.vio` project

XML source: hardware setup, plus the names of flow chart or ladder files in the same
directory (`.viof`, `.viol`, and `.viofs`, `.viofes`, `.viols`, `.violes` for
subroutines). It holds no PLC frames. Only vBuilder's compiler can produce those.

ctvelocio therefore runs the compiler inside `vBuilder.exe` under Mono, without its
window, on a temporary copy of the project. Three things had to be handled, all in
memory: Windows path separators, a few Windows-only libraries, and sort order. vBuilder
relies on how .NET 4.0 happens to order equal items when it places I/O tags, and Mono
orders them differently.

How far this was checked: for the three tutorial projects that contain a saved tag
layout, the compiled layout has the same tag addresses and bit masks. The checksums
stored in those files are **not** reproduced, and in two of them some tags are numbered in
a different order. An older vBuilder may have saved them, but this has not been
confirmed.

Output from vBuilder on Windows was compared for four more projects, all for an Ace 11: one
ladder and three flow charts, one with a subroutine. Every frame was identical. When
ctvelocio reads the PLC first, it puts the firmware version in the `12` frame, which also
changes the checksum. One PLC already held the third of these projects before these tests,
with the same firmware version and checksum that ctvelocio produces.

### 7.2 `.vCompiled` program

vBuilder's "send program to file" output (`installFromFileButtonPressed()` reads it):

| Offset | Size | Field |
|-------:|-----:|-------|
| 0 | 4 | An offset into the `AB` frame. vBuilder ignores it when loading |
| 4 | 4 | Number of records, big-endian |
| 8 | … | Records: one size byte, then one frame |

The length byte in each stored frame is `00`; fill it in before sending. The file covers
the whole sequence in §6, from stop to start.

## 8. Firmware update (`.vbl`)

The `firmware` command does this for Ace and Branch, one module at a time. The update
sequence was read from code (`bootloadFunction()`) and agrees with three USB captures of
vBuilder changing an Ace 11 from 4.04 to 4.03. ctvelocio has installed 4.03 on three
Ace 11 PLCs, sending the same 1651 records as vBuilder; the PLCs accepted all of them. The
program, its checksum, and its tags were unchanged afterwards, but the program was stopped.

### 8.1 File layout

A header of big-endian 64-bit numbers gives the end of each section, counted from the
end of the header:

| File size | Header |
|-----------|--------|
| Over 524288 bytes | 5 numbers, 40 bytes |
| Over 196608 bytes | 3 numbers, 24 bytes |
| Smaller | None; one section |

| Section | For |
|--------:|-----|
| 1 | Ace |
| 2 | Branch CPU |
| 3 | Branch expansions |
| 4 | Q1000 CPU |
| 5 | Q1000 expansions |

Each section holds:

1. Device type (u16) and version (u16), such as `0001 0043`. Not sent.
2. A first record of 17 bytes, sent with opcode `FF`.
3. Data records, sent with `FB`. If the third byte is *n*, the record is
   6 × (*n* − 7) + 4 bytes long.
4. `FF FF FF`, then 9 bytes, sent with `FD`.

The data looks encrypted. It does not need to be decrypted: vBuilder sends each record as
it is.

### 8.2 Sequence

1. Stop every module: `F1 02`.
2. For each module, last expansion first and the CPU last:
   1. `F9` starts the bootloader. The USB port closes and comes back; vBuilder waits
      700 ms.
   2. `FA` erases the firmware. If it is refused, the old firmware is still running. By
      its code, vBuilder then sends `F9` again; in the captures below it only waited for
      the port to come back and repeated `FA`.
   3. Send the records: `FF`, `FB`…, `FD`.
   4. `FC` starts the new firmware. The USB port closes again; wait about 2 s.

Seen on an Ace 11:

- The bootloader did not answer the first `FA` after it started, whether that was sent 0.5 s
  or 45 s after the port came back. The second `FA` was answered after about 0.7 s.
- With nothing erased, the bootloader kept waiting for at least 45 s.

Assume that an update interrupted after the erase ruins the PLC. This has not been tested, on
purpose.

### 8.3 Bootloader replies

Requests to the bootloader look like all others. Its replies have their own header:

```
56 FF 00 07 06 FA 06                 erase
56 FF 00 07 17 FF 06                 first record
56 FF 00 0B 6A FB 06 60 00 17 AE     data record
56 FF 00 07 0F FD 06                 verify
56 FF 00 07 06 FC 06                 start
```

The length is in byte 3, which is `00` in every other frame. The meaning of byte 4 is not
known. In a reply to `FB`, 7 rises by one with each record; 8 to 10 are not understood.

In both captures the PLC accepted `F9` at once and refused a `FA` sent 50 ms later, because
it had not restarted yet. Its USB port was back after about 3 s. The erase took 0.7 to 3 s
and each data record about 3 ms.

So after `F9` and after `FC`, ctvelocio waits for the port to go away and come back before
it sends anything. It sends `F9` only to a PLC that has just refused `FA` or has not been
asked yet, because what a running bootloader does with `F9` is not known.
