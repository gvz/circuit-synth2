"""Tests for bus stub geometry."""

import dataclasses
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
    # A neighbour above too, so turning the other way does not help.
    above = _label_text_rect(
        bus_drawing.LabelSpec("A_VERY_LONG_NET", edge, y - 2.54, 0)
    )
    (d,) = bus_drawing.boundary_stubs([(edge, y, "D[0..3]", D4)], [neighbour, above])
    assert d.bus_segments[1][0] > neighbour.x2
    rects = bus_drawing.drawing_rects(d)
    assert not any(r.intersects(neighbour) for r in rects)


def test_boundary_stubs_nest_without_touching():
    edge = 58.42
    pins = [
        (edge, 22.86, "A[0..3]", ["A0", "A1", "A2", "A3"]),
        (edge, 25.4, "B[0..1]", ["B0", "B1"]),
    ]
    # A neighbour label above the upper pin: the upper stub cannot turn up.
    above = _label_text_rect(bus_drawing.LabelSpec("A_VERY_LONG_NET", edge, 20.32, 0))
    upper, lower = bus_drawing.boundary_stubs(pins, [above])
    assert upper.bus_segments[1][0] > lower.bus_segments[1][0]
    a = bus_drawing.drawing_rects(upper)
    b = bus_drawing.drawing_rects(lower)
    assert not any(r.intersects(o) for r in a for o in b)


def _rect(x1, y1, x2, y2):
    from circuit_synth.kicad.sch_gen.local_wiring.geometry import Rect

    return Rect(x1, y1, x2, y2)


def _pin_row(n=4, x=50.8, y0=25.4, step=2.54, out=(1, 0)):
    """``n`` member pins ``(net, x, y, outward)`` on a vertical line."""
    return [(f"D{i}", x, round(y0 + i * step, 4), out) for i in range(n)]


def test_pin_row_true_and_false():
    assert bus_drawing.pin_row(_pin_row())
    pins = _pin_row()
    net, x, y, _ = pins[2]
    pins[2] = (net, x, y, (0, -1))
    assert not bus_drawing.pin_row(pins)
    assert bus_drawing.pin_row(_pin_row(step=5.08))  # gaps of whole pitches
    assert not bus_drawing.pin_row(_pin_row(step=3.81))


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


def test_stub_run_ends_at_last_entry():
    d = stub((0, 0), (1, 0), "D[0..2]", ["D0", "D1", "D2"])
    run = d.bus_segments[1]
    last = d.entries[-1]
    assert (run[2], run[3]) == pytest.approx((last[0], last[1]))


def test_stub_left_of_lead_is_one_pitch():
    d, _ = bus_drawing.stub_left_of(100, 10, "{ADC}", ["A", "B"])
    x1, y1, x2, y2 = d.bus_segments[0]
    assert math.hypot(x2 - x1, y2 - y1) == pytest.approx(2.54)


def test_pin_row_accepts_gap():
    pins = [(f"D{i}", 50.8, y, (1, 0)) for i, y in enumerate((0, 2.54, 5.08, 10.16))]
    assert bus_drawing.pin_row(pins)


def test_pin_row_rejects_off_pitch_gap():
    assert not bus_drawing.pin_row(
        [("D0", 50.8, 0, (1, 0)), ("D1", 50.8, 3.81, (1, 0))]
    )
    mixed = [("D0", 50.8, 0, (1, 0)), ("D1", 50.8, 2.54, (-1, 0))]
    assert not bus_drawing.pin_row(mixed)
    assert not bus_drawing.pin_row([("D0", 50.8, 0, (1, 0))])
    # Two pins at one point are no row either.
    assert not bus_drawing.pin_row([("D0", 50.8, 0, (1, 0)), ("D1", 50.8, 0, (1, 0))])


def test_row_offset_counts_skipped_labels():
    assert bus_drawing.row_offset(["A"], ["VERY_LONG_NAME"]) > bus_drawing.row_offset(
        ["A"]
    )
    assert bus_drawing.row_offset(["A"], ()) == bus_drawing.row_offset(["A"])


def test_best_side_majority_and_tie():
    right = [("A", 10.16, 0, (1, 0)), ("B", 10.16, 2.54, (1, 0))]
    left = [("C", -10.16, 0, (-1, 0))]
    assert bus_drawing.best_side([left[0], *right]) == right
    assert bus_drawing.best_side([left[0], right[0]]) == [right[0]]
    down = [("E", 0, 10.16, (0, 1))]
    up = [("F", 0, -10.16, (0, -1))]
    assert bus_drawing.best_side([*up, *down]) == down
    assert bus_drawing.best_side([*up, *left]) == left
    assert bus_drawing.best_side([]) == []


@pytest.mark.parametrize("along", [False, True])
@pytest.mark.parametrize("out", [(1, 0), (-1, 0), (0, 1), (0, -1)])
def test_breakout_on_lead_entries_on_lead(out, along):
    if out[0]:
        pins = _pin_row(out=out)
    else:
        pins = [(f"D{i}", round(50.8 + 2.54 * i, 4), 25.4, out) for i in range(4)]
    row = bus_drawing.row_wiring(pins, "D[0..5]", offset=7.62, along=along)
    extra = ["D4", "D5"]
    d = bus_drawing.breakout_on_lead(row, extra)
    assert bus_drawing.breakout_on_lead(row, []) is row
    assert len(d.entries) == len(row.entries) + 2
    assert [lab.text for lab in d.member_labels[-2:]] == extra
    new_entries = d.entries[len(row.entries) :]
    for ax, ay, sx, sy in new_entries:
        assert any(_on_seg((ax, ay), s) for s in d.bus_segments)
        assert abs(sx) == pytest.approx(2.54) and abs(sy) == pytest.approx(2.54)
    # All new entries face the same way.
    assert len({(sx > 0, sy > 0) for _, _, sx, sy in new_entries}) == 1
    # The anchor is the far end of the lead, which grew by 3 pitches.
    old_lead, lead = row.bus_segments[0], d.bus_segments[0]
    assert d.anchor == lead[:2]
    assert lead[2:] == old_lead[2:]
    old_len = abs(old_lead[0] - old_lead[2]) + abs(old_lead[1] - old_lead[3])
    new_len = abs(lead[0] - lead[2]) + abs(lead[1] - lead[3])
    assert new_len == pytest.approx(old_len + 3 * 2.54)
    # Member wires are 2.54 long, start at their entry, label at the far end.
    for (ax, ay, sx, sy), wire, lab in zip(
        new_entries, d.member_wires[-2:], d.member_labels[-2:]
    ):
        assert wire[:2] == pytest.approx((ax + sx, ay + sy))
        length = abs(wire[0] - wire[2]) + abs(wire[1] - wire[3])
        assert length == pytest.approx(2.54)
        assert (lab.x, lab.y) == pytest.approx(wire[2:])
    assert all(_on_grid(v) for v in _all_coords(d))
    # The breakout stays clear of the row's entries and wires.
    pins_xy = {(round(x, 2), round(y, 2)) for _, x, y, _ in pins}
    for wire in d.member_wires[-2:]:
        assert (round(wire[2], 2), round(wire[3], 2)) not in pins_xy


def test_row_wiring_trunk_ends_at_last_entry():
    pins = [(f"D{i}", 50.8, y, (1, 0)) for i, y in enumerate((0, 2.54, 7.62))]
    d = bus_drawing.row_wiring(pins, "D[0..2]", offset=7.62)
    trunk = d.bus_segments[1]
    starts = [(ax, ay) for ax, ay, _, _ in d.entries]
    assert trunk[2:] in starts  # no overshoot past the last entry


def test_row_wiring_lead_length():
    d = bus_drawing.row_wiring(_pin_row(), "D[0..3]", offset=7.62, lead=2.54)
    lead = d.bus_segments[0]
    assert abs(lead[0] - lead[2]) + abs(lead[1] - lead[3]) == pytest.approx(2.54)


def test_row_offset_clears_skipped_wire_reach():
    base = bus_drawing.row_offset(["A"])
    # A 10.16 mm wire on a skipped pin: its end plus 1.27 mm lies inside the
    # member wire, before the entry band.
    off = bus_drawing.row_offset(["A"], (), clear=10.16)
    assert off > base
    assert off - 2.54 >= 10.16 + 1.27
    assert abs(off / 2.54 - round(off / 2.54)) < 1e-9
    assert bus_drawing.row_offset(["A"], (), clear=0.0) == base


def test_facing_side():
    own = _rect(50, 0, 70, 20)
    left = _rect(0, 0, 20, 20)
    right = _rect(100, 50, 120, 60)
    assert bus_drawing.facing_side(own, [left]) == -1
    assert bus_drawing.facing_side(own, [right]) == 1
    assert bus_drawing.facing_side(own, [left, right]) == 1
    assert bus_drawing.facing_side(own, []) == 1
    # Same horizontal centre is a tie: right.
    assert bus_drawing.facing_side(own, [_rect(55, 40, 65, 50)]) == 1


def test_boundary_stubs_leave_left():
    pins = [(0.0, 0.0, "D[0..1]", ["D0", "D1"])]
    (d,) = bus_drawing.boundary_stubs(pins, [], outward=(-1, 0))
    for x1, _, x2, _ in (*d.bus_segments, *d.member_wires):
        assert x1 <= 0 and x2 <= 0
    for ax, _, sx, _ in d.entries:
        assert ax <= 0 and ax + sx <= 0
    assert d.anchor == (0.0, 0.0)


def test_boundary_stubs_left_nest_without_touching():
    edge = 0.0
    pins = [
        (edge, 22.86, "A[0..3]", ["A0", "A1", "A2", "A3"]),
        (edge, 25.4, "B[0..1]", ["B0", "B1"]),
    ]
    upper, lower = bus_drawing.boundary_stubs(pins, [], outward=(-1, 0))
    a = bus_drawing.drawing_rects(upper)
    b = bus_drawing.drawing_rects(lower)
    assert not any(r.intersects(o) for r in a for o in b)


# --- Task 6: join sheet pins with bus lines --------------------------------


def _l_route(blocked_starts=()):
    """Fake router: an L path (horizontal first), None from ``blocked_starts``."""
    calls = []

    def route(start, target):
        calls.append((start, target))
        if start in blocked_starts:
            return None
        (sx, sy), (tx, ty) = start, target
        legs = [(sx, sy, tx, sy), (tx, sy, tx, ty)]
        return [s for s in legs if s[:2] != s[2:]]

    route.calls = calls
    return route


def _connected(segments, a, b):
    """True if points ``a`` and ``b`` are joined by ``segments`` (T-joins too)."""
    net = []
    points = [a]
    changed = True
    while changed:
        changed = False
        for s in segments:
            if s in net:
                continue
            ends = (s[:2], s[2:])
            if any(_on_seg(p, s) for p in points) or any(
                _on_seg(e, t) for e in ends for t in net
            ):
                net.append(s)
                points.extend(ends)
                changed = True
    return any(_on_seg(b, s) for s in net)


def test_join_bus_two_anchors_one_net():
    anchors = [(10.16, 20.32, (1, 0)), (30.48, 20.32, (-1, 0))]
    segments, failed, junctions = bus_drawing.join_bus(anchors, _l_route())
    assert failed == []
    assert junctions == []
    # Seed lead, path and anchor 1's lead run on one line: one bus line.
    assert len(segments) == 1
    assert {segments[0][:2], segments[0][2:]} == {(10.16, 20.32), (30.48, 20.32)}
    assert _connected(segments, (10.16, 20.32), (30.48, 20.32))
    assert all(x1 == x2 or y1 == y2 for x1, y1, x2, y2 in segments)


def test_join_bus_t_join_adds_junction():
    anchors = [
        (10.16, 20.32, (1, 0)),
        (30.48, 20.32, (-1, 0)),
        (20.32, 30.48, (0, -1)),  # below the first join, pointing up
    ]
    segments, failed, junctions = bus_drawing.join_bus(anchors, _l_route())
    assert failed == []
    assert junctions == [(20.32, 20.32)]
    for a, b in ((0, 1), (0, 2), (1, 2)):
        assert _connected(segments, anchors[a][:2], anchors[b][:2])
    # Anchor 2's lead and its path merge into one line ending at the T.
    assert (20.32, 30.48, 20.32, 20.32) in segments
    assert len(segments) == 2


def test_join_bus_reports_failed_anchor():
    anchors = [
        (10.16, 20.32, (1, 0)),
        (30.48, 20.32, (-1, 0)),
        (20.32, 30.48, (0, -1)),
    ]
    route = _l_route(blocked_starts={(20.32, 27.94)})
    segments, failed, junctions = bus_drawing.join_bus(anchors, route)
    assert failed == [2]
    assert junctions == []
    assert _connected(segments, anchors[0][:2], anchors[1][:2])
    # The failed anchor's lead is not drawn.
    assert not any(_on_seg((20.32, 30.48), s) for s in segments)
    # Every target was tried, nearest first.
    tried = [t for s, t in route.calls if s == (20.32, 27.94)]
    dist = [abs(t[0] - 20.32) + abs(t[1] - 27.94) for t in tried]
    assert len(tried) > 1 and dist == sorted(dist)


def test_join_bus_trims_dangling_seed():
    # Anchor 1 joins the middle of anchor 0's seed lead: the seed's free
    # end beyond the join would dangle, so it is cut back to the join.
    anchors = [(10.16, 20.32, (1, 0)), (11.43, 30.48, (0, -1))]
    segments, failed, junctions = bus_drawing.join_bus(anchors, _l_route())
    assert failed == []
    assert junctions == []
    assert (10.16, 20.32, 11.43, 20.32) in segments
    assert not any(_on_seg((12.7, 20.32), s) for s in segments)
    assert _connected(segments, anchors[0][:2], anchors[1][:2])


def test_join_bus_single_anchor_is_its_seed():
    segments, failed, junctions = bus_drawing.join_bus([(0.0, 0.0, (0, 1))], _l_route())
    assert segments == [(0.0, 0.0, 0.0, 2.54)]
    assert failed == [] and junctions == []


def test_boundary_stubs_turn_away_from_box_below():
    # A box below and right of the pin: turning down needs a lead past it,
    # turning up clears it at the default lead.
    edge, y = 58.42, 22.86
    box = _rect(edge + 5.08, y + 1.27, edge + 200.0, y + 50.0)
    (d,) = bus_drawing.boundary_stubs([(edge, y, "D[0..3]", D4)], [box])
    lead = d.bus_segments[0]
    assert abs(lead[2] - lead[0]) == pytest.approx(bus_drawing._default_lead("D[0..3]"))
    run = d.bus_segments[1]
    assert max(run[1], run[3]) <= y + 1e-6 and min(run[1], run[3]) < y
    assert not any(r.intersects(box) for r in bus_drawing.drawing_rects(d))
    _check_invariants(d, D4)


def test_join_bus_never_targets_an_anchor_point():
    # Anchor 1 sits right below anchor 0: the nearest point of the seed is
    # anchor 0 itself, which is skipped (a path there runs along its edge).
    anchors = [(10.16, 20.32, (1, 0)), (10.16, 30.48, (0, -1))]
    route = _l_route()
    segments, failed, _ = bus_drawing.join_bus(anchors, route)
    assert failed == []
    assert all(t != (10.16, 20.32) for _, t in route.calls)
    assert _connected(segments, anchors[0][:2], anchors[1][:2])


def test_merge_collinear_keeps_t_points():
    segs = [(0.0, 0.0, 2.54, 0.0), (2.54, 0.0, 10.16, 0.0), (5.08, 0.0, 5.08, 5.08)]
    assert bus_drawing.merge_collinear(segs) == [
        (0.0, 0.0, 10.16, 0.0),
        (5.08, 0.0, 5.08, 5.08),
    ]
    # A third segment at the shared point keeps the two apart.
    segs = [(0.0, 0.0, 2.54, 0.0), (2.54, 0.0, 10.16, 0.0), (2.54, 0.0, 2.54, 5.08)]
    assert len(bus_drawing.merge_collinear(segs)) == 3
    # A corner is no merge.
    assert (
        len(bus_drawing.merge_collinear([(0, 0, 2.54, 0), (2.54, 0, 2.54, 2.54)])) == 2
    )


def test_join_bus_keep_seed_keeps_its_labelled_end():
    # The seed's free end carries a label: it is never cut back and never a
    # target; a join near it lands on the seed short of the end.
    anchors = [(10.16, 20.32, (1, 0)), (12.7, 30.48, (0, -1))]
    route = _l_route()
    segments, failed, junctions = bus_drawing.join_bus(anchors, route, keep_seed=True)
    assert failed == []
    assert (10.16, 20.32, 12.7, 20.32) in segments
    assert all(t != (12.7, 20.32) for _, t in route.calls)
    assert junctions == [(11.43, 20.32)]
    assert _connected(segments, anchors[0][:2], anchors[1][:2])


def test_join_bus_keep_seed_single_anchor():
    segments, failed, junctions = bus_drawing.join_bus(
        [(0.0, 0.0, (1, 0))], _l_route(), keep_seed=True
    )
    assert segments == [(0.0, 0.0, 2.54, 0.0)]
    assert failed == [] and junctions == []


def test_label_at_lead_end_moves_bus_label():
    d = stub(ANCHOR, (-1, 0), "D[0..3]", D4)
    moved = bus_drawing.label_at_lead_end(d)
    assert (moved.bus_label.x, moved.bus_label.y) == d.anchor
    # Text points back over the lead, toward the turn.
    assert moved.bus_label.rotation == 180.0
    assert moved.bus_label.text == "D[0..3]"
    assert dataclasses.replace(moved, bus_label=d.bus_label) == d


def _gap_pins(out):
    """Four member pins facing ``out`` with a skipped pin between D1 and D2."""
    steps = (0, 1, 3, 4)
    if out[0]:
        return [
            (f"D{i}", 50.8, round(25.4 + 2.54 * s, 4), out) for i, s in enumerate(steps)
        ]
    return [
        (f"D{i}", round(50.8 + 2.54 * s, 4), 25.4, out) for i, s in enumerate(steps)
    ]


@pytest.mark.parametrize("along", [False, True])
@pytest.mark.parametrize("out", [(1, 0), (-1, 0), (0, 1), (0, -1)])
def test_row_wiring_far_end_lead(out, along):
    pins = _gap_pins(out)
    near = bus_drawing.row_wiring(pins, "D[0..3]", offset=7.62, along=along)
    far = bus_drawing.row_wiring(
        pins, "D[0..3]", offset=7.62, along=along, far_end=True
    )
    # Entries, member wires and labels are those of the near-end drawing.
    assert far.entries == near.entries
    assert far.member_wires == near.member_wires
    assert far.member_labels == near.member_labels
    first, last = far.entries[0][:2], far.entries[-1][:2]
    lead, trunk = far.bus_segments
    assert len(far.bus_segments) == 2
    assert far.anchor == lead[:2]
    # The lead leaves at the last entry; the trunk runs from it to the first.
    assert lead[2:] == last
    assert trunk == (*last, *first)
    lead_dir = (
        (lead[0] - lead[2]) / (abs(lead[0] - lead[2]) or 1),
        (lead[1] - lead[3]) / (abs(lead[1] - lead[3]) or 1),
    )
    run = (last[0] - first[0], last[1] - first[1])
    if along:  # the lead continues the trunk past the last entry
        assert lead_dir[0] * run[0] + lead_dir[1] * run[1] > 0
        assert lead_dir[0] * out[0] + lead_dir[1] * out[1] == 0
    else:  # the lead leaves the row
        assert lead_dir == out
    # No free bus end past either end entry, except the lead's anchor.
    ends = [p for s in far.bus_segments for p in (s[:2], s[2:])]
    free = [p for p in ends if ends.count(p) == 1]
    assert sorted(free) == sorted([far.anchor, first])
    # The bus label lies on the lead, its text clear of the entries.
    assert _on_seg((far.bus_label.x, far.bus_label.y), lead)
    text = _label_text_rect(far.bus_label)
    for ax, ay, sx, sy in far.entries:
        box = (min(ax, ax + sx), min(ay, ay + sy), max(ax, ax + sx), max(ay, ay + sy))
        assert not (
            text.x1 < box[2]
            and box[0] < text.x2
            and text.y1 < box[3]
            and box[1] < text.y2
        )
    assert all(_on_grid(v) for v in _all_coords(far))
    # A breakout and the hierarchical label still go on the far-end lead.
    d = bus_drawing.breakout_on_lead(
        bus_drawing.row_wiring(
            pins, "D[0..5]", offset=7.62, lead=2.54, along=along, far_end=True
        ),
        ["D4", "D5"],
    )
    assert d.bus_segments[0][2:] == last
    assert d.anchor == d.bus_segments[0][:2]


def test_label_at_lead_end_zero_length_lead_keeps_drawing():
    d = bus_drawing.row_wiring(_pin_row(), "D[0..3]", offset=7.62, lead=2.54)
    c = d.bus_segments[0][2:]
    flat = dataclasses.replace(
        d, bus_segments=((*c, *c), *d.bus_segments[1:]), anchor=c
    )
    assert bus_drawing.label_at_lead_end(flat) == flat
