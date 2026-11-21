"""Pin bounding boxes must reserve space for the net label at the pin's connection point."""

import pytest

from circuit_synth.kicad.sch_gen.symbol_geometry import SymbolBoundingBoxCalculator

NET = "BUS_DATA_PB0"
# Hierarchical label at KiCad's default 1.27mm size: arrow shape + ~1mm per glyph
MIN_LABEL_LENGTH = 1.27 + len(NET) * 1.0


def _pin(x: float, y: float, orientation: float) -> dict:
    # KiCad pin "at" is the connection point; the pin runs from there into the body.
    return {
        "number": "1",
        "name": "PB0",
        "x": x,
        "y": y,
        "orientation": orientation,
        "length": 2.54,
    }


@pytest.mark.parametrize(
    "orientation, extent",
    [
        (180, lambda b, x, y: b[2] - x),  # right-side pin, label grows right
        (0, lambda b, x, y: x - b[0]),  # left-side pin, label grows left
        (270, lambda b, x, y: b[3] - y),  # top pin (lib y up), label grows up
        (90, lambda b, x, y: y - b[1]),  # bottom pin, label grows down
    ],
)
def test_label_space_starts_at_connection_point(orientation, extent) -> None:
    x, y = 15.24, 5.08
    bounds = SymbolBoundingBoxCalculator._get_pin_bounds(
        _pin(x, y, orientation), {"1": NET}
    )

    assert extent(bounds, x, y) >= MIN_LABEL_LENGTH


def test_bounding_box_uses_net_names_for_label_width() -> None:
    symbol = {
        "shapes": [
            {"shape_type": "rectangle", "start": [-5.08, -5.08], "end": [5.08, 5.08]}
        ],
        "pins": [_pin(7.62, 0.0, 180)],
    }

    short = SymbolBoundingBoxCalculator.calculate_bounding_box(
        symbol, pin_net_map={"1": "A"}
    )
    long = SymbolBoundingBoxCalculator.calculate_bounding_box(
        symbol, pin_net_map={"1": NET}
    )

    assert long[2] - short[2] >= (len(NET) - 1) * 1.0
