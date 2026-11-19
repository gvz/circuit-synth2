"""Tests for ``local_wiring.plan`` (synthetic data, no KiCad).

``plan.py`` is the pure orchestration layer ``SchematicWriter`` calls when
``draw_wires`` is set (see Task 7). These tests exercise it directly, apart
from the writer and from ``route_group``'s own routing/labelling mechanics
(covered by ``test_wires.py``).
"""

import pytest
from local_wiring_cases import AMS1117, LM317, link_scene

from circuit_synth.kicad.sch_gen.local_wiring.geometry import GRID, Rect, snap
from circuit_synth.kicad.sch_gen.local_wiring.groups import Group, NetInfo, PinRef
from circuit_synth.kicad.sch_gen.local_wiring.layout import (
    TRANSLATE_GRID,
    GroupLayout,
    Placed,
)
from circuit_synth.kicad.sch_gen.local_wiring.links import Link, escape, usable_area
from circuit_synth.kicad.sch_gen.local_wiring.plan import (
    RoutedGroup,
    build_net_infos,
    center_layout,
    label_predicate,
    pin_count,
    plan_links,
    route_sheet_links,
    wired_pin_set,
)
from circuit_synth.kicad.sch_gen.local_wiring.router import LabelAnchor, Router, Segment
from circuit_synth.kicad.sch_gen.local_wiring.wires import WiringResult


def N(name, *pins, power=False):
    return NetInfo(name, power, tuple(PinRef(r, p) for r, p in pins))


def _resolve_by_number(pins, identifier):
    """Minimal pin resolver: match a pin dict by its ``number`` string."""
    return next((p for p in pins if str(p.get("number")) == identifier), None)


# --- build_net_infos -------------------------------------------------------


def test_build_net_infos_drops_connections_to_refs_with_no_lib_data():
    """A connection to a ref missing from ``lib`` (plan.py's ``data = lib.get(ref)``
    / ``if not data: continue`` branch) is dropped, not raised or KeyError'd."""
    lib = {"R1": {"pins": [{"number": "1"}, {"number": "2"}]}}
    nets = [("NET1", False, [("UNKNOWN_REF", "1"), ("R1", "1")])]

    out = build_net_infos(nets, lib, _resolve_by_number)

    assert out == [N("NET1", ("R1", "1"))]


def test_build_net_infos_drops_connections_whose_pin_identifier_does_not_resolve():
    """A connection whose identifier ``resolve_pin`` can't find (the
    ``pin = resolve_pin(...)`` / ``if pin is None: continue`` branch) is
    dropped rather than crashing on ``pin.get("number")``."""
    lib = {"R1": {"pins": [{"number": "1"}, {"number": "2"}]}}
    nets = [("NET2", False, [("R1", "99")])]

    out = build_net_infos(nets, lib, _resolve_by_number)

    assert out == [N("NET2")]


def test_build_net_infos_preserves_power_flag_and_dedupes_pins():
    lib = {"R1": {"pins": [{"number": "1"}, {"number": "2"}]}}
    # The same (ref, identifier) connection listed twice must not duplicate
    # the resulting PinRef.
    nets = [("GND", True, [("R1", "2"), ("R1", "2")])]

    out = build_net_infos(nets, lib, _resolve_by_number)

    assert out == [N("GND", ("R1", "2"), power=True)]


# --- pin_count ---------------------------------------------------------


def test_pin_count_dedupes_duplicate_pin_numbers():
    """Multi-unit symbols repeat pin numbers across sub-units; pin_count must
    count distinct numbers, not raw pin dict entries."""
    lib_data = {
        "pins": [
            {"number": "1"},
            {"number": "2"},
            {"number": "1"},  # duplicate, e.g. a second unit's pin 1
        ]
    }

    assert pin_count(lib_data) == 2


def test_pin_count_empty_when_no_pins():
    assert pin_count({"pins": []}) == 0
    assert pin_count({}) == 0


# --- center_layout -------------------------------------------------------


def _single_member_layout(bbox: Rect) -> GroupLayout:
    return GroupLayout(
        hub="U1",
        placed={"U1": Placed("U1", 0.0, 0.0, 0)},
        bbox=bbox,
    )


def test_center_layout_snaps_translation_to_2_54mm():
    layout = _single_member_layout(Rect(-2.0, -3.0, 2.0, 3.0))  # center (0, 0)
    target_x, target_y = 10.3, -7.6  # not multiples of TRANSLATE_GRID

    centered = center_layout(layout, target_x, target_y)

    dx = snap(target_x, TRANSLATE_GRID)
    dy = snap(target_y, TRANSLATE_GRID)
    assert centered.bbox.center == pytest.approx((dx, dy))
    assert centered.placed["U1"].x == round(dx, 4)
    assert centered.placed["U1"].y == round(dy, 4)
    # The requested target is not itself grid-aligned; snapping must have
    # actually moved the result off of it to prove this isn't a no-op copy.
    assert (dx, dy) != (target_x, target_y)


def test_center_layout_is_a_no_op_when_already_centered_on_a_grid_point():
    layout = _single_member_layout(Rect(-2.0, -3.0, 2.0, 3.0))
    centered = center_layout(layout, 0.0, 0.0)
    assert centered.bbox.center == (0.0, 0.0)
    assert centered.placed["U1"].x == 0.0
    assert centered.placed["U1"].y == 0.0


# --- label_predicate -------------------------------------------------------


def _layout(members):
    return GroupLayout(
        hub="U1",
        placed={ref: Placed(ref, 0.0, 0.0, 0) for ref in members},
        bbox=Rect(0.0, 0.0, 0.0, 0.0),
    )


def test_label_predicate_false_for_a_net_fully_inside_the_group():
    layout = _layout({"U1", "R1"})
    nets = [N("ADJ", ("U1", "1"), ("R1", "2"))]

    needs_label = label_predicate(layout, nets, shared_names=set())

    assert needs_label("ADJ") is False


def test_label_predicate_true_for_a_net_with_a_pin_outside_the_group_but_not_globally_shared():
    """This is the branch Task 7's review found untestable: a net that has a
    pin on a ref outside this group's placed members, on the same sheet,
    that is *not* in ``shared_names`` (so the only reason it needs a label is
    the "leaves this group" check, not the "leaves this sheet" check)."""
    layout = _layout({"U1", "R1"})
    nets = [N("VOUT", ("U1", "2"), ("R1", "1"), ("J1", "1"))]

    needs_label = label_predicate(layout, nets, shared_names=set())

    assert needs_label("VOUT") is True


def test_label_predicate_true_for_a_globally_shared_net_even_if_fully_inside_the_group():
    layout = _layout({"U1", "R1"})
    nets = [N("ADJ", ("U1", "1"), ("R1", "2"))]

    needs_label = label_predicate(layout, nets, shared_names={"ADJ"})

    assert needs_label("ADJ") is True


def test_label_predicate_false_for_a_net_not_present_at_all():
    layout = _layout({"U1", "R1"})
    nets = [N("ADJ", ("U1", "1"), ("R1", "2"))]

    needs_label = label_predicate(layout, nets, shared_names=set())

    assert needs_label("SOME_OTHER_NET") is False


# --- plan_links / route_sheet_links / wired_pin_set -----------------------

# AMS1117's pin 2 faces right and LM317's pin 3 faces left (see
# test_links.py's module docstring), so a net between them routes as one
# straight trunk down the gap between their items -- the only scene shape
# these orchestration tests need.


def _mid_scene(gap: float = 15.0):
    """(placed, lib, nets, items) for AMS1117 (U1) and LM317 (U2) on net MID."""
    nets = [N("MID", ("U1", "2"), ("U2", "3"))]
    return link_scene({"U1": AMS1117, "U2": LM317}, nets, gap=gap)


def _mid_pin_counts(lib):
    return {ref: pin_count(data) for ref, data in lib.items()}


def _trunk_ends(placed, lib, nets, items):
    """The two escape points of the MID link's straight trunk."""
    router = Router(
        placed,
        lib,
        nets,
        usable_area("A4"),
        keepouts={key: item.keepout for key, item in items.items()},
    )
    _, esc_a = escape(router, PinRef("U1", "2"), items["U1_U1"])
    _, esc_b = escape(router, PinRef("U2", "3"), items["U2_U1"])
    return esc_a, esc_b


def _dummy_group(hub: str = "U1") -> Group:
    return Group(hub, [])


def _dummy_layout(hub: str = "U1") -> GroupLayout:
    return GroupLayout(hub=hub, placed={}, bbox=Rect(0.0, 0.0, 0.0, 0.0))


def test_plan_links_derives_wired_and_routed_nets_from_routed_groups():
    # a RoutedGroup whose wiring already wired net "MID" -> no link for MID
    placed, lib, nets, items = _mid_scene()
    pin_counts = _mid_pin_counts(lib)
    wiring = WiringResult(
        segments=[Segment(0.0, 0.0, 2.54, 0.0, "MID")],
        wired_pins={PinRef("U1", "2"), PinRef("U2", "3")},
    )
    routed = RoutedGroup(_dummy_group(), _dummy_layout(), wiring)

    assert plan_links(items, nets, pin_counts, [routed]) == []


def test_plan_links_finds_a_link_when_no_group_touched_the_net():
    placed, lib, nets, items = _mid_scene()
    pin_counts = _mid_pin_counts(lib)

    assert [l.net for l in plan_links(items, nets, pin_counts, [])] == ["MID"]


def test_route_sheet_links_wires_a_link():
    placed, lib, nets, items = _mid_scene()
    links = [Link("MID", PinRef("U1", "2"), PinRef("U2", "3"))]
    area = usable_area("A4")

    rl = route_sheet_links(links, items, placed, lib, nets, area, [], set())

    assert rl.wiring.wired_pins == {PinRef("U1", "2"), PinRef("U2", "3")}


def test_route_sheet_links_seeds_the_router_with_group_segments():
    # a group segment of another net lies across the only straight trunk
    placed, lib, nets, items = _mid_scene()
    links = [Link("MID", PinRef("U1", "2"), PinRef("U2", "3"))]
    area = usable_area("A4")
    esc_a, esc_b = _trunk_ends(placed, lib, nets, items)
    blocker = Segment(esc_a[0], esc_a[1], esc_b[0], esc_b[1], "OTHER")
    routed = RoutedGroup(
        _dummy_group(), _dummy_layout(), WiringResult(segments=[blocker])
    )

    rl = route_sheet_links(links, items, placed, lib, nets, area, [routed], set())

    assert rl.wiring.wired_pins == set()


def _on_segment(point, seg) -> bool:
    """True if ``point`` lies on the axis-aligned segment ``seg``."""
    eps = 1e-6
    return (
        min(seg.x1, seg.x2) - eps <= point[0] <= max(seg.x1, seg.x2) + eps
        and min(seg.y1, seg.y2) - eps <= point[1] <= max(seg.y1, seg.y2) + eps
    )


def test_route_sheet_links_seeds_group_label_anchors_as_foreign_points():
    # a group LabelAnchor for net "OTHER" sits on the straight trunk, so the
    # link has to leave it: the same scene routes straight through that point
    # when no anchor is seeded
    placed, lib, nets, items = _mid_scene()
    links = [Link("MID", PinRef("U1", "2"), PinRef("U2", "3"))]
    area = usable_area("A4")
    esc_a, esc_b = _trunk_ends(placed, lib, nets, items)
    sign = 1.0 if esc_b[0] > esc_a[0] else -1.0
    point = (esc_a[0] + sign * GRID, esc_a[1])  # strictly inside the trunk
    anchor = LabelAnchor("OTHER", point[0], point[1], 0.0)
    routed = RoutedGroup(_dummy_group(), _dummy_layout(), WiringResult(labels=[anchor]))

    clear = route_sheet_links(links, items, placed, lib, nets, area, [], set())
    rl = route_sheet_links(links, items, placed, lib, nets, area, [routed], set())

    assert any(_on_segment(point, s) for s in clear.wiring.segments)
    assert not any(_on_segment(point, s) for s in rl.wiring.segments)
    # the detour is a real route, not a fallback to labels
    assert rl.wiring.wired_pins == {PinRef("U1", "2"), PinRef("U2", "3")}
    assert len(rl.wiring.segments) > len(clear.wiring.segments)


def test_route_sheet_links_returns_no_group_segments():
    placed, lib, nets, items = _mid_scene()
    links = [Link("MID", PinRef("U1", "2"), PinRef("U2", "3"))]
    area = usable_area("A4")
    far = Segment(250.0, 150.0, 252.54, 150.0, "OTHER")  # nowhere near MID
    routed = RoutedGroup(_dummy_group(), _dummy_layout(), WiringResult(segments=[far]))

    rl = route_sheet_links(links, items, placed, lib, nets, area, [routed], set())

    assert all(s not in routed.wiring.segments for s in rl.wiring.segments)
    # and the far-away group wire did not stop the link from routing
    assert rl.wiring.wired_pins == {PinRef("U1", "2"), PinRef("U2", "3")}


def test_shared_name_makes_a_link_net_labelled():
    placed, lib, nets, items = _mid_scene()
    links = [Link("MID", PinRef("U1", "2"), PinRef("U2", "3"))]
    area = usable_area("A4")

    rl = route_sheet_links(links, items, placed, lib, nets, area, [], {"MID"})

    assert [a.net for a in rl.wiring.labels] == ["MID"]


def test_wired_pin_set_includes_link_pins():
    placed, lib, nets, items = _mid_scene()
    links = [Link("MID", PinRef("U1", "2"), PinRef("U2", "3"))]
    area = usable_area("A4")
    rl = route_sheet_links(links, items, placed, lib, nets, area, [], set())

    assert ("U1", "2") in wired_pin_set([], rl)


def test_wired_pin_set_without_links_is_unchanged():
    wiring = WiringResult(wired_pins={PinRef("U1", "2"), PinRef("R1", "1")})
    routed = RoutedGroup(_dummy_group(), _dummy_layout(), wiring)

    assert wired_pin_set([routed]) == {("U1", "2"), ("R1", "1")}


def test_route_sheet_links_builds_keepouts_in_sorted_key_order(monkeypatch):
    # determinism: Router.blocked's rejection message depends on dict order
    import circuit_synth.kicad.sch_gen.local_wiring.plan as plan_module

    placed, lib, nets, items = _mid_scene()
    links = [Link("MID", PinRef("U1", "2"), PinRef("U2", "3"))]
    area = usable_area("A4")
    captured = {}

    class _RecordingRouter(Router):
        def __init__(self, *args, **kwargs):
            captured["keepouts"] = kwargs.get("keepouts")
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(plan_module, "Router", _RecordingRouter)

    plan_module.route_sheet_links(links, items, placed, lib, nets, area, [], set())

    assert list(captured["keepouts"]) == sorted(items)
