"""A fake part for ray casting: bodies of boxes less round holes, in millimetres.

``Scene.Extension.RayIntersections`` answers as SolidWorks 2025 does with
``swRayPtsOptsENTRY_EXIT | swRayPtsOptsUNBLOCK`` (measured live,
:mod:`solidworks_mcp.adapters.solidworks.hole_check`): every crossing of a
body's steel forward of each ray's point, 9 numbers a hit (the body's index,
the ray's index, 1 | 16 entering or 1 | 32 leaving, the point, a zero normal),
kept for ``GetRayIntersectionsPoints``. A ray's steel is the union of the
body's boxes it runs through, less the holes it runs inside along their axis.
A ray starting in steel leaves it with no entry, as SolidWorks reports it.
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

M = 0.001

Span = tuple[float, float]


def _union(spans: list[Span]) -> list[Span]:
    merged: list[Span] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + 1e-12:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _less(spans: list[Span], cut: Span) -> list[Span]:
    out: list[Span] = []
    for start, end in spans:
        if cut[1] <= start or cut[0] >= end:
            out.append((start, end))
            continue
        if start < cut[0]:
            out.append((start, cut[0]))
        if cut[1] < end:
            out.append((cut[1], end))
    return out


class Body:
    """A solid of boxes ``((lo), (hi))`` less round holes, all in mm.

    A hole is ``(axis, centre, radius, (from, to))``: its axis a model axis
    (0 x, 1 y, 2 z), its centre the two other coordinates in order, its span
    along the axis.
    """

    def __init__(
        self,
        name: str,
        boxes: list[tuple[tuple[float, ...], tuple[float, ...]]],
        holes: list[tuple[int, tuple[float, float], float, tuple[float, float]]] = (),  # type: ignore[assignment]
    ) -> None:
        self.Name = name
        self.boxes = [
            (tuple(c * M for c in lo), tuple(c * M for c in hi)) for lo, hi in boxes
        ]
        self.holes = [
            (axis, (centre[0] * M, centre[1] * M), r * M, (a * M, b * M))
            for axis, centre, r, (a, b) in holes
        ]

    def GetFaces(self) -> list[Any]:
        """Its faces, when a test gives it some (``faces``): none by default."""
        return list(getattr(self, "faces", []))

    def GetBodyBox(self) -> tuple[float, ...]:
        lo = [min(b[0][k] for b in self.boxes) for k in range(3)]
        hi = [max(b[1][k] for b in self.boxes) for k in range(3)]
        return (*lo, *hi)

    def steel(self, base: list[float], direction: list[float]) -> list[Span]:
        """The steel along a ray: (from, to) as distances from its point (m)."""
        spans: list[Span] = []
        for lo, hi in self.boxes:
            t0, t1 = -math.inf, math.inf
            for k in range(3):
                d = direction[k]
                if abs(d) < 1e-12:
                    if not lo[k] < base[k] < hi[k]:
                        break
                    continue
                a, b = (lo[k] - base[k]) / d, (hi[k] - base[k]) / d
                t0, t1 = max(t0, min(a, b)), min(t1, max(a, b))
            else:
                if t1 > t0:
                    spans.append((t0, t1))
        merged = _union(spans)
        for axis, centre, radius, (a, b) in self.holes:
            if abs(abs(direction[axis]) - 1.0) > 1e-9:
                continue
            others = [base[k] for k in range(3) if k != axis]
            if math.dist(others, centre) >= radius:
                continue
            ends = sorted(
                ((a - base[axis]) / direction[axis], (b - base[axis]) / direction[axis])
            )
            merged = _less(merged, (ends[0], ends[1]))
        return [(s, e) for s, e in merged if e > 0]


class Scene:
    """A part's bodies and SolidWorks' ray calls on them."""

    def __init__(self, bodies: list[Body]) -> None:
        self.bodies = list(bodies)
        self.answer: tuple[float, ...] = ()
        self.calls: list[tuple[list[str], int]] = []
        self.Extension = SimpleNamespace(RayIntersections=self._rays)
        self.short = False

    def _rays(
        self,
        bodies: Any,
        points: Any,
        vectors: Any,
        options: int,
        _hit_radius: float,
        _offset: float,
        _high_precision: bool,
    ) -> int:
        bodies = list(getattr(bodies, "value", bodies))
        points = [float(v) for v in getattr(points, "value", points)]
        vectors = [float(v) for v in getattr(vectors, "value", vectors)]
        assert options == 4 | 8
        self.calls.append(([b.Name for b in bodies], len(points) // 3))
        out: list[float] = []
        for i in range(len(points) // 3):
            base, direction = points[3 * i : 3 * i + 3], vectors[3 * i : 3 * i + 3]
            for index, body in enumerate(bodies):
                for start, end in body.steel(base, direction):
                    if start > 0:
                        at = [base[k] + start * direction[k] for k in range(3)]
                        out += [index, i, 1 | 16, *at, 0.0, 0.0, 0.0]
                    if end < math.inf:
                        at = [base[k] + end * direction[k] for k in range(3)]
                        out += [index, i, 1 | 32, *at, 0.0, 0.0, 0.0]
        self.answer = tuple(out[: len(out) - 9] if self.short and out else out)
        return len(out) // 9

    def GetRayIntersectionsPoints(self) -> tuple[float, ...]:
        return self.answer

    def GetBodies2(self, _kind: int, _visible: bool) -> list[Any]:
        return list(self.bodies)


def angle_tie(name: str = "Tie", x: tuple[float, float] = (0.0, 800.0)) -> Body:
    """An L50x50x5 tie as in Opus Test2, its heel at y 280, z -4 (mm).

    The horizontal leg runs from the heel to z -54 at y 280-285; the vertical
    leg up to y 330 at z -9 to -4; the root radius (R 5.5) is drawn as steps,
    0.1 mm wide, under the true arc (its tangent at z -14.5 on the leg's top).
    """
    lo, hi = x
    boxes: list[tuple[tuple[float, ...], tuple[float, ...]]] = [
        ((lo, 280.0, -54.0), (hi, 285.0, -4.0)),
        ((lo, 280.0, -9.0), (hi, 330.0, -4.0)),
    ]
    # The arc's centre is at z -14.5, y 290.5: above the leg at z it stands
    # 5.5 - sqrt(5.5² - (z + 14.5)²); each step takes it at its lower edge.
    z = -14.5
    while z < -9.0 - 1e-9:
        inner = min(z + 0.1, -9.0)
        height = 5.5 - math.sqrt(5.5**2 - (z + 14.5) ** 2)
        if height > 0:
            boxes.append(((lo, 285.0, z), (hi, 285.0 + height, inner)))
        z = inner
    return Body(name, boxes)
