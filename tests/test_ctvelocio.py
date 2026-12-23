"""Tests against a simulated PLC, through ctui's real dispatcher."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ctui import CommandError, ConfirmationRequired, MemoryHistory
from fake_plc import FakePlc

from ctvelocio import compiler, protocol
from ctvelocio.commands import CtvelocioApp


def vcompiled(*bodies: bytes) -> bytes:
    """Build a compiled program file from opcodes and payloads."""
    frames = [b"\x56\xff\xff\0\0" + body for body in bodies]
    records = b"".join(bytes([len(item)]) + item for item in frames)
    return b"\0\0\0\x9d" + len(frames).to_bytes(4, "big") + records


PROGRAM = vcompiled(
    b"\xf1\x02", b"\xaa", b"\x01\0\x01\x09", b"\xf6\xc9\0\x02\xd5", b"\xf1\x01"
)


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

    async def test_reply_without_length_is_accepted(self):
        self.plc.zero_length = True
        self.assertEqual(await self.run_command("info"), "Ace 22, firmware 4.03")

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
            await self.run_command(f"program {self.compiled}")
        self.assertEqual(self.plc.requests, [])

    async def test_program_sends_every_frame_in_order(self):
        output = await self.run_command(f"program {self.compiled} confirm")
        self.assertIn("checksum verified", output)
        expected = protocol.parse_vcompiled(PROGRAM)
        self.assertEqual(self.plc.requests[: len(expected)], expected)

    async def test_program_stops_at_first_refusal(self):
        self.plc.refuse = {0x01}
        with self.assertRaisesRegex(CommandError, "step 3 of 5.*incomplete"):
            await self.run_command(f"program {self.compiled} confirm")
        self.assertNotIn(0xF6, [item[5] for item in self.plc.requests])

    async def test_checksum_mismatch_is_an_error(self):
        self.plc.corrupt_checksum = True
        with self.assertRaisesRegex(CommandError, "does not match"):
            await self.run_command(f"program {self.compiled} confirm")

    async def test_failed_compile_leaves_plc_unchanged(self):
        vio = self.directory / "x.vio"
        vio.write_text('<Tree><leaf index="0" Type="Ace 22" /></Tree>')
        failure = compiler.CompileError("bad tag")
        with (
            patch.object(compiler, "find_vbuilder"),
            patch.object(compiler, "compile_vio", side_effect=failure),
            self.assertRaisesRegex(CommandError, "PLC not changed. bad tag"),
        ):
            await self.run_command(f"program {vio} confirm")
        self.assertEqual({item[5] for item in self.plc.requests}, {0x14})

    @unittest.skipUnless(
        os.environ.get("CTVELOCIO_VBUILDER") and os.environ.get("CTVELOCIO_TEST_VIO"),
        "set CTVELOCIO_VBUILDER and CTVELOCIO_TEST_VIO (an Ace 22 project)",
    )
    async def test_real_vio_project(self):
        vio = os.environ["CTVELOCIO_TEST_VIO"]
        output = await self.run_command(f"program {vio} confirm")
        self.assertIn("checksum verified", output)
        self.plc.module_words = (0x1000, 0x43, 0xFFFF, 0xFFFF, 198, 0, 0, 0)
        self.plc.requests.clear()
        with self.assertRaisesRegex(CommandError, "PLC not changed.*Ace 22.*Ace 11"):
            await self.run_command(f"program {vio} confirm")
        self.assertEqual({item[5] for item in self.plc.requests}, {0x14})


if __name__ == "__main__":
    unittest.main()
