"""Tests for wire routing inside a local-wiring group (real KiCad symbol data)."""

import logging
from dataclasses import replace

import pytest
from local_wiring_cases import (
    GROUP_FIXTURES,
    N,
    R,
    adjacent_pins,
    assert_wiring_is_electrically_sound,
    bridge_across_hub,
    divider,
    ldo_decoupling,
    two_hub_pins_one_net,
    two_sided_header,
    wide_header,
    wide_header_with_third_pin,
)

from circuit_synth.kicad.kicad_symbol_cache import SymbolLibCache
from circuit_synth.kicad.sch_gen.local_wiring import wires
from circuit_synth.kicad.sch_gen.local_wiring.geometry import pin_position
from circuit_synth.kicad.sch_gen.local_wiring.groups import PinRef
from circuit_synth.kicad.sch_gen.local_wiring.layout import Placed, translate
from circuit_synth.kicad.sch_gen.local_wiring.wires import (
    MAX_JOIN_LENGTH,
    LabelAnchor,
    Segment,
    WiringResult,
    body_rect,
    route_group,
)

ALWAYS = lambda net: True  # noqa: E731
NEVER = lambda net: False  # noqa: E731


def endpoints(seg: Segment):
    return [(seg.x1, seg.y1), (seg.x2, seg.y2)]


def on_segment(pt, seg: Segment, interior: bool = False) -> bool:
    x, y = pt
    inside = (
        min(seg.x1, seg.x2) - 1e-6 <= x <= max(seg.x1, seg.x2) + 1e-6
        and min(seg.y1, seg.y2) - 1e-6 <= y <= max(seg.y1, seg.y2) + 1e-6
    )
    if not inside or not interior:
        return inside
    return all(abs(x - ex) + abs(y - ey) > 1e-6 for ex, ey in endpoints(seg))


def pin_point(layout, lib, ref, number):
    p = layout.placed[ref]
    pin = next(q for q in lib[ref]["pins"] if q["number"] == number)
    return pin_position(p.x, p.y, p.rotation, pin)


def with_layout(layout, placed=None, demoted=None):
    """Copy of ``layout`` with ``placed`` entries replaced and ``demoted`` added."""
    new_placed = dict(layout.placed)
    for ref, p in (placed or {}).items():
        if p is None:
            new_placed.pop(ref)
        else:
            new_placed[ref] = p
    fan = {ref: path for ref, path in layout.fan.items() if ref in new_placed}
    return replace(
        layout,
        placed=new_placed,
        demoted=set(layout.demoted) | set(demoted or ()),
        fan=fan,
    )


def test_divider_adj_net_fully_wired():
    group, lib, nets, layout = divider()
    result = route_group(layout, group, lib, nets, NEVER)
    assert isinstance(result, WiringResult)
    adj = [s for s in result.segments if s.net == "ADJ"]
    assert len(adj) >= 2
    assert {PinRef("U1", "1"), PinRef("R1", "2"), PinRef("R2", "1")} <= (
        result.wired_pins
    )
    assert_wiring_is_electrically_sound(result, layout, lib, nets)


def test_junction_where_branch_lands_mid_segment():
    group, lib, nets, layout = divider()
    # R1 vertical to the right of the hub: pin 2 at (10.16, 11.43), level with
    # the middle of the U1.ADJ -> R2.1 stub that runs along x = 0.
    moved = with_layout(layout, placed={"R1": Placed("R1", 10.16, 7.62, 0)})
    assert pin_point(moved, lib, "R1", "2") == pytest.approx((10.16, 11.43))
    result = route_group(moved, group, lib, nets, NEVER)
    assert PinRef("R1", "2") in result.wired_pins
    assert result.junctions == [pytest.approx((0.0, 11.43))]
    for j in result.junctions:
        inside = [s for s in result.segments if on_segment(j, s, interior=True)]
        ends = [s for s in result.segments if j in map(tuple, endpoints(s))]
        assert inside or len(ends) >= 3
        assert {s.net for s in inside + ends} == {"ADJ"}
    assert_wiring_is_electrically_sound(result, moved, lib, nets)


@pytest.mark.parametrize("name", sorted(GROUP_FIXTURES))
def test_segments_never_touch_foreign_pins(name):
    group, lib, nets, layout = GROUP_FIXTURES[name]()
    pin_net = {(p.ref, p.pin): n.name for n in nets for p in n.pins}
    for needs in (ALWAYS, NEVER):
        result = route_group(layout, group, lib, nets, needs)
        for ref, p in layout.placed.items():
            for pin in lib[ref]["pins"]:
                pt = pin_position(p.x, p.y, p.rotation, pin)
                net = pin_net.get((ref, pin["number"]))
                for seg in result.segments:
                    if on_segment(pt, seg):
                        assert seg.net == net, (name, ref, pin["number"], seg)


@pytest.mark.parametrize("name", sorted(GROUP_FIXTURES))
@pytest.mark.parametrize("needs", [ALWAYS, NEVER], ids=["label", "internal"])
def test_every_fixture_is_electrically_sound(name, needs):
    group, lib, nets, layout = GROUP_FIXTURES[name]()
    result = route_group(layout, group, lib, nets, needs)
    assert_wiring_is_electrically_sound(result, layout, lib, nets)


@pytest.mark.parametrize("name", sorted(GROUP_FIXTURES))
def test_label_anchor_when_net_needs_label(name):
    group, lib, nets, layout = GROUP_FIXTURES[name]()
    result = route_group(layout, group, lib, nets, ALWAYS)
    wired_nets = {s.net for s in result.segments}
    assert sorted(lab.net for lab in result.labels) == sorted(wired_nets)
    for lab in result.labels:
        assert isinstance(lab, LabelAnchor)
        stub = [
            s
            for s in result.segments
            if s.net == lab.net and (lab.x, lab.y) in map(tuple, endpoints(s))
        ]
        assert len(stub) == 1
        assert abs(stub[0].x1 - stub[0].x2) + abs(stub[0].y1 - stub[0].y2) == (
            pytest.approx(2.54)
        )
        # rotation points away from the wire the stub hangs off
        dx = lab.x - (stub[0].x1 + stub[0].x2 - lab.x)
        dy = lab.y - (stub[0].y1 + stub[0].y2 - lab.y)
        expected = {(1, 0): 0, (0, -1): 90, (-1, 0): 180, (0, 1): 270}
        key = (int(round(dx / 2.54)), int(round(dy / 2.54)))
        assert lab.rotation == expected[key]


@pytest.mark.parametrize("name", sorted(GROUP_FIXTURES))
def test_no_label_anchor_for_internal_net(name):
    group, lib, nets, layout = GROUP_FIXTURES[name]()
    result = route_group(layout, group, lib, nets, NEVER)
    assert result.labels == []


def test_unwire_net_when_label_does_not_fit():
    group, lib, nets, layout = divider()
    lib = dict(lib)
    # Two unconnected resistors lying across both sides of the VOUT wire's
    # midpoint (11.43, 0); their bodies block either 2.54 mm label stub.
    lib["X1"] = lib["X2"] = SymbolLibCache.get_symbol_data(R)
    blocked = with_layout(
        layout,
        placed={
            "X1": Placed("X1", 11.43, -2.54, 90),
            "X2": Placed("X2", 11.43, 2.54, 90),
        },
    )
    baseline = route_group(blocked, group, lib, nets, NEVER)
    assert {PinRef("U1", "2"), PinRef("R1", "1")} <= baseline.wired_pins

    result = route_group(blocked, group, lib, nets, ALWAYS)
    assert not [s for s in result.segments if s.net == "VOUT"]
    assert PinRef("U1", "2") not in result.wired_pins
    assert PinRef("R1", "1") not in result.wired_pins
    assert "VOUT" not in {lab.net for lab in result.labels}
    assert {PinRef("U1", "1"), PinRef("R2", "1")} <= result.wired_pins
    assert_wiring_is_electrically_sound(result, blocked, lib, nets)


def test_unwired_group_pin_forces_label_on_wired_net():
    """R9: a demoted satellite's pin is labelled, so its wired net needs a label."""
    group, lib, nets, layout = divider()
    no_r1 = with_layout(layout, placed={"R1": None}, demoted={"R1"})
    result = route_group(no_r1, group, lib, nets, NEVER)
    assert result.wired_pins == {PinRef("U1", "1"), PinRef("R2", "1")}
    assert [lab.net for lab in result.labels] == ["ADJ"]
    assert {s.net for s in result.segments} == {"ADJ"}
    assert_wiring_is_electrically_sound(result, no_r1, lib, nets)


def test_single_pin_net_produces_no_segments():
    """R10: J1.2 is the only placed pin of SIG_2 (R2 demoted)."""
    group, lib, nets, layout = adjacent_pins()
    # R2 now gets a fan slot; demote it by hand to keep SIG_2 single-pin.
    layout = with_layout(layout, placed={"R2": None}, demoted={"R2"})
    result = route_group(layout, group, lib, nets, ALWAYS)
    assert PinRef("J1", "2") not in result.wired_pins
    assert not [s for s in result.segments if s.net == "SIG_2"]
    assert {PinRef("J1", "1"), PinRef("R1", "1")} <= result.wired_pins


def test_power_nets_never_wired():
    group, lib, nets, layout = ldo_decoupling()
    result = route_group(layout, group, lib, nets, ALWAYS)
    assert "GND" not in {s.net for s in result.segments}
    assert PinRef("U1", "1") not in result.wired_pins
    assert {s.net for s in result.segments} == {"VIN", "VOUT"}


def test_bridge_second_pin_routed_to_hub():
    group, lib, nets, layout = bridge_across_hub()
    result = route_group(layout, group, lib, nets, NEVER)
    assert result.wired_pins == {
        PinRef("U1", "1"),
        PinRef("C1", "2"),
        PinRef("U1", "2"),
        PinRef("C1", "1"),
    }
    assert_wiring_is_electrically_sound(result, layout, lib, nets)


def test_translated_layout_translates_wiring():
    group, lib, nets, layout = divider()
    base = route_group(layout, group, lib, nets, ALWAYS)
    moved = route_group(translate(layout, 25.4, 50.8), group, lib, nets, ALWAYS)
    assert len(moved.segments) == len(base.segments)
    for a, b in zip(moved.segments, base.segments):
        assert a.net == b.net
        assert (a.x1, a.y1, a.x2, a.y2) == pytest.approx(
            (b.x1 + 25.4, b.y1 + 50.8, b.x2 + 25.4, b.y2 + 50.8)
        )
    assert moved.wired_pins == base.wired_pins
    assert len(moved.labels) == len(base.labels)


def test_body_rect_excludes_pin_endpoints():
    lib = SymbolLibCache.get_symbol_data("Regulator_Linear:LM317_TO-220")
    body = body_rect(lib, 0)
    for pin in lib["pins"]:
        x, y = pin_position(0, 0, 0, pin)
        on_edge = x in (body.x1, body.x2) or y in (body.y1, body.y2)
        assert body.contains(x, y) and on_edge


def test_label_stub_uses_other_side_and_stays_in_bbox():
    group, lib, nets, layout = divider()
    # VOUT runs along y = 0; the first-choice stub (up, to y = -2.54) would
    # leave this tightened bbox, so the stub goes down instead.
    tight = replace(layout, bbox=replace(layout.bbox, y1=-1.27))
    result = route_group(tight, group, lib, nets, ALWAYS)
    vout = [lab for lab in result.labels if lab.net == "VOUT"]
    assert [(v.x, v.y, v.rotation) for v in vout] == [(11.43, 2.54, 270.0)]
    for seg in result.segments:
        assert tight.bbox.contains(seg.x1, seg.y1)
        assert tight.bbox.contains(seg.x2, seg.y2)
    assert_wiring_is_electrically_sound(result, tight, lib, nets)


@pytest.mark.parametrize("name", sorted(GROUP_FIXTURES))
def test_random_placements_stay_electrically_sound(name):
    """Scatter the satellites (overlaps allowed); wiring must never short or break."""
    import random

    group, lib, nets, layout = GROUP_FIXTURES[name]()
    rng = random.Random(name)
    for _ in range(40):
        placed = {
            ref: Placed(
                ref,
                rng.randint(-12, 12) * 2.54,
                rng.randint(-12, 12) * 2.54,
                rng.choice([0, 90, 180, 270]),
            )
            for ref in layout.placed
            if ref != group.hub
        }
        scattered = with_layout(layout, placed=placed)
        scattered = replace(
            scattered, bbox=replace(layout.bbox, x1=-60, y1=-60, x2=60, y2=60)
        )
        for needs in (ALWAYS, NEVER):
            result = route_group(scattered, group, lib, nets, needs)
            assert_wiring_is_electrically_sound(result, scattered, lib, nets)


def test_two_islands_on_one_net_are_joined():
    """Stubs on J1.1 and J1.8 (both SIG) start as separate wires; they get joined."""
    group, lib, nets, layout = two_hub_pins_one_net()
    assert layout.demoted == set()
    result = route_group(layout, group, lib, nets, NEVER)
    sig = {PinRef("J1", "1"), PinRef("J1", "8"), PinRef("R1", "1"), PinRef("R2", "1")}
    assert result.wired_pins == sig
    assert len([s for s in result.segments if s.net == "SIG"]) > 2
    assert result.labels == []
    assert_wiring_is_electrically_sound(result, layout, lib, nets)


def test_unjoinable_island_is_unwired_and_net_labelled():
    """A wall of unconnected resistors separates the two SIG stubs."""
    group, lib, nets, layout = two_hub_pins_one_net()
    lib = dict(lib)
    wall = {}
    for n in range(8):
        ref = f"X{n}"
        lib[ref] = SymbolLibCache.get_symbol_data(R)
        wall[ref] = Placed(ref, -8.89 - 7.62 * n, 1.27, 90)
    walled = with_layout(layout, placed=wall)
    result = route_group(walled, group, lib, nets, NEVER)
    assert result.wired_pins == {PinRef("J1", "1"), PinRef("R1", "1")}
    # R9: J1.8 and R2.1 fall back to labels, so the wired island needs one too
    assert [lab.net for lab in result.labels] == ["SIG"]
    assert_wiring_is_electrically_sound(result, walled, lib, nets)


def _join_case(x: float, y: float):
    """Net SIG = J1.1, R1.1 (stub) and a loose resistor X pin 1 placed at (x, y).

    X sits above and to the left of the hub, far from every other part, so the
    router area (enlarged here) never limits the join. Returns
    ``(group, lib, nets, layout)``.
    """
    group, lib, _, layout = two_hub_pins_one_net()
    nets = [
        N("SIG", ("J1", "1"), ("R1", "1"), ("X", "1")),
        N("A", ("R1", "2")),
        N("B", ("R2", "2")),
        N("Y", ("X", "2")),
    ]
    lib = dict(lib)
    lib["X"] = SymbolLibCache.get_symbol_data(R)
    placed = with_layout(layout, placed={"X": Placed("X", x, y, 0)})
    placed = replace(
        placed, bbox=replace(layout.bbox, x1=-300, y1=-300, x2=300, y2=300)
    )
    return group, lib, nets, placed


def _sig_length(result) -> float:
    """Total wire length of net SIG."""
    return sum(
        abs(s.x2 - s.x1) + abs(s.y2 - s.y1) for s in result.segments if s.net == "SIG"
    )


X1 = PinRef("X", "1")


def test_far_island_is_labelled_not_joined():
    """A third pin whose join would exceed MAX_JOIN_LENGTH stays on a label."""
    group, lib, nets, layout = _join_case(-40.64, -50.8)
    result = route_group(layout, group, lib, nets, NEVER)
    assert result.wired_pins == {PinRef("J1", "1"), PinRef("R1", "1")}
    assert X1 not in result.wired_pins
    assert [lab.net for lab in result.labels] == ["SIG"]
    assert _sig_length(result) < MAX_JOIN_LENGTH
    assert_wiring_is_electrically_sound(result, layout, lib, nets)


def test_near_island_is_still_joined():
    """The same net with the third pin well inside the cap is joined as before."""
    group, lib, nets, layout = _join_case(0.0, -30.48)
    result = route_group(layout, group, lib, nets, NEVER)
    assert result.wired_pins == {PinRef("J1", "1"), PinRef("R1", "1"), X1}
    assert result.labels == []
    assert_wiring_is_electrically_sound(result, layout, lib, nets)


def test_join_at_the_cap_is_accepted(monkeypatch):
    """A join exactly as long as the cap is accepted; one grid step over is not.

    No satellite position makes a join exactly 60.0 mm (pin offsets are not
    multiples of the 1.27 mm grid), so the cap is set to the measured length
    of a real join and then to one grid step below it.
    """
    group, lib, nets, layout = _join_case(0.0, -50.8)
    monkeypatch.setattr(wires, "MAX_JOIN_LENGTH", 1000.0)
    base = _sig_length(route_group(layout, group, lib, nets, NEVER))
    stub = 7.62  # the J1.1-R1.1 stub that exists without the join
    join = base - stub
    assert 0 < join < 100

    monkeypatch.setattr(wires, "MAX_JOIN_LENGTH", join)
    at_cap = route_group(layout, group, lib, nets, NEVER)
    assert X1 in at_cap.wired_pins
    assert_wiring_is_electrically_sound(at_cap, layout, lib, nets)

    monkeypatch.setattr(wires, "MAX_JOIN_LENGTH", join - 1.27)
    over = route_group(layout, group, lib, nets, NEVER)
    assert X1 not in over.wired_pins
    assert [lab.net for lab in over.labels] == ["SIG"]
    assert_wiring_is_electrically_sound(over, layout, lib, nets)


def test_join_cap_value():
    """The cap is 60 mm."""
    assert MAX_JOIN_LENGTH == 60.0


def _fan_pins(group, layout):
    """Hub and own pins of the satellites that have a stored fan path."""
    pins = set()
    for sat in group.satellites:
        if sat.ref in layout.fan:
            pins.update((PinRef(sat.ref, sat.own_pin), sat.anchor))
    return pins


@pytest.mark.parametrize(
    "builder", [wide_header, lambda: wide_header(n=4), two_sided_header]
)
def test_fan_satellites_are_wired_without_labels(builder):
    group, lib, nets, layout = builder()
    assert layout.fan
    result = route_group(layout, group, lib, nets, NEVER)
    assert _fan_pins(group, layout) <= result.wired_pins
    fanned = {r for r in layout.fan}
    assert not [
        lab
        for lab in result.labels
        if lab.net in {s.net for s in group.satellites if s.ref in fanned}
    ]
    assert_wiring_is_electrically_sound(result, layout, lib, nets)


def test_every_satellite_of_small_and_two_sided_headers_is_fanned():
    for builder in (lambda: wide_header(n=4), two_sided_header):
        group, lib, nets, layout = builder()
        sats = {s.ref for s in group.satellites}
        assert sats <= set(layout.fan)


def test_wide_header_every_net_is_wired():
    group, lib, nets, layout = wide_header(n=4)
    result = route_group(layout, group, lib, nets, NEVER)
    for i in range(1, 5):
        assert {PinRef("J1", str(i)), PinRef(f"R{i}", "1")} <= result.wired_pins
    assert result.labels == []
    assert_wiring_is_electrically_sound(result, layout, lib, nets)


def test_wide_header_with_net_label_keeps_one_label_per_net():
    group, lib, nets, layout = wide_header(n=4)
    result = route_group(layout, group, lib, nets, ALWAYS)
    labelled = [lab.net for lab in result.labels]
    assert len(labelled) == len(set(labelled))
    assert {f"vdd_io_c_1v8_{i}" for i in range(1, 5)} <= set(labelled)
    assert_wiring_is_electrically_sound(result, layout, lib, nets)


def test_stale_fan_path_is_ignored():
    group, lib, nets, layout = two_sided_header()
    ref = "R1"
    assert ref in layout.fan
    old = layout.placed[ref]
    moved = with_layout(
        layout, placed={ref: Placed(ref, old.x + 12.7, old.y + 25.4, old.rotation)}
    )
    assert ref in moved.fan
    result = route_group(moved, group, lib, nets, NEVER)
    # step 2 may still join the moved pin; the stale path itself is not drawn
    stale_end = moved.fan[ref][-1]
    assert not any(
        stale_end in endpoints(seg)
        for seg in result.segments
        if seg.net == "vdd_io_c_1v8_1"
    )
    assert_wiring_is_electrically_sound(result, moved, lib, nets)


def test_two_sided_header_is_electrically_sound():
    group, lib, nets, layout = two_sided_header()
    for needs in (ALWAYS, NEVER):
        result = route_group(layout, group, lib, nets, needs)
        assert_wiring_is_electrically_sound(result, layout, lib, nets)


@pytest.mark.parametrize("builder", [wide_header, two_sided_header])
def test_straight_fan_paths_are_not_reported_as_rejected(builder, caplog):
    """A straight fan path is already wired in step 1; step 1b must skip it."""
    group, lib, nets, layout = builder()
    with caplog.at_level(
        logging.DEBUG, logger="circuit_synth.kicad.sch_gen.local_wiring"
    ):
        result = route_group(layout, group, lib, nets, NEVER)
    assert not [r for r in caplog.records if "rejected by the router" in r.getMessage()]
    assert _fan_pins(group, layout) <= result.wired_pins
    assert_wiring_is_electrically_sound(result, layout, lib, nets)


def _wired_pin_pieces(result, layout, lib, net, pins) -> int:
    """Number of connected pieces ``pins`` form through the segments of ``net``.

    Segments are connected where an endpoint of one lies on the other; a pin
    joins every segment it lies on.
    """
    segs = [s for s in result.segments if s.net == net]
    parent = list(range(len(segs) + len(pins)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(segs):
        for j in range(i + 1, len(segs)):
            b = segs[j]
            if any(on_segment(p, b) for p in endpoints(a)) or any(
                on_segment(p, a) for p in endpoints(b)
            ):
                parent[find(i)] = find(j)
    for k, pin in enumerate(pins):
        pt = pin_point(layout, lib, pin.ref, pin.pin)
        touching = [i for i, s in enumerate(segs) if on_segment(pt, s)]
        assert touching, f"wired pin {pin} touches no segment"
        for i in touching:
            parent[find(len(segs) + k)] = find(i)
    return len({find(len(segs) + k) for k in range(len(pins))})


@pytest.mark.parametrize("needs", [ALWAYS, NEVER], ids=["label", "no_label"])
def test_fanned_net_with_third_pin_is_one_piece(needs):
    """A net with a fanned pin and a second hub pin stays electrically one piece."""
    group, lib, nets, layout = wide_header_with_third_pin()
    assert "R1" in layout.fan
    result = route_group(layout, group, lib, nets, needs)
    assert_wiring_is_electrically_sound(result, layout, lib, nets)
    net = "vdd_io_c_1v8_1"
    assert PinRef("R1", "1") in result.wired_pins
    wired = [
        p for p in next(n for n in nets if n.name == net).pins if p in result.wired_pins
    ]
    assert PinRef("J1", "1") in wired
    assert _wired_pin_pieces(result, layout, lib, net, wired) == 1
