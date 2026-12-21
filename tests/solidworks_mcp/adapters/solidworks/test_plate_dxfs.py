"""plate_dxfs: export_plate_dxfs reads each plate as export_flat_pattern does, writes its DXF and plates.csv."""

from __future__ import annotations

import csv
import io
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import ezdxf
import pytest

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.solidworks import flat_pattern as fp
from solidworks_mcp.adapters.solidworks import plate_dxfs as pd
from solidworks_mcp.adapters.solidworks import plate_outline as po
from solidworks_mcp.adapters.solidworks import web_model as wm
from solidworks_mcp.adapters.solidworks import weldment_plates as wp
from solidworks_mcp.exceptions import InputRefused

#: ``swCutListType_e``: a plate's item, a sheet-metal body's, a member's.
_PLATE, _SHEET, _MEMBER = 1, 2, 3


class Adapter(pd.SolidWorksPlateDxfsMixin):
    """The mixin with what it asks of the PyWin32 adapter."""

    def __init__(self, model: Any) -> None:
        self.currentModel = model
        self.swApp = None

    def _attempt(self, operation: Any, default: Any = None) -> Any:
        try:
            return operation()
        except Exception:
            return default

    def _get_attr_or_call(self, obj: Any, name: str) -> Any:
        value = getattr(obj, name)
        return value() if callable(value) else value

    def _handle_com_operation(self, name: str, operation: Any) -> AdapterResult[Any]:
        try:  # as PyWin32Adapter._handle_com_operation reports a failure
            return AdapterResult(status=AdapterResultStatus.SUCCESS, data=operation())
        except Exception as error:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Error in {name}: {error}",
                refused=isinstance(error, InputRefused),
            )


def _body(name: str, volume: float | None = 1e-4, kind: str = "Extrusion") -> Any:
    """A solid body: its name, volume (m³) and the feature that made it."""
    return SimpleNamespace(
        Name=name,
        GetMassProperties=lambda _density: (
            [0.0, 0.0, 0.0] + ([] if volume is None else [volume])
        ),
        GetFeatures=lambda: [SimpleNamespace(GetTypeName2=lambda: kind)],
    )


def _folder(
    name: str,
    bodies: list[Any],
    kind: int = _PLATE,
    values: dict[str, str] | None = None,
) -> Any:
    """A cut-list folder: its bodies, its ``GetCutListType`` and its properties."""
    return SimpleNamespace(
        Name=name,
        GetSpecificFeature2=lambda: SimpleNamespace(
            GetBodies=lambda: bodies, GetCutListType=lambda: kind
        ),
        CustomPropertyManager=SimpleNamespace(values=dict(values or {})),
    )


def _part(path: str, bodies: list[Any], kind: int = 1) -> Any:
    return SimpleNamespace(
        GetType=lambda: kind,
        GetPathName=lambda: path,
        ConfigurationManager=SimpleNamespace(
            ActiveConfiguration=SimpleNamespace(Name="Default")
        ),
        GetBodies2=lambda _kind, _visible_only: list(bodies),
    )


def _blank(
    width: float,
    height: float,
    thickness_mm: float,
    holes: list[tuple[float, float, float]] = (),  # type: ignore[assignment]
    bends: list[po.BendLine] | None = None,
) -> fp.BlankRead:
    """A rectangle with round holes (x, y, radius), read as a face or, with bends, a flat pattern."""
    outer = [
        (0.0, 0.0, 0.0),
        (width, 0.0, 0.0),
        (width, height, 0.0),
        (0.0, height, 0.0),
    ]
    loops = [[(x + r, y, 1.0), (x - r, y, 1.0)] for x, y, r in holes]
    area = width * height - sum(math.pi * r * r for _, _, r in holes)
    if bends is not None:
        form = po.canonical(outer, loops, True, bends)
        return fp.BlankRead(form, thickness_mm / 1000.0, False, "flat_pattern")
    form = po.canonical(outer, loops, True)
    return fp.BlankRead(form, thickness_mm / 1000.0, False, "face", area * 1e-6)


#: The 250 x 250 base plate with four Ø22 holes, and its area.
BASE = _blank(
    250.0, 250.0, 15.0, [(40, 40, 11), (210, 40, 11), (210, 210, 11), (40, 210, 11)]
)
BASE_MM2 = round(62500.0 - 4 * math.pi * 121.0, 2)
#: A 200 x 100 x 10 plate with two Ø14 holes, and one with a Ø20 hole more.
TWIN = _blank(200.0, 100.0, 10.0, [(40, 50, 7), (160, 50, 7)])
TWIN_CUT = _blank(200.0, 100.0, 10.0, [(40, 50, 7), (160, 50, 7), (100, 50, 10)])


class Fake:
    """plate_dxfs with the cut list, properties, blanks and materials replaced."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folders: list[Any] = []
        self.reads: dict[str, fp.BlankRead | fp.Unread] = {}
        self.materials: dict[str, str] = {}
        self.asked: list[tuple[str, list[str]]] = []
        self.updates: list[bool] = []

        def folders(_adapter: Any, _model: Any, update: bool) -> list[Any]:
            self.updates.append(update)
            return self.folders

        def read_blanks_of(
            _adapter: Any, _model: Any, configuration: str, bodies: Any
        ) -> dict[str, Any]:
            self.asked.append((configuration, [name for name, _ in bodies]))
            return {name: self.reads[name] for name, _ in bodies}

        monkeypatch.setattr(pd, "_cut_list_folders", folders)
        monkeypatch.setattr(
            wp, "_property", lambda _a, props, name: props.values.get(name, "")
        )
        monkeypatch.setattr(fp, "read_blanks_of", read_blanks_of)
        monkeypatch.setattr(
            wm,
            "body_material_of",
            lambda _a, body, _c: self.materials.get(body.Name, ""),
        )


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Fake:
    return Fake(monkeypatch)


def _dxf(path: Path) -> Any:
    return ezdxf.read(io.StringIO(path.read_text(encoding="ascii"), newline=None))


def _rows(path: str) -> list[dict[str, str]]:
    with open(path, encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


# ---- a weldment's cut list ------------------------------------------------------


@pytest.mark.asyncio
async def test_each_plate_item_gives_one_dxf_named_by_its_mark_thickness_and_quantity(
    fake: Fake, tmp_path: Path
) -> None:
    plates = [_body(f"BP-{i} Base plate") for i in range(1, 5)]
    lug, angle = _body("Boss-Extrude6"), _body("Odd[1]")
    fake.folders = [
        _folder(
            "TUBE 80x80x5<1>", [_body("Columns[1]", kind="WeldMemberFeat")], _MEMBER
        ),
        _folder(
            "PL15 250x250<1>",
            plates,
            values={"MARK": "BP-1", "Description": "PL15 250x250"},
        ),
        _folder("Cut-List-Item7", [lug]),
        _folder("Cut-List-Item9", [angle]),
        _folder("Cut-List-Item10", []),
    ]
    fake.reads = {
        "BP-1 Base plate": BASE,
        "Boss-Extrude6": _blank(140.0, 40.0, 6.0),
        "Odd[1]": fp.Unread(
            False,
            "not a flat plate: 50.8 mm deep across its largest flat face, 11.7 mm on average",
        ),
    }
    model = _part(str(tmp_path / "frame.SLDPRT"), [*plates, lug, angle])

    result = await Adapter(model).export_plate_dxfs(
        {"output_dir": str(tmp_path / "dxf"), "prefix": "OP-14_"}
    )

    assert result.is_success, result.error
    data = result.data
    assert fake.updates == [False]  # the cut list read as it stands, never updated
    assert fake.asked == [("Default", ["BP-1 Base plate", "Boss-Extrude6", "Odd[1]"])]
    files = data["files"]
    assert [Path(f["file"]).name for f in files] == [
        "OP-14_BP-1_t15_x4.dxf",
        "OP-14_Cut-List-Item7_t6_x1.dxf",
    ]
    base = files[0]
    assert (base["mark"], base["description"], base["quantity"]) == (
        "BP-1",
        "PL15 250x250",
        4,
    )
    assert (base["thickness_mm"], base["area_mm2"], base["face_area_mm2"]) == (
        15.0,
        BASE_MM2,
        round(BASE_MM2, 1),
    )
    assert (base["item"], base["body"]) == ("PL15 250x250<1>", "BP-1 Base plate")
    assert base["bodies"] == [f"BP-{i} Base plate" for i in range(1, 5)]
    assert (base["source"], base["size_mm"], base["holes"]) == (
        "face",
        [250.0, 250.0],
        4,
    )
    assert (base["outline_mm"], base["bends"], base["layers"]) == (1000.0, [], ["0"])
    assert files[1]["description"] == "Cut-List-Item7" and files[1]["mark"] == ""
    assert data["skipped"] == [
        {
            "item": "Cut-List-Item9",
            "reason": "not a flat plate: 50.8 mm deep across its largest flat face, 11.7 mm on average",
        }
    ]
    assert data["removed"] == [] and "grouped_by_shape" not in data
    rows = _rows(data["csv"])
    assert list(rows[0]) == [
        "file",
        "mark",
        "description",
        "thickness_mm",
        "quantity",
        "area_mm2",
        "part",
    ]
    assert (rows[0]["file"], rows[0]["mark"], rows[0]["quantity"], rows[0]["part"]) == (
        "OP-14_BP-1_t15_x4.dxf",
        "BP-1",
        "4",
        "frame.SLDPRT",
    )
    # The file: R12, the four holes cut as circles before the outline, nothing else.
    doc = _dxf(Path(base["file"]))
    kinds = [(e.dxftype(), e.dxf.layer) for e in doc.modelspace()]
    assert doc.dxfversion == "AC1009"
    assert kinds == [("CIRCLE", "0")] * 4 + [("POLYLINE", "0")]


@pytest.mark.asyncio
async def test_a_bent_plate_has_its_bend_lines_unless_they_are_left_out(
    fake: Fake, tmp_path: Path
) -> None:
    bend = po.BendLine((0.0, 58.3562), (100.0, 58.3562), True, 90.0, 2.0)
    bracket, broken = _body("Base-Flange2"), _body("Base-Flange3")
    fake.folders = [
        _folder("Sheet<1>", [bracket], _SHEET, {"Description": "Sheet"}),
        _folder("Sheet<2>", [broken], _SHEET, {"Description": "Sheet"}),
    ]
    fake.reads = {
        "Base-Flange2": _blank(100.0, 78.7124, 2.0, [(50, 30, 5)], [bend]),
        "Base-Flange3": fp.Unread(True, "Flat-Pattern3 made no flat body"),
    }
    model = _part(str(tmp_path / "brackets.SLDPRT"), [bracket, broken])

    shown = await Adapter(model).export_plate_dxfs({"output_dir": str(tmp_path / "a")})
    laser = await Adapter(model).export_plate_dxfs(
        {"output_dir": str(tmp_path / "b"), "bend_lines": False}
    )

    assert shown.is_success and laser.is_success
    entry = shown.data["files"][0]
    assert Path(entry["file"]).name == "Sheet_t2_x1.dxf"
    assert entry["source"] == "flat_pattern" and "face_area_mm2" not in entry
    assert [b["angle"] for b in entry["bends"]] == [90.0]
    assert entry["layers"][0] == "0" and "BEND_NOTES" in entry["layers"]
    assert shown.data["skipped"] == [
        {
            "item": "Sheet<2>",
            "reason": "its blank can't be read: Flat-Pattern3 made no flat body",
        }
    ]
    assert {e.dxf.layer for e in _dxf(Path(entry["file"])).modelspace()} > {"0"}
    cut = laser.data["files"][0]
    # The reply still says how the blank bends: only the file leaves the lines out.
    assert cut["layers"] == ["0"] and cut["bends"] == entry["bends"]
    assert {e.dxf.layer for e in _dxf(Path(cut["file"])).modelspace()} == {"0"}


# ---- bodies the cut list doesn't hold as it would now -----------------------------


@pytest.mark.asyncio
async def test_a_part_without_a_cut_list_groups_its_bodies_by_shape(
    fake: Fake, tmp_path: Path
) -> None:
    first, second, other = (
        _body("Boss-Extrude1"),
        _body("Boss-Extrude2"),
        _body("Boss-Extrude3"),
    )
    member = _body("Rail[1]", kind="WeldMemberFeat")
    fake.reads = {"Boss-Extrude1": TWIN, "Boss-Extrude2": TWIN, "Boss-Extrude3": BASE}
    model = _part(str(tmp_path / "plates.SLDPRT"), [first, member, second, other])

    result = await Adapter(model).export_plate_dxfs({"output_dir": str(tmp_path)})

    assert result.is_success, result.error
    assert [Path(f["file"]).name for f in result.data["files"]] == [
        "Boss-Extrude1_t10_x2.dxf",
        "Boss-Extrude3_t15_x1.dxf",
    ]
    assert result.data["files"][0]["bodies"] == ["Boss-Extrude1", "Boss-Extrude2"]
    assert result.data["grouped_by_shape"] == {
        "why": pd.NO_CUT_LIST,
        "bodies": ["Boss-Extrude1", "Boss-Extrude2", "Boss-Extrude3"],
        "items": [],
    }


@pytest.mark.asyncio
async def test_a_cut_list_left_behind_is_grouped_by_shape_and_never_updated(
    fake: Fake, tmp_path: Path
) -> None:
    """Automatic update off: a hole cut in one twin, plates made since."""
    t1, t2 = _body("T-1 Twin", 1.9692e-4), _body("T-2 middle hole", 1.9378e-4)
    t3 = _body("T-3 Twin", 1.9692e-4)
    base = _body("BP-1 Base plate", 9e-4)
    copy, added, odd = (
        _body("Boss-Extrude5", 9e-4),
        _body("Boss-Extrude3"),
        _body("Boss-Extrude4"),
    )
    fake.folders = [
        _folder("PL15 250x250<1>", [base], values={"MARK": "BP-1"}),
        _folder(
            "Cut-List-Item1",
            [t1, t2, t3],
            values={"MARK": "T-1", "Description": "PL10 200x100"},
        ),
    ]
    fake.reads = {
        "BP-1 Base plate": BASE,
        "T-1 Twin": TWIN,
        "T-2 middle hole": TWIN_CUT,
        "T-3 Twin": TWIN,
        "Boss-Extrude5": BASE,  # a base plate made since: it joins BP-1
        "Boss-Extrude3": _blank(120.0, 100.0, 5.0),
        "Boss-Extrude4": fp.Unread(False, "no flat face"),
    }
    model = _part(str(tmp_path / "twins.SLDPRT"), [base, t1, t2, t3, added, copy, odd])

    result = await Adapter(model).export_plate_dxfs({"output_dir": str(tmp_path)})

    assert result.is_success, result.error
    assert fake.updates == [False]
    files = {Path(f["file"]).name: f for f in result.data["files"]}
    assert list(files) == [
        "BP-1_t15_x2.dxf",
        "T-1_t10_x2.dxf",
        "T-2_middle_hole_t10_x1.dxf",
        "Boss-Extrude3_t5_x1.dxf",
    ]
    assert files["BP-1_t15_x2.dxf"]["bodies"] == ["BP-1 Base plate", "Boss-Extrude5"]
    assert files["T-1_t10_x2.dxf"]["bodies"] == ["T-1 Twin", "T-3 Twin"]
    assert files["T-1_t10_x2.dxf"]["description"] == "PL10 200x100"
    assert files["T-2_middle_hole_t10_x1.dxf"]["holes"] == 3
    assert result.data["skipped"] == [
        {"item": "Boss-Extrude4", "reason": "no flat face"}
    ]
    assert result.data["grouped_by_shape"] == {
        "why": pd.OUT_OF_DATE,
        "bodies": [
            "T-1 Twin",
            "T-2 middle hole",
            "T-3 Twin",
            "Boss-Extrude3",
            "Boss-Extrude5",
            "Boss-Extrude4",
        ],
        "items": ["Cut-List-Item1"],
    }


@pytest.mark.asyncio
async def test_a_split_item_s_unreadable_body_is_skipped_under_the_item(
    fake: Fake, tmp_path: Path
) -> None:
    first, second = _body("Twin1", 2e-4), _body("Twin2", 1e-4)
    fake.folders = [_folder("Cut-List-Item1", [first, second])]
    fake.reads = {"Twin1": fp.Unread(False, "no flat face"), "Twin2": TWIN}
    model = _part(str(tmp_path / "p.SLDPRT"), [first, second])

    result = await Adapter(model).export_plate_dxfs({"output_dir": str(tmp_path)})

    assert result.data["skipped"] == [
        {"item": "Cut-List-Item1", "reason": "no flat face"}
    ]
    assert [Path(f["file"]).name for f in result.data["files"]] == ["Twin2_t10_x1.dxf"]


def test_bodies_whose_volume_can_t_be_read_leave_their_item_whole() -> None:
    adapter = Adapter(None)
    item = pd.Item("I", "", "I", [("a", _body("a", None)), ("b", _body("b", 1e-4))])
    assert pd.agrees(adapter, item)
    item = pd.Item("I", "", "I", [("a", _body("a", 1e-4)), ("b", _body("b", None))])
    assert pd.agrees(adapter, item)
    item = pd.Item(
        "I", "", "I", [("a", _body("a", 1e-4)), ("b", _body("b", 1e-4 * (1 + 1e-9)))]
    )
    assert pd.agrees(adapter, item)


def test_a_plate_s_key_is_the_manifest_s() -> None:
    assert pd.plate_key(BASE, "S235JR") == po.plate_key(BASE.form, 15.0, "S235JR")
    assert pd.plate_key(BASE, "S235JR") != pd.plate_key(BASE, "AISI 304")


# ---- names, files, refusals --------------------------------------------------------


@pytest.mark.asyncio
async def test_items_marked_alike_get_files_of_their_own(
    fake: Fake, tmp_path: Path
) -> None:
    a, b = _body("A"), _body("B")
    fake.folders = [
        _folder("Item1", [a], values={"MARK": "BP-1"}),
        _folder("Item2", [b], values={"MARK": "bp-1"}),
    ]
    fake.reads = {"A": BASE, "B": _blank(300.0, 250.0, 15.0)}
    model = _part(str(tmp_path / "p.SLDPRT"), [a, b])

    result = await Adapter(model).export_plate_dxfs({"output_dir": str(tmp_path)})

    assert [Path(f["file"]).name for f in result.data["files"]] == [
        "BP-1_t15_x1.dxf",
        "bp-1-2_t15_x1.dxf",
    ]


@pytest.mark.asyncio
async def test_a_dxf_that_can_t_be_written_is_skipped_with_why(
    fake: Fake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = _body("A"), _body("B")
    fake.folders = [
        _folder("Item1", [a], values={"MARK": "P-1"}),
        _folder("Item2", [b], values={"MARK": "P-2"}),
    ]
    fake.reads = {"A": BASE, "B": TWIN}
    written = fp.write_file

    def locked(path: str, data: bytes) -> None:
        if "P-1" in path:
            raise PermissionError(13, "in use by another program")
        written(path, data)

    monkeypatch.setattr(fp, "write_file", locked)
    model = _part(str(tmp_path / "p.SLDPRT"), [a, b])

    result = await Adapter(model).export_plate_dxfs({"output_dir": str(tmp_path)})

    assert [Path(f["file"]).name for f in result.data["files"]] == ["P-2_t10_x1.dxf"]
    assert result.data["skipped"] == [
        {
            "item": "Item1",
            "reason": "its DXF couldn't be written: [Errno 13] in use by another program",
        }
    ]


@pytest.mark.asyncio
async def test_a_part_never_saved_is_refused_and_an_assembly_is_the_wrong_document(
    fake: Fake, tmp_path: Path
) -> None:
    unsaved = await Adapter(_part("", [])).export_plate_dxfs(
        {"output_dir": str(tmp_path / "x")}
    )
    assert unsaved.status == AdapterResultStatus.ERROR and unsaved.refused
    assert "never been saved" in str(unsaved.error)
    assert not (tmp_path / "x").exists()
    assembly = await Adapter(_part("a.SLDASM", [], kind=2)).export_plate_dxfs(
        {"output_dir": str(tmp_path)}
    )
    assert "export_plate_dxfs needs an open part" in str(assembly.error)
    nothing = await Adapter(None).export_plate_dxfs({"output_dir": str(tmp_path)})
    assert nothing.error == "No active model"


# ---- plates.csv ---------------------------------------------------------------------


def _entry(folder: Path, name: str) -> dict[str, Any]:
    path = folder / name
    path.write_text("0\nEOF\n", encoding="ascii")
    return {
        "file": str(path),
        "mark": "",
        "description": "",
        "thickness_mm": 6.35,
        "quantity": 1,
        "area_mm2": 1.0,
        "bodies": ["not a column"],
    }


def test_a_re_export_removes_the_dxfs_its_last_export_left(tmp_path: Path) -> None:
    """TR-01: PL-1_t6.35_x2.dxf stayed beside PL-1_t6.35_x4.dxf; the shop would cut six."""
    first = [
        _entry(tmp_path, "PL-1_t6.35_x2.dxf"),
        _entry(tmp_path, "L2x2_t11.7_x1.dxf"),
    ]
    assert pd.write_listing(str(tmp_path), "", "truss.SLDPRT", first)["removed"] == []
    (tmp_path / "notes.txt").write_text("mine", encoding="utf-8")
    second = [_entry(tmp_path, "PL-1_t6.35_x4.dxf")]
    data = pd.write_listing(str(tmp_path), "", "TRUSS.sldprt", second)
    assert sorted(Path(p).name for p in data["removed"]) == [
        "L2x2_t11.7_x1.dxf",
        "PL-1_t6.35_x2.dxf",
    ]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "PL-1_t6.35_x4.dxf",
        "notes.txt",
        "plates.csv",
    ]
    assert "listing_was" not in data and "kept_stale" not in data
    # Only the list's columns: the entries' other keys stay out of it.
    assert list(_rows(data["csv"])[0]) == pd._LISTING_FIELDS


def test_another_parts_list_is_replaced_and_its_dxfs_left(tmp_path: Path) -> None:
    pd.write_listing(
        str(tmp_path), "J1_", "frame.SLDPRT", [_entry(tmp_path, "J1_BP-1_t15_x2.dxf")]
    )
    data = pd.write_listing(
        str(tmp_path), "J1_", "truss.SLDPRT", [_entry(tmp_path, "J1_PL-1_t6.35_x4.dxf")]
    )
    assert data["listing_was"] == "frame.SLDPRT"
    assert data["removed"] == []
    assert (tmp_path / "J1_BP-1_t15_x2.dxf").exists()


def test_only_plain_dxf_names_a_part_listed_are_removed(tmp_path: Path) -> None:
    outside = tmp_path / "outside.dxf"
    outside.write_text("x", encoding="ascii")
    folder = tmp_path / "dxf"
    folder.mkdir()
    (folder / "old.dxf").write_text("x", encoding="ascii")
    (folder / "notes.txt").write_text("x", encoding="ascii")
    listing = folder / "plates.csv"
    for text in (
        "file,mark\nold.dxf,PL-1\n",  # from before the part column: no owner
        "file,part\nold.dxf,a.SLDPRT\nnew.dxf,b.SLDPRT\n",  # two parts
        "file,part\n../outside.dxf,truss.SLDPRT\nnotes.txt,truss.SLDPRT\n",
        "file,part\ngone.dxf,truss.SLDPRT\n",  # listed, no longer there
    ):
        listing.write_text(text, encoding="utf-8")
        data = pd.write_listing(str(folder), "", "truss.SLDPRT", [])
        assert data == {"csv": str(listing), "removed": []}
    listing.write_bytes(b"\xff\xfe\x00 not text")
    assert pd.write_listing(str(folder), "", "truss.SLDPRT", [])["removed"] == []
    assert outside.exists()
    assert sorted(p.name for p in folder.iterdir()) == [
        "notes.txt",
        "old.dxf",
        "plates.csv",
    ]


def test_a_dxf_open_elsewhere_is_kept_and_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pd.write_listing(
        str(tmp_path), "", "truss.SLDPRT", [_entry(tmp_path, "PL-1_t6.35_x2.dxf")]
    )

    def refuse(path: str) -> None:
        raise PermissionError(path)

    monkeypatch.setattr(pd.os, "remove", refuse)
    data = pd.write_listing(str(tmp_path), "", "truss.SLDPRT", [])
    assert data["removed"] == []
    assert [Path(p).name for p in data["kept_stale"]] == ["PL-1_t6.35_x2.dxf"]


def test_slugs_keep_file_names_safe() -> None:
    assert pd._slug("BP-1 Base/plate_t15_x4") == "BP-1_Base_plate_t15_x4"
