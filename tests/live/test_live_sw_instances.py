"""Several SolidWorks on one PC: bound by process id, or the visible one, on real SolidWorks.

Starts a hidden SolidWorks of its own (``SLDWORKS.exe /embed``, see
``hidden_solidworks.py``) and kills it at the end. Any other SolidWorks (one
you have open) is only asked its process id and ``Visible``: the unbound
choice is read, never connected. It measures and checks:

1. The Running Object Table before and with the hidden one: each SolidWorks
   name, process id and visibility, how long the ``SolidWorks_PID_`` name
   took, what ``GetActiveObject`` gives, and the hidden one's memory.
2. The unbound choice with both running.
3. An adapter bound to the hidden one (``pid`` in its config, as
   ``SOLIDWORKS_MCP_PID`` gives it): the instance it reached, its visibility
   before and after (still hidden), and a tool through the server's stack.
4. A pid with no SolidWorks (this test's own process): each tool's error,
   how long it took, and no SolidWorks started.
5. The bound SolidWorks killed: the next tool's error; the adapter stays
   bound, and the other SolidWorks is not taken.

Writes ``docs/proofs/solidworks-instances.json`` before it asserts. Skipped
in a run bound with ``SOLIDWORKS_MCP_PID``: it starts and kills its own.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.live.hidden_solidworks import hidden_solidworks, rot_names

pytestmark = pytest.mark.asyncio

ROOT = Path(__file__).parents[2]
RECEIPT = ROOT / "docs" / "proofs" / "solidworks-instances.json"


@pytest.fixture(autouse=True)
def _pace_live_tests() -> Iterator[None]:
    """No drain after this test: unbound, it would close an open SolidWorks's documents."""
    yield


def _commit() -> str:
    head = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", "src"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return f"{head}{' + uncommitted src changes' if dirty else ''}"


def _table() -> list[dict[str, Any]]:
    """Each SolidWorks the table reaches, and its SolidWorks names (read only)."""
    import pythoncom
    from win32com.client import dynamic

    from solidworks_mcp.adapters.solidworks import instances

    running = instances.read_instances(pythoncom, dynamic.Dispatch)
    try:
        return [
            {"pid": i.pid, "visible": i.visible, "embedded": i.embedded}
            for i in running
        ]
    finally:
        running.clear()


def _read(obj: Any, name: str) -> Any:
    value = getattr(obj, name)
    return value() if callable(value) else value


def _names() -> list[str]:
    from solidworks_mcp.adapters.solidworks.instances import CLASS_MONIKER, PID_MONIKER

    return [
        n
        for n in rot_names()
        if n.upper() == CLASS_MONIKER.upper()
        or n.upper().startswith(PID_MONIKER.upper())
    ]


def _working_set_gb(pid: int) -> float:
    import win32api
    import win32con
    import win32process

    handle = win32api.OpenProcess(
        win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid
    )
    try:
        return round(
            win32process.GetProcessMemoryInfo(handle)["WorkingSetSize"] / 1024**3, 3
        )
    finally:
        win32api.CloseHandle(handle)


async def _tools(adapter: Any) -> Any:
    from fastmcp import FastMCP

    from solidworks_mcp.tools import register_tools

    mcp = FastMCP("instances-live")
    await register_tools(mcp, adapter, {})
    return mcp


async def _call(mcp: Any, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    result = (await mcp.call_tool(name, arguments)).structured_content
    return {
        "status": result.get("status"),
        "error_type": result.get("error_type"),
        "message": result.get("message"),
        "seconds": round(time.perf_counter() - started, 3),
    }


async def test_several_solidworks_on_one_pc() -> None:
    if os.getenv("SOLIDWORKS_MCP_PID", "").strip():
        pytest.skip("starts and kills its own SolidWorks: run it unbound")
    import pythoncom
    from win32com.client import dynamic

    from solidworks_mcp.adapters.pywin32_adapter import PyWin32Adapter
    from solidworks_mcp.adapters.solidworks import instances

    receipt: dict[str, Any] = {
        "checked_at": datetime.now(UTC).isoformat(),
        "commit": _commit(),
    }
    checks: dict[str, bool] = {}
    try:
        receipt["before"] = {"names": _names(), "solidworks": _table()}
        processes_before = instances.solidworks_processes()
        with hidden_solidworks() as hidden:
            receipt["hidden"] = {
                "pid": hidden.pid,
                "name_registered_after_s": hidden.registered_after_s,
            }
            time.sleep(5)  # settle, then read its memory
            receipt["hidden"]["working_set_gb"] = _working_set_gb(hidden.pid)
            receipt["with_hidden"] = {"names": _names(), "solidworks": _table()}
            active = dynamic.Dispatch(
                pythoncom.GetActiveObject("SldWorks.Application").QueryInterface(
                    pythoncom.IID_IDispatch
                )
            )
            # Unflagged: late binding may give a zero-arg method as its value.
            receipt["get_active_object_pid"] = int(_read(active, "GetProcessID"))
            receipt["solidworks"] = str(_read(active, "RevisionNumber"))
            del active
            running = instances.read_instances(pythoncom, dynamic.Dispatch)
            try:
                chosen = instances.choose_unbound(running)
                receipt["unbound_choice_pid"] = chosen.pid if chosen else None
            finally:
                running.clear()
                chosen = None

            # 3. Bound to the hidden one.
            adapter = PyWin32Adapter({"pid": hidden.pid})
            started = time.perf_counter()
            await adapter.connect()
            connect_s = round(time.perf_counter() - started, 3)
            bound_mcp = await _tools(adapter)
            listed = await _call(bound_mcp, "list_open_documents", {})
            receipt["bound"] = {
                "pid_reached": int(_read(adapter.swApp, "GetProcessID")),
                "visible_after_connect": bool(_read(adapter.swApp, "Visible")),
                "connect_s": connect_s,
                "list_open_documents": listed,
            }

            # 4. A pid with no SolidWorks.
            missing = PyWin32Adapter({"pid": os.getpid()})
            missing_mcp = await _tools(missing)
            receipt["no_solidworks_pid"] = {
                "pid": os.getpid(),
                "calls": {
                    name: await _call(missing_mcp, name, arguments)
                    for name, arguments in (
                        ("get_model_info", {}),
                        ("create_part", {"input_data": {"name": "nothing"}}),
                        ("list_open_documents", {}),
                    )
                },
                "solidworks_processes": instances.solidworks_processes(),
            }

            # 5. The bound one killed.
            hidden.process.kill()
            hidden.process.wait(60)
            after_kill = await _call(bound_mcp, "list_open_documents", {})
            receipt["killed"] = {
                "next_call": after_kill,
                "adapter_still_bound_to": adapter._bound_pid,
                "connected": adapter.swApp is not None,
                "names_after": _names(),
                "solidworks_processes": instances.solidworks_processes(),
            }
            await adapter.disconnect()
        receipt["after"] = {"names": _names(), "solidworks": _table()}

        mine = {"pid": hidden.pid, "visible": False, "embedded": True}
        others = receipt["before"]["solidworks"]
        missing_calls = receipt["no_solidworks_pid"]["calls"].values()
        checks = {
            "the hidden one registered SolidWorks_PID_<pid>": (
                f"SolidWorks_PID_{hidden.pid}" in receipt["with_hidden"]["names"]
            ),
            "the hidden one is reached by its pid, hidden": mine
            in receipt["with_hidden"]["solidworks"],
            "GetActiveObject still gives the one registered first": not others
            or receipt["get_active_object_pid"] == others[0]["pid"],
            "unbound, the visible one is chosen": receipt["unbound_choice_pid"]
            == next((s["pid"] for s in others if s["visible"]), None),
            "bound, the hidden one is reached": receipt["bound"]["pid_reached"]
            == hidden.pid,
            "bound, it stays hidden": receipt["bound"]["visible_after_connect"]
            is False,
            "a tool works through the bound server": listed["status"] == "success",
            "every tool says no SolidWorks has that pid": all(
                c["error_type"] == "solidworks_instance_missing" for c in missing_calls
            ),
            "no SolidWorks was started for a missing pid": receipt["no_solidworks_pid"][
                "solidworks_processes"
            ]
            == sorted([*processes_before, hidden.pid]),
            "after the kill the next tool says so": after_kill["error_type"]
            == "solidworks_instance_missing"
            and f"no process {hidden.pid} is running" in (after_kill["message"] or ""),
            "the adapter stays bound and takes no other": receipt["killed"][
                "adapter_still_bound_to"
            ]
            == hidden.pid
            and receipt["killed"]["connected"] is False,
            "the other SolidWorks are as before": receipt["after"]["solidworks"]
            == others
            and receipt["killed"]["solidworks_processes"] == processes_before,
        }
    finally:
        receipt["checks"] = checks
        receipt["passed"] = bool(checks) and all(checks.values())
        RECEIPT.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    assert receipt["passed"], {k: v for k, v in checks.items() if not v}
