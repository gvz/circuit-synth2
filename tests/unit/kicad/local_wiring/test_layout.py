"""Tests for group-internal placement (uses real KiCad symbol library data)."""

import itertools

import pytest
from local_wiring_cases import (
    LM317,
    N,
    R,
    adjacent_pins,
    bridge_across_hub,
    build,
    chain_reaches_hub,
    divider,
    ldo_decoupling,
    ldo_power_rails,
    lib_pin,
    series_loop,
    skip_unconnected_hub_pin,
    transistor_switch,
    two_hub_pins_one_net,
    two_sided_header,
    wide_header,
    wide_header_mixed,
    wide_header_shared,
)

from circuit_synth.kicad.sch_gen.local_wiring.fanout import (
    FAN_MAX_LENGTH,
    FAN_MAX_LENGTH_SOLE,
)
from circuit_synth.kicad.sch_gen.local_wiring.geometry import (
    GRID,
    pin_outward,
    pin_position,
    symbol_rect,
)
from circuit_synth.kicad.sch_gen.local_wiring.groups import (
    Group,
    PinRef,
)
from circuit_synth.kicad.sch_gen.local_wiring.layout import (
    CLEARANCE,
    GroupLayout,
    collision_rect,
    fan_cap,
    translate,
)


def placed_rects(group: Group, lib, nets, layout: GroupLayout):
    return {
        ref: collision_rect(
            group, lib, nets, ref, p.rotation, placed=layout.placed
        ).translated(p.x, p.y)
        for ref, p in layout.placed.items()
    }


def test_stub_resistor_faces_hub_pin():
    group, lib, _, layout = divider()
    sat = next(s for s in group.satellites if s.ref == "R1")
    hub, r1 = layout.placed["U1"], layout.placed["R1"]
    assert (hub.x, hub.y, hub.rotation) == (0, 0, 0)
    hub_pin = lib_pin(lib["U1"], sat.anchor.pin)
    own_pin = lib_pin(lib["R1"], sat.own_pin)
    hx, hy = pin_position(0, 0, 0, hub_pin)
    ox, oy = pin_outward(0, hub_pin)
    assert pin_outward(r1.rotation, own_pin) == (-ox, -oy)
    sx, sy = pin_position(r1.x, r1.y, r1.rotation, own_pin)
    stub = (sx - hx) * ox + (sy - hy) * oy
    assert stub in (pytest.approx(2.54), pytest.approx(7.62), pytest.approx(12.7))
    # in line: no offset perpendicular to the hub pin's direction
    assert (sx - hx) * oy - (sy - hy) * ox == pytest.approx(0)


def test_adjacent_pins_never_overlap():
    group, lib, nets, layout = adjacent_pins()
    rects = placed_rects(group, lib, nets, layout)
    for (a, ra), (b, rb) in itertools.combinations(rects.items(), 2):
        assert not ra.intersects(rb, CLEARANCE), f"{a} overlaps {b}"
    refs = {f"R{n}" for n in range(1, 5)}
    assert (set(layout.placed) - {"J1"}) | layout.demoted == refs
    assert not (set(layout.placed) & layout.demoted)
    assert "R1" in layout.placed


def test_power_caps_row_below_hub():
    group, lib, _, layout = ldo_power_rails()
    hub_rect = symbol_rect(lib["U1"], 0, {}, include_properties=True)
    for ref in ("C1", "C2"):
        p = layout.placed[ref]
        assert p.rotation == 0
        assert p.y > hub_rect.y2
    assert layout.placed["C1"].x < layout.placed["C2"].x
    assert layout.placed["C1"].y == layout.placed["C2"].y


@pytest.mark.parametrize("builder", [divider, transistor_switch, adjacent_pins])
def test_all_pin_endpoints_on_grid(builder):
    _, lib, _, layout = builder()
    for ref, p in layout.placed.items():
        for pin in lib[ref]["pins"]:
            for v in pin_position(p.x, p.y, p.rotation, pin):
                assert abs(v / GRID - round(v / GRID)) * GRID < 1e-3, (ref, pin)


def test_translate_moves_everything():
    _, _, _, layout = divider()
    moved = translate(layout, 25.4, 50.8)
    assert moved.hub == layout.hub and moved.demoted == layout.demoted
    assert moved.bbox == layout.bbox.translated(25.4, 50.8)
    for ref, p in layout.placed.items():
        q = moved.placed[ref]
        assert (q.x, q.y, q.rotation) == (
            pytest.approx(p.x + 25.4),
            pytest.approx(p.y + 50.8),
            p.rotation,
        )
    assert layout.placed["U1"].x == 0  # original untouched


def test_bbox_contains_all_placed_rects():
    group, lib, nets, layout = divider()
    for rect in placed_rects(group, lib, nets, layout).values():
        assert layout.bbox.union(rect) == layout.bbox


@pytest.mark.parametrize("builder", [divider, transistor_switch])
def test_simple_fixtures_demote_nothing(builder):
    group, _, _, layout = builder()
    assert layout.demoted == set()
    assert set(layout.placed) == {group.hub} | {s.ref for s in group.satellites}


def test_chain_continues_in_line_from_free_pin():
    group, lib, _, layout = build(
        {"U1": LM317, "R1": R, "R2": R},
        [
            N("VOUT", ("U1", "2"), ("R1", "1")),
            N("MID", ("R1", "2"), ("R2", "1")),
            N("END", ("R2", "2")),
        ],
    )
    chain = next(s for s in group.satellites if s.kind == "chain")
    assert (chain.ref, chain.anchor) == ("R2", PinRef("R1", "2"))
    r1, r2 = layout.placed["R1"], layout.placed["R2"]
    free = lib_pin(lib["R1"], "2")
    fx, fy = pin_position(r1.x, r1.y, r1.rotation, free)
    ox, oy = pin_outward(r1.rotation, free)
    own = lib_pin(lib["R2"], "1")
    sx, sy = pin_position(r2.x, r2.y, r2.rotation, own)
    assert pin_outward(r2.rotation, own) == (-ox, -oy)
    assert (sx - fx) * oy - (sy - fy) * ox == pytest.approx(0)
    assert (sx - fx) * ox + (sy - fy) * oy > 0


def test_validate_demotes_latest_colliding_and_orphaned_chain():
    from circuit_synth.kicad.sch_gen.local_wiring.geometry import Rect
    from circuit_synth.kicad.sch_gen.local_wiring.groups import Satellite
    from circuit_synth.kicad.sch_gen.local_wiring.layout import Placed, _validate

    order = [
        Satellite("A", "stub", "1", PinRef("H", "1"), "N1"),
        Satellite("B", "stub", "1", PinRef("H", "2"), "N2"),
        Satellite("C", "chain", "1", PinRef("B", "2"), "N3"),
    ]
    placed = {r: Placed(r, 0, 0, 0) for r in ("H", "A", "B", "C")}
    boxes = {"H": Rect(0, 0, 1, 1), "A": Rect(0, 0, 1, 1), "B": Rect(0, 0, 1, 1)}
    boxes["C"] = Rect(50, 50, 51, 51)
    demoted: set = set()
    _validate(placed, order, demoted, lambda w: {r: boxes[r] for r in placed})
    # B (latest colliding) goes first and takes its chain child C with it,
    # then A still collides with the hub and is removed; the hub stays.
    assert set(placed) == {"H"}
    assert demoted == {"A", "B", "C"}
    assert order == []


def _pin_point(lib, layout: GroupLayout, ref: str, number: str):
    p = layout.placed[ref]
    return pin_position(p.x, p.y, p.rotation, lib_pin(lib[ref], number))


def _same_point(a, b) -> bool:
    return a[0] == pytest.approx(b[0]) and a[1] == pytest.approx(b[1])


def _path_length(path) -> float:
    return sum(abs(b[0] - a[0]) + abs(b[1] - a[1]) for a, b in zip(path, path[1:]))


def _assert_fan_paths_join_pins(group, lib, nets, layout) -> None:
    """Each fan path runs on grid, axis-aligned, from the hub pin to the satellite."""
    sats = {s.ref: s for s in group.satellites}
    for ref, path in layout.fan.items():
        sat = sats[ref]
        hub_point = _pin_point(lib, layout, sat.anchor.ref, sat.anchor.pin)
        own_point = _pin_point(lib, layout, sat.ref, sat.own_pin)
        assert _same_point(path[0], hub_point), ref
        assert _same_point(path[-1], own_point), ref
        assert _path_length(path) <= fan_cap(sat.net, nets) + 1e-6, ref
        for a, b in zip(path[:-1], path[1:]):
            assert (a[0] == pytest.approx(b[0])) != (a[1] == pytest.approx(b[1]))
            for v in (*a, *b):
                assert abs(v / GRID - round(v / GRID)) * GRID < 1e-3


def test_wide_header_places_every_satellite_in_a_fan():
    group, lib, nets, layout = wide_header(n=4)
    assert layout.demoted == set()
    assert len(layout.fan) == 4
    _assert_fan_paths_join_pins(group, lib, nets, layout)


def test_shared_net_fan_is_capped_by_wire_length():
    # Three-pin nets keep the FAN_MAX_LENGTH cap: 12 satellites at a 7.62 mm
    # slot pitch need more than that for the far ones, which stay demoted,
    # and every fanned path is within the cap.
    group, lib, nets, layout = wide_header_shared()
    refs = {s.ref for s in group.satellites}
    assert layout.fan
    assert layout.demoted
    assert set(layout.fan) | layout.demoted == refs
    assert set(layout.placed) - {group.hub} == set(layout.fan)
    _assert_fan_paths_join_pins(group, lib, nets, layout)
    for ref, path in layout.fan.items():
        assert _path_length(path) <= FAN_MAX_LENGTH + 1e-6, ref
    assert len(layout.fan) < len(wide_header()[3].fan)


def test_fan_cap_counts_sheet_pins():
    nets = [
        N("TWO", ("A", "1"), ("B", "1")),
        N("THREE", ("A", "2"), ("B", "2"), ("C", "1")),
        N("ONE", ("A", "3")),
    ]
    assert fan_cap("TWO", nets) == FAN_MAX_LENGTH_SOLE
    assert fan_cap("THREE", nets) == FAN_MAX_LENGTH
    assert fan_cap("ONE", nets) == FAN_MAX_LENGTH
    assert fan_cap("ABSENT", nets) == FAN_MAX_LENGTH


def test_two_pin_fan_may_exceed_sixty():
    group, lib, nets, layout = wide_header()
    lengths = [_path_length(p) for p in layout.fan.values()]
    assert max(lengths) > FAN_MAX_LENGTH
    assert max(lengths) <= FAN_MAX_LENGTH_SOLE + 1e-6


def test_fan_caps_differ_per_net_on_one_hub():
    group, lib, nets, layout = wide_header_mixed()
    sats = {s.ref: s for s in group.satellites}
    assert layout.fan
    _assert_fan_paths_join_pins(group, lib, nets, layout)
    two_pin = [
        r for r in layout.fan if fan_cap(sats[r].net, nets) == FAN_MAX_LENGTH_SOLE
    ]
    three_pin = [r for r in layout.fan if fan_cap(sats[r].net, nets) == FAN_MAX_LENGTH]
    assert two_pin
    assert any(_path_length(layout.fan[r]) > FAN_MAX_LENGTH for r in two_pin)
    for ref in three_pin:
        assert _path_length(layout.fan[ref]) <= FAN_MAX_LENGTH + 1e-6, ref


@pytest.mark.parametrize("builder", [wide_header, two_sided_header, adjacent_pins])
def test_fan_satellites_never_overlap_anything(builder):
    group, lib, nets, layout = builder()
    rects = placed_rects(group, lib, nets, layout)
    for (a, ra), (b, rb) in itertools.combinations(rects.items(), 2):
        assert not ra.intersects(rb, CLEARANCE), f"{a} overlaps {b}"
    hub_rect = rects[group.hub]
    sats = {s.ref: s for s in group.satellites}
    for ref in layout.fan:
        sat = sats[ref]
        ox, oy = pin_outward(0, lib_pin(lib[group.hub], sat.anchor.pin))
        r = rects[ref]
        if ox < 0:
            assert r.x2 <= hub_rect.x1, ref
        elif ox > 0:
            assert r.x1 >= hub_rect.x2, ref
        elif oy < 0:
            assert r.y2 <= hub_rect.y1, ref
        else:
            assert r.y1 >= hub_rect.y2, ref


def test_two_sided_header_fans_each_side():
    _, _, _, layout = two_sided_header()
    directions = set()
    for path in layout.fan.values():
        (x0, _), (x1, _) = path[0], path[1]
        directions.add(1 if x1 > x0 else -1)
    assert directions == {1, -1}


@pytest.mark.parametrize(
    "builder",
    [
        divider,
        transistor_switch,
        ldo_decoupling,
        ldo_power_rails,
        bridge_across_hub,
        two_hub_pins_one_net,
        chain_reaches_hub,
        series_loop,
        skip_unconnected_hub_pin,
    ],
)
def test_groups_without_collisions_have_no_fan(builder):
    _, _, _, layout = builder()
    assert layout.demoted == set()
    assert layout.fan == {}


def test_fan_translate_shifts_paths():
    _, _, _, layout = wide_header()
    moved = translate(layout, 5.08, -2.54)
    assert set(moved.fan) == set(layout.fan)
    for ref, path in layout.fan.items():
        assert len(moved.fan[ref]) == len(path)
        for p, q in zip(path, moved.fan[ref]):
            assert q == (pytest.approx(p[0] + 5.08), pytest.approx(p[1] - 2.54))


def _header_with_chain(chained: str):
    """``wide_header(n=4)`` plus capacitor C1 chained to ``chained`` pin 2."""
    nets = []
    for i in range(1, 5):
        nets.append(N(f"vdd_io_c_1v8_{i}", ("J1", str(i)), (f"R{i}", "1")))
        out = (f"R{i}", "2")
        if f"R{i}" == chained:
            nets.append(N(f"OUT_{i}", out, ("C1", "1")))
        else:
            nets.append(N(f"OUT_{i}", out))
    nets.append(N("GND", ("C1", "2"), power=True))
    symbols = {"J1": "Connector_Generic:Conn_01x04", "C1": "Device:C"}
    symbols.update({f"R{i}": R for i in range(1, 5)})
    return build(symbols, nets)


def test_chain_off_a_fan_candidate_stays_demoted():
    _, _, _, plain = wide_header(n=4)
    fanned = sorted(plain.fan)
    assert fanned, "wide_header(n=4) has no fan candidate"
    group, _, _, layout = _header_with_chain(fanned[0])
    chain = next(s for s in group.satellites if s.ref == "C1")
    assert chain.kind == "chain" and chain.anchor.ref == fanned[0]
    assert "C1" in layout.demoted
    assert "C1" not in layout.placed
    assert fanned[0] in layout.fan


def test_satellite_on_two_hub_pins_does_not_crash():
    nets = [N(f"vdd_io_c_1v8_{i}", ("J1", str(i)), (f"R{i}", "1")) for i in range(1, 5)]
    nets += [N(f"OUT_{i}", (f"R{i}", "2")) for i in (1, 3, 4)]
    nets.append(N("OUT_2", ("R2", "2"), ("J1", "6")))
    symbols = {"J1": "Connector_Generic:Conn_01x06"}
    symbols.update({f"R{i}": R for i in range(1, 5)})
    group, lib, nets, layout = build(symbols, nets)
    refs = {s.ref for s in group.satellites}
    assert (set(layout.placed) - {"J1"}) | layout.demoted == refs
    assert set(layout.fan) <= set(layout.placed)
