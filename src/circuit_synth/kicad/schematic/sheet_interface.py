"""
Determine which nets of a child subcircuit are exposed as sheet pins.

Shared by fresh schematic generation and hierarchical synchronization so that
both produce the same sheet interface for a given circuit hierarchy.
"""

from typing import Any, Iterable, List

# NOTE: nets shared only between a grandchild and a non-sibling sheet are not
# detected; the interface is computed one hierarchy level at a time.


def _net_list(circ: Any) -> List[Any]:
    nets = circ.nets
    return list(nets.values() if isinstance(nets, dict) else nets)


def shared_net_names(
    child_circ: Any, parent_circ: Any, sibling_circs: Iterable[Any]
) -> List[str]:
    """
    Return the sorted names of child nets that connect to the parent sheet.

    Args:
        child_circ: Circuit placed in the child sheet
        parent_circ: Circuit owning the sheet symbol
        sibling_circs: Other child circuits of ``parent_circ``

    Returns:
        Sorted list of net names to expose as sheet pins.
    """
    # Nets are identified by name across the hierarchy (as in the flat
    # netlist), so a child net is external if the parent or any sibling uses it
    external = {n.name for n in _net_list(parent_circ)}
    for sib in sibling_circs:
        external.update(n.name for n in _net_list(sib))

    return sorted({n.name for n in _net_list(child_circ) if n.name in external})


def globally_shared_net_names(all_circuits: Iterable[Any]) -> set:
    """
    Return the names of nets used by two or more *different* circuits
    anywhere in the hierarchy (``all_circuits`` is every circuit in the
    project, flat -- parent and all subcircuits at every depth).

    A sheet pin only connects two circuits that are directly parent/child
    on the same page; it never joins two sibling sheets to each other (KiCad
    sheet pins, like local labels, only match by name within one page, and
    two sibling sheets are drawn on two different pages). A net shared
    between siblings -- or between any two circuits that aren't in a direct
    parent/child relationship -- needs a *global* label instead, which
    matches by name anywhere in the whole project regardless of hierarchy.
    This computes exactly that set, so callers can route those specific
    nets to global labels and skip the (ineffective) sheet-pin machinery
    for them.
    """
    counts: dict = {}
    for circ in all_circuits:
        for name in {n.name for n in _net_list(circ)}:
            counts[name] = counts.get(name, 0) + 1
    return {name for name, count in counts.items() if count >= 2}
