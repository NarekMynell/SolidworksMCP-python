"""A hidden SolidWorks of one's own, for live runs: started with ``/embed``, killed after.

The live tests work in whatever SolidWorks the adapter connects to, and close
documents there. To leave a SolidWorks you have open alone, run them bound to
a fresh hidden one::

    python tests/live/hidden_solidworks.py -- python -m pytest tests/live -q

That starts ``SLDWORKS.exe /embed``, waits until it registers in the Running
Object Table (``SolidWorks_PID_<pid>``), runs the command with
``SOLIDWORKS_MCP_PID`` set to it (``SW_TEST_WARMUP_SECONDS=0`` unless given),
and kills that SolidWorks when the command ends, whatever happened. The
command's exit code is this one's. Tests use :func:`hidden_solidworks`.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass

CLSID = "{6AF263BB-EB9F-4176-89E9-4F892EB0CA3D}"


@dataclass(frozen=True)
class Started:
    """A hidden SolidWorks this process started.

    Attributes:
        pid: Its process id.
        registered_after_s: Seconds from the start to its ``SolidWorks_PID_`` name.
        process: The process, killed on leaving :func:`hidden_solidworks`.
    """

    pid: int
    registered_after_s: float
    process: subprocess.Popen[bytes]


def solidworks_exe() -> str:
    """SLDWORKS.exe's path, as COM starts it (the class's ``LocalServer32``)."""
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CLASSES_ROOT, rf"CLSID\{CLSID}\LocalServer32"
    ) as key:
        command = str(winreg.QueryValue(key, None)).strip()
    if command.startswith('"'):
        return command[1 : command.index('"', 1)]
    end = command.lower().find(".exe")
    return command[: end + 4] if end >= 0 else command


def rot_names() -> list[str]:
    """Every display name in the Running Object Table (reading it calls no SolidWorks)."""
    import pythoncom

    table = pythoncom.GetRunningObjectTable()
    context = pythoncom.CreateBindCtx(0)
    names = []
    for moniker in table.EnumRunning():
        with contextlib.suppress(pythoncom.com_error):
            names.append(str(moniker.GetDisplayName(context, None)))
    return names


@contextlib.contextmanager
def hidden_solidworks(timeout_s: float = 90.0) -> Iterator[Started]:
    """Start a hidden SolidWorks, yield it once registered, kill it on the way out.

    Args:
        timeout_s: How long to wait for it to register.

    Yields:
        Started: The instance.

    Raises:
        TimeoutError: It never registered (it is killed all the same).
    """
    import pythoncom

    pythoncom.CoInitialize()
    started = time.perf_counter()
    process = subprocess.Popen([solidworks_exe(), "/embed"])
    try:
        name = f"SolidWorks_PID_{process.pid}".upper()
        while not any(n.upper() == name for n in rot_names()):
            if time.perf_counter() - started > timeout_s or process.poll() is not None:
                raise TimeoutError(f"SolidWorks {process.pid} never registered")
            time.sleep(0.1)
        yield Started(process.pid, round(time.perf_counter() - started, 2), process)
    finally:
        process.kill()
        process.wait(60)
        pythoncom.CoUninitialize()


def main(argv: list[str]) -> int:
    """Run ``argv`` (after ``--``) bound to a fresh hidden SolidWorks."""
    command = argv[argv.index("--") + 1 :] if "--" in argv else argv
    if not command:
        print(__doc__, file=sys.stderr)
        return 2
    with hidden_solidworks() as solidworks:
        print(
            f"[hidden SolidWorks] pid {solidworks.pid}, registered after "
            f"{solidworks.registered_after_s} s",
            flush=True,
        )
        env = {**os.environ, "SOLIDWORKS_MCP_PID": str(solidworks.pid)}
        env.setdefault("SW_TEST_WARMUP_SECONDS", "0")
        code = subprocess.call(command, env=env)
    print(f"[hidden SolidWorks] pid {solidworks.pid} killed", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
