"""Which SolidWorks a connection takes, read from the Running Object Table.

SolidWorks puts its application object in the Running Object Table (ROT), the
table ``GetActiveObject`` reads. Measured on SolidWorks 2025 SP4 (COM pitfall
50, receipt ``docs/proofs/solidworks-instances.json``):

- every instance registers the class's item moniker, :data:`CLASS_MONIKER`.
  Several instances can, but a lookup by that name returns the one that
  registered it first, so an instance that registered it later can't be
  reached by it;
- an instance started with ``SLDWORKS.exe /embed`` is hidden and also
  registers ``SolidWorks_PID_<pid>``, about 3 s after it starts. A SolidWorks
  opened by hand, or started by COM (``-Embedding``), registers no such name.

``SOLIDWORKS_MCP_PID`` binds a server to one instance (:func:`find_bound`).
Without it, :func:`choose_unbound` picks the instance, and never takes a
hidden one started with ``/embed``: those belong to the program that started
them, such as a PC agent.
"""

from __future__ import annotations

import ntpath
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ...exceptions import SolidWorksInstanceUnavailable

#: SldWorks.Application's class id.
SOLIDWORKS_CLSID = "{6AF263BB-EB9F-4176-89E9-4F892EB0CA3D}"
#: The class's item moniker in the ROT: the name ``GetActiveObject`` looks up.
CLASS_MONIKER = f"!{SOLIDWORKS_CLSID}"
#: The name an instance started with ``/embed`` also registers, then its pid.
PID_MONIKER = "SolidWorks_PID_"
#: The environment variable that binds a server to one SolidWorks.
PID_SETTING = "SOLIDWORKS_MCP_PID"
#: How long ``connect()`` waits for a bound SolidWorks that is still starting
#: (its name came 3.2 s after the start, measured).
BIND_WAIT_SECONDS = 10.0
#: SolidWorks' program, as a process's image name.
SOLIDWORKS_EXE = "sldworks.exe"
#: ``PROCESS_QUERY_LIMITED_INFORMATION``: enough to read a process's image name.
_QUERY_LIMITED = 0x1000

#: Turns the ``IDispatch`` of a ROT entry into the late-bound ``ISldWorks``.
Dispatcher = Callable[[Any], Any]


@dataclass(frozen=True)
class Instance:
    """One SolidWorks the ROT reaches.

    Attributes:
        pid: Its process id (``ISldWorks::GetProcessID``).
        visible: Its ``Visible`` property; None when it couldn't be read.
        embedded: Whether it registered ``SolidWorks_PID_<pid>`` (started
            with ``/embed``).
        app: Its late-bound ``ISldWorks``.
    """

    pid: int
    visible: bool | None
    embedded: bool
    app: Any = field(repr=False, compare=False)

    def describe(self) -> str:
        """The instance in a message: ``pid 13388 (hidden, started with /embed)``."""
        if self.visible is None:
            state = "visibility unknown"
        else:
            state = "visible" if self.visible else "hidden"
        how = ", started with /embed" if self.embedded else ""
        return f"pid {self.pid} ({state}{how})"


def pid_setting(
    config: Mapping[str, Any], environ: Mapping[str, str]
) -> int | str | None:
    """The process id a server is bound to.

    Args:
        config: The adapter's configuration; a ``pid`` key wins.
        environ: The environment, read for ``SOLIDWORKS_MCP_PID``.

    Returns:
        int | str | None: None when unbound; the process id; or the setting's
        text when it isn't a process id (the server is bound to it all the
        same, and connects to nothing).
    """
    raw = config.get("pid")
    if raw is None or raw == "":
        raw = environ.get(PID_SETTING, "")
    if isinstance(raw, bool):
        return str(raw)
    if isinstance(raw, int):
        return raw if raw > 0 else str(raw)
    text = str(raw).strip()
    if not text:
        return None
    return int(text) if text.isdigit() and int(text) > 0 else text


def _read(obj: Any, name: str) -> Any:
    """A COM member late binding gives as a property or as a zero-arg method."""
    value = getattr(obj, name)
    return value() if callable(value) else value


def _pid_in(name: str) -> int | None:
    """The process id in a ``SolidWorks_PID_<pid>`` name; None for any other name."""
    if not name.upper().startswith(PID_MONIKER.upper()):
        return None
    digits = name[len(PID_MONIKER) :]
    return int(digits) if digits.isdigit() else None


def solidworks_entries(com: Any) -> tuple[Any, list[tuple[str, Any]]]:
    """The ROT and its SolidWorks entries, as (display name, moniker), in ROT order.

    Args:
        com: ``pythoncom``, or a stand-in with ``GetRunningObjectTable`` and
            ``CreateBindCtx``.

    Returns:
        tuple[Any, list[tuple[str, Any]]]: The table, and its entries named
        :data:`CLASS_MONIKER` or ``SolidWorks_PID_<pid>``.
    """
    table = com.GetRunningObjectTable()
    context = com.CreateBindCtx(0)
    entries: list[tuple[str, Any]] = []
    for moniker in table.EnumRunning():
        try:
            name = str(moniker.GetDisplayName(context, None))
        except Exception:  # an entry that went away while it was read
            continue
        if name.upper() == CLASS_MONIKER.upper() or _pid_in(name) is not None:
            entries.append((name, moniker))
    return table, entries


def _application(table: Any, moniker: Any, com: Any, dispatch: Dispatcher) -> Any:
    """The late-bound ``ISldWorks`` behind a ROT entry; None for one gone stale."""
    try:
        return dispatch(table.GetObject(moniker).QueryInterface(com.IID_IDispatch))
    except Exception:
        return None


def _pid_of(app: Any) -> int | None:
    try:
        return int(_read(app, "GetProcessID"))
    except Exception:
        return None


def _visible(app: Any) -> bool | None:
    try:
        value = _read(app, "Visible")
    except Exception:
        return None
    return bool(value) if isinstance(value, (bool, int)) else None


def read_instances(com: Any, dispatch: Dispatcher) -> list[Instance]:
    """Every SolidWorks the ROT reaches, one per process.

    The instance behind the class name comes first (the one ``GetActiveObject``
    gives; every entry of that name gives the same one), then each other one
    registered as ``SolidWorks_PID_<pid>``, in ROT order. Each is asked its
    process id and ``Visible``, nothing else.

    Args:
        com: ``pythoncom`` or a stand-in (see :func:`solidworks_entries`).
        dispatch: Late-binds a ROT entry's ``IDispatch``.

    Returns:
        list[Instance]: The instances; empty when the ROT holds no SolidWorks.
    """
    table, entries = solidworks_entries(com)
    named_pids = (_pid_in(name) for name, _ in entries)
    embedded = {p for p in named_pids if p is not None}
    shared = [e for e in entries if _pid_in(e[0]) is None][:1]
    found: list[Instance] = []
    for name, moniker in shared + [e for e in entries if _pid_in(e[0]) is not None]:
        named = _pid_in(name)
        if named is not None and any(i.pid == named for i in found):
            continue  # the class name's instance, read already
        app = _application(table, moniker, com, dispatch)
        pid = _pid_of(app) if app is not None else None
        if pid is None or any(i.pid == pid for i in found):
            continue
        found.append(Instance(pid, _visible(app), pid in embedded, app))
    return found


def find_bound(com: Any, dispatch: Dispatcher, pid: int) -> Instance | None:
    """The SolidWorks whose process id is ``pid``, or None.

    Its own ``SolidWorks_PID_<pid>`` entry is tried first, then the class
    name's (a SolidWorks opened by hand has only that one); each answers
    ``GetProcessID`` once. No other instance is called.

    Args:
        com: ``pythoncom`` or a stand-in (see :func:`solidworks_entries`).
        dispatch: Late-binds a ROT entry's ``IDispatch``.
        pid: The process id the server is bound to.

    Returns:
        Instance | None: The instance, or None when the ROT reaches none with
        that process id.
    """
    table, entries = solidworks_entries(com)
    own = [m for name, m in entries if _pid_in(name) == pid]
    shared = [m for name, m in entries if _pid_in(name) is None][:1]
    for moniker in own + shared:
        app = _application(table, moniker, com, dispatch)
        if app is not None and _pid_of(app) == pid:
            return Instance(pid, _visible(app), bool(own), app)
    return None


def choose_unbound(instances: list[Instance]) -> Instance | None:
    """The instance a server without ``SOLIDWORKS_MCP_PID`` connects to.

    A visible one first: the class name's if it is visible (what
    ``GetActiveObject`` gave before), else the first visible one. Without a
    visible one, the class name's instance unless it was started with
    ``/embed`` (a hidden SolidWorks a headless server left, say). A hidden
    instance started with ``/embed`` is never taken: it belongs to the
    program that started it.

    Args:
        instances: From :func:`read_instances`, the class name's first.

    Returns:
        Instance | None: The instance; None when there is none (the caller
        then attaches or starts one as before).

    Raises:
        SolidWorksInstanceUnavailable: Every instance is hidden and was
            started with ``/embed``.
    """
    if not instances:
        return None
    visible = [i for i in instances if i.visible]
    if visible:
        return visible[0]
    if not instances[0].embedded:
        return instances[0]
    raise SolidWorksInstanceUnavailable(hidden_only_message(instances))


def process_name(pid: int) -> str | None:
    """The file name of a running process's program (``SLDWORKS.exe``), or None.

    Only for messages: anything that goes wrong reading it gives None.

    Args:
        pid: A process id.

    Returns:
        str | None: None when no such process runs or its name can't be read.
    """
    import ctypes

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
    except (AttributeError, OSError):  # not Windows
        return None
    if not handle:
        return None
    try:
        size = ctypes.c_ulong(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(
            handle, 0, buffer, ctypes.byref(size)
        ):
            return None
        return ntpath.basename(buffer.value) or None
    finally:
        kernel32.CloseHandle(handle)


def solidworks_processes() -> list[int]:
    """The process ids of every running ``SLDWORKS.exe``, lowest first.

    Only for messages: empty when the processes can't be listed.
    """
    try:
        import win32process

        pids = list(win32process.EnumProcesses())
    except Exception:  # no pywin32 (not Windows), or the call failed
        return []
    return sorted(
        pid
        for pid in pids
        if pid and (process_name(pid) or "").lower() == SOLIDWORKS_EXE
    )


def _unreachable(running: list[Instance]) -> str:
    """A sentence naming the SolidWorks processes COM can't reach, or ''."""
    reachable = {i.pid for i in running}
    hidden = [p for p in solidworks_processes() if p not in reachable]
    if not hidden:
        return ""
    names = ", ".join(str(p) for p in hidden)
    return (
        f" SolidWorks {names} runs but COM can't reach it: it registered only "
        "the shared name, which answers for the instance that registered it "
        "first."
    )


def invalid_setting_message(setting: object) -> str:
    """The error for a ``SOLIDWORKS_MCP_PID`` that isn't a process id."""
    return (
        f"{PID_SETTING} must be a process id (a whole number above 0), not "
        f"{setting!r}, so this server connects to no SolidWorks."
    )


def missing_message(pid: int, running: list[Instance], alive: bool) -> str:
    """The error for a bound SolidWorks the ROT doesn't reach.

    Args:
        pid: The bound process id.
        running: The SolidWorks the ROT reaches (:func:`read_instances`).
        alive: Whether a process with that id runs.

    Returns:
        str: What is wrong, what this server won't do, and what runs instead.
    """
    if not alive:
        state = f"no process {pid} is running"
    else:
        program = process_name(pid)
        if program and program.lower() != SOLIDWORKS_EXE:
            state = f"process {pid} is {program}, not SolidWorks"
        else:
            state = (
                f"SolidWorks {pid} runs but isn't in the Running Object Table "
                "(still starting, or it registered after another SolidWorks)"
            )
    there = "; ".join(i.describe() for i in running) or "none"
    return (
        f"No SolidWorks with process id {pid} can be reached "
        f"({PID_SETTING}={pid}): {state}. This server works only in that one "
        f"and starts or takes no other. SolidWorks reachable now: {there}."
    )


def hidden_only_message(running: list[Instance]) -> str:
    """The error for an unbound server that finds only another program's hidden SolidWorks."""
    there = "; ".join(i.describe() for i in running)
    return (
        "Only hidden SolidWorks instances started with /embed are running "
        f"({there}); this server doesn't take over another program's "
        f"SolidWorks.{_unreachable(running)} Open SolidWorks, or start the "
        f"server with {PID_SETTING} set to the process id of the one to use."
    )
