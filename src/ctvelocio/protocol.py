"""Velocio frames, replies, and serial exchanges. See docs/protocol.md."""

import asyncio
from dataclasses import dataclass
from pathlib import Path

MAGIC = 0x56
ACK, NAK = 0x06, 0x15
HEADER_SIZE = 5
MIN_REPLY = 7

READ_MODULE = 0x14
ERASE_PROGRAM = 0xAA
PAC_CONTROL = 0xF1
READ_STATUS = 0xF3
WRITE_CHECKSUM = 0xF6
READ_CHECKSUM = 0xF7

START, STOP, RESTART = 1, 2, 6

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

    running: bool
    debug: bool
    fault: bool
    raw_state: int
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
            running=state == 1,
            debug=reply[7] == 2,
            fault=bool(reply[8] & 0x20),
            raw_state=state,
            rung=int.from_bytes(reply[9:11], "big") if stopped else None,
            object=int.from_bytes(reply[13:15], "big") if stopped else None,
        )

    def __str__(self) -> str:
        """Describe the state in one line."""
        names = {1: "running", 2: "stopped"}
        text = names.get(self.raw_state, f"unknown state {self.raw_state}")
        text += ", debug mode" if self.debug else ", run mode"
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
            length = buffer[4] if buffer[4] >= MIN_REPLY else 0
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


async def exchange(session, request: bytes, *, attempts: int = 3) -> bytes:
    """Send one request and return its acknowledged reply.

    Resend after silence or a refusal, as vBuilder does. Leftover input is thrown
    away first, so a late reply is not taken for the answer to this request.
    """
    opcode = request[5]
    timeout = 5.0 if opcode == ERASE_PROGRAM else 1.0
    failure = ""
    for _ in range(attempts):
        while await _read_some(session, 0.001):
            pass
        async with asyncio.timeout(timeout):
            await session.write(request)
        reply = await _receive(session, opcode, timeout)
        if reply is None:
            failure = "no reply"
        elif reply[6] == ACK:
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
