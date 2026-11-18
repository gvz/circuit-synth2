from circuit_synth.kicad.sch_gen.local_wiring.geometry import Rect
from circuit_synth.kicad.sch_gen.local_wiring.groups import NetInfo, PinRef
from circuit_synth.kicad.sch_gen.local_wiring.links import (
    Link,
    cell_rect,
    find_links,
    link_item,
)


def test_cell_rect_centres_the_box():
    assert cell_rect(10.0, 20.0, 4.0, 6.0) == Rect(8.0, 17.0, 12.0, 23.0)


def test_link_item_unions_its_rects():
    item = link_item("A_U1", ["A"], [Rect(0, 0, 2, 2), Rect(1, 1, 5, 3)])
    assert item.keepout == Rect(0, 0, 5, 3)
    assert item.refs == frozenset({"A"})


def _base_items():
    """Two items, X holding U1 and Y holding U2, well apart on the sheet."""
    return {
        "X": link_item("X", ["U1"], [Rect(0, 0, 2, 2)]),
        "Y": link_item("Y", ["U2"], [Rect(20, 20, 22, 22)]),
    }


def _base_pin_counts():
    return {"U1": 3, "U2": 3}


def test_two_pin_signal_net_across_two_items_is_a_link():
    # U1 (3 pins, item X) pin 2 <-> U2 (3 pins, item Y) pin 1 on net "MID"
    nets = [NetInfo("MID", False, (PinRef("U1", "2"), PinRef("U2", "1")))]
    assert find_links(nets, _base_items(), _base_pin_counts(), set(), set()) == [
        Link("MID", PinRef("U1", "2"), PinRef("U2", "1"))
    ]


def test_link_endpoints_are_ordered_by_ref_then_pin():
    # same net given as (U2,1),(U1,2) in NetInfo order
    nets = [NetInfo("MID", False, (PinRef("U2", "1"), PinRef("U1", "2")))]
    assert find_links(nets, _base_items(), _base_pin_counts(), set(), set()) == [
        Link("MID", PinRef("U1", "2"), PinRef("U2", "1"))
    ]


def test_links_are_sorted_by_net_name():
    items = {
        "X1": link_item("X1", ["U1"], [Rect(0, 0, 2, 2)]),
        "Y1": link_item("Y1", ["U2"], [Rect(20, 0, 22, 2)]),
        "X2": link_item("X2", ["U3"], [Rect(0, 20, 2, 22)]),
        "Y2": link_item("Y2", ["U4"], [Rect(20, 20, 22, 22)]),
        "X3": link_item("X3", ["U5"], [Rect(0, 40, 2, 42)]),
        "Y3": link_item("Y3", ["U6"], [Rect(20, 40, 22, 42)]),
    }
    pin_counts = {f"U{i}": 3 for i in range(1, 7)}
    nets = [
        NetInfo("CCC", False, (PinRef("U5", "1"), PinRef("U6", "1"))),
        NetInfo("AAA", False, (PinRef("U1", "1"), PinRef("U2", "1"))),
        NetInfo("BBB", False, (PinRef("U3", "1"), PinRef("U4", "1"))),
    ]
    links = find_links(nets, items, pin_counts, set(), set())
    assert [l.net for l in links] == ["AAA", "BBB", "CCC"]


def test_power_net_is_not_a_link():
    nets = [NetInfo("MID", True, (PinRef("U1", "2"), PinRef("U2", "1")))]
    assert find_links(nets, _base_items(), _base_pin_counts(), set(), set()) == []


def test_three_pin_net_is_not_a_link():
    nets = [
        NetInfo(
            "MID",
            False,
            (PinRef("U1", "2"), PinRef("U2", "1"), PinRef("U1", "3")),
        )
    ]
    assert find_links(nets, _base_items(), _base_pin_counts(), set(), set()) == []


def test_net_with_an_existing_group_wire_is_not_a_link():
    # routed_nets={"MID"}
    nets = [NetInfo("MID", False, (PinRef("U1", "2"), PinRef("U2", "1")))]
    assert find_links(nets, _base_items(), _base_pin_counts(), set(), {"MID"}) == []


def test_net_with_an_already_wired_pin_is_not_a_link():
    # wired={PinRef("U1", "2")}
    nets = [NetInfo("MID", False, (PinRef("U1", "2"), PinRef("U2", "1")))]
    assert (
        find_links(nets, _base_items(), _base_pin_counts(), {PinRef("U1", "2")}, set())
        == []
    )


def test_both_pins_in_the_same_item_is_not_a_link():
    items = {"X": link_item("X", ["U1", "U2"], [Rect(0, 0, 2, 2)])}
    nets = [NetInfo("MID", False, (PinRef("U1", "2"), PinRef("U2", "1")))]
    assert find_links(nets, items, _base_pin_counts(), set(), set()) == []


def test_two_pin_component_is_not_a_link_endpoint():
    # pin_counts={"U1": 3, "R1": 2}
    items = {
        "X": link_item("X", ["U1"], [Rect(0, 0, 2, 2)]),
        "Y": link_item("Y", ["R1"], [Rect(20, 20, 22, 22)]),
    }
    pin_counts = {"U1": 3, "R1": 2}
    nets = [NetInfo("MID", False, (PinRef("U1", "2"), PinRef("R1", "1")))]
    assert find_links(nets, items, pin_counts, set(), set()) == []


def test_ref_absent_from_pin_counts_is_not_a_link_endpoint():
    # multi-unit refs are excluded from pin_counts by the caller
    pin_counts = {"U1": 3}
    nets = [NetInfo("MID", False, (PinRef("U1", "2"), PinRef("U2", "1")))]
    assert find_links(nets, _base_items(), pin_counts, set(), set()) == []


def test_ref_in_no_item_is_not_a_link_endpoint():
    items = {"X": link_item("X", ["U1"], [Rect(0, 0, 2, 2)])}
    nets = [NetInfo("MID", False, (PinRef("U1", "2"), PinRef("U2", "1")))]
    assert find_links(nets, items, _base_pin_counts(), set(), set()) == []
