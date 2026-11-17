"""Place a local-wiring group's members relative to its hub.

The hub sits at (0, 0) with rotation 0. Each stub satellite is rotated so the
pin it shares with the hub faces that hub pin and is placed in line with it,
so the connection becomes one straight wire. Chain members continue in line
from the free pin of the satellite they hang off. Power-only satellites go in
a row below the hub. A candidate that would overlap an already placed member
is retried with a longer stub and finally demoted (left ungrouped).

Collision rectangles come from ``symbol_rect`` with a pin-to-net map that
sizes pin labels: pins that this layout wires get no label (``"~"``), every
other connected pin gets its net name (a label or power symbol of similar
extent will sit there). Property text (Reference/Value) is not part of the
collision rectangles; it is part of the group's ``bbox``.
"""

import itertools
import logging
import math
from dataclasses import dataclass, field, replace
from typing import Callable, Collection, Dict, FrozenSet, List, Optional, Set, Tuple

from .geometry import GRID, Rect, pin_outward, pin_position, snap, symbol_rect
from .groups import Group, NetInfo, Satellite

logger = logging.getLogger(__name__)

STUB_LENGTHS: Tuple[float, ...] = (2.54, 7.62, 12.7)
CLEARANCE: float = 1.27
POWER_ROW_GAP: float = 5.08
POWER_PITCH: float = 7.62
TRANSLATE_GRID: float = 2 * GRID
NO_LABEL: str = "~"  # symbol_rect sizes no label for this pin text
ROTATIONS: Tuple[int, ...] = (0, 90, 180, 270)


@dataclass
class Placed:
    """Position and rotation of one group member, relative to the hub."""

    ref: str
    x: float
    y: float
    rotation: int  # 0/90/180/270


@dataclass
class GroupLayout:
    """Result of laying out one group."""

    hub: str
    placed: Dict[str, Placed]  # hub at (0, 0), rotation 0
    bbox: Rect  # union of symbol_rect(include_properties=True) of all placed
    demoted: Set[str] = field(default_factory=set)  # satellites not placed


def _lib_pin(lib_data: dict, number: str) -> dict:
    for pin in lib_data.get("pins", []):
        if str(pin.get("number")) == number:
            return pin
    raise KeyError(f"pin {number} not in symbol data")


def _wired_pins(satellites: List[Satellite]) -> Set[Tuple[str, str]]:
    """(ref, pin) pairs joined by a wire drawn for these satellites."""
    wired: Set[Tuple[str, str]] = set()
    for sat in satellites:
        if sat.kind == "power":
            continue
        wired.add((sat.ref, sat.own_pin))
        wired.add((sat.anchor.ref, sat.anchor.pin))
    return wired


def _pin_net_map(
    ref: str,
    lib_data: dict,
    pin_nets: Dict[Tuple[str, str], str],
    wired: Set[Tuple[str, str]],
) -> Dict[str, str]:
    """Label text per pin: no label on wired pins, net name on other connected pins."""
    out: Dict[str, str] = {}
    for pin in lib_data.get("pins", []):
        number = str(pin.get("number"))
        if (ref, number) in wired:
            out[number] = NO_LABEL
        elif (ref, number) in pin_nets:
            out[number] = pin_nets[(ref, number)]
    return out


def _pin_nets(nets: List[NetInfo]) -> Dict[Tuple[str, str], str]:
    return {(p.ref, p.pin): net.name for net in nets for p in net.pins}


def collision_rect(
    group: Group,
    lib: Dict[str, dict],
    nets: List[NetInfo],
    ref: str,
    rotation: int,
    include_properties: bool = False,
    placed: Optional[Collection[str]] = None,
) -> Rect:
    """Return the rectangle used to keep ``ref`` clear of other members.

    Relative to the member's origin. Pins wired within ``group`` get no label
    extent; other connected pins are sized with their net name. Only
    satellites in ``placed`` count as wired (all satellites when ``None``).

    Args:
        group: The group ``ref`` belongs to.
        lib: Symbol library data per reference.
        nets: All nets (for label sizing).
        ref: Member reference.
        rotation: Member rotation in degrees.
        include_properties: Add Reference/Value text margins.
        placed: References of placed members (e.g. ``GroupLayout.placed``).
    """
    sats = group.satellites
    if placed is not None:
        sats = [s for s in sats if s.ref in placed]
    net_map = _pin_net_map(ref, lib[ref], _pin_nets(nets), _wired_pins(sats))
    return symbol_rect(lib[ref], rotation, net_map, include_properties)


def _facing_rotation(own_pin: dict, toward: Tuple[int, int]) -> Optional[int]:
    """Rotation that makes ``own_pin`` point outward along ``toward``."""
    for rot in ROTATIONS:
        if pin_outward(rot, own_pin) == toward:
            return rot
    return None


def _validate(
    placed: Dict[str, Placed],
    order: List[Satellite],
    demoted: Set[str],
    rects_for: Callable[[Set[Tuple[str, str]]], Dict[str, Rect]],
) -> None:
    """Demote members until no two placed rects collide under the final wiring.

    Each pass removes the most recently placed satellite involved in a
    collision (the hub is never removed) plus any chain members left without
    an anchor, so the loop terminates and is deterministic. Placement already
    accounts for unplaced satellites' labels, so this is a safety net.
    """
    while True:
        rects = rects_for(_wired_pins(order))
        rank = {s.ref: i for i, s in enumerate(order)}
        colliding = {
            max(a, b, key=lambda r: rank.get(r, -1))
            for a, b in itertools.combinations(sorted(rects), 2)
            if rects[a].intersects(rects[b], CLEARANCE)
        }
        if not colliding:
            return
        victim = max(colliding, key=lambda r: rank[r])
        logger.warning("Satellite %s overlaps after final wiring; demoted", victim)
        drop = {victim}
        for sat in order[rank[victim] + 1 :]:
            if sat.kind != "power" and sat.anchor.ref in drop:
                drop.add(sat.ref)
        order[:] = [s for s in order if s.ref not in drop]
        for ref in drop:
            del placed[ref]
        demoted.update(drop)


def layout_group(
    group: Group, lib: Dict[str, dict], nets: List[NetInfo]
) -> GroupLayout:
    """Compute member positions and rotations relative to the hub.

    Args:
        group: Hub and satellites (stubs, power, chains in that order).
        lib: ``SymbolLibCache`` symbol data per reference.
        nets: All nets of the sheet, used to size pin labels.

    Returns:
        The layout; satellites that could not be placed are in ``demoted``.
    """
    pin_nets = _pin_nets(nets)
    rect_cache: Dict[Tuple[str, int, FrozenSet[str]], Rect] = {}

    def rect(ref: str, rotation: int, wired: Set[Tuple[str, str]]) -> Rect:
        """Collision rect of ``ref`` (at its origin) for a given wired set."""
        own = frozenset(pin for r, pin in wired if r == ref)
        key = (ref, rotation, own)
        if key not in rect_cache:
            net_map = _pin_net_map(ref, lib[ref], pin_nets, wired)
            rect_cache[key] = symbol_rect(lib[ref], rotation, net_map, False)
        return rect_cache[key]

    hub = group.hub
    placed: Dict[str, Placed] = {hub: Placed(hub, 0.0, 0.0, 0)}
    order: List[Satellite] = []  # placed satellites in placement order
    demoted: Set[str] = set()
    power_index = 0
    power_y: Optional[float] = None  # shared origin y of the power row

    def placed_rects(wired: Set[Tuple[str, str]]) -> Dict[str, Rect]:
        return {
            ref: rect(ref, p.rotation, wired).translated(p.x, p.y)
            for ref, p in placed.items()
        }

    def free(candidate: Rect, wired: Set[Tuple[str, str]]) -> bool:
        # Only placed satellites count as wired, so a pin whose satellite is
        # not (yet) placed keeps its label; rects only shrink as wires are
        # added, which keeps earlier checks valid.
        others = placed_rects(wired).values()
        return not any(candidate.intersects(r, CLEARANCE) for r in others)

    for sat in group.satellites:
        if sat.kind == "power":
            wired = _wired_pins(order)
            if power_y is None:
                hub_net_map = _pin_net_map(hub, lib[hub], pin_nets, wired)
                hub_full = symbol_rect(lib[hub], 0, hub_net_map, True)
                current = placed_rects(wired).values()
                top = max(hub_full.y2, *(r.y2 for r in current)) + POWER_ROW_GAP
                lowest = min(
                    rect(s.ref, 0, wired).y1
                    for s in group.satellites
                    if s.kind == "power"
                )
                # round up so no top edge rises above the row line
                power_y = snap(math.ceil(round((top - lowest) / GRID, 6)) * GRID)
                row_x = hub_full.x1
            local = rect(sat.ref, 0, wired)
            x = snap(row_x - local.x1 + power_index * POWER_PITCH)
            y = power_y
            power_index += 1
            if free(local.translated(x, y), wired):
                placed[sat.ref] = Placed(sat.ref, x, y, 0)
                order.append(sat)
            else:
                logger.debug("Power satellite %s collides; demoted", sat.ref)
                demoted.add(sat.ref)
            continue

        anchor = placed.get(sat.anchor.ref)
        if anchor is None:
            logger.debug("Anchor %s of %s not placed; demoted", sat.anchor.ref, sat.ref)
            demoted.add(sat.ref)
            continue
        anchor_pin = _lib_pin(lib[anchor.ref], sat.anchor.pin)
        ax, ay = pin_position(anchor.x, anchor.y, anchor.rotation, anchor_pin)
        ox, oy = pin_outward(anchor.rotation, anchor_pin)
        own_pin = _lib_pin(lib[sat.ref], sat.own_pin)
        rot = _facing_rotation(own_pin, (-ox, -oy))
        if rot is None:
            logger.debug("No rotation faces %s toward its anchor; demoted", sat.ref)
            demoted.add(sat.ref)
            continue
        wired = _wired_pins(order + [sat])
        px, py = pin_position(0.0, 0.0, rot, own_pin)
        for stub in STUB_LENGTHS:
            x = snap(ax + ox * stub - px)
            y = snap(ay + oy * stub - py)
            if free(rect(sat.ref, rot, wired).translated(x, y), wired):
                placed[sat.ref] = Placed(sat.ref, x, y, rot)
                order.append(sat)
                break
        else:
            logger.debug("Satellite %s collides at every stub length; demoted", sat.ref)
            demoted.add(sat.ref)

    _validate(placed, order, demoted, lambda w: placed_rects(w))

    final_wired = _wired_pins(order)
    bbox: Optional[Rect] = None
    for ref, p in placed.items():
        net_map = _pin_net_map(ref, lib[ref], pin_nets, final_wired)
        r = symbol_rect(lib[ref], p.rotation, net_map, True).translated(p.x, p.y)
        bbox = r if bbox is None else bbox.union(r)
    assert bbox is not None  # the hub is always placed
    logger.debug(
        "Laid out group %s: %d placed, %d demoted",
        hub,
        len(placed),
        len(demoted),
    )
    return GroupLayout(hub, placed, bbox, demoted)


def translate(layout: GroupLayout, dx: float, dy: float) -> GroupLayout:
    """Return a copy of ``layout`` shifted by (dx, dy) snapped to 2.54 mm.

    Snapping keeps every pin endpoint of the group on the 1.27 mm grid.
    """
    dx, dy = snap(dx, TRANSLATE_GRID), snap(dy, TRANSLATE_GRID)
    placed = {
        ref: replace(p, x=round(p.x + dx, 4), y=round(p.y + dy, 4))
        for ref, p in layout.placed.items()
    }
    return GroupLayout(
        layout.hub, placed, layout.bbox.translated(dx, dy), set(layout.demoted)
    )
