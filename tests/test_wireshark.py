"""Run the Wireshark dissector on synthetic Linux USB captures."""

import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from ctvelocio import protocol

SCRIPT = Path(__file__).parent.parent / "wireshark/velocio.lua"
TSHARK = shutil.which("tshark") or shutil.which(
    "tshark", path=r"C:\Program Files\Wireshark"
)
IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
OUT, IN = 0x02, 0x81
IDENTIFY = bytes.fromhex("56ffff001b1406ffffeeaa10000043ffffffff018c000000000000")
# What a CDC-ACM device with ID 1CBE:0002 would send. The endpoint numbers are invented.
DEVICE_DESCRIPTOR = bytes.fromhex("1201000202000040be1c0200000101020301")
CONFIG_DESCRIPTOR = bytes.fromhex(
    "09023000020100c032"
    "0904000001020201000705830310000a"  # Control interface.
    "09040100020a00000007058102400000"  # Data interface: class 0A.
    "07050202400000"
)
DESCRIPTORS = [
    (bytes.fromhex("8006000100001200"), DEVICE_DESCRIPTOR),
    (bytes.fromhex("8006000200003000"), CONFIG_DESCRIPTOR),
]


def usbmon(number: int, endpoint: int, data: bytes, setup: bytes = b"") -> bytes:
    """Build one packet as Linux usbmon records it (link type 220)."""
    transfer_id = number - 1 if endpoint == 0x80 and not setup else number
    header = struct.pack(
        "<QcBBBHBBqiiII8sIIII",
        transfer_id,
        b"S" if endpoint < 0x80 or setup else b"C",
        3 if endpoint & 0x7F else 2,
        endpoint,
        5,
        1,
        0 if setup else ord("-"),
        0 if data else ord("<"),
        number,
        number * 1000,
        0,
        len(data),
        len(data),
        setup.ljust(8, b"\0"),
        0,
        0,
        0,
        0,
    )
    return header + data


def usbpcap(number: int, endpoint: int, data: bytes, setup: bytes = b"") -> bytes:
    """Build one packet as USBPcap records it on Windows (link type 249)."""
    transfer_id = number - 1 if endpoint == 0x80 and not setup else number
    control = not endpoint & 0x7F
    stage = b"" if not control else b"\0" if setup else b"\x03"
    function, transfer = (0x0B, 2) if control else (0x09, 3)
    from_device = int(endpoint >= 0x80 and not setup)
    header = struct.pack(
        "<HQIHBHHBBI",
        27 + len(stage),
        transfer_id,
        0,
        function,
        from_device,
        1,
        5,
        endpoint,
        transfer,
        len(setup or data),
    )
    return header + stage + (setup or data)


# Capture format, link type, and whether the descriptors were captured. Without them
# Wireshark does not know the product or that the endpoints carry serial data.
CAPTURES = [
    (usbmon, 220, False),
    (usbmon, 220, True),
    (usbpcap, 249, False),
    (usbpcap, 249, True),
]


def reply(opcode: int, data: bytes = b"", status: int = protocol.ACK) -> bytes:
    """Build a reply frame."""
    return protocol.frame(opcode, bytes([status]) + data)


@unittest.skipUnless(TSHARK, "tshark is not installed")
@unittest.skipIf(IS_ROOT, "tshark does not load Lua scripts for root")
class DissectorTests(unittest.TestCase):
    """Check what tshark reports for each kind of packet."""

    def dissect(self, *packets, fields, two_pass=False, capture=CAPTURES[0]):
        build, link_type, descriptors = capture
        packets = list(packets)
        if descriptors:
            for setup, answer in reversed(DESCRIPTORS):
                packets[:0] = [(0x80, b"", setup), (0x80, answer)]
        records = b""
        for number, packet in enumerate(packets, 1):
            data = build(number, *packet)
            records += struct.pack("<IIII", number, 0, len(data), len(data)) + data
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.pcap"
            header = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, link_type)
            path.write_bytes(header + records)
            command = [TSHARK, "-r", str(path), "-X", f"lua_script:{SCRIPT}"]
            command += ["-2"] if two_pass else []
            command += ["-T", "fields", "-E", "separator=;"]
            for name in fields:
                command += ["-e", name]
            result = subprocess.run(command, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Lua", result.stderr)
        self.assertNotIn("Lua Error", result.stdout)
        lines = result.stdout.splitlines()
        return lines[2 * len(DESCRIPTORS) :] if descriptors else lines

    def test_requests_and_replies(self):
        stopped = b"\x01\x22\0\x07\0\0\0\x09"
        for capture in CAPTURES:
            with self.subTest(capture=capture):
                lines = self.dissect(
                    (OUT, protocol.frame(0xF1, b"\x02")),
                    (IN, reply(0xF1)),
                    (OUT, protocol.frame(0xF3)),
                    (IN, reply(0xF3, stopped)),
                    (OUT, protocol.frame(0x14, b"\xff\xff")),
                    (IN, IDENTIFY),
                    (OUT, protocol.frame(0xF1, b"\x01")),
                    (IN, reply(0xF1, status=protocol.NAK)),
                    capture=capture,
                    fields=["_ws.col.Protocol", "_ws.col.Info", "velocio.request_in"],
                )
                base = 2 * len(DESCRIPTORS) if capture[2] else 0
                self.assertEqual(
                    [" ".join(line.split()) for line in lines],
                    [
                        "Velocio;Request PAC Control: Stop;",
                        f"Velocio;Reply PAC Control: Stop, OK;{base + 1}",
                        "Velocio;Request Read Status;",
                        "Velocio;Reply Read Status: Stopped at rung 7, FAULT, OK;"
                        f"{base + 3}",
                        "Velocio;Request Read Module Definition: Main CPU;",
                        "Velocio;Reply Read Module Definition: Ace 11/22/222, "
                        f"firmware 4.03, OK;{base + 5}",
                        "Velocio;Request PAC Control: Start;",
                        f"Velocio;Reply PAC Control: Start, REFUSED;{base + 7}",
                    ],
                )

    def test_clock_is_shown_as_a_date(self):
        lines = self.dissect(
            (OUT, protocol.frame(0x91, (31536060).to_bytes(4, "big"))),
            (IN, reply(0x92, bytes(4))),
            fields=["_ws.col.Info"],
        )
        self.assertEqual(
            [" ".join(line.split()) for line in lines],
            [
                "Request Set Clock: 2015-01-01 00:01:00",
                "Reply Read Clock: 2014-01-01 00:00:00, OK",
            ],
        )

    def test_status_fields(self):
        lines = self.dissect(
            (IN, reply(0xF3, b"\x02\x02\x01\x07\0\0\0\x09")),
            fields=[f"velocio.{n}" for n in ("mode", "run_state", "rung", "object")],
        )
        self.assertEqual(lines, ["2;2;263;9"])

    def test_checksum_word_order(self):
        lines = self.dissect(
            (OUT, protocol.frame(0xF6, bytes.fromhex("c90002d5"))),
            fields=["velocio.checksum", "velocio.module"],
        )
        self.assertEqual(lines, ["185801;0"])

    def test_tag_name(self):
        record = b"\0\x01" + b"Buzzer".ljust(16) + bytes.fromhex("01000001000400")
        lines = self.dissect(
            (OUT, protocol.frame(0x09, record)),
            fields=["velocio.name", "velocio.tag_index", "velocio.tag_mask"],
        )
        self.assertEqual(lines, ["Buzzer;1;0x0004"])

    def test_tag_name_replies(self):
        element = bytes.fromhex("010000010001 0000ffffc301")
        lines = self.dissect(
            (IN, reply(0x0A, b"\0\x07" + b"Buzzer".ljust(16) + element)),
            (IN, reply(0x0A, b"\0\x15" + b"\xff" * 28)),
            (IN, reply(0x0B, b"\0\x01" + b"\xff" * 30)),
            fields=["velocio.index", "velocio.name", "_ws.col.Info"],
        )
        self.assertEqual(
            [" ".join(line.split()) for line in lines],
            [
                '7;Buzzer;Reply Read Tagname: "Buzzer", OK',
                "21;;Reply Read Tagname: index 21, unused, OK",
                "1;;Reply Read Subroutine Tag Definition: index 1, unused, OK",
            ],
        )

    def test_bootloader_reply(self):
        """These replies are from a real Ace 11."""
        for capture in CAPTURES:
            lines = self.dissect(
                (IN, bytes.fromhex("56ff000b6afb06600017ae")),
                (IN, bytes.fromhex("56ff000706fa06")),
                capture=capture,
                fields=["velocio.opcode", "velocio.status", "_ws.expert.message"],
            )
            self.assertEqual(lines, ["0xfb;0x06;", "0xfa;0x06;"])

    def test_split_frame_is_reassembled(self):
        for capture in CAPTURES:
            with self.subTest(capture=capture):
                lines = self.dissect(
                    (OUT, protocol.frame(0x14, b"\xff\xff")),
                    (IN, IDENTIFY[:10]),
                    (IN, IDENTIFY[10:20]),
                    (IN, IDENTIFY[20:]),
                    capture=capture,
                    two_pass=True,
                    fields=[
                        "velocio.reassembled_in",
                        "velocio.firmware",
                        "velocio.request_in",
                    ],
                )
                base = 2 * len(DESCRIPTORS) if capture[2] else 0
                part = f"{base + 4};;"
                self.assertEqual(lines, [";;", part, part, f";0x0043;{base + 1}"])

    def test_joined_frames_are_split(self):
        lines = self.dissect(
            (IN, reply(0xF1) + reply(0xF3, b"\x01\x01")), fields=["velocio.opcode"]
        )
        self.assertEqual(lines, ["0xf1,0xf3"])

    def test_lost_fragment_does_not_affect_next_reply(self):
        lines = self.dissect(
            (IN, IDENTIFY[:20]),
            (OUT, protocol.frame(0xF3)),
            (IN, reply(0xF3, b"\x01\x01")),
            two_pass=True,
            fields=["_ws.expert.message", "velocio.run_state"],
        )
        self.assertEqual(
            lines, ["The rest of this frame was not captured;", ";", ";1"]
        )

    def test_missing_reply_shows_retry(self):
        request = protocol.frame(0xF3)
        lines = self.dissect(
            (OUT, request), (OUT, request), fields=["_ws.expert.message"]
        )
        self.assertEqual(lines, ["", "Repeat of a request that had no reply"])

    def test_every_opcode_and_length_dissects_without_error(self):
        packets = []
        for opcode in range(256):
            for size in (0, 1, 3, 30):
                packets.append((OUT, protocol.frame(opcode, b"\x01" * size)))
                packets.append((IN, reply(opcode, b"\x01" * size)))
        lines = self.dissect(
            *packets,
            capture=CAPTURES[1],
            fields=["velocio.opcode", "_ws.malformed", "_ws.lua.error"],
        )
        self.assertEqual(len(lines), len(packets))
        for index, line in enumerate(lines):
            self.assertEqual(line, f"0x{index // 8:02x};;")

    def test_other_bulk_traffic_is_left_alone(self):
        lines = self.dissect(
            (OUT, b"V hello there"),
            (IN, b"\0\x01\x02"),
            capture=CAPTURES[1],
            fields=["frame.protocols"],
        )
        self.assertEqual([line.count("velocio") for line in lines], [1, 0])


if __name__ == "__main__":
    unittest.main()
