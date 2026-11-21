"""Pure geometry helpers for schematic pin positions and symbol extents.

Library symbol coordinates are y-up; schematic coordinates are y-down.

``_rotate`` below rotates a pin offset the way KiCad rotates a symbol on
screen; see its docstring for the exact formula and the kicad-cli-verified
convention it follows. This is *not* the same sign convention as
``circuit_synth.kicad.schematic.geometry_utils.GeometryUtils.calculate_pin_label_position_from_dict``,
which is the canonical implementation used by fresh generation's label
placement and by the synchronizer; that function was left unchanged (see
its own comment for why) and the two now disagree for 90/270 degree
rotations. The pin math here does **not** reproduce that function's math —
it was independently derived and checked against ``kicad-cli`` netlist
export output instead.
"""

import math
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

GRID: float = 1.27


def snap(v: float, grid: float = GRID) -> float:
    """Round ``v`` to the nearest multiple of ``grid`` (result rounded to 4 places)."""
    return round(round(v / grid) * grid, 4)


def _rotate(x: float, y: float, rotation: float) -> Tuple[float, float]:
    """Rotate a schematic (y-down) vector the way KiCad rotates a symbol.

    KiCad's symbol ``(at x y angle)`` turns the symbol counter-clockwise on
    screen, which in y-down coordinates is (x, y) -> (x cos + y sin,
    -x sin + y cos). Checked against ``kicad-cli`` netlist export: a
    ``Device:R`` at angle 270 has pin 1 on the right.
    """
    r = math.radians(rotation)
    return (
        x * math.cos(r) + y * math.sin(r),
        -x * math.sin(r) + y * math.cos(r),
    )


def pin_position(
    comp_x: float, comp_y: float, rotation: float, pin: dict
) -> Tuple[float, float]:
    """Return the schematic position of a pin's connection end.

    Args:
        comp_x: Component origin x in schematic coordinates.
        comp_y: Component origin y in schematic coordinates.
        rotation: Component rotation in degrees.
        pin: Pin dict with library ``x`` and ``y``.
    """
    local_x = float(pin.get("x", 0.0))
    local_y = -float(pin.get("y", 0.0))
    rx, ry = _rotate(local_x, local_y, rotation)
    return comp_x + rx, comp_y + ry


def pin_outward(rotation: float, pin: dict) -> Tuple[int, int]:
    """Return the unit axis vector (schematic coords) pointing away from the body."""
    out = math.radians(float(pin.get("orientation", 0.0)) + 180.0)
    dx, dy = math.cos(out), -math.sin(out)  # flip lib y
    rx, ry = _rotate(dx, dy, rotation)
    return int(round(rx)), int(round(ry))


@dataclass(frozen=True)
class Rect:
    """Axis-aligned rectangle with x1<=x2 and y1<=y2."""

    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def width(self) -> float:
        return self.x2 - self.x1

    @property
    def height(self) -> float:
        return self.y2 - self.y1

    @property
    def center(self) -> Tuple[float, float]:
        return (self.x1 + self.x2) / 2, (self.y1 + self.y2) / 2

    def union(self, other: "Rect") -> "Rect":
        """Return the smallest rectangle containing both."""
        return Rect(
            min(self.x1, other.x1),
            min(self.y1, other.y1),
            max(self.x2, other.x2),
            max(self.y2, other.y2),
        )

    def intersects(self, other: "Rect", clearance: float = 0.0) -> bool:
        """True if the rectangles are closer than ``clearance`` (or overlap)."""
        return (
            self.x1 - clearance < other.x2
            and other.x1 - clearance < self.x2
            and self.y1 - clearance < other.y2
            and other.y1 - clearance < self.y2
        )

    def contains(self, x: float, y: float) -> bool:
        """True if the point lies inside or on the boundary."""
        return self.x1 <= x <= self.x2 and self.y1 <= y <= self.y2

    def translated(self, dx: float, dy: float) -> "Rect":
        """Return a copy shifted by (dx, dy)."""
        return Rect(self.x1 + dx, self.y1 + dy, self.x2 + dx, self.y2 + dy)


def symbol_rect(
    lib_data: dict,
    rotation: float,
    pin_net_map: Optional[Dict[str, str]],
    include_properties: bool,
) -> Rect:
    """Return a symbol's bounding box relative to its origin, in schematic coords.

    ``calculate_bounding_box`` returns raw library coordinates (y-up). The body
    box (computed with properties off) is flipped to y-down and rotated with the
    same math as ``pin_position``.

    With ``include_properties`` the property-text margins are added in schematic
    coordinates after rotation: the Reference margin above (smaller y) and the
    Value/Footprint margin below (larger y), plus a horizontal extension centered
    on the body. The generator places property text horizontally above/below the
    symbol regardless of symbol rotation, so these margins do not rotate. Margin
    sizes are taken from the difference between the calculator's results with
    properties on and off, so they stay in sync with the calculator.
    """
    from circuit_synth.kicad.sch_gen.symbol_geometry import (
        SymbolBoundingBoxCalculator,
    )

    calc = SymbolBoundingBoxCalculator.calculate_bounding_box
    net_map = pin_net_map or {}
    min_x, min_y, max_x, max_y = calc(
        lib_data, include_properties=False, pin_net_map=net_map
    )
    corners = [_rotate(x, -y, rotation) for x in (min_x, max_x) for y in (min_y, max_y)]
    xs = [c[0] for c in corners]
    ys = [c[1] for c in corners]
    rect = Rect(min(xs), min(ys), max(xs), max(ys))
    if not include_properties:
        return rect

    on_min_x, on_min_y, on_max_x, on_max_y = calc(
        lib_data, include_properties=True, pin_net_map=net_map
    )
    above = min_y - on_min_y  # calculator extends min_y for the Reference label
    below = on_max_y - max_y  # and max_y for Value/Footprint labels
    cx = rect.center[0]
    half_w = max(on_max_x - on_min_x, 0.0) / 2
    return Rect(
        min(rect.x1, cx - half_w),
        rect.y1 - above,
        max(rect.x2, cx + half_w),
        rect.y2 + below,
    )
