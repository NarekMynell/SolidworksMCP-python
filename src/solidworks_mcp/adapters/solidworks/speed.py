"""SolidWorks at full speed while the server drives it.

Measured on the Opus platform (2026-11-30, SolidWorks 2025 SP4): a task's calls in
the person's on-screen SolidWorks ran up to ten times slower for a quarter of an
hour than the same calls later, and three times slower than in a hidden
SolidWorks (a 69-hole plate: 40 s on screen, 13.5 s hidden). Three things keep it
fast, each put back as it was:

- **No power throttling.** Windows 11 slows a process whose windows are covered
  or minimized (it stops honouring its timer resolution, and EcoQoS lowers its
  clock): every cross-process call then waits a timer tick or two. The server
  opts the SolidWorks it binds, and itself, out
  (``SetProcessInformation(ProcessPowerThrottling)``, execution speed and timer
  resolution).
- **Nothing redrawn mid-call.** During a modelling or checking call the model's
  view stops redrawing and its FeatureManager tree stops refreshing
  (``IModelView.EnableGraphicsUpdate``, ``IFeatureManager.EnableFeatureTree`` and
  ``EnableFeatureTreeWindow``), and on SolidWorks 2025 and older SolidWorks is
  told a command is in progress (``ISldWorks.CommandInProgress``: "improves
  performance of out-of-process applications"; on 2026 it made pitfall #26's
  crash come sooner). Calls that render (images, previews) or change which
  document is open keep everything on.
- **No pause where nothing crashes.** The pauses after each call guard against
  SolidWorks 2026 SP04 (3DEXPERIENCE), which crashed in its idle-time refresh
  under back-to-back calls (pitfall #26). SolidWorks 2025 and older get none
  unless the environment asks for them.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

#: ``PROCESS_INFORMATION_CLASS.ProcessPowerThrottling`` and its state's version.
_POWER_THROTTLING = 4
_STATE_VERSION = 1
#: ``PROCESS_POWER_THROTTLING_EXECUTION_SPEED`` and ``..._IGNORE_TIMER_RESOLUTION``.
_EXECUTION_SPEED = 0x1
_IGNORE_TIMER_RESOLUTION = 0x4
_PROCESS_SET_INFORMATION = 0x0200

#: The last SolidWorks major revision that needs no pause after calls
#: (``RevisionNumber`` 33.x is SolidWorks 2025).
QUIET_UNTIL_MAJOR = 33
#: The pauses (seconds) after a call and after a document call on later ones.
PAUSES = (0.25, 1.0)

#: Calls that draw what the view shows, or open, make, switch or close
#: documents: they run with everything on.
DRAWN = frozenset(
    {
        "activate_document",
        "build_weldment_profile",
        "close_model",
        "create_assembly",
        "create_drawing",
        "create_part",
        "create_technical_drawing",
        "export_glb",
        "export_image",
        "open_model",
        "pack_and_go_assembly",
        "save_body_as_part",
        "standard_drawing_views",
    }
)
#: ``swDocumentTypes_e``: parts and assemblies are modelled; drawings keep their
#: views drawn.
_MODELLED = (1, 2)


class _ThrottlingState(ctypes.Structure):
    _fields_ = [
        ("Version", ctypes.c_ulong),
        ("ControlMask", ctypes.c_ulong),
        ("StateMask", ctypes.c_ulong),
    ]


def unthrottle(pid: int | None, kernel32: Any = None) -> bool:
    """Opt a process (``pid``, or this one when None) out of power throttling.

    Execution speed and timer resolution are both asked for; Windows before 11
    22H2 knows only the first, so it is asked alone when both are refused.

    Returns:
        bool: Whether Windows took it (always False off Windows).
    """
    if kernel32 is None:
        if sys.platform != "win32":
            return False
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    handle = (
        kernel32.OpenProcess(_PROCESS_SET_INFORMATION, False, int(pid))
        if pid
        else kernel32.GetCurrentProcess()
    )
    if not handle:
        return False
    try:
        for mask in (_EXECUTION_SPEED | _IGNORE_TIMER_RESOLUTION, _EXECUTION_SPEED):
            state = _ThrottlingState(_STATE_VERSION, mask, 0)
            if kernel32.SetProcessInformation(
                handle, _POWER_THROTTLING, ctypes.byref(state), ctypes.sizeof(state)
            ):
                return True
        return False
    finally:
        if pid:
            kernel32.CloseHandle(handle)


def major_revision(revision: Any) -> int | None:
    """SolidWorks' major revision from ``RevisionNumber`` (``"33.4.0"`` -> 33)."""
    try:
        return int(str(revision).split(".", 1)[0])
    except ValueError:
        return None


def default_pauses(major: int | None) -> tuple[float, float]:
    """The pauses after a call and after a document call, before the environment's say."""
    if major is not None and major <= QUIET_UNTIL_MAJOR:
        return (0.0, 0.0)
    return PAUSES


@contextmanager
def quiet_view(adapter: Any, operation: str) -> Iterator[None]:
    """The active part or assembly neither redrawn nor its tree refreshed during
    one call (not one that draws or changes documents); everything goes back as
    it was, and the view is redrawn once."""
    app = getattr(adapter, "swApp", None)
    if app is None or operation in DRAWN:
        yield
        return
    model = adapter._attempt(lambda: app.ActiveDoc)
    kind = (
        adapter._attempt(lambda: int(model.GetType()), default=None) if model else None
    )
    undo: list[Any] = []

    def switch(target: Any, name: str, value: bool) -> None:
        before = adapter._attempt(lambda: bool(getattr(target, name)), default=None)
        if before is None or before == value:
            return
        adapter._attempt(lambda: setattr(target, name, value))
        undo.append(lambda: setattr(target, name, before))

    if (
        getattr(adapter, "_sw_major", None) is not None
        and adapter._sw_major <= QUIET_UNTIL_MAJOR
    ):
        switch(app, "CommandInProgress", True)
    view = None
    redraw = False
    if kind in _MODELLED:
        manager = adapter._attempt(lambda: model.FeatureManager)
        if manager is not None:
            switch(manager, "EnableFeatureTree", False)
            switch(manager, "EnableFeatureTreeWindow", False)
        view = adapter._attempt(lambda: model.ActiveView)
        if view is not None:
            switched = len(undo)
            switch(view, "EnableGraphicsUpdate", False)
            redraw = len(undo) > switched
    try:
        yield
    finally:
        for put_back in reversed(undo):
            adapter._attempt(put_back)
        if redraw:
            adapter._attempt(lambda: model.GraphicsRedraw2())
