"""Tests for bus label helpers used by the schematic writer."""

from types import SimpleNamespace as NS
from typing import List

from loguru import logger

from circuit_synth.core.bus import BusRef
from circuit_synth.kicad.sch_gen.bus_labels import (
    alias_label,
    bus_aliases,
    bus_label_texts,
    buses_shared_with_parent,
    collapse_bus_pins,
    merge_bus_aliases,
)
from circuit_synth.kicad.sch_gen.sheet_pins import shared_net_names


def _warnings(run) -> List[str]:
    """Loguru WARNING messages logged while calling ``run()``."""
    seen: List[str] = []
    sink = logger.add(lambda m: seen.append(m.record["message"]), level="WARNING")
    try:
        run()
    finally:
        logger.remove(sink)
    return seen


def test_merge_bus_aliases_into_null_schematic():
    pro = {"schematic": None, "sheets": []}
    merge_bus_aliases(pro, {"MDI": ["A_P", "A_N"]})
    assert pro["schematic"] == {"bus_aliases": {"MDI": ["A_P", "A_N"]}}


def test_merge_bus_aliases_keeps_user_aliases_and_warns_on_overwrite():
    pro = {"schematic": {"bus_aliases": {"MINE": ["X"], "MDI": ["OLD"]}, "k": 1}}
    warned = _warnings(lambda: merge_bus_aliases(pro, {"MDI": ["A_P", "A_N"]}))
    assert pro["schematic"] == {
        "bus_aliases": {"MINE": ["X"], "MDI": ["A_P", "A_N"]},
        "k": 1,
    }
    assert any("MDI" in m for m in warned)


def test_merge_bus_aliases_same_members_is_silent():
    pro = {"schematic": {"bus_aliases": {"MDI": ["A_P", "A_N"]}}}
    assert not _warnings(lambda: merge_bus_aliases(pro, {"MDI": ["A_P", "A_N"]}))


def _group_nets(name, members):
    refs = BusRef(name, len(members), 0, members=tuple(members))
    return [NS(name=m, bus=refs) for m in members]


def test_alias_label_keeps_narrow_buses():
    narrow = BusRef("USB", 4, 0, members=("A_P", "A_N", "B_P", "B_N"))
    assert alias_label(narrow) == (narrow.label, None)
    vector = BusRef("D", 16, 0)
    assert alias_label(vector) == ("D[0..15]", None)


def test_alias_label_names_wide_group_buses():
    members = tuple(f"L{i}_{s}" for i in range(3) for s in "PN")
    assert alias_label(BusRef("LANE", 6, 0, members=members)) == (
        "{LANE}",
        ("LANE", list(members)),
    )


def test_bus_aliases_from_circuits():
    wide = [f"M{i}_{s}" for i in range(3) for s in "PN"]
    circ = _circ("c", _group_nets("MDI", wide) + _group_nets("U", ["U_P", "U_N"]))
    assert bus_aliases([circ, circ]) == {"MDI": wide}
    full = "{" + " ".join(wide) + "}"
    assert bus_label_texts([circ]) == {full: "{MDI}"}


def test_clashing_alias_names_keep_full_labels():
    a = [f"A{i}_{s}" for i in range(3) for s in "PN"]
    b = [f"B{i}_{s}" for i in range(3) for s in "PN"]
    circs = [_circ("a", _group_nets("X", a)), _circ("b", _group_nets("X", b))]
    assert bus_aliases(circs) == {}
    assert bus_label_texts(circs) == {}


def _bus_nets(name, width, indices=None):
    idx = range(width) if indices is None else indices
    return [NS(name=f"{name}{i}", bus=BusRef(name, width, i)) for i in idx]


def _circ(name, nets, children=(), components=("R1",)):
    """Minimal circuit stand-in with the attributes the helpers read."""
    return NS(
        name=name,
        nets=nets,
        components=list(components),
        child_instances=[{"sub_name": c} for c in children],
    )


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
    child = _circ("child", _bus_nets("D", 2))
    parent = _circ("root", {"D0": NS(name="D0", bus=None)}, ["child"])
    subs = {"root": parent, "child": child}
    assert buses_shared_with_parent(child, subs) == [BusRef("D", 2, 0)]


def test_shared_buses_internal_bus_not_shared():
    child = _circ("child", _bus_nets("D", 2))
    parent = _circ("root", [NS(name="GND", bus=None)], ["child"])
    subs = {"root": parent, "child": child}
    assert buses_shared_with_parent(child, subs) == []


def _siblings_only():
    """Parent with no nets that passes bus D to two children (finding #1)."""
    mcu = _circ("mcu", _bus_nets("D", 2) + [NS(name="GND_U", bus=None)])
    mem = _circ("mem", _bus_nets("D", 2) + [NS(name="GND_M", bus=None)])
    top = _circ("top", [], ["mcu", "mem"], components=())
    return top, {"top": top, "mcu": mcu, "mem": mem}


def test_shared_net_names_sibling_inference():
    top, subs = _siblings_only()
    info = top.child_instances[0]
    assert shared_net_names(top, info, subs) == ["D0", "D1"]


def test_shared_buses_sibling_only_parent():
    top, subs = _siblings_only()
    assert buses_shared_with_parent(subs["mcu"], subs) == [BusRef("D", 2, 0)]
    assert buses_shared_with_parent(subs["mem"], subs) == [BusRef("D", 2, 0)]


def test_shared_net_names_matches_by_name_and_includes_siblings():
    # Names, not object identity, decide sharing (sheet_interface rule); a net
    # used only by a sibling crosses too, even when the parent has own nets.
    child = _circ("child", [NS(name="A", bus=None), NS(name="S", bus=None)])
    sib = _circ("sib", [NS(name="S", bus=None)])
    parent = _circ("root", [NS(name="A", bus=None), NS(name="P", bus=None)])
    parent.child_instances = [{"sub_name": "child"}, {"sub_name": "sib"}]
    subs = {"root": parent, "child": child, "sib": sib}
    assert shared_net_names(parent, parent.child_instances[0], subs) == ["A", "S"]


def test_shared_net_names_name_match_fallback():
    child = _circ("child", [NS(name="A", bus=None), NS(name="X", bus=None)])
    parent = _circ("root", [NS(name="A", bus=None)], ["child"])
    subs = {"root": parent, "child": child}
    assert shared_net_names(parent, parent.child_instances[0], subs) == ["A"]


def test_shared_net_names_componentless_child_infers_from_grandchild():
    grand = _circ("grand", [NS(name="SIG", bus=None), NS(name="LOCAL", bus=None)])
    mid = _circ("mid", [], ["grand"], components=())
    parent = _circ("root", [NS(name="SIG", bus=None), NS(name="GND", bus=None)])
    parent.child_instances = [{"sub_name": "mid"}]
    subs = {"root": parent, "mid": mid, "grand": grand}
    assert shared_net_names(parent, parent.child_instances[0], subs) == [
        "GND",
        "SIG",
    ]
