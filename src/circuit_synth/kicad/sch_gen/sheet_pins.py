"""Decide which nets cross the boundary between a parent sheet and a child sheet.

This is the single source of truth for hierarchical connectivity: the parent
uses it to choose sheet pins, and the child uses it (via ``bus_labels``) to
decide which buses need a vector hierarchical label.
"""

import logging
from typing import Any, Dict, Iterator, List, Tuple

logger = logging.getLogger(__name__)

# Signal names assumed to cross into a component-less hierarchical sheet.
_COMMON_HIERARCHICAL_SIGNALS = [
    "VCC",
    "GND",
    "VIN",
    "VOUT",
    "INPUT",
    "OUTPUT",
    "FILTERED",
    "PROCESSED",
    "V_MONITOR",
]


def _net_list(nets: Any) -> List[Any]:
    """Return nets as a list, given either a dict (by name) or an iterable."""
    return list(nets.values()) if isinstance(nets, dict) else list(nets)


def shared_net_names(
    parent: Any, child_info: Dict[str, Any], all_subcircuits: Dict[str, Any]
) -> List[str]:
    """Return the sorted, uncollapsed net names shared by ``parent`` and a child.

    Selection order (first non-empty strategy wins for the first three):

    1. Object identity between child and parent nets.
    2. Name match against the parent's nets (circuits loaded from JSON).
    3. If the parent has no nets: names that also appear in a sibling child.

    Then names from ``child_info["instance_nets"]`` are added, or, for a
    child with no components but its own children, names inferred from the
    parent's nets.

    Args:
        parent: Parent circuit (``.nets``, ``.child_instances``).
        child_info: One entry of ``parent.child_instances`` (``sub_name``).
        all_subcircuits: Circuits by name, containing the child and siblings.

    Returns:
        Sorted list of net names that become sheet pins on the child's sheet.
    """
    sub_name = child_info["sub_name"]
    child_circ = all_subcircuits[sub_name]

    shared: List[str] = []
    child_nets = _net_list(child_circ.nets)
    parent_nets = _net_list(parent.nets)

    # First try object identity (circuits created directly in Python)
    for child_net in child_nets:
        if any(parent_net is child_net for parent_net in parent_nets):
            shared.append(child_net.name)

    # Fall back to name matching (circuits loaded from JSON get new Net objects)
    if not shared and parent_nets and child_nets:
        parent_names = {n.name for n in parent_nets}
        shared = [n.name for n in child_nets if n.name in parent_names]

    # Parent has no nets: infer shared nets from sibling circuits
    if not parent_nets and child_nets:
        sibling_names = set()
        for sibling_info in parent.child_instances:
            if sibling_info["sub_name"] != sub_name:
                sibling = all_subcircuits[sibling_info["sub_name"]]
                sibling_names.update(n.name for n in _net_list(sibling.nets))
        shared = [n.name for n in child_nets if n.name in sibling_names]

    pin_list = sorted(shared)

    # Parameters of child instances that contain only other subcircuits do not
    # show up as nets, so extract them from the instance connections.
    # NOTE: child_info is a dict, so this hasattr() check is False in practice;
    # kept to preserve the writer's historical behavior.
    if hasattr(child_info, "instance_nets") and child_info.get("instance_nets"):
        for net_name in child_info["instance_nets"].values():
            if net_name not in pin_list:
                pin_list.append(net_name)
        pin_list = sorted(pin_list)
    elif len(child_circ.components) == 0 and len(child_circ.child_instances) > 0:
        logger.debug(
            f"Subcircuit '{sub_name}' has no components, checking parent connections"
        )
        parent_names = {net.name for net in parent.nets}
        for signal in _COMMON_HIERARCHICAL_SIGNALS:
            if signal in parent_names and signal not in pin_list:
                pin_list.append(signal)
        for child_inst in child_circ.child_instances:
            child_sub = all_subcircuits.get(child_inst["sub_name"])
            if child_sub:
                for net in child_sub.nets:
                    if net.name not in pin_list and net.name in parent_names:
                        pin_list.append(net.name)
        pin_list = sorted(pin_list)
        logger.info(f"Inferred hierarchical pins for '{sub_name}': {pin_list}")

    return pin_list


def parent_instances(
    circuit: Any, all_subcircuits: Dict[str, Any]
) -> Iterator[Tuple[Any, Dict[str, Any]]]:
    """Yield ``(parent, child_info)`` for every instance of ``circuit``."""
    for candidate in all_subcircuits.values():
        for child_info in getattr(candidate, "child_instances", None) or []:
            if child_info.get("sub_name") == circuit.name:
                yield candidate, child_info
