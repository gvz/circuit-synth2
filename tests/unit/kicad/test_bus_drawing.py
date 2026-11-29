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
