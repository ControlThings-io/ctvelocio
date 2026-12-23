"""Typed UI/CLI commands and the lifecycle of one PLC connection.

The connection lock covers complete operations, so concurrent UI commands cannot
mix replies or interrupt a program download.
"""

import asyncio
from importlib.metadata import version
from pathlib import Path

import serialx
from ctui import (
    Argument,
    CommandError,
    CompletionItem,
    CtuiApp,
    PathCompleter,
    command,
)
from tabulate import tabulate

from ctvelocio import compiler, protocol

USB_ID = (0x1CBE, 0x0002)
SERIAL_ERRORS = (OSError, ValueError, serialx.SerialException)
PROGRAM_SUFFIXES = (".vio", ".vcompiled")
MODULE = Argument(
    help="Module number (default: 0, the main CPU)",
    validator=lambda value: 0 <= value < len(protocol.ROUTING),
)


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


class CtvelocioApp(CtuiApp):
    """Control and program one Velocio PLC over its USB port."""

    name = "ctvelocio"
    version = version("ctvelocio")
    description = "Control and program Velocio PLCs"
    prompt = "ctvelocio> "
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

    async def _exchange(self, request: bytes) -> bytes:
        """Send one request, turning failures into command errors."""
        session = self._require_session()
        try:
            return await protocol.exchange(session, request)
        except (protocol.ProtocolError, *SERIAL_ERRORS) as error:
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
                    found = [
                        port.resolved_device or port.device
                        for port in await serialx.async_list_serial_ports()
                        if (port.vid, port.pid) == USB_ID
                    ]
                    if len(found) != 1:
                        raise CommandError(
                            f"Found {len(found)} Velocio PLCs. Name a device path."
                        )
                    device = found[0]
                session = serialx.async_serial_for_url(
                    device,
                    baudrate=115200,
                    parity=serialx.Parity.NONE,
                    stopbits=serialx.StopBits.ONE,
                    byte_size=8,
                )
                await session.open()
            except SERIAL_ERRORS as error:
                raise CommandError(f"Could not connect to {device}: {error}") from error
            self.session, self.device = session, device
            return f"Connected to {device}"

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
        """Show the PLC's model and firmware version."""
        async with self._lock:
            session = self._require_session()
            try:
                found = await protocol.read_module(session, module)
            except (protocol.ProtocolError, *SERIAL_ERRORS) as error:
                raise CommandError(str(error)) from error
            return f"{found.name}, firmware {found.firmware}"

    @command(arguments={"module": MODULE})
    async def status(self, module: int = 0) -> str:
        """Show whether the PLC is running, stopped, or faulted."""
        async with self._lock:
            return await self._status(module)

    async def _status(self, module: int) -> str:
        """Read and describe the state while holding the lock."""
        route = protocol.routing(module)
        reply = await self._exchange(protocol.frame(protocol.READ_STATUS, route=route))
        try:
            return f"PLC is {protocol.Status.parse(reply)}"
        except protocol.ProtocolError as error:
            raise CommandError(str(error)) from error

    async def _control(self, action: int, module: int, done: str) -> str:
        """Send one PAC Control action, then report the state that results."""
        async with self._lock:
            payload, route = bytes([action]), protocol.routing(module)
            await self._exchange(protocol.frame(protocol.PAC_CONTROL, payload, route))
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
    """Run the interactive UI, or commands given on the command line."""
    CtvelocioApp().run()


if __name__ == "__main__":
    main()
