"""Turn a placed local-wiring group into wire segments, junctions and labels.

Only signal nets are wired, and only between pins of members that the layout
placed. Every candidate segment is collision-checked before it is added: it
may not touch a pin endpoint of another net (or of an unconnected pin), may
not touch or run along a wire of another net, may not touch a wire of its own
net except where it is meant to join it, and may not cross a symbol body.
Pins that cannot be wired are left out of ``wired_pins`` so the writer labels
them as in label mode.

Junctions are derived from the final geometry: wherever a wire end lands
strictly inside another wire of the same net, or three or more wire ends meet
at a point that is not a pin. All coordinates are on the 1.27 mm grid.
"""

import logging
import math
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from .geometry import GRID, Rect, pin_position, snap
from .groups import Group, NetInfo, PinRef, pin_sort_key
from .layout import GroupLayout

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


class _Router:
    """Routing state for one group."""

    def __init__(
        self, layout: GroupLayout, lib: Dict[str, dict], nets: List[NetInfo]
    ) -> None:
        pin_net = {(p.ref, p.pin): n.name for n in nets for p in n.pins}
        self.pin_point: Dict[PinRef, Point] = {}
        self.pin_net: Dict[PinRef, Optional[str]] = {}
        self.point_nets: Dict[Point, Set[Optional[str]]] = {}
        self.bodies: List[Rect] = []
        for ref, placed in layout.placed.items():
            data = lib[ref]
            for pin in data.get("pins", []):
                number = str(pin.get("number"))
                pt = _pt(*pin_position(placed.x, placed.y, placed.rotation, pin))
                key = PinRef(ref, number)
                self.pin_point[key] = pt
                self.pin_net[key] = pin_net.get((ref, number))
                self.point_nets.setdefault(pt, set()).add(pin_net.get((ref, number)))
            body = body_rect(data, placed.rotation).translated(placed.x, placed.y)
            self.bodies.append(
                Rect(
                    body.x1 + BODY_SHRINK,
                    body.y1 + BODY_SHRINK,
                    body.x2 - BODY_SHRINK,
                    body.y2 - BODY_SHRINK,
                )
            )
        self.area = layout.bbox  # text-flow reserves this; wiring stays inside
        self.segments: List[Segment] = []
        self.wired: Set[PinRef] = set()

    def blocked(self, seg: Segment, allow: Iterable[Point]) -> Optional[str]:
        """Return why ``seg`` cannot be added, or ``None`` if it can.

        Same-net wires may only be touched at points in ``allow``.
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
            return "leaves the group's bounding box"
        if any(box.intersects(body) for body in self.bodies):
            return "crosses a symbol body"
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
            assert point is not None
            if not any(_same(point, q) for q in allowed):
                return f"touches own wire {other} at {point}"
        return None

    def try_path(self, points: List[Point], net: str) -> bool:
        """Add the polyline ``points`` if every leg is free; joins only at its ends."""
        legs = [
            Segment(p[0], p[1], q[0], q[1], net) for p, q in zip(points, points[1:])
        ]
        for i, leg in enumerate(legs):
            allow = [points[0]] if i == 0 else []
            if i == len(legs) - 1:
                allow.append(points[-1])
            reason = self.blocked(leg, allow)
            if reason:
                logger.debug("Wire %s rejected: %s", leg, reason)
                return False
        self.segments.extend(legs)
        return True


def _paths(p: Point, q: Point) -> List[List[Point]]:
    """Straight (if aligned), horizontal-then-vertical, vertical-then-horizontal."""
    if _same(p, q):
        return []
    if abs(p[0] - q[0]) < _EPS or abs(p[1] - q[1]) < _EPS:
        return [[p, q]]
    return [[p, (q[0], p[1]), q], [p, (p[0], q[1]), q]]


def _nearest_on(p: Point, seg: Segment) -> Point:
    x = min(max(p[0], min(seg.x1, seg.x2)), max(seg.x1, seg.x2))
    y = min(max(p[1], min(seg.y1, seg.y2)), max(seg.y1, seg.y2))
    return _pt(x, y)


def _route_net(router: _Router, net: NetInfo, candidates: List[PinRef]) -> None:
    """Connect the net's unwired candidate pins to its wiring (step 2).

    ``candidates`` are ordered hub pins first by pin number; with no wiring
    yet, a pin is routed to the first other unwired candidate it can reach.
    """
    progress = True
    while progress:
        progress = False
        pending = [c for c in candidates if c not in router.wired]
        if not pending:
            return
        tree = [s for s in router.segments if s.net == net.name]
        for pin in pending:
            if pin in router.wired:
                continue
            p = router.pin_point[pin]
            if tree:
                targets = sorted(
                    {_nearest_on(p, s) for s in tree},
                    key=lambda q: (abs(q[0] - p[0]) + abs(q[1] - p[1]), q),
                )
                target_pins: List[Optional[PinRef]] = [None] * len(targets)
            else:
                others = [r for r in candidates if r != pin and r not in router.wired]
                targets = [router.pin_point[r] for r in others]
                target_pins = list(others)
            for q, q_pin in zip(targets, target_pins):
                if any(router.try_path(path, net.name) for path in _paths(p, q)):
                    router.wired.add(pin)
                    if q_pin is not None:
                        router.wired.add(q_pin)
                    progress = True
                    break
            if progress:
                break  # recompute the tree and pending list
        if not progress:
            for pin in pending:
                logger.debug(
                    "Pin %s/%s on %s left to a label", pin.ref, pin.pin, net.name
                )


def _place_label(router: _Router, net: str) -> Optional[Tuple[Segment, LabelAnchor]]:
    """Find a 2.54 mm perpendicular stub off one of the net's wires."""
    for seg in [s for s in router.segments if s.net == net]:
        horizontal = abs(seg.y1 - seg.y2) < _EPS
        mid = (snap((seg.x1 + seg.x2) / 2), snap((seg.y1 + seg.y2) / 2))
        if horizontal:
            mid = _pt(mid[0], seg.y1)
        else:
            mid = _pt(seg.x1, mid[1])
        if not _interior(mid, seg):
            continue  # 1.27 mm segment: no grid point strictly inside
        dirs = [(0, -1), (0, 1)] if horizontal else [(1, 0), (-1, 0)]
        for dx, dy in dirs:
            end = _pt(snap(mid[0] + dx * LABEL_STUB), snap(mid[1] + dy * LABEL_STUB))
            stub = Segment(mid[0], mid[1], end[0], end[1], net)
            reason = router.blocked(stub, [mid])
            if reason is None:
                return stub, LabelAnchor(net, end[0], end[1], _LABEL_ROTATION[(dx, dy)])
            logger.debug("Label stub %s rejected: %s", stub, reason)
    return None


def _junctions(segments: List[Segment], pin_points: Set[Point]) -> List[Point]:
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


def route_group(
    layout: GroupLayout,
    group: Group,
    lib: Dict[str, dict],
    nets: List[NetInfo],
    needs_label: Callable[[str], bool],
) -> WiringResult:
    """Route wires for one placed group.

    Args:
        layout: Placement of the group (any translation).
        group: The group the layout was made for.
        lib: Symbol library data per reference.
        nets: All nets of the sheet.
        needs_label: Whether a net connects beyond this group's wiring (other
            pins on the sheet, parent or child sheets).

    Returns:
        Segments, junctions, wired pins and one label anchor per wired net
        that needs a label. A wired net also gets a label when any of its pins
        stays unwired, so that pin's label has something to join. A net whose
        label cannot be placed is not wired at all.
    """
    router = _Router(layout, lib, nets)
    signal = {n.name: n for n in nets if not n.is_power}

    def placed_pin(ref: str, pin: str) -> Optional[PinRef]:
        key = PinRef(ref, pin)
        point = router.pin_point.get(key)
        if point is None or not (_on_grid(point[0]) and _on_grid(point[1])):
            return None
        return key

    # 1. stub and chain links: one straight wire each
    for sat in group.satellites:
        if sat.kind == "power" or sat.net not in signal:
            continue
        own = placed_pin(sat.ref, sat.own_pin)
        anchor = placed_pin(sat.anchor.ref, sat.anchor.pin)
        if own is None or anchor is None:
            continue
        if router.pin_net[own] != sat.net or router.pin_net[anchor] != sat.net:
            continue
        a, b = router.pin_point[anchor], router.pin_point[own]
        if len(_paths(a, b)) == 1 and router.try_path([a, b], sat.net):
            router.wired.update((own, anchor))

    # 2. remaining pins of each signal net join the net's wiring
    for net in nets:
        if net.is_power:
            continue
        cands = [
            k
            for k in (placed_pin(p.ref, p.pin) for p in net.pins)
            if k is not None and router.pin_net[k] == net.name
        ]
        if len(cands) < 2:
            continue
        cands.sort(key=lambda k: (k.ref != group.hub, k.ref, pin_sort_key(k.pin)))
        _route_net(router, net, cands)

    # 3. one label per wired net that needs one
    labels: List[LabelAnchor] = []
    for net in nets:
        if not any(s.net == net.name for s in router.segments):
            continue
        unwired = [p for p in net.pins if p not in router.wired]
        if not (needs_label(net.name) or unwired):
            continue
        found = _place_label(router, net.name)
        if found is None:
            logger.info("No room for a label on %s; net left unwired", net.name)
            router.segments = [s for s in router.segments if s.net != net.name]
            router.wired = {p for p in router.wired if router.pin_net[p] != net.name}
            continue
        stub, anchor = found
        router.segments.append(stub)
        labels.append(anchor)

    junctions = _junctions(router.segments, set(router.pin_point.values()))
    logger.debug(
        "Routed group %s: %d segments, %d junctions, %d wired pins, %d labels",
        group.hub,
        len(router.segments),
        len(junctions),
        len(router.wired),
        len(labels),
    )
    return WiringResult(router.segments, junctions, set(router.wired), labels)
