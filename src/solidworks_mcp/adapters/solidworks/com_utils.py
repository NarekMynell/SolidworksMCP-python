"""Small COM helpers shared by the selection / face / rebuild modules.

One copy of each, so error-handling and flagging behaviour cannot drift
between modules.
"""

from __future__ import annotations

import os
import time
from typing import Any

from .. import sw_type_info as _sw_type_info

#: Named in 2.2.0 (#276 and the export comments that called Copy "Silent").
#: ``SaveAs`` version: the running release's format.
SAVE_AS_CURRENT_VERSION = 0
#: ``swSaveAsOptions_e`` flags for ``SaveAs3`` / ``Extension.SaveAs2``. Save
#: As and Save a Copy are different things: with neither flag the open
#: document becomes the file written (File > Save As); ``SAVE_AS_COPY`` writes
#: the file and the open document keeps its own path, as an export does.
SAVE_AS_SILENT = 1
SAVE_AS_COPY = 2

#: The pauses after a COM operation, seconds (``pywin32_adapter._settle_after``):
#: every operation (``SOLIDWORKS_MCP_COM_SETTLE_SECONDS``) and one that opens,
#: makes or closes a document (``SOLIDWORKS_MCP_DOC_SETTLE_SECONDS``).
DEFAULT_COM_SETTLE_SECONDS = 0.25
DEFAULT_DOC_SETTLE_SECONDS = 1.0


def settle_seconds(variable: str, default: float) -> float:
    """A non-negative pause from the environment variable, else ``default``."""
    try:
        return max(0.0, float(os.getenv(variable, default)))
    except ValueError:
        return default


def pause_after_document(major: int | None = None) -> None:
    """The pause after SolidWorks makes, opens or closes a document (COM pitfall #26).

    For work that makes a document inside one operation, which the adapter
    pauses after only at its end. SolidWorks 2025 and older (``major``) need
    none unless the environment asks (``speed.default_pauses``).
    """
    from .speed import default_pauses

    pause = settle_seconds(
        "SOLIDWORKS_MCP_DOC_SETTLE_SECONDS", default_pauses(major)[1]
    )
    if pause > 0:
        time.sleep(pause)


def attempt(adapter: Any, fn: Any, default: Any = None) -> Any:
    """Run ``fn`` through the adapter's ``_attempt`` (exceptions -> default)."""
    return adapter._attempt(fn, default=default)


def flag(adapter: Any, obj: Any, *names: str) -> None:
    """Flag just ``names`` as methods on ``obj`` (no-op for ``None``/fakes).

    Flagging a whole interface costs ~27 ms per fresh dispatch (see
    ``WALK_MEMBERS`` in feature_walk); SolidWorks hands back a fresh
    dispatch on most calls, so flag only what is about to be read.
    """
    attempt(adapter, lambda: _sw_type_info.flag_members(obj, *names), 0)


def as_list(value: Any) -> list[Any]:
    """Normalise a COM array/scalar/None return into a list."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def selection_count(adapter: Any, model: Any) -> int | None:
    """Number of entities currently selected in ``model``, or None."""
    sel_mgr = attempt(adapter, lambda: model.SelectionManager)
    if sel_mgr is None:
        return None
    flag(adapter, sel_mgr, "GetSelectedObjectCount2")
    count = attempt(adapter, lambda: sel_mgr.GetSelectedObjectCount2(-1))
    return int(count) if isinstance(count, (int, float)) else None


def strip_op_prefix(error: str | None, operation_name: str) -> str | None:
    """Drop ``_handle_com_operation``'s generic ``"Error in <op>: "`` prefix.

    Expected failures (not found, nothing to select, rebuild errors) then read
    as plain sentences for the LLM caller.
    """
    if not error:
        return error
    return error.removeprefix(f"Error in {operation_name}: ")


def string_array(values: list[str]) -> Any:
    """``VARIANT(VT_ARRAY | VT_BSTR)``, e.g. configuration names (tuple when pywin32 is absent)."""
    try:
        import pythoncom
        import win32com.client as w32

        return w32.VARIANT(
            pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [str(v) for v in values]
        )
    except ImportError:  # non-Windows
        return tuple(values)


def double_array(values: list[float]) -> Any:
    """``VARIANT(VT_ARRAY | VT_R8)`` for array-valued COM properties (tuple when pywin32 is absent)."""
    try:
        import pythoncom
        import win32com.client as w32

        return w32.VARIANT(
            pythoncom.VT_ARRAY | pythoncom.VT_R8, [float(v) for v in values]
        )
    except ImportError:  # non-Windows
        return tuple(values)


def long_array(values: list[int]) -> Any:
    """``VARIANT(VT_ARRAY | VT_I4)``, e.g. one orientation per component (tuple when pywin32 is absent)."""
    try:
        import pythoncom
        import win32com.client as w32

        return w32.VARIANT(
            pythoncom.VT_ARRAY | pythoncom.VT_I4, [int(v) for v in values]
        )
    except ImportError:  # non-Windows
        return tuple(values)


def byte_array(value: bytes) -> Any:
    """``VARIANT(VT_ARRAY | VT_UI1)``, e.g. a persistent reference (bytes when pywin32 is absent)."""
    try:
        import pythoncom
        import win32com.client as w32

        return w32.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_UI1, value)
    except ImportError:  # non-Windows
        return value


def dispatch_array(values: list[Any]) -> Any:
    """``VARIANT(VT_ARRAY | VT_DISPATCH)``, e.g. edges for a flange (tuple when pywin32 is absent)."""
    try:
        import pythoncom
        import win32com.client as w32

        return w32.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, list(values))
    except ImportError:  # non-Windows
        return tuple(values)


def long_ref(value: int = 0) -> Any:
    """``VARIANT(VT_BYREF | VT_I4)`` for a ``Long`` out-parameter (int when pywin32 is absent).

    ``IFeatureManager.InsertGlobalBoundingBox``'s ``Status`` is a type
    mismatch as a plain int (checked on SolidWorks 2026).
    """
    try:
        import pythoncom
        import win32com.client as w32

        return w32.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, int(value))
    except ImportError:  # non-Windows
        return int(value)
