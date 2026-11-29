"""Tests for bus stub geometry."""

import math

import pytest

from circuit_synth.core.bus import BusRef
from circuit_synth.kicad.sch_gen import bus_drawing
from circuit_synth.kicad.sch_gen.bus_drawing import _label_text_rect, stub

ANCHOR = (58.42, 21.59)
D4 = ["D0", "D1", "D2", "D3"]


def _on_seg(p, seg):
    x, y = p
    x1, y1, x2, y2 = seg
    return (
        min(x1, x2) - 1e-6 <= x <= max(x1, x2) + 1e-6
        and min(y1, y2) - 1e-6 <= y <= max(y1, y2) + 1e-6
    )


def _on_grid(v):
    return abs(v / 1.27 - round(v / 1.27)) < 1e-6


def _all_coords(d):
    out = []
    for s in (*d.bus_segments, *d.member_wires):
        out += list(s)
    for ax, ay, sx, sy in d.entries:
        out += [ax, ay, ax + sx, ay + sy]
    for lab in (d.bus_label, *d.member_labels):
        out += [lab.x, lab.y]
    return out


def _check_invariants(d, members):
    assert len(d.entries) == len(members) == len(d.member_wires)
    starts = set()
    for ax, ay, sx, sy in d.entries:
        assert any(_on_seg((ax, ay), s) for s in d.bus_segments)
        assert abs(abs(sx) - 2.54) < 1e-6 and abs(abs(sy) - 2.54) < 1e-6
        far = (round(ax + sx, 4), round(ay + sy, 4))
        hits = [w for w in d.member_wires if (round(w[0], 4), round(w[1], 4)) == far]
        assert len(hits) == 1
        starts.add((ax, ay))
    assert len(starts) == len(members)
    assert [m.text for m in d.member_labels] == list(members)
    for lab, wire in zip(d.member_labels, d.member_wires):
        assert (lab.x, lab.y) == (wire[2], wire[3])
    assert all(_on_grid(v) for v in _all_coords(d))


def test_stub_on_grid():
    d = stub(ANCHOR, (1, 0), "D[0..3]", D4)
    assert all(_on_grid(v) for v in _all_coords(d))


def test_stub_entries_touch_bus_and_wires():
    d = stub(ANCHOR, (1, 0), "D[0..3]", D4)
    _check_invariants(d, D4)
    assert len({(e[0], e[1]) for e in d.entries}) == 4


def test_stub_labels():
    d = stub(ANCHOR, (1, 0), "D[0..3]", D4)
    assert d.bus_label.text == "D[0..3]"
    assert _on_seg((d.bus_label.x, d.bus_label.y), d.bus_segments[0])
    assert [m.text for m in d.member_labels] == D4
    for lab, wire in zip(d.member_labels, d.member_wires):
        assert (lab.x, lab.y) == (wire[2], wire[3])
    assert d.bus_segments[0][:2] == pytest.approx(ANCHOR)
    assert d.anchor == pytest.approx(ANCHOR)


def test_bare_stub():
    d = stub(ANCHOR, (1, 0), "D[0..3]", [])
    assert d.entries == () and d.member_wires == () and d.member_labels == ()
    assert len(d.bus_segments) == 1
    assert d.bus_label.text == "D[0..3]"


@pytest.mark.parametrize("members", [["EN0"], [f"D{i}" for i in range(32)]])
def test_stub_width_one_and_wide(members):
    d = stub(ANCHOR, (1, 0), "BUS", members)
    _check_invariants(d, members)


def test_stub_outward_left():
    d = stub(ANCHOR, (-1, 0), "D[0..3]", D4)
    _check_invariants(d, D4)
    for s in (*d.bus_segments, *d.member_wires):
        assert s[0] <= ANCHOR[0] + 1e-6 and s[2] <= ANCHOR[0] + 1e-6
    for ax, ay, sx, sy in d.entries:
        assert ax + sx <= ANCHOR[0] + 1e-6


@pytest.mark.parametrize("out", [(1, 0), (-1, 0), (0, 1), (0, -1)])
def test_stub_all_directions_and_bbox(out):
    d = stub(ANCHOR, out, "D[0..3]", D4)
    _check_invariants(d, D4)
    r = d.bbox()
    for s in (*d.bus_segments, *d.member_wires):
        assert r.contains(s[0], s[1]) and r.contains(s[2], s[3])
    for lab in (d.bus_label, *d.member_labels):
        assert r.contains(lab.x, lab.y)
    assert r.width > 0 and r.height > 0


def test_enabled_flag_default():
    assert bus_drawing.ENABLED is True


@pytest.mark.parametrize("out", [(1, 0), (-1, 0), (0, 1), (0, -1)])
def test_bbox_contains_label_text_rects_and_exceeds_segments(out):
    d = stub(ANCHOR, out, "D[0..3]", D4)
    r = d.bbox()
    for lab in (d.bus_label, *d.member_labels):
        t = _label_text_rect(lab)
        for x, y in ((t.x1, t.y1), (t.x2, t.y1), (t.x1, t.y2), (t.x2, t.y2)):
            assert r.contains(x, y), (lab.text, x, y)
    xs = [v for s in (*d.bus_segments, *d.member_wires) for v in (s[0], s[2])]
    ys = [v for s in (*d.bus_segments, *d.member_wires) for v in (s[1], s[3])]
    seg_bounds = (min(xs), min(ys), max(xs), max(ys))
    assert (
        r.x1 < seg_bounds[0]
        or r.y1 < seg_bounds[1]
        or r.x2 > seg_bounds[2]
        or r.y2 > seg_bounds[3]
    )


@pytest.mark.parametrize("out", [(1, 0), (0, 1), (-1, 0), (0, -1)])
def test_bus_label_text_stays_on_lead_clear_of_run(out):
    d = stub(ANCHOR, out, "D[0..3]", D4)
    lead = d.bus_segments[0]
    t = _label_text_rect(d.bus_label)
    ox, oy = out

    def along(x, y):
        return (x - lead[0]) * ox + (y - lead[1]) * oy

    end = along(lead[2], lead[3])
    proj = [along(x, y) for x in (t.x1, t.x2) for y in (t.y1, t.y2)]
    assert min(proj) >= -1e-6, "text starts before the anchor"
    assert max(proj) <= end + 1e-6, "text crosses the turn into the run"
    run = d.bus_segments[1]
    assert (run[0], run[1]) == (lead[2], lead[3])


def test_members_with_pins_keeps_bus_order_and_pinned_only():
    bus = BusRef("D", 4, 0)
    got = bus_drawing.members_with_pins(bus, ["D3", "D0", "D2"], {"D0", "D3", "X"})
    assert got == ["D0", "D3"]


def test_members_with_pins_group_bus_uses_member_order():
    bus = BusRef("USB", 2, 0, members=("USB_P", "USB_N"))
    got = bus_drawing.members_with_pins(bus, ["USB_N", "USB_P"], {"USB_N", "USB_P"})
    assert got == ["USB_P", "USB_N"]


def test_stub_left_of_stays_left_and_below_and_on_pitch():
    d, extent = bus_drawing.stub_left_of(50.8, 25.4, "D[0..3]", D4)
    assert extent.x2 <= 50.8 + 1e-6
    assert extent.y1 >= 25.4 - 1e-6
    assert all(abs(v / 2.54 - round(v / 2.54)) < 1e-6 for v in d.anchor)
    # The hierarchical label is part of the extent, left of the anchor.
    assert extent.x1 < d.anchor[0] - 5


def test_boundary_stubs_clear_neighbour_labels():
    edge, y = 58.42, 22.86
    neighbour = _label_text_rect(
        bus_drawing.LabelSpec("A_VERY_LONG_NET", edge, y + 2.54, 0)
    )
    (d,) = bus_drawing.boundary_stubs([(edge, y, "D[0..3]", D4)], [neighbour])
    assert d.bus_segments[1][0] > neighbour.x2
    rects = bus_drawing.drawing_rects(d)
    assert not any(r.intersects(neighbour) for r in rects)


def test_boundary_stubs_nest_without_touching():
    edge = 58.42
    pins = [
        (edge, 22.86, "A[0..3]", ["A0", "A1", "A2", "A3"]),
        (edge, 25.4, "B[0..1]", ["B0", "B1"]),
    ]
    upper, lower = bus_drawing.boundary_stubs(pins, [])
    assert upper.bus_segments[1][0] > lower.bus_segments[1][0]
    a = bus_drawing.drawing_rects(upper)
    b = bus_drawing.drawing_rects(lower)
    assert not any(r.intersects(o) for r in a for o in b)


def test_bus_groups_needs_two_groups():
    members = ["D0", "D1", "D2"]
    one = {"D0": {"U1"}, "D1": {"U1"}, "D2": {"R1"}}
    assert bus_drawing.bus_groups(members, one, [{"U1", "R1"}]) == []

    spread = {"D0": {"U1", "U2"}, "D1": {"R1"}, "D2": set()}
    got = bus_drawing.bus_groups(members, spread, [{"U2", "R1"}])
    assert sorted((sorted(g), m) for g, m in got) == [
        (["R1", "U2"], ["D0", "D1"]),
        (["U1"], ["D0"]),
    ]


def test_bus_groups_keeps_bus_order():
    members = ["D0", "D1", "D2"]
    pins = {"D2": {"U1", "U2"}, "D0": {"U1", "U2"}}
    got = bus_drawing.bus_groups(members, pins, [])
    assert [m for _, m in got] == [["D0", "D2"], ["D0", "D2"]]


def test_stub_side_majority():
    pins = [(0, 0, (-1, 0)), (0, 2.54, (-1, 0)), (0, 5.08, (-1, 0)), (1, 1, (0, -1))]
    assert bus_drawing.stub_side(pins) == (-1, 0)


def test_stub_side_ties_prefer_right_then_down():
    assert bus_drawing.stub_side([(0, 0, (-1, 0)), (0, 0, (1, 0))]) == (1, 0)
    assert bus_drawing.stub_side([(0, 0, (0, -1)), (0, 0, (0, 1))]) == (0, 1)


def _rect(x1, y1, x2, y2):
    from circuit_synth.kicad.sch_gen.local_wiring.geometry import Rect

    return Rect(x1, y1, x2, y2)


@pytest.mark.parametrize("side", [(1, 0), (-1, 0), (0, 1), (0, -1)])
def test_stub_beside_lands_outside_keepout_on_that_side(side):
    keepout = _rect(50.8, 50.8, 63.5, 63.5)
    d = bus_drawing.stub_beside(keepout, side, "D[0..3]", D4, [keepout])
    assert d is not None
    _check_invariants(d, D4)
    rects = bus_drawing.drawing_rects(d)
    assert not any(r.intersects(keepout) for r in rects)
    cx, cy = d.bbox().center
    kx, ky = keepout.center
    assert (cx - kx) * side[0] + (cy - ky) * side[1] > 0
    # Member wires point back at the group.
    assert (
        d.member_labels[0].rotation == bus_drawing._LABEL_ROTATION[(-side[0], -side[1])]
    )


def test_stub_beside_aligns_first_member_with_pin():
    keepout = _rect(50.8, 50.8, 63.5, 63.5)
    d = bus_drawing.stub_beside(keepout, (-1, 0), "D[0..3]", D4, [keepout], align=53.34)
    assert d.member_labels[0].y == pytest.approx(53.34)
    assert d.bbox().x2 <= keepout.x1


def test_stub_beside_avoids_obstacles():
    keepout = _rect(50.8, 50.8, 63.5, 63.5)
    first = bus_drawing.stub_beside(keepout, (-1, 0), "D[0..3]", D4, [keepout])
    blocker = first.bbox()
    d = bus_drawing.stub_beside(keepout, (-1, 0), "D[0..3]", D4, [keepout, blocker])
    assert d is not None
    assert not any(r.intersects(blocker) for r in bus_drawing.drawing_rects(d))


def test_stub_beside_gives_up_when_no_space():
    keepout = _rect(50.8, 50.8, 63.5, 63.5)
    everything = _rect(-1000, -1000, 1000, 1000)
    assert (
        bus_drawing.stub_beside(keepout, (1, 0), "D[0..3]", D4, [keepout, everything])
        is None
    )


def test_stub_beside_falls_back_when_free_space_is_off_the_group():
    keepout = _rect(50.8, 50.8, 63.5, 63.5)
    # Everything left of the group, level with it and 25 mm beyond, is taken;
    # space is free only far above (beside another part of the sheet) or
    # far to the left (more than a few steps away).
    blocker = _rect(0.0, 25.4, 50.8, 88.9)
    d = bus_drawing.stub_beside(keepout, (-1, 0), "D[0..3]", D4, [keepout, blocker])
    assert d is None


def test_stub_beside_stays_level_with_group():
    keepout = _rect(50.8, 50.8, 63.5, 63.5)
    blocker = _rect(30.48, 45.72, 50.8, 58.42)  # upper half of the left side
    d = bus_drawing.stub_beside(keepout, (-1, 0), "D[0..3]", D4, [keepout, blocker])
    assert d is not None
    ys = [lab.y for lab in d.member_labels]
    assert min(ys) <= keepout.y2 + 2 * 2.54 and max(ys) >= keepout.y1 - 2 * 2.54
    assert d.bbox().x2 >= keepout.x1 - 5 * 2.54


def _pin_row(n=4, x=50.8, y0=25.4, step=2.54, out=(1, 0)):
    """``n`` member pins ``(net, x, y, outward)`` on a vertical line."""
    return [(f"D{i}", x, round(y0 + i * step, 4), out) for i in range(n)]


def test_pin_row_true_and_false():
    assert bus_drawing.pin_row(_pin_row())
    pins = _pin_row()
    net, x, y, _ = pins[2]
    pins[2] = (net, x, y, (0, -1))
    assert not bus_drawing.pin_row(pins)
    assert not bus_drawing.pin_row(_pin_row(step=5.08))


def test_pin_row_other_cases():
    assert not bus_drawing.pin_row([])
    assert not bus_drawing.pin_row(_pin_row(n=1))  # a lone pin is no row
    assert bus_drawing.pin_row(_pin_row(n=2))
    pins = _pin_row()
    net, x, y, out = pins[1]
    pins[1] = (net, x + 2.54, y, out)  # off the line
    assert not bus_drawing.pin_row(pins)
    # Horizontal row of up-facing pins, given out of order.
    row = [(f"D{i}", 30.48 + 2.54 * i, 20.32, (0, -1)) for i in (2, 0, 3, 1)]
    assert bus_drawing.pin_row(row)


def test_bus_hub_tie_and_multi_unit():
    groups = [({"U2"}, D4), ({"U1"}, D4)]
    member_pins = {
        "U2": [(m, str(i + 1)) for i, m in enumerate(D4)],
        "U1": [(m, str(i + 1)) for i, m in enumerate(D4)],
    }
    assert bus_drawing.bus_hub(groups, member_pins, set()) == "U1"
    assert bus_drawing.bus_hub(groups, member_pins, {"U1"}) == "U2"


def test_bus_hub_most_pins_and_natural_order():
    groups = [({"U10", "U9", "R1"}, D4)]
    member_pins = {
        "U10": [(m, str(i)) for i, m in enumerate(D4)],
        "U9": [(m, str(i)) for i, m in enumerate(D4)],
        "R1": [("D0", "1")],
    }
    assert bus_drawing.bus_hub(groups, member_pins, set()) == "U9"
    assert bus_drawing.bus_hub(groups, member_pins, {"U9", "U10"}) == "R1"
    assert bus_drawing.bus_hub(groups, member_pins, {"U9", "U10", "R1"}) is None


@pytest.mark.parametrize("along", [False, True])
@pytest.mark.parametrize("out", [(1, 0), (-1, 0), (0, 1), (0, -1)])
def test_row_wiring_connects_each_pin(out, along):
    if out[0]:
        pins = _pin_row(out=out)
    else:
        pins = [(f"D{i}", round(50.8 + 2.54 * i, 4), 25.4, out) for i in range(4)]
    d = bus_drawing.row_wiring(pins, "D[0..3]", offset=7.62, along=along)
    lead = d.bus_segments[0]
    lead_dir = (
        (lead[0] - lead[2]) / (abs(lead[0] - lead[2]) or 1),
        (lead[1] - lead[3]) / (abs(lead[1] - lead[3]) or 1),
    )
    if along:  # the lead continues the bus line
        assert lead_dir[0] * out[0] + lead_dir[1] * out[1] == 0
    else:  # the lead leaves the row
        assert lead_dir == out
    # The bus label's text lies over the lead, clear of the entries.
    text = _label_text_rect(d.bus_label)
    entry_boxes = [
        (min(ax, ax + sx), min(ay, ay + sy), max(ax, ax + sx), max(ay, ay + sy))
        for ax, ay, sx, sy in d.entries
    ]
    assert not any(
        text.x1 < b[2] and b[0] < text.x2 and text.y1 < b[3] and b[1] < text.y2
        for b in entry_boxes
    )
    assert len(d.entries) == len(d.member_wires) == len(d.member_labels) == 4

    def same(p, q):
        return abs(p[0] - q[0]) < 1e-6 and abs(p[1] - q[1]) < 1e-6

    by_net = {lab.text: (lab, w) for lab, w in zip(d.member_labels, d.member_wires)}
    for net, x, y, _ in pins:
        lab, wire = by_net[net]
        assert same(wire[2:], (x, y)), (wire, x, y)  # wire ends at its pin
        assert _on_seg((lab.x, lab.y), wire)  # label sits on that wire
        assert not same((lab.x, lab.y), (x, y))  # not a pin-level label
        # The wire leaves the pin outward, offset - 2.54 long.
        length = abs(wire[0] - wire[2]) + abs(wire[1] - wire[3])
        assert length == pytest.approx(7.62 - 2.54)
        assert (wire[0] - x) * out[0] + (wire[1] - y) * out[1] > 0
    for (ax, ay, sx, sy), wire in zip(d.entries, d.member_wires):
        assert abs(sx) == pytest.approx(2.54) and abs(sy) == pytest.approx(2.54)
        assert any(_on_seg((ax, ay), s) for s in d.bus_segments)
        assert same((ax + sx, ay + sy), wire[:2])
    assert _on_seg((d.bus_label.x, d.bus_label.y), d.bus_segments[0])
    assert d.anchor == d.bus_segments[0][:2]
    assert all(_on_grid(v) for v in _all_coords(d))
    # The bus stays clear of the pins: every bus point is offset beyond them.
    for seg in d.bus_segments:
        for px, py in (seg[:2], seg[2:]):
            beyond = (px - pins[0][1]) * out[0] + (py - pins[0][2]) * out[1]
            assert beyond >= 7.62 - 1e-6


def _empty_router(segments=(), keepouts=None):
    from circuit_synth.kicad.sch_gen.local_wiring.router import Router, Segment

    router = Router({}, {}, [], _rect(-500, -500, 500, 500), keepouts=keepouts)
    router.segments.extend(Segment(*s, net) for s, net in segments)
    return router


def _path_ok(legs, start, end):
    assert legs[0][:2] == start and legs[-1][2:] == end
    for a, b in zip(legs, legs[1:]):
        assert a[2:] == b[:2]
    for x1, y1, x2, y2 in legs:
        assert x1 == x2 or y1 == y2


def test_route_bus_straight_and_l():
    r = _empty_router()
    legs = bus_drawing.route_bus(r, (0.0, 0.0), (10.16, 0.0), "bus:D")
    assert legs == [(0.0, 0.0, 10.16, 0.0)]
    legs = bus_drawing.route_bus(r, (0.0, 0.0), (10.16, 5.08), "bus:D")
    _path_ok(legs, (0.0, 0.0), (10.16, 5.08))
    assert len(legs) == 2


def test_route_bus_detours_around_own_leads():
    # Source lead runs left from start; target lead runs right from end, and
    # end lies left of and below start: both L paths run back over a lead.
    start, end = (20.32, 0.0), (10.16, 10.16)
    src = ((0.0, 0.0, 20.32, 0.0), "bus:D")
    tgt = ((10.16, 10.16, 30.48, 10.16), "bus:D")
    r = _empty_router([src, tgt])
    legs = bus_drawing.route_bus(r, start, end, "bus:D")
    assert legs is not None
    _path_ok(legs, start, end)
    assert len(legs) == 3


def test_route_bus_refuses_crossing_and_keepouts():
    wall = ((5.08, -20.32, 5.08, 20.32), "W")  # another net's wire
    r = _empty_router([wall])
    assert bus_drawing.route_bus(r, (0.0, 0.0), (10.16, 0.0), "bus:D") is None
    assert not bus_drawing.segment_clear(r, (0.0, 0.0, 10.16, 0.0), "bus:D")
    r = _empty_router(keepouts={"k": _rect(4.0, -30.0, 6.0, 30.0)})
    assert bus_drawing.route_bus(r, (0.0, 0.0), (10.16, 0.0), "bus:D") is None
    # Crossing its own bus is refused too (KiCad does not join a crossing).
    r = _empty_router([((5.08, -20.32, 5.08, 20.32), "bus:D")])
    assert not bus_drawing.segment_clear(r, (0.0, 0.0, 10.16, 0.0), "bus:D")


def test_row_offset_fits_longest_label():
    off = bus_drawing.row_offset(["D0", "LONG_MEMBER_NAME"])
    text = _label_text_rect(bus_drawing.LabelSpec("LONG_MEMBER_NAME", 0, 0, 0.0))
    assert off - 2.54 >= text.width
    assert abs(off / 2.54 - round(off / 2.54)) < 1e-6


def test_boundary_stubs_warn_and_keep_default_lead_when_blocked(caplog):
    edge, y = 58.42, 22.86
    # A box straight across the lead: no lead length clears it.
    wall = _rect(edge + 2.54, y - 5.08, edge + 400.0, y + 5.08)
    with caplog.at_level("WARNING"):
        (d,) = bus_drawing.boundary_stubs([(edge, y, "D[0..3]", D4)], [wall])
    lead = d.bus_segments[0]
    assert abs(lead[2] - lead[0]) == pytest.approx(bus_drawing._default_lead("D[0..3]"))
    assert any("D[0..3]" in r.getMessage() for r in caplog.records)


def _side_pins(side, names):
    """Member pins ``(net, x, y, outward)`` on ``side`` of a 12.7 mm box at 50.8.

    Pins run down (left/right side) or right (top/bottom side) in the order
    of ``names``.
    """
    pins = []
    for k, name in enumerate(names):
        along = 53.34 + k * 2.54
        if side == (1, 0):
            pins.append((name, 63.5, along, side))
        elif side == (-1, 0):
            pins.append((name, 50.8, along, side))
        elif side == (0, 1):
            pins.append((name, along, 63.5, side))
        else:
            pins.append((name, along, 50.8, side))
    return pins


@pytest.mark.parametrize("side", [(1, 0), (-1, 0), (0, 1), (0, -1)])
@pytest.mark.parametrize("names", [D4, D4[::-1]])
def test_group_stub_entries_follow_pin_order(side, names):
    keepout = _rect(50.8, 50.8, 63.5, 63.5)
    pins = _side_pins(side, names)
    members, align = bus_drawing.run_order(pins, side)
    assert sorted(members) == sorted(names)
    d = bus_drawing.stub_beside(
        keepout, side, "D[0..3]", members, [keepout], align=align
    )
    assert d is not None
    axis = 2 if side[0] else 1
    pin_at = {p[0]: p[axis] for p in pins}
    for lab in d.member_labels:
        # Each entry's member label sits level with its own pin.
        assert (lab.y if side[0] else lab.x) == pytest.approx(pin_at[lab.text])
