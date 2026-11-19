"""Orchestrate local wiring for one sheet: groups, layouts, placement, routing.

``SchematicWriter`` calls these functions when ``draw_wires`` is set. They are
pure apart from logging: the writer supplies symbol data, net connectivity and
the text-flow centers, and applies the returned positions, wires and labels.
"""

import logging
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from .geometry import Rect
from .groups import Group, NetInfo, PinRef, infer_groups
from .layout import GroupLayout, Placed, layout_group, translate
from .links import (
    Link,
    LinkItem,
    cell_rect,
    find_links,
    link_item,
    route_links,
    usable_area,
)
from .router import Router
from .wires import WiringResult, route_group

logger = logging.getLogger(__name__)

GROUP_PREFIX = "GROUP_"

# (net name, is power, [(component ref, pin identifier), ...])
NetConnections = Tuple[str, bool, Iterable[Tuple[str, str]]]
PinResolver = Callable[[List[dict], str], Optional[dict]]


@dataclass
class PlannedGroup:
    """One group with its layout (hub-relative until placed)."""

    group: Group
    layout: GroupLayout

    @property
    def key(self) -> str:
        """Text-flow item key standing for the whole group."""
        return group_key(self.group.hub)


@dataclass
class RoutedGroup:
    """A placed group and its wiring, in sheet coordinates."""

    group: Group
    layout: GroupLayout
    wiring: WiringResult


@dataclass
class RoutedLinks:
    """Sheet-scope links and their combined wiring, in sheet coordinates."""

    links: List[Link]
    wiring: WiringResult


def group_key(hub: str) -> str:
    """Return the text-flow item key for the group seeded by ``hub``."""
    return f"{GROUP_PREFIX}{hub}"


def pin_count(lib_data: dict) -> int:
    """Number of distinct pin numbers in a symbol's library data."""
    return len({str(p.get("number")) for p in lib_data.get("pins", [])})


def build_net_infos(
    nets: Iterable[NetConnections],
    lib: Dict[str, dict],
    resolve_pin: PinResolver,
) -> List[NetInfo]:
    """Turn writer nets into ``NetInfo`` with pins mapped to pin numbers.

    Connections to references without library data, or whose pin identifier
    does not resolve, are dropped (the writer cannot label them either).

    Args:
        nets: (name, is_power, connections) per net of the sheet.
        lib: Symbol library data per component reference on this sheet.
        resolve_pin: Finds a pin dict by identifier (number, name or id).
    """
    out: List[NetInfo] = []
    for name, is_power, connections in nets:
        pins: List[PinRef] = []
        for ref, identifier in connections:
            data = lib.get(ref)
            if not data:
                continue
            pin = resolve_pin(data.get("pins", []), str(identifier))
            if pin is None:
                continue
            key = PinRef(ref, str(pin.get("number")))
            if key not in pins:
                pins.append(key)
        out.append(NetInfo(name, bool(is_power), tuple(pins)))
    return out


def plan_groups(
    lib: Dict[str, Optional[dict]], excluded: Set[str], nets: List[NetInfo]
) -> List[PlannedGroup]:
    """Infer groups and lay each one out around its hub.

    Args:
        lib: Symbol library data per reference (``None`` or no pins: excluded).
        excluded: References that must stay ungrouped (e.g. multi-unit).
        nets: Nets of the sheet from ``build_net_infos``.

    Returns:
        Planned groups sorted by hub reference.
    """
    excluded = set(excluded)
    pin_counts: Dict[str, int] = {}
    usable: Dict[str, dict] = {}
    for ref, data in lib.items():
        if not data or not data.get("pins"):
            excluded.add(ref)
            continue
        if ref in excluded:
            continue
        pin_counts[ref] = pin_count(data)
        usable[ref] = data
    groups, ungrouped = infer_groups(pin_counts, nets, excluded)
    planned = [PlannedGroup(g, layout_group(g, usable, nets)) for g in groups]
    logger.info(
        "Planned %d local-wiring groups (%d ungrouped refs)",
        len(planned),
        len(ungrouped),
    )
    return planned


def center_layout(layout: GroupLayout, cx: float, cy: float) -> GroupLayout:
    """Translate ``layout`` so its bbox center lands on (cx, cy), snapped to 2.54 mm."""
    bx, by = layout.bbox.center
    return translate(layout, cx - bx, cy - by)


def label_predicate(
    layout: GroupLayout, nets: List[NetInfo], shared_names: Set[str]
) -> Callable[[str], bool]:
    """Return ``needs_label`` for one placed group.

    A net needs a label when it leaves the sheet (``shared_names``) or has a
    pin on this sheet outside the group's placed members.
    """
    members = set(layout.placed)
    outside = {net.name for net in nets if any(p.ref not in members for p in net.pins)}
    return lambda name: name in shared_names or name in outside


def route_groups(
    placed: List[PlannedGroup],
    lib: Dict[str, dict],
    nets: List[NetInfo],
    shared_names: Set[str],
) -> List[RoutedGroup]:
    """Route every placed group (layouts already in sheet coordinates)."""
    routed: List[RoutedGroup] = []
    for pg in placed:
        needs_label = label_predicate(pg.layout, nets, shared_names)
        wiring = route_group(pg.layout, pg.group, lib, nets, needs_label)
        routed.append(RoutedGroup(pg.group, pg.layout, wiring))
        logger.info(
            "Group %s: %d wires, %d junctions, %d wired pins, %d labels",
            pg.group.hub,
            len(wiring.segments),
            len(wiring.junctions),
            len(wiring.wired_pins),
            len(wiring.labels),
        )
    return routed


def plan_links(
    items: Dict[str, LinkItem],
    nets: List[NetInfo],
    pin_counts: Dict[str, int],
    routed: List[RoutedGroup],
) -> List[Link]:
    """Find sheet-scope link candidates left over after group routing.

    Args:
        items: Placement items by key (groups, standalones, child sheets).
        nets: All nets of the sheet.
        pin_counts: Distinct pin count per component reference.
        routed: Groups already routed, so their wired pins and nets are
            excluded (a link must not retry a pin or net group routing
            already handled).

    Returns:
        Link candidates, sorted by net name.
    """
    wired = {p for r in routed for p in r.wiring.wired_pins}
    routed_nets = {s.net for r in routed for s in r.wiring.segments}
    return find_links(nets, items, pin_counts, wired, routed_nets)


def route_sheet_links(
    links: List[Link],
    items: Dict[str, LinkItem],
    placed: Dict[str, Placed],
    lib: Dict[str, dict],
    nets: List[NetInfo],
    area: Rect,
    routed: List[RoutedGroup],
    shared_names: Set[str],
) -> RoutedLinks:
    """Route sheet-scope links across the open sheet, around the groups.

    Builds one `Router` over the whole sheet, pre-seeded with every group's
    wires and label anchors so a link can neither cross nor land on one, but
    with an empty `wired` set: the group passes already recorded their own
    wired pins in their own `WiringResult`s, and `route_links` returns its
    `wired` wholesale, so seeding it here would corrupt that return value.

    Args:
        links: Link candidates from `plan_links`, in routing order.
        items: Placement items by key.
        placed: Every component's position on the sheet.
        lib: Symbol library data per component reference.
        nets: All nets of the sheet.
        area: The sheet's routable area (`usable_area`).
        routed: Groups already routed, whose wires and label anchors the
            new router is seeded with.
        shared_names: Net names that leave the sheet (parent/child sheets),
            so a wired link on one of them still needs a label.

    Returns:
        The links and their combined `WiringResult`.
    """
    keepouts = {key: item.keepout for key, item in items.items()}
    owner_of = {ref: key for key in sorted(items) for ref in sorted(items[key].refs)}
    extra_points: List[Tuple[Tuple[float, float], Optional[str]]] = [
        ((anchor.x, anchor.y), anchor.net)
        for r in routed
        for anchor in r.wiring.labels
    ]
    router = Router(
        placed,
        lib,
        nets,
        area,
        keepouts=keepouts,
        owner_of=owner_of,
        extra_points=extra_points,
    )
    for r in routed:
        router.segments.extend(r.wiring.segments)

    def needs_label(name: str) -> bool:
        return name in shared_names

    wiring = route_links(router, links, items, needs_label)
    logger.info(
        "Sheet links: %d wires, %d junctions, %d wired pins, %d labels",
        len(wiring.segments),
        len(wiring.junctions),
        len(wiring.wired_pins),
        len(wiring.labels),
    )
    return RoutedLinks(links, wiring)


def wired_pin_set(
    routed: List[RoutedGroup], links: Optional[RoutedLinks] = None
) -> Set[Tuple[str, str]]:
    """All (ref, pin number) pairs connected by wires on the sheet.

    Args:
        routed: Routed groups.
        links: Routed sheet-scope links, if the link pass has run.

    Returns:
        (ref, pin number) pairs wired by group routing, plus link routing
        when `links` is given.
    """
    pins = {(p.ref, p.pin) for r in routed for p in r.wiring.wired_pins}
    if links is not None:
        pins |= {(p.ref, p.pin) for p in links.wiring.wired_pins}
    return pins


__all__ = [
    "GROUP_PREFIX",
    "Link",
    "LinkItem",
    "PlannedGroup",
    "RoutedGroup",
    "RoutedLinks",
    "build_net_infos",
    "cell_rect",
    "center_layout",
    "group_key",
    "label_predicate",
    "link_item",
    "pin_count",
    "plan_groups",
    "plan_links",
    "route_groups",
    "route_sheet_links",
    "usable_area",
    "wired_pin_set",
]
