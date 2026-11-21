"""Tests for bus label helpers used by the schematic writer."""

from types import SimpleNamespace as NS

from circuit_synth.core.bus import BusRef
from circuit_synth.kicad.sch_gen.bus_labels import (
    buses_shared_with_parent,
    collapse_bus_pins,
)


def _bus_nets(name, width, indices=None):
    idx = range(width) if indices is None else indices
    return [NS(name=f"{name}{i}", bus=BusRef(name, width, i)) for i in idx]


def test_collapse_full_bus():
    nets = _bus_nets("DATA", 8) + [NS(name="GND", bus=None)]
    names = [n.name for n in nets]
    assert collapse_bus_pins(names, nets) == ["DATA[0..7]", "GND"]


def test_collapse_partial_bus():
    nets = _bus_nets("DATA", 8)
    assert collapse_bus_pins(["DATA0", "DATA3"], nets) == ["DATA[0..7]"]


def test_collapse_two_buses():
    nets = _bus_nets("A", 2) + _bus_nets("B", 3, [0])
    result = collapse_bus_pins(["A0", "A1", "B0"], nets)
    assert result == ["A[0..1]", "B[0..2]"]


def test_plain_net_named_like_member_not_collapsed():
    nets = [NS(name="DATA0", bus=None)]
    assert collapse_bus_pins(["DATA0"], nets) == ["DATA0"]


def test_collapse_accepts_dict_and_unknown_names():
    nets = {n.name: n for n in _bus_nets("D", 2)}
    assert collapse_bus_pins(["D1", "X"], nets.values()) == ["D[0..1]", "X"]


def test_shared_buses_root_is_empty():
    root = NS(name="root", nets=_bus_nets("D", 2), child_instances=[])
    assert buses_shared_with_parent(root, {"root": root}) == []


def test_shared_buses_child_with_parent_net():
    child = NS(name="child", nets=_bus_nets("D", 2), child_instances=[])
    parent = NS(
        name="root",
        nets={"D0": NS(name="D0", bus=None)},
        child_instances=[{"sub_name": "child"}],
    )
    subs = {"root": parent, "child": child}
    assert buses_shared_with_parent(child, subs) == [BusRef("D", 2, 0)]


def test_shared_buses_internal_bus_not_shared():
    child = NS(name="child", nets=_bus_nets("D", 2), child_instances=[])
    parent = NS(
        name="root",
        nets=[NS(name="GND", bus=None)],
        child_instances=[{"sub_name": "child"}],
    )
    subs = {"root": parent, "child": child}
    assert buses_shared_with_parent(child, subs) == []


def test_writer_wiring_imports():
    from circuit_synth.kicad.sch_gen import schematic_writer

    assert schematic_writer.collapse_bus_pins is collapse_bus_pins
    assert hasattr(schematic_writer.SchematicWriter, "_add_bus_hierarchical_labels")
