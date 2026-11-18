"""Orchestrate local wiring for one sheet: groups, layouts, placement, routing.

``SchematicWriter`` calls these functions when ``draw_wires`` is set. They are
pure apart from logging: the writer supplies symbol data, net connectivity and
the text-flow centers, and applies the returned positions, wires and labels.
"""

import logging
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from .groups import Group, NetInfo, PinRef, infer_groups
from .layout import GroupLayout, layout_group, translate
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


def wired_pin_set(routed: List[RoutedGroup]) -> Set[Tuple[str, str]]:
    """All (ref, pin number) pairs connected by wires on the sheet."""
    return {(p.ref, p.pin) for r in routed for p in r.wiring.wired_pins}


__all__ = [
    "GROUP_PREFIX",
    "PlannedGroup",
    "RoutedGroup",
    "build_net_infos",
    "center_layout",
    "group_key",
    "label_predicate",
    "pin_count",
    "plan_groups",
    "route_groups",
    "wired_pin_set",
]
