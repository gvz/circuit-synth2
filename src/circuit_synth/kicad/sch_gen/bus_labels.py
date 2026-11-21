"""Pure helpers that map bus member nets to KiCad vector bus labels."""

from typing import Any, Dict, Iterable, List

from circuit_synth.core.bus import BusRef


def _net_iter(nets: Any) -> Iterable[Any]:
    """Iterate nets given either a dict (by name) or an iterable of nets."""
    return nets.values() if isinstance(nets, dict) else nets


def collapse_bus_pins(pin_names: List[str], nets: Iterable[Any]) -> List[str]:
    """Replace bus member names with their bus label (once) and sort.

    Names with no matching net, or whose net is not a bus member, are kept.
    """
    by_name = {n.name: n for n in _net_iter(nets)}
    result = set()
    for name in pin_names:
        net = by_name.get(name)
        bus = getattr(net, "bus", None) if net is not None else None
        result.add(bus.label if bus is not None else name)
    return sorted(result)


def buses_shared_with_parent(
    circuit: Any, all_subcircuits: Dict[str, Any]
) -> List[BusRef]:
    """Return one BusRef (index 0) per bus of ``circuit`` that crosses to its parent.

    A bus is shared when any member net name also appears in the parent's nets.
    The root circuit has no parent, so the result is empty.
    """
    parent = None
    for candidate in all_subcircuits.values():
        children = getattr(candidate, "child_instances", None) or []
        if any(c.get("sub_name") == circuit.name for c in children):
            parent = candidate
            break
    if parent is None:
        return []

    parent_names = {n.name for n in _net_iter(parent.nets)}
    found: Dict[str, BusRef] = {}
    for net in _net_iter(circuit.nets):
        bus = getattr(net, "bus", None)
        if bus is not None and net.name in parent_names and bus.name not in found:
            found[bus.name] = BusRef(bus.name, bus.width, 0)
    return [found[k] for k in sorted(found)]
