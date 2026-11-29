"""Place a local-wiring group's members relative to its hub.

The hub sits at (0, 0) with rotation 0. Each stub satellite is rotated so the
pin it shares with the hub faces that hub pin and is placed in line with it,
so the connection becomes one straight wire. Chain members continue in line
from the free pin of the satellite they hang off. Power-only satellites go in
a row below the hub. A candidate that would overlap an already placed member
is retried with a longer stub. A stub satellite on a hub pin that still
collides becomes a fan-out candidate: it is placed in a column beyond the
hub side's free edge and joined by a precomputed path (``GroupLayout.fan``).
Any other colliding candidate, and a fan-out candidate with no slot, is
demoted (left ungrouped).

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
from typing import (
    Callable,
    Collection,
    Dict,
    FrozenSet,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
)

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

Point = Tuple[float, float]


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
    # wire path per fan-out satellite, from the hub pin to the satellite's pin
    fan: Dict[str, Tuple[Point, ...]] = field(default_factory=dict)


def _lib_pin(lib_data: dict, number: str) -> dict:
    """Return the library pin with ``number`` (``KeyError`` if missing)."""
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
    """Net name per (ref, pin) over all nets."""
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


def fan_cap(net: str, nets: List[NetInfo]) -> float:
    """Longest fan wire allowed for a satellite on ``net``.

    A net with exactly two pins in ``nets`` gets ``FAN_MAX_LENGTH_SOLE``;
    every other net gets ``FAN_MAX_LENGTH``.
    """
    from .fanout import FAN_MAX_LENGTH, FAN_MAX_LENGTH_SOLE

    for info in nets:
        if info.name == net:
            return FAN_MAX_LENGTH_SOLE if len(info.pins) == 2 else FAN_MAX_LENGTH
    return FAN_MAX_LENGTH


def _facing_rotation(own_pin: dict, toward: Tuple[int, int]) -> Optional[int]:
    """Rotation that makes ``own_pin`` point outward along ``toward``."""
    for rot in ROTATIONS:
        if pin_outward(rot, own_pin) == toward:
            return rot
    return None


def _outer_edge(rects: Sequence[Rect], outward: Tuple[int, int]) -> float:
    """Furthest extent of ``rects`` along ``outward``, on the outward axis."""
    ox, oy = outward
    if ox < 0:
        return min(r.x1 for r in rects)
    if ox > 0:
        return max(r.x2 for r in rects)
    if oy < 0:
        return min(r.y1 for r in rects)
    return max(r.y2 for r in rects)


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


def _is_ground_net(net_name: str) -> bool:
    """Return True if a power net name represents ground / negative return."""
    upper = net_name.upper()
    return any(tok in upper for tok in ("GND", "VSS", "VEE"))


def _shunt_power_vdir(
    sat: Satellite,
    group: Group,
    lib: Dict[str, dict],
    nets: List[NetInfo],
) -> Optional[Tuple[dict, int]]:
    """Return ``(free_pin, vdir)`` if ``sat`` is a leaf 2-pin shunt to power.

    ``vdir`` is ``+1`` (down) for ground/return rails and ``-1`` (up) for
    positive supply rails. Returns ``None`` when ``sat`` has chained children
    or its free pin is not on a power net.
    """
    if any(other.kind == "chain" and other.anchor.ref == sat.ref for other in group.satellites):
        return None
    pins = lib[sat.ref].get("pins", [])
    if len(pins) != 2:
        return None
    free_pins = [p for p in pins if str(p.get("number")) != sat.own_pin]
    if len(free_pins) != 1:
        return None
    free_pin = free_pins[0]
    free_num = str(free_pin.get("number"))
    for net in nets:
        if not net.is_power:
            continue
        if any(p.ref == sat.ref and p.pin == free_num for p in net.pins):
            return free_pin, (1 if _is_ground_net(net.name) else -1)
    return None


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
    fan_candidates: List[Tuple[Satellite, int]] = []  # (satellite, rotation)
    power_index = 0
    power_y: Optional[float] = None  # shared origin y of the power row

    def placed_rects(wired: Set[Tuple[str, str]]) -> Dict[str, Rect]:
        """Collision rects of all placed members, in layout coordinates."""
        return {
            ref: rect(ref, p.rotation, wired).translated(p.x, p.y)
            for ref, p in placed.items()
        }

    def free(candidate: Rect, wired: Set[Tuple[str, str]]) -> bool:
        """True if ``candidate`` keeps clearance from every placed rect."""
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

        # Human EE convention: 2-pin decoupling caps and pull-up/pull-down
        # resistors hanging off horizontal pins stand vertically (GND down,
        # positive rails up) with their signal pin right on the horizontal
        # rail (zero bends, collinear pins, aligned GND rail).
        placed_vertical = False
        if ox != 0 and oy == 0:
            shunt = _shunt_power_vdir(sat, group, lib, nets)
            if shunt is not None:
                free_pin, vdir = shunt
                vrot = _facing_rotation(free_pin, (0, vdir))
                if vrot is not None and pin_outward(vrot, own_pin) == (0, -vdir):
                    vpx, vpy = pin_position(0.0, 0.0, vrot, own_pin)
                    rects_now = placed_rects(wired)
                    hstubs: List[float] = [5.08, 7.62, 12.7]
                    anchor_rect = rects_now.get(anchor.ref)
                    if anchor_rect is not None:
                        sat_local = rect(sat.ref, vrot, wired)
                        lead_pad = -sat_local.x1 if ox > 0 else sat_local.x2
                        anchor_edge = anchor_rect.x2 if ox > 0 else anchor_rect.x1
                        edge_dist = (anchor_edge - ax) * ox
                        if edge_dist + CLEARANCE + lead_pad > hstubs[-1]:
                            clear_stub = snap(
                                math.ceil(
                                    (edge_dist + CLEARANCE + lead_pad) / 2.54 - 1e-9
                                )
                                * 2.54
                            )
                            if clear_stub <= 38.1:
                                hstubs.append(clear_stub)
                    for hstub in hstubs:
                        own_x = snap(ax + ox * hstub)
                        own_y = ay
                        vx = snap(own_x - vpx)
                        vy = snap(own_y - vpy)
                        cand_rect = rect(sat.ref, vrot, wired).translated(vx, vy)
                        if not free(cand_rect, wired):
                            continue
                        # Ensure the horizontal rail leg clears other placed members
                        rail_rect = Rect(
                            min(ax, own_x), ay - 0.1, max(ax, own_x), ay + 0.1
                        )
                        if any(
                            rail_rect.intersects(r, CLEARANCE)
                            for ref_k, r in rects_now.items()
                            if ref_k != anchor.ref
                        ):
                            continue
                        placed[sat.ref] = Placed(sat.ref, vx, vy, vrot)
                        order.append(sat)
                        placed_vertical = True
                        break

        if placed_vertical:
            continue

        px, py = pin_position(0.0, 0.0, rot, own_pin)
        for stub in STUB_LENGTHS:
            x = snap(ax + ox * stub - px)
            y = snap(ay + oy * stub - py)
            if free(rect(sat.ref, rot, wired).translated(x, y), wired):
                placed[sat.ref] = Placed(sat.ref, x, y, rot)
                order.append(sat)
                break
        else:
            if sat.kind == "stub" and sat.anchor.ref == hub:
                logger.debug(
                    "Satellite %s collides at every stub length; fan-out candidate",
                    sat.ref,
                )
                fan_candidates.append((sat, rot))
            else:
                logger.debug(
                    "Satellite %s collides at every stub length; demoted", sat.ref
                )
                demoted.add(sat.ref)

    fan: Dict[str, Tuple[Point, ...]] = {}

    def place_fans() -> None:
        """Place the fan-out candidates, one fan per hub side.

        A side's free edge is the furthest outward extent of every placed
        rect, the hub's sized with all still pending candidates counted as
        wired. If ``allocate_fan`` gives a candidate no slot, that candidate
        is dropped and the side is allocated again, since its hub label
        comes back and may move the edge.
        """
        from .fanout import allocate_fan, allocate_fan_bidirectional

        alive = [sat for sat, _ in fan_candidates]
        sides: Dict[Tuple[int, int], List[Tuple[Satellite, int]]] = {}
        for sat, rot in fan_candidates:
            side = pin_outward(0, _lib_pin(lib[hub], sat.anchor.pin))
            sides.setdefault(side, []).append((sat, rot))
        for side in sorted(sides):
            cands = sides[side]
            on_x = side[0] != 0
            sign = side[0] if on_x else side[1]
            while True:
                wired = _wired_pins(order + alive)
                edge = _outer_edge(list(placed_rects(wired).values()), side)
                points = [
                    pin_position(0.0, 0.0, 0, _lib_pin(lib[hub], s.anchor.pin))
                    for s, _ in cands
                ]
                cand_rects = [rect(s.ref, rot, wired) for s, rot in cands]
                sizes = [r.height if on_x else r.width for r in cand_rects]
                caps = [fan_cap(s.net, nets) for s, _ in cands]
                slots = allocate_fan(points, sizes, side, edge, caps)
                dropped = [c for c, slot in zip(cands, slots) if slot is None]
                if dropped and len(points) >= 2:
                    cross_vals = [p[1] if on_x else p[0] for p in points]
                    if max(cross_vals) - min(cross_vals) >= 80.0:
                        bi_slots = allocate_fan_bidirectional(
                            points, sizes, side, edge, caps
                        )
                        if sum(s is not None for s in bi_slots) > sum(
                            s is not None for s in slots
                        ):
                            slots = bi_slots
                            dropped = [
                                c for c, slot in zip(cands, slots) if slot is None
                            ]
                if not dropped:
                    break
                for sat, _ in dropped:
                    logger.debug("Fan-out has no slot for %s; demoted", sat.ref)
                    demoted.add(sat.ref)
                    alive.remove(sat)
                cands = [c for c, slot in zip(cands, slots) if slot is not None]
                if not cands:
                    break
            for (sat, rot), slot in zip(cands, slots):
                assert slot is not None
                wired = _wired_pins(order + alive)
                own_pin = _lib_pin(lib[sat.ref], sat.own_pin)
                px, py = pin_position(0.0, 0.0, rot, own_pin)
                x = snap(slot.pin_point[0] - px)
                y = snap(slot.pin_point[1] - py)
                sat_r = rect(sat.ref, rot, wired)
                if free(sat_r.translated(x, y), wired):
                    placed[sat.ref] = Placed(sat.ref, x, y, rot)
                    order.append(sat)
                    fan[sat.ref] = slot.path
                else:
                    # Straight (0-lane) fan slots land at edge + CLEARANCE, which
                    # can collide when sat's collision rect extends inward past
                    # own_pin (e.g. pin-label/padding overhang). Shift outward by
                    # the overhang if it stays within the satellite's length cap.
                    if on_x:
                        overhang = (px - sat_r.x1) if sign > 0 else (sat_r.x2 - px)
                    else:
                        overhang = (py - sat_r.y1) if sign > 0 else (sat_r.y2 - py)
                    extra = (
                        math.ceil(max(overhang, 0.0) / GRID - 1e-9) * GRID
                        if overhang > 1e-6
                        else 0.0
                    )
                    placed_ext = False
                    if extra > 0.0:
                        new_pt = (
                            (snap(slot.pin_point[0] + sign * extra), slot.pin_point[1])
                            if on_x
                            else (slot.pin_point[0], snap(slot.pin_point[1] + sign * extra))
                        )
                        new_path = slot.path[:-1] + (new_pt,)
                        new_len = sum(
                            abs(b[0] - a[0]) + abs(b[1] - a[1])
                            for a, b in zip(new_path[:-1], new_path[1:])
                        )
                        nx = snap(new_pt[0] - px)
                        ny = snap(new_pt[1] - py)
                        if (
                            new_len <= fan_cap(sat.net, nets) + 1e-6
                            and free(sat_r.translated(nx, ny), wired)
                        ):
                            placed[sat.ref] = Placed(sat.ref, nx, ny, rot)
                            order.append(sat)
                            fan[sat.ref] = new_path
                            placed_ext = True
                    if not placed_ext:
                        logger.debug("Fan-out slot of %s collides; demoted", sat.ref)
                        demoted.add(sat.ref)
                        alive.remove(sat)
        logger.info(
            "Fan-out placed %d of %d satellites on %s",
            len(fan),
            len(fan_candidates),
            hub,
        )

    if fan_candidates:
        place_fans()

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
    for ref in list(fan):
        if ref not in placed:  # removed by _validate
            del fan[ref]
    return GroupLayout(hub, placed, bbox, demoted, fan)


def translate(layout: GroupLayout, dx: float, dy: float) -> GroupLayout:
    """Return a copy of ``layout`` shifted by (dx, dy) snapped to 2.54 mm.

    Snapping keeps every pin endpoint of the group on the 1.27 mm grid.
    """
    dx, dy = snap(dx, TRANSLATE_GRID), snap(dy, TRANSLATE_GRID)
    placed = {
        ref: replace(p, x=round(p.x + dx, 4), y=round(p.y + dy, 4))
        for ref, p in layout.placed.items()
    }
    fan = {
        ref: tuple((round(x + dx, 4), round(y + dy, 4)) for x, y in path)
        for ref, path in layout.fan.items()
    }
    return GroupLayout(
        layout.hub,
        placed,
        layout.bbox.translated(dx, dy),
        set(layout.demoted),
        fan,
    )
