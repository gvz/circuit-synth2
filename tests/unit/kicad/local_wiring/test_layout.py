"""Tests for group-internal placement (uses real KiCad symbol library data)."""

import itertools

import pytest

from circuit_synth.kicad.kicad_symbol_cache import SymbolLibCache
from circuit_synth.kicad.sch_gen.local_wiring.geometry import (
    GRID,
    pin_outward,
    pin_position,
    symbol_rect,
)
from circuit_synth.kicad.sch_gen.local_wiring.groups import (
    Group,
    NetInfo,
    PinRef,
    infer_groups,
)
from circuit_synth.kicad.sch_gen.local_wiring.layout import (
    CLEARANCE,
    GroupLayout,
    collision_rect,
    layout_group,
    translate,
)

R, C = "Device:R", "Device:C"
LM317 = "Regulator_Linear:LM317_TO-220"
AMS1117 = "Regulator_Linear:AMS1117-3.3"


def N(name, *pins, power=False):
    return NetInfo(name, power, tuple(PinRef(r, p) for r, p in pins))


def build(symbols: dict[str, str], nets: list[NetInfo]):
    """Return (group, lib, nets, layout) for the single group the nets form."""
    lib = {ref: SymbolLibCache.get_symbol_data(sym) for ref, sym in symbols.items()}
    counts = {ref: len({p["number"] for p in d["pins"]}) for ref, d in lib.items()}
    groups, _ = infer_groups(counts, nets, set())
    assert len(groups) == 1
    return groups[0], lib, nets, layout_group(groups[0], lib, nets)


def divider():
    return build(
        {"U1": LM317, "R1": R, "R2": R},
        [
            N("VOUT", ("U1", "2"), ("R1", "1")),
            N("ADJ", ("U1", "1"), ("R1", "2"), ("R2", "1")),
            N("GND", ("R2", "2"), power=True),
        ],
    )


def transistor_switch():
    return build(
        {"Q1": "Device:Q_NPN", "R1": R, "R2": R},
        [
            N("CTRL", ("R1", "1")),
            N("BASE", ("R1", "2"), ("Q1", "B")),
            N("+5V", ("R2", "1"), power=True),
            N("COLL", ("R2", "2"), ("Q1", "C")),
            N("GND", ("Q1", "E"), power=True),
        ],
    )


def adjacent_pins():
    nets = []
    for n in range(1, 5):
        nets.append(N(f"SIG_{n}", ("J1", str(n)), (f"R{n}", "1")))
        nets.append(N(f"OUT_{n}", (f"R{n}", "2")))
    symbols = {"J1": "Connector_Generic:Conn_01x04"}
    symbols.update({f"R{n}": R for n in range(1, 5)})
    return build(symbols, nets)


def ldo_power_rails():
    """AMS1117 whose rails are all power nets, so both caps are power satellites."""
    return build(
        {"U1": AMS1117, "C1": C, "C2": C},
        [
            N("VIN", ("U1", "3"), ("C1", "1"), power=True),
            N("VOUT", ("U1", "2"), ("C2", "1"), power=True),
            N("GND", ("U1", "1"), ("C1", "2"), ("C2", "2"), power=True),
        ],
    )


def lib_pin(lib_data, number):
    return next(p for p in lib_data["pins"] if p["number"] == number)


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
