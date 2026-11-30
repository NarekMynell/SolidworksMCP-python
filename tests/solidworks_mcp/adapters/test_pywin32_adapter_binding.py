"""Which SolidWorks the adapter connects to: bound by SOLIDWORKS_MCP_PID, or the visible one.

The Running Object Table, the COM calls and the processes are fakes: every
test checks what was called, so a bound adapter is seen never to start a
SolidWorks (``Dispatch``) or attach to another (``GetActiveObject``), and a
bound instance's ``Visible`` is never written.
"""

from __future__ import annotations

import asyncio
import weakref
from types import SimpleNamespace
from typing import Any

import pytest

import solidworks_mcp.adapters.pywin32_adapter as pywin32_mod
from solidworks_mcp.adapters.pywin32_adapter import PyWin32Adapter
from solidworks_mcp.adapters.solidworks.instances import CLASS_MONIKER
from solidworks_mcp.exceptions import SolidWorksInstanceUnavailable, SolidWorksMCPError

USER, AGENT = 22352, 13388


class App:
    """An ``ISldWorks``: process id, visibility (writes recorded), revision."""

    RevisionNumber = "33.4.0"

    def __init__(self, pid: int, visible: bool) -> None:
        self.pid = pid
        self._visible = visible
        self.visible_writes: list[bool] = []
        self.pid_reads = 0

    def GetProcessID(self) -> int:  # noqa: N802 - COM name
        self.pid_reads += 1
        return self.pid

    @property
    def Visible(self) -> bool:  # noqa: N802
        return self._visible

    @Visible.setter
    def Visible(self, value: bool) -> None:  # noqa: N802
        self.visible_writes.append(value)
        self._visible = value


class Proxy:
    """A new COM proxy for each lookup, as ``GetObject`` gives; weakly tracked."""

    def __init__(self, app: App, made: list[weakref.ref[Any]]) -> None:
        self._app = app
        made.append(weakref.ref(self))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._app, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._app, name, value)


class Entry:
    def __init__(self, name: str, app: App | None) -> None:
        self.name, self.app = name, app

    def GetDisplayName(self, _context: Any, _other: Any) -> str:  # noqa: N802
        return self.name


class Com:
    """``pythoncom`` for the adapter: the apartment, and a ROT that lookups go through."""

    IID_IDispatch = "IDispatch"

    def __init__(self, entries: list[Entry]) -> None:
        self.entries = entries
        self.made: list[weakref.ref[Any]] = []
        self.alive_at_uninitialize: list[int] = []
        self.unreadable = False

    def CoInitialize(self) -> None:  # noqa: N802
        pass

    def CoUninitialize(self) -> None:  # noqa: N802
        alive = [ref() for ref in self.made]
        self.alive_at_uninitialize = [p._app.pid for p in alive if p is not None]

    def CreateBindCtx(self, _flags: int) -> object:  # noqa: N802
        return object()

    def GetRunningObjectTable(self) -> Any:  # noqa: N802
        if self.unreadable:
            raise RuntimeError("no table")
        com = self

        class Table:
            def EnumRunning(self) -> Any:  # noqa: N802
                return iter(list(com.entries))

            def GetObject(self, moniker: Entry) -> Any:  # noqa: N802
                first = next(e for e in com.entries if e.name == moniker.name)
                if first.app is None:
                    raise RuntimeError("stale")
                proxy = Proxy(first.app, com.made)
                return SimpleNamespace(QueryInterface=lambda _iid: proxy)

        return Table()


def _desk(order: str = "user first") -> tuple[list[Entry], dict[int, App]]:
    apps = {USER: App(USER, True), AGENT: App(AGENT, False)}
    user = [Entry(CLASS_MONIKER, apps[USER])]
    agent = [
        Entry(f"SolidWorks_PID_{AGENT}", apps[AGENT]),
        Entry(CLASS_MONIKER, apps[AGENT]),
    ]
    return (user + agent if order == "user first" else agent + user), apps


@pytest.fixture
def calls() -> dict[str, list[Any]]:
    return {"GetActiveObject": [], "Dispatch": [], "sleep": [], "started": []}


@pytest.fixture
def make(monkeypatch: pytest.MonkeyPatch, calls: dict[str, list[Any]]) -> Any:
    """Build an adapter on a fake COM; ``alive`` lists the processes that run."""

    def build(
        entries: list[Entry], pid: str | None = None, alive: set[int] | None = None
    ) -> tuple[PyWin32Adapter, Com]:
        monkeypatch.setattr(pywin32_mod, "PYWIN32_AVAILABLE", True)
        monkeypatch.setattr(pywin32_mod.platform, "system", lambda: "Windows")
        monkeypatch.setattr(
            pywin32_mod, "pywintypes", SimpleNamespace(com_error=RuntimeError)
        )
        com = Com(entries)
        monkeypatch.setattr(pywin32_mod, "pythoncom", com)
        started_apps: dict[str, App] = {}

        def get_active(name: str) -> Any:
            calls["GetActiveObject"].append(name)
            raise RuntimeError("nothing registered")

        def dispatch(arg: Any) -> Any:
            if isinstance(arg, str):
                calls["Dispatch"].append(arg)
                return started_apps.setdefault(arg, App(7777, False))
            return arg

        monkeypatch.setattr(
            pywin32_mod,
            "win32com",
            SimpleNamespace(client=SimpleNamespace(GetActiveObject=get_active)),
        )
        monkeypatch.setattr(
            pywin32_mod, "_dynamic_module", SimpleNamespace(Dispatch=dispatch)
        )

        async def no_sleep(seconds: float) -> None:
            calls["sleep"].append(seconds)

        monkeypatch.setattr(pywin32_mod.asyncio, "sleep", no_sleep)
        running = alive if alive is not None else {USER, AGENT}

        def started(pid: int | None = None) -> float | None:
            calls["started"].append(pid)
            return 1000.0 + pid if pid in running else None

        monkeypatch.setattr(pywin32_mod, "process_started", started)
        monkeypatch.setattr(
            pywin32_mod,
            "process_alive",
            lambda pid, _started: pid in running,
        )
        monkeypatch.setattr(
            pywin32_mod.instances, "solidworks_processes", lambda: sorted(running)
        )
        monkeypatch.setattr(
            pywin32_mod.instances, "process_name", lambda _pid: "SLDWORKS.exe"
        )
        if pid is None:
            monkeypatch.delenv("SOLIDWORKS_MCP_PID", raising=False)
        else:
            monkeypatch.setenv("SOLIDWORKS_MCP_PID", pid)
        adapter = PyWin32Adapter({})
        adapter._user_settings = SimpleNamespace(  # type: ignore[assignment]
            recover=lambda _app: {}, forget=lambda: None
        )
        return adapter, com

    return build


# ---------------------------------------------------------------- bound


@pytest.mark.asyncio
async def test_a_bound_adapter_takes_its_own_pid_and_leaves_it_hidden(
    make: Any, calls: dict[str, list[Any]]
) -> None:
    entries, apps = _desk()
    adapter, _com = make(entries, pid=str(AGENT))

    await adapter.connect()

    assert adapter.swApp._app is apps[AGENT]
    assert apps[AGENT].visible_writes == []  # a bound instance keeps its visibility
    assert apps[USER].pid_reads == 0  # no other instance was asked anything
    assert calls["GetActiveObject"] == [] and calls["Dispatch"] == []
    assert adapter._watch_pid == AGENT
    assert adapter._bound_started == 1000.0 + AGENT
    assert await adapter.connection_problem() is None


@pytest.mark.asyncio
async def test_a_bound_hand_opened_solidworks_is_found_by_the_class_name(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries, apps = _desk()
    adapter, _com = make(entries, pid=str(USER))
    monkeypatch.setenv("SOLIDWORKS_MCP_HEADLESS", "1")

    await adapter.connect()

    assert adapter.swApp._app is apps[USER]
    assert apps[USER].visible_writes == []  # even headless: a bound one isn't hidden


@pytest.mark.asyncio
async def test_a_bound_adapter_waits_while_its_solidworks_registers(
    make: Any, calls: dict[str, list[Any]]
) -> None:
    entries, apps = _desk()
    agent_entries = entries[1:]
    adapter, com = make(entries[:1], pid=str(AGENT))
    looks = 0
    read_table = com.GetRunningObjectTable

    def registering() -> Any:
        nonlocal looks
        looks += 1
        if looks == 3:
            com.entries.extend(agent_entries)
        return read_table()

    com.GetRunningObjectTable = registering

    await adapter.connect()

    assert adapter.swApp._app is apps[AGENT]
    assert calls["sleep"] == [0.5, 0.5]
    assert calls["Dispatch"] == []


@pytest.mark.asyncio
async def test_an_ended_bound_solidworks_fails_at_once_and_nothing_else_is_taken(
    make: Any, calls: dict[str, list[Any]]
) -> None:
    entries, apps = _desk()
    adapter, com = make(entries, pid="999")

    with pytest.raises(SolidWorksInstanceUnavailable) as refused:
        await adapter.connect()

    assert str(refused.value) == (
        "No SolidWorks with process id 999 can be reached (SOLIDWORKS_MCP_PID=999): "
        "no process 999 is running. This server works only in that one and starts "
        "or takes no other. SolidWorks reachable now: pid 22352 (visible); pid 13388 "
        "(hidden, started with /embed)."
    )
    assert adapter.swApp is None
    assert calls["sleep"] == []  # no process to wait for
    assert calls["GetActiveObject"] == [] and calls["Dispatch"] == []
    assert apps[USER].visible_writes == [] and apps[AGENT].visible_writes == []
    assert com.alive_at_uninitialize == []  # every COM object let go first
    assert adapter._unavailable == str(refused.value)


@pytest.mark.asyncio
async def test_a_bound_solidworks_that_never_registers_fails_after_the_wait(
    make: Any, monkeypatch: pytest.MonkeyPatch, calls: dict[str, list[Any]]
) -> None:
    entries, _apps = _desk()
    adapter, _com = make(entries[:1], pid=str(AGENT))
    clock = iter([0.0, 3.0, 11.0])
    monkeypatch.setattr(
        pywin32_mod, "time", SimpleNamespace(monotonic=lambda: next(clock))
    )

    with pytest.raises(SolidWorksInstanceUnavailable, match="still starting"):
        await adapter._session_coordinator.connect(10.0)

    assert calls["sleep"] == [0.5]
    assert calls["Dispatch"] == []


@pytest.mark.asyncio
async def test_a_bound_pid_of_another_program_fails_at_once(
    make: Any, monkeypatch: pytest.MonkeyPatch, calls: dict[str, list[Any]]
) -> None:
    entries, _apps = _desk()
    adapter, _com = make(entries, pid="4242", alive={USER, AGENT, 4242})
    monkeypatch.setattr(
        pywin32_mod.instances,
        "process_name",
        lambda pid: "python.exe" if pid == 4242 else "SLDWORKS.exe",
    )

    with pytest.raises(
        SolidWorksInstanceUnavailable, match="python.exe, not SolidWorks"
    ):
        await adapter.connect()

    assert calls["sleep"] == []  # nothing to wait for


@pytest.mark.asyncio
async def test_an_invalid_setting_connects_to_nothing(
    make: Any, calls: dict[str, list[Any]]
) -> None:
    entries, _apps = _desk()
    adapter, _com = make(entries, pid="abc")

    with pytest.raises(SolidWorksInstanceUnavailable, match="must be a process id"):
        await adapter.connect()

    assert calls["GetActiveObject"] == [] and calls["Dispatch"] == []
    assert "must be a process id" in (await adapter.connection_problem() or "")


@pytest.mark.asyncio
async def test_a_bound_adapter_never_falls_back_when_the_table_cant_be_read(
    make: Any, calls: dict[str, list[Any]]
) -> None:
    entries, _apps = _desk()
    adapter, com = make(entries, pid=str(AGENT))
    com.unreadable = True

    with pytest.raises(
        SolidWorksInstanceUnavailable, match=r"\(SOLIDWORKS_MCP_PID=13388\): no table"
    ):
        await adapter.connect()

    assert calls["GetActiveObject"] == [] and calls["Dispatch"] == []


# ---------------------------------------------------------------- unbound


@pytest.mark.asyncio
async def test_unbound_takes_the_visible_one_and_shows_it_as_before(
    make: Any, calls: dict[str, list[Any]]
) -> None:
    entries, apps = _desk()
    adapter, com = make(entries)

    await adapter.connect()

    assert adapter.swApp._app is apps[USER]
    assert apps[USER].visible_writes == [True]  # unbound: today's behaviour
    assert apps[AGENT].visible_writes == []
    assert calls["GetActiveObject"] == [] and calls["Dispatch"] == []
    com.CoUninitialize()
    assert com.alive_at_uninitialize == [USER]  # only the chosen one is kept
    assert await adapter.connection_problem() is None


@pytest.mark.asyncio
async def test_unbound_refuses_another_programs_hidden_solidworks(
    make: Any, calls: dict[str, list[Any]]
) -> None:
    """The user's SolidWorks opened after an agent's can't be reached: refused, not taken."""
    entries, apps = _desk("agent first")
    adapter, com = make(entries)

    with pytest.raises(SolidWorksInstanceUnavailable) as refused:
        await adapter.connect()

    message = str(refused.value)
    assert message.startswith("Only hidden SolidWorks instances started with /embed")
    assert "SolidWorks 22352 runs but COM can't reach it" in message
    assert apps[AGENT].visible_writes == [] and apps[USER].visible_writes == []
    assert calls["GetActiveObject"] == [] and calls["Dispatch"] == []
    assert com.alive_at_uninitialize == []
    assert await adapter.connection_problem() == message


@pytest.mark.asyncio
async def test_unbound_takes_a_hidden_solidworks_a_headless_server_left(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    hidden = App(4444, False)
    adapter, _com = make([Entry(CLASS_MONIKER, hidden)])
    monkeypatch.setenv("SOLIDWORKS_MCP_HEADLESS", "1")

    await adapter.connect()

    assert adapter.swApp._app is hidden
    assert hidden.visible_writes == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize("unreadable", [False, True])
async def test_unbound_with_no_solidworks_in_the_table_attaches_or_starts_as_before(
    make: Any, calls: dict[str, list[Any]], unreadable: bool
) -> None:
    adapter, com = make([])
    com.unreadable = unreadable

    await adapter.connect()

    assert calls["GetActiveObject"] == ["SldWorks.Application"]
    assert calls["Dispatch"] == ["SldWorks.Application"]
    assert adapter.swApp.pid == 7777
    assert adapter.swApp.visible_writes == [True]


# ---------------------------------------------------------------- each tool's check


@pytest.mark.asyncio
async def test_a_bound_adapter_that_never_connected_connects_on_a_later_call(
    make: Any, calls: dict[str, list[Any]]
) -> None:
    entries, apps = _desk()
    adapter, com = make(entries[:1], pid=str(AGENT))
    com.unreadable = False

    first = await adapter.connection_problem()  # nothing registered, no wait

    assert first is not None and "(SOLIDWORKS_MCP_PID=13388)" in first
    assert calls["sleep"] == []
    com.entries.extend(entries[1:])
    assert await adapter.connection_problem() is None
    assert adapter.swApp._app is apps[AGENT]
    assert calls["Dispatch"] == []


@pytest.mark.asyncio
async def test_a_bound_solidworks_that_ends_is_reported_and_never_replaced(
    make: Any, calls: dict[str, list[Any]]
) -> None:
    """The process ends, another SolidWorks runs: the adapter stays bound to the ended one."""
    entries, apps = _desk()
    running = {USER, AGENT}
    adapter, com = make(entries, pid=str(AGENT), alive=running)
    await adapter.connect()
    com.entries[:] = [e for e in com.entries if e.app is not apps[AGENT]]
    running.discard(AGENT)

    problem = await adapter.connection_problem()

    assert problem is not None and problem.startswith(
        "No SolidWorks with process id 13388 can be reached"
    )
    assert "no process 13388 is running" in problem
    assert adapter.swApp is None
    assert apps[USER].visible_writes == []
    assert calls["GetActiveObject"] == [] and calls["Dispatch"] == []


@pytest.mark.asyncio
async def test_every_reconnect_keeps_the_binding_the_adapter_was_made_with(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries, apps = _desk()
    adapter, _com = make(entries, pid=str(AGENT))
    monkeypatch.setenv("SOLIDWORKS_MCP_PID", str(USER))  # changed after the start

    for _ in range(2):
        await adapter.connect()
        assert adapter.swApp._app is apps[AGENT]
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_an_unbound_adapter_that_failed_otherwise_is_left_as_it_was(
    make: Any,
) -> None:
    adapter, _com = make([])

    assert await adapter.connection_problem() is None  # never connected: as before
    assert adapter.swApp is None


@pytest.mark.asyncio
async def test_two_calls_at_once_reconnect_once(make: Any) -> None:
    entries, apps = _desk()
    adapter, _com = make(entries, pid=str(AGENT))
    connects = 0
    real = adapter._connect

    async def counted(wait_seconds: float) -> None:
        nonlocal connects
        connects += 1
        # Let the other call run now (asyncio.sleep is a no-op in these tests).
        loop = asyncio.get_running_loop()
        turn = loop.create_future()
        loop.call_soon(turn.set_result, None)
        await turn
        await real(wait_seconds)

    adapter._connect = counted  # type: ignore[method-assign]

    answers = await asyncio.gather(
        adapter.connection_problem(), adapter.connection_problem()
    )

    assert answers == [None, None]
    assert connects == 1
    assert adapter.swApp._app is apps[AGENT]


@pytest.mark.asyncio
async def test_another_connect_failure_of_a_bound_adapter_is_its_message(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries, _apps = _desk()
    adapter, _com = make(entries, pid=str(AGENT))

    async def not_ready(_app: Any) -> None:
        raise SolidWorksMCPError("did not become ready")

    monkeypatch.setattr(
        adapter._session_coordinator, "wait_for_server_ready", not_ready
    )

    problem = await adapter.connection_problem()

    assert problem == "Failed to connect to SolidWorks: did not become ready"
    assert adapter._unavailable is None


@pytest.mark.asyncio
async def test_the_missing_message_still_comes_when_the_table_fails_after_the_lookup(
    make: Any,
) -> None:
    entries, _apps = _desk()
    adapter, com = make(entries[:1], pid="999")
    read_table = com.GetRunningObjectTable
    looks = 0

    def once() -> Any:
        nonlocal looks
        looks += 1
        if looks > 1:
            raise RuntimeError("gone")
        return read_table()

    com.GetRunningObjectTable = once

    with pytest.raises(SolidWorksInstanceUnavailable) as refused:
        await adapter.connect()

    assert str(refused.value).endswith("SolidWorks reachable now: none.")


@pytest.mark.asyncio
async def test_a_failed_repair_of_the_options_never_stops_a_connect(make: Any) -> None:
    entries, apps = _desk()
    adapter, _com = make(entries, pid=str(AGENT))

    def broken(_app: Any) -> dict[int, bool]:
        raise RuntimeError("ledger unreadable")

    adapter._user_settings.recover = broken

    await adapter.connect()

    assert adapter.swApp._app is apps[AGENT]
