"""Collision-checked wire routing shared by group and link routing.

This module holds the geometry and collision rules used both by group
routing (``wires.py``, wiring inside one inferred hub-and-satellites group)
and by link routing (``links.py``, wiring a net across the open sheet
between two placement items). A candidate segment is rejected if it:

- touches a foreign pin point (a pin of another net, or an unconnected pin),
- touches or runs collinear with a foreign wire (a wire of another net),
- crosses a symbol body,
- enters a keepout rectangle it is not exempted from, or
- leaves the routable area.

Crossing interiors (one segment's interior crossing another's at a single
point, neither end) are always permitted, because KiCad's netlist export
does not treat a crossing as a connection.
"""

import logging
import math
from dataclasses import dataclass, field
from typing import Collection, Dict, Iterable, List, Optional, Set, Tuple

from .geometry import GRID, Rect, pin_position, snap
from .groups import NetInfo, PinRef
from .layout import Placed

logger = logging.getLogger(__name__)

LABEL_STUB: float = 2 * GRID
BODY_SHRINK: float = 0.1
_EPS: float = 1e-6

Point = Tuple[float, float]

# label rotation for a stub pointing in this direction (schematic coords)
_LABEL_ROTATION: Dict[Tuple[int, int], float] = {
    (1, 0): 0.0,
    (0, -1): 90.0,
    (-1, 0): 180.0,
    (0, 1): 270.0,
}


@dataclass(frozen=True)
class Segment:
    """One axis-aligned wire segment on a net."""

    x1: float
    y1: float
    x2: float
    y2: float
    net: str


@dataclass
class LabelAnchor:
    """Where the one label of a wired net goes (free end of its label stub)."""

    net: str
    x: float
    y: float
    rotation: float


@dataclass
class WiringResult:
    """Wiring of one group, in the coordinates of the layout it was routed on."""

    segments: List[Segment] = field(default_factory=list)
    junctions: List[Tuple[float, float]] = field(default_factory=list)
    wired_pins: Set[PinRef] = field(default_factory=set)
    labels: List[LabelAnchor] = field(default_factory=list)  # one per labelled net


def body_rect(lib_data: dict, rotation: float) -> Rect:
    """Return a symbol's graphics-plus-pin-lines box relative to its origin.

    Unlike ``symbol_rect`` this has no pin label or pin number margins, so pin
    connection points lie on its boundary and a wire leaving a pin outward
    does not intersect it.

    Args:
        lib_data: Symbol data from ``SymbolLibCache``.
        rotation: Component rotation in degrees.
    """
    from circuit_synth.kicad.sch_gen.symbol_geometry import (
        SymbolBoundingBoxCalculator,
    )

    lib_points: List[Tuple[float, float]] = []
    units = [lib_data] + list(lib_data.get("sub_symbols", []) or [])
    for unit in units:
        for shape in unit.get("shapes", []) or unit.get("graphics", []) or []:
            bounds = SymbolBoundingBoxCalculator._get_shape_bounds(shape)
            if bounds:
                x1, y1, x2, y2 = bounds
                lib_points += [(x1, y1), (x2, y2)]
        for pin in unit.get("pins", []) or []:
            x, y = float(pin.get("x", 0.0)), float(pin.get("y", 0.0))
            length = float(pin.get("length", 0.0))
            angle = math.radians(float(pin.get("orientation", 0.0)))
            lib_points += [
                (x, y),
                (x + length * math.cos(angle), y + length * math.sin(angle)),
            ]
    if not lib_points:
        return Rect(0.0, 0.0, 0.0, 0.0)
    pts = [pin_position(0.0, 0.0, rotation, {"x": x, "y": y}) for x, y in lib_points]
    xs = [round(p[0], 4) for p in pts]
    ys = [round(p[1], 4) for p in pts]
    return Rect(min(xs), min(ys), max(xs), max(ys))


def _on_grid(v: float) -> bool:
    return abs(v / GRID - round(v / GRID)) * GRID < 1e-4


def _pt(x: float, y: float) -> Point:
    return (round(x, 4) + 0.0, round(y, 4) + 0.0)  # + 0.0 drops negative zero


def _same(a: Point, b: Point) -> bool:
    return abs(a[0] - b[0]) < _EPS and abs(a[1] - b[1]) < _EPS


def _ends(seg: Segment) -> Tuple[Point, Point]:
    return (seg.x1, seg.y1), (seg.x2, seg.y2)


def _on_segment(p: Point, seg: Segment) -> bool:
    """True if ``p`` lies on ``seg`` (endpoints included)."""
    return (
        min(seg.x1, seg.x2) - _EPS <= p[0] <= max(seg.x1, seg.x2) + _EPS
        and min(seg.y1, seg.y2) - _EPS <= p[1] <= max(seg.y1, seg.y2) + _EPS
    )


def _interior(p: Point, seg: Segment) -> bool:
    a, b = _ends(seg)
    return _on_segment(p, seg) and not _same(p, a) and not _same(p, b)


def _contact(a: Segment, b: Segment) -> Optional[Tuple[str, Optional[Point]]]:
    """Classify how two axis-aligned segments meet.

    Returns ``None`` (disjoint), ``("cross", p)`` (interiors cross; KiCad does
    not connect this), ``("touch", p)`` (single point that is an endpoint of
    at least one) or ``("overlap", None)`` (collinear with positive length).
    """
    a_h = abs(a.y1 - a.y2) < _EPS
    b_h = abs(b.y1 - b.y2) < _EPS
    if a_h == b_h:
        if a_h:
            if abs(a.y1 - b.y1) >= _EPS:
                return None
            lo = max(min(a.x1, a.x2), min(b.x1, b.x2))
            hi = min(max(a.x1, a.x2), max(b.x1, b.x2))
            if hi - lo > _EPS:
                return ("overlap", None)
            return ("touch", _pt(lo, a.y1)) if hi - lo > -_EPS else None
        if abs(a.x1 - b.x1) >= _EPS:
            return None
        lo = max(min(a.y1, a.y2), min(b.y1, b.y2))
        hi = min(max(a.y1, a.y2), max(b.y1, b.y2))
        if hi - lo > _EPS:
            return ("overlap", None)
        return ("touch", _pt(a.x1, lo)) if hi - lo > -_EPS else None
    h, v = (a, b) if a_h else (b, a)
    p = _pt(v.x1, h.y1)
    if not (_on_segment(p, h) and _on_segment(p, v)):
        return None
    if any(_same(p, e) for e in _ends(a) + _ends(b)):
        return ("touch", p)
    return ("cross", p)


class Router:
    """Routing state for one placement (a group's layout, or the open sheet)."""

    def __init__(
        self,
        placed: Dict[str, Placed],
        lib: Dict[str, dict],
        nets: List[NetInfo],
        area: Rect,
        keepouts: Optional[Dict[str, Rect]] = None,
        extra_points: Iterable[Tuple[Point, Optional[str]]] = (),
    ) -> None:
        self.placed = placed
        self.lib = lib
        self.keepouts: Dict[str, Rect] = dict(keepouts or {})
        pin_net = {(p.ref, p.pin): n.name for n in nets for p in n.pins}
        self.pin_point: Dict[PinRef, Point] = {}
        self.pin_net: Dict[PinRef, Optional[str]] = {}
        self.point_nets: Dict[Point, Set[Optional[str]]] = {}
        self.bodies: List[Rect] = []
        for ref, member in placed.items():
            data = lib[ref]
            for pin in data.get("pins", []):
                number = str(pin.get("number"))
                pt = _pt(*pin_position(member.x, member.y, member.rotation, pin))
                key = PinRef(ref, number)
                self.pin_point[key] = pt
                self.pin_net[key] = pin_net.get((ref, number))
                self.point_nets.setdefault(pt, set()).add(pin_net.get((ref, number)))
            body = body_rect(data, member.rotation).translated(member.x, member.y)
            self.bodies.append(
                Rect(
                    body.x1 + BODY_SHRINK,
                    body.y1 + BODY_SHRINK,
                    body.x2 - BODY_SHRINK,
                    body.y2 - BODY_SHRINK,
                )
            )
        for pt, net in extra_points:
            self.point_nets.setdefault(_pt(*pt), set()).add(net)
        self.area = area  # text-flow reserves this; wiring stays inside
        self.segments: List[Segment] = []
        self.wired: Set[PinRef] = set()
        self.placed_labels: List[Rect] = []

    def blocked(
        self,
        seg: Segment,
        allow: Iterable[Point],
        exempt: Collection[str] = (),
    ) -> Optional[str]:
        """Return why ``seg`` cannot be added, or ``None`` if it can.

        Same-net wires may only be touched at points in ``allow``. Keepouts
        whose key is in ``exempt`` do not block ``seg``.
        """
        a, b = _ends(seg)
        if _same(a, b):
            return "zero length"
        if abs(a[0] - b[0]) > _EPS and abs(a[1] - b[1]) > _EPS:
            return "not axis-aligned"
        if not all(_on_grid(v) for v in a + b):
            return "off grid"
        box = Rect(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
        if not (self.area.contains(*a) and self.area.contains(*b)):
            return "leaves the routable area"
        if any(box.intersects(body) for body in self.bodies):
            return "crosses a symbol body"
        for key, rect in self.keepouts.items():
            if key not in exempt and box.intersects(rect):
                return f"enters keepout {key}"
        for pt, nets in self.point_nets.items():
            if nets != {seg.net} and _on_segment(pt, seg):
                return f"touches a foreign pin at {pt}"
        allowed = list(allow)
        for other in self.segments:
            contact = _contact(seg, other)
            if contact is None or contact[0] == "cross":
                continue
            if other.net != seg.net:
                return f"touches wire {other}"
            if contact[0] == "overlap":
                return f"overlaps wire {other}"
            point = contact[1]
            if point is None:
                return f"unclassified contact with {other}"
            if not any(_same(point, q) for q in allowed):
                return f"touches own wire {other} at {point}"
        return None

    def try_path(
        self,
        points: List[Point],
        net: str,
        exempt: Collection[str] = (),
    ) -> bool:
        """Add the polyline ``points`` if every leg is free; joins only at its ends."""
        legs = [
            Segment(p[0], p[1], q[0], q[1], net) for p, q in zip(points, points[1:])
        ]
        for i, leg in enumerate(legs):
            allow = [points[0]] if i == 0 else []
            if i == len(legs) - 1:
                allow.append(points[-1])
            reason = self.blocked(leg, allow, exempt)
            if reason:
                logger.debug("Wire %s rejected: %s", leg, reason)
                return False
        self.segments.extend(legs)
        return True


def paths(p: Point, q: Point) -> List[List[Point]]:
    """Straight (if aligned), horizontal-then-vertical, vertical-then-horizontal."""
    if _same(p, q):
        return []
    if abs(p[0] - q[0]) < _EPS or abs(p[1] - q[1]) < _EPS:
        return [[p, q]]
    return [[p, (q[0], p[1]), q], [p, (p[0], q[1]), q]]


def path_length(points: List[Point]) -> float:
    """Return the total Manhattan length of a polyline.

    Args:
        points: Polyline points in order; fewer than two points is zero length.

    Returns:
        The sum of the Manhattan distances between consecutive points. Every
        leg of a routed path is axis-aligned, so this is its wire length.
    """
    return float(
        sum(abs(q[0] - p[0]) + abs(q[1] - p[1]) for p, q in zip(points, points[1:]))
    )


def nearest_on(p: Point, seg: Segment) -> Point:
    """Return the closest point to p that lies on seg's axis-aligned extent."""
    x = min(max(p[0], min(seg.x1, seg.x2)), max(seg.x1, seg.x2))
    y = min(max(p[1], min(seg.y1, seg.y2)), max(seg.y1, seg.y2))
    return _pt(x, y)


def junctions(segments: List[Segment], pin_points: Set[Point]) -> List[Point]:
    """Junctions implied by the final geometry, sorted."""
    out: Set[Point] = set()
    for seg in segments:
        for end in _ends(seg):
            same = [s for s in segments if s.net == seg.net]
            if any(_interior(end, s) for s in same):
                out.add(end)
            elif end not in pin_points:
                meeting = sum(1 for s in same for e in _ends(s) if _same(e, end))
                if meeting >= 3:
                    out.add(end)
    return sorted(out)


def _estimate_label_rect(end: Point, net: str, dx: int, dy: int) -> Rect:
    """Conservative bounding box for a KiCad local/hierarchical label at ``end``."""
    length = max(1, len(net)) * 1.15 + 1.8
    height = 2.0
    ex, ey = end
    if dx > 0:
        return Rect(ex + 0.1, ey - height, ex + length, ey + 0.35)
    if dx < 0:
        return Rect(ex - length, ey - height, ex - 0.1, ey + 0.35)
    if dy < 0:
        return Rect(ex - height, ey - length, ex + 0.35, ey - 0.1)
    return Rect(ex - height, ey + 0.1, ex + 0.35, ey + length)


def _label_rect_cost(router: Router, rect: Rect) -> float:
    """Collision cost for placing a label text box at ``rect``."""
    cost = 0.0
    for body in router.bodies:
        if rect.intersects(body, clearance=0.2):
            cost += 1000.0
    for prev in router.placed_labels:
        if rect.intersects(prev, clearance=0.2):
            cost += 800.0
    for seg in router.segments:
        sbox = Rect(
            min(seg.x1, seg.x2) - 0.25,
            min(seg.y1, seg.y2) - 0.25,
            max(seg.x1, seg.x2) + 0.25,
            max(seg.y1, seg.y2) + 0.25,
        )
        if rect.intersects(sbox, clearance=0.0):
            cost += 600.0
    if not (
        router.area.contains(rect.x1, rect.y1)
        and router.area.contains(rect.x2, rect.y2)
    ):
        cost += 25.0
    return cost


def _candidate_anchors(seg: Segment) -> List[Point]:
    """Interior grid anchor points along ``seg`` (midpoint first, then quarters)."""
    horizontal = abs(seg.y1 - seg.y2) < _EPS
    pts: List[Point] = []
    for frac in (0.5, 0.25, 0.75):
        if horizontal:
            cand = _pt(snap(seg.x1 + (seg.x2 - seg.x1) * frac), seg.y1)
        else:
            cand = _pt(seg.x1, snap(seg.y1 + (seg.y2 - seg.y1) * frac))
        if _interior(cand, seg) and not any(_same(cand, p) for p in pts):
            pts.append(cand)
    return pts


def place_label(router: Router, net: str) -> Optional[Tuple[Segment, LabelAnchor]]:
    """Find the cleanest 2.54 mm perpendicular stub off one of the net's wires.

    Every candidate stub is collision-checked with ``router.blocked`` first;
    among unblocked stubs, candidates are ranked by whether the rendered label
    text clears symbol bodies, other wires, previously placed labels, and the
    routable area (preferring horizontal readable text when tied).
    """
    best: Optional[Tuple[float, Segment, LabelAnchor, Rect]] = None
    for seg in [s for s in router.segments if s.net == net]:
        horizontal = abs(seg.y1 - seg.y2) < _EPS
        dirs = [(0, -1), (0, 1)] if horizontal else [(1, 0), (-1, 0)]
        # Prefer horizontal labels (off vertical segments) slightly over vertical
        orient_pref = 0.5 if horizontal else 0.0
        for pt_idx, mid in enumerate(_candidate_anchors(seg)):
            for dir_idx, (dx, dy) in enumerate(dirs):
                end = _pt(snap(mid[0] + dx * LABEL_STUB), snap(mid[1] + dy * LABEL_STUB))
                stub = Segment(mid[0], mid[1], end[0], end[1], net)
                reason = router.blocked(stub, [mid])
                if reason is not None:
                    logger.debug("Label stub %s rejected: %s", stub, reason)
                    continue
                lrect = _estimate_label_rect(end, net, dx, dy)
                cost = _label_rect_cost(router, lrect) + orient_pref + pt_idx * 0.2 + dir_idx * 0.05
                anchor = LabelAnchor(net, end[0], end[1], _LABEL_ROTATION[(dx, dy)])
                if best is None or cost < best[0]:
                    best = (cost, stub, anchor, lrect)
                    if cost == 0.0:
                        router.placed_labels.append(lrect)
                        return stub, anchor
    if best is None:
        return None
    _, stub, anchor, lrect = best
    router.placed_labels.append(lrect)
    return stub, anchor
