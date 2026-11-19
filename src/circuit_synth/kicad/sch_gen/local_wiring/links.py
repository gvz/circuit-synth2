"""Detect sheet-scope link candidates.

A *link* is a signal net whose two pins sit in two different placement
items on the sheet (a group, a standalone component, or a child sheet),
wired across the open sheet instead of labelled. Detection runs after
group placement and routing has already happened: it needs to know which
pins the group pass already wired (`wired`) and which nets it already
owns (`routed_nets`), plus which placement item each component landed in
(`items`). None of that is available to `groups.py`'s pure net-inference
pass, which only sees connectivity, not layout or routing outcome. That is
why link detection is a separate module and does not touch `groups.py`.

Detection (`find_links`) is pure set logic over nets, placement items and
pin counts; it draws no geometry. Routing (`route_links`) then wires each
candidate as a straight *escape* stub out of each pin plus a *trunk*
between the two escape points: a straight run or a single bend where one
fits, and otherwise a three-segment path around an item in the way. That
needs no autorouter because `place_with_text_flow` leaves 15 mm between
item cells: the space between items is empty but for other links. Every
candidate segment is collision-checked, a wire may only enter the keepout
of the item its own pin sits in (the space the suppressed label would have
taken), and anything not provably clear falls back to a net label.

An endpoint needs at least `SATELLITE_PINS` (2) pins: the floor exists
only to exclude refs with no usable pin geometry (multi-unit components,
or components whose symbol pin data could not be loaded), not to exclude
two-pin passives as endpoints. What keeps a group's own internal nets out
of link detection is the "two different items" rule, not a higher pin
floor: any pair of pins the group router already reached sits inside one
`LinkItem`'s `refs` and so never satisfies that check.
"""

import logging
import math
from dataclasses import dataclass
from typing import Callable, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from .geometry import GRID, Rect, pin_outward, snap
from .groups import SATELLITE_PINS, NetInfo, PinRef, pin_sort_key
from .layout import CLEARANCE, _lib_pin
from .router import (
    LabelAnchor,
    Point,
    Router,
    WiringResult,
    junctions,
    path_length,
    paths,
    place_label,
    z_paths,
)

logger = logging.getLogger(__name__)

MAX_ESCAPE: float = 8 * GRID  # 10.16 mm from a pin to its escape point
MAX_LINK_LENGTH: float = 60.0  # mm, total Manhattan length of one link
_EPS: float = 1e-6


@dataclass(frozen=True)
class LinkItem:
    """One text-flow placement item: a group, standalone component, or sheet."""

    key: str  # GROUP_<hub> / <ref>_U<unit> / SHEET_<name>
    keepout: Rect  # sheet coordinates
    refs: FrozenSet[str]


@dataclass(frozen=True)
class Link:
    """A detected link candidate: a two-pin net spanning two placement items."""

    net: str
    a: PinRef
    b: PinRef


def cell_rect(cx: float, cy: float, width: float, height: float) -> Rect:
    """Return a rectangle of the given size centred on (cx, cy).

    Args:
        cx: Centre x in sheet coordinates.
        cy: Centre y in sheet coordinates.
        width: Rectangle width.
        height: Rectangle height.

    Returns:
        The centred rectangle.
    """
    return Rect(cx - width / 2, cy - height / 2, cx + width / 2, cy + height / 2)


def link_item(key: str, refs: Iterable[str], rects: Iterable[Rect]) -> LinkItem:
    """Build a `LinkItem` whose keepout is the union of its rectangles.

    Args:
        key: The item's text-flow key.
        refs: Component references the item contains (child sheets pass
            an empty iterable: they can never be a link endpoint).
        rects: One or more rectangles to union into the keepout (a group's
            member bboxes, or a standalone's symbol rect plus reserved
            cell).

    Returns:
        The assembled `LinkItem`.
    """
    rect_list = list(rects)
    keepout = rect_list[0]
    for rect in rect_list[1:]:
        keepout = keepout.union(rect)
    return LinkItem(key=key, keepout=keepout, refs=frozenset(refs))


def find_links(
    nets: List[NetInfo],
    items: Dict[str, LinkItem],
    pin_counts: Dict[str, int],
    wired: Set[PinRef],
    routed_nets: Set[str],
) -> List[Link]:
    """Find nets that are link candidates: two pins, two different items.

    Args:
        nets: All nets with their pins.
        items: Placement items by key, each with its member refs.
        pin_counts: Distinct pin count per component reference. A
            reference absent from this map (for example a multi-unit
            component, excluded by the caller because per-unit pin
            geometry is not computed here) is never a valid endpoint.
            A present reference qualifies once it has at least
            `SATELLITE_PINS` (2) pins: the floor exists only to exclude
            refs with unusable pin data, not to exclude two-pin passives.
        wired: Pins the group pass already wired. An endpoint already
            wired by group routing cannot also be a link endpoint.
        routed_nets: Net names the group pass already drew a wire on. A
            link must not reach back into a group's net to retry it.

    Returns:
        Link candidates, sorted by net name.
    """
    # ref -> the item keys that contain it; determinism requires sorting
    # both the outer and inner iteration since items/refs are dict/set.
    ref_items: Dict[str, List[str]] = {}
    for key in sorted(items):
        for ref in sorted(items[key].refs):
            ref_items.setdefault(ref, []).append(key)

    links: List[Link] = []
    for net in nets:
        if net.is_power:
            logger.debug("Net %s rejected: power net", net.name)
            continue
        if net.name in routed_nets:
            logger.debug("Net %s rejected: already has a group wire", net.name)
            continue
        if len(net.pins) != 2:
            logger.debug("Net %s rejected: does not have exactly two pins", net.name)
            continue

        p1, p2 = net.pins
        if p1 in wired or p2 in wired:
            logger.debug("Net %s rejected: an endpoint is already wired", net.name)
            continue

        # Endpoint pin-count floor: SATELLITE_PINS, not HUB_MIN_PINS. The
        # floor exists only to exclude refs with unusable pin data (absent
        # from pin_counts entirely); it is not what keeps a group's own
        # internal nets out of link detection -- the "two different items"
        # check below does that, since both of a group's pins sit inside
        # the same LinkItem's refs.
        if (
            pin_counts.get(p1.ref, 0) < SATELLITE_PINS
            or pin_counts.get(p2.ref, 0) < SATELLITE_PINS
        ):
            logger.debug(
                "Net %s rejected: an endpoint is below the pin-count floor", net.name
            )
            continue

        item1 = ref_items.get(p1.ref, [])
        item2 = ref_items.get(p2.ref, [])
        if len(item1) != 1 or len(item2) != 1:
            logger.debug(
                "Net %s rejected: an endpoint is not in exactly one item", net.name
            )
            continue

        if item1[0] == item2[0]:
            logger.debug(
                "Net %s rejected: both endpoints are in the same item", net.name
            )
            continue

        a, b = sorted((p1, p2), key=lambda p: (p.ref, pin_sort_key(p.pin)))
        links.append(Link(net.name, a, b))

    links.sort(key=lambda link: link.net)
    logger.info("Detected %d sheet-scope links", len(links))
    return links


def usable_area(paper_size: str) -> Rect:
    """Return the routable area of a sheet, the box text flow places items in.

    Args:
        paper_size: Sheet name, for example ``"A3"``.

    Returns:
        The sheet's usable area. An unknown name falls back to A4, the
        smallest sheet, so wiring stays inside whatever sheet is in use.
    """
    from circuit_synth.kicad.schematic.text_flow_placement import SHEET_SIZES

    sheets = {sheet.name: sheet for sheet in SHEET_SIZES}
    sheet = sheets.get(paper_size)
    if sheet is None:
        logger.warning(
            "Unknown paper size %s; using A4 as the routable area", paper_size
        )
        sheet = sheets["A4"]
    return Rect(sheet.min_x, sheet.min_y, sheet.max_x, sheet.max_y)


def escape(
    router: Router, pin: PinRef, item: LinkItem
) -> Optional[Tuple[Point, Point]]:
    """Return a pin's point and the point where its wire leaves its item.

    The escape point is the first grid point at least ``CLEARANCE`` beyond
    the item's keepout edge, straight out along the pin's outward direction.
    That first leg occupies the space the suppressed net label would have
    taken, which is why the caller exempts the item's own keepout for it.

    Args:
        router: Router holding the placement, so pin points and rotations.
        pin: The link endpoint.
        item: The placement item the pin's component sits in.

    Returns:
        ``(pin point, escape point)``, or ``None`` when the pin is not placed
        or leaving the item would take more than ``MAX_ESCAPE``.
    """
    point = router.pin_point.get(pin)
    member = router.placed.get(pin.ref)
    if point is None or member is None:
        logger.debug("Pin %s/%s is not placed; no escape", pin.ref, pin.pin)
        return None
    dx, dy = pin_outward(member.rotation, _lib_pin(router.lib[pin.ref], pin.pin))
    if dx:
        edge = item.keepout.x2 if dx > 0 else item.keepout.x1
        gap = (edge - point[0]) * dx
    else:
        edge = item.keepout.y2 if dy > 0 else item.keepout.y1
        gap = (edge - point[1]) * dy
    steps = math.ceil(round((max(gap, 0.0) + CLEARANCE) / GRID, 6))
    length = steps * GRID
    if length > MAX_ESCAPE + _EPS:
        logger.debug(
            "Pin %s/%s needs %.2f mm to leave %s; over MAX_ESCAPE",
            pin.ref,
            pin.pin,
            length,
            item.key,
        )
        return None
    return point, (snap(point[0] + dx * length), snap(point[1] + dy * length))


def _outside(edge: float, direction: int) -> float:
    """Return the first grid coordinate clear of a keepout edge.

    "Clear" is at least ``CLEARANCE + GRID`` beyond the edge: ``CLEARANCE``
    is the margin every wire keeps from an item, and the extra grid step
    makes sure the coordinate is strictly outside once it is rounded onto
    the grid.

    Args:
        edge: The keepout edge coordinate.
        direction: ``-1`` for a minimum edge (top or left), ``+1`` for a
            maximum edge (bottom or right).

    Returns:
        The grid coordinate ``direction`` of the edge.
    """
    steps = round((edge + direction * (CLEARANCE + GRID)) / GRID, 6)
    whole = math.ceil(steps) if direction > 0 else math.floor(steps)
    return round(whole * GRID, 4)


def _crossbars(keepouts: Tuple[Rect, Rect], esc_a: Point, esc_b: Point) -> List[float]:
    """Return the coordinates a link's three-segment trunk may turn on.

    The set is deliberately small and enumerable rather than a search: four
    coordinates just clear of each of the two owning items' keepout edges,
    which is where a path that goes *around* an item has to turn, plus the
    midpoint of the two escape points on each axis, which is the turn that
    splits the corridor evenly when nothing is in the way.

    Args:
        keepouts: The keepouts of the two items owning the link's pins.
        esc_a: First escape point.
        esc_b: Second escape point.

    Returns:
        The candidate coordinates, sorted and without duplicates.
    """
    values = {snap((esc_a[0] + esc_b[0]) / 2), snap((esc_a[1] + esc_b[1]) / 2)}
    for keepout in keepouts:
        values.add(_outside(keepout.y1, -1))
        values.add(_outside(keepout.y2, 1))
        values.add(_outside(keepout.x1, -1))
        values.add(_outside(keepout.x2, 1))
    return sorted(values)


def _try_trunk(
    router: Router,
    link: Link,
    ends: Tuple[Tuple[Point, Point], Tuple[Point, Point]],
    keys: Tuple[str, str],
    trunk: List[Point],
) -> bool:
    """Add one candidate trunk and its two escape legs, all or nothing.

    The candidate is tried as a whole polyline: pin, escape point, the
    trunk's bends, escape point, pin. Only the first leg may enter the first
    pin's item and only the last leg the second pin's; a trunk leg gets no
    exemption at all, however many bends it has. Legs are added one at a
    time so that each may join the previous one at their shared point, and a
    candidate that fails part way through is rolled back to where it
    started.

    Args:
        router: Router to add the wires to.
        link: The link being routed.
        ends: ``escape`` results for ``link.a`` and ``link.b``.
        keys: Item keys of ``link.a`` and ``link.b``, in that order.
        trunk: Polyline between the two escape points, ends included.

    Returns:
        True if the candidate was added in full.
    """
    (pin_a, _), (pin_b, _) = ends
    full = [pin_a, *trunk, pin_b]
    length = path_length(full)
    if length > MAX_LINK_LENGTH + _EPS:
        logger.debug(
            "Link %s path of %.2f mm is over MAX_LINK_LENGTH", link.net, length
        )
        return False
    exempt: List[Tuple[str, ...]] = [(keys[0],)]
    exempt += [()] * (len(full) - 3)  # the trunk legs
    exempt += [(keys[1],)]
    mark = len(router.segments)
    if all(
        router.try_path([p, q], link.net, allowed)
        for (p, q), allowed in zip(zip(full, full[1:]), exempt)
    ):
        logger.debug("Link %s routed in %.2f mm", link.net, length)
        return True
    del router.segments[mark:]  # a partly added candidate leaves nothing
    return False


def _try_link(
    router: Router,
    link: Link,
    ends: Tuple[Tuple[Point, Point], Tuple[Point, Point]],
    keys: Tuple[str, str],
    keepouts: Tuple[Rect, Rect],
) -> bool:
    """Add one link's wires, all or nothing.

    One-bend trunks are tried first, so a straight run or a single bend
    always wins when it is clear. Only when every one of those is rejected
    are three-segment trunks tried, which can leave the corridor between
    the two escape points and come back to it -- the shape needed when text
    flow has put both pins facing away from the gap between their items, so
    that every one-bend trunk has to re-cross a keepout it is not exempt
    from.

    Args:
        router: Router to add the wires to.
        link: The link being routed.
        ends: ``escape`` results for ``link.a`` and ``link.b``.
        keys: Item keys of ``link.a`` and ``link.b``, in that order.
        keepouts: Keepouts of those two items, in the same order.

    Returns:
        True if one candidate was added in full.
    """
    esc_a, esc_b = ends[0][1], ends[1][1]
    for trunk in paths(esc_a, esc_b):
        if _try_trunk(router, link, ends, keys, trunk):
            return True
    crossbars = _crossbars(keepouts, esc_a, esc_b)
    logger.debug("Link %s: no one-bend trunk fits; trying %s", link.net, crossbars)
    for trunk in z_paths(esc_a, esc_b, crossbars):
        if _try_trunk(router, link, ends, keys, trunk):
            return True
    return False


def _unwire(router: Router, net: str, start: int, routed: List[Link]) -> None:
    """Take back the wiring of one link net, leaving the router's own wires.

    Args:
        router: Router to remove the wires from.
        net: Net name to unwire.
        start: Index ``route_links`` found the router at; segments before it
            came from group routing and are never touched.
        routed: Links wired so far, to find the pins to unwire.
    """
    router.segments = router.segments[:start] + [
        seg for seg in router.segments[start:] if seg.net != net
    ]
    for link in routed:
        if link.net == net:
            router.wired.discard(link.a)
            router.wired.discard(link.b)


def route_links(
    router: Router,
    links: List[Link],
    items: Dict[str, LinkItem],
    needs_label: Callable[[str], bool],
) -> WiringResult:
    """Route sheet-scope links across the open sheet, in the order given.

    Each link is wired as a straight escape stub out of each of its two pins
    plus a trunk between the two escape points: a straight run or a single
    bend where one is clear, and otherwise a three-segment path that goes
    around an item sitting across the corridor. A link that cannot be wired
    in full changes nothing, so its pins fall back to labels as in label
    mode. The router may arrive pre-seeded with the group
    wires: only segments this call adds are returned, and a failed link
    leaves the segments it arrived with untouched.

    Args:
        router: Router over the whole sheet, with one keepout per item.
        links: Link candidates, in routing order (``find_links`` sorts them
            by net name, so an earlier net wins a contested corridor).
        items: Placement items by key.
        needs_label: Whether a net connects beyond these two pins (other
            pins on the sheet, parent or child sheets) and so still needs
            one label. A link whose label cannot be placed is not wired.

    Returns:
        The segments added, the junctions they imply, the pins wired and one
        label anchor per wired link net that needs a label.
    """
    owner = {ref: key for key in sorted(items) for ref in sorted(items[key].refs)}
    start = len(router.segments)
    routed: List[Link] = []
    for link in links:
        key_a = owner.get(link.a.ref)
        key_b = owner.get(link.b.ref)
        if key_a is None or key_b is None:
            logger.warning(
                "Link %s: an endpoint is in no placement item; left to labels",
                link.net,
            )
            continue
        end_a = escape(router, link.a, items[key_a])
        end_b = escape(router, link.b, items[key_b])
        if end_a is None or end_b is None:
            logger.warning(
                "Link %s: a pin cannot leave its item; left to labels", link.net
            )
            continue
        keepouts = (items[key_a].keepout, items[key_b].keepout)
        if not _try_link(router, link, (end_a, end_b), (key_a, key_b), keepouts):
            logger.warning("Link %s: no clear path; left to labels", link.net)
            continue
        router.wired.update((link.a, link.b))
        routed.append(link)

    labels: List[LabelAnchor] = []
    for net in list(dict.fromkeys(link.net for link in routed)):
        if not needs_label(net):
            continue
        found = place_label(router, net)
        if found is None:
            logger.info("No room for a label on %s; link left unwired", net)
            _unwire(router, net, start, routed)
            routed = [link for link in routed if link.net != net]
            continue
        stub, anchor = found
        router.segments.append(stub)
        labels.append(anchor)

    segments = router.segments[start:]
    result = WiringResult(
        segments,
        junctions(segments, set(router.pin_point.values())),
        set(router.wired),
        labels,
    )
    logger.info(
        "Routed %d of %d sheet-scope links: %d segments, %d junctions, %d labels",
        len(routed),
        len(links),
        len(segments),
        len(result.junctions),
        len(labels),
    )
    return result
