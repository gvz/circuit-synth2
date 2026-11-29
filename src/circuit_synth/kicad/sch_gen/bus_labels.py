"""Pure helpers that map bus member nets to KiCad vector bus labels."""

from typing import Any, Dict, Iterable, List, Optional, Tuple

from loguru import logger

from circuit_synth.core.bus import BusRef

from .sheet_pins import parent_instances, shared_net_names

# Group buses with more members than this are drawn as ``{ALIAS}`` with the
# member list stored once in the project file (``schematic.bus_aliases``).
ALIAS_MAX_INLINE_MEMBERS = 4


def _net_iter(nets: Any) -> Iterable[Any]:
    """Iterate nets given either a dict (by name) or an iterable of nets."""
    return nets.values() if isinstance(nets, dict) else nets


def alias_label(ref: BusRef) -> Tuple[str, Optional[Tuple[str, List[str]]]]:
    """Return the label text for ``ref`` and the bus alias it needs, if any.

    A group bus with more than :data:`ALIAS_MAX_INLINE_MEMBERS` members is
    drawn as ``{NAME}`` and needs the alias ``(NAME, members)``. Any other
    bus keeps its own label (``D[0..3]`` or ``{A_P A_N}``) and no alias.
    """
    if ref.members is not None and len(ref.members) > ALIAS_MAX_INLINE_MEMBERS:
        return "{" + ref.name + "}", (ref.name, list(ref.members))
    return ref.label, None


def _group_bus_refs(circuits: Iterable[Any]) -> List[BusRef]:
    """Every distinct group bus (``members`` set) used by any of ``circuits``."""
    found: Dict[Tuple[str, Tuple[str, ...]], BusRef] = {}
    for circ in circuits:
        for net in _net_iter(circ.nets):
            bus = getattr(net, "bus", None)
            if bus is not None and bus.members is not None:
                found.setdefault((bus.name, bus.members), bus)
    return [found[k] for k in sorted(found)]


def bus_aliases(circuits: Iterable[Any]) -> Dict[str, List[str]]:
    """Return alias name -> members for the wide group buses of ``circuits``.

    The result is what goes into the project file's ``schematic.bus_aliases``.
    A name used by two group buses with different members gets no alias (both
    keep their full ``{...}`` label), so an alias never means two things.
    """
    aliases: Dict[str, List[str]] = {}
    clashing = set()
    for ref in _group_bus_refs(circuits):
        _, alias = alias_label(ref)
        if alias is None:
            continue
        name, members = alias
        if name in aliases and aliases[name] != members:
            clashing.add(name)
        aliases.setdefault(name, members)
    for name in sorted(clashing):
        logger.warning(
            f"Group buses named {name} have different members; "
            f"keeping full member labels instead of the alias {{{name}}}"
        )
        del aliases[name]
    return aliases


def merge_bus_aliases(pro_data: Dict[str, Any], aliases: Dict[str, List[str]]) -> None:
    """Write ``aliases`` into a loaded ``.kicad_pro`` dict, in place.

    They go to ``schematic.bus_aliases``; a missing or null ``schematic``
    or ``bus_aliases`` entry is created. Aliases already there under other
    names are kept. One under the same name with different members is
    replaced, since the drawn ``{NAME}`` labels need these members, and a
    warning is logged.

    Args:
        pro_data: The parsed project file.
        aliases: Alias name -> members (see :func:`bus_aliases`).
    """
    schematic = pro_data.get("schematic")
    if not isinstance(schematic, dict):
        schematic = pro_data["schematic"] = {}
    existing = schematic.get("bus_aliases")
    if not isinstance(existing, dict):
        existing = {}
    for name, members in sorted(aliases.items()):
        if name in existing and list(existing[name]) != list(members):
            logger.warning(
                f"Replacing the project's bus alias {name} {existing[name]} with "
                f"the generated one {members}"
            )
    schematic["bus_aliases"] = {**existing, **aliases}


def bus_label_texts(circuits: Iterable[Any]) -> Dict[str, str]:
    """Return full group bus label -> text to draw, for buses drawn by alias.

    Labels missing from the result are drawn unchanged.
    """
    circuits = list(circuits)
    aliases = bus_aliases(circuits)
    texts: Dict[str, str] = {}
    for ref in _group_bus_refs(circuits):
        text, alias = alias_label(ref)
        if alias is not None and aliases.get(alias[0]) == alias[1]:
            texts[ref.label] = text
    return texts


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
