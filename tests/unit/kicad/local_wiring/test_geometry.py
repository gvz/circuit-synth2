import pytest

from circuit_synth.kicad.kicad_symbol_cache import SymbolLibCache
from circuit_synth.kicad.sch_gen.local_wiring.geometry import (
    Rect,
    pin_outward,
    pin_position,
    snap,
    symbol_rect,
)

R = {"number": "1", "x": 0.0, "y": 3.81, "orientation": 270.0}  # Device:R pin 1


def test_pin_position_matches_writer_math():
    assert pin_position(100, 100, 0, R) == pytest.approx((100, 96.19))


@pytest.mark.parametrize(
    "rot,expected,outward",
    [
        (0, (0.0, -3.81), (0, -1)),  # pin 1 on top
        (90, (-3.81, 0.0), (-1, 0)),  # KiCad turns counter-clockwise: top -> left
        (180, (0.0, 3.81), (0, 1)),
        (270, (3.81, 0.0), (1, 0)),  # top -> right (checked with kicad-cli netlist)
    ],
)
def test_rotation_follows_kicad_counter_clockwise(rot, expected, outward):
    assert pin_position(0, 0, rot, R) == pytest.approx(expected)
    assert pin_outward(rot, R) == outward


@pytest.mark.parametrize("rot", [0, 90, 180, 270])
@pytest.mark.parametrize(
    "pin",
    [
        R,
        {"number": "2", "x": 0.0, "y": -3.81, "orientation": 90.0},
        {"number": "B", "x": -5.08, "y": 0.0, "orientation": 0.0},
    ],
)
def test_outward_points_away_from_body(rot, pin):
    px, py = pin_position(0, 0, rot, pin)
    dx, dy = pin_outward(rot, pin)
    assert abs(dx) + abs(dy) == 1
    assert px * dx + py * dy > 0


def test_rect_intersects_with_clearance():
    assert Rect(0, 0, 1, 1).intersects(Rect(1.5, 0, 2, 1), clearance=0.6)
    assert not Rect(0, 0, 1, 1).intersects(Rect(1.5, 0, 2, 1), clearance=0.4)


def test_rect_helpers():
    r = Rect(0, 0, 2, 4)
    assert (r.width, r.height, r.center) == (2, 4, (1, 2))
    assert r.union(Rect(-1, 1, 1, 6)) == Rect(-1, 0, 2, 6)
    assert r.contains(2, 4) and not r.contains(2.1, 0)
    assert r.translated(1, 1) == Rect(1, 1, 3, 5)


def test_snap():
    assert snap(1.3) == 1.27
    assert snap(2.0) == 2.54


@pytest.mark.parametrize("rot", [0, 90, 180, 270])
@pytest.mark.parametrize(
    "symbol", ["Device:R", "Device:Q_NPN", "Regulator_Linear:AMS1117-3.3"]
)
def test_symbol_rect_contains_pin_endpoints(symbol, rot):
    lib_data = SymbolLibCache.get_symbol_data(symbol)
    rect = symbol_rect(lib_data, rot, {}, include_properties=False)
    for pin in lib_data["pins"]:
        px, py = pin_position(0, 0, rot, pin)
        assert rect.x1 - 0.01 <= px <= rect.x2 + 0.01
        assert rect.y1 - 0.01 <= py <= rect.y2 + 0.01


@pytest.mark.parametrize("rot", [0, 90, 180, 270])
@pytest.mark.parametrize(
    "symbol", ["Device:R", "Device:Q_NPN", "Regulator_Linear:AMS1117-3.3"]
)
def test_symbol_rect_with_properties_contains_body_rect(symbol, rot):
    lib_data = SymbolLibCache.get_symbol_data(symbol)
    body = symbol_rect(lib_data, rot, {}, include_properties=False)
    full = symbol_rect(lib_data, rot, {}, include_properties=True)
    assert full.union(body) == full


@pytest.mark.parametrize("symbol", ["Device:R", "Regulator_Linear:AMS1117-3.3"])
def test_symbol_rect_property_margins_reference_above_value_below(symbol):
    lib_data = SymbolLibCache.get_symbol_data(symbol)
    body = symbol_rect(lib_data, 0, {}, include_properties=False)
    full = symbol_rect(lib_data, 0, {}, include_properties=True)
    above = body.y1 - full.y1  # smaller schematic y: Reference side
    below = full.y2 - body.y2  # Value/Footprint side
    assert above > 0 and below > above
