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
from typing import Callable, Dict, List, Optional, Set, Tuple

from .groups import Group, NetInfo, PinRef, pin_sort_key
from .layout import GroupLayout
from .router import (
    LabelAnchor,
)
from .router import Router as _Router
from .router import (
    Segment,
    WiringResult,
    _ends,
    _interior,
    _on_grid,
    _same,
    body_rect,
)
from .router import junctions as _junctions
from .router import nearest_on as _nearest_on
from .router import path_length as _path_length
from .router import paths as _paths
from .router import place_label as _place_label

logger = logging.getLogger(__name__)

Island = Tuple[List[PinRef], List[int]]  # pins, indices into router.segments

# Longest wire (mm) step 2 may draw to join one island onto another. A longer
# join is not worth the clutter; the island's pins fall back to labels.
MAX_JOIN_LENGTH: float = 60.0


def _islands(router: "_Router", net: str, pins: List[PinRef]) -> List[Island]:
    """Split a net's wiring into the pieces KiCad would see as connected.

    Wires join where they share an end or where one's end lies inside the
    other (``_junctions`` puts a junction there). A pin joins a wire that ends
    on it. Crossing interiors do not join. A pin with no wire is an island of
    its own. Islands are ordered by their first pin in ``pins``; wire-only
    islands (no pin) come last.
    """
    idx = [i for i, seg in enumerate(router.segments) if seg.net == net]
    parent: Dict[object, object] = {}

    def find(k: object) -> object:
        parent.setdefault(k, k)
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    def union(a: object, b: object) -> None:
        parent[find(a)] = find(b)

    for n, i in enumerate(idx):
        a = router.segments[i]
        find(("s", i))
        for j in idx[n + 1 :]:
            b = router.segments[j]
            if (
                any(_same(e, f) for e in _ends(a) for f in _ends(b))
                or any(_interior(e, b) for e in _ends(a))
                or any(_interior(e, a) for e in _ends(b))
            ):
                union(("s", i), ("s", j))
    for pin in pins:
        point = router.pin_point[pin]
        find(("p", pin))
        for i in idx:
            if any(_same(point, e) for e in _ends(router.segments[i])):
                union(("p", pin), ("s", i))
    by_root: Dict[object, Island] = {}
    for pin in pins:
        by_root.setdefault(find(("p", pin)), ([], []))[0].append(pin)
    for i in idx:
        by_root.setdefault(find(("s", i)), ([], []))[1].append(i)
    rank = {pin: n for n, pin in enumerate(pins)}
    return sorted(
        by_root.values(),
        key=lambda isl: rank[isl[0][0]] if isl[0] else len(pins),
    )


def _largest(islands: List[Island]) -> Island:
    """The island with the most pins, preferring wired ones, then the earliest."""
    return max(
        islands, key=lambda isl: (len(isl[0]), bool(isl[1]), -islands.index(isl))
    )


def _main_island(islands: List[Island]) -> Optional[Island]:
    """The largest island, if it is wired and joins at least two pins."""
    if not islands:
        return None
    main = _largest(islands)
    return main if main[1] and len(main[0]) >= 2 else None


def _join(router: "_Router", net: str, island: Island, main: Island) -> bool:
    """Route one wire path from a pin of ``island`` onto ``main``.

    A path longer than ``MAX_JOIN_LENGTH`` is skipped; if every candidate is
    skipped or blocked the island stays separate (and ``_settle`` drops it).
    """
    main_segs = [router.segments[i] for i in main[1]]
    for pin in island[0]:
        p = router.pin_point[pin]
        if main_segs:
            points = {_nearest_on(p, seg) for seg in main_segs}
            points.update(e for seg in main_segs for e in _ends(seg))
        else:
            points = {router.pin_point[q] for q in main[0]}
        targets = sorted(points, key=lambda q: (abs(q[0] - p[0]) + abs(q[1] - p[1]), q))
        for q in targets:
            for path in _paths(p, q):
                length = _path_length(path)
                if length > MAX_JOIN_LENGTH + 1e-6:
                    logger.debug(
                        "Join of %s at %s skipped: %.2f mm exceeds %.2f mm",
                        net,
                        pin,
                        length,
                        MAX_JOIN_LENGTH,
                    )
                    continue
                if router.try_path(path, net):
                    return True
    return False


def _settle(router: "_Router", net: str, pins: List[PinRef]) -> None:
    """Keep only the net's main island; its pins are the net's wired pins.

    This enforces the invariant the writer relies on: every wire of the net
    and every pin in ``wired_pins`` of the net form one connected piece with
    at least two pins. Wires of any other island are removed and their pins
    left to labels.
    """
    islands = _islands(router, net, pins)
    main = _main_island(islands)
    drop: Set[int] = set()
    for isl in islands:
        if isl is not main and isl[1]:
            logger.debug("Dropping unjoined wiring of %s at pins %s", net, isl[0])
            drop.update(isl[1])
    if main is None:
        drop.update(i for isl in islands for i in isl[1])
    router.segments = [s for i, s in enumerate(router.segments) if i not in drop]
    router.wired = {p for p in router.wired if router.pin_net[p] != net}
    if main is not None:
        router.wired.update(main[0])


def _route_net(router: "_Router", net: NetInfo, candidates: List[PinRef]) -> None:
    """Join every island of the net's wiring into one (step 2).

    ``candidates`` are the net's placed pins, hub pins first by pin number.
    Step 1 may leave several islands (for example two stubs on two hub pins
    of the same net) and unwired pins are islands of their own. The largest
    island is the main one; each other island is routed onto it from one of
    its pins, until no further island can be joined. Islands that stay
    separate lose their wires, so their pins fall back to labels.
    """
    while True:
        islands = _islands(router, net.name, candidates)
        if len(islands) < 2:
            break
        main = _largest(islands)
        if not any(
            _join(router, net.name, isl, main) for isl in islands if isl is not main
        ):
            break
    _settle(router, net.name, candidates)
    for pin in candidates:
        if pin not in router.wired:
            logger.debug("Pin %s/%s on %s left to a label", pin.ref, pin.pin, net.name)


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
    router = _Router(layout.placed, lib, nets, layout.bbox)
    signal = {n.name: n for n in nets if not n.is_power}

    def placed_pin(ref: str, pin: str) -> Optional[PinRef]:
        key = PinRef(ref, pin)
        point = router.pin_point.get(key)
        if point is None or not (_on_grid(point[0]) and _on_grid(point[1])):
            return None
        return key

    # 1. stub and chain links: straight wire (or 1-bend L-wire for vertical power shunts)
    from .geometry import pin_outward
    from .layout import _lib_pin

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
        cands = _paths(a, b)
        if len(cands) == 1:
            if router.try_path(cands[0], sat.net):
                router.wired.update((own, anchor))
        elif len(cands) == 2 and sat.ref not in layout.fan:
            anchor_member = layout.placed.get(sat.anchor.ref)
            if anchor_member is not None:
                ox, _ = pin_outward(
                    anchor_member.rotation,
                    _lib_pin(lib[sat.anchor.ref], sat.anchor.pin),
                )
                if ox == 0:
                    cands = [cands[1], cands[0]]
            for cand in cands:
                if router.try_path(cand, sat.net):
                    router.wired.update((own, anchor))
                    break

    # 1b. fan paths: stub satellites that sit in a fan column
    for sat in group.satellites:
        path = layout.fan.get(sat.ref)
        if path is None or sat.kind == "power" or sat.net not in signal:
            continue
        own = placed_pin(sat.ref, sat.own_pin)
        anchor = placed_pin(sat.anchor.ref, sat.anchor.pin)
        if own is None or anchor is None:
            continue
        if router.pin_net[own] != sat.net or router.pin_net[anchor] != sat.net:
            continue
        if own in router.wired and anchor in router.wired:
            continue  # a straight fan path was already drawn in step 1
        a, b = router.pin_point[anchor], router.pin_point[own]
        if len(path) < 2 or not (_same(path[0], a) and _same(path[-1], b)):
            logger.debug("Fan path of %s does not match its pins; ignored", sat.ref)
            continue
        if router.try_path(list(path), sat.net):
            router.wired.update((own, anchor))
        else:
            logger.debug("Fan path of %s rejected by the router", sat.ref)

    # 2. remaining pins and separate islands of each signal net are joined
    net_pins: Dict[str, List[PinRef]] = {}
    for net in nets:
        if net.is_power:
            continue
        cands = [
            k
            for k in (placed_pin(p.ref, p.pin) for p in net.pins)
            if k is not None and router.pin_net[k] == net.name
        ]
        cands.sort(key=lambda k: (k.ref != group.hub, k.ref, pin_sort_key(k.pin)))
        net_pins[net.name] = cands
        _route_net(router, net, cands)

    # Pre-seed router.placed_labels with unwired signal pin labels so wire
    # label stubs automatically steer away from adjacent unwired pin labels.
    from .router import _estimate_label_rect

    for pref, net_name in router.pin_net.items():
        if pref in router.wired or net_name not in signal:
            continue
        member = layout.placed.get(pref.ref)
        if member is None or pref.ref not in lib:
            continue
        try:
            lpin = _lib_pin(lib[pref.ref], pref.pin)
        except KeyError:
            continue
        px, py = router.pin_point[pref]
        ox, oy = pin_outward(member.rotation, lpin)
        router.placed_labels.append(_estimate_label_rect((px, py), net_name, ox, oy))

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

    # invariant: each wired net is one island holding exactly its wired pins
    for name, pins in net_pins.items():
        wired = [p for p in pins if p in router.wired]
        islands = [i for i in _islands(router, name, pins) if i[1]]
        if not islands:
            continue
        if len(islands) != 1 or sorted(islands[0][0], key=pins.index) != wired:
            logger.error(
                "Wiring of %s is not one connected piece; net left unwired", name
            )
            router.segments = [s for s in router.segments if s.net != name]
            router.wired = {p for p in router.wired if router.pin_net[p] != name}
            labels = [lab for lab in labels if lab.net != name]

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
