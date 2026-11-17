"""Infer hub-and-passive groups for local wiring.

A hub is a component with three or more pins; a satellite is a two-pin
component. Satellites attach to a hub either as a stub (directly on a hub
pin), as a power satellite (only power nets shared with the hub) or as a
chain member (hanging off another satellite's free pin). The function is pure:
it consumes net connectivity and returns a deterministic grouping.
"""

import logging
from collections import deque
from dataclasses import dataclass
from typing import Literal

logger = logging.getLogger(__name__)

HUB_MIN_PINS = 3
SATELLITE_PINS = 2


@dataclass(frozen=True)
class PinRef:
    """A component pin identified by reference and pin number."""

    ref: str
    pin: str


@dataclass(frozen=True)
class NetInfo:
    """A net with its name, power flag and connected pins."""

    name: str
    is_power: bool
    pins: tuple[PinRef, ...]


@dataclass
class Satellite:
    """A two-pin component attached to a group."""

    ref: str
    kind: Literal["stub", "chain", "power"]
    own_pin: str  # satellite pin facing the anchor
    anchor: PinRef  # hub pin (stub/power) or other satellite's free pin (chain)
    net: str  # net joining own_pin and anchor


@dataclass
class Group:
    """A hub and its satellites in attachment order."""

    hub: str
    satellites: list[Satellite]


def pin_sort_key(pin: str) -> tuple[int, int, str]:
    """Sort key for pin numbers: digit strings numerically, then other strings."""
    if pin.isdigit():
        return (0, int(pin), pin)
    return (1, 0, pin)


def infer_groups(
    pin_counts: dict[str, int], nets: list[NetInfo], excluded: set[str]
) -> tuple[list[Group], set[str]]:
    """Infer hub groups.

    Args:
        pin_counts: Distinct pin count per component reference.
        nets: All nets with their pins.
        excluded: References that must stay ungrouped (multi-unit, no pin data).

    Returns:
        (groups sorted by hub ref, set of ungrouped references).
    """
    eligible = {r: n for r, n in pin_counts.items() if r not in excluded}
    hubs = sorted(r for r, n in eligible.items() if n >= HUB_MIN_PINS)
    sats = sorted(r for r, n in eligible.items() if n == SATELLITE_PINS)
    hub_set, sat_set = set(hubs), set(sats)

    # ref -> list of (net, pin) in input order, for hubs and satellites only
    ref_nets: dict[str, list[tuple[NetInfo, str]]] = {}
    for net in nets:
        for p in net.pins:
            if p.ref in hub_set or p.ref in sat_set:
                ref_nets.setdefault(p.ref, []).append((net, p.pin))

    def shared(sat: str, hub: str, power: bool) -> dict[str, list[tuple[str, str]]]:
        """Nets of the given class shared by sat and hub: name -> [(sat_pin, hub_pin)]."""
        hub_pins: dict[str, list[str]] = {}
        for net, pin in ref_nets.get(hub, []):
            if net.is_power == power:
                hub_pins.setdefault(net.name, []).append(pin)
        out: dict[str, list[tuple[str, str]]] = {}
        for net, spin in ref_nets.get(sat, []):
            if net.is_power == power and net.name in hub_pins:
                out.setdefault(net.name, []).extend(
                    (spin, hpin) for hpin in hub_pins[net.name]
                )
        return out

    # Choose a hub per satellite.
    signal_cands: dict[str, dict[str, list[tuple[str, str, str]]]] = {}
    power_sats: dict[str, list[Satellite]] = {}
    hub_contact: set[str] = set()
    for sat in sats:
        best_hub, best_kind, best_count = None, "", 0
        for kind, power in (("stub", False), ("power", True)):
            for hub in hubs:
                count = len(shared(sat, hub, power))
                if count > best_count:  # ascending hub order keeps lowest on ties
                    best_hub, best_kind, best_count = hub, kind, count
            if best_hub is not None:
                break
        if best_hub is None:
            continue
        hub_contact.add(sat)
        if best_kind == "stub":
            cands = [
                (hpin, spin, name)
                for name, pairs in shared(sat, best_hub, False).items()
                for spin, hpin in pairs
            ]
            signal_cands.setdefault(best_hub, {})[sat] = cands
        else:
            options = [
                (pin_sort_key(hpin), hpin, spin, name)
                for name, pairs in shared(sat, best_hub, True).items()
                for spin, hpin in pairs
            ]
            _, hpin, spin, name = min(options)
            power_sats.setdefault(best_hub, []).append(
                Satellite(sat, "power", spin, PinRef(best_hub, hpin), name)
            )

    # Build groups: stubs, then power, then chains.
    groups: list[Group] = []
    assigned: set[str] = set()
    chain_pool = sat_set - hub_contact
    for hub in hubs:
        cands_by_sat = signal_cands.get(hub, {})
        order = sorted(
            cands_by_sat, key=lambda s: (len({c[0] for c in cands_by_sat[s]}), s)
        )
        taken: set[str] = set()
        members: list[Satellite] = []
        for sat in order:
            free = [c for c in cands_by_sat[sat] if c[0] not in taken]
            if not free:
                logger.debug("No free hub pin on %s for %s; left ungrouped", hub, sat)
                continue
            hpin, spin, name = min(
                free, key=lambda c: (pin_sort_key(c[0]), pin_sort_key(c[1]))
            )
            taken.add(hpin)
            members.append(Satellite(sat, "stub", spin, PinRef(hub, hpin), name))
        members.extend(sorted(power_sats.get(hub, []), key=lambda s: s.ref))
        if not members:
            continue
        assigned.update(m.ref for m in members)
        group = Group(hub, members)
        _extend_chains(group, ref_nets, chain_pool, assigned)
        groups.append(group)

    known = set(pin_counts) | excluded | {p.ref for n in nets for p in n.pins}
    ungrouped = known - assigned - {g.hub for g in groups}
    logger.info(
        "Inferred %d local-wiring groups, %d ungrouped", len(groups), len(ungrouped)
    )
    return groups, ungrouped


def _extend_chains(
    group: Group,
    ref_nets: dict[str, list[tuple[NetInfo, str]]],
    pool: set[str],
    assigned: set[str],
) -> None:
    """BFS from group members over signal nets to satellites with no hub contact."""
    queue = deque(group.satellites)
    used_free: set[tuple[str, str]] = set()
    while queue:
        parent = queue.popleft()
        if parent.kind == "power":
            continue
        free_pins = sorted(
            {pin for _, pin in ref_nets.get(parent.ref, []) if pin != parent.own_pin},
            key=pin_sort_key,
        )
        for free in free_pins:
            if (parent.ref, free) in used_free:
                continue
            for net, pin in ref_nets.get(parent.ref, []):
                if pin != free or net.is_power:
                    continue
                kids = sorted(
                    p.ref
                    for p in net.pins
                    if p.ref in pool and p.ref not in assigned and p.ref != parent.ref
                )
                if not kids:
                    continue
                kid = kids[0]
                own = min((p.pin for p in net.pins if p.ref == kid), key=pin_sort_key)
                child = Satellite(kid, "chain", own, PinRef(parent.ref, free), net.name)
                group.satellites.append(child)
                assigned.add(kid)
                used_free.add((parent.ref, free))
                queue.append(child)
                break
