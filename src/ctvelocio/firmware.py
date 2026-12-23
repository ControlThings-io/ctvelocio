"""Velocio firmware files (.vbl). See docs/protocol.md, section 8.

The records are sent to the PLC exactly as Velocio made them.
"""

from pathlib import Path

from ctvelocio import protocol

FIVE_SECTIONS, THREE_SECTIONS = 524288, 196608  # File sizes above which each applies.
ACE, BRANCH, BRANCH_EXPANSION = 0, 1, 2
SECTION_NAMES = ("Ace", "Branch", "Branch expansion")
BOARD_SECTIONS = {0x1000: ACE, 0x1110: BRANCH}
FIRST_RECORD_SIZE, LAST_RECORD_SIZE = 17, 9


def section_for(family: int, module: int) -> int:
    """Return the section for a module of an Ace or Branch system."""
    if module == 0:
        return family
    if family == BRANCH:
        return BRANCH_EXPANSION
    raise ValueError("An Ace has no expansion modules")


def _section(data: bytes, wanted: int) -> bytes:
    """Cut one section out of a file, using the ends listed in its header."""
    count = 5 if len(data) > FIVE_SECTIONS else 3 if len(data) > THREE_SECTIONS else 1
    if count == 1:
        raise ValueError("Firmware file is too small to name the PLC it is for")
    header = 8 * count
    ends = [
        int.from_bytes(data[start : start + 8], "big") for start in range(0, header, 8)
    ]
    if ends != sorted(ends) or header + ends[-1] != len(data):
        raise ValueError("Firmware file is damaged or not a Velocio .vbl file")
    start = ends[wanted - 1] if wanted else 0
    return data[header + start : header + ends[wanted]]


def parse_firmware(data: bytes, wanted: int) -> tuple[str, list[tuple[int, bytes]]]:
    """Return the version and the (opcode, payload) records of one section.

    Every byte must be accounted for, so that a damaged file is rejected before
    the PLC is erased.
    """
    section = _section(data, wanted)
    version = int.from_bytes(section[2:4], "big")
    position = 4 + FIRST_RECORD_SIZE
    records = [(protocol.FIRST_FIRMWARE, section[4:position])]
    while section[position : position + 3] != b"\xff\xff\xff":
        if position + 3 > len(section) or section[position + 2] < 7:
            raise ValueError("Firmware file is damaged")
        end = position + 6 * (section[position + 2] - 7) + 4
        records.append((protocol.WRITE_FIRMWARE, section[position:end]))
        position = end
    last = section[position + 3 :]
    if len(last) != LAST_RECORD_SIZE:
        raise ValueError("Firmware file is damaged")
    records.append((protocol.VERIFY_FIRMWARE, last))
    return f"{version // 16}.{version & 0xF:02d}", records


def load_firmware(path: Path, wanted: int) -> tuple[str, list[tuple[int, bytes]]]:
    """Read one section of a .vbl file."""
    return parse_firmware(path.read_bytes(), wanted)
