"""Turn a .vio project into PLC frames by running vBuilder's own compiler.

A .vio project is source. The compiler exists only inside Velocio's vBuilder.exe,
so run that program under Mono, without a visible window, on a temporary copy of
the project. The user supplies vBuilder.exe; it is not distributed with ctvelocio.
"""

import asyncio
import os
import shutil
import signal
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from importlib.resources import files
from pathlib import Path

from ctvelocio.protocol import Module, load_vcompiled

DEFAULT_VBUILDER = Path.home() / ".local/share/ctvelocio/vBuilder.exe"
# Assembly name to extra compiler options, in dependency order.
STUBS = {
    "System.Management": [],
    "WindowsBase": [],
    "PresentationCore": ["-r:./WindowsBase.dll"],
    "PresentationFramework": [],
}
CECIL = "Mono.Cecil.dll"


class CompileError(Exception):
    """The project could not be compiled; nothing was sent to the PLC."""


def find_vbuilder(path: Path | None = None) -> Path:
    """Locate vBuilder.exe from an argument, $CTVELOCIO_VBUILDER, or the default."""
    if sys.platform != "linux":
        raise CompileError(
            "Loading a .vio project works only on Linux. Use vBuilder to send the "
            "program to a file, then load that .vCompiled file."
        )
    chosen = path or Path(os.environ.get("CTVELOCIO_VBUILDER") or DEFAULT_VBUILDER)
    chosen = chosen.expanduser().absolute()
    if not chosen.is_file():
        raise CompileError(
            f"vBuilder.exe not found at {chosen}. Use --vbuilder PATH, set "
            "CTVELOCIO_VBUILDER, or copy it there. See the README."
        )
    return chosen


def project_modules(vio: Path) -> tuple[list[int], bool]:
    """Return the module numbers a project configures and whether it is a Raptor."""
    try:
        leaves = list(ElementTree.parse(vio).iter("leaf"))
        modules = [int(leaf.get("index")) for leaf in leaves if leaf.get("Type")]
    except (ElementTree.ParseError, TypeError, ValueError) as error:
        raise CompileError(f"{vio.name} is not a valid project: {error}") from error
    if not modules:
        raise CompileError(f"{vio.name} has no PLC hardware configured")
    return modules, any(leaf.get("bIsRaptor") == "True" for leaf in leaves)


async def _run(command: list[str], cwd: Path, timeout: float, **environment) -> str:
    """Run a helper program, stopping its whole process group on timeout."""
    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=cwd,
        env={**os.environ, **environment},
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        async with asyncio.timeout(timeout):
            output = (await process.communicate())[0].decode("utf-8", "replace")
    except TimeoutError as error:
        raise CompileError(f"{command[0]} did not finish in {timeout:g}s") from error
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()
    if process.returncode:
        lines = output.splitlines()
        errors = [line[7:] for line in lines if line.startswith("ERROR: ")]
        raise CompileError("\n".join(errors) or output.strip() or f"{command[0]} failed")
    return output


async def _build_helper(directory: Path) -> None:
    """Compile the helper and the stand-ins for Windows-only libraries."""
    source = files("ctvelocio") / "vbuilder"
    for name in (*STUBS, "Compile"):
        (directory / f"{name}.cs").write_text((source / f"{name}.cs").read_text())
    cecil = sorted(
        Path("/usr/lib/mono/gac/Mono.Cecil").glob(f"*/{CECIL}"),
        key=lambda path: [int(n) for n in path.parent.name.split("_")[0].split(".")],
    )
    if not cecil:
        raise CompileError("Mono.Cecil not found. Install mono-complete.")
    shutil.copy(cecil[-1], directory / CECIL)
    for name, options in STUBS.items():
        command = ["mcs", "-target:library", *options, f"-out:{name}.dll", f"{name}.cs"]
        await _run(command, directory, 60)
    references = ["-r:Mono.Cecil.dll", "-r:System.Core", "-r:System.Windows.Forms"]
    await _run(["mcs", *references, "-out:Compile.exe", "Compile.cs"], directory, 60)


async def compile_vio(
    vio: Path, vbuilder: Path, modules: dict[int, Module] | None = None
) -> list[bytes]:
    """Compile a project and return the frames of its complete download.

    Give modules, as read from the connected PLC, to have the helper refuse a
    hardware mismatch and compile for the firmware that is really installed.
    """
    for program in ("mono", "mcs", "xvfb-run"):
        if shutil.which(program) is None:
            raise CompileError(
                f"{program} not found. On Debian or Ubuntu: "
                "sudo apt install mono-complete xvfb xauth"
            )
    with tempfile.TemporaryDirectory(prefix="ctvelocio-") as temporary:
        root = Path(temporary)
        helper, project = root / "helper", root / "project"
        helper.mkdir()
        project.mkdir()
        for item in vio.absolute().parent.iterdir():
            if item.is_file() and item.suffix.lower().startswith(".v"):
                if item.suffix.lower() != ".vcompiled":
                    shutil.copy(item, project)
        await _build_helper(helper)
        scan = [f"{number}:{item.reply.hex()}" for number, item in (modules or {}).items()]
        command = ["xvfb-run", "-a", "mono", str(helper / "Compile.exe")]
        command += [str(vbuilder), str(project / vio.name), *scan]
        await _run(command, helper, 120, HOME=str(root), MONO_PATH=str(helper))
        results = list(project.glob("*.vCompiled"))
        if len(results) != 1:
            raise CompileError("vBuilder did not produce a compiled program")
        try:
            return load_vcompiled(results[0])
        except ValueError as error:
            raise CompileError(str(error)) from error
