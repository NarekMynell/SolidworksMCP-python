"""Which SolidWorks a connection takes: the Running Object Table, read by process id."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import instances
from solidworks_mcp.adapters.solidworks.instances import (
    CLASS_MONIKER,
    Instance,
    choose_unbound,
    find_bound,
    hidden_only_message,
    invalid_setting_message,
    missing_message,
    pid_setting,
    process_name,
    read_instances,
    solidworks_entries,
    solidworks_processes,
)
from solidworks_mcp.exceptions import SolidWorksInstanceUnavailable


class FakeApp:
    """An ``ISldWorks`` that answers its process id and visibility, and counts calls."""

    def __init__(self, pid: int, visible: Any = True) -> None:
        self.pid = pid
        self._visible = visible
        self.calls: list[str] = []

    def GetProcessID(self) -> int:  # noqa: N802 - COM name
        self.calls.append("GetProcessID")
        if self.pid < 0:
            raise RuntimeError("RPC server unavailable")
        return self.pid

    @property
    def Visible(self) -> Any:  # noqa: N802 - COM name
        self.calls.append("Visible")
        if isinstance(self._visible, Exception):
            raise self._visible
        return self._visible


class FakeMoniker:
    """A ROT entry: its display name and what it was registered with."""

    def __init__(self, name: str, app: FakeApp | None, *, unreadable: bool = False):
        self.name = name
        self.app = app
        self.unreadable = unreadable

    def GetDisplayName(self, _context: Any, _other: Any) -> str:  # noqa: N802
        if self.unreadable:
            raise RuntimeError("gone")
        return self.name


class FakeUnknown:
    def __init__(self, app: FakeApp) -> None:
        self.app = app

    def QueryInterface(self, iid: str) -> FakeApp:  # noqa: N802
        assert iid == FakeCom.IID_IDispatch
        return self.app


class FakeTable:
    """A ROT whose lookup by name gives the entry registered first with it, as COM's does."""

    def __init__(self, entries: list[FakeMoniker]) -> None:
        self.entries = entries

    def EnumRunning(self) -> Any:  # noqa: N802
        return iter(self.entries)

    def GetObject(self, moniker: FakeMoniker) -> FakeUnknown:  # noqa: N802
        first = next(e for e in self.entries if e.name.upper() == moniker.name.upper())
        if first.app is None:
            raise RuntimeError("stale entry")
        return FakeUnknown(first.app)


class FakeCom:
    IID_IDispatch = "IID_IDispatch"

    def __init__(self, entries: list[FakeMoniker]) -> None:
        self.table = FakeTable(entries)

    def GetRunningObjectTable(self) -> FakeTable:  # noqa: N802
        return self.table

    def CreateBindCtx(self, _flags: int) -> object:  # noqa: N802
        return object()


def _same(raw: Any) -> Any:
    return raw


def _instance(pid: int, visible: bool | None, embedded: bool) -> Instance:
    return Instance(pid, visible, embedded, FakeApp(pid, visible))


#: The user's SolidWorks (only the class name) and an agent's /embed one.
USER, AGENT, AGENT2 = 22352, 13388, 5000


def _desk(order: str = "user first") -> tuple[FakeCom, dict[int, FakeApp]]:
    apps = {USER: FakeApp(USER, True), AGENT: FakeApp(AGENT, False)}
    user = [FakeMoniker(CLASS_MONIKER, apps[USER])]
    agent = [
        FakeMoniker(f"SolidWorks_PID_{AGENT}", apps[AGENT]),
        FakeMoniker(CLASS_MONIKER, apps[AGENT]),
    ]
    noise = [FakeMoniker("!{00000000-0000-0000-0000-000000000000}", None)]
    entries = noise + (user + agent if order == "user first" else agent + user)
    return FakeCom(entries), apps


# ---------------------------------------------------------------- the setting


@pytest.mark.parametrize(
    ("config", "environ", "expected"),
    [
        ({}, {}, None),
        ({}, {"SOLIDWORKS_MCP_PID": ""}, None),
        ({}, {"SOLIDWORKS_MCP_PID": " 13388 "}, 13388),
        ({}, {"SOLIDWORKS_MCP_PID": "abc"}, "abc"),
        ({}, {"SOLIDWORKS_MCP_PID": "0"}, "0"),
        ({}, {"SOLIDWORKS_MCP_PID": "-5"}, "-5"),
        ({"pid": 42}, {"SOLIDWORKS_MCP_PID": "13388"}, 42),
        ({"pid": "77"}, {}, 77),
        ({"pid": ""}, {"SOLIDWORKS_MCP_PID": "13388"}, 13388),
        ({"pid": 0}, {}, "0"),
        ({"pid": True}, {}, "True"),
    ],
)
def test_the_setting_is_a_process_id_its_text_or_nothing(
    config: dict[str, Any], environ: dict[str, str], expected: Any
) -> None:
    assert pid_setting(config, environ) == expected


# ---------------------------------------------------------------- the table


def test_only_solidworks_entries_are_read_and_a_vanished_one_is_skipped() -> None:
    app = FakeApp(USER)
    com = FakeCom(
        [
            FakeMoniker("!{00000000-0000-0000-0000-000000000000}", None),
            FakeMoniker(CLASS_MONIKER.lower(), app),
            FakeMoniker("SolidWorks_PID_x", app),
            FakeMoniker(f"SolidWorks_PID_{AGENT}", app, unreadable=True),
            FakeMoniker(f"solidworks_pid_{AGENT}", app),
        ]
    )

    _table, entries = solidworks_entries(com)

    assert [name for name, _ in entries] == [
        CLASS_MONIKER.lower(),
        f"solidworks_pid_{AGENT}",
    ]


def test_the_class_names_instance_comes_first_then_each_embedded_one() -> None:
    """The class name answers for the instance registered first; an /embed one has its pid name too."""
    com, apps = _desk()
    apps[AGENT2] = FakeApp(AGENT2, False)
    com.table.entries.append(FakeMoniker(f"SolidWorks_PID_{AGENT2}", apps[AGENT2]))

    found = read_instances(com, _same)

    assert [(i.pid, i.visible, i.embedded) for i in found] == [
        (USER, True, False),
        (AGENT, False, True),
        (AGENT2, False, True),
    ]
    assert found[0].app is apps[USER]
    assert found[0].describe() == "pid 22352 (visible)"
    assert found[1].describe() == "pid 13388 (hidden, started with /embed)"


def test_the_class_name_of_an_embed_instance_registered_first_is_that_instance() -> (
    None
):
    """Started after an agent's instance, the user's SolidWorks can't be reached."""
    com, _apps = _desk("agent first")

    found = read_instances(com, _same)

    assert [(i.pid, i.embedded) for i in found] == [(AGENT, True)]


def test_stale_entries_and_unreadable_answers_are_skipped() -> None:
    dead = FakeApp(-1)
    blind = FakeApp(AGENT2, RuntimeError("busy"))
    com = FakeCom(
        [
            FakeMoniker(CLASS_MONIKER, None),  # stale: its process ended
            FakeMoniker(f"SolidWorks_PID_{AGENT}", dead),  # can't say its pid
            FakeMoniker(f"SolidWorks_PID_{AGENT2}", blind),
            FakeMoniker(f"SolidWorks_PID_{USER}", FakeApp(AGENT2)),  # a duplicate pid
        ]
    )

    found = read_instances(com, _same)

    assert [(i.pid, i.visible) for i in found] == [(AGENT2, None)]
    assert found[0].describe() == "pid 5000 (visibility unknown, started with /embed)"
    assert read_instances(FakeCom([]), _same) == []


# ---------------------------------------------------------------- bound


def test_a_bound_pid_is_found_by_its_own_name_and_no_other_instance_is_asked() -> None:
    com, apps = _desk()

    found = find_bound(com, _same, AGENT)

    assert found is not None and found.app is apps[AGENT]
    assert (found.pid, found.visible, found.embedded) == (AGENT, False, True)
    assert apps[USER].calls == []


def test_a_hand_opened_solidworks_is_found_by_the_class_name() -> None:
    com, apps = _desk()

    found = find_bound(com, _same, USER)

    assert found is not None and found.app is apps[USER]
    assert (found.visible, found.embedded) == (True, False)


def test_a_pid_the_table_does_not_reach_is_not_found() -> None:
    com, _apps = _desk("agent first")

    assert find_bound(com, _same, 4242) is None
    assert find_bound(com, _same, USER) is None  # registered after the agent's
    assert find_bound(FakeCom([]), _same, USER) is None


# ---------------------------------------------------------------- unbound


def test_unbound_takes_a_visible_one_first() -> None:
    user = _instance(USER, True, False)
    agent = _instance(AGENT, False, True)
    shown = _instance(AGENT2, True, True)

    assert choose_unbound([user, agent]) is user
    assert choose_unbound([agent, shown]) is shown  # the class name's is hidden
    assert choose_unbound([]) is None


def test_unbound_takes_a_hidden_one_not_started_with_embed() -> None:
    """A SolidWorks a headless server hid (COM started it): attached as before."""
    hidden = _instance(USER, False, False)
    unknown = _instance(USER, None, False)

    assert choose_unbound([hidden, _instance(AGENT, False, True)]) is hidden
    assert choose_unbound([unknown]) is unknown


def test_unbound_never_takes_another_programs_hidden_solidworks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(instances, "solidworks_processes", lambda: [AGENT, USER])
    agents = [_instance(AGENT, False, True), _instance(AGENT2, False, True)]

    with pytest.raises(SolidWorksInstanceUnavailable) as refused:
        choose_unbound(agents)

    message = str(refused.value)
    assert message.startswith("Only hidden SolidWorks instances started with /embed")
    assert "pid 13388 (hidden, started with /embed); pid 5000" in message
    assert "SolidWorks 22352 runs but COM can't reach it" in message
    assert "SOLIDWORKS_MCP_PID" in message


def test_the_hidden_only_message_names_no_unreachable_process_when_there_is_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(instances, "solidworks_processes", lambda: [AGENT])

    message = hidden_only_message([_instance(AGENT, False, True)])

    assert "can't reach" not in message


# ---------------------------------------------------------------- messages


def test_the_missing_message_says_what_is_wrong_and_what_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running = [_instance(USER, True, False)]
    names = {4242: "notepad.exe", AGENT: "SLDWORKS.exe"}
    monkeypatch.setattr(instances, "process_name", names.get)

    ended = missing_message(999, running, alive=False)
    other = missing_message(4242, running, alive=True)
    starting = missing_message(AGENT, [], alive=True)

    assert ended == (
        "No SolidWorks with process id 999 can be reached (SOLIDWORKS_MCP_PID=999): "
        "no process 999 is running. This server works only in that one and starts "
        "or takes no other. SolidWorks reachable now: pid 22352 (visible)."
    )
    assert "process 4242 is notepad.exe, not SolidWorks" in other
    assert "SolidWorks 13388 runs but isn't in the Running Object Table" in starting
    assert starting.endswith("SolidWorks reachable now: none.")


def test_the_invalid_setting_message_quotes_the_setting() -> None:
    assert invalid_setting_message("abc") == (
        "SOLIDWORKS_MCP_PID must be a process id (a whole number above 0), not "
        "'abc', so this server connects to no SolidWorks."
    )


# ---------------------------------------------------------------- processes


@pytest.mark.skipif(sys.platform != "win32", reason="reads a Windows process")
def test_a_process_name_is_its_programs_file_name() -> None:
    assert (process_name(os.getpid()) or "").lower().startswith("python")
    ended = subprocess.Popen([sys.executable, "-c", "pass"])
    ended.wait()
    assert process_name(ended.pid) is None
    assert process_name(0x7FFFFFF1) is None


def test_a_process_name_that_cannot_be_read_is_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Kernel:
        def __init__(self, handle: int, named: bool) -> None:
            self.handle, self.named, self.closed = handle, named, 0

        def OpenProcess(self, *_args: Any) -> int:  # noqa: N802
            return self.handle

        def QueryFullProcessImageNameW(self, *_args: Any) -> int:  # noqa: N802
            return int(self.named)

        def CloseHandle(self, _handle: int) -> int:  # noqa: N802
            self.closed += 1
            return 1

    refused = Kernel(handle=7, named=False)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: refused, raising=False)
    assert process_name(1234) is None
    assert refused.closed == 1

    monkeypatch.setattr(
        ctypes, "WinDLL", lambda *_a, **_k: Kernel(0, True), raising=False
    )
    assert process_name(1234) is None

    def not_windows(*_args: Any, **_kwargs: Any) -> Any:
        raise AttributeError("WinDLL")

    monkeypatch.setattr(ctypes, "WinDLL", not_windows, raising=False)
    assert process_name(1234) is None


def test_solidworks_processes_lists_sldworks_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import types

    names = {9: "SLDWORKS.exe", 4: "explorer.exe", 7: "sldworks.EXE"}
    fake = types.SimpleNamespace(EnumProcesses=lambda: [0, 9, 4, 7, 11])
    monkeypatch.setitem(sys.modules, "win32process", fake)
    monkeypatch.setattr(instances, "process_name", names.get)

    assert solidworks_processes() == [7, 9]

    def failing() -> list[int]:
        raise OSError("denied")

    monkeypatch.setitem(
        sys.modules, "win32process", types.SimpleNamespace(EnumProcesses=failing)
    )
    assert solidworks_processes() == []
