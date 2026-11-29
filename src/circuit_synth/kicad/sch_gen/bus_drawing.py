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

import dataclasses
import logging
import re
from dataclasses import dataclass
from typing import AbstractSet, Callable, Dict, List, Optional, Sequence, Set, Tuple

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
    turn: int = 1,
) -> BusDrawing:
    """Build a bus stub leaving ``anchor`` along ``outward``.

    The bus runs ``lead`` mm along ``outward`` (label at its far end, text
    pointing back over the lead), then turns 90 degrees (toward
    ``turn * (-oy, ox)``) for ``len(members) * 2.54`` mm, ending at the last
    entry. Entry *k* starts on that run at 2.54 mm pitch and steps
    2.54 x 2.54 mm in ``outward + turn``; a 2.54 mm member wire continues
    along ``outward`` and carries the member label. With no members only
    the lead segment and the bus label are produced.

    ``turn=-1`` mirrors the run to the other side of the lead.
    """
    ox, oy = outward
    px, py = -oy * turn, ox * turn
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
            (cx, cy, snap(cx + px * n * _PITCH), snap(cy + py * n * _PITCH))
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


def hierarchical_rotation(drawing: BusDrawing) -> float:
    """Rotation of a hierarchical label at ``drawing.anchor``: away from the bus.

    The opposite of the direction from the anchor along the first bus segment.
    """
    (ax, ay), (cx, cy) = drawing.anchor, drawing.bus_segments[0][2:]
    if cx != ax:
        return 180.0 if cx > ax else 0.0
    return 90.0 if cy > ay else 270.0


def hierarchical_label_rect(drawing: BusDrawing, rotation: float) -> Rect:
    """Estimated box of a hierarchical label at ``drawing.anchor``.

    ``rotation`` is the direction the label points away from the bus.
    """
    lab = LabelSpec(drawing.bus_label.text, *drawing.anchor, rotation)
    return hierarchical_label_box(lab)


def hierarchical_label_box(lab: LabelSpec) -> Rect:
    """Estimated box of a hierarchical label (flag and text) described by ``lab``.

    ``lab.rotation`` is the direction the label points away from the bus.
    """
    rotation = lab.rotation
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


def away_rotation(outward: Tuple[int, int]) -> float:
    """Rotation of a label pointing along ``outward`` (away from its bus)."""
    return _LABEL_ROTATION[outward]


def label_at_lead_end(drawing: BusDrawing) -> BusDrawing:
    """``drawing`` with its bus label moved from the turn to the lead's free end.

    The label sits at ``drawing.anchor`` (the start of the first bus
    segment), its text pointing back over the lead. For a hub row whose
    lead end is joined to nothing: the label then names the bus at that
    end (a label join) instead of leaving it free.
    """
    (ax, ay), (cx, cy) = drawing.anchor, drawing.bus_segments[0][2:]
    toward = ((cx > ax) - (cx < ax), (cy > ay) - (cy < ay))
    if toward == (0, 0):
        logger.debug(f"Bus {drawing.bus_label.text}: zero-length lead; label kept")
        return drawing
    label = LabelSpec(drawing.bus_label.text, ax, ay, _LABEL_ROTATION[toward])
    return dataclasses.replace(drawing, bus_label=label)


def stub_left_of(
    right_x: float,
    top_y: float,
    bus_label: str,
    members: Sequence[str],
    lead: float = _PITCH,
) -> Tuple[BusDrawing, Rect]:
    """Place a child-side stub (bus running right) left of ``right_x``.

    The hierarchical label sits at the anchor pointing left (rotation 180),
    the bus runs right and turns down. The anchor is on the 2.54 mm pitch,
    chosen so the whole stub, its labels and the hierarchical label stay at
    or left of ``right_x`` and at or below ``top_y``. ``lead`` defaults to one
    pitch: the hierarchical label's text sits outside the bus.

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


def facing_side(own: Rect, partners: Sequence[Rect]) -> int:
    """The sheet edge a bus sheet pin goes on: the one facing its partners.

    Args:
        own: Box of the sheet symbol holding the pin.
        partners: Boxes of the other sheet symbols and parent components
            carrying the same bus.

    Returns:
        ``-1`` (left edge) when every partner's horizontal centre lies left
        of ``own``'s, else ``1`` (right edge; also for ties, partners on both
        sides and no partners).
    """
    if not partners:
        return 1
    centre = (own.x1 + own.x2) / 2
    if all((p.x1 + p.x2) / 2 < centre for p in partners):
        return -1
    return 1


def boundary_stubs(
    pins: Sequence[Tuple[float, float, str, Sequence[str]]],
    obstacles: Sequence[Rect],
    max_lead: float = 254.0,
    outward: Tuple[int, int] = (1, 0),
    first_lead: Optional[float] = None,
    with_bus_label: bool = True,
) -> List[BusDrawing]:
    """Stubs leaving bus sheet pins on one sheet edge, toward ``outward``.

    Each stub runs along ``outward`` from its pin, then turns (see
    :func:`stub`) past its entries, so it crosses the rows of the pins on
    that side. Stubs are built starting from the pin farthest along the
    turn; each lead starts at the default length and grows by 2.54 mm until
    the stub's boxes (:func:`drawing_rects`) clear ``obstacles`` (e.g. the
    labels of neighbour pins, components, other sheets) and every stub
    built before it. At each lead the stub's own turn is tried first, then
    the mirrored one (``turn=-1``): the shortest clear lead wins.

    Args:
        pins: ``(x, y, bus_label, members)`` per bus sheet pin; ``bus_label``
            is the text drawn (it sets the default lead).
        obstacles: Boxes the stubs must not touch.
        max_lead: Give up growing at this lead: the stub then keeps its
            default lead (a longer one would only cross more of the sheet)
            and a warning is logged.
        outward: Direction the stubs leave the sheet edge, ``(1, 0)`` for
            the right edge, ``(-1, 0)`` for the left.
        first_lead: Lead to start growing from (default: just past the
            bus label text, see :func:`stub`).
        with_bus_label: False when the stubs' bus labels are not drawn
            (their text then takes no room).

    Returns:
        One drawing per pin, in the order of ``pins``.
    """
    turn_x, turn_y = -outward[1], outward[0]
    order = sorted(
        range(len(pins)), key=lambda i: -(turn_x * pins[i][0] + turn_y * pins[i][1])
    )
    placed: List[Rect] = list(obstacles)
    result: dict = {}
    for i in order:
        x, y, label, members = pins[i]
        first = _default_lead(label) if first_lead is None else snap(first_lead)
        lead = first
        while True:
            found = None
            for turn in (1, -1) if members else (1,):
                drawing = stub((x, y), outward, label, members, lead, turn)
                rects = drawing_rects(drawing, with_bus_label)
                if not any(r.intersects(o) for r in rects for o in placed):
                    found = drawing
                    break
            if found is not None:
                if turn == -1:
                    logger.debug(
                        f"Bus stub {label} at sheet pin ({x}, {y}) turns the "
                        f"other way at a {lead} mm lead"
                    )
                break
            if lead >= max_lead:
                logger.warning(
                    f"No free space for the {label} bus stub at sheet pin "
                    f"({x}, {y}) within a {max_lead} mm lead; keeping the "
                    f"default lead, it touches another element"
                )
                drawing = stub((x, y), outward, label, members, first)
                rects = drawing_rects(drawing, with_bus_label)
                break
            lead += _PITCH
        placed.extend(rects)
        result[i] = drawing
    return [result[i] for i in range(len(pins))]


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
        groups: ``(group refs, members)`` per group holding member pins;
            only references in these count.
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
    it and are spaced along it by positive multiples of 2.54 mm: gaps (pins
    of other nets between them) are allowed. A lone pin is no row: its
    stage 1 stub already sits beside it.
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
    for a, b in zip(along, along[1:]):
        steps = (b - a) / _PITCH
        if steps < 1 - 1e-6 or abs(steps - round(steps)) > 1e-4:
            return False
    return True


#: Side order for ties in :func:`best_side`: right, left, down, up.
_SIDE_ORDER: Tuple[Tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))


def best_side(pins: Sequence[RowPin]) -> List[RowPin]:
    """The pins of the outward direction holding most of ``pins``.

    Ties go to the first side in the order right ``(1, 0)``, left
    ``(-1, 0)``, down ``(0, 1)``, up ``(0, -1)``. The pins keep their given
    order. Empty input gives an empty list.
    """
    by_side: Dict[Tuple[int, int], List[RowPin]] = {}
    for p in pins:
        by_side.setdefault((int(p[3][0]), int(p[3][1])), []).append(p)
    if not by_side:
        return []

    def rank(side: Tuple[int, int]) -> Tuple[int, int]:
        order = _SIDE_ORDER.index(side) if side in _SIDE_ORDER else len(_SIDE_ORDER)
        return -len(by_side[side]), order

    return list(by_side[min(by_side, key=rank)])


def row_offset(
    members: Sequence[str], skipped: Sequence[str] = (), clear: float = 0.0
) -> float:
    """Distance from a pin row to its bus line: entry plus longest label.

    The member wire (``offset - 2.54`` mm) holds the longest member label,
    the longest ``skipped`` label (pin labels of non-member pins between
    the row's first and last pin, which the bus passes) and ``clear`` mm
    (how far wires on those pins reach outward), with at least 1.27 mm to
    spare; the result is a multiple of 2.54 mm.
    """
    widest = max(
        (
            _estimate_label_rect((0.0, 0.0), name, 1, 0).width
            for name in (*members, *skipped)
        ),
        default=0.0,
    )
    return _ceil_pitch(max(widest, clear) + 1.27) + _PITCH


def breakout_on_lead(drawing: BusDrawing, members: Sequence[str]) -> BusDrawing:
    """Add entries for ``members`` on the lead of a :func:`row_wiring` drawing.

    The lead (``drawing.bus_segments[0]``, from ``anchor`` to point C) grows
    past ``anchor`` by ``len(members) * 2.54 + 2.54`` mm in its own
    direction. Entry *k* (1-based) starts on the extension ``k`` pitches
    past the old anchor and steps 2.54 x 2.54 mm forward and to the side
    away from the row; a 2.54 mm member wire continues to that side and
    carries the member label at its end. The new lead end is the anchor,
    one pitch past the last entry (room for a hierarchical label).

    Args:
        drawing: A row drawing; its lead is the first bus segment.
        members: Member nets to break out, in drawing order.

    Returns:
        The extended drawing, or ``drawing`` itself when ``members`` is empty.
    """
    if not members:
        return drawing
    (ax, ay), (cx, cy) = drawing.anchor, drawing.bus_segments[0][2:]
    lx = (ax > cx) - (ax < cx)
    ly = (ay > cy) - (ay < cy)
    # The side away from the row: of the two normals of the lead, the one
    # pointing away from the row's pins (the member wires' far ends).
    pins = [(w[2], w[3]) for w in drawing.member_wires] or [(cx, cy)]
    mx = sum(p[0] for p in pins) / len(pins)
    my = sum(p[1] for p in pins) / len(pins)
    sx, sy = -ly, lx
    if sx * (mx - ax) + sy * (my - ay) > 0:
        sx, sy = -sx, -sy
    n = len(members)
    end = snap(ax + lx * (n + 1) * _PITCH), snap(ay + ly * (n + 1) * _PITCH)
    step = snap((lx + sx) * _PITCH), snap((ly + sy) * _PITCH)
    rot = _LABEL_ROTATION[(sx, sy)]
    entries = []
    wires = []
    labels = []
    for k, name in enumerate(members, start=1):
        ex, ey = snap(ax + lx * k * _PITCH), snap(ay + ly * k * _PITCH)
        fx, fy = snap(ex + step[0]), snap(ey + step[1])
        tx, ty = snap(fx + sx * _PITCH), snap(fy + sy * _PITCH)
        entries.append((ex, ey, *step))
        wires.append((fx, fy, tx, ty))
        labels.append(LabelSpec(name, tx, ty, rot))
    return dataclasses.replace(
        drawing,
        bus_segments=((*end, cx, cy), *drawing.bus_segments[1:]),
        entries=(*drawing.entries, *entries),
        member_wires=(*drawing.member_wires, *wires),
        member_labels=(*drawing.member_labels, *labels),
        anchor=end,
    )


def row_wiring(
    pins: Sequence[RowPin],
    bus_label: str,
    offset: float,
    lead: Optional[float] = None,
    along: bool = False,
    far_end: bool = False,
) -> BusDrawing:
    """Bus line beside a pin row, wired straight to each pin.

    For pins with outward direction ``(dx, dy)`` the bus line runs parallel
    to the row ``offset`` mm beyond the pin ends. Entry *k* starts on it one
    pitch before its pin along the run (direction ``(dy, -dx)``) and steps
    2.54 x 2.54 mm back toward the row; a wire runs from the entry's end to
    the pin and carries the member label, anchored at the entry with its
    text pointing at the pin. The bus line ends at the last entry; pins of
    other nets between row pins (gaps) are passed. Two pitches before the
    first pin (point C) a
    lead leaves the bus away from the row, or with ``along=True`` the bus
    line itself continues straight on past C; the lead carries the bus
    label (anchored at C, text over the lead) and its far end is
    ``anchor``, where a routed bus joins.

    With ``far_end=True`` the lead leaves at the other end of the row
    instead: from the last entry's start on the bus line, away from the row
    (or with ``along=True`` straight on along the run), and the bus line
    runs from there back to the first entry. Entries, wires and member
    labels are the same; the trunk still ends at an entry at both ends.
    In the ``along`` form the bus label sits one pitch past the last entry
    (the lead is one pitch longer), so its text clears that entry.

    Args:
        pins: The row, as accepted by :func:`pin_row` (any order).
        bus_label: The bus label text, e.g. ``"D[0..3]"``.
        offset: Distance from the pin ends to the bus line, a multiple of
            2.54 mm and at least 5.08 mm (see :func:`row_offset`).
        lead: Lead length (default: just past the bus label text).
        along: Continue the bus line as the lead instead of turning away
            from the row (needs no room beyond the bus line).
        far_end: Put the lead at the last pin's end of the row instead of
            two pitches before the first pin.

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

    if far_end:
        cx, cy = bus_point(ordered[-1], -1)  # the lead leaves at the last entry
        ex, ey = bus_point(ordered[0], -1)  # and the trunk ends at the first
        lx, ly = (px, py) if along else (dx, dy)
    else:
        cx, cy = bus_point(ordered[0], -2)
        ex, ey = bus_point(ordered[-1], -1)  # the last entry: no overshoot
        lx, ly = (-px, -py) if along else (dx, dy)
    # Far end, along the run: the label starts one pitch on, past the entry.
    shift = _PITCH if far_end and along else 0.0
    ax, ay = snap(cx + lx * (lead + shift)), snap(cy + ly * (lead + shift))
    segments = [(ax, ay, cx, cy), (cx, cy, ex, ey)]
    label = LabelSpec(
        bus_label,
        snap(cx + lx * shift),
        snap(cy + ly * shift),
        _LABEL_ROTATION[(lx, ly)],
    )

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


# --- Joining the bus pieces of one sheet ------------------------------------

#: ``(x, y, outward)`` of one end point a joined bus must reach.
JoinAnchor = Tuple[float, float, Tuple[int, int]]
#: Finds a bus path from a start point to a target point, or None.
RouteFn = Callable[[Tuple[float, float], Tuple[float, float]], Optional[List[Seg]]]


def _pt(x: float, y: float) -> Tuple[float, float]:
    """A point snapped to the 1.27 mm grid."""
    return snap(x), snap(y)


def _on_seg(p: Tuple[float, float], seg: Seg) -> bool:
    """True if ``p`` lies on the axis-aligned ``seg`` (ends included)."""
    x1, y1, x2, y2 = seg
    return (
        min(x1, x2) - 1e-6 <= p[0] <= max(x1, x2) + 1e-6
        and min(y1, y2) - 1e-6 <= p[1] <= max(y1, y2) + 1e-6
    )


def _inside(p: Tuple[float, float], seg: Seg) -> bool:
    """True if ``p`` lies on ``seg`` but is neither of its end points."""
    return _on_seg(p, seg) and p != _pt(*seg[:2]) and p != _pt(*seg[2:])


def _closest_on(p: Tuple[float, float], seg: Seg) -> Tuple[float, float]:
    """The grid point of the axis-aligned ``seg`` closest to ``p``."""
    x1, y1, x2, y2 = seg
    x = min(max(p[0], min(x1, x2)), max(x1, x2))
    y = min(max(p[1], min(y1, y2)), max(y1, y2))
    return _pt(x, y)


def t_points(
    segments: Sequence[Seg], candidates: Sequence[Tuple[float, float]]
) -> List[Tuple[float, float]]:
    """The ``candidates`` where three or more bus line ends meet.

    A point strictly inside a segment counts as two ends of it. These are
    the T-joins a reader needs a junction dot at. Order and duplicates of
    ``candidates`` are dropped in favour of first occurrence.
    """
    out: List[Tuple[float, float]] = []
    for p in candidates:
        if p in out:
            continue
        degree = 0
        for seg in segments:
            if _inside(p, seg):
                degree += 2
            elif p in (_pt(*seg[:2]), _pt(*seg[2:])):
                degree += 1
        if degree >= 3:
            out.append(p)
    return out


def join_bus(
    anchors: Sequence[JoinAnchor], route: RouteFn, keep_seed: bool = False
) -> Tuple[List[Seg], List[int], List[Tuple[float, float]]]:
    """Join bus end points (sheet pins, a row's lead end) into one bus net.

    Anchor 0 seeds the net with a 2.54 mm lead along its outward direction.
    Each further anchor, in input order, gets a 2.54 mm lead along its own
    outward direction; from the lead's end, ``route`` is tried to every end
    point of the net's segments and, per segment, to the grid point on it
    closest to that start, nearest first (Manhattan distance), except the
    anchor points themselves. The first
    path found joins the anchor (its lead and the path are added to the
    net); a target strictly inside a segment is a T-join. An anchor no
    target can be routed to is left out.

    The seed lead's free end is cut back to the farthest join on it when
    nothing reaches that end, so no bus end dangles.

    Args:
        anchors: ``(x, y, outward)`` per end point; ``outward`` is the unit
            direction the bus leaves it.
        route: ``route(start, target)`` returns the path's segments or None.
            Every non-None path is used, so a stateful router may record it.
        keep_seed: The seed's free end carries a label (a pass-through
            sheet's hierarchical label): it is never cut back and never a
            target; a join that would land on it lands 1.27 mm short of it.

    Returns:
        ``(segments, failed, junctions)``: the net's segments, the indices
        of the anchors not joined, and the T-join points (three or more
        line ends meet there).
    """
    if not anchors:
        return [], [], []

    def lead_of(anchor: JoinAnchor) -> Seg:
        x, y, (ox, oy) = anchor
        a = _pt(x, y)
        return (*a, *_pt(a[0] + ox * _PITCH, a[1] + oy * _PITCH))

    seed = lead_of(anchors[0])
    segments: List[Seg] = [seed]
    # An anchor itself is no target: reaching it would run along its sheet
    # edge or back over its lead.
    ends = {_pt(x, y) for x, y, _ in anchors}
    if keep_seed:
        ends.add(seed[2:])
    joins: List[Tuple[float, float]] = []
    failed: List[int] = []
    for i, anchor in enumerate(anchors[1:], start=1):
        lead = lead_of(anchor)
        start = lead[2:]
        targets: List[Tuple[float, float]] = []
        for seg in segments:
            near = _closest_on(start, seg)
            if keep_seed and seg is segments[0] and near == seed[2:]:
                near = _pt(
                    near[0] - anchors[0][2][0] * _PITCH / 2,
                    near[1] - anchors[0][2][1] * _PITCH / 2,
                )
            for p in (_pt(*seg[:2]), _pt(*seg[2:]), near):
                if p not in targets and p not in ends:
                    targets.append(p)
        targets.sort(key=lambda t: abs(t[0] - start[0]) + abs(t[1] - start[1]))
        for target in targets:
            path = [] if target == start else route(start, target)
            if path is not None:
                segments.append(lead)
                segments.extend(path)
                joins.append(target)
                break
        else:
            failed.append(i)

    # Cut the seed back to the farthest join when nothing reaches its end.
    free = seed[2:]
    reached = any(free in (s[:2], s[2:]) or _on_seg(free, s) for s in segments[1:])
    if not keep_seed and not reached:
        on_seed = [p for p in joins if _on_seg(p, seed)]
        if on_seed:
            far = max(on_seed, key=lambda p: abs(p[0] - seed[0]) + abs(p[1] - seed[1]))
            segments[0] = (*seed[:2], *far)
    segments = merge_collinear(segments)
    return segments, failed, t_points(segments, joins)


def merge_collinear(segments: Sequence[Seg]) -> List[Seg]:
    """Merge segments that continue each other in a straight line.

    Two segments merge where they share an end point, run along one line
    and no other segment touches that point; a straight join from pin to
    pin so becomes one bus line. Order follows the first segment of each
    merged run.
    """
    segs = [(*_pt(*s[:2]), *_pt(*s[2:])) for s in segments]
    merged = True
    while merged:
        merged = False
        for i, a in enumerate(segs):
            for j in range(i + 1, len(segs)):
                b = segs[j]
                shared = {a[:2], a[2:]} & {b[:2], b[2:]}
                if len(shared) != 1:
                    continue
                (p,) = shared
                horizontal = a[1] == a[3] == b[1] == b[3]
                vertical = a[0] == a[2] == b[0] == b[2]
                if not (horizontal or vertical):
                    continue
                if any(_on_seg(p, s) for k, s in enumerate(segs) if k not in (i, j)):
                    continue
                far_a = a[:2] if a[2:] == p else a[2:]
                far_b = b[:2] if b[2:] == p else b[2:]
                segs[i] = (*far_a, *far_b)
                del segs[j]
                merged = True
                break
            if merged:
                break
    return segs


def straight_route(
    obstacles: Sequence[Rect], clearance: float = _SEG_CLEARANCE
) -> RouteFn:
    """A route function for :func:`join_bus` that only draws straight lines.

    The path is the single horizontal or vertical segment from start to
    target; it is refused when its box (``clearance`` mm either side)
    enters any of ``obstacles``. Needs no symbol pin data (no
    :class:`Router`), for sheets drawn without local wiring.
    """

    def route(
        start: Tuple[float, float], target: Tuple[float, float]
    ) -> Optional[List[Seg]]:
        (sx, sy), (tx, ty) = start, target
        if sx != tx and sy != ty:
            return None
        c = clearance
        box = Rect(min(sx, tx) - c, min(sy, ty) - c, max(sx, tx) + c, max(sy, ty) + c)
        if any(box.intersects(o) for o in obstacles):
            return None
        return [(sx, sy, tx, ty)]

    return route


def segment_rects(
    segments: Sequence[Seg], clearance: float = _SEG_CLEARANCE
) -> List[Rect]:
    """Keep-out boxes of bus lines: each segment widened by ``clearance`` mm."""
    c = clearance
    return [
        Rect(min(x1, x2) - c, min(y1, y2) - c, max(x1, x2) + c, max(y1, y2) + c)
        for x1, y1, x2, y2 in segments
    ]
