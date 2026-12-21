# Export Tools

Convert SolidWorks models to industry-standard interchange and manufacturing formats: STEP, IGES, STL, GLB, PDF, DWG, and raster images. To export many files, call the export tool once per file.

> **Prerequisite:** An active document or a valid file path to an existing model.

> **Was the file written?** Every reply also carries `written_this_run`, true only
> when the file was written during this call, and `size_bytes`. A file left at the
> path by an earlier run gives `false` and a `warning` naming it, even though
> SolidWorks reported success.

**Total tools in this category: 8**

---

### `export_step`

Write a STEP copy of the active document; it stays open on its own file.

**Prerequisite:** Active or specified model document

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file_path` | `str` | ✅ |  | Full path for the exported file |
| `format_type` | `str?` | — | `null` | Not needed: the file extension sets the format; defaults to the tool's own format |

**Sample call:**

```json
{
  "file_path": "C:\\Temp\\mcp_demo\\part.sldprt",
  "format_type": "step"
}
```

---

### `export_iges`

Write a IGES copy of the active document; it stays open on its own file.

**Prerequisite:** Active or specified model document

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file_path` | `str` | ✅ |  | Full path for the exported file |
| `format_type` | `str?` | — | `null` | Not needed: the file extension sets the format; defaults to the tool's own format |

**Sample call:**

```json
{
  "file_path": "C:\\Temp\\mcp_demo\\part.sldprt",
  "format_type": "step"
}
```

---

### `export_stl`

Write a STL copy of the active document; it stays open on its own file.

**Prerequisite:** Active or specified model document

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file_path` | `str` | ✅ |  | Full path for the exported file |
| `format_type` | `str?` | — | `null` | Not needed: the file extension sets the format; defaults to the tool's own format |

**Sample call:**

```json
{
  "file_path": "C:\\Temp\\mcp_demo\\part.sldprt",
  "format_type": "step"
}
```

---

### `export_glb`

Write a GLB (binary glTF 2.0) copy of a part or assembly, for a 3D viewer such as a browser's.

**Prerequisite:** An open part or assembly: the active one, or the open one `model_path` names. That one is made active for the export, then the document active before is made active again.

SolidWorks picks glTF from the `.glb` extension; its API has no constant for it (checked in the SolidWorks 2025 type library and API help). The view is rendered first: an assembly's glTF comes from its graphics, which a forced rebuild empties in a hidden SolidWorks (pitfall #51). The file is read back: the reply gives `size_bytes`, `glb_version` from its header (a file that isn't GLB 2.0 is an error), `meshes` and `triangles`. A GLB without a triangle is removed and the call fails (`export_without_geometry`); meshes without one beside others are named in a warning. Another extension, or a relative path, is refused as invalid input.

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file_path` | `str` | ✅ |  | Absolute path of the .glb file to write; its folder is created, and a file already there is replaced |
| `model_path` | `str?` | — | `null` | Full path or window title of an open part or assembly to export; the active document when left out |

**Sample call:**

```json
{
  "file_path": "C:\\Temp\\mcp_demo\\bracket.glb",
  "model_path": "C:\\Temp\\mcp_demo\\bracket.SLDPRT"
}
```

---

### `export_web_model`

Write a GLB of a part or assembly for the web: a node per solid body, and every plate exactly.

**Prerequisite:** An open part or assembly: the active one, or the open one `model_path` names (made active for the export, then the one active before again, as `export_glb` does).

Unlike `export_glb` (SolidWorks' own glTF, a mesh per part), the server writes the file itself, so a page can pick or light up one body, one plate of a weldment. Each body node's `extras.opus` names its `component`, `file`, `configuration`, `body`, `item` (cut-list item), `kind` (`plate`, `member` or `solid`) and `key`. The scene's `extras.opus` (version 1; the model in metres, outlines in mm) lists:

- `plates`: each distinct plate once. Its outline is read edge by edge from its largest flat face: lines by their ends, circles as true arcs (`[x, y, bulge]`, a DXF bulge: `tan(sweep / 4)`, positive counter-clockwise; a full circle is two half arcs), any other curve tessellated to 0.01 mm (`approx`). `outer` runs counter-clockwise and `holes` clockwise, in a canonical pose: the smallest box with one of the plate's straight edges square to it, the long side along x, the corner at the origin. Congruent plates of one `thickness` and `material` share a `key`; a straight prism (every side square to its faces: no bevel, countersink, step or engraving) shares it with its mirror image (`mirror`), the same piece turned over, however either lies. Also `mark` and `marks` (natural order), `descriptions`, `size`, `area` (mm²) and the `nodes` of its pieces. A flat plate's outline area times its thickness must equal its volume (to 1e-4, or 1e-3 when `approx`), else the body is skipped as not flat.
- A bent sheet-metal body (`IBody2::IsSheetMetal`, with a bend) is a plate too: its blank, the outline and holes of its own flat pattern (the laser cuts it flat, the press brake bends it), its `thickness` the sheet's, and `bends`: one `{"length", "angle", "radius"}` per bend, the bend line's length in the flat (mm, to 0.01; a cut-out or relief across a bend leaves one bend, its line's full extent), the bend angle in degrees as SolidWorks gives it and the inner radius in mm; the longest first. Its key includes its bend lines (where each runs, which way and how far it bends), so a bent part and a flat plate of one outline, or two parts bent differently, never share one; the same part gets one key whichever side SolidWorks flattened it from. `mirror` is false: turned over it would be bent the wrong way. A flat plate has no `bends`. A blank that can't be read is skipped, with why.
- `members`: each structural member item: `profile` (its description), `code` (its `Opus code` property, which the Opus platform's profile library writes on every profile; `""` for another profile), `length`, `angles`, `material`, `nodes`. Its `key` is made from the profile, length, angles and material, not the code.
- `skipped`: bodies neither plate nor member, and why.

Hidden and suppressed components are left out; components excluded from the bill of materials, envelopes and parts made by others ("by others" in the name) are drawn but counted in no plate or member. Nothing is changed: cut lists are read as they stand. The file is read back; a model without a body or a triangle is removed and the call fails (`export_without_geometry`, as `export_glb`).

**SolidWorks automation note:** A sheet-metal part is never flattened: unsuppressing its Flat-Pattern feature would leave it modified (`GetSaveFlag`, its update stamp moved) and show it flat in any window that has it, and `IPartDoc::ExportToDWG2` modifies it too and refuses a part that isn't the active document. So each part with a bent body is copied as it stands in memory, unsaved changes too (`IModelDoc2::SaveAs3` with `swSaveAsOptions_Copy`: the part keeps its path, title and state), the copy opened unseen and read-only in the configuration shown (`ISldWorks::DocumentVisible(False)` around `OpenDoc6`), each body's own flat pattern (found through `IBody2::GetFeatures`) unsuppressed alone and the flat body read like a plate, and the copy closed and deleted on every path. Each bend is a `OneBend` feature (its faces say which body it bends): `IOneBendFeatureData` gives `BendAngle`, `BendRadius` and, flattened, `FlatPatternSketchSegments2`, its line in the bend-lines sketch, whose `ISketchLine::GetBendLineDirection` says which way it bends. Checked live on SolidWorks 2025 SP4 in a hidden instance: an L bracket, a U channel with a window across a bend, a part of two bodies and an assembly holding them with a flat plate and a member (of a profile built from the platform's library spec: its `code` read back), every blank's area, outline and holes as the part's cut list has them, every document as it was after each export; a part's blanks took 0.37-0.57 s, a body 0.08-0.19 s of it (`docs/proofs/export-web-model-sheet-metal.json`).

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file_path` | `str` | ✅ |  | Absolute path of the .glb file to write; its folder is created, and a file already there is replaced |
| `model_path` | `str?` | — | `null` | Full path or window title of an open part or assembly to export; the active document when left out |

**Sample call:**

```json
{
  "file_path": "C:\\Temp\\mcp_demo\\frame.glb",
  "model_path": "C:\\Temp\\mcp_demo\\frame.SLDASM"
}
```

---

### `export_pdf`

Write a PDF copy of the active document; it stays open on its own file.

**Prerequisite:** Active or specified drawing document

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file_path` | `str` | ✅ |  | Full path for the exported file |
| `format_type` | `str?` | — | `null` | Not needed: the file extension sets the format; defaults to the tool's own format |

**Sample call:**

```json
{
  "file_path": "C:\\Temp\\mcp_demo\\part.sldprt",
  "format_type": "step"
}
```

---

### `export_dwg`

Write a DWG copy of the active document; it stays open on its own file.

**Prerequisite:** Active or specified drawing document

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file_path` | `str` | ✅ |  | Full path for the exported file |
| `format_type` | `str?` | — | `null` | Not needed: the file extension sets the format; defaults to the tool's own format |

**Sample call:**

```json
{
  "file_path": "C:\\Temp\\mcp_demo\\part.sldprt",
  "format_type": "step"
}
```

---

### `export_image`

Save a picture of the active model in a standard view, as PNG or JPG, at a chosen size.

**Prerequisite:** Active document

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file_path` | `str?` | — | `None` | Full path for the exported image |
| `output_path` | `str?` | — | `None` | Alternative output path |
| `model_path` | `str?` | — | `None` | Path to the model file |
| `format_type` | `str` | — | `jpg` | Image format (jpg, png, bmp, tiff) |
| `format` | `str?` | — | `None` | Alternative format field |
| `image_format` | `str?` | — | `None` | Image format alias |
| `width` | `int` | — | `1920` | Image width in pixels |
| `height` | `int` | — | `1080` | Image height in pixels |
| `resolution` | `str?` | — | `None` | Resolution alias |
| `view_orientation` | `str` | — | `isometric` | View orientation (front, top, right, isometric, current) |
| `keep_zoom` | `bool` | — | `false` | Keep the zoom instead of fitting the whole model |
| `orientation` | `str?` | — | `None` | Alternative orientation field |

**Sample call:**

```json
{}
```

---

