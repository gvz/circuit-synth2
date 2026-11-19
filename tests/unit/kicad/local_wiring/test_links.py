"""Tests for sheet-scope link detection and routing (real KiCad symbol data).

The routing scenes use ``Regulator_Linear:AMS1117-3.3`` /
``Regulator_Linear:LM317_TO-220`` (pin 2 faces right, pin 3 faces left) and
``Connector_Generic:Conn_01x04``. Pin 1 of either regulator faces *down*, into
the Value/Footprint text margin of its own keepout, 21.59 mm from the exit, so
it is never a link endpoint: ``MAX_ESCAPE`` is 10.16 mm. Every link below
therefore joins two horizontal pins.
"""

from dataclasses import replace

import pytest
from local_wiring_cases import (
    AMS1117,
    CONN4,
    LM317,
    N,
    assert_links_are_electrically_sound,
    crossing_link_scene,
    lib_pin,
    link_scene,
    same_facing_link_scene,
)

from circuit_synth.kicad.sch_gen.local_wiring import links as links_module
from circuit_synth.kicad.sch_gen.local_wiring import router as router_module
from circuit_synth.kicad.sch_gen.local_wiring.geometry import GRID, Rect, pin_outward
from circuit_synth.kicad.sch_gen.local_wiring.groups import NetInfo, PinRef
from circuit_synth.kicad.sch_gen.local_wiring.links import (
    MAX_ESCAPE,
    Link,
    cell_rect,
    escape,
    find_links,
    link_item,
    route_links,
    usable_area,
)
from circuit_synth.kicad.sch_gen.local_wiring.router import Router, Segment, paths

ALWAYS = lambda net: True  # noqa: E731
NEVER = lambda net: False  # noqa: E731
_EPS = 1e-6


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


def test_two_pin_component_is_a_link_endpoint():
    # pin_counts={"D1": 2, "D2": 2}, each its own item
    items = {
        "X": link_item("X", ["D1"], [Rect(0, 0, 2, 2)]),
        "Y": link_item("Y", ["D2"], [Rect(20, 20, 22, 22)]),
    }
    pin_counts = {"D1": 2, "D2": 2}
    nets = [NetInfo("MID", False, (PinRef("D1", "2"), PinRef("D2", "1")))]
    assert find_links(nets, items, pin_counts, set(), set()) == [
        Link("MID", PinRef("D1", "2"), PinRef("D2", "1"))
    ]


def test_ref_absent_from_pin_counts_is_not_a_link_endpoint():
    # multi-unit refs are excluded from pin_counts by the caller
    pin_counts = {"U1": 3}
    nets = [NetInfo("MID", False, (PinRef("U1", "2"), PinRef("U2", "1")))]
    assert find_links(nets, _base_items(), pin_counts, set(), set()) == []


def test_ref_in_no_item_is_not_a_link_endpoint():
    items = {"X": link_item("X", ["U1"], [Rect(0, 0, 2, 2)])}
    nets = [NetInfo("MID", False, (PinRef("U1", "2"), PinRef("U2", "1")))]
    assert find_links(nets, items, _base_pin_counts(), set(), set()) == []


# --- routing ---------------------------------------------------------------

MID_LINK = Link("MID", PinRef("U1", "2"), PinRef("U2", "3"))
BLOCKED_LINK = Link("MID", PinRef("U1", "2"), PinRef("U3", "3"))


class _RecordingRouter(Router):
    """The real router, recording every ``try_path`` call before running it.

    Nothing is stubbed: each call is appended to ``calls`` and then handed to
    ``Router.try_path``, so the routing under observation is the real one.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls: list[tuple[list, str, tuple[str, ...]]] = []

    def try_path(self, points, net, exempt=()) -> bool:
        self.calls.append((list(points), net, tuple(exempt)))
        return super().try_path(points, net, exempt)


def _router(scene, paper="A3", cls=Router) -> Router:
    """Router over a whole link scene, keyed the way the sheet pass builds it."""
    placed, lib, nets, items = scene
    return cls(
        placed,
        lib,
        nets,
        usable_area(paper),
        keepouts={key: item.keepout for key, item in items.items()},
        owner_of={ref: key for key in sorted(items) for ref in sorted(items[key].refs)},
    )


def _exempt_per_leg(router: _RecordingRouter, net: str) -> list:
    """The ``exempt`` argument of every leg ``route_links`` tried for ``net``."""
    return [exempt for _, leg_net, exempt in router.calls if leg_net == net]


def _adjacent_scene(gap=15.0):
    """U1 (AMS1117) left of U2 (LM317), U1.2 facing U2.3 on net MID."""
    nets = [N("MID", ("U1", "2"), ("U2", "3"))]
    return link_scene({"U1": AMS1117, "U2": LM317}, nets, gap=gap)


def _blocked_scene():
    """U1 and U3 one straight trunk apart, with U2's item sitting across it."""
    nets = [N("MID", ("U1", "2"), ("U3", "3")), N("OTHER", ("U2", "1"))]
    return link_scene({"U1": AMS1117, "U2": CONN4, "U3": LM317}, nets)


def _contention_scene():
    """Two connectors facing each other, with two links wanting one corridor.

    Both links run from a U1 pin to the U2 pin diagonally across from it, so
    each one's corner lands on the other's escape point: whichever is routed
    first takes the corridor and the other cannot be routed at all.
    """
    nets = [
        N("AAA", ("U1", "1"), ("U2", "1")),
        N("BBB", ("U1", "4"), ("U2", "4")),
    ]
    return link_scene({"U1": CONN4, "U2": CONN4}, nets, rotations={"U1": 180})


def _crosses(a: Segment, b: Segment) -> bool:
    """True if two perpendicular segments meet strictly inside both."""
    a_horizontal = abs(a.y1 - a.y2) < _EPS
    if a_horizontal == (abs(b.y1 - b.y2) < _EPS):
        return False
    h, v = (a, b) if a_horizontal else (b, a)
    return (
        min(h.x1, h.x2) + _EPS < v.x1 < max(h.x1, h.x2) - _EPS
        and min(v.y1, v.y2) + _EPS < h.y1 < max(v.y1, v.y2) - _EPS
    )


def test_escape_leaves_the_items_keepout():
    scene = _adjacent_scene()
    _, lib, _, items = scene
    router = _router(scene)
    item = items["U1_U1"]
    found = escape(router, PinRef("U1", "2"), item)
    assert found is not None
    pin_pt, esc = found
    assert pin_pt == router.pin_point[PinRef("U1", "2")]
    assert not item.keepout.contains(*esc)
    dx, dy = pin_outward(0, lib_pin(lib["U1"], "2"))
    # escape point is on the pin's outward ray, a whole number of grid steps out
    steps = (esc[0] - pin_pt[0]) / GRID if dx else (esc[1] - pin_pt[1]) / GRID
    assert steps == pytest.approx(round(steps)) and steps * (dx or dy) > 0
    assert abs(steps) * GRID <= MAX_ESCAPE


def test_escape_returns_none_beyond_max_escape():
    scene = _adjacent_scene()
    _, _, _, items = scene
    router = _router(scene)
    keepout = items["U1_U1"].keepout
    wide = replace(
        items["U1_U1"],
        keepout=Rect(keepout.x1, keepout.y1, keepout.x2 + 20.0, keepout.y2),
    )
    assert escape(router, PinRef("U1", "2"), wide) is None


def test_the_escape_leg_needs_its_items_exemption():
    # why the first and last leg of a link are exempt and no other leg is:
    # the escape leg runs inside its own item's keepout, in the space the
    # suppressed net label would have taken
    scene = _adjacent_scene()
    _, _, _, items = scene
    router = _router(scene)
    found = escape(router, PinRef("U1", "2"), items["U1_U1"])
    assert found is not None
    pin_pt, esc = found
    leg = Segment(pin_pt[0], pin_pt[1], esc[0], esc[1], "MID")
    assert "keepout U1_U1" in router.blocked(leg, [pin_pt, esc])
    assert router.blocked(leg, [pin_pt, esc], exempt=["U1_U1"]) is None


def test_only_the_escape_legs_are_exempt_from_their_own_item():
    # observed on a real routing run: the first leg may enter the item its own
    # pin sits in, the last leg the other one, and the trunk leg neither
    scene = _adjacent_scene()
    _, _, _, items = scene
    router = _router(scene, cls=_RecordingRouter)
    result = route_links(router, [MID_LINK], items, NEVER)
    assert result.wired_pins == {PinRef("U1", "2"), PinRef("U2", "3")}
    assert _exempt_per_leg(router, "MID") == [("U1_U1",), (), ("U2_U1",)]


def test_a_bend_adds_one_more_unexempt_trunk_leg(monkeypatch):
    # the same rule with a corner in the trunk: two unexempt legs, not one
    monkeypatch.setattr(links_module, "MAX_LINK_LENGTH", 120.0)
    scene = crossing_link_scene()
    _, _, _, items = scene
    router = _router(scene, cls=_RecordingRouter)
    links = [
        Link("CROSS", PinRef("U1", "1"), PinRef("U2", "4")),
        Link("DOWN", PinRef("U2", "1"), PinRef("U3", "1")),
    ]
    result = route_links(router, links, items, NEVER)
    assert len(result.wired_pins) == 4
    assert _exempt_per_leg(router, "CROSS") == [("U1_U1",), (), ("U2_U1",)]
    assert _exempt_per_leg(router, "DOWN") == [("U2_U1",), (), (), ("U3_U1",)]


def test_link_between_adjacent_items_is_wired():
    scene = _adjacent_scene()
    placed, lib, nets, items = scene
    result = route_links(_router(scene), [MID_LINK], items, NEVER)
    assert result.wired_pins == {PinRef("U1", "2"), PinRef("U2", "3")}
    # two escape stubs and one straight trunk
    assert [s.net for s in result.segments] == ["MID", "MID", "MID"]
    assert_links_are_electrically_sound(result, placed, lib, nets, items)


def test_link_between_same_facing_pins_routes_around(monkeypatch):
    """Both of MID's pins face right, so U2's escape point lands beyond its
    own item and every one-bend trunk has to re-cross U2 -- the
    horizontal-first L through its keepout, the vertical-first L through its
    body. The link is routed as a three-segment path around U2 instead.

    Going round a whole item is longer than the default cap allows (the
    shortest clear path here measures 88.90 mm), so the cap is raised as in
    the crossing tests above: the rule under test is the three-segment
    fallback, not the length cap.
    """
    monkeypatch.setattr(links_module, "MAX_LINK_LENGTH", 120.0)
    scene = same_facing_link_scene()
    placed, lib, nets, items = scene
    link = Link("MID", PinRef("U1", "2"), PinRef("U2", "2"))
    router = _router(scene, cls=_RecordingRouter)
    result = route_links(router, [link], items, NEVER)
    assert result.wired_pins == {PinRef("U1", "2"), PinRef("U2", "2")}
    # two escape stubs and a three-segment trunk, not a one-bend trunk
    assert len(result.segments) == 5
    # the accepted candidate's legs: both escape legs exempt, all three
    # trunk legs exempt from nothing
    assert _exempt_per_leg(router, "MID")[-5:] == [
        ("U1_U1",),
        (),
        (),
        (),
        ("U2_U1",),
    ]
    assert_links_are_electrically_sound(result, placed, lib, nets, items)


def test_wired_link_has_no_junction_and_no_label():
    scene = _adjacent_scene()
    _, _, _, items = scene
    result = route_links(_router(scene), [MID_LINK], items, NEVER)
    assert result.junctions == [] and result.labels == []


def test_link_longer_than_max_link_length_falls_back(monkeypatch):
    # the same two items, 60 mm apart instead of 15 mm
    scene = _adjacent_scene(gap=60.0)
    _, _, _, items = scene
    result = route_links(_router(scene), [MID_LINK], items, NEVER)
    assert result.segments == [] and result.wired_pins == set()
    # nothing else is in the way: the path appears once the cap is raised
    monkeypatch.setattr(links_module, "MAX_LINK_LENGTH", 120.0)
    assert route_links(_router(scene), [MID_LINK], items, NEVER).wired_pins == {
        PinRef("U1", "2"),
        PinRef("U2", "3"),
    }


def test_link_blocked_by_an_item_in_between_falls_back():
    scene = _blocked_scene()
    _, _, _, items = scene
    router = _router(scene)
    ea = escape(router, BLOCKED_LINK.a, items["U1_U1"])
    eb = escape(router, BLOCKED_LINK.b, items["U3_U1"])
    # both pins can leave their item, the only path is the straight one, and
    # the item in between sits across it
    assert ea is not None and eb is not None
    assert len(paths(ea[1], eb[1])) == 1
    assert items["U2_U1"].keepout.intersects(
        Rect(ea[1][0], ea[1][1], eb[1][0], eb[1][1])
    )
    result = route_links(router, [BLOCKED_LINK], items, NEVER)
    assert result.wired_pins == set() and result.segments == []


def test_two_crossing_links_stay_separate(monkeypatch):
    scene = crossing_link_scene()
    placed, lib, nets, items = scene
    # a row pitch is longer than MAX_LINK_LENGTH; the rule under test here is
    # the crossing, not the length cap
    monkeypatch.setattr(links_module, "MAX_LINK_LENGTH", 120.0)
    links = [
        Link("CROSS", PinRef("U1", "1"), PinRef("U2", "4")),
        Link("DOWN", PinRef("U2", "1"), PinRef("U3", "1")),
    ]
    result = route_links(_router(scene), links, items, NEVER)
    assert len(result.wired_pins) == 4
    assert result.junctions == []
    assert any(
        _crosses(a, b)
        for a in result.segments
        for b in result.segments
        if a.net != b.net
    ), "the two links do not actually cross"
    assert_links_are_electrically_sound(result, placed, lib, nets, items)


def test_shared_link_net_gets_one_label_and_a_junction():
    scene = _adjacent_scene()
    placed, lib, nets, items = scene
    result = route_links(_router(scene), [MID_LINK], items, ALWAYS)
    assert [a.net for a in result.labels] == ["MID"]
    assert len(result.junctions) == 1
    assert result.wired_pins == {PinRef("U1", "2"), PinRef("U2", "3")}
    assert_links_are_electrically_sound(result, placed, lib, nets, items)


def test_shared_link_net_is_dropped_when_no_label_fits(monkeypatch):
    scene = _adjacent_scene()
    _, _, _, items = scene
    # no stub this long fits anywhere on the sheet, so no label can be placed
    monkeypatch.setattr(router_module, "LABEL_STUB", 1000.0)
    result = route_links(_router(scene), [MID_LINK], items, ALWAYS)
    assert result.segments == []
    assert result.wired_pins == set()
    assert result.labels == []


def test_route_links_returns_only_its_own_segments():
    scene = _adjacent_scene()
    _, _, _, items = scene
    router = _router(scene)
    group_wire = Segment(200.66, 100.33, 200.66, 110.49, "OTHER")
    router.segments.append(group_wire)
    result = route_links(router, [MID_LINK], items, NEVER)
    assert result.segments and all(s.net == "MID" for s in result.segments)
    assert group_wire not in result.segments
    assert router.segments[0] == group_wire


def test_a_failed_link_leaves_the_router_unchanged():
    scene = _blocked_scene()
    _, _, _, items = scene
    router = _router(scene)
    router.segments.append(Segment(200.66, 100.33, 200.66, 110.49, "OTHER"))
    before = list(router.segments)
    result = route_links(router, [BLOCKED_LINK], items, NEVER)
    assert router.segments == before
    assert result.segments == [] and result.wired_pins == set()


def test_links_are_routed_in_net_name_order():
    scene = _contention_scene()
    placed, lib, nets, items = scene
    links = find_links(nets, items, {"U1": 4, "U2": 4}, set(), set())
    assert [link.net for link in links] == ["AAA", "BBB"]
    result = route_links(_router(scene), links, items, NEVER)
    assert result.wired_pins == {PinRef("U1", "1"), PinRef("U2", "1")}
    assert {s.net for s in result.segments} == {"AAA"}
    assert_links_are_electrically_sound(result, placed, lib, nets, items)
    # contention is real: routed the other way round, BBB takes the corridor
    other = route_links(_router(scene), list(reversed(links)), items, NEVER)
    assert other.wired_pins == {PinRef("U1", "4"), PinRef("U2", "4")}


def test_usable_area_matches_the_sheet_table():
    assert usable_area("A4") == Rect(12.7, 12.7, 284.48, 165.10)


def test_usable_area_of_an_unknown_paper_size_falls_back_to_a4():
    assert usable_area("Letter") == usable_area("A4")
