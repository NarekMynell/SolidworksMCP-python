# Engineering Data Tools

Read and edit the data drawings, BOMs and analyses are built from: every model dimension by name, measurements between faces, edges and vertices, materials, custom properties, and sheet-metal flat patterns.

> **Prerequisite:** An active Part (or Assembly, for dimensions and measuring) document.

**Total tools in this category: 8**

---

### `list_model_dimensions`

List every dimension in the active part or assembly with its full name and value.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `feature_name` | `str?` | — | `null` | Only list this feature's dimensions, e.g. 'Boss-Extrude1'. Omit to list every dimension in the model. |

**Sample call:**

```json
{}
```

---

### `measure_entities`

Measure faces, edges or vertices of the active model with SolidWorks' Measure tool.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `entities` | `List[str]` | ✅ | `` | One or two entities to measure. Each is 'face:x,y,z' (a point inside the face), 'edge:x,y,z', 'vertex:x,y,z', a bare 'x,y,z' (nearest edge) or a topology name like 'Edge<1>'. Coordinates are in metres. One face gives area/perimeter; one edge gives length/radius; two entities give distance and angle. |

**Sample call:**

```json
{"entities": ["face:0,10,0", "face:0,0,0"]}
```

---

### `get_material`

Report the active part's material with its strength and stiffness, or any library material's.

Each property comes from the material's entry in its SolidWorks library, in SI units: `elastic_modulus`, `poissons_ratio`, `shear_modulus`, `tensile_strength`, `yield_strength`, `compressive_strength`, `density`, `thermal_expansion`, `thermal_conductivity` and `specific_heat`, each with `value`, `unit` and `label`. Strengths and moduli are in Pa: divide by 1e6 for MPa. A property the library doesn't hold for that material (ABS has no yield strength) is left out. Give `material` to read a library material without assigning it, for example to compare two before `set_material`; that needs no open document.

**Prerequisite:** An active part, unless `material` is given

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `configuration` | `str?` | — | `None` | Configuration; the active one when omitted |
| `material` | `str?` | — | `None` | A library material to read without assigning it, e.g. '6061-T6 (SS)'; omit for the active part's material |
| `database` | `str?` | — | `None` | The library to look in first for `material`; all of them when omitted |

**Sample call:**

```json
{
  "material": "6061-T6 (SS)"
}
```

**Returns (abridged):**

```json
{
  "message": "Material: 6061-T6 (SS), E = 69 GPa",
  "data": {
    "material": "6061-T6 (SS)",
    "source": "library",
    "properties": {
      "elastic_modulus": {"value": 69000000666.1, "unit": "Pa", "label": "Elastic modulus"},
      "yield_strength": {"value": 275000000.9, "unit": "Pa", "label": "Yield strength"}
    }
  }
}
```

---

### `set_material`

Assign a library material to the active part, e.g. "AISI 1020" or "6061-T6 (SS)".

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `material_name` | `str` | ✅ | `` | Exact library name, e.g. 'AISI 1020', '6061-T6 (SS)', 'ABS'. Use list_available_materials to find it. |
| `database` | `str?` | — | `None` | Library; 'SOLIDWORKS Materials' when omitted |
| `configuration` | `str?` | — | `None` | Configuration; all configurations when omitted |

**Sample call:**

```json
{
  "material_name": "MCP_Demo_Part"
}
```

---

### `list_available_materials`

List the materials in the installed SolidWorks material libraries.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `search` | `str?` | — | `null` | Case-insensitive filter on material name or classification, e.g. 'steel' or '6061' |

**Sample call:**

```json
{}
```

---

### `get_custom_properties`

Read the active document's custom properties, such as PartNo, Description or Revision.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `configuration` | `str?` | — | `null` | Configuration-specific properties; file-level (what title blocks usually read) when omitted |

**Sample call:**

```json
{}
```

---

### `set_custom_property`

Create or overwrite one text custom property on the active document, e.g. PartNo or DrawnBy.

**Prerequisite:** SolidWorks running

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `name` | `str` | ✅ | `` | Property name, e.g. 'PartNo', 'Description', 'DrawnBy' |
| `value` | `str` | ✅ | `` | Text value; may be a $PRP:"SW-Mass" style link |
| `configuration` | `str?` | — | `None` | Configuration; file-level when omitted |

**Sample call:**

```json
{"name": "PartNo", "value": "BR-001"}
```

---

### `export_flat_pattern`

Write a part's flat blank as a DXF, for a laser, plasma or waterjet table and a press brake.
Its reply also carries `written_this_run` and `size_bytes`, as the
[exports](export.md) do.

**Prerequisite:** An open part, or an assembly with `component`

**SolidWorks automation note:** The server reads the blank and writes the file itself; SolidWorks exports nothing. A sheet-metal body's blank is its own flat pattern, read as `export_web_model` reads a bent plate ([export](export.md#export_web_model)): from a copy of the part saved as it stands in memory (`IModelDoc2::SaveAs3` with `swSaveAsOptions_Copy`), opened unseen and read-only, that body's flat pattern unsuppressed alone, the copy closed and deleted on every path. Any other body must be a flat plate (as thick everywhere as its volume over its largest flat face): that face's loops are its outline and holes. Edges are read exactly: lines by their ends, circles as true arcs, other curves to 0.01 mm (`approx`). The blank is laid in its canonical pose (the smallest box round it, the long side along x, the corner at the origin), the pose the web model's manifest gives the same plate, and written as DXF R12 in millimetres: every cut a closed contour on layer `0` and nothing else there (a full circle a `CIRCLE`, any other loop a closed `POLYLINE` whose vertices carry their arcs as bulges), the holes before the outline. With `bend_lines` (the default), each bend line is a `LINE` from one end to the other on `BEND_UP` (the sheet bends toward the viewer) or `BEND_DOWN`, its XDATA under the application `SOLIDWORKS_MCP` holding `UP` or `DOWN`, the bend angle in degrees and the inner radius in mm, with a note beside it on `BEND_NOTES` (`UP 90° R2`); `bend_lines: false` leaves only layer `0`, a laser's file. Nothing is selected, flattened, activated or shown, so every open document keeps its path, title, modified state and active document, and it works in a hidden SolidWorks, a component that isn't the active document too. Until 2026-12-21 the tool ran `IPartDoc::ExportToDWG2`, which left the part modified, refused a component, failed with forward slashes in its paths and, in a SolidWorks whose windows are hidden, threw "The server threw an exception" and broke the calls after it ([COM pitfall #57](../../agents/com-api-pitfalls.md#57-a-sheet-metal-parts-blank-flattening-it-modifies-it-read-a-copy)); it wrote DWG too, which only SolidWorks' export writes. The reply's `data`: `file_path`, `size_bytes`, `body`, `configuration` (and `component`), `source` (`flat_pattern` or `face`, with `face_area_mm2`), `thickness_mm`, `size_mm`, `area_mm2`, `outline_mm` and `holes_mm` (the cut lengths a sheet-metal cut list calls Cutting Length-Outer and -Inner), `holes`, `bends` (`length`, `angle`, `radius`, `direction`), `layers` and `approx`. Checked live on SolidWorks 2025 SP4 in a hidden instance: an L bracket, a U channel with a window across a bend, a part of two bodies and an assembly of them with a flat plate and a sub-assembly, each DXF's outline, holes, area, box and bends as the part's cut list and the web model's manifest give them, every open document as it was (`docs/proofs/export-flat-pattern.json`).

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file_path` | `str` | ✅ | `` | Output path ending in .dxf; a file already there is replaced |
| `component` | `str?` | — | `None` | A component of the active assembly, as `list_components` names it (`bracket-1`, or `frame-1/bracket-1` inside a sub-assembly): its part's blank, in the configuration the assembly uses |
| `body` | `str?` | — | `None` | The body to export, as `list_bodies` names it; needed when the part has more than one |
| `bend_lines` | `bool` | — | `true` | `false` leaves the bend lines and notes out: only the cuts, on layer `0` |

**Sample call:**

```json
{"file_path": "C:\\Temp\\mcp_demo\\bracket.dxf", "bend_lines": false}
```

---
