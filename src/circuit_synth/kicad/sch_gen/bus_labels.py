"""Pure helpers that map bus member nets to KiCad vector bus labels."""

from typing import Any, Dict, Iterable, List

from circuit_synth.core.bus import BusRef

from .sheet_pins import parent_instances, shared_net_names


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

    A bus is shared when any member net name is among the sheet pins the
    parent creates for this child (see :func:`sheet_pins.shared_net_names`),
    so the child's vector label always matches a parent sheet pin. Instances
    under several parents are unioned. The root circuit has no parent, so the
    result is empty.
    """
    crossing = set()
    for parent, child_info in parent_instances(circuit, all_subcircuits):
        crossing.update(shared_net_names(parent, child_info, all_subcircuits))

    found: Dict[str, BusRef] = {}
    for net in _net_iter(circuit.nets):
        bus = getattr(net, "bus", None)
        if bus is not None and net.name in crossing and bus.name not in found:
            found[bus.name] = BusRef(bus.name, bus.width, 0, members=bus.members)
    return [found[k] for k in sorted(found)]
