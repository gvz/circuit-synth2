"""Tests for keepout rectangles and net exemptions in the shared wire router.

These exercise ``Router`` directly (not through ``route_group``), since
keepouts and ``extra_points`` are groundwork for link routing (a later
task) and have no caller yet inside group routing.
"""

from typing import Dict, Tuple

import pytest

from circuit_synth.kicad.kicad_symbol_cache import SymbolLibCache
from circuit_synth.kicad.sch_gen.local_wiring.geometry import Rect
from circuit_synth.kicad.sch_gen.local_wiring.layout import Placed
from circuit_synth.kicad.sch_gen.local_wiring.router import (
    Router,
    Segment,
    path_length,
)

R = "Device:R"

# Generous routable area; comfortably contains every test segment below.
AREA = Rect(-100.0, -100.0, 300.0, 300.0)
ITEM_A = Rect(0.0, 0.0, 10.16, 10.16)
ITEM_B = Rect(20.32, 0.0, 30.48, 10.16)


def _placed_resistors() -> Tuple[Dict[str, Placed], Dict[str, dict]]:
    """Two Device:R components, placed well clear of the test geometry."""
    data = SymbolLibCache.get_symbol_data(R)
    placed = {
        "RA": Placed("RA", 150.0, 150.0, 0),
        "RB": Placed("RB", 220.0, 150.0, 0),
    }
    lib = {"RA": data, "RB": data}
    return placed, lib


@pytest.fixture
def router() -> Router:
    """A Router over the two resistors with keepouts ITEM_A and ITEM_B."""
    placed, lib = _placed_resistors()
    return Router(
        placed,
        lib,
        [],
        AREA,
        keepouts={"ITEM_A": ITEM_A, "ITEM_B": ITEM_B},
    )


def test_segment_entering_a_keepout_is_blocked(router: Router) -> None:
    # Vertical segment at x=25.4 passes through ITEM_B (x in [20.32, 30.48])
    # and misses ITEM_A (x in [0, 10.16]).
    seg = Segment(25.4, -5.08, 25.4, 15.24, "SIG")
    assert "keepout" in router.blocked(seg, [])


def test_segment_entering_an_exempt_keepout_is_allowed(router: Router) -> None:
    seg = Segment(25.4, -5.08, 25.4, 15.24, "SIG")
    assert router.blocked(seg, [], exempt=["ITEM_B"]) is None


def test_exempting_one_keepout_does_not_exempt_another(router: Router) -> None:
    # Horizontal segment spanning x=[2.54, 22.86] crosses both ITEM_A and
    # ITEM_B; exempting only ITEM_B still leaves ITEM_A blocking it.
    seg = Segment(2.54, 5.08, 22.86, 5.08, "SIG3")
    assert router.blocked(seg, [], exempt=["ITEM_B"]) is not None


def test_extra_points_block_a_foreign_net_segment() -> None:
    placed, lib = _placed_resistors()
    extra = Router(placed, lib, [], AREA, extra_points=[((12.7, -50.8), "OTHER")])
    seg = Segment(0.0, -50.8, 25.4, -50.8, "SIG")  # passes through (12.7, -50.8)
    assert "foreign pin" in extra.blocked(seg, [])


def test_extra_points_do_not_block_their_own_net() -> None:
    placed, lib = _placed_resistors()
    extra = Router(placed, lib, [], AREA, extra_points=[((12.7, -50.8), "OTHER")])
    seg = Segment(0.0, -50.8, 25.4, -50.8, "OTHER")
    assert extra.blocked(seg, []) is None


def test_try_path_passes_exempt_through_to_blocked(router: Router) -> None:
    points = [(25.4, -5.08), (25.4, 15.24)]
    assert router.try_path(points, "SIG", exempt=["ITEM_B"]) is True
    assert router.try_path(points, "SIG2") is False


def test_area_message_names_the_routable_area(router: Router) -> None:
    seg = Segment(-127.0, -127.0, -114.3, -127.0, "SIG")
    assert "routable area" in router.blocked(seg, [])


def test_path_length_sums_the_legs() -> None:
    points = [(0.0, 0.0), (10.16, 0.0), (10.16, -5.08)]
    assert path_length(points) == pytest.approx(15.24)


def test_path_length_of_a_single_point_is_zero() -> None:
    assert path_length([(2.54, 2.54)]) == 0.0
