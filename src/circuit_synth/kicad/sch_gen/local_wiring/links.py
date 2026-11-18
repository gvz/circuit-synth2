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

This module is the detection half only: `find_links` is pure set logic
over nets, placement items and pin counts. It returns candidate `Link`s;
it draws no geometry and reserves no routing decision.
"""

import logging
from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, List, Set

from .geometry import Rect
from .groups import HUB_MIN_PINS, NetInfo, PinRef, pin_sort_key

logger = logging.getLogger(__name__)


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

        # Endpoint pin-count floor: HUB_MIN_PINS for now. A later task
        # relaxes this to SATELLITE_PINS so two-pin passives qualify too;
        # that change is this one line.
        if (
            pin_counts.get(p1.ref, 0) < HUB_MIN_PINS
            or pin_counts.get(p2.ref, 0) < HUB_MIN_PINS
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
