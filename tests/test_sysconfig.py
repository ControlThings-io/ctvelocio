"""Tests of the computer setup, without changing this computer."""

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from ctvelocio import commands, sysconfig


class SysconfigTests(unittest.TestCase):
    """Check the rule, the warning, and the command."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.rules = Path(folder.name)
        self.active = 0  # What systemctl returns; 0 means running.
        self.failing = None
        self.ran = []
        for target, name, value in (
            (sysconfig, "RULES", self.rules),
            (sysconfig.sys, "platform", "linux"),
            (sysconfig.subprocess, "run", self.run_command),
            (sysconfig.shutil, "which", lambda name: f"/usr/bin/{name}"),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(
            sysconfig.os, "geteuid", lambda: 1000, create=True
        )  # Windows has no geteuid.
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_command(self, command, **options):
        """Stand in for subprocess.run."""
        if command[0] == "systemctl":
            return subprocess.CompletedProcess(command, self.active)
        self.ran.append(command)
        if self.failing in command:
            raise subprocess.CalledProcessError(1, command)
        if "install" in command:
            (self.rules / "70-ctvelocio.rules").write_text(
                Path(command[-2]).read_text()
            )
        return subprocess.CompletedProcess(command, 0)

    def call(self, answer="", *arguments):
        """Run the command with one typed answer; return its status and output."""
        output = io.StringIO()
        with (
            patch("sys.stdin", io.StringIO(answer)),
            redirect_stdout(output),
            redirect_stderr(output),
        ):
            status = sysconfig.main(list(arguments))
        return status, output.getvalue()

    def test_rule_names_the_plc(self):
        vendor, product = commands.USB_ID
        self.assertIn(f'{{idVendor}}=="{vendor:04x}"', sysconfig.RULE)
        self.assertIn(f'{{idProduct}}=="{product:04x}"', sysconfig.RULE)

    def test_install_ends_the_warning(self):
        self.assertIn("ctvelocio sysconfig", sysconfig.warning())
        status, output = self.call("y\n")
        self.assertEqual(status, 0, output)
        self.assertEqual([item[0] for item in self.ran], ["sudo", "sudo"])
        self.assertIsNone(sysconfig.warning())
        status, output = self.call()
        self.assertEqual((status, len(self.ran)), (0, 2))
        self.assertIn("Already set up", output)

    def test_nothing_changes_without_a_yes(self):
        for answer in ("", "\n", "n\n"):
            status, output = self.call(answer)
            self.assertEqual(status, 1)
            self.assertIn("Nothing was changed", output)
        self.assertEqual(self.ran, [])

    def test_failures_are_reported(self):
        self.failing = "udevadm"
        self.assertIn("did not reload", self.call("y\n")[1])
        (self.rules / "70-ctvelocio.rules").unlink()
        self.failing = "install"
        status, output = self.call("y\n")
        self.assertEqual(status, 1)
        self.assertIn("was not installed", output)

    def test_warning_only_when_needed(self):
        rule = self.rules / "99-mine.rules"
        rule.write_text("# " + sysconfig.RULE.splitlines()[-1])
        self.assertIsNotNone(sysconfig.warning())
        rule.write_text(sysconfig.RULE.splitlines()[-1].replace("1cbe", "1CBE"))
        self.assertIsNone(sysconfig.warning())
        rule.unlink()
        self.active = 3
        self.assertIsNone(sysconfig.warning())
        self.active = 0
        for system in ("darwin", "win32"):
            with patch.object(sysconfig.sys, "platform", system):
                self.assertIsNone(sysconfig.warning())
                self.assertEqual(self.call()[0], 0)
        self.assertEqual(self.ran, [])

    def test_command_line(self):
        with patch.object(commands.sys, "argv", ["ctvelocio", "sysconfig"]):
            with patch.object(sysconfig, "main", return_value=0) as main:
                with self.assertRaises(SystemExit) as stop:
                    commands.main()
        main.assert_called_once_with([])
        self.assertEqual(stop.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
