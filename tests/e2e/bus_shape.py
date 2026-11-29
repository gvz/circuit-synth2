"""Shape checker for bus drawing in generated .kicad_sch text.

Test helper: ``bus_shape_problems`` reports bus layouts that do not look
hand drawn (overshooting trunks, dead leads, mixed entry directions).
"""

from typing import Any, Dict, List, Optional, Set, Tuple

import sexpdata

TOL = 0.01
PIN_X_TOL = 1.27
MAX_HLABEL_LEAD = 5.08

Point = Tuple[float, float]
Segment = Tuple[Point, Point]


def _name(node: Any) -> Optional[str]:
    """Return the token name of an s-expression list, or None."""
    if isinstance(node, list) and node and isinstance(node[0], sexpdata.Symbol):
        return node[0].value()
    return None


def _children(node: list, name: str) -> List[list]:
    """Return direct child lists of ``node`` whose token is ``name``."""
    return [c for c in node[1:] if _name(c) == name]


def _xy(node: list, name: str) -> Point:
    """Return the two numbers of the child token ``name`` (e.g. ``at``)."""
    child = _children(node, name)[0]
    return float(child[1]), float(child[2])


def _same(a: Point, b: Point) -> bool:
    """True when two points coincide within tolerance."""
    return abs(a[0] - b[0]) <= TOL and abs(a[1] - b[1]) <= TOL


def _pin_hit(pin: Point, p: Point) -> bool:
    """True when ``p`` is at the pin's y and within 1.27 mm of its x."""
    return abs(pin[1] - p[1]) <= TOL and abs(pin[0] - p[0]) <= PIN_X_TOL + TOL


def _on_segment(p: Point, seg: Segment) -> bool:
    """True when ``p`` lies on ``seg``, ends included."""
    (x1, y1), (x2, y2) = seg
    cross = (x2 - x1) * (p[1] - y1) - (y2 - y1) * (p[0] - x1)
    length = max(((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5, TOL)
    if abs(cross) / length > TOL:
        return False
    return (
        min(x1, x2) - TOL <= p[0] <= max(x1, x2) + TOL
        and min(y1, y2) - TOL <= p[1] <= max(y1, y2) + TOL
    )


def _length(seg: Segment) -> float:
    """Return the length of a segment in mm."""
    return ((seg[1][0] - seg[0][0]) ** 2 + (seg[1][1] - seg[0][1]) ** 2) ** 0.5


def _walk(node: Any, found: Dict[str, List[list]]) -> None:
    """Collect every list in the tree whose token name is a key of ``found``."""
    if not isinstance(node, list):
        return
    name = _name(node)
    if name in found:
        found[name].append(node)
    for child in node[1:]:
        _walk(child, found)


def _sign(v: float) -> int:
    """Return -1, 0 or 1 for the sign of ``v`` beyond tolerance."""
    return (v > TOL) - (v < -TOL)


def bus_shape_problems(sch_text: str) -> List[str]:
    """Return one message per broken bus shape rule; empty when clean.

    Rules, on bus nets (segments joined at shared points or T-contacts):

    1. A free end must carry an entry start, hierarchical label, sheet pin
       (same y, x within 1.27 mm) or local label.
    2. Each net has at least two ends: entries (each counts), hierarchical
       labels, sheet pins, and local labels whose text also appears on
       another bus net of the sheet (as a local or hierarchical label: KiCad
       joins same-named labels of both kinds on one sheet).
    3. Entries starting on one segment share the same size signs.
    4. A segment ending at a hierarchical label is at most 5.08 mm long,
       unless an entry starts on it.
    """
    found: Dict[str, List[list]] = {
        "bus": [],
        "bus_entry": [],
        "label": [],
        "hierarchical_label": [],
        "sheet": [],
    }
    _walk(sexpdata.loads(sch_text), found)

    segs: List[Segment] = []
    for bus in found["bus"]:
        pts = _children(_children(bus, "pts")[0], "xy")
        segs.append(
            (
                (float(pts[0][1]), float(pts[0][2])),
                (float(pts[-1][1]), float(pts[-1][2])),
            )
        )
    entries = [(_xy(e, "at"), _xy(e, "size")) for e in found["bus_entry"]]
    labels = [(str(n[1]), _xy(n, "at")) for n in found["label"]]
    named_hlabels = [(str(n[1]), _xy(n, "at")) for n in found["hierarchical_label"]]
    hlabels = [at for _, at in named_hlabels]
    pins: List[Point] = []
    for sheet in found["sheet"]:
        pins.extend(_xy(p, "at") for p in _children(sheet, "pin"))

    # Join segments that share a point or touch in a T-contact.
    parent = list(range(len(segs)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(segs):
        for j in range(i + 1, len(segs)):
            b = segs[j]
            if any(_on_segment(p, b) for p in a) or any(
                _on_segment(p, a) for p in b
            ):
                parent[find(i)] = find(j)

    def carries(p: Point) -> bool:
        return (
            any(_same(p, s) for s, _ in entries)
            or any(_same(p, h) for h in hlabels)
            or any(_same(p, at) for _, at in labels)
            or any(_pin_hit(q, p) for q in pins)
        )

    problems: List[str] = []

    # Rule 1: free ends.
    for i, seg in enumerate(segs):
        others = [s for k, s in enumerate(segs) if k != i]
        for end in seg:
            if any(_on_segment(end, o) for o in others):
                continue
            if not carries(end):
                problems.append(
                    f"free end at ({end[0]:g}, {end[1]:g}) carries no entry, "
                    f"label or sheet pin"
                )

    # Rule 2: ends per net.
    nets: Dict[int, List[Segment]] = {}
    for i, seg in enumerate(segs):
        nets.setdefault(find(i), []).append(seg)

    def on_net(p: Point, net: int) -> bool:
        return any(_on_segment(p, s) for s in nets[net])

    label_nets: Dict[str, Set[int]] = {}
    for text, at in (*labels, *named_hlabels):
        for net in nets:
            if on_net(at, net):
                label_nets.setdefault(text, set()).add(net)

    for net, members in nets.items():
        count = sum(on_net(s, net) for s, _ in entries)
        count += sum(on_net(h, net) for h in hlabels)
        count += sum(
            any(_pin_hit(q, p) for seg in members for p in seg) for q in pins
        )
        count += sum(
            1
            for text, at in labels
            if on_net(at, net) and len(label_nets.get(text, ())) > 1
        )
        if count < 2:
            problems.append(
                f"bus net at {members[0][0]} has {count} ends, needs at least 2"
            )

    # Rule 3: entry direction per segment.
    for seg in segs:
        signs = {
            (_sign(sz[0]), _sign(sz[1])) for st, sz in entries if _on_segment(st, seg)
        }
        if len(signs) > 1:
            problems.append(f"entries on segment {seg} have mixed size signs")

    # Rule 4: long lead ending at a hierarchical label.
    for seg in segs:
        length = _length(seg)
        if length <= MAX_HLABEL_LEAD + TOL:
            continue
        ends_at_label = any(_same(e, h) for e in seg for h in hlabels)
        if ends_at_label and not any(_on_segment(st, seg) for st, _ in entries):
            problems.append(
                f"segment {seg} ends at a hierarchical label and is "
                f"{length:g} mm long (max {MAX_HLABEL_LEAD})"
            )
    return problems
