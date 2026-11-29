"""Pure geometry for a bus stub: a bus lead, bus entries, member wires and labels.

No I/O. Coordinates are schematic (y-down) millimetres on the 1.27 mm grid.

Layout for ``outward=(1, 0)`` (the run turns toward +y)::

    anchor ----lead---- C            bus label sits at C, text over the lead
                        |
                        |\\___ D0    entry k: 2.54 x 2.54 step away from the bus,
                        |\\___ D1    then a 2.54 mm member wire with its label
                        |\\___ D2    at the free end
                        |
"""

import logging
import re
from dataclasses import dataclass
from typing import AbstractSet, Dict, List, Optional, Sequence, Set, Tuple

from circuit_synth.core.bus import BusRef
from circuit_synth.kicad.sch_gen.local_wiring.geometry import Rect, snap
from circuit_synth.kicad.sch_gen.local_wiring.groups import pin_sort_key
from circuit_synth.kicad.sch_gen.local_wiring.router import (
    _LABEL_ROTATION,
    Router,
    Segment,
    _contact,
    _estimate_label_rect,
    paths,
)

logger = logging.getLogger(__name__)

Seg = Tuple[float, float, float, float]

#: Module switch; tests set it to False to generate the pre-bus baseline.
ENABLED: bool = True

_PITCH: float = 2.54


@dataclass(frozen=True)
class LabelSpec:
    """A label point and the direction its text points away from it."""

    text: str
    x: float
    y: float
    rotation: float


@dataclass(frozen=True)
class BusDrawing:
    """Everything a bus stub draws, in schematic coordinates."""

    bus_segments: Tuple[Seg, ...]
    entries: Tuple[Tuple[float, float, float, float], ...]  # at_x, at_y, size_x, size_y
    member_wires: Tuple[Seg, ...]
    bus_label: LabelSpec
    member_labels: Tuple[LabelSpec, ...]
    anchor: Tuple[float, float]

    def bbox(self) -> Rect:
        """Bounding box of segments, entries, wires and label text estimates."""
        xs = []
        ys = []
        for x1, y1, x2, y2 in (*self.bus_segments, *self.member_wires):
            xs += [x1, x2]
            ys += [y1, y2]
        for ax, ay, sx, sy in self.entries:
            xs += [ax, ax + sx]
            ys += [ay, ay + sy]
        rect = Rect(min(xs), min(ys), max(xs), max(ys))
        for lab in (self.bus_label, *self.member_labels):
            rect = rect.union(_label_text_rect(lab))
        return rect


_ROTATION_DIR = {rot: d for d, rot in _LABEL_ROTATION.items()}


def _label_text_rect(lab: LabelSpec) -> Rect:
    """Estimated text box of ``lab`` (reuses the local-wiring estimate)."""
    dx, dy = _ROTATION_DIR[float(lab.rotation) % 360]
    return _estimate_label_rect((lab.x, lab.y), lab.text, dx, dy)


def label_text_rect(lab: LabelSpec) -> Rect:
    """Estimated text box of a local label described by ``lab``."""
    return _label_text_rect(lab)


def members_with_pins(
    bus: BusRef, member_names: Sequence[str], pinned_nets: AbstractSet[str]
) -> List[str]:
    """Return the members of ``bus`` that lead somewhere on this sheet.

    A member leads somewhere when its net is in ``pinned_nets``: the caller
    puts there the nets with a component pin on the sheet. A member that
    only passes through the sheet into a child sheet gets no entry (KiCad
    reports its member label as dangling); the bus label carries it. The result is
    in bus order (index for a vector bus, ``bus.members`` for a group bus);
    names not found in that order keep their given order after the rest.

    Args:
        bus: The bus the members belong to.
        member_names: Candidate member net names.
        pinned_nets: Net names that lead somewhere on this sheet.

    Returns:
        The members to draw an entry for.
    """
    if bus.members is not None:
        order = list(bus.members)
    else:
        order = [f"{bus.name}{i}" for i in range(bus.width)]
    rank = {name: i for i, name in enumerate(order)}
    kept = [name for name in member_names if name in pinned_nets]
    return sorted(kept, key=lambda name: rank.get(name, len(order)))


def _default_lead(bus_label: str) -> float:
    """Lead length just past the label text, rounded up to the 2.54 mm pitch."""
    text_len = _estimate_label_rect((0.0, 0.0), bus_label, 1, 0).width
    steps = int(-(-text_len // _PITCH))
    return max(1, steps) * _PITCH


def stub(
    anchor: Tuple[float, float],
    outward: Tuple[int, int],
    bus_label: str,
    members: Sequence[str],
    lead: Optional[float] = None,
) -> BusDrawing:
    """Build a bus stub leaving ``anchor`` along ``outward``.

    The bus runs ``lead`` mm along ``outward`` (label at its far end, text
    pointing back over the lead), then turns 90 degrees (toward ``(-oy, ox)``)
    for ``len(members) * 2.54 + 2.54`` mm. Entry *k* starts on that run at
    2.54 mm pitch and steps 2.54 x 2.54 mm in ``outward + turn``; a 2.54 mm
    member wire continues along ``outward`` and carries the member label.
    With no members only the lead segment and the bus label are produced.
    """
    ox, oy = outward
    px, py = -oy, ox
    ax, ay = snap(anchor[0]), snap(anchor[1])
    if lead is None:
        lead = _default_lead(bus_label)
    lead = snap(lead)

    cx, cy = snap(ax + ox * lead), snap(ay + oy * lead)
    segments = [(ax, ay, cx, cy)]
    back = _LABEL_ROTATION[(-ox, -oy)]
    label = LabelSpec(bus_label, cx, cy, back)

    entries = []
    wires = []
    labels = []
    out_rot = _LABEL_ROTATION[(ox, oy)]
    n = len(members)
    if n:
        segments.append(
            (cx, cy, snap(cx + px * (n + 1) * _PITCH), snap(cy + py * (n + 1) * _PITCH))
        )
    for k, name in enumerate(members):
        sx, sy = snap(cx + px * (k + 1) * _PITCH), snap(cy + py * (k + 1) * _PITCH)
        dx, dy = snap((ox + px) * _PITCH), snap((oy + py) * _PITCH)
        fx, fy = snap(sx + dx), snap(sy + dy)
        ex, ey = snap(fx + ox * _PITCH), snap(fy + oy * _PITCH)
        entries.append((sx, sy, dx, dy))
        wires.append((fx, fy, ex, ey))
        labels.append(LabelSpec(name, ex, ey, out_rot))

    return BusDrawing(
        bus_segments=tuple(segments),
        entries=tuple(entries),
        member_wires=tuple(wires),
        bus_label=label,
        member_labels=tuple(labels),
        anchor=(ax, ay),
    )


#: Room the hierarchical label's flag takes before its text, in mm.
_HIER_FLAG: float = 1.27
#: Half-width of the keep-out drawn around a bus or wire segment, in mm.
_SEG_CLEARANCE: float = 0.5


def _floor_pitch(v: float) -> float:
    """Largest multiple of 2.54 mm not above ``v``."""
    return round((v // _PITCH) * _PITCH, 4)


def _ceil_pitch(v: float) -> float:
    """Smallest multiple of 2.54 mm not below ``v``."""
    return round(-((-v) // _PITCH) * _PITCH, 4)


def hierarchical_label_rect(drawing: BusDrawing, rotation: float) -> Rect:
    """Estimated box of a hierarchical label at ``drawing.anchor``.

    ``rotation`` is the direction the label points away from the bus.
    """
    lab = LabelSpec(drawing.bus_label.text, *drawing.anchor, rotation)
    rect = _label_text_rect(lab)
    dx, dy = _ROTATION_DIR[float(rotation) % 360]
    shift_x, shift_y = dx * _HIER_FLAG, dy * _HIER_FLAG
    return rect.union(rect.translated(shift_x, shift_y))


def drawing_rects(
    drawing: BusDrawing, with_bus_label: bool = True, with_member_wires: bool = True
) -> List[Rect]:
    """Fine-grained keep-out boxes of a stub: segments, entries and label texts.

    Unlike :meth:`BusDrawing.bbox` this leaves the empty corner beside the
    turn free, so two stubs can nest without their boxes overlapping.
    ``with_member_wires=False`` leaves out the member wires (for a
    :func:`row_wiring` drawing, whose wires end on the pins of a symbol).
    """
    c = _SEG_CLEARANCE
    rects = []
    wires = drawing.member_wires if with_member_wires else ()
    for x1, y1, x2, y2 in (*drawing.bus_segments, *wires):
        rects.append(
            Rect(min(x1, x2) - c, min(y1, y2) - c, max(x1, x2) + c, max(y1, y2) + c)
        )
    for ax, ay, sx, sy in drawing.entries:
        rects.append(
            Rect(min(ax, ax + sx), min(ay, ay + sy), max(ax, ax + sx), max(ay, ay + sy))
        )
    labels = list(drawing.member_labels)
    if with_bus_label:
        labels.append(drawing.bus_label)
    rects.extend(_label_text_rect(lab) for lab in labels)
    return rects


def stub_left_of(
    right_x: float,
    top_y: float,
    bus_label: str,
    members: Sequence[str],
    lead: Optional[float] = None,
) -> Tuple[BusDrawing, Rect]:
    """Place a child-side stub (bus running right) left of ``right_x``.

    The hierarchical label sits at the anchor pointing left (rotation 180),
    the bus runs right and turns down. The anchor is on the 2.54 mm pitch,
    chosen so the whole stub, its labels and the hierarchical label stay at
    or left of ``right_x`` and at or below ``top_y``.

    Returns:
        The drawing and its extent including the hierarchical label.
    """
    trial = stub((0.0, 0.0), (1, 0), bus_label, members, lead)
    ext = trial.bbox().union(hierarchical_label_rect(trial, 180.0))
    ax = _floor_pitch(right_x - ext.x2)
    ay = _ceil_pitch(top_y - ext.y1)
    drawing = stub((ax, ay), (1, 0), bus_label, members, lead)
    extent = drawing.bbox().union(hierarchical_label_rect(drawing, 180.0))
    return drawing, extent


def boundary_stubs(
    pins: Sequence[Tuple[float, float, str, Sequence[str]]],
    obstacles: Sequence[Rect],
    max_lead: float = 254.0,
) -> List[BusDrawing]:
    """Stubs leaving bus sheet pins on one sheet edge, toward +x.

    Each stub runs right from its pin, then down past its entries, so it
    crosses the rows of the pins below it. Stubs are built bottom-up; each
    lead starts at the default length and grows by 2.54 mm until the stub's
    boxes (:func:`drawing_rects`) clear ``obstacles`` (e.g. the labels of
    neighbour pins, components, other sheets) and every stub below it.

    Args:
        pins: ``(x, y, bus_label, members)`` per bus sheet pin; ``bus_label``
            is the text drawn (it sets the default lead).
        obstacles: Boxes the stubs must not touch.
        max_lead: Give up growing at this lead: the stub then keeps its
            default lead (a longer one would only cross more of the sheet)
            and a warning is logged.

    Returns:
        One drawing per pin, in the order of ``pins``.
    """
    order = sorted(range(len(pins)), key=lambda i: -pins[i][1])
    placed: List[Rect] = list(obstacles)
    result: dict = {}
    for i in order:
        x, y, label, members = pins[i]
        lead = _default_lead(label)
        while True:
            drawing = stub((x, y), (1, 0), label, members, lead)
            rects = drawing_rects(drawing)
            if not any(r.intersects(o) for r in rects for o in placed):
                break
            if lead >= max_lead:
                logger.warning(
                    f"No free space for the {label} bus stub at sheet pin "
                    f"({x}, {y}) within a {max_lead} mm lead; keeping the "
                    f"default lead, it touches another element"
                )
                drawing = stub((x, y), (1, 0), label, members)
                rects = drawing_rects(drawing)
                break
            lead += _PITCH
        placed.extend(rects)
        result[i] = drawing
    return [result[i] for i in range(len(pins))]


def bus_groups(
    bus_members: Sequence[str],
    pins_by_net: Dict[str, Set[str]],
    groups: Sequence[Set[str]],
) -> List[Tuple[Set[str], List[str]]]:
    """Split a bus's member pins on one sheet into component groups.

    Args:
        bus_members: Member net names in bus order.
        pins_by_net: Net name -> references with a pin on that net.
        groups: Component groups (e.g. local-wiring groups). A reference in
            no group counts as a group of its own.

    Returns:
        ``(group refs, members the group uses in bus order)`` per group that
        holds member pins: the given groups in order, then single components
        sorted by reference. Empty when fewer than two groups hold members.
    """
    group_of: Dict[str, int] = {}
    all_groups: List[Set[str]] = [set(g) for g in groups]
    for i, g in enumerate(all_groups):
        for ref in g:
            group_of.setdefault(ref, i)
    loose = sorted(
        {ref for m in bus_members for ref in pins_by_net.get(m, ())} - set(group_of)
    )
    for ref in loose:
        group_of[ref] = len(all_groups)
        all_groups.append({ref})

    used: Dict[int, List[str]] = {}
    for member in bus_members:
        for i in sorted({group_of[ref] for ref in pins_by_net.get(member, ())}):
            used.setdefault(i, []).append(member)
    if len(used) < 2:
        return []
    return [(all_groups[i], used[i]) for i in sorted(used)]


#: Tie-break order of :func:`stub_side`: right, down, left, up.
_SIDE_ORDER: Tuple[Tuple[int, int], ...] = ((1, 0), (0, 1), (-1, 0), (0, -1))


def stub_side(
    member_pin_positions: Sequence[Tuple[float, float, Tuple[int, int]]],
) -> Tuple[int, int]:
    """Outward direction shared by most member pins of a group.

    Args:
        member_pin_positions: ``(x, y, outward)`` per member pin, ``outward``
            being the unit vector pointing away from the symbol body.

    Returns:
        The most common ``outward``; ties go right, then down, left, up.
    """
    counts = {side: 0 for side in _SIDE_ORDER}
    for _, _, outward in member_pin_positions:
        key = (int(outward[0]), int(outward[1]))
        if key in counts:
            counts[key] += 1
    return max(_SIDE_ORDER, key=lambda side: counts[side])


def run_order(
    pins: Sequence[Tuple[str, float, float, Tuple[int, int]]],
    side: Tuple[int, int],
) -> Tuple[List[str], float]:
    """Members of a group stub in entry order, and where the first one goes.

    A :func:`stub_beside` stub on ``side`` lays its entries along a run
    that turns toward ``(side_y, -side_x)``: up beside a right side, down
    beside a left side, right below the group and left above it. Members
    are ordered by their pins along that run, so each entry sits level
    with its own pin whichever way the pins are numbered.

    Args:
        pins: ``(member net, x, y, outward)`` per member pin of the group.
        side: The side the stub goes on (see :func:`stub_side`).

    Returns:
        ``(members, align)``: the member names in run order, and the
        coordinate along the side (y for a left or right side, x otherwise)
        of the first member's pin, for :func:`stub_beside`'s ``align``.
    """
    axis = 2 if side[0] else 1
    turn = -side[0] if side[0] else side[1]
    members = list(dict.fromkeys(p[0] for p in pins))
    on_side = [p for p in pins if (int(p[3][0]), int(p[3][1])) == tuple(side)]
    # Position along the run of each member's first pin; a member with no
    # pin on the side is placed by its other pins.
    keys: Dict[str, float] = {}
    for name in members:
        own = [p for p in on_side if p[0] == name] or [p for p in pins if p[0] == name]
        keys[name] = min(turn * p[axis] for p in own)
    ordered = sorted(members, key=lambda name: keys[name])
    coords = [p[axis] for p in on_side or pins]
    align = min(coords) if turn > 0 else max(coords)
    return ordered, align


def stub_beside(
    keepout: Rect,
    side: Tuple[int, int],
    bus_label: str,
    members: Sequence[str],
    obstacles: Sequence[Rect],
    align: Optional[float] = None,
    gap: float = _PITCH,
    max_away: int = 4,
    slack: int = 2,
) -> Optional[BusDrawing]:
    """Place a group's bus stub on free space beside ``side`` of ``keepout``.

    The stub's member wires point back at the group (its ``outward`` is
    ``-side``). It starts ``gap`` mm beyond the keepout on that side, with
    its first member label at ``align`` along the side (or centred on the
    keepout when ``align`` is None). Candidates move away from the
    keepout and along the side in 2.54 mm steps, nearest first, until the
    stub's boxes (:func:`drawing_rects`) touch none of ``obstacles``.

    The search stays beside the group: at most ``max_away`` steps further
    out, and only where the stub's member labels (its bus label for a bare
    stub) still overlap the keepout's span along the side, widened by
    ``slack`` steps at each end. A stub further off would read as belonging
    to another part of the sheet, so the caller falls back to labels.

    Args:
        keepout: The group's keepout box.
        side: Side of the group to place the stub on (unit vector).
        bus_label: The bus label text, e.g. ``"D[0..3]"``.
        members: Member names the group uses, in bus order.
        obstacles: Boxes the stub must not touch (include ``keepout``).
        align: Coordinate along the side (y for a left or right side, x
            otherwise) for the first member label, e.g. the first member pin.
        gap: Minimum distance between the stub and the keepout, in mm.
        max_away: Most 2.54 mm steps the stub may move away from ``gap``.
        slack: Steps the member-label span may extend past the keepout
            span along the side and still count as beside the group.

    Returns:
        The drawing, or None when no candidate is free.
    """
    sx, sy = side
    outward = (-sx, -sy)
    trial = stub((0.0, 0.0), outward, bus_label, members)
    ext = trial.bbox()
    kx, ky = keepout.center
    ex, ey = ext.center
    if align is not None and trial.member_labels:
        first = trial.member_labels[0]
        ex, ey = first.x, first.y
        kx = ky = align
    if sx:
        base_x = (
            _ceil_pitch(keepout.x2 + gap - ext.x1)
            if sx > 0
            else _floor_pitch(keepout.x1 - gap - ext.x2)
        )
        base_y = round(round((ky - ey) / _PITCH) * _PITCH, 4)
    else:
        base_y = (
            _ceil_pitch(keepout.y2 + gap - ext.y1)
            if sy > 0
            else _floor_pitch(keepout.y1 - gap - ext.y2)
        )
        base_x = round(round((kx - ex) / _PITCH) * _PITCH, 4)
    along = (abs(sy), abs(sx))
    # Along-side span the member labels must overlap: the keepout's, widened.
    if sx:
        lo, hi = keepout.y1 - slack * _PITCH, keepout.y2 + slack * _PITCH
    else:
        lo, hi = keepout.x1 - slack * _PITCH, keepout.x2 + slack * _PITCH
    points = trial.member_labels or (trial.bus_label,)
    coords = [lab.y if sx else lab.x for lab in points]
    base_along = base_y if sx else base_x
    # Shifts that keep [min(coords), max(coords)] + offset overlapping [lo, hi].
    first = int(-(-(lo - base_along - max(coords)) // _PITCH))
    last = int((hi - base_along - min(coords)) // _PITCH)
    candidates = sorted(
        (
            (away, shift)
            for away in range(max_away + 1)
            for shift in range(first, last + 1)
        ),
        key=lambda c: (c[0] + abs(c[1]), abs(c[1]), c[1]),
    )
    for away, shift in candidates:
        ax = base_x + (sx * away + along[0] * shift) * _PITCH
        ay = base_y + (sy * away + along[1] * shift) * _PITCH
        drawing = stub((round(ax, 4), round(ay, 4)), outward, bus_label, members)
        box = drawing.bbox()
        near = [o for o in obstacles if o.intersects(box)]
        if not near:
            return drawing
        rects = drawing_rects(drawing)
        if not any(r.intersects(o) for r in rects for o in near):
            return drawing
    return None


# --- Stage 2: wire a bus straight to a component's pin row -----------------

#: ``(net, x, y, outward)`` of one member pin.
RowPin = Tuple[str, float, float, Tuple[int, int]]


def _ref_key(ref: str) -> Tuple[str, Tuple[int, int, str], str]:
    """Natural sort key for references: prefix, then number (``U2`` < ``U10``)."""
    m = re.match(r"^(\D*)(\d*)(.*)$", ref)
    prefix, number, rest = m.groups() if m else (ref, "", "")
    return prefix, pin_sort_key(number) if number else (1, 0, ""), rest


def bus_hub(
    groups: Sequence[Tuple[Set[str], List[str]]],
    member_pins: Dict[str, List[Tuple[str, str]]],
    multi_unit: Set[str],
) -> Optional[str]:
    """The component holding the most member pins of a bus on one sheet.

    Args:
        groups: ``(group refs, members)`` per group holding member pins (as
            :func:`bus_groups` returns); only references in these count.
        member_pins: Reference -> ``(member net, pin number)`` per member pin.
        multi_unit: References that never qualify (multi-unit symbols).

    Returns:
        The reference with the most member pins, ties going to the lowest
        reference in natural order (``U1`` before ``U2`` before ``U10``), or
        None when no reference qualifies.
    """
    refs = {ref for group_refs, _ in groups for ref in group_refs}
    candidates = [ref for ref in refs if member_pins.get(ref) and ref not in multi_unit]
    if not candidates:
        return None
    return min(candidates, key=lambda ref: (-len(member_pins[ref]), _ref_key(ref)))


def pin_row(pins: Sequence[RowPin]) -> bool:
    """True if ``pins`` form one row a bus can be wired straight to.

    At least two pins share one outward direction, lie on one line across
    it and sit at 2.54 mm pitch along it with no gap. A lone pin is no row:
    its stage 1 stub already sits beside it.
    """
    if len(pins) < 2:
        return False
    outward = {(int(p[3][0]), int(p[3][1])) for p in pins}
    if len(outward) != 1:
        return False
    ox, oy = outward.pop()
    if abs(ox) + abs(oy) != 1:
        return False
    across = {round(p[1] if ox else p[2], 4) for p in pins}
    if len(across) != 1:
        return False
    along = sorted(round(p[2] if ox else p[1], 4) for p in pins)
    return all(abs(b - a - _PITCH) < 1e-6 for a, b in zip(along, along[1:]))


def row_offset(members: Sequence[str]) -> float:
    """Distance from a pin row to its bus line: entry plus longest member label.

    The member wire (``offset - 2.54`` mm) holds the longest member label
    with at least 1.27 mm to spare; the result is a multiple of 2.54 mm.
    """
    widest = max(
        (_estimate_label_rect((0.0, 0.0), name, 1, 0).width for name in members),
        default=0.0,
    )
    return _ceil_pitch(widest + 1.27) + _PITCH


def row_wiring(
    pins: Sequence[RowPin],
    bus_label: str,
    offset: float,
    lead: Optional[float] = None,
    along: bool = False,
) -> BusDrawing:
    """Bus line beside a pin row, wired straight to each pin.

    For pins with outward direction ``(dx, dy)`` the bus line runs parallel
    to the row ``offset`` mm beyond the pin ends. Entry *k* starts on it one
    pitch before its pin along the run (direction ``(dy, -dx)``) and steps
    2.54 x 2.54 mm back toward the row; a wire runs from the entry's end to
    the pin and carries the member label, anchored at the entry with its
    text pointing at the pin. Two pitches before the first pin (point C) a
    lead leaves the bus away from the row, or with ``along=True`` the bus
    line itself continues straight on past C; the lead carries the bus
    label (anchored at C, text over the lead) and its far end is
    ``anchor``, where a routed bus joins.

    Args:
        pins: The row, as accepted by :func:`pin_row` (any order).
        bus_label: The bus label text, e.g. ``"D[0..3]"``.
        offset: Distance from the pin ends to the bus line, a multiple of
            2.54 mm and at least 5.08 mm (see :func:`row_offset`).
        lead: Lead length (default: just past the bus label text).
        along: Continue the bus line as the lead instead of turning away
            from the row (needs no room beyond the bus line).

    Returns:
        The drawing; entries, member wires and labels in run order.
    """
    dx, dy = (int(pins[0][3][0]), int(pins[0][3][1]))
    ox, oy = -dx, -dy  # toward the pins
    px, py = -oy, ox  # direction of the run
    ordered = sorted(pins, key=lambda p: p[1] * px + p[2] * py)
    if lead is None:
        lead = _default_lead(bus_label)
    lead = snap(lead)
    offset = snap(offset)

    def bus_point(p: RowPin, steps: int) -> Tuple[float, float]:
        """Point on the bus line ``steps`` pitches along the run from ``p``."""
        return (
            snap(p[1] + dx * offset + px * steps * _PITCH),
            snap(p[2] + dy * offset + py * steps * _PITCH),
        )

    cx, cy = bus_point(ordered[0], -2)
    ex, ey = bus_point(ordered[-1], 0)
    lx, ly = (-px, -py) if along else (dx, dy)
    ax, ay = snap(cx + lx * lead), snap(cy + ly * lead)
    segments = [(ax, ay, cx, cy), (cx, cy, ex, ey)]
    label = LabelSpec(bus_label, cx, cy, _LABEL_ROTATION[(lx, ly)])

    step_x, step_y = snap((ox + px) * _PITCH), snap((oy + py) * _PITCH)
    toward_pin = _LABEL_ROTATION[(ox, oy)]
    entries = []
    wires = []
    labels = []
    for p in ordered:
        sx, sy = bus_point(p, -1)
        fx, fy = snap(sx + step_x), snap(sy + step_y)
        entries.append((sx, sy, step_x, step_y))
        wires.append((fx, fy, snap(p[1]), snap(p[2])))
        labels.append(LabelSpec(p[0], fx, fy, toward_pin))

    return BusDrawing(
        bus_segments=tuple(segments),
        entries=tuple(entries),
        member_wires=tuple(wires),
        bus_label=label,
        member_labels=tuple(labels),
        anchor=(ax, ay),
    )


def segment_clear(
    router: Router,
    seg: Seg,
    net: str,
    allow: Sequence[Tuple[float, float]] = (),
) -> bool:
    """True if ``seg`` on ``net`` may be drawn on ``router``'s sheet.

    Applies the local-wiring collision model (:meth:`Router.blocked`: symbol
    bodies, foreign pins, keepouts, touching other nets' wires) and also
    refuses crossing any wire or bus, its own included: KiCad does not
    connect a crossing, so a crossing would only confuse the reader.

    Args:
        router: Sheet routing state; its ``segments`` are the drawn wires.
        seg: ``(x1, y1, x2, y2)``.
        net: Net (or bus pseudo-net) the segment belongs to.
        allow: Points where ``seg`` may touch wires of its own net.
    """
    candidate = Segment(*seg, net)
    if router.blocked(candidate, list(allow)) is not None:
        return False
    for other in router.segments:
        contact = _contact(candidate, other)
        if contact is not None and contact[0] == "cross":
            return False
    return True


def _route_candidates(
    start: Tuple[float, float], end: Tuple[float, float], spread: int
) -> List[List[Tuple[float, float]]]:
    """Straight/L paths, then 3-leg paths by length (see :func:`route_bus`)."""
    sx, sy = start
    ex, ey = end
    simple = paths(start, end)
    detours = []
    lo_x, hi_x = min(sx, ex) - spread * _PITCH, max(sx, ex) + spread * _PITCH
    lo_y, hi_y = min(sy, ey) - spread * _PITCH, max(sy, ey) + spread * _PITCH
    for k in range(int(round((hi_x - lo_x) / _PITCH)) + 1):
        mx = snap(lo_x + k * _PITCH)
        detours.append([start, (mx, sy), (mx, ey), end])
    for k in range(int(round((hi_y - lo_y) / _PITCH)) + 1):
        my = snap(lo_y + k * _PITCH)
        detours.append([start, (sx, my), (ex, my), end])

    def length(points: List[Tuple[float, float]]) -> float:
        return sum(
            abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(points, points[1:])
        )

    # Drop degenerate legs (a detour through start's or end's own line).
    cleaned = []
    for points in detours:
        pts = [points[0]]
        for p in points[1:]:
            if abs(p[0] - pts[-1][0]) > 1e-6 or abs(p[1] - pts[-1][1]) > 1e-6:
                pts.append(p)
        if len(pts) == 4:
            cleaned.append(pts)
    return simple + sorted(cleaned, key=length)


def route_bus(
    router: Router,
    start: Tuple[float, float],
    end: Tuple[float, float],
    net: str,
    spread: int = 8,
) -> Optional[List[Seg]]:
    """A Manhattan bus path from ``start`` to ``end``, or None.

    Tries the straight or L-shaped candidates of
    :func:`~circuit_synth.kicad.sch_gen.local_wiring.router.paths`, then
    three-leg Z and U shapes whose middle leg sits up to ``spread`` pitches
    beyond the two points, shortest first; every leg must pass
    :func:`segment_clear` for ``net`` and may touch ``net``'s own segments
    only at ``start`` and ``end``.

    Args:
        router: Sheet routing state.
        start: First point (e.g. a stub's free end).
        end: Last point (e.g. a row's lead end).
        net: The bus pseudo-net.
        spread: How far (in 2.54 mm pitches) a detour may reach.

    Returns:
        The path's segments (not added to ``router``).
    """
    for points in _route_candidates(start, end, spread):
        legs = [(*p, *q) for p, q in zip(points, points[1:])]
        last = len(legs) - 1
        if all(
            segment_clear(
                router,
                leg,
                net,
                ([start] if i == 0 else []) + ([end] if i == last else []),
            )
            for i, leg in enumerate(legs)
        ):
            return legs
    return None
