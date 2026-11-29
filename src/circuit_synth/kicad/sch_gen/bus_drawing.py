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

from dataclasses import dataclass
from typing import AbstractSet, List, Optional, Sequence, Tuple

from circuit_synth.core.bus import BusRef
from circuit_synth.kicad.sch_gen.local_wiring.geometry import Rect, snap
from circuit_synth.kicad.sch_gen.local_wiring.router import (
    _LABEL_ROTATION,
    _estimate_label_rect,
)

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
    puts there the nets with a component pin on the sheet and, for a child's
    own stub, the nets that continue into a child sheet of it. The result is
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


def drawing_rects(drawing: BusDrawing, with_bus_label: bool = True) -> List[Rect]:
    """Fine-grained keep-out boxes of a stub: segments, entries and label texts.

    Unlike :meth:`BusDrawing.bbox` this leaves the empty corner beside the
    turn free, so two stubs can nest without their boxes overlapping.
    """
    c = _SEG_CLEARANCE
    rects = []
    for x1, y1, x2, y2 in (*drawing.bus_segments, *drawing.member_wires):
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
    neighbour pins) and every stub below it.

    Args:
        pins: ``(x, y, bus_label, members)`` per bus sheet pin.
        obstacles: Boxes the stubs must not touch.
        max_lead: Give up growing at this lead and keep the last try.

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
            clear = not any(r.intersects(o) for r in rects for o in placed)
            if clear or lead >= max_lead:
                break
            lead += _PITCH
        placed.extend(rects)
        result[i] = drawing
    return [result[i] for i in range(len(pins))]
