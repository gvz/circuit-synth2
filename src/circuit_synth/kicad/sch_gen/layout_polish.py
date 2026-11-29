"""Human-readability layout polish for generated KiCad schematics.

Runs at the end of ``SchematicWriter.generate_s_expr()`` (after placement,
wiring, net labels, power symbols, and hierarchical sheets are created) to:

1. Shift the schematic onto a clean 2.54 mm grid inside KiCad's usable sheet
   frame so vertical labels, power symbols, and hierarchical sheet titles
   never clip the drawing border (eliminating Tier 0 ``out_of_frame`` errors).
2. Place every component's ``Reference`` and ``Value`` properties upright
   (horizontal on screen) outside symbol bodies, pin numbers/names, wires,
   net labels, and other text boxes using collision-aware candidate scoring.
3. Place power symbol ``Value`` text cleanly and collision-aware without
   requiring post-write regex patching.

All coordinates remain strictly deterministic and grid-friendly; electrical
connectivity (pins, wires, junctions, labels) is preserved identically.
"""

from __future__ import annotations

import logging
import math
import uuid
from typing import Dict, List, Optional, Sequence, Tuple

import sexpdata
from kicad_sch_api.core.types import Point

from circuit_synth.kicad.kicad_symbol_cache import SymbolLibCache

from .local_wiring.geometry import Rect, pin_outward, pin_position
from .symbol_geometry import SymbolBoundingBoxCalculator

logger = logging.getLogger(__name__)

# Standard KiCad sheet dimensions (width, height) in mm, smallest first.
_PAPER_ORDER: Tuple[Tuple[str, float, float], ...] = (
    ("A4", 297.0, 210.0),
    ("A3", 420.0, 297.0),
    ("A2", 594.0, 420.0),
    ("A1", 841.0, 594.0),
    ("A0", 1189.0, 841.0),
)
_PAPER_DIM: Dict[str, Tuple[float, float]] = {
    name: (w, h) for name, w, h in _PAPER_ORDER
}

# Safe inset inside KiCad's border frame (usable frame border is at 12.7 mm).
_FRAME_MARGIN: float = 13.5
_SHIFT_GRID: float = 2.54
_PROP_GRID: float = 0.635

# KiCad 1.27 mm stroke-font metrics (empirically matched to kicad-cli SVG).
_CHAR_W: float = 1.12
_TEXT_PAD_X: float = 0.45
_TEXT_H: float = 1.60


def _paper_dimensions(paper_size: str) -> Tuple[float, float]:
    return _PAPER_DIM.get(paper_size, (297.0, 210.0))


def _estimate_text_size(text: str, font_size: float = 1.27) -> Tuple[float, float]:
    scale = font_size / 1.27 if font_size > 0 else 1.0
    width = max(1, len(text)) * _CHAR_W * scale + _TEXT_PAD_X * scale
    height = _TEXT_H * scale
    return width, height


def _unit_lib_data(lib_data: dict, unit_num: int) -> dict:
    """Filter symbol graphics & pins to those drawn for ``unit_num``."""
    keep = lambda item: int(item.get("unit", 0) or 0) in (0, unit_num)
    filtered = dict(lib_data)
    filtered["pins"] = [p for p in (lib_data.get("pins") or []) if keep(p)]
    filtered["graphics"] = [g for g in (lib_data.get("graphics") or []) if keep(g)]
    if "shapes" in lib_data:
        filtered["shapes"] = [s for s in (lib_data.get("shapes") or []) if keep(s)]
    if "sub_symbols" in lib_data:
        filtered["sub_symbols"] = [
            sub for sub in (lib_data.get("sub_symbols") or []) if keep(sub)
        ]
    return filtered


def _symbol_graphics_and_pins_bbox(
    unit_data: dict, cx: float, cy: float, rotation: float
) -> Tuple[Rect, Rect]:
    """Return ``(graphics_bbox, body_with_pins_bbox)`` in schematic coordinates.

    ``graphics_bbox`` covers only drawn symbol shapes (rectangles/polylines/arcs),
    while ``body_with_pins_bbox`` also includes pin stems up to pin endpoints.
    """
    shape_pts: List[Tuple[float, float]] = []
    units = [unit_data] + list(unit_data.get("sub_symbols") or [])
    for unit in units:
        for shape in (unit.get("shapes") or []) + (unit.get("graphics") or []):
            bounds = SymbolBoundingBoxCalculator._get_shape_bounds(shape)
            if bounds:
                x1, y1, x2, y2 = bounds
                shape_pts.extend([(x1, y1), (x2, y2)])

    pin_pts: List[Tuple[float, float]] = []
    for pin in unit_data.get("pins") or []:
        px = float(pin.get("x", 0.0))
        py = float(pin.get("y", 0.0))
        length = float(pin.get("length", 0.0))
        ang = math.radians(float(pin.get("orientation", 0.0)))
        pin_pts.append((px, py))
        pin_pts.append((px + length * math.cos(ang), py + length * math.sin(ang)))

    def _to_rect(lib_pts: List[Tuple[float, float]]) -> Rect:
        if not lib_pts:
            return Rect(cx - 1.27, cy - 1.27, cx + 1.27, cy + 1.27)
        spts = [pin_position(cx, cy, rotation, {"x": x, "y": y}) for x, y in lib_pts]
        xs = [p[0] for p in spts]
        ys = [p[1] for p in spts]
        return Rect(min(xs), min(ys), max(xs), max(ys))

    gfx_rect = _to_rect(shape_pts) if shape_pts else _to_rect(pin_pts)
    full_rect = _to_rect(shape_pts + pin_pts)
    return gfx_rect, full_rect


def _pin_text_boxes(
    unit_data: dict, cx: float, cy: float, rotation: float
) -> List[Rect]:
    """Approximate obstacle boxes for KiCad's pin numbers & pin names."""
    boxes: List[Rect] = []
    hide_numbers = bool(unit_data.get("hide_pin_numbers", False))
    hide_names = bool(unit_data.get("hide_pin_names", False))
    for pin in unit_data.get("pins") or []:
        tip_x, tip_y = pin_position(cx, cy, rotation, pin)
        ox, oy = pin_outward(rotation, pin)
        length = max(float(pin.get("length", 2.54)), 1.27)
        # Pin stem runs from tip inward by (-ox, -oy) * length
        base_x = tip_x - ox * length
        base_y = tip_y - oy * length

        # Pin number sits along the middle of the pin stem
        if not hide_numbers:
            num = str(pin.get("number", ""))
            if num:
                mx = (tip_x + base_x) / 2.0
                my = (tip_y + base_y) / 2.0
                nw, nh = _estimate_text_size(num, 1.27)
                if ox != 0:  # horizontal pin: pin number sits above stem
                    boxes.append(Rect(mx - nw / 2, my - nh - 0.15, mx + nw / 2, my + 0.15))
                else:  # vertical pin: pin number sits to the left of stem
                    boxes.append(Rect(mx - nh - 0.15, my - nw / 2, mx + 0.15, my + nw / 2))

        # Pin name sits just inside the body past base_x, base_y
        if not hide_names:
            pname = str(pin.get("name", ""))
            if pname and pname != "~":
                pw, ph = _estimate_text_size(pname, 1.27)
                if ox == -1:  # left pin, name extends right inside body
                    boxes.append(Rect(base_x + 0.3, base_y - ph / 2, base_x + 0.3 + pw, base_y + ph / 2))
                elif ox == 1:  # right pin, name extends left inside body
                    boxes.append(Rect(base_x - 0.3 - pw, base_y - ph / 2, base_x - 0.3, base_y + ph / 2))
                elif oy == -1:  # top pin, name extends down inside body
                    boxes.append(Rect(base_x - ph / 2, base_y + 0.3, base_x + ph / 2, base_y + 0.3 + pw))
                elif oy == 1:  # bottom pin, name extends up inside body
                    boxes.append(Rect(base_x - ph / 2, base_y - 0.3 - pw, base_x + ph / 2, base_y - 0.3))
    return boxes


def _label_rect(label_dict: dict, hierarchical: bool) -> Rect:
    """Exact schematic bounding box of a local or hierarchical label."""
    pos = label_dict.get("position", {})
    ax = float(pos.get("x", 0.0))
    ay = float(pos.get("y", 0.0))
    text = str(label_dict.get("text", ""))
    rot = int(round(float(label_dict.get("rotation", 0.0)))) % 360
    size = float(label_dict.get("size", 1.27))
    w, h = _estimate_text_size(text, size)

    if hierarchical:
        justify = str(label_dict.get("justify", "left"))
        flag = 1.7
        if rot in (0, 180):
            if justify == "right":
                return Rect(ax - flag - w, ay - h / 2 - 0.2, ax, ay + h / 2 + 0.2)
            return Rect(ax, ay - h / 2 - 0.2, ax + flag + w, ay + h / 2 + 0.2)
        if justify == "right":
            return Rect(ax - h / 2 - 0.2, ay, ax + h / 2 + 0.2, ay + flag + w)
        return Rect(ax - h / 2 - 0.2, ay - flag - w, ax + h / 2 + 0.2, ay)

    # Local label (verified against KiCad SVG rendering):
    # rot 0/180 -> horizontal, justify_h="right" extends left, "left" extends right
    # rot 90/270 -> vertical, justify_h="right" extends down, "left" extends up
    justify_h = str(label_dict.get("justify_h", "left"))
    pad = 0.2
    if rot in (0, 180):
        if justify_h == "right":
            return Rect(ax - pad - w, ay - h - 0.35, ax, ay - 0.1)
        return Rect(ax, ay - h - 0.35, ax + pad + w, ay - 0.1)
    if justify_h == "right":
        return Rect(ax - h - 0.35, ay, ax - 0.1, ay + pad + w)
    return Rect(ax - h - 0.35, ay - pad - w, ax - 0.1, ay)


def _property_rect(
    x: float, y: float, text: str, justify: str, font_size: float = 1.27
) -> Rect:
    """Bounding box for an upright horizontal KiCad symbol property."""
    w, h = _estimate_text_size(text, font_size)
    half_h = h / 2.0
    if justify == "left":
        return Rect(x + 0.15, y - half_h, x + 0.15 + w, y + half_h)
    if justify == "right":
        return Rect(x - 0.15 - w, y - half_h, x - 0.15, y + half_h)
    return Rect(x - w / 2.0, y - half_h, x + w / 2.0, y + half_h)


def _build_property_sexp(
    prop_name: str,
    prop_value: str,
    x: float,
    y: float,
    symbol_rotation: float,
    justify: str = "center",
    hide: bool = False,
    font_size: float = 1.27,
) -> list:
    """Build a KiCad S-expression list for ``__sexp_Reference`` / ``__sexp_Value``.

    KiCad applies ``symbol_rotation`` on top of a property's ``(at x y angle)``,
    so setting ``prop_angle = (-symbol_rotation) % 360`` guarantees upright
    horizontal text regardless of component rotation.
    """
    prop_angle = (-int(round(symbol_rotation))) % 360
    effects: list = [
        sexpdata.Symbol("effects"),
        [sexpdata.Symbol("font"), [sexpdata.Symbol("size"), font_size, font_size]],
    ]
    if justify in ("left", "right"):
        effects.append([sexpdata.Symbol("justify"), sexpdata.Symbol(justify)])
    if hide:
        effects.append([sexpdata.Symbol("hide"), sexpdata.Symbol("yes")])

    rx = round(x, 4)
    ry = round(y, 4)
    return [
        sexpdata.Symbol("property"),
        prop_name,
        prop_value,
        [sexpdata.Symbol("at"), rx, ry, prop_angle],
        effects,
    ]


def _get_comp_unit(comp) -> int:
    """Return the 1-based KiCad unit number for ``comp`` (handles kicad_sch_api wrapper)."""
    data = getattr(comp, "_data", None)
    if data is not None:
        u = getattr(data, "unit", None)
        if u is not None:
            return int(u)
    return int(getattr(comp, "unit", 1) or 1)


def _is_power_component(comp) -> bool:
    lib_id = getattr(comp, "lib_id", "") or ""
    ref = getattr(comp, "reference", "") or ""
    return lib_id.startswith("power:") or ref.startswith("#PWR")


def _power_value_default_pos(
    lib_id: str, px: float, py: float, rotation: float
) -> Tuple[float, float, str]:
    """Default KiCad offset + justification for a power symbol's Value text."""
    rot = int(round(rotation)) % 360
    is_gnd = "GND" in lib_id or "VSS" in lib_id
    offset = 3.81 if is_gnd else 3.81
    if rot == 0:
        return (px, py + offset, "center") if is_gnd else (px, py - offset, "center")
    if rot == 180:
        return (px, py - offset, "center") if is_gnd else (px, py + offset, "center")
    if rot == 90:
        return (px + offset, py, "left") if is_gnd else (px - offset, py, "right")
    if rot == 270:
        return (px - offset, py, "right") if is_gnd else (px + offset, py, "left")
    return (px, py - offset, "center")


def content_rects(schematic, power_fixes: Sequence[dict]) -> List[Rect]:
    """Boxes of every existing visual element on ``schematic``, one per element.

    Components (body and pins, or a power symbol and its value), wires and
    buses, bus entries, local and hierarchical labels and sheets with their
    name and file text. ``power_fixes`` is accepted for symmetry with
    :func:`_compute_content_bounds`.
    """
    rects: List[Rect] = []
    data = getattr(schematic, "_data", {}) or {}

    for comp in schematic.components:
        cx = float(comp.position.x)
        cy = float(comp.position.y)
        rot = float(getattr(comp, "rotation", 0.0) or 0.0)
        if _is_power_component(comp):
            rects.append(Rect(cx - 2.54, cy - 2.54, cx + 2.54, cy + 2.54))
            vx, vy, vj = _power_value_default_pos(comp.lib_id, cx, cy, rot)
            rects.append(_property_rect(vx, vy, str(comp.value or ""), vj))
            continue

        lib_data = SymbolLibCache.get_symbol_data(comp.lib_id)
        if lib_data:
            u = _get_comp_unit(comp)
            unit_data = _unit_lib_data(lib_data, u)
            _, full_rect = _symbol_graphics_and_pins_bbox(unit_data, cx, cy, rot)
            rects.append(full_rect)
        else:
            rects.append(Rect(cx - 5.08, cy - 5.08, cx + 5.08, cy + 5.08))

    for wire in data.get("wires", []):
        pts = wire.get("points", [])
        if pts:
            xs = [float(p["x"]) for p in pts]
            ys = [float(p["y"]) for p in pts]
            rects.append(Rect(min(xs), min(ys), max(xs), max(ys)))

    for entry in data.get("bus_entries", []):
        pos = entry.get("position") or {}
        size = entry.get("size") or {}
        ex = float(pos.get("x", 0.0))
        ey = float(pos.get("y", 0.0))
        fx = ex + float(size.get("x", 2.54))
        fy = ey + float(size.get("y", 2.54))
        rects.append(Rect(min(ex, fx), min(ey, fy), max(ex, fx), max(ey, fy)))

    for lb in data.get("labels", []):
        rects.append(_label_rect(lb, hierarchical=False))

    for hlb in data.get("hierarchical_labels", []):
        rects.append(_label_rect(hlb, hierarchical=True))

    for sh in data.get("sheets", []):
        pos = sh.get("position", {})
        sz = sh.get("size", {})
        sx = float(pos.get("x", 0.0))
        sy = float(pos.get("y", 0.0))
        sw = float(sz.get("width", 25.4))
        sh_h = float(sz.get("height", 20.32))
        # KiCad draws Sheetname ~2.5 mm above sy and Sheetfile ~2.5 mm below sy + sh_h
        name_w, _ = _estimate_text_size(str(sh.get("name", "")), 1.27)
        rects.append(Rect(sx, sy - 3.5, max(sx + sw, sx + name_w), sy + sh_h + 3.0))
    return rects


def _compute_content_bounds(schematic, power_fixes: Sequence[dict]) -> Optional[Rect]:
    """Compute bounding box of all existing visual elements on ``schematic``."""
    rects = content_rects(schematic, power_fixes)
    if not rects:
        return None
    out = rects[0]
    for r in rects[1:]:
        out = out.union(r)
    return out


def _shift_schematic(schematic, dx: float, dy: float, power_fixes: List[dict]) -> None:
    """Uniformly shift every coordinate on ``schematic`` by ``(dx, dy)``."""
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return

    for comp in schematic.components:
        comp.position = Point(
            round(comp.position.x + dx, 4), round(comp.position.y + dy, 4)
        )

    data = getattr(schematic, "_data", {}) or {}

    for wire in data.get("wires", []):
        for pt in wire.get("points", []):
            pt["x"] = round(float(pt["x"]) + dx, 4)
            pt["y"] = round(float(pt["y"]) + dy, 4)

    for key in ("junctions", "no_connects", "labels", "hierarchical_labels", "texts"):
        for item in data.get(key, []):
            pos = item.get("position")
            if isinstance(pos, dict) and "x" in pos and "y" in pos:
                pos["x"] = round(float(pos["x"]) + dx, 4)
                pos["y"] = round(float(pos["y"]) + dy, 4)

    for entry in data.get("bus_entries", []):
        pos = entry.get("position")
        if isinstance(pos, dict) and "x" in pos and "y" in pos:
            pos["x"] = round(float(pos["x"]) + dx, 4)
            pos["y"] = round(float(pos["y"]) + dy, 4)

    for tb in data.get("text_boxes", []):
        pos = tb.get("position")
        if isinstance(pos, dict) and "x" in pos and "y" in pos:
            pos["x"] = round(float(pos["x"]) + dx, 4)
            pos["y"] = round(float(pos["y"]) + dy, 4)

    for rect in data.get("rectangles", []):
        for end in ("start", "end"):
            pt = rect.get(end)
            if isinstance(pt, dict) and "x" in pt and "y" in pt:
                pt["x"] = round(float(pt["x"]) + dx, 4)
                pt["y"] = round(float(pt["y"]) + dy, 4)

    for sh in data.get("sheets", []):
        pos = sh.get("position")
        if isinstance(pos, dict) and "x" in pos and "y" in pos:
            pos["x"] = round(float(pos["x"]) + dx, 4)
            pos["y"] = round(float(pos["y"]) + dy, 4)
        for pin in sh.get("pins", []):
            ppos = pin.get("position")
            if isinstance(ppos, dict) and "x" in ppos and "y" in ppos:
                ppos["x"] = round(float(ppos["x"]) + dx, 4)
                ppos["y"] = round(float(ppos["y"]) + dy, 4)

    for pinfo in power_fixes:
        px, py = pinfo["position"]
        pinfo["position"] = (round(px + dx, 4), round(py + dy, 4))


def _ensure_inside_usable_frame(
    schematic, paper_size: str, power_fixes: List[dict]
) -> str:
    """Shift content inside KiCad's usable frame and bump paper size if needed."""
    bounds = _compute_content_bounds(schematic, power_fixes)
    if bounds is None:
        return paper_size

    dx = 0.0
    dy = 0.0
    if bounds.x1 < _FRAME_MARGIN:
        dx = math.ceil((_FRAME_MARGIN - bounds.x1) / _SHIFT_GRID - 1e-9) * _SHIFT_GRID
    if bounds.y1 < _FRAME_MARGIN:
        dy = math.ceil((_FRAME_MARGIN - bounds.y1) / _SHIFT_GRID - 1e-9) * _SHIFT_GRID

    if dx > 0.0 or dy > 0.0:
        logger.debug(
            "Shifting schematic by (%.2f, %.2f) mm to keep all elements inside frame",
            dx,
            dy,
        )
        _shift_schematic(schematic, dx, dy, power_fixes)

    new_max_x = bounds.x2 + dx
    new_max_y = bounds.y2 + dy

    # Ensure paper size accommodates the shifted extent cleanly
    cur_idx = 0
    for i, (name, _, _) in enumerate(_PAPER_ORDER):
        if name == paper_size:
            cur_idx = i
            break
    chosen = paper_size
    for name, pw, ph in _PAPER_ORDER[cur_idx:]:
        chosen = name
        if new_max_x <= pw - _FRAME_MARGIN and new_max_y <= ph - _FRAME_MARGIN:
            break

    if chosen != paper_size:
        logger.info(
            "Upgrading sheet paper size %s -> %s to prevent border clipping",
            paper_size,
            chosen,
        )
        schematic.set_paper_size(chosen)
    return chosen


def _is_horizontal_two_pin(unit_data: dict, cx: float, cy: float, rot: float) -> Optional[bool]:
    """Return True for horizontal 2-pin parts, False for vertical 2-pin, None otherwise."""
    pins = unit_data.get("pins") or []
    if len(pins) != 2:
        return None
    p1 = pin_position(cx, cy, rot, pins[0])
    p2 = pin_position(cx, cy, rot, pins[1])
    return abs(p1[0] - p2[0]) > abs(p1[1] - p2[1])


def _snap_prop(v: float) -> float:
    return round(round(v / _PROP_GRID) * _PROP_GRID, 4)


def _generate_candidate_pairs(
    gfx: Rect,
    full: Rect,
    two_pin_horiz: Optional[bool],
    has_val: bool,
) -> List[Tuple[Tuple[float, float, str], Optional[Tuple[float, float, str]], float]]:
    """Generate human-natural ``(ref_slot, val_slot, pref_penalty)`` candidates.

    Each slot is ``(x, y, justify)`` for an upright horizontal property.
    ``pref_penalty`` is a small tie-breaker (0..4) favoring textbook KiCad placement.
    """
    cx = (gfx.x1 + gfx.x2) / 2.0
    cy = (gfx.y1 + gfx.y2) / 2.0
    gap = 1.40
    row_step = 1.95
    side_gap = 1.15

    # Use graphics box for sides without pins, full box for sides with pins
    top_y = gfx.y1 - gap
    bot_y = gfx.y2 + gap
    full_top_y = full.y1 - gap
    full_bot_y = full.y2 + gap
    right_x = gfx.x2 + side_gap
    left_x = gfx.x1 - side_gap
    full_right_x = full.x2 + side_gap
    full_left_x = full.x1 - side_gap

    cands: List[
        Tuple[Tuple[float, float, str], Optional[Tuple[float, float, str]], float]
    ] = []

    def add(
        rx: float,
        ry: float,
        rj: str,
        vx: float,
        vy: float,
        vj: str,
        pref: float,
    ) -> None:
        rslot = (_snap_prop(rx), _snap_prop(ry), rj)
        vslot = (_snap_prop(vx), _snap_prop(vy), vj) if has_val else None
        cands.append((rslot, vslot, pref))

    if two_pin_horiz is True:
        # Horizontal 2-pin passive (e.g. R/C/L at 90/270): Ref above, Value below!
        for extra_idx, extra in enumerate((0.0, 1.27, 2.54, 3.81, 5.08)):
            ep = extra_idx * 0.6
            # Split top/bottom (classic)
            add(cx, top_y - extra, "center", cx, bot_y + extra, "center", 0.0 + ep)
            # Both stacked above
            add(cx, top_y - row_step - extra, "center", cx, top_y - extra, "center", 0.4 + ep)
            # Both stacked below
            add(cx, bot_y + extra, "center", cx, bot_y + row_step + extra, "center", 0.5 + ep)
            # Side-by-side on one clear row (great when boxed between parallel wires)
            add(cx - 0.635, top_y - extra, "right", cx + 0.635, top_y - extra, "left", 0.65 + ep)
            add(cx - 0.635, bot_y + extra, "right", cx + 0.635, bot_y + extra, "left", 0.70 + ep)
            # Left/right shifted along horizontal axis to dodge vertical wires/labels
            for dx in (-2.54, 2.54, -5.08, 5.08):
                dp = abs(dx) * 0.12
                add(cx + dx, top_y - extra, "center", cx + dx, bot_y + extra, "center", 0.8 + ep + dp)
                add(cx + dx, top_y - row_step - extra, "center", cx + dx, top_y - extra, "center", 1.0 + ep + dp)
                add(cx + dx, bot_y + extra, "center", cx + dx, bot_y + row_step + extra, "center", 1.1 + ep + dp)
        # Sideways fallback past pins
        add(full_right_x, cy - row_step / 2, "left", full_right_x, cy + row_step / 2, "left", 2.5)
        add(full_left_x, cy - row_step / 2, "right", full_left_x, cy + row_step / 2, "right", 2.6)

    elif two_pin_horiz is False:
        # Vertical 2-pin passive (R/C/D at 0/180): stacked to the RIGHT or LEFT!
        for extra_idx, extra in enumerate((0.0, 1.27, 2.54, 3.81)):
            ep = extra_idx * 0.6
            # Right side stacked (classic KiCad R/C style)
            add(right_x + extra, cy - row_step / 2, "left", right_x + extra, cy + row_step / 2, "left", 0.0 + ep)
            # Left side stacked
            add(left_x - extra, cy - row_step / 2, "right", left_x - extra, cy + row_step / 2, "right", 0.15 + ep)
            # Split left/right
            add(left_x - extra, cy, "right", right_x + extra, cy, "left", 0.4 + ep)
            add(right_x + extra, cy, "left", left_x - extra, cy, "right", 0.45 + ep)
            # Vertical nudges along right/left to clear adjacent pin labels
            for dy in (-1.905, 1.905, -3.81, 3.81):
                dp = abs(dy) * 0.12
                add(right_x + extra, cy + dy - row_step / 2, "left", right_x + extra, cy + dy + row_step / 2, "left", 0.8 + ep + dp)
                add(left_x - extra, cy + dy - row_step / 2, "right", left_x - extra, cy + dy + row_step / 2, "right", 0.9 + ep + dp)
        # Top/bottom fallback outside pin ends
        add(cx, full_top_y, "center", cx, full_bot_y, "center", 2.2)
        add(cx, full_top_y - row_step, "center", cx, full_top_y, "center", 2.4)
        add(cx, full_bot_y, "center", cx, full_bot_y + row_step, "center", 2.5)

    else:
        # Multi-pin IC / connector / transistor: above top edge & below bottom edge
        top_ref = min(top_y, full_top_y) if (full.y1 < gfx.y1 - 0.5) else top_y
        bot_ref = max(bot_y, full_bot_y) if (full.y2 > gfx.y2 + 0.5) else bot_y
        x_anchors = [
            (gfx.x1, "left", 0.0),
            (cx, "center", 0.1),
            (gfx.x2, "right", 0.2),
        ]
        for extra_idx, extra in enumerate((0.0, 1.27, 2.54, 3.81, 5.08)):
            ep = extra_idx * 0.5
            for ax, aj, ap in x_anchors:
                # Classic: Ref above top, Value below bottom
                add(ax, top_ref - extra, aj, ax, bot_ref + extra, aj, 0.0 + ep + ap)
                # Both stacked above top (great when bottom has pins/power)
                add(ax, top_ref - row_step - extra, aj, ax, top_ref - extra, aj, 0.3 + ep + ap)
                # Both stacked below bottom
                add(ax, bot_ref + extra, aj, ax, bot_ref + row_step + extra, aj, 0.4 + ep + ap)
            # Side-by-side on top edge (Ref left, Value right)
            if gfx.width >= 10.0:
                add(gfx.x1, top_ref - extra, "left", gfx.x2, top_ref - extra, "right", 0.25 + ep)
                add(gfx.x1, bot_ref + extra, "left", gfx.x2, bot_ref + extra, "right", 0.45 + ep)
            # Also try closer to gfx top/bottom when pins are only on left/right
            if abs(top_ref - top_y) > 0.5 or abs(bot_ref - bot_y) > 0.5:
                add(gfx.x1, top_y - extra, "left", gfx.x1, bot_y + extra, "left", 0.35 + ep)
                add(cx, top_y - extra, "center", cx, bot_y + extra, "center", 0.35 + ep)
        # Left/right side fallback if top & bottom are crowded
        for extra in (0.0, 2.54):
            add(full_right_x + extra, gfx.y1 + 1.27, "left", full_right_x + extra, gfx.y1 + 1.27 + row_step, "left", 2.0)
            add(full_left_x - extra, gfx.y1 + 1.27, "right", full_left_x - extra, gfx.y1 + 1.27 + row_step, "right", 2.1)

    return cands


def _score_rect(
    rect: Rect,
    frame: Rect,
    body_boxes: Sequence[Rect],
    text_boxes: Sequence[Rect],
    wire_boxes: Sequence[Rect],
) -> float:
    """Compute collision cost for placing one text box at ``rect``."""
    cost = 0.0
    # Hard penalty for clipping sheet frame
    if (
        rect.x1 < frame.x1
        or rect.y1 < frame.y1
        or rect.x2 > frame.x2
        or rect.y2 > frame.y2
    ):
        cost += 10000.0

    # Symbol bodies + pin lines (strict 0.25 mm clearance)
    for b in body_boxes:
        if rect.intersects(b, clearance=0.25):
            cost += 1000.0

    # Other text boxes: labels, pin names, pin numbers, other Ref/Val
    for t in text_boxes:
        if rect.intersects(t, clearance=0.20):
            cost += 800.0

    # Wire segments
    for w in wire_boxes:
        if rect.intersects(w, clearance=0.15):
            cost += 400.0

    return cost


def _place_single_text(
    text: str,
    slots: Sequence[Tuple[float, float, str, float]],
    frame: Rect,
    body_boxes: Sequence[Rect],
    text_boxes: Sequence[Rect],
    wire_boxes: Sequence[Rect],
) -> Tuple[float, float, str, Rect]:
    """Pick the minimum-cost single text slot."""
    best = None
    best_cost = float("inf")
    for x, y, justify, pref in slots:
        rect = _property_rect(x, y, text, justify)
        c = _score_rect(rect, frame, body_boxes, text_boxes, wire_boxes) + pref
        if c < best_cost:
            best_cost = c
            best = (x, y, justify, rect)
            if c < 0.05:
                break
    assert best is not None
    return best


def _pt_near(ax: float, ay: float, bx: float, by: float, tol: float = 0.1) -> bool:
    return abs(ax - bx) <= tol and abs(ay - by) <= tol


def _point_to_segment_dist(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float
) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 < 1e-9:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _seg_safe_extension(
    lx: float,
    ly: float,
    nx: float,
    ny: float,
    own_seg_idx: Optional[int],
    wire_segs: Sequence[Tuple[float, float, float, float]],
    pin_points: Sequence[Tuple[float, float]],
    body_boxes: Sequence[Rect],
    frame: Rect,
    skip_start_pin: bool = False,
    gfx_boxes: Optional[Sequence[Rect]] = None,
    pin_text_boxes: Optional[Sequence[Rect]] = None,
) -> bool:
    """Return True iff axis-aligned wire ``(lx, ly) -> (nx, ny)`` is electrically safe.

    Allows strictly perpendicular interior crossings of existing wires (KiCad
    does not connect crossing wires without a junction), while forbidding any
    contact with pins, symbol bodies, pin text, wire endpoints, or collinear wires.
    """
    if not (
        frame.x1 <= nx <= frame.x2
        and frame.y1 <= ny <= frame.y2
    ):
        return False

    cand_horiz = abs(ly - ny) < 1e-4
    seg_rect = Rect(min(lx, nx), min(ly, ny), max(lx, nx), max(ly, ny))

    # Never enter symbol bodies / sheet rects (for bare pin starts, allow leaving
    # the pin's own full_rect while still forbidding its graphics body).
    gboxes = gfx_boxes if gfx_boxes is not None else body_boxes
    for b, gb in zip(body_boxes, gboxes):
        if skip_start_pin and (
            b.x1 - 0.15 <= lx <= b.x2 + 0.15 and b.y1 - 0.15 <= ly <= b.y2 + 0.15
        ):
            if seg_rect.intersects(gb, clearance=0.25):
                return False
        else:
            if seg_rect.intersects(b, clearance=0.25):
                return False

    # Never draw an extension wire across pin numbers or pin names
    if pin_text_boxes:
        for ptb in pin_text_boxes:
            if seg_rect.intersects(ptb, clearance=0.20):
                return False

    # Never approach any component or power pin (except the starting pin itself)
    for px, py in pin_points:
        if skip_start_pin and _pt_near(px, py, lx, ly):
            continue
        if _point_to_segment_dist(px, py, lx, ly, nx, ny) < 0.55:
            return False

    # Check all existing wire segments
    for idx, (x1, y1, x2, y2) in enumerate(wire_segs):
        other_horiz = abs(y1 - y2) < 1e-4
        # New free tip (nx, ny) must stay strictly away from every existing wire
        if _point_to_segment_dist(nx, ny, x1, y1, x2, y2) < 0.55:
            return False

        if own_seg_idx is not None and idx == own_seg_idx:
            # Must not backtrack over own stub segment
            ox, oy = (x2, y2) if _pt_near(x1, y1, lx, ly) else (x1, y1)
            if cand_horiz == other_horiz:
                if (nx - lx) * (ox - lx) + (ny - ly) * (oy - ly) > 1e-4:
                    return False
            continue

        # Never touch any endpoint of another wire
        if _point_to_segment_dist(x1, y1, lx, ly, nx, ny) < 0.55:
            return False
        if _point_to_segment_dist(x2, y2, lx, ly, nx, ny) < 0.55:
            return False

        if cand_horiz == other_horiz:
            # Parallel wires must not overlap or run within 0.55 mm collinearly
            if cand_horiz:
                if abs(ly - y1) < 0.55 and min(lx, nx) <= max(x1, x2) + 0.55 and max(lx, nx) >= min(x1, x2) - 0.55:
                    return False
            else:
                if abs(lx - x1) < 0.55 and min(ly, ny) <= max(y1, y2) + 0.55 and max(ly, ny) >= min(y1, y2) - 0.55:
                    return False
        else:
            # Perpendicular: interior crossing is legal, but keep >= 0.55 mm from (lx, ly)
            if cand_horiz:
                cx_i, cy_i = x1, ly
                in_c = min(lx, nx) - 0.55 <= cx_i <= max(lx, nx) + 0.55
                in_o = min(y1, y2) - 0.55 <= cy_i <= max(y1, y2) + 0.55
            else:
                cx_i, cy_i = lx, y1
                in_c = min(ly, ny) - 0.55 <= cy_i <= max(ly, ny) + 0.55
                in_o = min(x1, x2) - 0.55 <= cx_i <= max(x1, x2) + 0.55
            if in_c and in_o:
                if math.hypot(cx_i - lx, cy_i - ly) < 0.55:
                    return False
    return True


def _label_collision_cost(
    ax: float,
    ay: float,
    lrect: Rect,
    frame: Rect,
    body_boxes: Sequence[Rect],
    gfx_boxes: Sequence[Rect],
    other_text_boxes: Sequence[Rect],
    wire_segs: Sequence[Tuple[float, float, float, float]],
    is_pin_label: bool,
) -> float:
    """Score collisions for a label anchored at ``(ax, ay)`` with bbox ``lrect``."""
    cost = 0.0
    if (
        lrect.x1 < frame.x1
        or lrect.y1 < frame.y1
        or lrect.x2 > frame.x2
        or lrect.y2 > frame.y2
    ):
        cost += 10000.0

    # Check symbol bodies: if anchored on a pin of a symbol, check its graphics box
    # (not its own pin tip) so outward pin labels aren't penalized on their own pin.
    for full_b, gfx_b in zip(body_boxes, gfx_boxes):
        if is_pin_label and (
            full_b.x1 - 0.15 <= ax <= full_b.x2 + 0.15
            and full_b.y1 - 0.15 <= ay <= full_b.y2 + 0.15
        ):
            if lrect.intersects(gfx_b, clearance=0.15):
                cost += 1000.0
        else:
            if lrect.intersects(full_b, clearance=0.15):
                cost += 1000.0

    for t in other_text_boxes:
        if lrect.intersects(t, clearance=0.15):
            cost += 800.0

    for x1, y1, x2, y2 in wire_segs:
        # Shrink incident wire away from (ax, ay) by 0.45 mm so touching the label's
        # own attachment point is not counted as an overlap.
        sx1, sy1, sx2, sy2 = x1, y1, x2, y2
        if _pt_near(x1, y1, ax, ay) or _pt_near(x2, y2, ax, ay):
            ox, oy = (x2, y2) if _pt_near(x1, y1, ax, ay) else (x1, y1)
            seg_len = math.hypot(ox - ax, oy - ay)
            if seg_len <= 0.5:
                continue
            ratio = 0.45 / seg_len
            sx1 = ax + (ox - ax) * ratio
            sy1 = ay + (oy - ay) * ratio
            sx2, sy2 = ox, oy
        wbox = Rect(
            min(sx1, sx2) - 0.20,
            min(sy1, sy2) - 0.20,
            max(sx1, sx2) + 0.20,
            max(sy1, sy2) + 0.20,
        )
        if lrect.intersects(wbox, clearance=0.0):
            cost += 600.0
    return cost


def _polish_colliding_labels(
    data: dict,
    frame: Rect,
    body_boxes: Sequence[Rect],
    gfx_boxes: Sequence[Rect],
    pin_text_boxes: Sequence[Rect],
    sheet_text_boxes: Sequence[Rect],
    pin_points: Sequence[Tuple[float, float]],
    sheet_pin_points: Sequence[Tuple[float, float]],
    wire_segs: List[Tuple[float, float, float, float]],
    wire_boxes: List[Rect],
    allow_wire_extensions: bool = True,
) -> None:
    """Resolve hard overlaps on local and hierarchical labels without breaking connectivity.

    Only labels whose initial placement collides (cost >= 400) are adjusted:
    1. First try in-place rotation (0, 180, 90, 270) at the exact attachment point.
    2. If all 4 rotations still collide AND ``allow_wire_extensions`` is enabled
       (wire mode on a sheet with wires) AND the label sits on a free wire-stub
       tip (degree-1 wire endpoint) or a bare trapped component pin (degree-0),
       extend a safe 1-segment (or fallback 2-segment L-shaped) wire into open
       space and place the label cleanly.
    """
    from ..schematic.label_utils import calculate_hierarchical_label_justify

    entries: List[Tuple[dict, bool]] = []
    for lb in data.get("labels", []):
        entries.append((lb, False))
    for hlb in data.get("hierarchical_labels", []):
        entries.append((hlb, True))
    if not entries:
        return

    rects: List[Rect] = [_label_rect(lb, is_h) for lb, is_h in entries]
    fixed_texts: List[Rect] = list(pin_text_boxes) + list(sheet_text_boxes)

    # Identify all points directly on or wired to a hierarchical sheet pin
    sheet_connected_pts: List[Tuple[float, float]] = list(sheet_pin_points)
    for x1, y1, x2, y2 in wire_segs:
        if any(_pt_near(x1, y1, sx, sy) for sx, sy in sheet_pin_points):
            sheet_connected_pts.append((x2, y2))
        if any(_pt_near(x2, y2, sx, sy) for sx, sy in sheet_pin_points):
            sheet_connected_pts.append((x1, y1))

    def _set_label_rot(lb: dict, is_h: bool, rot: float) -> None:
        lb["rotation"] = float(rot)
        j = calculate_hierarchical_label_justify(rot)
        if is_h:
            lb["justify"] = j
        else:
            lb["justify_h"] = j
            lb["justify_v"] = "bottom"

    can_extend_wires = allow_wire_extensions and len(wire_segs) > 0
    bus_segs = [
        (
            float(w["points"][0]["x"]),
            float(w["points"][0]["y"]),
            float(w["points"][-1]["x"]),
            float(w["points"][-1]["y"]),
        )
        for w in data.get("wires", [])
        if w.get("wire_type") == "bus" and len(w.get("points", [])) >= 2
    ]
    entry_ends = [
        (
            float(e["position"]["x"]) + float(e["size"]["x"]),
            float(e["position"]["y"]) + float(e["size"]["y"]),
        )
        for e in data.get("bus_entries", [])
        if e.get("position") and e.get("size")
    ]

    for idx, (lb, is_h) in enumerate(entries):
        pos = lb.get("position", {})
        lx = float(pos.get("x", 0.0))
        ly = float(pos.get("y", 0.0))
        # Never rotate or move labels attached to hierarchical sheet pins (directly,
        # via short stub, or placed 1.27 mm off the sheet border next to a sheet pin).
        if any(_pt_near(lx, ly, sx, sy, tol=2.6) for sx, sy in sheet_connected_pts):
            continue
        # Bus labels (bus_drawing) sit on their bus with the text over it on
        # purpose; the wire-overlap cost would otherwise rotate them off it.
        if any(_point_to_segment_dist(lx, ly, *seg) < 0.05 for seg in bus_segs):
            continue
        # Likewise member labels anchored at a bus entry's wire end (stage 2
        # row wiring): their text lies over their own wire toward the pin.
        if any(_pt_near(lx, ly, ex, ey) for ex, ey in entry_ends):
            continue
        orig_rot = float(lb.get("rotation", 0.0)) % 360.0
        is_pin = any(_pt_near(lx, ly, px, py) for px, py in pin_points)
        other_texts = fixed_texts + [r for j, r in enumerate(rects) if j != idx]

        cur_cost = _label_collision_cost(
            lx, ly, rects[idx], frame, body_boxes, gfx_boxes, other_texts, wire_segs, is_pin
        )
        if cur_cost < 400.0:
            continue

        # Phase A: Try in-place rotation at the exact attachment point (zero wire edits)
        best_rot = orig_rot
        best_cost = cur_cost
        best_rect = rects[idx]
        for cand_rot in (0.0, 180.0, 90.0, 270.0):
            if abs(cand_rot - orig_rot) < 1e-3:
                continue
            trial = dict(lb)
            _set_label_rot(trial, is_h, cand_rot)
            trect = _label_rect(trial, is_h)
            orient_pref = 0.0 if cand_rot in (0.0, 180.0) else 0.5
            c = (
                _label_collision_cost(
                    lx, ly, trect, frame, body_boxes, gfx_boxes, other_texts, wire_segs, is_pin
                )
                + orient_pref
            )
            if c < best_cost:
                best_cost = c
                best_rot = cand_rot
                best_rect = trect

        if best_cost < cur_cost:
            _set_label_rot(lb, is_h, best_rot)
            rects[idx] = best_rect
            cur_cost = best_cost

        if cur_cost < 400.0 or not can_extend_wires:
            continue

        # Phase B: Trapped free wire-stub tip (degree-1) or bare pin label (degree-0)
        incident = [
            w_i
            for w_i, (x1, y1, x2, y2) in enumerate(wire_segs)
            if _pt_near(lx, ly, x1, y1) or _pt_near(lx, ly, x2, y2)
        ]
        if is_pin:
            if len(incident) != 0:
                continue
            own_w_idx: Optional[int] = None
        else:
            if len(incident) != 1:
                continue
            own_w_idx = incident[0]

        # Ensure (lx, ly) is not on the interior of any other wire
        on_other_interior = any(
            w_i != own_w_idx and _point_to_segment_dist(lx, ly, x1, y1, x2, y2) < 0.2
            for w_i, (x1, y1, x2, y2) in enumerate(wire_segs)
        )
        if on_other_interior:
            continue

        best_segs: Optional[List[Tuple[float, float, float, float]]] = None
        best_ext: Optional[Tuple[float, float, float, Rect]] = None
        best_ext_cost = cur_cost

        # Phase B1: 1-segment straight extension
        for dist in (2.54, 5.08, 7.62, 10.16, 12.7, 15.24, 17.78, 20.32):
            for dx, dy in ((0, 1), (0, -1), (1, 0), (-1, 0)):
                nx = round(lx + dx * dist, 4)
                ny = round(ly + dy * dist, 4)
                if not _seg_safe_extension(
                    lx, ly, nx, ny, own_w_idx, wire_segs, pin_points, body_boxes, frame,
                    skip_start_pin=is_pin, gfx_boxes=gfx_boxes, pin_text_boxes=pin_text_boxes,
                ):
                    continue
                ext_segs = wire_segs + [(lx, ly, nx, ny)]
                for cand_rot in (0.0, 180.0, 90.0, 270.0):
                    trial = dict(lb)
                    trial["position"] = {"x": nx, "y": ny}
                    _set_label_rot(trial, is_h, cand_rot)
                    trect = _label_rect(trial, is_h)
                    orient_pref = 0.0 if cand_rot in (0.0, 180.0) else 0.5
                    c = (
                        _label_collision_cost(
                            nx, ny, trect, frame, body_boxes, gfx_boxes, other_texts, ext_segs, False
                        )
                        + orient_pref
                        + dist * 0.25
                    )
                    if c < 400.0 and c < best_ext_cost:
                        best_ext_cost = c
                        best_ext = (nx, ny, cand_rot, trect)
                        best_segs = [(lx, ly, nx, ny)]
            if best_ext is not None:
                break

        # Phase B2: Fallback 2-segment L-shaped escape if straight extensions are boxed in
        if best_ext is None:
            for d1 in (2.54, 5.08):
                for dx1, dy1 in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    mx = round(lx + dx1 * d1, 4)
                    my = round(ly + dy1 * d1, 4)
                    if not _seg_safe_extension(
                        lx, ly, mx, my, own_w_idx, wire_segs, pin_points, body_boxes, frame,
                        skip_start_pin=is_pin, gfx_boxes=gfx_boxes, pin_text_boxes=pin_text_boxes,
                    ):
                        continue
                    mid_segs = wire_segs + [(lx, ly, mx, my)]
                    mid_idx = len(mid_segs) - 1
                    perp_dirs = ((0, -1), (0, 1)) if dx1 != 0 else ((-1, 0), (1, 0))
                    for d2 in (5.08, 7.62, 10.16, 12.7, 15.24, 17.78, 20.32, 22.86, 25.4):
                        for dx2, dy2 in perp_dirs:
                            nx = round(mx + dx2 * d2, 4)
                            ny = round(my + dy2 * d2, 4)
                            if not _seg_safe_extension(
                                mx, my, nx, ny, mid_idx, mid_segs, pin_points, body_boxes, frame,
                                pin_text_boxes=pin_text_boxes,
                            ):
                                continue
                            ext_segs = mid_segs + [(mx, my, nx, ny)]
                            for cand_rot in (0.0, 180.0, 90.0, 270.0):
                                trial = dict(lb)
                                trial["position"] = {"x": nx, "y": ny}
                                _set_label_rot(trial, is_h, cand_rot)
                                trect = _label_rect(trial, is_h)
                                orient_pref = 0.0 if cand_rot in (0.0, 180.0) else 0.5
                                c = (
                                    _label_collision_cost(
                                        nx, ny, trect, frame, body_boxes, gfx_boxes, other_texts, ext_segs, False
                                    )
                                    + orient_pref
                                    + (d1 + d2) * 0.25
                                    + 2.0
                                )
                                if c < 400.0 and c < best_ext_cost:
                                    best_ext_cost = c
                                    best_ext = (nx, ny, cand_rot, trect)
                                    best_segs = [(lx, ly, mx, my), (mx, my, nx, ny)]
                        if best_ext is not None:
                            break
                    if best_ext is not None:
                        break
                if best_ext is not None:
                    break

        if best_ext is not None and best_segs is not None:
            nx, ny, cand_rot, trect = best_ext
            for sx1, sy1, sx2, sy2 in best_segs:
                data.setdefault("wires", []).append(
                    {
                        "uuid": str(uuid.uuid4()),
                        "points": [{"x": sx1, "y": sy1}, {"x": sx2, "y": sy2}],
                    }
                )
                wire_segs.append((sx1, sy1, sx2, sy2))
                wire_boxes.append(
                    Rect(
                        min(sx1, sx2) - 0.35,
                        min(sy1, sy2) - 0.35,
                        max(sx1, sx2) + 0.35,
                        max(sy1, sy2) + 0.35,
                    )
                )
            lb["position"] = {"x": nx, "y": ny}
            _set_label_rot(lb, is_h, cand_rot)
            rects[idx] = trect


def _power_symbol_polarity(lib_id: str) -> Optional[str]:
    """Return 'down' for GND/VSS power symbols, 'up' for positive rails, else None."""
    name = (lib_id.split(":", 1)[-1] if ":" in lib_id else lib_id).upper()
    if any(tok in name for tok in ("GND", "VSS", "EARTH", "COM")):
        return "down"
    if name.startswith("-") or any(tok in name for tok in ("VEE", "VNN", "VNEG")):
        return None
    if name.startswith("+") or any(
        tok in name
        for tok in ("VCC", "VDD", "VBUS", "VBAT", "VIN", "VOUT", "VPP", "PWR", "3V3", "5V", "1V8", "12V", "24V")
    ):
        return "up"
    return None


def _power_canonical_boxes(px: float, py: float, polarity: str) -> Tuple[Rect, Rect]:
    """Exact 2-part (stem, head) bounding boxes for a canonical 0-deg power symbol."""
    if polarity == "down":
        return (
            Rect(px - 0.15, py + 0.15, px + 0.15, py + 1.27),
            Rect(px - 1.27, py + 1.27, px + 1.27, py + 2.54),
        )
    return (
        Rect(px - 0.15, py - 1.27, px + 0.15, py - 0.15),
        Rect(px - 1.05, py - 2.54, px + 1.05, py - 1.27),
    )


def _power_body_rect(cx: float, cy: float, rot: float, lib_id: str) -> Rect:
    """Directional bounding box for a power symbol at ``(cx, cy, rot)``."""
    r = int(round(rot)) % 360
    pol = _power_symbol_polarity(lib_id)
    is_gnd = pol == "down"
    if r == 0:
        return (
            Rect(cx - 1.35, cy - 0.20, cx + 1.35, cy + 2.60)
            if is_gnd
            else Rect(cx - 1.20, cy - 2.60, cx + 1.20, cy + 0.20)
        )
    if r == 180:
        return (
            Rect(cx - 1.35, cy - 2.60, cx + 1.35, cy + 0.20)
            if is_gnd
            else Rect(cx - 1.20, cy - 0.20, cx + 1.20, cy + 2.60)
        )
    if r == 90:
        # GND@90 points right (+x); VCC@90 points left (-x)
        return (
            Rect(cx - 0.20, cy - 1.35, cx + 2.60, cy + 1.35)
            if is_gnd
            else Rect(cx - 2.60, cy - 1.20, cx + 0.20, cy + 1.20)
        )
    if r == 270:
        # GND@270 points left (-x); VCC@270 points right (+x)
        return (
            Rect(cx - 2.60, cy - 1.35, cx + 0.20, cy + 1.35)
            if is_gnd
            else Rect(cx - 0.20, cy - 1.20, cx + 2.60, cy + 1.20)
        )
    return Rect(cx - 1.6, cy - 1.6, cx + 1.6, cy + 1.6)


def _polish_power_orientations(
    power_comps: Sequence[Tuple[int, object]],
    frame: Rect,
    pin_points: Sequence[Tuple[float, float]],
    gfx_boxes: Sequence[Rect],
    wire_segs: List[Tuple[float, float, float, float]],
    label_rects: Sequence[Rect],
    data: Optional[dict] = None,
    wire_boxes: Optional[List[Rect]] = None,
    allow_wire_extensions: bool = True,
) -> None:
    """Rotate sideways (90/270 deg) or inverted (180 deg) polar power symbols to 0 deg.

    Sideways power symbols are rotated in-place at the attachment point with
    zero extra wires when clear. Inverted (180 deg) power symbols (e.g. a GND
    attached to an upward-pointing top pin) are rescued with a short horizontal
    wire stub (2.54/5.08 mm) and rotated to canonical 0 deg when clear and
    ``allow_wire_extensions`` is enabled.
    """
    if not power_comps:
        return

    # Track current body rects of all power symbols so rotations never collide with each other
    cur_rects: List[Rect] = [
        _power_body_rect(
            float(comp.position.x),
            float(comp.position.y),
            float(getattr(comp, "rotation", 0.0) or 0.0),
            comp.lib_id,
        )
        for _, comp in power_comps
    ]

    def _canonical_clear(
        idx_i: int,
        cx: float,
        cy: float,
        pol: str,
        lib_id: str,
        orig_px: float,
        orig_py: float,
    ) -> Optional[Rect]:
        stem, head = _power_canonical_boxes(cx, cy, pol)
        cand_full = _power_body_rect(cx, cy, 0.0, lib_id)
        if (
            cand_full.x1 < frame.x1
            or cand_full.y1 < frame.y1
            or cand_full.x2 > frame.x2
            or cand_full.y2 > frame.y2
        ):
            return None
        for qx, qy in pin_points:
            if _pt_near(qx, qy, orig_px, orig_py) or _pt_near(qx, qy, cx, cy):
                continue
            if (
                (stem.x1 - 0.45 <= qx <= stem.x2 + 0.45 and stem.y1 - 0.45 <= qy <= stem.y2 + 0.45)
                or (head.x1 - 0.45 <= qx <= head.x2 + 0.45 and head.y1 - 0.45 <= qy <= head.y2 + 0.45)
            ):
                return None
        for g in gfx_boxes:
            if stem.intersects(g, clearance=0.15) or head.intersects(g, clearance=0.15):
                return None
        for x1, y1, x2, y2 in wire_segs:
            if _pt_near(x1, y1, cx, cy) or _pt_near(x2, y2, cx, cy):
                continue
            wb = Rect(
                min(x1, x2) - 0.25,
                min(y1, y2) - 0.25,
                max(x1, x2) + 0.25,
                max(y1, y2) + 0.25,
            )
            if stem.intersects(wb, clearance=0.0) or head.intersects(wb, clearance=0.0):
                return None
        for lr in label_rects:
            if stem.intersects(lr, clearance=0.15) or head.intersects(lr, clearance=0.15):
                return None
        for j, other_r in enumerate(cur_rects):
            if j == idx_i:
                continue
            if stem.intersects(other_r, clearance=0.15) or head.intersects(other_r, clearance=0.15):
                return None
        return cand_full

    # Iterate bottom-to-top for downward (GND) symbols and top-to-bottom for
    # upward (VCC/+3V3) symbols so adjacent stacked power pins rotate out of
    # each other's way in a clean cascade.
    order = sorted(
        range(len(power_comps)),
        key=lambda idx: (
            0 if _power_symbol_polarity(power_comps[idx][1].lib_id) == "down" else 1,
            -float(power_comps[idx][1].position.y)
            if _power_symbol_polarity(power_comps[idx][1].lib_id) == "down"
            else float(power_comps[idx][1].position.y),
            float(power_comps[idx][1].position.x),
        ),
    )

    for i in order:
        _, comp = power_comps[i]
        rot = int(round(float(getattr(comp, "rotation", 0.0) or 0.0))) % 360
        if rot not in (90, 270, 180):
            continue
        pol = _power_symbol_polarity(comp.lib_id)
        if pol is None:
            continue

        px = float(comp.position.x)
        py = float(comp.position.y)

        if rot in (90, 270):
            cand_full = _canonical_clear(i, px, py, pol, comp.lib_id, px, py)
            if cand_full is not None:
                comp.rotation = 0.0
                cur_rects[i] = cand_full
            continue

        # rot == 180 (inverted): try in-place first, then a short horizontal stub
        cand_full = _canonical_clear(i, px, py, pol, comp.lib_id, px, py)
        if cand_full is not None:
            comp.rotation = 0.0
            cur_rects[i] = cand_full
            continue

        if not (allow_wire_extensions and data is not None and len(wire_segs) > 0):
            continue
        # Only extend if the inverted power symbol has no wires already attached
        if any(_pt_near(x1, y1, px, py) or _pt_near(x2, y2, px, py) for x1, y1, x2, y2 in wire_segs):
            continue
        for dx in (2.54, -2.54, 5.08, -5.08):
            nx = round(px + dx, 4)
            ny = round(py, 4)
            cand_full = _canonical_clear(i, nx, ny, pol, comp.lib_id, px, py)
            if cand_full is None:
                continue
            seg_box = Rect(min(px, nx) - 0.25, ny - 0.25, max(px, nx) + 0.25, ny + 0.25)
            # Ensure stub clears all symbol graphics, labels, non-self pins, and other wires
            if any(seg_box.intersects(g, clearance=0.15) for g in gfx_boxes):
                continue
            if any(seg_box.intersects(lr, clearance=0.15) for lr in label_rects):
                continue
            if any(
                not _pt_near(qx, qy, px, py)
                and _point_to_segment_dist(qx, qy, px, py, nx, ny) < 0.6
                for qx, qy in pin_points
            ):
                continue
            if any(
                _point_to_segment_dist(nx, ny, x1, y1, x2, y2) < 0.6
                or _point_to_segment_dist(x1, y1, px, py, nx, ny) < 0.6
                or _point_to_segment_dist(x2, y2, px, py, nx, ny) < 0.6
                or (
                    abs(x1 - x2) < 1e-4
                    and min(px, nx) - 0.6 <= x1 <= max(px, nx) + 0.6
                    and min(y1, y2) - 0.6 <= ny <= max(y1, y2) + 0.6
                )
                for x1, y1, x2, y2 in wire_segs
            ):
                continue
            if any(j != i and seg_box.intersects(other_r, clearance=0.15) for j, other_r in enumerate(cur_rects)):
                continue
            data.setdefault("wires", []).append(
                {
                    "uuid": str(uuid.uuid4()),
                    "points": [{"x": px, "y": py}, {"x": nx, "y": ny}],
                }
            )
            wire_segs.append((px, py, nx, ny))
            if wire_boxes is not None:
                wire_boxes.append(
                    Rect(min(px, nx) - 0.35, ny - 0.35, max(px, nx) + 0.35, ny + 0.35)
                )
            comp.position = Point(nx, ny)
            comp.rotation = 0.0
            cur_rects[i] = cand_full
            break


_PASSIVE_SHUNT_REFS = ("R", "C")
_NON_POWER_SUFFIXES = (
    "_fb",
    "_sw",
    "_boot",
    "_en",
    "_pg",
    "_ok",
    "_rst",
    "_scl",
    "_sda",
    "_clk",
    "_filt",
    "_osco",
    "_osci",
    "_ref",
)


def _net_name_power_polarity(name: str) -> Optional[str]:
    """Classify a net label name as 'down' (GND/VSS), 'up' (positive supply), or None."""
    raw = (name or "").strip()
    if not raw:
        return None
    low = raw.lower()
    if (
        low in ("gnd", "vss", "agnd", "dgnd", "pgnd", "earth", "com", "0v")
        or low.startswith(("gnd_", "vss_", "agnd_", "dgnd_", "pgnd_"))
        or low.endswith(("_gnd", "_vss", "_agnd", "_dgnd", "_pgnd"))
    ):
        return "down"
    if any(low.endswith(suf) for suf in _NON_POWER_SUFFIXES):
        return None
    if raw.startswith("+"):
        return "up"
    if low.startswith(
        ("vdd", "vcc", "v_", "vin", "vout", "vbat", "vbus", "vref", "vcore", "avdd", "dvdd", "pvdd", "vsys", "pwr")
    ):
        return "up"
    if any(
        tok in low
        for tok in ("_vdd", "_vcc", "_3v3", "_1v8", "_1v2", "_1v15", "_2v5", "_5v", "_12v", "_24v", "_vin", "_vcore")
    ):
        return "up"
    return None


def _is_rc_passive_ref(ref: str) -> bool:
    ru = (ref or "").upper()
    return len(ru) >= 2 and ru[0] in _PASSIVE_SHUNT_REFS and ru[1].isdigit()


def _vertical_rot_for_anchor(
    unit_data: dict, anchor_pin: dict, free_pin: dict, vdir: int
) -> Optional[float]:
    """Return 0.0 or 180.0 so free_pin lies vertically along ``vdir`` (+1 down, -1 up) from anchor_pin."""
    for rot in (0.0, 180.0):
        ax, ay = pin_position(0.0, 0.0, rot, anchor_pin)
        fx, fy = pin_position(0.0, 0.0, rot, free_pin)
        if abs(fx - ax) < 1e-3 and (fy - ay) * vdir > 0.5:
            return rot
    return None


def _polish_passive_orientations(
    schematic,
    data: dict,
    frame: Rect,
    allow_wire_extensions: bool = True,
) -> None:
    """Orient 2-pin R/C shunts vertically and unwired series R/C horizontally when clear.

    - Wired leaf shunts (one horizontal incoming wire + one power/GND leaf pin)
      are rotated vertically (GND down, positive rail up) using a bottom-to-top
      (down) or top-to-bottom (up) cascade, extending their incoming horizontal
      stub outward into open space when needed to form clean human-style staircases.
    - Unwired leaf shunts (0 wires, one power/GND pin + one label) are rotated
      vertically in-place (or shifted slightly into open space) with zero wires added.
    - Unwired series R/C (0 wires, two non-power labels, currently vertical) are
      rotated horizontally in-place when clear.

    Every candidate checks full clearance against symbol bodies, power symbols,
    wires, labels, sheets, sheet borders, and space for its own Ref/Val text,
    preserving 100% electrical equivalence and zero regressions.
    """
    from ..schematic.label_utils import calculate_hierarchical_label_justify

    comps = list(schematic.components)
    if not comps:
        return

    all_labels: List[Tuple[dict, bool]] = [
        (lb, False) for lb in data.get("labels", [])
    ] + [
        (hlb, True) for hlb in data.get("hierarchical_labels", [])
    ]
    raw_wires: List[dict] = data.setdefault("wires", [])

    # Build mutable geometry tables
    wire_segs: List[Tuple[float, float, float, float]] = []
    for w in raw_wires:
        pts = w.get("points", [])
        for a, b in zip(pts[:-1], pts[1:]):
            wire_segs.append((float(a["x"]), float(a["y"]), float(b["x"]), float(b["y"])))

    sheet_rects: List[Rect] = []
    sheet_pin_pts: List[Tuple[float, float]] = []
    for sh in data.get("sheets", []):
        pos = sh.get("position", {})
        sz = sh.get("size", {})
        sx, sy = float(pos.get("x", 0.0)), float(pos.get("y", 0.0))
        sw, sh_h = float(sz.get("width", 25.4)), float(sz.get("height", 20.32))
        sheet_rects.append(Rect(sx, sy, sx + sw, sy + sh_h))
        for spin in sh.get("pins", []):
            ppos = spin.get("position")
            if isinstance(ppos, dict) and "x" in ppos and "y" in ppos:
                sheet_pin_pts.append((float(ppos["x"]), float(ppos["y"])))

    unit_cache: Dict[int, Optional[dict]] = {}
    comp_full_rects: Dict[int, Rect] = {}
    comp_gfx_rects: Dict[int, Rect] = {}
    comp_pins_pos: Dict[int, List[Tuple[dict, float, float]]] = {}
    power_indices: List[int] = []
    power_rects: Dict[int, Rect] = {}

    for idx, comp in enumerate(comps):
        cx, cy = float(comp.position.x), float(comp.position.y)
        rot = float(getattr(comp, "rotation", 0.0) or 0.0)
        if _is_power_component(comp):
            power_indices.append(idx)
            power_rects[idx] = _power_body_rect(cx, cy, rot, comp.lib_id)
            continue
        lib_data = SymbolLibCache.get_symbol_data(comp.lib_id)
        if not lib_data:
            fb = Rect(cx - 2.54, cy - 2.54, cx + 2.54, cy + 2.54)
            unit_cache[idx] = None
            comp_full_rects[idx] = fb
            comp_gfx_rects[idx] = fb
            comp_pins_pos[idx] = []
            continue
        ud = _unit_lib_data(lib_data, _get_comp_unit(comp))
        unit_cache[idx] = ud
        gfx_r, full_r = _symbol_graphics_and_pins_bbox(ud, cx, cy, rot)
        comp_gfx_rects[idx] = gfx_r
        comp_full_rects[idx] = full_r
        comp_pins_pos[idx] = [
            (pin, *pin_position(cx, cy, rot, pin)) for pin in (ud.get("pins") or [])
        ]

    label_rects: List[Rect] = [_label_rect(lb, is_h) for lb, is_h in all_labels]

    def _set_lb_rot(lb: dict, is_h: bool, rot: float) -> None:
        lb["rotation"] = float(rot)
        j = calculate_hierarchical_label_justify(rot)
        if is_h:
            lb["justify"] = j
        else:
            lb["justify_h"] = j
            lb["justify_v"] = "bottom"

    def _rect_clear(
        r: Rect,
        skip_comps: Sequence[int],
        skip_pwrs: Sequence[int],
        skip_labels: Sequence[int],
        skip_wires: Sequence[int] = (),
        allowed_wire_pt: Optional[Tuple[float, float]] = None,
        margin: float = 0.25,
    ) -> bool:
        if r.x1 < frame.x1 + 1.0 or r.y1 < frame.y1 + 1.0 or r.x2 > frame.x2 - 1.0 or r.y2 > frame.y2 - 1.0:
            return False
        for sr in sheet_rects:
            if r.intersects(sr, clearance=margin):
                return False
        for cid, cr in comp_full_rects.items():
            if cid in skip_comps:
                continue
            if r.intersects(cr, clearance=margin):
                return False
        for pid, pr in power_rects.items():
            if pid in skip_pwrs:
                continue
            if r.intersects(pr, clearance=margin):
                return False
        for li, lr in enumerate(label_rects):
            if li in skip_labels:
                continue
            if r.intersects(lr, clearance=margin):
                return False
        for wi, (x1, y1, x2, y2) in enumerate(wire_segs):
            if wi in skip_wires:
                continue
            if allowed_wire_pt is not None and (
                _pt_near(x1, y1, allowed_wire_pt[0], allowed_wire_pt[1])
                or _pt_near(x2, y2, allowed_wire_pt[0], allowed_wire_pt[1])
            ):
                # Shrink away from the allowed connection point by 0.6 mm
                ax, ay = allowed_wire_pt
                ox, oy = (x2, y2) if _pt_near(x1, y1, ax, ay) else (x1, y1)
                slen = math.hypot(ox - ax, oy - ay)
                if slen <= 0.7:
                    continue
                ratio = 0.6 / slen
                sx1, sy1 = ax + (ox - ax) * ratio, ay + (oy - ay) * ratio
                sx2, sy2 = ox, oy
            else:
                sx1, sy1, sx2, sy2 = x1, y1, x2, y2
            wb = Rect(
                min(sx1, sx2) - 0.25,
                min(sy1, sy2) - 0.25,
                max(sx1, sx2) + 0.25,
                max(sy1, sy2) + 0.25,
            )
            if r.intersects(wb, clearance=0.0):
                return False
        return True

    def _ext_wire_clear(
        ax: float,
        ay: float,
        nx: float,
        ny: float,
        own_wire_idx: int,
        skip_comps: Sequence[int],
        skip_pwrs: Sequence[int],
        skip_labels: Sequence[int],
    ) -> bool:
        """Check that a horizontal wire extension (ax, ay) -> (nx, ny) is strictly clear."""
        if (
            min(ax, nx) < frame.x1 + 2.0
            or max(ax, nx) > frame.x2 - 2.0
            or ay < frame.y1 + 2.0
            or ay > frame.y2 - 2.0
        ):
            return False
        seg_box = Rect(min(ax, nx) - 0.35, ay - 0.35, max(ax, nx) + 0.35, ay + 0.35)
        for sr in sheet_rects:
            if seg_box.intersects(sr, clearance=0.5):
                return False
        for cid, cr in comp_full_rects.items():
            if cid in skip_comps:
                continue
            if seg_box.intersects(cr, clearance=0.5):
                return False
        # Keep >= 1.5 mm from every power symbol origin & body (preserves link_past_power invariant)
        for pid in power_indices:
            if pid in skip_pwrs:
                continue
            pcomp = comps[pid]
            if _point_to_segment_dist(float(pcomp.position.x), float(pcomp.position.y), ax, ay, nx, ny) < 1.8:
                return False
            if seg_box.intersects(power_rects[pid], clearance=0.5):
                return False
        for li, lr in enumerate(label_rects):
            if li in skip_labels:
                continue
            if seg_box.intersects(lr, clearance=0.35):
                return False
        for wi, (x1, y1, x2, y2) in enumerate(wire_segs):
            if wi == own_wire_idx:
                # Must not backtrack over own incoming wire
                ox, oy = (x2, y2) if _pt_near(x1, y1, ax, ay) else (x1, y1)
                if (nx - ax) * (ox - ax) > 1e-4:
                    return False
                continue
            # Strictly no intersection, no crossing, no touching another wire
            if _point_to_segment_dist(nx, ny, x1, y1, x2, y2) < 0.7:
                return False
            if _point_to_segment_dist(x1, y1, ax, ay, nx, ny) < 0.7:
                return False
            if _point_to_segment_dist(x2, y2, ax, ay, nx, ny) < 0.7:
                return False
            if abs(y1 - y2) < 1e-4:
                if abs(ay - y1) < 0.7 and min(ax, nx) <= max(x1, x2) + 0.7 and max(ax, nx) >= min(x1, x2) - 0.7:
                    return False
            elif abs(x1 - x2) < 1e-4:
                if min(ax, nx) - 0.7 <= x1 <= max(ax, nx) + 0.7 and min(y1, y2) - 0.7 <= ay <= max(y1, y2) + 0.7:
                    return False
        return True

    def _has_text_room(
        gfx_r: Rect,
        ref_txt: str,
        val_txt: str,
        horiz_comp: bool,
        skip_comps: Sequence[int],
        skip_pwrs: Sequence[int],
        skip_labels: Sequence[int],
        extra_rects: Sequence[Rect],
        extra_wire: Optional[Tuple[float, float, float, float]] = None,
    ) -> bool:
        """Verify at least one clean Ref/Val slot exists so rotation cannot introduce a text HD."""
        max_w = max(
            _estimate_text_size(ref_txt)[0] if ref_txt else 0.0,
            _estimate_text_size(val_txt)[0] if val_txt else 0.0,
        )
        block_h = 3.6 if (ref_txt and val_txt) else 1.7
        cx_g = (gfx_r.x1 + gfx_r.x2) / 2.0
        cy_g = (gfx_r.y1 + gfx_r.y2) / 2.0
        if not horiz_comp:
            # Standard right or left stacked slots beside vertical passive
            cands = [
                Rect(gfx_r.x2 + 0.5, cy_g - block_h / 2.0, gfx_r.x2 + 0.5 + max_w, cy_g + block_h / 2.0),
                Rect(gfx_r.x1 - 0.5 - max_w, cy_g - block_h / 2.0, gfx_r.x1 - 0.5, cy_g + block_h / 2.0),
            ]
        else:
            cands = [
                Rect(cx_g - max_w / 2.0, gfx_r.y1 - 2.3, cx_g + max_w / 2.0, gfx_r.y1 - 0.5),
                Rect(cx_g - max_w / 2.0, gfx_r.y2 + 0.5, cx_g + max_w / 2.0, gfx_r.y2 + 2.3),
            ]
        for tr in cands:
            if any(tr.intersects(er, clearance=0.2) for er in extra_rects):
                continue
            if extra_wire is not None:
                ex1, ey1, ex2, ey2 = extra_wire
                ewb = Rect(min(ex1, ex2) - 0.25, min(ey1, ey2) - 0.25, max(ex1, ex2) + 0.25, max(ey1, ey2) + 0.25)
                if tr.intersects(ewb, clearance=0.0):
                    continue
            if _rect_clear(tr, skip_comps, skip_pwrs, skip_labels, margin=0.2):
                return True
        return False

    def _pin_attachments(px: float, py: float):
        w_idxs = [
            wi
            for wi, (x1, y1, x2, y2) in enumerate(wire_segs)
            if _pt_near(px, py, x1, y1) or _pt_near(px, py, x2, y2)
        ]
        p_idxs = [
            pi
            for pi in power_indices
            if _pt_near(px, py, float(comps[pi].position.x), float(comps[pi].position.y))
        ]
        l_idxs = [
            li
            for li, (lb, _) in enumerate(all_labels)
            if _pt_near(px, py, float(lb["position"]["x"]), float(lb["position"]["y"]))
        ]
        return w_idxs, p_idxs, l_idxs

    # Collect candidates
    # wired_shunts: (vdir, ay, ax, side_dir, comp_idx, anchor_pin, free_pin, wire_idx, free_pwr_idx, free_lbl_idx)
    wired_shunts = []
    # unwired_shunts: (vdir, cy, cx, comp_idx, anchor_pin, free_pin, anchor_lbl_idx, free_pwr_idx, free_lbl_idx)
    unwired_shunts = []
    # unwired_series: (cy, cx, comp_idx, p0, p1, l0_idx, l1_idx)
    unwired_series = []

    for idx, comp in enumerate(comps):
        if _is_power_component(comp):
            continue
        if not _is_rc_passive_ref(str(comp.reference or "")):
            continue
        ud = unit_cache.get(idx)
        pins_pos = comp_pins_pos.get(idx, [])
        if ud is None or len(pins_pos) != 2:
            continue
        rot = int(round(float(getattr(comp, "rotation", 0.0) or 0.0))) % 360
        (p0, x0, y0), (p1, x1, y1) = pins_pos
        # Never touch passives directly attached to hierarchical sheet pins
        if any(_pt_near(x0, y0, sx, sy, tol=2.6) or _pt_near(x1, y1, sx, sy, tol=2.6) for sx, sy in sheet_pin_pts):
            continue
        w0, pw0, lb0 = _pin_attachments(x0, y0)
        w1, pw1, lb1 = _pin_attachments(x1, y1)

        if rot in (90, 270):
            # Check for wired leaf shunt (Case 1A) or unwired leaf shunt (Case 1B)
            if allow_wire_extensions and len(wire_segs) > 0:
                for (ap, ax, ay, aw, apw, alb), (fp, fx, fy, fw, fpw, flb) in (
                    ((p0, x0, y0, w0, pw0, lb0), (p1, x1, y1, w1, pw1, lb1)),
                    ((p1, x1, y1, w1, pw1, lb1), (p0, x0, y0, w0, pw0, lb0)),
                ):
                    if len(aw) == 1 and not apw and not alb and len(fw) == 0:
                        wi = aw[0]
                        wx1, wy1, wx2, wy2 = wire_segs[wi]
                        if abs(wy1 - wy2) > 1e-4:
                            continue  # Must be horizontal incoming wire
                        ox = wx2 if _pt_near(wx1, wy1, ax, ay) else wx1
                        side_dir = 1 if ax > ox else -1
                        if len(fpw) == 1 and not flb:
                            pol = _power_symbol_polarity(comps[fpw[0]].lib_id)
                            if pol in ("down", "up"):
                                vdir = 1 if pol == "down" else -1
                                wired_shunts.append((vdir, ay, ax, side_dir, idx, ap, fp, wi, fpw[0], None))
                                break
                        elif not fpw and len(flb) == 1:
                            pol = _net_name_power_polarity(str(all_labels[flb[0]][0].get("text", "")))
                            if pol in ("down", "up"):
                                vdir = 1 if pol == "down" else -1
                                wired_shunts.append((vdir, ay, ax, side_dir, idx, ap, fp, wi, None, flb[0]))
                                break
            if len(w0) == 0 and len(w1) == 0:
                # Case 1B: Unwired horizontal shunt (e.g. C47..C64, C95)
                for (ap, ax, ay, apw, alb), (fp, fx, fy, fpw, flb) in (
                    ((p0, x0, y0, pw0, lb0), (p1, x1, y1, pw1, lb1)),
                    ((p1, x1, y1, pw1, lb1), (p0, x0, y0, pw0, lb0)),
                ):
                    if len(alb) == 1 and not apw:
                        if len(fpw) == 1 and not flb:
                            pol = _power_symbol_polarity(comps[fpw[0]].lib_id)
                            if pol in ("down", "up"):
                                vdir = 1 if pol == "down" else -1
                                unwired_shunts.append(
                                    (vdir, float(comp.position.y), float(comp.position.x), idx, ap, fp, alb[0], fpw[0], None)
                                )
                                break
                        elif not fpw and len(flb) == 1:
                            pol_f = _net_name_power_polarity(str(all_labels[flb[0]][0].get("text", "")))
                            pol_a = _net_name_power_polarity(str(all_labels[alb[0]][0].get("text", "")))
                            if pol_f in ("down", "up") and pol_a is None:
                                vdir = 1 if pol_f == "down" else -1
                                unwired_shunts.append(
                                    (vdir, float(comp.position.y), float(comp.position.x), idx, ap, fp, alb[0], None, flb[0])
                                )
                                break
        elif rot in (0, 180):
            # Case 2: Unwired vertical series R/C with 2 non-power labels
            if len(w0) == 0 and len(w1) == 0 and not pw0 and not pw1 and len(lb0) == 1 and len(lb1) == 1:
                pol0 = _net_name_power_polarity(str(all_labels[lb0[0]][0].get("text", "")))
                pol1 = _net_name_power_polarity(str(all_labels[lb1[0]][0].get("text", "")))
                if pol0 is None and pol1 is None:
                    unwired_series.append(
                        (float(comp.position.y), float(comp.position.x), idx, p0, p1, lb0[0], lb1[0])
                    )

    # Execute Case 1A: Wired leaf shunts in staircase cascade order
    # Downward shunts bottom-to-top (desc y), upward shunts top-to-bottom (asc y).
    wired_shunts.sort(key=lambda item: (0 if item[0] == 1 else 1, -item[1] if item[0] == 1 else item[1], item[2]))

    for vdir, ay, ax, side_dir, idx, anchor_pin, free_pin, own_wi, free_pwr_idx, free_lbl_idx in wired_shunts:
        comp = comps[idx]
        ud = unit_cache[idx]
        if ud is None:
            continue
        new_rot = _vertical_rot_for_anchor(ud, anchor_pin, free_pin, vdir)
        if new_rot is None:
            continue
        apx0, apy0 = pin_position(0.0, 0.0, new_rot, anchor_pin)
        fpx0, fpy0 = pin_position(0.0, 0.0, new_rot, free_pin)

        skip_comps = (idx,)
        skip_pwrs = (free_pwr_idx,) if free_pwr_idx is not None else ()
        skip_labels = (free_lbl_idx,) if free_lbl_idx is not None else ()

        # Try 0 extension first, then outward steps up to 53.34 mm (21 grid units)
        for step in range(0, 22):
            ext = round(step * 2.54, 4)
            new_ax = round(ax + side_dir * ext, 4)
            new_ay = round(ay, 4)
            if ext > 0.0:
                if not _ext_wire_clear(ax, ay, new_ax, new_ay, own_wi, skip_comps, skip_pwrs, skip_labels):
                    # If even the wire path is blocked by an obstacle along the horizontal ray, further steps also cross it
                    break

            new_cx = round(new_ax - apx0, 4)
            new_cy = round(new_ay - apy0, 4)
            new_fx = round(new_cx + fpx0, 4)
            new_fy = round(new_cy + fpy0, 4)

            new_gfx, new_full = _symbol_graphics_and_pins_bbox(ud, new_cx, new_cy, new_rot)
            # Check component body clearance (against all existing obstacles + new extension wire)
            if not _rect_clear(
                new_full,
                skip_comps,
                skip_pwrs,
                skip_labels,
                allowed_wire_pt=(new_ax, new_ay) if ext == 0.0 else None,
                margin=0.35,
            ):
                continue

            extra_rects: List[Rect] = [new_full]
            chosen_lbl_rot: Optional[float] = None
            chosen_lbl_rect: Optional[Rect] = None
            new_pwr_rect: Optional[Rect] = None

            if free_pwr_idx is not None:
                pcomp = comps[free_pwr_idx]
                new_pwr_rect = _power_body_rect(new_fx, new_fy, 0.0, pcomp.lib_id)
                # Also reserve a small clearance band for the power Value text below GND / above VDD
                val_w, val_h = _estimate_text_size(str(pcomp.value or ""))
                val_y = new_fy + 3.81 if vdir > 0 else new_fy - 3.81
                pwr_val_rect = Rect(new_fx - val_w / 2.0, val_y - val_h / 2.0, new_fx + val_w / 2.0, val_y + val_h / 2.0)
                if not _rect_clear(new_pwr_rect, skip_comps, skip_pwrs, skip_labels, margin=0.30):
                    continue
                if not _rect_clear(pwr_val_rect, skip_comps, skip_pwrs, skip_labels, margin=0.20):
                    continue
                # Ensure new extension wire doesn't touch new power body
                if ext > 0.0:
                    if _point_to_segment_dist(new_fx, new_fy, ax, ay, new_ax, new_ay) < 1.8:
                        continue
                extra_rects.extend([new_pwr_rect, pwr_val_rect])
            elif free_lbl_idx is not None:
                lb, is_h = all_labels[free_lbl_idx]
                # Prefer outward horizontal orientation for the free-pin power label
                rot_order = (0.0, 180.0, 90.0, 270.0) if side_dir > 0 else (180.0, 0.0, 90.0, 270.0)
                for lrot in rot_order:
                    trial = dict(lb)
                    trial["position"] = {"x": new_fx, "y": new_fy}
                    _set_lb_rot(trial, is_h, lrot)
                    lrect = _label_rect(trial, is_h)
                    if lrect.intersects(new_gfx, clearance=0.2):
                        continue
                    if ext > 0.0:
                        ewb = Rect(min(ax, new_ax) - 0.25, ay - 0.25, max(ax, new_ax) + 0.25, ay + 0.25)
                        if lrect.intersects(ewb, clearance=0.15):
                            continue
                    if _rect_clear(lrect, skip_comps, skip_pwrs, skip_labels, margin=0.25):
                        chosen_lbl_rot = lrot
                        chosen_lbl_rect = lrect
                        break
                if chosen_lbl_rot is None or chosen_lbl_rect is None:
                    continue
                extra_rects.append(chosen_lbl_rect)

            ext_wire = (ax, ay, new_ax, new_ay) if ext > 0.0 else None
            if not _has_text_room(
                new_gfx,
                str(comp.reference or ""),
                str(comp.value or ""),
                horiz_comp=False,
                skip_comps=skip_comps,
                skip_pwrs=skip_pwrs,
                skip_labels=skip_labels,
                extra_rects=extra_rects,
                extra_wire=ext_wire,
            ):
                continue

            # Commit!
            comp.position = Point(new_cx, new_cy)
            comp.rotation = new_rot
            comp_gfx_rects[idx] = new_gfx
            comp_full_rects[idx] = new_full
            if ext > 0.0:
                raw_wires.append(
                    {
                        "uuid": str(uuid.uuid4()),
                        "points": [{"x": ax, "y": ay}, {"x": new_ax, "y": new_ay}],
                    }
                )
                wire_segs.append((ax, ay, new_ax, new_ay))
            if free_pwr_idx is not None and new_pwr_rect is not None:
                pcomp = comps[free_pwr_idx]
                pcomp.position = Point(new_fx, new_fy)
                pcomp.rotation = 0.0
                power_rects[free_pwr_idx] = new_pwr_rect
            elif free_lbl_idx is not None and chosen_lbl_rot is not None and chosen_lbl_rect is not None:
                lb, is_h = all_labels[free_lbl_idx]
                lb["position"] = {"x": new_fx, "y": new_fy}
                _set_lb_rot(lb, is_h, chosen_lbl_rot)
                label_rects[free_lbl_idx] = chosen_lbl_rect
            break

    # Execute Case 1B: Unwired horizontal shunts (zero wires added)
    unwired_shunts.sort(key=lambda item: (0 if item[0] == 1 else 1, -item[1] if item[0] == 1 else item[1], item[2]))
    for vdir, cy, cx, idx, anchor_pin, free_pin, anchor_lbl_idx, free_pwr_idx, free_lbl_idx in unwired_shunts:
        comp = comps[idx]
        ud = unit_cache[idx]
        if ud is None:
            continue
        new_rot = _vertical_rot_for_anchor(ud, anchor_pin, free_pin, vdir)
        if new_rot is None:
            continue
        apx0, apy0 = pin_position(0.0, 0.0, new_rot, anchor_pin)
        fpx0, fpy0 = pin_position(0.0, 0.0, new_rot, free_pin)

        skip_comps = (idx,)
        skip_pwrs = (free_pwr_idx,) if free_pwr_idx is not None else ()
        skip_labels = tuple(i for i in (anchor_lbl_idx, free_lbl_idx) if i is not None)

        # Try in-place first, then small horizontal shifts so stacked unwired decoupling caps clear each other
        for dx in (0.0, -2.54, 2.54, -5.08, 5.08, -7.62, 7.62, -10.16, 10.16):
            new_cx = round(cx + dx, 4)
            new_cy = round(cy, 4)
            new_ax = round(new_cx + apx0, 4)
            new_ay = round(new_cy + apy0, 4)
            new_fx = round(new_cx + fpx0, 4)
            new_fy = round(new_cy + fpy0, 4)

            new_gfx, new_full = _symbol_graphics_and_pins_bbox(ud, new_cx, new_cy, new_rot)
            if not _rect_clear(new_full, skip_comps, skip_pwrs, skip_labels, margin=0.35):
                continue

            extra_rects = [new_full]
            new_pwr_rect = None
            chosen_f_rot = None
            chosen_f_rect = None
            if free_pwr_idx is not None:
                pcomp = comps[free_pwr_idx]
                new_pwr_rect = _power_body_rect(new_fx, new_fy, 0.0, pcomp.lib_id)
                if not _rect_clear(new_pwr_rect, skip_comps, skip_pwrs, skip_labels, margin=0.25):
                    continue
                extra_rects.append(new_pwr_rect)
            elif free_lbl_idx is not None:
                flb, flb_h = all_labels[free_lbl_idx]
                for lrot in (0.0, 180.0, 90.0, 270.0):
                    trial = dict(flb)
                    trial["position"] = {"x": new_fx, "y": new_fy}
                    _set_lb_rot(trial, flb_h, lrot)
                    lrect = _label_rect(trial, flb_h)
                    if not lrect.intersects(new_gfx, clearance=0.2) and _rect_clear(
                        lrect, skip_comps, skip_pwrs, skip_labels, margin=0.25
                    ):
                        chosen_f_rot = lrot
                        chosen_f_rect = lrect
                        break
                if chosen_f_rot is None or chosen_f_rect is None:
                    continue
                extra_rects.append(chosen_f_rect)

            alb, alb_h = all_labels[anchor_lbl_idx]
            chosen_a_rot = None
            chosen_a_rect = None
            for lrot in (0.0, 180.0, 90.0, 270.0):
                trial = dict(alb)
                trial["position"] = {"x": new_ax, "y": new_ay}
                _set_lb_rot(trial, alb_h, lrot)
                lrect = _label_rect(trial, alb_h)
                if lrect.intersects(new_gfx, clearance=0.2):
                    continue
                if any(lrect.intersects(er, clearance=0.2) for er in extra_rects[1:]):
                    continue
                if _rect_clear(lrect, skip_comps, skip_pwrs, skip_labels, margin=0.25):
                    chosen_a_rot = lrot
                    chosen_a_rect = lrect
                    break
            if chosen_a_rot is None or chosen_a_rect is None:
                continue
            extra_rects.append(chosen_a_rect)

            if not _has_text_room(
                new_gfx,
                str(comp.reference or ""),
                str(comp.value or ""),
                horiz_comp=False,
                skip_comps=skip_comps,
                skip_pwrs=skip_pwrs,
                skip_labels=skip_labels,
                extra_rects=extra_rects,
            ):
                continue

            comp.position = Point(new_cx, new_cy)
            comp.rotation = new_rot
            comp_gfx_rects[idx] = new_gfx
            comp_full_rects[idx] = new_full
            alb["position"] = {"x": new_ax, "y": new_ay}
            _set_lb_rot(alb, alb_h, chosen_a_rot)
            label_rects[anchor_lbl_idx] = chosen_a_rect
            if free_pwr_idx is not None and new_pwr_rect is not None:
                pcomp = comps[free_pwr_idx]
                pcomp.position = Point(new_fx, new_fy)
                pcomp.rotation = 0.0
                power_rects[free_pwr_idx] = new_pwr_rect
            elif free_lbl_idx is not None and chosen_f_rot is not None and chosen_f_rect is not None:
                flb, flb_h = all_labels[free_lbl_idx]
                flb["position"] = {"x": new_fx, "y": new_fy}
                _set_lb_rot(flb, flb_h, chosen_f_rot)
                label_rects[free_lbl_idx] = chosen_f_rect
            break

    # Execute Case 2: Unwired vertical series R/C -> horizontal in-place (zero wires added)
    for cy, cx, idx, p0, p1, l0_idx, l1_idx in unwired_series:
        comp = comps[idx]
        ud = unit_cache[idx]
        if ud is None:
            continue
        new_rot = 90.0
        x0, y0 = pin_position(cx, cy, new_rot, p0)
        x1, y1 = pin_position(cx, cy, new_rot, p1)
        if abs(x1 - x0) <= abs(y1 - y0):
            continue
        new_gfx, new_full = _symbol_graphics_and_pins_bbox(ud, cx, cy, new_rot)
        skip_comps = (idx,)
        skip_labels = (l0_idx, l1_idx)
        if not _rect_clear(new_full, skip_comps, (), skip_labels, margin=0.35):
            continue
        r0 = 180.0 if x0 < x1 else 0.0
        r1 = 0.0 if x0 < x1 else 180.0
        lb0_d, lb0_h = all_labels[l0_idx]
        t0 = dict(lb0_d)
        t0["position"] = {"x": round(x0, 4), "y": round(y0, 4)}
        _set_lb_rot(t0, lb0_h, r0)
        lr0 = _label_rect(t0, lb0_h)
        lb1_d, lb1_h = all_labels[l1_idx]
        t1 = dict(lb1_d)
        t1["position"] = {"x": round(x1, 4), "y": round(y1, 4)}
        _set_lb_rot(t1, lb1_h, r1)
        lr1 = _label_rect(t1, lb1_h)
        if lr0.intersects(lr1, clearance=0.2) or lr0.intersects(new_gfx, clearance=0.2) or lr1.intersects(new_gfx, clearance=0.2):
            continue
        if not _rect_clear(lr0, skip_comps, (), skip_labels, margin=0.25) or not _rect_clear(
            lr1, skip_comps, (), skip_labels, margin=0.25
        ):
            continue
        if not _has_text_room(
            new_gfx,
            str(comp.reference or ""),
            str(comp.value or ""),
            horiz_comp=True,
            skip_comps=skip_comps,
            skip_pwrs=(),
            skip_labels=skip_labels,
            extra_rects=[new_full, lr0, lr1],
        ):
            continue
        comp.rotation = new_rot
        comp_gfx_rects[idx] = new_gfx
        comp_full_rects[idx] = new_full
        lb0_d["position"] = {"x": round(x0, 4), "y": round(y0, 4)}
        _set_lb_rot(lb0_d, lb0_h, r0)
        label_rects[l0_idx] = lr0
        lb1_d["position"] = {"x": round(x1, 4), "y": round(y1, 4)}
        _set_lb_rot(lb1_d, lb1_h, r1)
        label_rects[l1_idx] = lr1


def polish_schematic_layout(
    schematic,
    paper_size: str,
    power_fixes: Optional[List[dict]] = None,
    allow_wire_extensions: bool = True,
) -> str:
    """Polish frame margins and collision-free property placement on ``schematic``.

    Returns the (possibly upgraded) paper size string.
    """
    pfixes = power_fixes if power_fixes is not None else []

    # Step 1: Shift all geometry inside the usable frame so nothing clips top/left
    paper_size = _ensure_inside_usable_frame(schematic, paper_size, pfixes)
    page_w, page_h = _paper_dimensions(paper_size)
    # Keep text inside KiCad's drawing frame with comfortable clearance
    frame = Rect(14.0, 14.0, page_w - 14.0, page_h - 14.0)

    data = getattr(schematic, "_data", {}) or {}

    # Step 1b: Orient leaf shunt R/C passives vertically (staircase cascade) and
    # unwired series R/C passives horizontally when collision-free.
    _polish_passive_orientations(
        schematic, data, frame, allow_wire_extensions=allow_wire_extensions
    )

    # Step 2: Build obstacle lists (symbol bodies, wires, labels, pin texts, sheets)
    body_boxes: List[Rect] = []
    gfx_boxes: List[Rect] = []
    pin_text_boxes: List[Rect] = []
    sheet_text_boxes: List[Rect] = []
    pin_points: List[Tuple[float, float]] = []
    sheet_pin_points: List[Tuple[float, float]] = []
    wire_segs: List[Tuple[float, float, float, float]] = []
    wire_boxes: List[Rect] = []

    comp_geom: Dict[int, Tuple[Rect, Rect, Optional[bool]]] = {}
    power_comps = []
    regular_comps = []

    for idx, comp in enumerate(schematic.components):
        cx = float(comp.position.x)
        cy = float(comp.position.y)
        rot = float(getattr(comp, "rotation", 0.0) or 0.0)
        if _is_power_component(comp):
            pin_points.append((cx, cy))
            power_comps.append((idx, comp))
            continue

        lib_data = SymbolLibCache.get_symbol_data(comp.lib_id)
        if lib_data:
            u = _get_comp_unit(comp)
            unit_data = _unit_lib_data(lib_data, u)
            gfx_rect, full_rect = _symbol_graphics_and_pins_bbox(unit_data, cx, cy, rot)
            body_boxes.append(full_rect)
            gfx_boxes.append(gfx_rect)
            pin_text_boxes.extend(_pin_text_boxes(unit_data, cx, cy, rot))
            for pin in unit_data.get("pins") or []:
                pin_points.append(pin_position(cx, cy, rot, pin))
            two_pin_h = _is_horizontal_two_pin(unit_data, cx, cy, rot)
            comp_geom[idx] = (gfx_rect, full_rect, two_pin_h)
        else:
            fallback = Rect(cx - 2.54, cy - 2.54, cx + 2.54, cy + 2.54)
            body_boxes.append(fallback)
            gfx_boxes.append(fallback)
            comp_geom[idx] = (fallback, fallback, None)
        regular_comps.append((idx, comp))

    # Wires
    for wire in data.get("wires", []):
        pts = wire.get("points", [])
        for a, b in zip(pts[:-1], pts[1:]):
            x1, y1 = float(a["x"]), float(a["y"])
            x2, y2 = float(b["x"]), float(b["y"])
            wire_segs.append((x1, y1, x2, y2))
            wire_boxes.append(
                Rect(min(x1, x2) - 0.35, min(y1, y2) - 0.35, max(x1, x2) + 0.35, max(y1, y2) + 0.35)
            )

    # Hierarchical sheets & their titles/pins
    for sh in data.get("sheets", []):
        pos = sh.get("position", {})
        sz = sh.get("size", {})
        sx = float(pos.get("x", 0.0))
        sy = float(pos.get("y", 0.0))
        sw = float(sz.get("width", 25.4))
        sh_h = float(sz.get("height", 20.32))
        srect = Rect(sx, sy, sx + sw, sy + sh_h)
        body_boxes.append(srect)
        gfx_boxes.append(srect)
        name_w, name_h = _estimate_text_size(str(sh.get("name", "")), 1.27)
        sheet_text_boxes.append(Rect(sx, sy - name_h - 1.0, sx + name_w, sy))
        for spin in sh.get("pins", []):
            ppos = spin.get("position")
            if isinstance(ppos, dict) and "x" in ppos and "y" in ppos:
                sheet_pin_points.append((float(ppos["x"]), float(ppos["y"])))

    # Step 2a: Rotate sideways (90/270) polar power symbols to canonical 0 deg when clear
    initial_label_rects: List[Rect] = [
        _label_rect(lb, hierarchical=False) for lb in data.get("labels", [])
    ] + [
        _label_rect(hlb, hierarchical=True) for hlb in data.get("hierarchical_labels", [])
    ]
    _polish_power_orientations(
        power_comps,
        frame,
        pin_points,
        gfx_boxes,
        wire_segs,
        initial_label_rects,
        data=data,
        wire_boxes=wire_boxes,
        allow_wire_extensions=allow_wire_extensions,
    )
    for _, comp in power_comps:
        pbox = _power_body_rect(
            float(comp.position.x),
            float(comp.position.y),
            float(getattr(comp, "rotation", 0.0) or 0.0),
            comp.lib_id,
        )
        body_boxes.append(pbox)
        gfx_boxes.append(pbox)

    # Step 2b: Rescue colliding net labels (in-place rotation or safe stub extension)
    _polish_colliding_labels(
        data,
        frame,
        body_boxes,
        gfx_boxes,
        pin_text_boxes,
        sheet_text_boxes,
        pin_points,
        sheet_pin_points,
        wire_segs,
        wire_boxes,
        allow_wire_extensions=allow_wire_extensions,
    )

    text_boxes: List[Rect] = list(pin_text_boxes) + list(sheet_text_boxes)
    for lb in data.get("labels", []):
        text_boxes.append(_label_rect(lb, hierarchical=False))
    for hlb in data.get("hierarchical_labels", []):
        text_boxes.append(_label_rect(hlb, hierarchical=True))

    # Step 3: Place power symbol Value text cleanly (upright horizontal, collision-aware)
    power_comps.sort(key=lambda pair: (round(pair[1].position.y, 2), round(pair[1].position.x, 2), pair[1].reference))
    for _, comp in power_comps:
        val = str(comp.value or "")
        if not val:
            continue
        px = float(comp.position.x)
        py = float(comp.position.y)
        rot = float(getattr(comp, "rotation", 0.0) or 0.0)
        dx0, dy0, j0 = _power_value_default_pos(comp.lib_id, px, py, rot)
        slots: List[Tuple[float, float, str, float]] = [
            (dx0, dy0, j0, 0.0),
            (px, py - 3.81, "center", 0.3),
            (px, py + 3.81, "center", 0.35),
            (px + 3.175, py, "left", 0.4),
            (px - 3.175, py, "right", 0.45),
            (px + 2.54, py - 1.27, "left", 0.50),
            (px - 2.54, py - 1.27, "right", 0.52),
            (px + 2.54, py + 1.27, "left", 0.53),
            (px - 2.54, py + 1.27, "right", 0.54),
            (px + 1.27, py - 2.54, "left", 0.55),
            (px - 1.27, py - 2.54, "right", 0.6),
            (px + 1.27, py + 2.54, "left", 0.62),
            (px - 1.27, py + 2.54, "right", 0.65),
            (px + 3.175, py - 2.54, "left", 0.7),
            (px - 3.175, py - 2.54, "right", 0.75),
            (px + 3.175, py + 2.54, "left", 0.8),
            (px - 3.175, py + 2.54, "right", 0.85),
            (px + 2.54, py - 3.81, "left", 0.9),
            (px - 2.54, py - 3.81, "right", 0.95),
            (px + 2.54, py + 3.81, "left", 0.96),
            (px - 2.54, py + 3.81, "right", 0.97),
            (px + 5.08, py, "left", 1.0),
            (px - 5.08, py, "right", 1.05),
            (px + 5.08, py - 2.54, "left", 1.08),
            (px - 5.08, py - 2.54, "right", 1.09),
            (px + 5.08, py + 2.54, "left", 1.10),
            (px - 5.08, py + 2.54, "right", 1.11),
            (px, py - 5.715, "center", 1.15),
            (px, py + 5.715, "center", 1.2),
        ]
        vx, vy, vj, vrect = _place_single_text(
            val, slots, frame, body_boxes, text_boxes, wire_boxes
        )
        text_boxes.append(vrect)
        comp.properties["__sexp_Value"] = _build_property_sexp(
            "Value", val, vx, vy, rot, justify=vj, hide=False
        )
        # Keep #PWR reference hidden: kicad_sch_api overrides hide on __sexp_Reference
        # using hidden_properties, whereas without __sexp_Reference it hides power refs by default.
        comp.properties.pop("__sexp_Reference", None)
        comp_data = getattr(comp, "_data", None)
        if comp_data is not None and hasattr(comp_data, "hidden_properties"):
            comp_data.hidden_properties.add("Reference")

    # Power values are now placed directly via __sexp_Value; clear legacy regex queue
    pfixes.clear()

    # Step 4: Place regular component Reference & Value upright and collision-free
    regular_comps.sort(
        key=lambda pair: (
            round(pair[1].position.y, 2),
            round(pair[1].position.x, 2),
            str(pair[1].reference or ""),
            _get_comp_unit(pair[1]),
        )
    )

    for idx, comp in regular_comps:
        ref_text = str(comp.reference or "")
        val_text = str(comp.value or "")
        if not ref_text and not val_text:
            continue
        rot = float(getattr(comp, "rotation", 0.0) or 0.0)
        gfx, full, two_pin_h = comp_geom[idx]

        # Build candidate pairs and pick minimum collision cost
        cands = _generate_candidate_pairs(gfx, full, two_pin_h, has_val=bool(val_text))
        best_choice = None
        best_cost = float("inf")

        for rslot, vslot, pref in cands:
            rx, ry, rj = rslot
            rrect = _property_rect(rx, ry, ref_text, rj) if ref_text else None
            cost = pref
            if rrect is not None:
                cost += _score_rect(rrect, frame, body_boxes, text_boxes, wire_boxes)

            vrect = None
            if vslot is not None and val_text:
                vx, vy, vj = vslot
                vrect = _property_rect(vx, vy, val_text, vj)
                cost += _score_rect(vrect, frame, body_boxes, text_boxes, wire_boxes)
                if rrect is not None and rrect.intersects(vrect, clearance=0.15):
                    cost += 900.0

            if cost < best_cost:
                best_cost = cost
                best_choice = (rslot, vslot, rrect, vrect)
                if cost < 0.05:
                    break

        # If every paired slot still collided, allow independent fallback placement
        if best_cost >= 400.0 and ref_text and val_text:
            ind_ref_slots: List[Tuple[float, float, str, float]] = []
            ind_val_slots: List[Tuple[float, float, str, float]] = []
            seen_r = set()
            seen_v = set()
            for rslot, vslot, pref in cands:
                if rslot not in seen_r:
                    seen_r.add(rslot)
                    ind_ref_slots.append((*rslot, pref))
                if vslot is not None and vslot not in seen_v:
                    seen_v.add(vslot)
                    ind_val_slots.append((*vslot, pref))
            rx, ry, rj, rrect = _place_single_text(
                ref_text, ind_ref_slots, frame, body_boxes, text_boxes, wire_boxes
            )
            r_cost = _score_rect(rrect, frame, body_boxes, text_boxes, wire_boxes)
            vx, vy, vj, vrect = _place_single_text(
                val_text, ind_val_slots, frame, body_boxes, text_boxes + [rrect], wire_boxes
            )
            v_cost = _score_rect(vrect, frame, body_boxes, text_boxes + [rrect], wire_boxes)
            if r_cost + v_cost + 0.5 < best_cost:
                best_choice = ((rx, ry, rj), (vx, vy, vj), rrect, vrect)

        assert best_choice is not None
        rslot, vslot, rrect, vrect = best_choice
        if ref_text and rrect is not None:
            rx, ry, rj = rslot
            comp.properties["__sexp_Reference"] = _build_property_sexp(
                "Reference", ref_text, rx, ry, rot, justify=rj, hide=False
            )
            text_boxes.append(rrect)
        if val_text and vslot is not None and vrect is not None:
            vx, vy, vj = vslot
            comp.properties["__sexp_Value"] = _build_property_sexp(
                "Value", val_text, vx, vy, rot, justify=vj, hide=False
            )
            text_boxes.append(vrect)

    return paper_size
