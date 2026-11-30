"""SolidWorks at full speed while the server drives it (``solidworks.speed``)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import speed


class FakeKernel32:
    """``kernel32`` that takes the throttling opt-out only for the masks in ``accepted``."""

    def __init__(self, accepted: set[int], handle: int = 7) -> None:
        self.accepted = accepted
        self.handle = handle
        self.asked: list[int] = []
        self.closed: list[int] = []
        self.opened: list[int] = []

    def OpenProcess(self, access: int, inherit: bool, pid: int) -> int:  # noqa: N802
        self.opened.append(pid)
        return self.handle

    def GetCurrentProcess(self) -> int:  # noqa: N802
        return -1

    def SetProcessInformation(
        self, handle: int, kind: int, state: Any, size: int
    ) -> int:  # noqa: N802
        mask = state._obj.ControlMask
        self.asked.append(mask)
        return (
            1
            if mask in self.accepted and kind == 4 and state._obj.StateMask == 0
            else 0
        )

    def CloseHandle(self, handle: int) -> None:  # noqa: N802
        self.closed.append(handle)


def test_a_solidworks_process_is_opted_out_of_throttling_and_its_handle_closed() -> (
    None
):
    kernel32 = FakeKernel32({0x5})

    assert speed.unthrottle(4242, kernel32) is True
    assert (kernel32.opened, kernel32.asked, kernel32.closed) == ([4242], [0x5], [7])


def test_older_windows_takes_execution_speed_alone() -> None:
    kernel32 = FakeKernel32({0x1})

    assert speed.unthrottle(None, kernel32) is True  # the server itself
    assert kernel32.asked == [0x5, 0x1]
    assert kernel32.closed == []  # its own pseudo-handle is never closed


def test_a_refusal_or_an_unopened_process_is_no_harm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert speed.unthrottle(4242, FakeKernel32(set())) is False
    assert speed.unthrottle(4242, FakeKernel32({0x5}, handle=0)) is False
    monkeypatch.setattr(speed.sys, "platform", "linux")
    assert speed.unthrottle(4242) is False


@pytest.mark.parametrize(
    ("revision", "major"), [("33.4.0", 33), ("34.0.1", 34), (None, None), ("x", None)]
)
def test_the_major_revision(revision: Any, major: int | None) -> None:
    assert speed.major_revision(revision) == major


def test_solidworks_2025_and_older_need_no_pause() -> None:
    assert speed.default_pauses(33) == (0.0, 0.0)
    assert speed.default_pauses(32) == (0.0, 0.0)
    assert speed.default_pauses(34) == speed.PAUSES
    assert speed.default_pauses(None) == speed.PAUSES


class Thing(SimpleNamespace):
    """A COM object's stand-in whose attribute writes are recorded."""

    def __init__(self, log: list[tuple[str, Any]], **values: Any) -> None:
        super().__init__(**values)
        object.__setattr__(self, "_log", log)

    def __setattr__(self, name: str, value: Any) -> None:
        self._log.append((name, value))
        object.__setattr__(self, name, value)


def adapter_with(
    kind: int, major: int | None
) -> tuple[Any, list[tuple[str, Any]], list[str]]:
    log: list[tuple[str, Any]] = []
    redrawn: list[str] = []
    manager = Thing(log, EnableFeatureTree=True, EnableFeatureTreeWindow=True)
    view = Thing(log, EnableGraphicsUpdate=True)
    model = SimpleNamespace(
        GetType=lambda: kind,
        FeatureManager=manager,
        ActiveView=view,
        GraphicsRedraw2=lambda: redrawn.append("redraw"),
    )
    app = Thing(log, ActiveDoc=model, CommandInProgress=False)

    def attempt(operation: Any, default: Any = None) -> Any:
        try:
            return operation()
        except Exception:
            return default

    adapter = SimpleNamespace(swApp=app, _sw_major=major, _attempt=attempt)
    return adapter, log, redrawn


def test_a_modelling_call_runs_with_the_view_and_tree_still_and_everything_comes_back() -> (
    None
):
    adapter, log, redrawn = adapter_with(kind=1, major=33)

    with speed.quiet_view(adapter, "create_plates"):
        during = list(log)
    assert during == [
        ("CommandInProgress", True),
        ("EnableFeatureTree", False),
        ("EnableFeatureTreeWindow", False),
        ("EnableGraphicsUpdate", False),
    ]
    assert log[len(during) :] == [
        ("EnableGraphicsUpdate", True),
        ("EnableFeatureTreeWindow", True),
        ("EnableFeatureTree", True),
        ("CommandInProgress", False),
    ]
    assert redrawn == ["redraw"]


def test_everything_comes_back_after_a_failed_call() -> None:
    adapter, log, _ = adapter_with(kind=2, major=33)

    with pytest.raises(ValueError), speed.quiet_view(adapter, "check_joints"):
        raise ValueError("refused")
    assert adapter.swApp.CommandInProgress is False
    assert adapter.swApp.ActiveDoc.FeatureManager.EnableFeatureTree is True
    assert adapter.swApp.ActiveDoc.ActiveView.EnableGraphicsUpdate is True


def test_solidworks_2026_is_never_told_a_command_runs() -> None:
    adapter, log, _ = adapter_with(kind=1, major=34)

    with speed.quiet_view(adapter, "create_cuts"):
        pass
    assert (
        "CommandInProgress",
        True,
    ) not in log  # it crashed sooner with it (pitfall #26)
    assert ("EnableFeatureTree", False) in log


@pytest.mark.parametrize(
    "operation", ["export_image", "export_glb", "open_model", "close_model"]
)
def test_calls_that_draw_or_change_documents_keep_everything_on(operation: str) -> None:
    adapter, log, redrawn = adapter_with(kind=1, major=33)

    with speed.quiet_view(adapter, operation):
        pass
    assert (log, redrawn) == ([], [])


def test_a_drawing_keeps_its_views_drawn() -> None:
    adapter, log, redrawn = adapter_with(kind=3, major=33)

    with speed.quiet_view(adapter, "add_note"):
        pass
    assert log == [("CommandInProgress", True), ("CommandInProgress", False)]
    assert redrawn == []


def test_without_solidworks_nothing_happens() -> None:
    with speed.quiet_view(SimpleNamespace(swApp=None), "create_plates"):
        pass
