# Export Tools

Convert SolidWorks models to industry-standard interchange and manufacturing formats: STEP, IGES, STL, GLB, PDF, DWG, and raster images. To export many files, call the export tool once per file.

> **Prerequisite:** An active document or a valid file path to an existing model.

**Total tools in this category: 7**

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
| `orientation` | `str?` | — | `None` | Alternative orientation field |

**Sample call:**

```json
{}
```

---

