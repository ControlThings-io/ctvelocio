"""Tests against a simulated PLC, through ctui's real dispatcher."""

import os
import shlex
import tempfile
import unittest
from datetime import datetime
from ipaddress import IPv4Address
from pathlib import Path
from unittest.mock import AsyncMock, patch

from ctui import CommandError, ConfirmationRequired, MemoryHistory
from fake_plc import FakePlc

from ctvelocio import commands, compiler, firmware, protocol
from ctvelocio.commands import CtvelocioApp


def quote(path) -> str:
    """Quote a path for a command, which would lose the backslashes of Windows."""
    return shlex.quote(str(path))


def vcompiled(*bodies: bytes) -> bytes:
    """Build a compiled program file from opcodes and payloads."""
    frames = [b"\x56\xff\xff\0\0" + body for body in bodies]
    records = b"".join(bytes([len(item)]) + item for item in frames)
    return b"\0\0\0\x9d" + len(frames).to_bytes(4, "big") + records


PROGRAM = vcompiled(
    b"\xf1\x02", b"\xaa", b"\x01\0\x01\x09", b"\xf6\xc9\0\x02\xd5", b"\xf1\x01"
)


def vbl() -> tuple[bytes, list[bytes]]:
    """Build a five-section firmware file and the Ace records it should yield."""
    first, last = bytes(range(17)), bytes(range(9))
    block = b"\x60\0\x17" + bytes(6 * 16 + 1)
    records = [b"\xff" + first, *([b"\xfb" + block] * 1100), b"\xfd" + last]
    section = b"\0\1\0\x43" + first + block * 1100 + b"\xff\xff\xff" + last
    ends = [len(section) * number for number in range(1, 6)]
    header = b"".join(end.to_bytes(8, "big") for end in ends)
    return header + section * 5, records


class FrameTests(unittest.TestCase):
    """Check frame building and file parsing."""

    def test_control_frames_match_vbuilder(self):
        for action, expected in ((1, "01"), (2, "02"), (6, "06")):
            built = protocol.frame(protocol.PAC_CONTROL, bytes([action]))
            self.assertEqual(built.hex(), "56ffff0007f1" + expected)

    def test_vcompiled_lengths_are_filled_in(self):
        frames = protocol.parse_vcompiled(PROGRAM)
        self.assertEqual(len(frames), 5)
        self.assertTrue(all(item[3] == 0 and item[4] == len(item) for item in frames))

    def test_damaged_vcompiled_is_rejected(self):
        no_erase = vcompiled(b"\xf1\x02")
        for data in (b"", PROGRAM[:-1], PROGRAM[:20], PROGRAM + b"\0", no_erase):
            with self.subTest(data=data), self.assertRaises(ValueError):
                protocol.parse_vcompiled(data)

    def test_module_version_and_name(self):
        reply = bytes.fromhex("56ffff001b1406ffffeeaa10000043ffffffff018c000000000000")
        module = protocol.Module.parse(reply)
        self.assertEqual((module.name, module.firmware), ("Ace 22", "4.03"))


class EncodingTests(unittest.TestCase):
    """Check payloads against the bytes in docs/protocol.md."""

    def test_breakpoints(self):
        payload = protocol.breakpoint_payload([0, 7])
        self.assertEqual(payload.hex(), "01" + "0001ffff" + "0008ffff" + "f" * 32)
        self.assertEqual(protocol.breakpoint_payload([]).hex(), "01" + "f" * 48)
        with self.assertRaises(ValueError):
            protocol.breakpoint_payload(list(range(7)))

    def test_clock_counts_from_2014(self):
        payload = protocol.clock_payload(datetime(2015, 1, 1, 0, 1))
        self.assertEqual(int.from_bytes(payload, "big"), 31536060)
        with self.assertRaises(ValueError):
            protocol.clock_payload(datetime(2013, 12, 31))

    def test_ip_check_byte(self):
        payload = protocol.ip_payload(IPv4Address("192.168.1.20"))
        self.assertEqual(payload.hex(), "01c0a801147c")

    def test_calibration_sends_low_word_first(self):
        payload = protocol.calibration_payload([1, 3], 100.1, True)
        self.assertEqual(payload.hex(), "0005" + "3333" + "42c8" + "01")

    def test_bit_write_matches_old_script(self):
        built = protocol.frame(0x11, protocol.write_bit_payload(1, 0x20, True))
        self.assertEqual(built.hex(), "56ffff001511010001000009010000010020000001")

    def test_read_requests(self):
        self.assertEqual(
            protocol.read_payload("bit", 1, 0x40).hex(), "ff000001000003010000010040"
        )
        self.assertEqual(
            protocol.read_payload("float", 3, 0).hex(), "ff00000100000251000003"
        )

    def test_firmware_file(self):
        data, expected = vbl()
        version, records = firmware.parse_firmware(data, firmware.ACE)
        self.assertEqual(version, "4.03")
        self.assertEqual([bytes([op]) + body for op, body in records], expected)
        for damaged in (data[:-1], data[:1000], data[:41] + data[42:] + b"\0"):
            with self.assertRaises(ValueError):
                firmware.parse_firmware(damaged, firmware.ACE)
                firmware.parse_firmware(damaged, firmware.BRANCH)


class CommandTests(unittest.IsolatedAsyncioTestCase):
    """Drive the application against the simulated PLC."""

    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.plc = FakePlc()
        self.addCleanup(self.plc.close)
        self.app = CtvelocioApp(data_dir=self.directory, history=MemoryHistory())
        self.addAsyncCleanup(self.app.on_stop)
        await self.app.dispatch(f"connect {self.plc.path}")
        self.compiled = self.directory / "test.vCompiled"
        self.compiled.write_bytes(PROGRAM)

    async def run_command(self, text, **options):
        return (await self.app.dispatch(text, **options)).output

    async def test_stop_start_restart_status(self):
        output = await self.run_command("stop")
        self.assertIn("stopped", output)
        self.assertIn("rung 7 object 9", output)
        self.assertIn("running", await self.run_command("start"))
        self.assertIn("running", await self.run_command("restart"))
        self.assertIn("running", await self.run_command("status"))
        controls = [item[6] for item in self.plc.requests if item[5] == 0xF1]
        self.assertEqual(controls, [2, 1, 6])

    async def test_pause_and_reset_aliases(self):
        await self.run_command("pause")
        await self.run_command("reset")
        controls = [item[6] for item in self.plc.requests if item[5] == 0xF1]
        self.assertEqual(controls, [2, 6])

    async def test_info(self):
        self.assertEqual(await self.run_command("info"), "Ace 22, firmware 4.03")

    async def test_info_shows_the_program_name(self):
        self.plc.program_name = b"StackLightSFC.viof"
        expected = "Ace 22, firmware 4.03, program StackLightSFC.viof"
        self.assertEqual(await self.run_command("info"), expected)

    async def test_info_leaves_out_a_doubtful_program_name(self):
        for name in (b"not a program", b"\x01\x02.viof", b"\xe9.viof", b""):
            with self.subTest(name=name):
                self.plc.program_name = name
                output = await self.run_command("info")
                self.assertEqual(output, "Ace 22, firmware 4.03")
        self.plc.refuse = {0x0A}
        self.assertEqual(await self.run_command("info"), "Ace 22, firmware 4.03")

    async def test_reply_without_length_is_accepted(self):
        self.plc.zero_length = True
        self.assertEqual(await self.run_command("info"), "Ace 22, firmware 4.03")

    async def test_endless_input_does_not_hang(self):
        session = AsyncMock()
        session.read.return_value = bytes.fromhex("56ffff00071415") * 36
        with self.assertRaisesRegex(protocol.ProtocolError, "no reply"):
            await protocol.exchange(session, protocol.frame(0xF3), attempts=1)

    async def test_unused_data_log(self):
        self.plc.log_setup = bytes.fromhex("ffffff7f01")
        self.assertIn("not set up", await self.run_command("datalog 0 all"))

    async def test_bootloader_replies_are_not_delayed(self):
        reply = bytes.fromhex("56ff000b6afb06600017ae")  # From a real Ace 11.
        session = AsyncMock()
        session.read.side_effect = [reply]
        self.assertEqual(await protocol._receive(session, 0xFB, 1), reply)

    async def test_silence_is_retried_then_reported(self):
        self.plc.silent = 1
        self.assertIn("running", await self.run_command("status"))
        self.plc.silent = 3
        with self.assertRaisesRegex(CommandError, "no reply"):
            await self.run_command("status")

    async def test_refusal_is_reported(self):
        self.plc.refuse = {0xF1}
        with self.assertRaisesRegex(CommandError, "refused"):
            await self.run_command("start")

    async def test_program_needs_confirmation(self):
        with self.assertRaises(ConfirmationRequired):
            await self.run_command(f"program {quote(self.compiled)}")
        self.assertEqual(self.plc.requests, [])

    async def test_program_sends_every_frame_in_order(self):
        output = await self.run_command(f"program {quote(self.compiled)} confirm")
        self.assertIn("checksum verified", output)
        expected = protocol.parse_vcompiled(PROGRAM)
        self.assertEqual(self.plc.requests[: len(expected)], expected)

    async def test_program_stops_at_first_refusal(self):
        self.plc.refuse = {0x01}
        with self.assertRaisesRegex(CommandError, "step 3 of 5.*incomplete"):
            await self.run_command(f"program {quote(self.compiled)} confirm")
        self.assertNotIn(0xF6, [item[5] for item in self.plc.requests])

    async def test_checksum_mismatch_is_an_error(self):
        self.plc.corrupt_checksum = True
        with self.assertRaisesRegex(CommandError, "does not match"):
            await self.run_command(f"program {quote(self.compiled)} confirm")

    async def test_failed_compile_leaves_plc_unchanged(self):
        vio = self.directory / "x.vio"
        vio.write_text('<Tree><leaf index="0" Type="Ace 22" /></Tree>')
        failure = compiler.CompileError("bad tag")
        with (
            patch.object(compiler, "find_vbuilder"),
            patch.object(compiler, "compile_vio", side_effect=failure),
            self.assertRaisesRegex(CommandError, "PLC not changed. bad tag"),
        ):
            await self.run_command(f"program {quote(vio)} confirm")
        self.assertEqual({item[5] for item in self.plc.requests}, {0x14})

    async def test_vio_outside_linux_explains_the_alternative(self):
        with (
            patch.object(compiler.sys, "platform", "win32"),
            self.assertRaisesRegex(CommandError, "PLC not changed.*vCompiled"),
        ):
            await self.run_command("program x.vio confirm")
        self.assertEqual(self.plc.requests, [])

    def sent(self, opcode):
        """Return the payload of each request with this opcode."""
        return [item[6:].hex() for item in self.plc.requests if item[5] == opcode]

    async def test_mode_and_step(self):
        self.assertIn("debug mode", await self.run_command("mode debug"))
        for direction in ("into", "out", "over"):
            await self.run_command(f"step {direction}")
        self.assertIn("run mode", await self.run_command("mode run"))
        self.assertEqual(self.sent(0xF0), ["02", "01"])
        self.assertEqual(self.sent(0xF1), ["03", "04", "05"])

    async def test_debug_reports(self):
        self.assertRegex(await self.run_command("callstack"), r"0 +7 +1\n +1 +3 +0")
        errors = await self.run_command("errors")
        self.assertRegex(errors, r"error +7 +1 +Divide by zero")
        self.assertRegex(errors, r"warning +8 +2 +Excessive logic time")
        self.plc.checksum = bytes.fromhex("c90002d5")
        checksum = await self.run_command("checksum")
        self.assertEqual(checksum, "Program checksum 185801, module 0")

    async def test_breakpoints(self):
        self.assertEqual(await self.run_command("breakpoints"), "No breakpoints")
        self.plc.requests.clear()
        await self.run_command("set breakpoints 3,7")
        self.assertIn("rungs 3, 7", await self.run_command("breakpoints"))
        await self.run_command("clear breakpoints")
        self.assertEqual(await self.run_command("breakpoints"), "No breakpoints")
        self.assertEqual(
            self.sent(0xF4)[:1] + self.sent(0xF4)[2:],
            ["010004ffff0008ffff" + "f" * 32, "01" + "f" * 48, "00" + "f" * 48],
        )
        with self.assertRaisesRegex(CommandError, "at most 6"):
            await self.run_command("set breakpoints 1,2,3,4,5,6,7")

    async def test_tag_lists_stop_at_end_marker(self):
        tags = await self.run_command("tags")
        self.assertRegex(tags, r"1 +InBitB1 +bit +1 +0x0002 +01 00 .*\n2 +OutBitC1")
        self.assertEqual(self.sent(0x0A), ["0001", "0002", "0003", "0004"])
        self.assertIn("myTimer", await self.run_command("subroutine tags"))
        self.assertEqual(self.sent(0x0B), ["0001", "0002"])
        self.assertEqual(await self.run_command("tag count"), "3 global tags")

    async def test_read_value(self):
        self.assertEqual(await self.run_command("read bit 1 0x40"), "1")
        self.plc.value = bytes.fromhex("fffe")
        self.assertEqual(await self.run_command("read i16 2"), "-2")
        self.plc.value = bytes.fromhex("3fc00000")
        self.assertEqual(await self.run_command("read float 0"), "1.5")
        for text in ("read bit 1", "read u8 1 1"):
            with self.assertRaisesRegex(CommandError, "mask"):
                await self.run_command(text)

    async def test_write_output(self):
        await self.run_command("output 6 on")
        await self.run_command("output all off")
        await self.run_command("write bit 2 0x100 on")
        self.assertEqual(
            self.sent(0x11),
            [
                "010001000009010000010020000001",
                "01000100000901000001003f000000",
                "010001000009010000020100000001",
            ],
        )

    async def test_clock(self):
        output = await self.run_command("set time 2026-12-23 14:30:05")
        self.assertEqual(output, "PLC time is now 2026-12-23 14:30:05")
        self.assertIn("2026-12-23 14:30:05", await self.run_command("time"))
        await self.run_command("set time")
        gap = datetime.now() - protocol.CLOCK_EPOCH
        self.assertLess(gap.total_seconds() - self.plc.clock, 5)
        for text in ("set time 2026-12-23", "set time 2026-13-01 10:00"):
            with self.assertRaises(CommandError):
                await self.run_command(text)

    async def test_ip_address(self):
        self.assertEqual(await self.run_command("ip"), "IP address 192.168.1.10")
        output = await self.run_command("set ip 10.0.0.5")
        self.assertEqual(output, "IP address is now 10.0.0.5")

    async def test_data_log(self):
        self.assertIn("2 records of 6 bytes", await self.run_command("datalog 0"))
        output = await self.run_command("datalog 0 all")
        self.assertRegex(output, r"0 +2014-01-01 00:01:00 +34 12\n +1 ")
        with self.assertRaisesRegex(CommandError, "below 2"):
            await self.run_command("datalog 0 2")

    async def test_calibrate_and_erase_need_confirmation(self):
        for text in ("calibrate 1,2 100 first", "erase", "erase 1", "firmware x.vbl"):
            with self.assertRaises(ConfirmationRequired):
                await self.run_command(text)
        self.assertEqual(self.plc.requests, [])
        await self.run_command("calibrate 1,2 100 first confirm")
        self.assertEqual(self.sent(0xCA), ["0003000042c800"])
        await self.run_command("erase confirm")
        self.assertEqual([item[5] for item in self.plc.requests[1:]], [0xF1, 0xAA])
        for text in ("checksum", "tag count"):
            self.assertEqual(await self.run_command(text), "No program")

    async def test_send_shows_any_reply(self):
        self.plc.refuse = {0xE0}
        output = await self.run_command("send E0 0001")
        self.assertIn("56 ff ff 00 08 e0 00 01", output)
        self.assertIn("e0 15", output)
        self.assertIn("08 0b 00 01", await self.run_command("send 0B 0001"))
        for text in ("send F", "send F3F3", "send G0"):
            with self.subTest(text=text), self.assertRaises(CommandError):
                await self.run_command(text)
        with self.assertRaisesRegex(CommandError, "erase command"):
            await self.run_command("send AA")

    async def test_module_routing(self):
        await self.run_command("errors 1")
        await self.run_command("read bit 1 1 --module 2")
        self.assertEqual(
            [item[1:3].hex() for item in self.plc.requests], ["0fff", "1fff"]
        )

    async def update_firmware(self, options="", path=None):
        records = None
        if path is None:
            path = self.directory / "x.vbl"
            data, records = vbl()
            path.write_bytes(data)
        with (
            patch.object(commands, "plc_ports", self.plc.ports),
            patch.object(commands, "SETTLE_WAIT", 0),
        ):
            output = await self.run_command(f"firmware {quote(path)} {options} confirm")
        return output, records

    def opcodes(self):
        """Return the opcode of each request, without the many data records."""
        return [item[5] for item in self.plc.requests if item[5] != 0xFB]

    async def test_firmware_waits_for_the_restart(self):
        self.plc.erase_time = 0.3
        output, records = await self.update_firmware()
        self.assertIn("4.03 installed", output)
        self.assertEqual(self.plc.firmware, records)
        self.assertEqual(
            self.opcodes(), [0x14, 0xF1, 0xF9, 0xFA, 0xFF, 0xFD, 0xFC, 0x14]
        )
        self.assertEqual(self.plc.mistakes, [])

    async def test_firmware_failure_explains_retry(self):
        self.plc.refuse = {0xFD}
        with self.assertRaisesRegex(CommandError, "--retry ace"):
            await self.update_firmware()
        self.assertNotIn(0xFC, self.opcodes())
        self.plc.refuse = set()
        self.plc.requests.clear()
        await self.update_firmware("--retry ace")
        self.assertEqual(self.opcodes(), [0xFA, 0xFF, 0xFD, 0xFC, 0x14])
        self.assertEqual(self.plc.mistakes, [])

    async def test_firmware_retry_with_firmware_still_running(self):
        await self.update_firmware("--retry ace")
        self.assertEqual(self.opcodes(), [0xFA, 0xF9, 0xFA, 0xFF, 0xFD, 0xFC, 0x14])
        self.assertEqual(self.plc.mistakes, [])

    async def test_firmware_stops_if_the_erase_is_refused(self):
        self.plc.bootloader, self.plc.refuse = True, {0xFA}
        with (
            patch.object(self.app, "_enter_bootloader") as enter,
            self.assertRaisesRegex(CommandError, "refused the erase"),
        ):
            await self.update_firmware("--retry ace")
        self.assertEqual(self.opcodes(), [0xFA] * 4)
        self.assertEqual(enter.await_count, 4)

    async def test_firmware_rejects_unknown_plc_and_bad_file(self):
        bad = self.directory / "bad.vbl"
        bad.write_bytes(b"nothing useful")
        with self.assertRaisesRegex(CommandError, "PLC not changed"):
            await self.run_command(f"firmware {quote(bad)} confirm")
        self.plc.module_words = (0x2000, 0x43, 0, 0, 0, 0, 0, 0)
        with self.assertRaisesRegex(CommandError, "0x2000 is not supported"):
            await self.update_firmware()
        self.assertEqual({item[5] for item in self.plc.requests}, {0x14})

    async def test_restart_never_takes_another_plc(self):
        self.app._open = opened = AsyncMock()
        self.app.device = "/dev/gone"
        seen = [["/dev/other", "/dev/gone"], ["/dev/other"], ["/dev/other"]]
        ports = AsyncMock(side_effect=[*seen, ["/dev/other", "/dev/renamed"]])
        with (
            patch.object(commands, "plc_ports", ports),
            patch.object(commands.asyncio, "sleep"),
        ):
            await self.app._follow_restart({"/dev/other"})
        opened.assert_awaited_once_with("/dev/renamed")

    @unittest.skipUnless(
        os.environ.get("CTVELOCIO_VBUILDER") and os.environ.get("CTVELOCIO_TEST_VIO"),
        "set CTVELOCIO_VBUILDER and CTVELOCIO_TEST_VIO (an Ace 22 project)",
    )
    async def test_real_vio_project(self):
        vio = os.environ["CTVELOCIO_TEST_VIO"]
        output = await self.run_command(f"program {quote(vio)} confirm")
        self.assertIn("checksum verified", output)
        self.plc.module_words = (0x1000, 0x43, 0xFFFF, 0xFFFF, 198, 0, 0, 0)
        self.plc.requests.clear()
        with self.assertRaisesRegex(CommandError, "PLC not changed.*Ace 22.*Ace 11"):
            await self.run_command(f"program {quote(vio)} confirm")
        self.assertEqual({item[5] for item in self.plc.requests}, {0x14})


if __name__ == "__main__":
    unittest.main()
