# Velocio protocol: quick reference

Details, sources, and open questions are in [protocol.md](protocol.md).
Nothing here has been tested against a real PLC yet.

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
  `FD` verify, `FC` start.
