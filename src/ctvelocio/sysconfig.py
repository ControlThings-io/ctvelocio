"""One-time setup of the computer, run as ``ctvelocio sysconfig``.

Only Linux needs any. There, ModemManager checks each new serial port for a modem, and a
Velocio PLC looks like one. A udev rule tells it to leave the PLC alone, so that it cannot
send anything to the PLC when the USB port reappears during a firmware update.
"""

import argparse
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

RULES = Path("/etc/udev/rules.d")
RULE_FILE = RULES / "70-ctvelocio.rules"
RULE = """\
# Installed by "ctvelocio sysconfig". To undo it, delete this file.
# Stops ModemManager from checking whether a Velocio PLC is a modem.
ACTION!="remove", ATTRS{idVendor}=="1cbe", ATTRS{idProduct}=="0002", \
ENV{ID_MM_DEVICE_IGNORE}="1"
"""
RELOAD = ["udevadm", "control", "--reload"]


def _rule_installed() -> bool:
    """Look for this rule, or one like it that the user wrote."""
    for path in RULES.glob("*.rules"):
        try:
            lines = path.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            if line.lstrip().startswith("#"):
                continue
            if "1cbe" in line.lower() and "ID_MM_DEVICE_IGNORE" in line:
                return True
    return False


def _modemmanager_running() -> bool:
    """Ask systemd; without systemd, assume that it is not running."""
    try:
        done = subprocess.run(
            ["systemctl", "is-active", "--quiet", "ModemManager"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def warning() -> str | None:
    """Return a warning if this computer could disturb a PLC, otherwise None."""
    if sys.platform != "linux" or _rule_installed() or not _modemmanager_running():
        return None
    return (
        "Warning: ModemManager is running and may send data to the PLC, which could "
        'disturb a firmware update.\nRun "ctvelocio sysconfig" in a terminal to stop that.'
    )


def main(arguments: list[str]) -> int:
    """Run the command and return its exit status."""
    argparse.ArgumentParser(
        prog="ctvelocio sysconfig",
        description="Set up this computer for Velocio PLCs. On Linux, this installs a "
        "udev rule that keeps ModemManager away from the PLC. It shows the change and "
        "asks before making it. Windows and macOS need no setup.",
    ).parse_args(arguments)
    if sys.platform != "linux":
        print("This computer needs no setup. Only Linux does.")
        return 0
    if _rule_installed():
        print("Already set up: ModemManager is told to ignore Velocio PLCs.")
        return 0
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder, RULE_FILE.name)
        source.write_text(RULE)
        return _install(source)


def _install(source: Path) -> int:
    """Show the rule and the commands, ask, and run them."""
    sudo = [] if os.geteuid() == 0 else ["sudo"]
    install = [*sudo, "install", "-D", "-m", "644", str(source), str(RULE_FILE)]
    reload = [*sudo, *RELOAD]
    print(
        "ModemManager checks new serial ports for modems, and could send data to a PLC\n"
        f"during a firmware update. This rule makes it ignore Velocio PLCs.\n\n"
        f"{RULE_FILE}:\n\n{RULE}\n"
        f"It will be installed with:\n\n"
        f"  {shlex.join(install)}\n  {shlex.join(reload)}\n"
    )
    if sudo and not shutil.which("sudo"):
        print("sudo was not found. Run this command as root.", file=sys.stderr)
        return 1
    try:
        answer = input("Install it? [y/N] ")
    except EOFError:
        answer = ""
        print()
    if answer.strip().lower() not in ("y", "yes"):
        print("Nothing was changed.")
        return 1
    try:
        subprocess.run(install, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"The rule was not installed: {error}", file=sys.stderr)
        return 1
    try:
        subprocess.run(reload, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        print(
            f"The rule was installed, but udev did not reload its rules: {error}\n"
            "Restart the computer to use it.",
            file=sys.stderr,
        )
        return 1
    print("Done. If a PLC is plugged in, unplug it and plug it in again.")
    return 0
