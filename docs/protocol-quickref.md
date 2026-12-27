# Velocio protocol: quick reference

Details, sources, and open questions are in [protocol.md](protocol.md).
Some of it has been tested on Ace 11 PLCs with firmware 4.03 and 4.04.

## Link

USB serial (CDC-ACM), VID:PID `1CBE:0002`, `/dev/ttyACM0`, 115200 8-N-1.
One request, then one reply. Never overlap requests.

## Frame

| Byte | Field   | Value |
|-----:|---------|-------|
| 0    | Magic   | `56` |
| 1–2  | Routing | `FFFF` = main CPU |
| 3    | Zero    | `00` |
| 4    | Length  | Whole frame, in bytes |
| 5    | Opcode  | Echoed in the reply |
| 6    | Request: first payload byte. Reply: status | `06` = accepted, `15` = refused |
| 7…   | Data    | |

16-bit fields are big-endian. 32-bit values **sent** to the PLC go low word
first, with each word big-endian: `0x11223344` is sent as `33 44 11 22`.

## Control

| Action        | Request |
|---------------|---------|
| Start         | `56 FFFF 00 07 F1 01` |
| Stop (pause)  | `56 FFFF 00 07 F1 02` |
| Step into / out / over | `56 FFFF 00 07 F1 03` / `04` / `05` |
| Restart (reset) | `56 FFFF 00 07 F1 06` |
| Run mode      | `56 FFFF 00 07 F0 01` |
| Debug mode    | `56 FFFF 00 07 F0 02` |
| Read status   | `56 FFFF 00 06 F3` |
| Identify PLC  | `56 FFFF 00 08 14 FFFF` |

**Status reply:** byte 7: `1` run mode, `2` debug mode. Byte 8: low four bits
`1` running, `2` stopped; bit `20` fault. When stopped: rung in 9–10, object in 13–14.

**Identify reply:** 9–10 = `EEAA`, 11–12 board type, 13–14 firmware
(`0043` = 4.03), 19–20 detail (`00C6` Ace 11, `018C` Ace 22).

## Other requests

Payloads follow the opcode. Reply offsets count from the start of the frame.

| Action | Opcode and payload | Reply |
|--------|--------------------|-------|
| Read tag name | `0A`, tag number u16 from 1 | Name in 9–24, element from 25; `FFFF` at 9 = end |
| Read subroutine tag | `0B`, number u16 from 1 | Name in 9–28; `FFFF` at 9 = end |
| Count global tags | `AC` | 8–9 |
| Read a value | `10 FF 0000 01 0000`, words u8, type u8, `00`, index u16, [mask u16] | Value from 11 |
| Set a bit | `11 01 0001 0000 09 01 00`, index u16, mask u16, `0000`, `01` or `00` | Accepted even when it has no effect |
| Error log | `40` | 7 errors, 8 warnings, then rung u16, object u16, code u8 |
| Set / read clock | `91`, seconds u32 / `92` | Seconds since 2014-01-01, local, in 7–10 |
| Data log setup / record | `94`, log u8 / `95`, log u8, record u16 | See §5.10 of the full description |
| Erase program | `AA` | |
| Set / clear breakpoints | `F4 01`, six × (rung + 1 u16, `FFFF`); unused `FFFF FFFF` | |
| Read breakpoints | `F4 00`, 24 × `FF` | From 7, as sent |
| Call stack | `F5` | 7 = depth *n*, then *n* + 1 × (rung u16, object u16) |
| Program checksum | `F7` | 7–10, low word first |
| Read IP | `FE 02 FFFFFFFF FC` | Byte 6 is `02`, address in 7–10 |
| Set IP | `FE 01`, address, low byte of (255 + address bytes) | |

Types of global tags: `01` bit, `11` u8, `21` u16, `31` i16, `41` i32, `51` float.

## Programming the PLC

| Step | Opcode |
|------|--------|
| 1. Stop, erase | `F1 02`, `AA` |
| 2. I/O setup, general data | `12`, `50`, `AB` |
| 3. Rungs, subroutines | `01`, `06` |
| 4. Tag names, subroutine data | `09`, `0C`, `08` |
| 5. Module setup, breakpoints | `AD`, `F4` |
| 6. Run mode, status | `F0 01`, `F3` |
| 7. Checksum | `F6` |
| 8. Start | `F1 01` |

`F7` reads the checksum back.

## Files

- **`.vio`**: project source. vBuilder must compile it.
- **`.vCompiled`**: the frames above, ready to send. `4 bytes ignored | u32 count |
  count × (u8 size, frame)`. Fill in byte 4 (length) of each frame before sending.
- **`.vbl`**: firmware. `F1 02` stop, `F9` bootloader, `FA` erase, `FF`/`FB` data,
  `FD` verify, `FC` start. The bootloader's replies have the length in byte 3, not 4.
