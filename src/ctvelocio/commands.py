"""Typed UI/CLI commands and the lifecycle of one PLC connection.

The connection lock covers complete operations, so concurrent UI commands cannot
mix replies or interrupt a program download.
"""

import asyncio
import os
import sys
from datetime import datetime
from importlib.metadata import version
from ipaddress import IPv4Address
from pathlib import Path

import serialx
from ctui import (
    Argument,
    CommandError,
    CompletionItem,
    CtuiApp,
    HexBytes,
    PathCompleter,
    command,
)
from tabulate import tabulate

from ctvelocio import compiler, firmware, protocol, sysconfig

USB_ID = (0x1CBE, 0x0002)
SERIAL_ERRORS = (OSError, ValueError, serialx.SerialException)
PROGRAM_SUFFIXES = (".vio", ".vcompiled")
TAG_LIMIT = 4096  # Stops a tag listing if the PLC never marks the end.
RESTART_BEGINS = 8.0  # Seconds to wait for the USB port to go away.
REBOOT_WAIT = 15.0  # Seconds to wait for the USB port to come back.
SETTLE_WAIT = 0.5  # Seconds to leave the port alone once it is back.
FAMILIES = {"ace": firmware.ACE, "branch": firmware.BRANCH}
GUARDED = {
    protocol.ERASE_PROGRAM: "erase",
    protocol.CALIBRATE: "calibrate",
    protocol.ACTIVATE_BOOTLOADER: "firmware",
    protocol.ERASE_FIRMWARE: "firmware",
    protocol.WRITE_FIRMWARE: "firmware",
    protocol.START_FIRMWARE: "firmware",
    protocol.VERIFY_FIRMWARE: "firmware",
    protocol.FIRST_FIRMWARE: "firmware",
}
STEPS = {
    "into": protocol.STEP_INTO,
    "out": protocol.STEP_OUT,
    "over": protocol.STEP_OVER,
}
MODULE = Argument(
    help="Module number (default: 0, the main CPU)",
    validator=lambda value: 0 <= value < len(protocol.ROUTING),
)


class HexByte(bytes):
    """One byte in hex. HexBytes would take 0B for the start of a binary number."""

    def __new__(cls, text: str | bytes) -> "HexByte":
        """Convert text, keeping bytes as they are."""
        if isinstance(text, str):
            text = bytes.fromhex(text.lower().removeprefix("0x"))
        return super().__new__(cls, text)


class Number(int):
    """A whole number typed in decimal, or in hexadecimal with 0x."""

    def __new__(cls, text: str | int) -> "Number":
        """Convert text, keeping plain numbers as they are."""
        return super().__new__(cls, int(text, 0) if isinstance(text, str) else text)


def number(help: str, low: int, high: int) -> Argument:
    """Describe a numeric argument and its limits."""
    return Argument(
        help=help,
        validator=lambda value: low <= value <= high or f"Must be from {low} to {high}",
    )


TAG_INDEX = number("The tag's data index, such as 1 or 0x10", 0, 0x7FFF)
TAG_MASK = number("For a bit: its mask within that index, such as 0x20", 1, 0xFFFF)


async def device_suggestions(_context) -> list[CompletionItem]:
    """Suggest serial ports, naming each device's maker and product."""
    try:
        ports = await serialx.async_list_serial_ports()
    except (OSError, serialx.SerialException):
        return []
    return [
        CompletionItem(
            port.resolved_device or port.device,
            " | ".join(filter(None, (port.manufacturer, port.product))) or "Serial",
        )
        for port in ports
    ]


async def plc_ports() -> list[str]:
    """Return the serial ports that belong to Velocio PLCs."""
    return [
        port.resolved_device or port.device
        for port in await serialx.async_list_serial_ports()
        if (port.vid, port.pid) == USB_ID
    ]


class CtvelocioApp(CtuiApp):
    """Control and program one Velocio PLC over its USB port."""

    name = "ctvelocio"
    version = version("ctvelocio")
    description = "Control and program Velocio PLCs"
    prompt = "ctvelocio> "
    cli_help_intro = (
        "Run without arguments to open the interactive UI.\n"
        "Run ctvelocio sysconfig once on Linux, to keep ModemManager away from the PLC."
    )
    app_id = "io.controlthings.ctvelocio"

    def __init__(self, **kwargs):
        """Initialize runtime state; forward service configuration to CtuiApp."""
        super().__init__(**kwargs)
        self.session: serialx.AsyncSerial | None = None
        self.device: str | None = None
        self._lock = asyncio.Lock()
        self.statusbar = self.connection_status

    def connection_status(self) -> str:
        """Return the connected device for the status bar."""
        return f"Connection: {self.device or 'disconnected'}"

    def on_ready(self) -> None:
        """Show a problem with this computer's setup when the screen opens."""
        if warning := sysconfig.warning():
            self.layout.set_output(warning)

    async def on_stop(self) -> None:
        """Release the serial port on exit."""
        async with self._lock:
            await self._close()

    async def _close(self) -> None:
        """Close the port while holding the lock; clear state even on failure."""
        try:
            if self.session is not None:
                await self.session.close()
        finally:
            self.session = self.device = None

    def _require_session(self) -> serialx.AsyncSerial:
        """Return the open port or explain how to open one."""
        if self.session is None:
            raise CommandError("Not connected. Use the connect command first.")
        return self.session

    async def _exchange(self, request: bytes, **options) -> bytes:
        """Send one request, turning failures into command errors."""
        session = self._require_session()
        try:
            return await protocol.exchange(session, request, **options)
        except (protocol.ProtocolError, *SERIAL_ERRORS) as error:
            raise CommandError(str(error)) from error

    async def _ask(
        self, opcode: int, payload: bytes = b"", module: int = 0, decode=bytes
    ):
        """Send one request while holding the lock and return its decoded reply."""
        request = protocol.frame(opcode, payload, protocol.routing(module))
        reply = await self._exchange(request)
        try:
            return decode(reply)
        except protocol.ProtocolError as error:
            raise CommandError(str(error)) from error

    @command
    async def devices(self) -> str:
        """List serial devices and mark the Velocio PLCs."""
        try:
            ports = await serialx.async_list_serial_ports()
        except (OSError, serialx.SerialException) as error:
            raise CommandError(f"Could not list serial devices: {error}") from error
        rows = [
            (
                port.resolved_device or port.device,
                port.manufacturer or "",
                port.product or "",
                "yes" if (port.vid, port.pid) == USB_ID else "",
            )
            for port in ports
        ]
        return tabulate(
            sorted(rows), headers=["DEVICE", "MANUFACTURER", "PRODUCT", "VELOCIO"]
        )

    @command(
        arguments={
            "device": Argument(
                help="Serial device path; omit to find the PLC by its USB ID",
                completer=device_suggestions,
            )
        }
    )
    async def connect(self, device: str = "") -> str:
        """Connect to a PLC over USB."""
        async with self._lock:
            if self.session is not None:
                raise CommandError("Already connected. Use the close command first.")
            try:
                if not device:
                    found = await plc_ports()
                    if len(found) != 1:
                        raise CommandError(
                            f"Found {len(found)} Velocio PLCs. Name a device path."
                        )
                    device = found[0]
                await self._open(device)
            except SERIAL_ERRORS as error:
                raise CommandError(f"Could not connect to {device}: {error}") from error
            return f"Connected to {device}"

    async def _open(self, device: str) -> None:
        """Open a serial port as the current connection."""
        session = serialx.async_serial_for_url(
            device,
            baudrate=115200,
            parity=serialx.Parity.NONE,
            stopbits=serialx.StopBits.ONE,
            byte_size=8,
        )
        await session.open()
        self.session, self.device = session, device

    @command
    async def close(self) -> str:
        """Close the connection."""
        async with self._lock:
            self._require_session()
            device = self.device
            try:
                await self._close()
            except (OSError, serialx.SerialException) as error:
                raise CommandError(f"Could not close {device}: {error}") from error
            return f"Closed {device}"

    @command(arguments={"module": MODULE})
    async def info(self, module: int = 0) -> str:
        """Show the PLC's model, firmware version, and program file name.

        The name is left out if the PLC does not give one where an Ace 11 does.
        """
        async with self._lock:
            session = self._require_session()
            try:
                found = await protocol.read_module(session, module)
            except (protocol.ProtocolError, *SERIAL_ERRORS) as error:
                raise CommandError(str(error)) from error
            text = f"{found.name}, firmware {found.firmware}"
            program = None if module else await self._program_name(session)
            return f"{text}, program {program}" if program else text

    async def _program_name(self, session) -> str | None:
        """Read the program's file name while holding the lock, if there is one."""
        tag = protocol.PROGRAM_NAME_TAG.to_bytes(2, "big")
        request = protocol.frame(protocol.READ_TAG_NAME, tag)
        try:
            reply = await protocol.exchange(session, request, attempts=1)
        except (protocol.ProtocolError, *SERIAL_ERRORS):
            return None  # The model and firmware are still worth showing.
        return protocol.parse_program_name(reply)

    @command(arguments={"module": MODULE})
    async def status(self, module: int = 0) -> str:
        """Show whether the PLC is running, stopped, or faulted."""
        async with self._lock:
            return await self._status(module)

    async def _status(self, module: int) -> str:
        """Read and describe the state while holding the lock."""
        status = await self._ask(
            protocol.READ_STATUS, module=module, decode=protocol.Status.parse
        )
        return f"PLC is {status}"

    async def _control(
        self, action: int, module: int, done: str, opcode: int = protocol.PAC_CONTROL
    ) -> str:
        """Send one control action, then report the state that results."""
        async with self._lock:
            await self._ask(opcode, bytes([action]), module)
            return f"{done}. {await self._status(module)}"

    @command(arguments={"module": MODULE})
    async def start(self, module: int = 0) -> str:
        """Start the PLC's program."""
        return await self._control(protocol.START, module, "Start accepted")

    @command(arguments={"module": MODULE}, aliases=("pause",))
    async def stop(self, module: int = 0) -> str:
        """Stop (pause) the PLC's program."""
        return await self._control(protocol.STOP, module, "Stop accepted")

    @command(arguments={"module": MODULE}, aliases=("reset",))
    async def restart(self, module: int = 0) -> str:
        """Restart (reset) the PLC's program from the beginning."""
        return await self._control(protocol.RESTART, module, "Restart accepted")

    @command(
        arguments={
            "mode": Argument(help="run or debug", choices=("run", "debug")),
            "module": MODULE,
        }
    )
    async def mode(self, mode: str, module: int = 0) -> str:
        """Enter debug mode, or leave it for run mode.

        Debug mode is needed for breakpoints and stepping.
        """
        value = protocol.DEBUG_MODE if mode == "debug" else protocol.RUN_MODE
        return await self._control(
            value, module, "Mode change accepted", protocol.SET_MODE
        )

    @command(
        arguments={
            "direction": Argument(help="into, out, or over", choices=tuple(STEPS)),
            "module": MODULE,
        }
    )
    async def step(self, direction: str, module: int = 0) -> str:
        """Step into, out of, or over a subroutine in debug mode."""
        return await self._control(STEPS[direction], module, "Step accepted")

    @command(arguments={"module": MODULE})
    async def callstack(self, module: int = 0) -> str:
        """Show the rung and object at each level of the call stack."""
        async with self._lock:
            positions = await self._ask(
                protocol.READ_CALL_STACK, b"", module, protocol.parse_positions
            )
        rows = [(level, *position) for level, position in enumerate(positions)]
        return tabulate(rows, headers=["LEVEL", "RUNG", "OBJECT"])

    @command(arguments={"module": MODULE})
    async def errors(self, module: int = 0) -> str:
        """Show the PLC's log of program errors and warnings."""
        async with self._lock:
            entries = await self._ask(
                protocol.READ_ERRORS, b"", module, protocol.parse_errors
            )
        if not entries:
            return "No errors or warnings"
        return tabulate(entries, headers=["SEVERITY", "RUNG", "OBJECT", "PROBLEM"])

    @command(arguments={"module": MODULE})
    async def checksum(self, module: int = 0) -> str:
        """Show the checksum of the program in the PLC."""
        async with self._lock:
            total, number = await self._ask(
                protocol.READ_CHECKSUM, b"", module, protocol.parse_checksum
            )
        if (total, number) == protocol.ERASED_CHECKSUM:
            return "No program"
        return f"Program checksum {total}, module {number}"

    @command(arguments={"module": MODULE})
    async def breakpoints(self, module: int = 0) -> str:
        """List the rungs that have breakpoints."""
        payload = b"\0" + protocol.NO_ENTRY * 2 * protocol.MAX_BREAKPOINTS
        async with self._lock:
            rungs = await self._ask(
                protocol.BREAKPOINTS, payload, module, protocol.parse_breakpoints
            )
        if not rungs:
            return "No breakpoints"
        return f"Breakpoints at rungs {', '.join(map(str, rungs))}"

    @command(
        arguments={
            "rungs": Argument(help="Up to six rung numbers, such as 3,7,12"),
            "module": MODULE,
        }
    )
    async def set_breakpoints(self, rungs: list[int], module: int = 0) -> str:
        """Replace all breakpoints with the rungs given.

        Rungs are numbered as the status command shows them. Use debug mode for
        the program to stop at them.
        """
        await self._set_breakpoints(rungs, module)
        return f"Breakpoints set at rungs {', '.join(map(str, rungs))}"

    @command(arguments={"module": MODULE})
    async def clear_breakpoints(self, module: int = 0) -> str:
        """Remove all breakpoints."""
        await self._set_breakpoints([], module)
        return "Breakpoints cleared"

    async def _set_breakpoints(self, rungs: list[int], module: int) -> None:
        """Send the complete set of breakpoints."""
        try:
            payload = protocol.breakpoint_payload(rungs)
        except ValueError as error:
            raise CommandError(str(error)) from error
        async with self._lock:
            await self._ask(protocol.BREAKPOINTS, payload, module)

    @command(arguments={"module": MODULE})
    async def tags(self, module: int = 0) -> str:
        """List the PLC's global tags, asking for each in turn.

        TYPE, INDEX, and MASK are what the read command needs for that tag.
        """
        return await self._names(protocol.READ_TAG_NAME, module)

    @command(arguments={"module": MODULE})
    async def subroutine_tags(self, module: int = 0) -> str:
        """List the PLC's subroutine tag names, asking for each in turn."""
        return await self._names(protocol.READ_SUBROUTINE_TAG, module)

    async def _names(self, opcode: int, module: int) -> str:
        """Read names from 1 until the PLC marks the end of the list."""
        rows, note = [], ""
        subroutine = opcode == protocol.READ_SUBROUTINE_TAG

        def decode(reply):
            return protocol.parse_name(reply, subroutine)

        async with self._lock:
            for index in range(1, TAG_LIMIT + 1):
                self._show(f"Reading tag {index}")
                payload = index.to_bytes(2, "big")
                try:
                    found = await self._ask(opcode, payload, module, decode)
                except CommandError as error:
                    if not rows:
                        raise
                    note = f"\n\nStopped at tag {index}: {error}"
                    break
                if found is None:
                    break
                name, data = found
                described = () if subroutine else protocol.describe_tag(data)
                rows.append((index, name, *described, data.hex(" ")))
            else:
                note = f"\n\nStopped after {TAG_LIMIT} tags"
        if not rows:
            return "No tags"
        kinds = [] if subroutine else ["TYPE", "INDEX", "MASK"]
        headers = ["TAG", "NAME", *kinds, "RAW DATA"]
        return tabulate(rows, headers=headers, disable_numparse=True) + note

    @command(arguments={"module": MODULE})
    async def tag_count(self, module: int = 0) -> str:
        """Show how many global tags the PLC has."""
        async with self._lock:
            count = await self._ask(
                protocol.READ_GENERAL_DATA, b"", module, protocol.parse_count
            )
        return "No program" if count == 0xFFFF else f"{count} global tags"

    @command(
        arguments={
            "kind": Argument(help="Value type", choices=tuple(protocol.VALUE_TYPES)),
            "index": TAG_INDEX,
            "mask": TAG_MASK,
            "module": Argument(
                help=MODULE.help, validator=MODULE.validator, flags=("--module",)
            ),
        }
    )
    async def read(
        self, kind: str, index: Number, mask: Number | None = None, module: int = 0
    ) -> str:
        """Read the value of one tag by its type and place in memory.

        Tags are not read by name: the PLC wants the type and data index that
        the compiler gave the tag, and a mask as well for a bit.
        """
        if (kind == "bit") != (mask is not None):
            raise CommandError("Give a mask for a bit, and only for a bit")
        payload = protocol.read_payload(kind, index, mask or 0)
        async with self._lock:
            value = await self._ask(
                protocol.READ_DATA,
                payload,
                module,
                lambda reply: protocol.parse_value(reply, kind),
            )
        return str(value)

    @command(
        arguments={
            "index": TAG_INDEX,
            "mask": TAG_MASK,
            "state": Argument(help="on or off"),
            "module": MODULE,
        }
    )
    async def write_bit(
        self, index: Number, mask: Number, state: bool, module: int = 0
    ) -> str:
        """Turn on or off the bits in a mask at one data index.

        This is the request the old ctvelocio script used for outputs.
        """
        payload = protocol.write_bit_payload(index, mask, state)
        async with self._lock:
            await self._ask(protocol.WRITE_DATA, payload, module)
        return f"Bits {mask:#06x} at index {index} turned {'on' if state else 'off'}"

    @command(
        arguments={
            "output": Argument(
                help="Output 1 to 6, or all", choices=(*map(str, range(1, 7)), "all")
            ),
            "state": Argument(help="on or off"),
        }
    )
    async def output(self, output: str, state: bool) -> str:
        """Turn an output of an Ace 11 on or off.

        This is for an Ace 11 with six bit inputs. On other PLCs the outputs are
        at another index or mask; use write bit.
        """
        mask = 0x3F if output == "all" else 1 << (int(output) - 1)
        payload = protocol.write_bit_payload(1, mask, state)
        async with self._lock:
            await self._ask(protocol.WRITE_DATA, payload)
        name = "All outputs" if output == "all" else f"Output {output}"
        return f"{name} turned {'on' if state else 'off'}"

    @command
    async def time(self) -> str:
        """Show the PLC's date and time."""
        async with self._lock:
            when = await self._ask(protocol.READ_CLOCK, decode=protocol.parse_clock)
        return f"PLC time is {when}"

    @command(
        arguments={
            "date": Argument(help="YYYY-MM-DD (default: now)"),
            "time": Argument(help="HH:MM or HH:MM:SS"),
        }
    )
    async def set_time(self, date: str = "", time: str = "") -> str:
        """Set the PLC's clock to this computer's time, or to the one given."""
        if date and not time:
            raise CommandError("Give both a date and a time")
        async with self._lock:
            try:
                when = datetime.fromisoformat(f"{date} {time}") if date else None
                payload = protocol.clock_payload(when or datetime.now())
            except (TypeError, ValueError) as error:
                raise CommandError(f"Invalid date or time: {error}") from error
            await self._ask(protocol.SET_CLOCK, payload)
            when = await self._ask(protocol.READ_CLOCK, decode=protocol.parse_clock)
        return f"PLC time is now {when}"

    @command
    async def ip(self) -> str:
        """Show the PLC's IP address."""
        async with self._lock:
            return f"IP address {await self._ip()}"

    async def _ip(self) -> IPv4Address:
        """Read the IP address, whose reply has its own status value."""
        request = protocol.frame(protocol.IP_ADDRESS, protocol.IP_READ_PAYLOAD)
        reply = await self._exchange(request, accept=(protocol.IP_READ_REPLY,))
        try:
            return protocol.parse_ip(reply)
        except protocol.ProtocolError as error:
            raise CommandError(str(error)) from error

    @command(arguments={"address": Argument(help="Address such as 192.168.1.20")})
    async def set_ip(self, address: IPv4Address) -> str:
        """Set the PLC's IP address."""
        request = protocol.frame(protocol.IP_ADDRESS, protocol.ip_payload(address))
        accept = (protocol.ACK, protocol.IP_READ_REPLY)
        async with self._lock:
            await self._exchange(request, accept=accept)
            return f"IP address is now {await self._ip()}"

    @command(
        arguments={
            "log": number("Data log number, starting at 0", 0, 255),
            "record": Argument(help="A record number, starting at 0, or all"),
            "module": MODULE,
        }
    )
    async def datalog(self, log: int, record: str = "", module: int = 0) -> str:
        """Show a data log's setup, or read its records.

        The PLC does not say what type each value is, so values are shown as raw
        bytes, lowest byte first.
        """
        async with self._lock:
            setup = await self._ask(
                protocol.READ_LOG_SETUP, bytes([log]), module, protocol.LogSetup.parse
            )
            if setup.records == 0xFFFF:
                return f"Data log {log} is not set up"
            if not record:
                return (
                    f"Data log {setup.log}: {setup.records} records of "
                    f"{setup.record_size} bytes, {setup.elements} values each, "
                    f"{'with' if setup.timestamps else 'without'} date and time"
                )
            if record == "all":
                wanted = range(setup.records)
            elif record.isdecimal() and int(record) < setup.records:
                wanted = [int(record)]
            else:
                raise CommandError(
                    f"Give all, or a record number below {setup.records}"
                )
            rows = []
            for item in wanted:
                self._show(f"Reading record {item} of {setup.records}")
                payload = bytes([log]) + item.to_bytes(2, "big")
                when, values = await self._ask(
                    protocol.READ_LOG_RECORD,
                    payload,
                    module,
                    lambda reply: protocol.parse_log_record(reply, setup),
                )
                rows.append((item, when or "", values.hex(" ")))
        return tabulate(rows, headers=["RECORD", "TIME", "VALUES"])

    @command(
        arguments={
            "channels": Argument(help="Thermocouple channels, such as 1 or 1,2"),
            "celsius": Argument(help="The actual temperature now, in Celsius"),
            "point": Argument(
                help="first or second calibration point", choices=("first", "second")
            ),
        },
        confirmation="Change the PLC's thermocouple calibration: channels {channels}, "
        "{point} point, {celsius} °C?",
    )
    async def calibrate(self, channels: list[int], celsius: float, point: str) -> str:
        """Calibrate thermocouple inputs at one of two known temperatures.

        Put -- before the arguments if the temperature is below zero.
        """
        try:
            payload = protocol.calibration_payload(channels, celsius, point == "second")
        except (OverflowError, ValueError) as error:
            raise CommandError(str(error)) from error
        async with self._lock:
            await self._ask(protocol.CALIBRATE, payload)
        return f"Calibration {point} point accepted"

    @command(
        arguments={"module": MODULE},
        confirmation="Stop the PLC (or the module named) and erase its program?",
    )
    async def erase(self, module: int = 0) -> str:
        """Stop the PLC and erase its program."""
        async with self._lock:
            await self._ask(protocol.PAC_CONTROL, bytes([protocol.STOP]), module)
            await self._ask(protocol.ERASE_PROGRAM, module=module)
        return "Program erased"

    @command(
        arguments={
            "opcode": Argument(
                help="One byte in hex, such as F3",
                validator=lambda value: len(value) == 1 or "Give one byte in hex",
            ),
            "data": Argument(help="Payload in hex, such as 0001"),
            "module": Argument(
                help=MODULE.help, validator=MODULE.validator, flags=("--module",)
            ),
        }
    )
    async def send(
        self, opcode: HexByte, data: HexBytes = HexBytes(b""), module: int = 0
    ) -> str:
        """Send any command as raw bytes and show the whole reply.

        The header and length are added for you. Every reply is shown, including
        a refusal. The command is sent once, and nothing checks that it is safe.
        Erasing, calibration, and firmware have their own commands, which ask first.
        """
        if opcode[0] in GUARDED:
            raise CommandError(f"Use the {GUARDED[opcode[0]]} command for that")
        route = protocol.routing(module)
        try:
            request = protocol.frame(opcode[0], data, route)
        except ValueError as error:
            raise CommandError(str(error)) from error
        async with self._lock:
            reply = await self._exchange(request, attempts=1, accept=range(256))
        return f"Sent:     {request.hex(' ')}\nReceived: {reply.hex(' ')}"

    @command(
        arguments={
            "file": Argument(
                help="A Velocio .vbl firmware file",
                completer=PathCompleter(
                    file_filter=lambda path: path.suffix.lower() == ".vbl"
                ),
            ),
            "module": MODULE,
            "retry": Argument(
                help="Repeat a failed update. The PLC cannot be identified then, so "
                "name its family",
                choices=tuple(FAMILIES),
                flags=("--retry",),
            ),
        },
        confirmation="Erase the firmware of the PLC (or the module named) and install "
        "{file}? If this is interrupted, the PLC may stop working for good. Do not unplug it.",
    )
    async def firmware(self, file: Path, module: int = 0, retry: str = "") -> str:
        """Install Velocio firmware on one Ace or Branch module.

        Update a Branch's expansions first, last one first, and the main CPU
        last. The PLC's program is stopped. The file is checked completely before
        anything is erased.
        """
        async with self._lock:
            session = self._require_session()
            try:
                if retry:
                    family = FAMILIES[retry]
                else:
                    board = (await protocol.read_module(session)).board_type
                    if board not in firmware.BOARD_SECTIONS:
                        raise ValueError(f"PLC type {board:#06x} is not supported")
                    family = firmware.BOARD_SECTIONS[board]
                    if module:
                        await protocol.read_module(session, module)
                section = firmware.section_for(family, module)
                new, records = firmware.load_firmware(file, section)
                others = set(await plc_ports()) - {self.device}
                if self.device.startswith("/"):  # It may be a link to the port.
                    others.discard(os.path.realpath(self.device))
            except (protocol.ProtocolError, *SERIAL_ERRORS) as error:
                raise CommandError(f"PLC not changed. {error}") from error
            if not retry:
                for target in sorted({0, module}):
                    await self._ask(
                        protocol.PAC_CONTROL, bytes([protocol.STOP]), target
                    )
            try:
                route = protocol.routing(module)
                await self._install(records, route, others, bool(retry))
            except (protocol.ProtocolError, *SERIAL_ERRORS) as error:
                name = next(key for key, value in FAMILIES.items() if value == family)
                raise CommandError(
                    f"Firmware update failed: {error}. The PLC may have no working "
                    f"firmware. Leave it powered, connect again if needed, and run the "
                    f"command with --retry {name}."
                ) from error
            try:
                await self._follow_restart(others)
                found = await protocol.read_module(self.session, module)
            except (protocol.ProtocolError, *SERIAL_ERRORS) as error:
                raise CommandError(
                    f"Firmware {new} was accepted, but the PLC did not come back: "
                    f"{error}. Turn it off and on, then use connect and info."
                ) from error
            return f"Firmware {new} installed. PLC reports {found.firmware}"

    async def _install(
        self,
        records: list[tuple[int, bytes]],
        route: int,
        others: set[str],
        in_bootloader: bool,
    ) -> None:
        """Erase the firmware, send each record, and start the new firmware."""
        if not in_bootloader:
            await self._enter_bootloader(route, others)
        await self._erase_firmware(route, others)
        for number, (opcode, payload) in enumerate(records, 1):
            self._show(f"Installing firmware: {number} of {len(records)}")
            request = protocol.frame(opcode, payload, route)
            await protocol.exchange(self.session, request)
        try:
            start = protocol.frame(protocol.START_FIRMWARE, route=route)
            await protocol.exchange(self.session, start, attempts=1)
        except (protocol.ProtocolError, *SERIAL_ERRORS):
            pass  # The restart can cut off the reply. Identifying it is the test.

    async def _erase_firmware(self, route: int, others: set[str]) -> None:
        """Erase the firmware, starting the bootloader first if it is not running.

        Only running firmware refuses to be erased, so only then is it safe to ask for
        the bootloader. Silence can mean that a slow erase is still going on.
        """
        erase = protocol.frame(protocol.ERASE_FIRMWARE, route=route)
        accept = (protocol.ACK, protocol.NAK)
        failure: Exception = protocol.ProtocolError("The PLC refused the erase")
        for _ in range(4):
            try:
                reply = await protocol.exchange(
                    self.session, erase, attempts=1, accept=accept
                )
            except protocol.ProtocolError as error:
                failure = error
                continue
            if reply[6] == protocol.ACK:
                return
            await self._enter_bootloader(route, others)
        raise failure

    async def _enter_bootloader(self, route: int, others: set[str]) -> None:
        """Start the bootloader and follow the USB port as it comes back."""
        try:
            start = protocol.frame(protocol.ACTIVATE_BOOTLOADER, route=route)
            await protocol.exchange(self.session, start, attempts=1)
        except (protocol.ProtocolError, *SERIAL_ERRORS):
            pass  # The restart can cut off the reply. The erase shows if it worked.
        await self._follow_restart(others)

    async def _follow_restart(self, others: set[str]) -> None:
        """Close the port, wait for the PLC to restart, and open the port again.

        An Ace 11 keeps answering for a while before its port goes away, and the port
        is back about 3 s after the request. It can come back under another name.
        Never take one of the other PLCs, which were connected before, for this one.
        """
        device = self.device
        try:
            await self._close()
        except SERIAL_ERRORS:
            pass  # The device is already gone.
        clock = asyncio.get_running_loop().time
        deadline = clock() + RESTART_BEGINS
        while clock() < deadline and set(await plc_ports()) - others:
            await asyncio.sleep(0.05)
        deadline = clock() + REBOOT_WAIT
        while True:
            try:
                found = set(await plc_ports()) - others
                if len(found) != 1:
                    raise OSError(f"{device} did not come back after the restart")
                await asyncio.sleep(SETTLE_WAIT)
                await self._open(found.pop())
                return
            except SERIAL_ERRORS:
                if clock() > deadline:
                    raise
            await asyncio.sleep(0.1)

    @command(
        arguments={
            "file": Argument(
                help="A .vio project, or a .vCompiled file exported by vBuilder",
                completer=PathCompleter(
                    file_filter=lambda path: path.suffix.lower() in PROGRAM_SUFFIXES
                ),
            ),
            "vbuilder": Argument(
                help="Path to vBuilder.exe, which compiles .vio projects",
                flags=("--vbuilder",),
                completer=PathCompleter(),
            ),
        },
        confirmation="Erase the PLC's program, load {file}, and start running it?",
    )
    async def program(self, file: Path, vbuilder: Path | None = None) -> str:
        """Program the PLC from a .vio project and start it.

        The project's other files must be in the same directory. The project is
        compiled first; the PLC is not changed unless that succeeds and the
        hardware matches. A .vCompiled file is sent without a hardware check. On
        the command line, add the word confirm at the end to approve.
        """
        file = file.expanduser()
        if file.suffix.lower() not in PROGRAM_SUFFIXES:
            raise CommandError("Give a .vio or .vCompiled file")
        async with self._lock:
            session = self._require_session()
            try:
                if file.suffix.lower() == ".vio":
                    executable = compiler.find_vbuilder(vbuilder)
                    numbers, raptor = compiler.project_modules(file)
                    modules = {
                        number: await protocol.read_module(session, number, raptor)
                        for number in numbers
                    }
                    self._show("Compiling...")
                    frames = await compiler.compile_vio(file, executable, modules)
                else:
                    frames = protocol.load_vcompiled(file)
            except (
                compiler.CompileError,
                protocol.ProtocolError,
                *SERIAL_ERRORS,
            ) as error:
                raise CommandError(f"PLC not changed. {error}") from error
            return await self._download(session, file.name, frames)

    async def _download(self, session, name: str, frames: list[bytes]) -> str:
        """Send every frame in order, then check the stored checksums."""
        for number, request in enumerate(frames, 1):
            self._show(f"Programming: {number} of {len(frames)}")
            try:
                await protocol.exchange(session, request)
            except (protocol.ProtocolError, *SERIAL_ERRORS) as error:
                raise CommandError(
                    f"Programming stopped at step {number} of {len(frames)}: {error}. "
                    "The PLC may hold an incomplete program; program it again."
                ) from error
        try:
            verified = await protocol.verify_checksums(session, frames)
        except (protocol.ProtocolError, *SERIAL_ERRORS) as error:
            raise CommandError(
                f"{name} was sent and started, but could not be verified: {error}"
            ) from error
        if not verified:
            raise CommandError(
                f"{name} was sent and started, but the PLC's checksum does not match. "
                "Program it again."
            )
        return f"Loaded and started {name} ({len(frames)} steps, checksum verified)"

    def _show(self, text: str) -> None:
        """Show progress in the terminal UI; do nothing in command-line use."""
        if hasattr(self, "layout"):
            self.layout.set_output(text)
            self.app.invalidate()


def main() -> None:
    """Run the interactive UI, commands given on the command line, or sysconfig."""
    arguments = sys.argv[1:]
    if arguments[:1] == ["sysconfig"]:
        raise SystemExit(sysconfig.main(arguments[1:]))
    if arguments and (warning := sysconfig.warning()):
        print(warning, file=sys.stderr)
    CtvelocioApp().run()


if __name__ == "__main__":
    main()
