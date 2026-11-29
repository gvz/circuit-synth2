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
from typing import Optional, Sequence, Tuple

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
