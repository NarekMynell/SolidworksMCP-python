"""Export tools for SolidWorks MCP Server.

Provides tools for exporting SolidWorks models to various formats including STEP, IGES,
STL, GLB, PDF, DWG, and image formats.
"""

import json
import ntpath
import os
import struct
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, ClassVar, TypeVar

from fastmcp import FastMCP
from pydantic import BaseModel, Field, field_validator

from ..adapters.base import SolidWorksAdapter
from .document_target import DocumentInput
from .file_writes import given_path, writes_file
from .input_compat import CompatInput
from .tool_boundary import (
    ToolOperationError,
    UnsupportedOperationError,
    normalize_input,
    require_success,
    with_tool_boundary,
)

TInput = TypeVar("TInput", bound=BaseModel)


# Input schemas using Python 3.14 built-in types


class ExportFileInput(CompatInput, DocumentInput):
    """Input schema for exporting files.

    Attributes:
        file_path (str): The file path value.
        format_type (str): The format type value.
    """

    file_path: str = Field(description="Full path for the exported file")
    format_type: str | None = Field(
        default=None,
        description=(
            "Not needed: the file extension sets the format; defaults to the "
            "tool's own format"
        ),
    )


#: The standard views ``export_image`` turns the model to, and ``current``.
IMAGE_VIEWS = (
    "front",
    "back",
    "left",
    "right",
    "top",
    "bottom",
    "isometric",
    "dimetric",
    "trimetric",
    "current",
)
_VIEW_ALIASES = {"iso": "isometric"}


class ExportImageInput(CompatInput, DocumentInput):
    """Input schema for exporting images.

    Attributes:
        file_path (str | None): The file path value.
        format (str | None): The format value.
        format_type (str): The format type value.
        height (int): The height value.
        image_format (str | None): The image format value.
        keep_zoom (bool): Don't zoom to fit first.
        model_path (str | None): The model path value.
        orientation (str | None): The orientation value.
        output_path (str | None): The output path value.
        resolution (str | None): The resolution value.
        view_orientation (str): The view orientation value.
        width (int): The width value.
    """

    file_path: str | None = Field(
        default=None, description="Full path for the exported image"
    )
    output_path: str | None = Field(default=None, description="Alternative output path")
    model_path: str | None = Field(default=None, description="Path to the model file")
    format_type: str = Field(
        default="jpg", description="Image format (jpg, png, bmp, tiff)"
    )
    format: str | None = Field(default=None, description="Alternative format field")
    image_format: str | None = Field(default=None, description="Image format alias")
    width: int = Field(default=1920, description="Image width in pixels")
    height: int = Field(default=1080, description="Image height in pixels")
    resolution: str | None = Field(default=None, description="Resolution alias")
    view_orientation: str = Field(
        default="isometric",
        description=(
            "front, back, left, right, top, bottom, isometric (iso), dimetric, "
            "trimetric, or current"
        ),
    )
    orientation: str | None = Field(
        default=None, description="Alternative orientation field"
    )
    keep_zoom: bool = Field(
        default=False, description="Keep the zoom instead of fitting the whole model"
    )

    @field_validator("view_orientation", "orientation")
    @classmethod
    def _known_view(cls, value: str | None) -> str | None:
        """A view SolidWorks knows; an unknown name would save the current view unturned."""
        if value is None:
            return None
        name = _VIEW_ALIASES.get(str(value).strip().lower(), str(value).strip().lower())
        if name not in IMAGE_VIEWS:
            raise ValueError(
                f"unknown view {value!r}; use one of: {', '.join(IMAGE_VIEWS)}"
            )
        return name

    def model_post_init(self, __context: Any) -> None:
        """Provide model post init support for the export image input.

        Args:
            __context (Any): The context value.

        Returns:
            None: None.
        """
        if self.file_path is None:
            self.file_path = self.output_path
        if self.orientation is not None:
            self.view_orientation = self.orientation
        if self.image_format is not None:
            self.format_type = self.image_format.lower()
        if self.resolution and "x" in self.resolution.lower():
            width, height = self.resolution.lower().split("x", 1)
            self.width = int(width)
            self.height = int(height)


class ExportGlbInput(CompatInput, DocumentInput):
    """Input schema for ``export_glb``.

    Attributes:
        file_path (str): The .glb file to write, as an absolute path.
        model_path (str | None): An open document to export; the active one
            when None.
    """

    #: The tool the input is for, named when a path is refused.
    tool: ClassVar[str] = "export_glb"

    file_path: str = Field(
        description=(
            "Absolute path of the .glb file to write; its folder is created, "
            "and a file already there is replaced"
        )
    )
    model_path: str | None = Field(
        default=None,
        description=(
            "Full path or window title of an open part or assembly to export; "
            "the active document when left out"
        ),
    )

    @field_validator("file_path")
    @classmethod
    def _absolute_glb(cls, value: str) -> str:
        """An absolute path ending in .glb: a GLB is all this tool writes."""
        text = str(value).strip()
        suffix = PureWindowsPath(text).suffix.lower()
        if suffix != ".glb":
            raise ValueError(
                f"{cls.tool} writes .glb files, not {suffix or 'a path without one'}"
                "; other formats have their own export tools"
            )
        if not (PureWindowsPath(text).is_absolute() or os.path.isabs(text)):
            raise ValueError(f"{text!r} is not absolute; give the full path")
        return text


class ExportWebModelInput(ExportGlbInput):
    """Input schema for ``export_web_model``: the same as ``export_glb``'s.

    Attributes:
        file_path (str): The .glb file to write, as an absolute path.
        model_path (str | None): An open document to export; the active one
            when None.
    """

    tool: ClassVar[str] = "export_web_model"


#: The bodies ``export_web_model`` names in its reply as neither plate nor member;
#: the GLB lists them all.
_SKIPPED_SHOWN = 20


def _names(document: dict[str, Any] | None, needle: str) -> bool:
    """Whether ``needle`` names an open document: its title, path or file name."""
    if not document:
        return False
    path = str(document.get("path") or "")
    candidates = {str(document.get("title") or ""), path, ntpath.basename(path)}
    return needle.strip().lower() in {c.lower() for c in candidates if c}


#: A GLB's first chunk: its JSON document (glTF 2.0, "Binary glTF Layout").
_JSON_CHUNK = b"JSON"
#: glTF primitive modes that draw triangles: TRIANGLES, TRIANGLE_STRIP, TRIANGLE_FAN.
_TRIANGLES, _TRIANGLE_STRIP, _TRIANGLE_FAN = 4, 5, 6


@dataclass(frozen=True)
class GlbSummary:
    """What a GLB file holds, read from its header and JSON chunk.

    Attributes:
        size (int): The file's size in bytes.
        version (int): The glTF version in its header (2).
        meshes (int): Its meshes (one per part or component SolidWorks wrote).
        triangles (int): The triangles its meshes draw, all together.
        empty_meshes (int): Meshes that draw no triangle.
    """

    size: int
    version: int
    meshes: int
    triangles: int
    empty_meshes: int


def _primitive_triangles(primitive: Any, accessors: list[Any]) -> int:
    """The triangles one mesh primitive draws: from its index count, else its vertex count."""
    if not isinstance(primitive, dict):
        return 0
    source = primitive.get("indices")
    if source is None:
        source = (primitive.get("attributes") or {}).get("POSITION")
    if not isinstance(source, int) or not 0 <= source < len(accessors):
        return 0
    accessor = accessors[source] if isinstance(accessors[source], dict) else {}
    count = accessor.get("count")
    if not isinstance(count, int) or count < 0:
        return 0
    mode = primitive.get("mode", _TRIANGLES)
    if mode == _TRIANGLES:
        return count // 3
    if mode in (_TRIANGLE_STRIP, _TRIANGLE_FAN):
        return max(count - 2, 0)
    return 0  # points and lines


def _glb_summary(path: Path) -> GlbSummary:
    """The size, version, meshes and triangles of a GLB file.

    Reads the 12-byte header, then the JSON chunk that follows it; the binary
    chunk's bytes are not read.

    Raises:
        ToolOperationError: There is no file, it isn't a GLB 2.0 whose header
            gives its length, or its first chunk isn't a readable JSON document.
    """
    if not path.is_file():
        raise ToolOperationError(
            f"SolidWorks reported the export done, but there is no file at {path}"
        )
    size = path.stat().st_size
    with path.open("rb") as handle:
        header = handle.read(12)
        if len(header) < 12 or header[:4] != b"glTF":
            raise ToolOperationError(f"{path} is not a GLB file: it has no glTF header")
        version, length = struct.unpack("<II", header[4:])
        if version != 2 or length != size:
            raise ToolOperationError(
                f"{path} is not a valid GLB 2.0 file: version {version}, header length "
                f"{length} bytes, file {size} bytes"
            )
        chunk = handle.read(8)
        chunk_length = struct.unpack("<I", chunk[:4])[0] if len(chunk) == 8 else 0
        if chunk[4:] != _JSON_CHUNK or 20 + chunk_length > size:
            raise ToolOperationError(f"{path} is not a valid GLB file: no JSON chunk")
        try:
            document = json.loads(handle.read(chunk_length))
        except ValueError as error:
            raise ToolOperationError(
                f"{path} is not a valid GLB file: its JSON chunk doesn't parse ({error})"
            ) from error
    if not isinstance(document, dict):
        raise ToolOperationError(
            f"{path} is not a valid GLB file: its JSON isn't an object"
        )
    accessors = document.get("accessors")
    accessors = accessors if isinstance(accessors, list) else []
    meshes = document.get("meshes")
    per_mesh = [
        sum(
            _primitive_triangles(primitive, accessors)
            for primitive in (mesh.get("primitives") or [])
        )
        for mesh in (meshes if isinstance(meshes, list) else [])
        if isinstance(mesh, dict)
    ]
    return GlbSummary(
        size=size,
        version=version,
        meshes=len(per_mesh),
        triangles=sum(per_mesh),
        empty_meshes=sum(1 for triangles in per_mesh if triangles == 0),
    )


def _file_input(input_data: Any, format_type: str) -> Any:
    """Fill ``format_type`` with the tool's own format when it was left out.

    The file extension decides the format; the adapter is still told which
    format the tool exports.
    """
    if not isinstance(input_data, ExportFileInput) or input_data.format_type:
        return input_data
    return input_data.model_copy(update={"format_type": format_type})


@dataclass
class _Exported:
    """An export run on a chosen document, and how the active one was put back."""

    result: Any
    document: dict[str, Any] | None
    reactivated: str | None
    warning: str | None


async def _export_document(
    adapter: SolidWorksAdapter, wanted: str | None, tool: str, run: Any
) -> _Exported:
    """Run ``run()`` (an export) on the active document, or on the open one ``wanted`` names.

    That one is made active for the export, then the one active before is made
    active again.

    Raises:
        ToolOperationError: ``wanted`` names no open document, or the document
            is a drawing.
    """
    listed = await adapter.list_open_documents()
    if wanted:
        require_success(listed, context="Failed to list the open documents")
    documents = list(listed.data or []) if listed.is_success else []
    active = next((d for d in documents if d.get("is_active")), None)
    document = active
    if wanted and not _names(active, wanted):
        document = next((d for d in documents if _names(d, wanted)), None)
        if document is None:
            open_titles = ", ".join(str(d.get("title")) for d in documents)
            raise ToolOperationError(
                f"No open document matches {wanted!r}. Open: {open_titles or 'none'}"
            )
    if document and document.get("type") == "Drawing":
        raise ToolOperationError(
            f"{tool} needs a part or assembly document; "
            f"{document.get('title')} is a drawing"
        )
    switch = document is not active  # only when model_path names another
    if switch:
        require_success(
            await adapter.activate_document(wanted or ""),
            context=f"Failed to make {wanted} active for the export",
        )
    result = await run()
    reactivated = None
    warning = None
    if switch and active is not None:
        again = await adapter.activate_document(
            str(active.get("path") or active.get("title") or "")
        )
        if again.is_success:
            reactivated = active.get("title")
        else:
            warning = (
                f"{active.get('title')}, active before the export, could not be "
                f"made active again: {again.error}"
            )
    return _Exported(result, document, reactivated, warning)


async def register_export_tools(
    mcp: FastMCP, adapter: SolidWorksAdapter, config: dict[str, Any]
) -> int:
    """Register export tools with FastMCP.

    Registers comprehensive file export tools for SolidWorks automation supporting multiple
    industry-standard formats including neutral CAD formats, manufacturing formats, and
    documentation outputs.

    Args:
        mcp (FastMCP): The mcp value.
        adapter (SolidWorksAdapter): Adapter instance used for the operation.
        config (dict[str, Any]): Configuration values for the operation.

    Returns:
        int: The computed numeric result.

    Example:
                        ```python
                        from solidworks_mcp.tools.export import register_export_tools

                        tool_count = await register_export_tools(mcp, adapter, config)
                        print(f"Registered {tool_count} export tools")
                        ```
    """
    mcp = with_tool_boundary(mcp, adapter)
    tool_count = 0

    @mcp.tool()
    @writes_file(given_path)
    async def export_step(input_data: ExportFileInput) -> dict[str, Any]:
        """Write a STEP copy of the active document; it stays open on its own file.

        Use it to hand a model to another CAD system; it is the most widely read
        exchange format. SolidWorks picks the format from the file's extension, so end
        `file_path` in .step or .stp. Needs: an open, active part or assembly. Changes:
        writes the file, creating its folder and replacing a file already there; the
        open document is unchanged. Returns: `export` with `file_path` and `format`.
        Every reply also says `written_this_run` (the file was written during this
        call, not left from before) and `size_bytes`.

        Args:
            input_data: The export. `file_path` (ending in .step or .stp) is required;
                `format_type` is not needed: the file extension decides the
                format.

        Returns:
            dict[str, Any]: The file written.
        """
        input_data = _file_input(input_data, "step")
        file_path = input_data.file_path

        if hasattr(adapter, "export_step"):
            result = await adapter.export_step(input_data.model_dump())
        else:
            result = await adapter.export_file(file_path, "step")

        require_success(result, context="Failed to export STEP")
        if hasattr(adapter, "export_step"):
            return {
                "status": "success",
                "message": f"Exported to STEP format: {file_path}",
                "data": result.data,
                "execution_time": result.execution_time,
            }
        return {
            "status": "success",
            "message": f"Exported to STEP format: {file_path}",
            "export": {
                "file_path": file_path,
                "format": "STEP",
                "size_estimate": "Unknown",  # Would get actual file size
            },
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    @writes_file(given_path)
    async def export_iges(input_data: ExportFileInput) -> dict[str, Any]:
        """Write a IGES copy of the active document; it stays open on its own file.

        Use it only when the receiver can't read STEP; prefer `export_step`. SolidWorks
        picks the format from the file's extension, so end `file_path` in .igs or .iges.
        Needs: an open, active part or assembly. Changes: writes the file, creating its
        folder and replacing a file already there; the open document is unchanged.
        Returns: `export` with `file_path` and `format`.
        Every reply also says `written_this_run` (the file was written during this
        call, not left from before) and `size_bytes`.

        Args:
            input_data: The export. `file_path` (ending in .igs or .iges) is required;
                `format_type` is not needed: the file extension decides the
                format.

        Returns:
            dict[str, Any]: The file written.
        """
        input_data = _file_input(input_data, "iges")
        if hasattr(adapter, "export_iges"):
            result = await adapter.export_iges(input_data.model_dump())
        else:
            result = await adapter.export_file(input_data.file_path, "iges")

        require_success(result, context="Failed to export IGES")
        if hasattr(adapter, "export_iges"):
            return {
                "status": "success",
                "message": f"Exported to IGES format: {input_data.file_path}",
                "data": result.data,
                "execution_time": result.execution_time,
            }
        return {
            "status": "success",
            "message": f"Exported to IGES format: {input_data.file_path}",
            "export": {
                "file_path": input_data.file_path,
                "format": "IGES",
                "size_estimate": "Unknown",
            },
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    @writes_file(given_path)
    async def export_stl(input_data: ExportFileInput) -> dict[str, Any]:
        """Write a STL copy of the active document; it stays open on its own file.

        Use it for 3D printing. An assembly is exported whole, with lightweight
        components resolved first. SolidWorks picks the format from the file's
        extension, so end `file_path` in .stl. Needs: an open, active part or assembly.
        Changes: writes the file, creating its folder and replacing a file already
        there; the open document is unchanged. Returns: `export` with `file_path` and
        `format`, plus `warning` when SolidWorks wrote the file without its STL options
        (bodies not merged into one file).
        Every reply also says `written_this_run` (the file was written during this
        call, not left from before) and `size_bytes`.

        Args:
            input_data: The export. `file_path` (ending in .stl) is required;
                `format_type` is not needed: the file extension decides the
                format.

        Returns:
            dict[str, Any]: The file written.
        """
        input_data = _file_input(input_data, "stl")
        if hasattr(adapter, "export_stl"):
            result = await adapter.export_stl(input_data.model_dump())
        else:
            result = await adapter.export_file(input_data.file_path, "stl")

        require_success(result, context="Failed to export STL")
        if hasattr(adapter, "export_stl"):
            return {
                "status": "success",
                "message": f"Exported to STL format: {input_data.file_path}",
                "data": result.data,
                "execution_time": result.execution_time,
            }
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"Exported to STL format: {input_data.file_path}",
            "export": {
                "file_path": input_data.file_path,
                "format": "STL",
                "use_case": "3D printing and rapid prototyping",
                "size_estimate": "Unknown",
            },
            "execution_time": result.execution_time,
        }
        # The adapter's data is a dict only when its fallback wrote the file
        # without the STL options.
        if isinstance(result.data, dict) and result.data.get("warning"):
            reply["warning"] = result.data["warning"]
        return reply

    @mcp.tool()
    @writes_file(given_path)
    async def export_glb(input_data: ExportGlbInput) -> dict[str, Any]:
        """Write a GLB (binary glTF 2.0) copy of a part or assembly, for a 3D viewer.

        Use it to show a model in a browser or a glTF viewer; an assembly is exported
        whole. For another CAD system use `export_step`; for 3D printing `export_stl`.
        Needs: an open part or assembly, the active one unless `model_path` names
        another open one (`list_open_documents` lists them); that one is made active
        for the export, then the one active before is made active again. Changes:
        writes the file, creating its folder and replacing a file already there; the
        documents are unchanged. The file is read back: one without a triangle is
        removed and the call fails. Returns: `export` with `file_path`, `format`,
        `size_bytes`, `glb_version` (2), `meshes`, `triangles`, `model` (the document
        exported) and `reactivated` (the document made active again, or null).
        Every reply also says `written_this_run` (the file was written during this
        call, not left from before) and `size_bytes`.

        Args:
            input_data: The export. `file_path` (absolute, ending in .glb) is
                required; `model_path` (an open document's path or title) is
                optional.

        Returns:
            dict[str, Any]: The file written and its size.
        """
        input_data = normalize_input(input_data, ExportGlbInput)
        target = Path(input_data.file_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        done = await _export_document(
            adapter,
            input_data.model_path,
            "export_glb",
            lambda: adapter.export_file(str(target), "glb"),
        )
        document, reactivated, warning = done.document, done.reactivated, done.warning
        result = require_success(done.result, context="Failed to export GLB")
        glb = _glb_summary(target)
        model = document.get("title") if document else None
        if glb.triangles == 0:
            target.unlink(missing_ok=True)
            unrendered = (
                isinstance(result.data, dict)
                and result.data.get("view_rendered") == "no"
            )
            raise ToolOperationError(
                f"SolidWorks wrote a GLB without geometry of {model or 'the document'} "
                f"({glb.meshes} mesh(es), no triangle), so the file was removed"
                + ("; its view could not be drawn first" if unrendered else "")
            )
        warnings = [warning] if warning else []
        if glb.empty_meshes:
            warnings.append(
                f"{glb.empty_meshes} of {glb.meshes} meshes have no triangle: "
                "those parts or components show no body"
            )
        reply: dict[str, Any] = {
            "status": "success",
            "message": (
                f"Exported GLB ({glb.size} bytes, {glb.meshes} mesh(es), "
                f"{glb.triangles} triangles): {target}"
            ),
            "export": {
                "file_path": str(target),
                "format": "GLB",
                "size_bytes": glb.size,
                "glb_version": glb.version,
                "meshes": glb.meshes,
                "triangles": glb.triangles,
                "model": model,
                "reactivated": reactivated,
            },
            "execution_time": result.execution_time,
        }
        if warnings:
            reply["warning"] = " ".join(warnings)
        return reply

    @mcp.tool()
    @writes_file(given_path)
    async def export_web_model(input_data: ExportWebModelInput) -> dict[str, Any]:
        """Write a GLB of a part or assembly for the web: a node per solid body, and every plate exactly.

        Use it when a page must pick one body (a weldment's plate) or nest or
        price a model's plates; for a plain 3D copy use `export_glb`. Each body
        node's `extras.opus` names its `component`, `file`, `body`, cut-list
        `item`, `kind` (`plate`, `member`, `solid`) and `key`. The scene's
        `extras.opus` lists each distinct plate once (`outer`, `holes` in mm as
        `[x, y, bulge]`, true arcs; `thickness`, `material`, `marks`, `mirror`,
        `nodes`), a bent sheet-metal part as its blank with `bends` (`length`,
        `angle`, `radius`), read from a hidden copy, the model never flattened;
        and each member (`profile`, `code`, `length`, `angles`). Parts "by others",
        envelopes and BOM-excluded parts are drawn, not counted. Needs: an open
        part or assembly, the active one unless `model_path` names another.
        Changes: writes the file. Returns: `export` with `file_path`,
        `size_bytes`, `nodes`, `meshes`, `triangles`, `plates`,
        `plate_pieces`, `members`, `member_pieces`, `skipped` (the first 20,
        with why), `skipped_count`, `seconds`, `model`, `reactivated`;
        and `written_this_run` (the file written by this call, not before).

        Args:
            input_data: The export. `file_path` (absolute, ending in .glb) is
                required; `model_path` (an open document's path or title) is
                optional.

        Returns:
            dict[str, Any]: The file written and what it holds.
        """
        input_data = normalize_input(input_data, ExportWebModelInput)
        target = Path(input_data.file_path)
        done = await _export_document(
            adapter,
            input_data.model_path,
            "export_web_model",
            lambda: adapter.export_web_model({"file_path": str(target)}),
        )
        result = require_success(done.result, context="Failed to export the web model")
        glb = _glb_summary(target)
        if glb.triangles == 0:
            target.unlink(missing_ok=True)
            raise ToolOperationError(
                f"The web model of {(done.document or {}).get('title') or 'the document'} "
                "is a GLB without geometry (no triangle), so the file was removed"
            )
        data = dict(result.data or {})
        skipped = list(data.pop("skipped", []) or [])
        export = {
            **data,
            "file_path": str(target),
            "size_bytes": glb.size,
            "skipped": skipped[:_SKIPPED_SHOWN],
            "skipped_count": len(skipped),
            "model": done.document.get("title") if done.document else None,
            "reactivated": done.reactivated,
        }
        reply: dict[str, Any] = {
            "status": "success",
            "message": (
                f"Exported the web model ({glb.size} bytes, {data.get('nodes')} nodes, "
                f"{glb.triangles} triangles; {data.get('plates')} plates in "
                f"{data.get('plate_pieces')} pieces, {data.get('members')} members in "
                f"{data.get('member_pieces')} pieces): {target}"
            ),
            "export": export,
            "execution_time": result.execution_time,
        }
        if done.warning:
            reply["warning"] = done.warning
        return reply

    @mcp.tool()
    @writes_file(given_path)
    async def export_pdf(input_data: ExportFileInput) -> dict[str, Any]:
        """Write a PDF copy of the active document; it stays open on its own file.

        Use it to share a drawing; `generate_drawing_package` (drawing toolset) already
        saves a PDF with the drawing it creates. SolidWorks picks the format from the file's extension,
        so end `file_path` in .pdf. Needs: an open, active drawing (a part or assembly
        gives a PDF of the view). Changes: writes the file, creating its folder and
        replacing a file already there; the open document is unchanged. Returns:
        `export` with `file_path` and `format`.
        Every reply also says `written_this_run` (the file was written during this
        call, not left from before) and `size_bytes`.

        Args:
            input_data: The export. `file_path` (ending in .pdf) is required;
                `format_type` is not needed: the file extension decides the
                format.

        Returns:
            dict[str, Any]: The file written.
        """
        input_data = _file_input(input_data, "pdf")
        if hasattr(adapter, "export_pdf"):
            result = await adapter.export_pdf(input_data.model_dump())
        else:
            result = await adapter.export_file(input_data.file_path, "pdf")

        require_success(result, context="Failed to export PDF")
        if hasattr(adapter, "export_pdf"):
            return {
                "status": "success",
                "message": f"Exported to PDF format: {input_data.file_path}",
                "data": result.data,
                "execution_time": result.execution_time,
            }
        return {
            "status": "success",
            "message": f"Exported to PDF format: {input_data.file_path}",
            "export": {
                "file_path": input_data.file_path,
                "format": "PDF",
                "use_case": "Documentation and sharing",
                "size_estimate": "Unknown",
            },
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    @writes_file(given_path)
    async def export_dwg(input_data: ExportFileInput) -> dict[str, Any]:
        """Write a DWG copy of the active document; it stays open on its own file.

        Use it to hand a drawing to AutoCAD users. SolidWorks picks the format from the
        file's extension, so end `file_path` in .dwg. Needs: an open, active drawing.
        Changes: writes the file, creating its folder and replacing a file already
        there; the open document is unchanged. Returns: `export` with `file_path` and
        `format`.
        Every reply also says `written_this_run` (the file was written during this
        call, not left from before) and `size_bytes`.

        Args:
            input_data: The export. `file_path` (ending in .dwg) is required;
                `format_type` is not needed: the file extension decides the
                format.

        Returns:
            dict[str, Any]: The file written.
        """
        input_data = _file_input(input_data, "dwg")
        if hasattr(adapter, "export_dwg"):
            result = await adapter.export_dwg(input_data.model_dump())
        else:
            result = await adapter.export_file(input_data.file_path, "dwg")

        require_success(result, context="Failed to export DWG")
        if hasattr(adapter, "export_dwg"):
            return {
                "status": "success",
                "message": f"Exported to DWG format: {input_data.file_path}",
                "data": result.data,
                "execution_time": result.execution_time,
            }
        return {
            "status": "success",
            "message": f"Exported to DWG format: {input_data.file_path}",
            "export": {
                "file_path": input_data.file_path,
                "format": "DWG",
                "use_case": "AutoCAD compatibility",
                "size_estimate": "Unknown",
            },
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    @writes_file(given_path)
    async def export_image(input_data: ExportImageInput) -> dict[str, Any]:
        """Save a picture of the active model in a standard view, as PNG or JPG, at a chosen size.

        Use it to show a result, or to check a model's shape after a change. The view is
        set first (front, back, left, right, top, bottom, isometric, dimetric,
        trimetric, or current to keep the user's view). Needs: an open, active document.
        Changes: writes the image file, and turns the model to the view asked for.
        Returns: `data` with `file_path`, `format`, `dimensions` (the size written),
        `requested_dimensions` and `view`.
        Every reply also says `written_this_run` (the file was written during this
        call, not left from before) and `size_bytes`.

        Args:
            input_data: The image. `file_path` (or `output_path`) is needed; the
                format follows its extension. `width`/`height` (or `resolution` as
                "1920x1080") and `view_orientation` (isometric) have defaults.
                `keep_zoom` with `current` keeps a close-up.

        Returns:
            dict[str, Any]: The image written.
        """
        input_data = normalize_input(input_data, ExportImageInput)
        if hasattr(adapter, "export_image"):
            result = await adapter.export_image(input_data.model_dump())
            require_success(result, "Failed to export image")
            return {
                "status": "success",
                "message": f"Exported image: {input_data.file_path}",
                "data": result.data,
                "execution_time": result.execution_time,
            }

        if hasattr(adapter, "export_file") and input_data.file_path:
            result = await adapter.export_file(  # type: ignore[assignment]
                input_data.file_path, input_data.format_type
            )
            require_success(result, "Failed to export image")
            return {
                "status": "success",
                "message": f"Exported image: {input_data.file_path}",
                "export": {
                    "file_path": input_data.file_path,
                    "format": input_data.format_type.upper(),
                    "dimensions": f"{input_data.width}x{input_data.height}",
                    "view": input_data.view_orientation,
                    "use_case": "Documentation and presentations",
                },
                "execution_time": result.execution_time,
            }

        raise UnsupportedOperationError(
            "Active adapter does not support export_image or "
            "export_file; no image was exported."
        )

    tool_count = 7  # Number of tools registered
    return tool_count
