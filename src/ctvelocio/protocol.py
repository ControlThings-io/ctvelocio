"""Velocio frames, replies, and serial exchanges. See docs/protocol.md."""

import asyncio
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta
from ipaddress import IPv4Address
from pathlib import Path

MAGIC = 0x56
ACK, NAK = 0x06, 0x15
HEADER_SIZE = 5
MIN_REPLY = 7

READ_TAG_NAME = 0x0A
READ_SUBROUTINE_TAG = 0x0B
READ_DATA = 0x10
WRITE_DATA = 0x11
READ_MODULE = 0x14
READ_ERRORS = 0x40
SET_CLOCK = 0x91
READ_CLOCK = 0x92
READ_LOG_SETUP = 0x94
READ_LOG_RECORD = 0x95
ERASE_PROGRAM = 0xAA
READ_GENERAL_DATA = 0xAC
CALIBRATE = 0xCA
SET_MODE = 0xF0
PAC_CONTROL = 0xF1
READ_STATUS = 0xF3
BREAKPOINTS = 0xF4
READ_CALL_STACK = 0xF5
WRITE_CHECKSUM = 0xF6
READ_CHECKSUM = 0xF7
ACTIVATE_BOOTLOADER = 0xF9
ERASE_FIRMWARE = 0xFA
WRITE_FIRMWARE = 0xFB
START_FIRMWARE = 0xFC
VERIFY_FIRMWARE = 0xFD
IP_ADDRESS = 0xFE
FIRST_FIRMWARE = 0xFF

START, STOP, STEP_INTO, STEP_OUT, STEP_OVER, RESTART = range(1, 7)
RUN_MODE, DEBUG_MODE = 1, 2
MAX_BREAKPOINTS = 6
ERASED_CHECKSUM = (0xFFFFFF, 0xFF)  # What a PLC without a program reports.
PROGRAM_NAME_TAG = 952  # Past the end of the tag table; see docs/protocol.md, §5.6.
MAX_STALE_INPUT = 65536  # Bytes to throw away before giving up on a PLC.
NO_ENTRY = b"\xff\xff"

SLOW_REQUESTS = {ERASE_PROGRAM, ACTIVATE_BOOTLOADER, ERASE_FIRMWARE}
IP_READ_REPLY = 0x02  # Sent in place of ACK when an IP address follows.

CLOCK_EPOCH = datetime(2014, 1, 1)  # The PLC keeps local time without a time zone.

ERROR_NAMES = {
    1: "Overflow",
    2: "Underflow",
    3: "Divide by zero",
    4: "Range",
    5: "Index",
    6: "Pass-by-reference index",
    7: "Resource overflow",
    8: "Excessive logic time",
}

# Value type to (type byte of a global tag, big-endian format in a Read Data reply).
VALUE_TYPES = {
    "bit": (0x01, ">B"),
    "u8": (0x11, ">B"),
    "u16": (0x21, ">H"),
    "i16": (0x31, ">h"),
    "i32": (0x41, ">i"),
    "float": (0x51, ">f"),
}

# Module number to routing word for Ace and Branch systems.
ROUTING = (
    0xFFFF, 0x0FFF, 0x1FFF, 0x00FF, 0x01FF, 0x10FF, 0x11FF, 0x000F,
    0x001F, 0x010F, 0x011F, 0x100F, 0x101F, 0x110F, 0x111F,
)  # fmt: skip

# (board type, first detail word) for the common units. vBuilder knows more.
MODEL_NAMES = {
    (0x1000, 198): "Ace 11",
    (0x1000, 396): "Ace 22",
    (0x1000, 12684): "Ace 222",
    (0x1110, 198): "Branch 11",
    (0x1110, 396): "Branch 22",
    (0x1110, 6540): "Branch 221",
}


class ProtocolError(Exception):
    """The PLC did not answer, refused a request, or sent something unreadable."""


def routing(module: int, raptor: bool = False) -> int:
    """Return the routing word that addresses a module; 0 is the main CPU."""
    if raptor and 1 <= module <= 5:
        return module - 1
    if not 0 <= module < len(ROUTING):
        raise ValueError(f"Module must be 0 to {len(ROUTING) - 1}")
    return ROUTING[module]


def frame(opcode: int, payload: bytes = b"", route: int = 0xFFFF) -> bytes:
    """Build one request, including its length byte."""
    body = bytes([MAGIC]) + route.to_bytes(2, "big") + b"\0\0"
    return with_length(body + bytes([opcode]) + payload)


def with_length(data: bytes) -> bytes:
    """Fill in the length byte, which is zero in frames stored in files."""
    if not HEADER_SIZE < len(data) <= 0xFF or data[0] != MAGIC:
        raise ValueError("Not a Velocio frame")
    return data[:3] + bytes([0, len(data)]) + data[5:]


def parse_vcompiled(data: bytes) -> list[bytes]:
    """Split a compiled program into ready-to-send frames.

    Reject truncated or trailing data, so that a damaged file is never partly
    loaded into a PLC.
    """
    if len(data) < 8:
        raise ValueError("Compiled program is too short")
    count, position, frames = int.from_bytes(data[4:8], "big"), 8, []
    for _ in range(count):
        if position >= len(data):
            raise ValueError("Compiled program is truncated")
        end = position + 1 + data[position]
        if end > len(data):
            raise ValueError("Compiled program is truncated")
        frames.append(with_length(data[position + 1 : end]))
        position = end
    if position != len(data):
        raise ValueError("Compiled program has unexpected trailing data")
    if not any(item[5] == ERASE_PROGRAM for item in frames):
        raise ValueError("Compiled program does not contain a full download")
    return frames


def load_vcompiled(path: Path) -> list[bytes]:
    """Read and split a .vCompiled file."""
    return parse_vcompiled(path.read_bytes())


@dataclass(frozen=True)
class Status:
    """Decoded reply to Read Status."""

    raw_mode: int
    raw_state: int
    fault: bool
    rung: int | None = None
    object: int | None = None

    @classmethod
    def parse(cls, reply: bytes) -> "Status":
        """Decode state, plus the position when the program is stopped."""
        if len(reply) < 9:
            raise ProtocolError(f"Status reply is too short: {reply.hex(' ')}")
        state = reply[8] & 0x0F
        stopped = state == 2 and len(reply) >= 15
        return cls(
            raw_mode=reply[7],
            raw_state=state,
            fault=bool(reply[8] & 0x20),
            rung=int.from_bytes(reply[9:11], "big") if stopped else None,
            object=int.from_bytes(reply[13:15], "big") if stopped else None,
        )

    def __str__(self) -> str:
        """Describe the state in one line."""
        names = {1: "running", 2: "stopped"}
        text = names.get(self.raw_state, f"unknown state {self.raw_state}")
        modes = {1: "run mode", 2: "debug mode"}
        text += ", " + modes.get(self.raw_mode, f"unknown mode {self.raw_mode}")
        if self.rung is not None:
            text += f", at rung {self.rung} object {self.object}"
        return text + (", FAULT" if self.fault else "")


@dataclass(frozen=True)
class Module:
    """Decoded reply to Read Module Definition."""

    board_type: int
    software: int
    detail: int
    reply: bytes

    @classmethod
    def parse(cls, reply: bytes) -> "Module":
        """Decode the current reply layout, marked by EEAA."""
        if reply[9:11] == b"\xff\xff":
            raise ProtocolError("No module is present at that position")
        if len(reply) < 27 or reply[9:11] != b"\xee\xaa":
            raise ProtocolError("Module uses an unsupported description format")
        words = [int.from_bytes(reply[i : i + 2], "big") for i in range(11, 27, 2)]
        return cls(words[0], words[1], words[4], reply)

    @property
    def firmware(self) -> str:
        """Return the firmware version as vBuilder writes it, such as 4.03."""
        return f"{self.software // 16}.{self.software & 0xF:02d}"

    @property
    def name(self) -> str:
        """Return the model name, or the raw type when it is not in our table."""
        return MODEL_NAMES.get(
            (self.board_type, self.detail),
            f"Unknown (type {self.board_type:#06x}, detail {self.detail})",
        )


def _word(data: bytes, offset: int) -> int:
    """Return the big-endian 16-bit number at offset."""
    return int.from_bytes(data[offset : offset + 2], "big")


def _need(reply: bytes, size: int) -> None:
    """Reject a reply that is too short for its documented layout."""
    if len(reply) < size:
        raise ProtocolError(f"Reply is too short: {reply.hex(' ')}")


def parse_positions(reply: bytes) -> list[tuple[int, int]]:
    """Return (rung, object) for each level in a Read Call Stack reply."""
    _need(reply, 8)
    count = reply[7] + 1
    _need(reply, 8 + 4 * count)
    return [
        (_word(reply, offset), _word(reply, offset + 2))
        for offset in range(8, 8 + 4 * count, 4)
    ]


def parse_errors(reply: bytes) -> list[tuple[str, int, int, str]]:
    """Return (severity, rung, object, name) for each error log entry."""
    _need(reply, 9)
    errors, total = reply[7], reply[7] + reply[8]
    _need(reply, 9 + 5 * total)
    entries = []
    for number in range(total):
        offset = 9 + 5 * number
        code = reply[offset + 4]
        entries.append(
            (
                "error" if number < errors else "warning",
                _word(reply, offset),
                _word(reply, offset + 2),
                ERROR_NAMES.get(code, f"Unknown code {code}"),
            )
        )
    return entries


def parse_checksum(reply: bytes) -> tuple[int, int]:
    """Return (sum, module number) from a Read Checksum reply."""
    _need(reply, 11)
    value = _word(reply, 9) << 16 | _word(reply, 7)
    return value >> 8, value & 0xFF


def breakpoint_payload(rungs: list[int]) -> bytes:
    """Build the full set of breakpoints; an empty list clears them all.

    Rungs use the numbers that Read Status reports. The PLC wants them plus one.
    """
    if len(rungs) > MAX_BREAKPOINTS:
        raise ValueError(f"A PLC holds at most {MAX_BREAKPOINTS} breakpoints")
    if not all(0 <= rung < 0xFFFE for rung in rungs):
        raise ValueError("Rung must be 0 to 65533")
    entries = [(rung + 1).to_bytes(2, "big") + NO_ENTRY for rung in rungs]
    entries += [NO_ENTRY * 2] * (MAX_BREAKPOINTS - len(rungs))
    return b"\1" + b"".join(entries)


def parse_name(reply: bytes, subroutine: bool = False) -> tuple[str, bytes] | None:
    """Return (name, bytes after the name), or None for an unused entry.

    Stop at the first unused entry: a PLC does not check the tag number, and answers
    larger ones with whatever is in its memory there.
    """
    end = 9 + (20 if subroutine else 16)
    _need(reply, end)
    if reply[9:11] == NO_ENTRY:
        return None
    return reply[9:end].rstrip(b"\0\xff ").decode("ascii", "replace"), reply[end:]


def parse_program_name(reply: bytes) -> str | None:
    """Return the main program's file name, or None if the reply holds no such name.

    The place was found on an Ace 11 with firmware 4.04. Other PLCs may keep something
    else there, so accept only what looks like the name of a program file.
    """
    name = reply[13:37].rstrip(b" \0\xff").decode("ascii", "replace")
    if name.isprintable() and name.lower().endswith((".viof", ".viol")):
        return name if name.isascii() else None
    return None


def describe_tag(element: bytes) -> tuple[str, str, str]:
    """Return (type, index, mask) as the read command wants them, or blanks."""
    kinds = {code: kind for kind, (code, _) in VALUE_TYPES.items()}
    if len(element) < 6 or element[0] not in kinds:
        return "", "", ""  # Local, array, or by reference: not one global value.
    kind = kinds[element[0]]
    mask = f"{_word(element, 4):#06x}" if kind == "bit" else ""
    return kind, str(_word(element, 2)), mask


def parse_count(reply: bytes) -> int:
    """Return the number of global tags from a General Program Data Read reply.

    The byte before it is left over from an earlier reply.
    """
    _need(reply, 10)
    return _word(reply, 8)


def parse_breakpoints(reply: bytes) -> list[int]:
    """Return the rungs that have breakpoints, numbered as in Read Status.

    An unused entry is FFFF, and what follows it varies.
    """
    _need(reply, 7 + 4 * MAX_BREAKPOINTS)
    rungs = [_word(reply, 7 + 4 * number) for number in range(MAX_BREAKPOINTS)]
    return [rung - 1 for rung in rungs if rung not in (0, 0xFFFF)]


def clock_payload(when: datetime) -> bytes:
    """Encode a local time as whole seconds since 2014."""
    seconds = (when - CLOCK_EPOCH) // timedelta(seconds=1)
    if not 0 <= seconds <= 0xFFFFFFFF:
        raise ValueError("The PLC's clock cannot hold that date")
    return seconds.to_bytes(4, "big")


def parse_clock(reply: bytes) -> datetime:
    """Decode a Read Clock reply."""
    _need(reply, 11)
    return CLOCK_EPOCH + timedelta(seconds=int.from_bytes(reply[7:11], "big"))


IP_READ_PAYLOAD = b"\x02\xff\xff\xff\xff\xfc"


def ip_payload(address: IPv4Address) -> bytes:
    """Build a request that sets the IP address, with its check byte."""
    packed = address.packed
    return b"\1" + packed + bytes([(0xFF + sum(packed)) & 0xFF])


def parse_ip(reply: bytes) -> IPv4Address:
    """Decode the reply to a request to read the IP address."""
    _need(reply, 11)
    return IPv4Address(reply[7:11])


def calibration_payload(channels: list[int], celsius: float, second: bool) -> bytes:
    """Build one thermocouple calibration point for channels 1 to 16."""
    if not channels or not all(1 <= channel <= 16 for channel in channels):
        raise ValueError("Channels must be 1 to 16")
    bitmap = 0
    for channel in channels:
        bitmap |= 1 << (channel - 1)
    high, low = struct.unpack(">HH", struct.pack(">f", celsius))
    return struct.pack(">HHHB", bitmap, low, high, second)


@dataclass(frozen=True)
class LogSetup:
    """Decoded reply to Read Data Log Setup."""

    log: int
    records: int
    record_size: int
    elements: int
    timestamps: bool

    @classmethod
    def parse(cls, reply: bytes) -> "LogSetup":
        """Decode the size and shape of one data log."""
        _need(reply, 13)
        return cls(reply[7], _word(reply, 8), reply[10], reply[11], reply[12] == 1)


def parse_log_record(reply: bytes, setup: LogSetup) -> tuple[datetime | None, bytes]:
    """Return (time, raw values). The PLC does not say what type each value is."""
    _need(reply, 10 + setup.record_size)
    data = reply[10 : 10 + setup.record_size]
    if not setup.timestamps:
        return None, data
    if len(data) < 4:
        raise ProtocolError(f"Record is too short: {reply.hex(' ')}")
    seconds = int.from_bytes(data[:4], "little")
    return CLOCK_EPOCH + timedelta(seconds=seconds), data[4:]


def read_payload(kind: str, index: int, mask: int) -> bytes:
    """Build a request for the value of one global tag."""
    element = struct.pack(">BBH", VALUE_TYPES[kind][0], 0, index)
    if kind == "bit":
        element += mask.to_bytes(2, "big")
    # List FF, start 0, one value, no subroutine data, then the element in words.
    return struct.pack(">BHBHB", 0xFF, 0, 1, 0, len(element) // 2) + element


def parse_value(reply: bytes, kind: str) -> int | float:
    """Decode the one value in a Read Data reply."""
    layout = VALUE_TYPES[kind][1]
    _need(reply, 11 + struct.calcsize(layout))
    return struct.unpack_from(layout, reply, 11)[0]


def write_bit_payload(index: int, mask: int, on: bool) -> bytes:
    """Build a request that sets bits, in the form the old ctvelocio script used."""
    element = struct.pack(">BBHHHB", VALUE_TYPES["bit"][0], 0, index, mask, 0, on)
    return struct.pack(">BHHB", 1, 1, 0, len(element)) + element


async def _read_some(session, wait: float) -> bytes:
    """Return available bytes, or b"" when nothing arrives within wait."""
    try:
        async with asyncio.timeout(wait):
            data = await session.read(256)
    except TimeoutError:
        return b""
    if not data:
        raise ConnectionError("The PLC disconnected")
    return data


def _reply_length(buffer: bytes) -> int:
    """Return the stated length of a reply, or 0 if it does not say.

    The bootloader puts the length in byte 3, which is zero in other replies.
    """
    length = buffer[3] or buffer[4]
    return length if length >= MIN_REPLY else 0


async def _receive(session, opcode: int, timeout: float) -> bytes | None:
    """Return the reply to opcode, or None at the deadline.

    A reply ends at its stated length. vBuilder never checks that length, so also
    accept a plausible reply once the line has been quiet for 100 ms.
    """
    loop = asyncio.get_running_loop()
    deadline, buffer = loop.time() + timeout, bytearray()
    while (remaining := deadline - loop.time()) > 0:
        chunk = await _read_some(session, min(remaining, 0.1) if buffer else remaining)
        buffer.extend(chunk)
        start = buffer.find(MAGIC)
        del buffer[: start if start >= 0 else len(buffer)]
        while len(buffer) >= MIN_REPLY:
            length = _reply_length(buffer)
            if chunk and (not length or len(buffer) < length):
                break  # More may follow.
            size = min(length or len(buffer), len(buffer))
            reply = bytes(buffer[:size])
            del buffer[:size]
            if reply[5] == opcode:
                return reply
            start = buffer.find(MAGIC)
            del buffer[: start if start >= 0 else len(buffer)]
    return None


async def exchange(
    session, request: bytes, *, attempts: int = 3, accept: tuple[int, ...] = (ACK,)
) -> bytes:
    """Send one request and return its reply, whose status must be in accept.

    Resend after silence or a refusal, as vBuilder does. Leftover input is thrown
    away first, so a late reply is not taken for the answer to this request.
    """
    opcode = request[5]
    timeout = 5.0 if opcode in SLOW_REQUESTS else 1.0
    failure = ""
    for _ in range(attempts):
        stale = 0
        while chunk := await _read_some(session, 0.001):
            stale += len(chunk)
            if stale > MAX_STALE_INPUT:
                break  # A confused PLC can repeat itself until the next request.
        async with asyncio.timeout(timeout):
            await session.write(request)
        reply = await _receive(session, opcode, timeout)
        if reply is None:
            failure = "no reply"
        elif reply[6] in accept:
            return reply
        else:
            failure = "refused" if reply[6] == NAK else f"status {reply[6]:#04x}"
    raise ProtocolError(f"Command {opcode:#04x} failed: {failure}")


async def read_module(session, module: int = 0, raptor: bool = False) -> Module:
    """Identify one module. Ace and Branch CPUs answer for their expansions."""
    route = routing(module, raptor)
    header = route if raptor else 0xFFFF
    request = frame(READ_MODULE, route.to_bytes(2, "big"), header)
    return Module.parse(await exchange(session, request))


async def verify_checksums(session, frames: list[bytes]) -> bool:
    """Compare each checksum in a download with what the PLC now reports."""
    for item in frames:
        if item[5] == WRITE_CHECKSUM:
            route = int.from_bytes(item[1:3], "big")
            reply = await exchange(session, frame(READ_CHECKSUM, route=route))
            if reply[7:11] != item[6:10]:
                return False
    return True
