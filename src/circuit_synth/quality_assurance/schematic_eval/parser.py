"""Standalone KiCad .kicad_sch S-expression parser and connectivity tracer."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import sexpdata

from .models import (
    LabelGeometry,
    NetConnectivity,
    NetPinRef,
    ParsedSchematic,
    PinGeometry,
    Point,
    PropertyInfo,
    Rect,
    Segment,
    SheetGeometry,
    SheetPinGeometry,
    SymbolGeometry,
    WireGeometry,
)

# Standard paper sizes in mm (landscape width x height)
PAPER_SIZES_MM: Dict[str, Tuple[float, float]] = {
    "A4": (297.0, 210.0),
    "A3": (420.0, 297.0),
    "A2": (594.0, 420.0),
    "A1": (841.0, 594.0),
    "A0": (1189.0, 841.0),
    "A5": (210.0, 148.0),
    "USLetter": (279.4, 215.9),
    "USLegal": (355.6, 215.9),
    "USLedger": (431.8, 279.4),
}

# Standard KiCad drawing sheet border inset & title block dimensions (mm)
SHEET_BORDER_MARGIN_MM = 12.0
TITLE_BLOCK_WIDTH_MM = 108.0
TITLE_BLOCK_HEIGHT_MM = 32.0

POWER_NET_KEYWORDS = (
    "GND",
    "VSS",
    "VCC",
    "VDD",
    "VBUS",
    "VBAT",
    "VIN",
    "VOUT",
    "PWR",
    "3V3",
    "5V",
    "12V",
    "1V8",
    "2V5",
)


def _sym_name(node: Any) -> Optional[str]:
    if isinstance(node, sexpdata.Symbol):
        return node.value()
    if isinstance(node, str):
        return node
    return None


def _is_tagged(node: Any, tag: str) -> bool:
    return isinstance(node, list) and len(node) > 0 and _sym_name(node[0]) == tag


def _find_child(node: List[Any], tag: str) -> Optional[List[Any]]:
    for item in node[1:]:
        if _is_tagged(item, tag):
            return item
    return None


def _find_children(node: List[Any], tag: str) -> List[List[Any]]:
    return [item for item in node[1:] if _is_tagged(item, tag)]


def _str_val(node: Any) -> str:
    if isinstance(node, sexpdata.Symbol):
        return node.value()
    return str(node)


def _float_val(node: Any, default: float = 0.0) -> float:
    try:
        return float(node)
    except (TypeError, ValueError):
        return default


def _parse_at(node: List[Any]) -> Tuple[float, float, float]:
    """Parse (at x y [angle])."""
    x = _float_val(node[1]) if len(node) > 1 else 0.0
    y = _float_val(node[2]) if len(node) > 2 else 0.0
    angle = _float_val(node[3]) if len(node) > 3 else 0.0
    return (x, y, angle)


def _has_hide_flag(node: Optional[List[Any]]) -> bool:
    """Return True if a KiCad S-expr node carries a `hide` atom or `(hide yes)` child."""
    if node is None:
        return False
    for child in node[1:]:
        if _sym_name(child) == "hide":
            return True
        if _is_tagged(child, "hide"):
            if len(child) == 1 or _str_val(child[1]).lower() in ("yes", "true", "1"):
                return True
    return False


def _parse_effects(node: Optional[List[Any]]) -> Tuple[bool, float]:
    """Return (hidden, font_size_mm) from an (effects ...) node."""
    if node is None:
        return (False, 1.27)
    hidden = _has_hide_flag(node)
    font_size = 1.27
    for child in node[1:]:
        if _is_tagged(child, "font"):
            size_node = _find_child(child, "size")
            if size_node is not None and len(size_node) >= 3:
                font_size = max(_float_val(size_node[1], 1.27), _float_val(size_node[2], 1.27))
    return (hidden, font_size)


def _parse_justify(node: Optional[List[Any]]) -> Tuple[str, str]:
    """Return (justify_h, justify_v) from an (effects ...) node."""
    if node is None:
        return ("center", "center")
    jh = "center"
    jv = "center"
    jnode = _find_child(node, "justify")
    if jnode is not None:
        for item in jnode[1:]:
            val = _str_val(item).lower()
            if val in ("left", "right"):
                jh = val
            elif val in ("top", "bottom"):
                jv = val
    return (jh, jv)


def _quantize(p: Point, scale: float = 100.0) -> Tuple[int, int]:
    return (int(round(p[0] * scale)), int(round(p[1] * scale)))


@dataclass
class _LibPin:
    number: str
    name: str
    electrical_type: str
    x: float
    y: float
    angle: float
    length: float
    hidden: bool


@dataclass
class _LibSymbolDef:
    name: str
    extends: Optional[str] = None
    is_power: bool = False
    # unit_index (0 = common to all units, 1..N = specific unit) -> list of local rects (y-up)
    body_rects_by_unit: Dict[int, List[Rect]] = field(default_factory=lambda: defaultdict(list))
    pins_by_unit: Dict[int, List[_LibPin]] = field(default_factory=lambda: defaultdict(list))
    texts_by_unit: Dict[int, List[Tuple[str, float, float]]] = field(default_factory=lambda: defaultdict(list))


def _parse_subsymbol_unit(sub_name: str) -> Tuple[int, int]:
    """Extract (unit_number, body_style) from KiCad subsymbol name '<base>_<unit>_<style>'."""
    parts = sub_name.rsplit("_", 2)
    if len(parts) == 3:
        try:
            return (int(parts[1]), int(parts[2]))
        except ValueError:
            pass
    return (0, 1)


def _parse_lib_symbol_graphics(
    sub_node: List[Any],
) -> Tuple[List[Rect], List[_LibPin], List[Tuple[str, float, float]]]:
    """Extract local (y-up) body primitive bounding boxes, pins, and graphic texts from a sub-symbol."""
    rects: List[Rect] = []
    pins: List[_LibPin] = []
    texts: List[Tuple[str, float, float]] = []

    for child in sub_node[1:]:
        if not isinstance(child, list) or not child:
            continue
        tag = _sym_name(child[0])
        if tag == "rectangle":
            start = _find_child(child, "start")
            end = _find_child(child, "end")
            if start and end and len(start) >= 3 and len(end) >= 3:
                x1, y1 = _float_val(start[1]), _float_val(start[2])
                x2, y2 = _float_val(end[1]), _float_val(end[2])
                rects.append(Rect(min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)))
        elif tag == "polyline":
            pts_node = _find_child(child, "pts")
            if pts_node:
                pts = [
                    (_float_val(xy[1]), _float_val(xy[2]))
                    for xy in _find_children(pts_node, "xy")
                    if len(xy) >= 3
                ]
                if pts:
                    rects.append(Rect.from_points(pts))
        elif tag == "circle":
            center = _find_child(child, "center")
            radius_node = _find_child(child, "radius")
            if center and radius_node and len(center) >= 3 and len(radius_node) >= 2:
                cx, cy = _float_val(center[1]), _float_val(center[2])
                r = abs(_float_val(radius_node[1]))
                rects.append(Rect(cx - r, cy - r, cx + r, cy + r))
        elif tag == "arc":
            pts = []
            for k in ("start", "mid", "end"):
                n = _find_child(child, k)
                if n and len(n) >= 3:
                    pts.append((_float_val(n[1]), _float_val(n[2])))
            if pts:
                rects.append(Rect.from_points(pts))
        elif tag in ("text", "text_box"):
            txt = _str_val(child[1]) if len(child) > 1 else ""
            at_node = _find_child(child, "at")
            tx, ty, _ = _parse_at(at_node) if at_node else (0.0, 0.0, 0.0)
            if txt:
                texts.append((txt, tx, ty))
        elif tag == "pin":
            elec_type = _str_val(child[1]) if len(child) > 1 else "unspecified"
            at_node = _find_child(child, "at")
            len_node = _find_child(child, "length")
            name_node = _find_child(child, "name")
            num_node = _find_child(child, "number")
            px, py, pangle = _parse_at(at_node) if at_node else (0.0, 0.0, 0.0)
            plen = _float_val(len_node[1], 2.54) if len_node and len(len_node) > 1 else 2.54
            pname = _str_val(name_node[1]) if name_node and len(name_node) > 1 else ""
            pnum = _str_val(num_node[1]) if num_node and len(num_node) > 1 else ""
            hidden = any(
                _sym_name(c) == "hide"
                or (_is_tagged(c, "hide") and (len(c) == 1 or _str_val(c[1]).lower() == "yes"))
                for c in child[1:]
            )
            pins.append(
                _LibPin(
                    number=pnum,
                    name=pname,
                    electrical_type=elec_type,
                    x=px,
                    y=py,
                    angle=pangle,
                    length=plen,
                    hidden=hidden,
                )
            )
    return (rects, pins, texts)


def _parse_lib_symbols(root: List[Any]) -> Dict[str, _LibSymbolDef]:
    """Parse (lib_symbols ...) block and resolve (extends ...) inheritance."""
    lib_symbols_node = _find_child(root, "lib_symbols")
    if lib_symbols_node is None:
        return {}

    defs: Dict[str, _LibSymbolDef] = {}
    for sym_node in _find_children(lib_symbols_node, "symbol"):
        if len(sym_node) < 2:
            continue
        name = _str_val(sym_node[1])
        sdef = _LibSymbolDef(name=name)
        if _find_child(sym_node, "power") is not None:
            sdef.is_power = True
        ext_node = _find_child(sym_node, "extends")
        if ext_node is not None and len(ext_node) > 1:
            sdef.extends = _str_val(ext_node[1])

        # Graphics directly on top symbol or nested unit sub-symbols
        top_rects, top_pins, top_texts = _parse_lib_symbol_graphics(sym_node)
        if top_rects:
            sdef.body_rects_by_unit[0].extend(top_rects)
        if top_pins:
            sdef.pins_by_unit[0].extend(top_pins)
        if top_texts:
            sdef.texts_by_unit[0].extend(top_texts)

        for sub in _find_children(sym_node, "symbol"):
            if len(sub) < 2:
                continue
            sub_name = _str_val(sub[1])
            unit_idx, body_style = _parse_subsymbol_unit(sub_name)
            # Only take standard body style (0 = common, 1 = normal; skip De Morgan style 2)
            if body_style not in (0, 1):
                continue
            sub_rects, sub_pins, sub_texts = _parse_lib_symbol_graphics(sub)
            if sub_rects:
                sdef.body_rects_by_unit[unit_idx].extend(sub_rects)
            if sub_pins:
                sdef.pins_by_unit[unit_idx].extend(sub_pins)
            if sub_texts:
                sdef.texts_by_unit[unit_idx].extend(sub_texts)

        defs[name] = sdef

    # Resolve (extends ...)
    for sdef in defs.values():
        if sdef.extends:
            parent = defs.get(sdef.extends)
            if parent is None and ":" in sdef.name:
                lib_prefix = sdef.name.split(":", 1)[0]
                parent = defs.get(f"{lib_prefix}:{sdef.extends}")
            if parent is not None:
                if parent.is_power:
                    sdef.is_power = True
                for u, rlist in parent.body_rects_by_unit.items():
                    if not sdef.body_rects_by_unit[u]:
                        sdef.body_rects_by_unit[u].extend(rlist)
                for u, plist in parent.pins_by_unit.items():
                    if not sdef.pins_by_unit[u]:
                        sdef.pins_by_unit[u].extend(plist)
                for u, tlist in parent.texts_by_unit.items():
                    if not sdef.texts_by_unit[u]:
                        sdef.texts_by_unit[u].extend(tlist)

    return defs


def _transform_lib_point(
    lx: float,
    ly: float,
    comp_x: float,
    comp_y: float,
    rotation: float,
    mirror: Optional[str],
) -> Point:
    """Transform symbol library point (y-up) to schematic point (y-down).

    Verified to 0.001mm against KiCad 10 SVG export:
    1. Convert library y-up to schematic y-down: (lx, -ly).
    2. Rotate CCW on screen by ``rotation`` degrees:
       (rx, ry) = (x cos + y sin, -x sin + y cos).
    3. Apply mirror in schematic space AFTER rotation:
       - mirror == 'x': flip vertically (about X-axis) -> ry = -ry
       - mirror == 'y': flip horizontally (about Y-axis) -> rx = -rx
    4. Translate by (comp_x, comp_y).
    """
    sx, sy = lx, -ly
    rad = math.radians(rotation)
    cos_r = math.cos(rad)
    sin_r = math.sin(rad)
    rx = sx * cos_r + sy * sin_r
    ry = -sx * sin_r + sy * cos_r
    if mirror == "x":
        ry = -ry
    elif mirror == "y":
        rx = -rx
    return (round(comp_x + rx, 4), round(comp_y + ry, 4))


def _transform_lib_rect(
    r: Rect,
    comp_x: float,
    comp_y: float,
    rotation: float,
    mirror: Optional[str],
) -> Rect:
    corners = [
        _transform_lib_point(r.x1, r.y1, comp_x, comp_y, rotation, mirror),
        _transform_lib_point(r.x2, r.y1, comp_x, comp_y, rotation, mirror),
        _transform_lib_point(r.x2, r.y2, comp_x, comp_y, rotation, mirror),
        _transform_lib_point(r.x1, r.y2, comp_x, comp_y, rotation, mirror),
    ]
    return Rect.from_points(corners)


def _transform_lib_vector(
    vx: float,
    vy: float,
    rotation: float,
    mirror: Optional[str],
) -> Point:
    """Transform a direction vector from library (y-up) to schematic (y-down)."""
    p0 = _transform_lib_point(0.0, 0.0, 0.0, 0.0, rotation, mirror)
    p1 = _transform_lib_point(vx, vy, 0.0, 0.0, rotation, mirror)
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    mag = math.hypot(dx, dy)
    if mag < 1e-9:
        return (0.0, 0.0)
    return (round(dx / mag, 4), round(dy / mag, 4))


def _parse_paper(root: List[Any]) -> Tuple[float, float]:
    """Return (width_mm, height_mm) from (paper ...)."""
    paper = _find_child(root, "paper")
    if paper is None or len(paper) < 2:
        return PAPER_SIZES_MM["A4"]
    kind = _str_val(paper[1])
    if kind == "User" and len(paper) >= 4:
        return (_float_val(paper[2], 297.0), _float_val(paper[3], 210.0))
    w, h = PAPER_SIZES_MM.get(kind, PAPER_SIZES_MM["A4"])
    # Check for portrait flag
    if any(_sym_name(c) == "portrait" for c in paper[2:]):
        w, h = min(w, h), max(w, h)
    return (w, h)


class _UnionFind:
    def __init__(self) -> None:
        self._parent: Dict[int, int] = {}

    def add(self, x: int) -> None:
        if x not in self._parent:
            self._parent[x] = x

    def find(self, x: int) -> int:
        self.add(x)
        root = x
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[x] != root:
            nxt = self._parent[x]
            self._parent[x] = root
            x = nxt
        return root

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self._parent[rb] = ra


def _trace_nets(
    symbols: List[SymbolGeometry],
    wires: List[WireGeometry],
    junctions: List[Point],
    labels: List[LabelGeometry],
    sheets: List[SheetGeometry],
) -> Dict[str, NetConnectivity]:
    """Reconstruct exact physical wire clusters and logical electrical nets."""
    point_to_id: Dict[Tuple[int, int], int] = {}
    uf_physical = _UnionFind()

    def get_pid(p: Point) -> int:
        q = _quantize(p)
        pid = point_to_id.get(q)
        if pid is None:
            pid = len(point_to_id)
            point_to_id[q] = pid
            uf_physical.add(pid)
        return pid

    # 1. Union endpoints of every wire segment
    wire_pids: List[Tuple[int, int]] = []
    for w in wires:
        p1 = get_pid(w.seg.p1)
        p2 = get_pid(w.seg.p2)
        uf_physical.union(p1, p2)
        wire_pids.append((p1, p2))

    # 2. Junction dots connect any wire segments passing through them
    for jp in junctions:
        jpid = get_pid(jp)
        for idx, w in enumerate(wires):
            if w.seg.contains_point(jp, tol=0.05):
                uf_physical.union(jpid, wire_pids[idx][0])

    # 3. Labels connect to any wire segment they sit on (even interior, per KiCad rules)
    label_pids: List[int] = []
    for lbl in labels:
        lpid = get_pid(lbl.pos)
        label_pids.append(lpid)
        for idx, w in enumerate(wires):
            if w.seg.contains_point(lbl.pos, tol=0.05):
                uf_physical.union(lpid, wire_pids[idx][0])

    # 4. Symbol pins connect at their tip (and also if placed directly on a wire endpoint/junction)
    pin_entries: List[Tuple[SymbolGeometry, PinGeometry, int]] = []
    for sym in symbols:
        for pin in sym.pins:
            ppid = get_pid(pin.connection_pos)
            pin_entries.append((sym, pin, ppid))

    # 5. Sheet pins connect at their position
    sheet_pin_entries: List[Tuple[SheetPinGeometry, int]] = []
    for sh in sheets:
        for sp in sh.pins:
            spid = get_pid(sp.pos)
            sheet_pin_entries.append((sp, spid))
            for idx, w in enumerate(wires):
                if w.seg.contains_point(sp.pos, tol=0.05):
                    uf_physical.union(spid, wire_pids[idx][0])

    # Physical cluster IDs are the union-find roots before merging by net name
    uf_logical = _UnionFind()
    for pid in point_to_id.values():
        uf_logical.union(pid, uf_physical.find(pid))

    # Merge clusters sharing a label name or power symbol net name
    name_to_pids: Dict[str, List[int]] = defaultdict(list)
    cluster_names: Dict[int, Set[str]] = defaultdict(set)
    power_names: Set[str] = set()

    for lbl, lpid in zip(labels, label_pids):
        if lbl.text:
            name_to_pids[lbl.text].append(lpid)
            cluster_names[uf_physical.find(lpid)].add(lbl.text)

    for sym, pin, ppid in pin_entries:
        if sym.is_power:
            net_name = sym.value or pin.name or sym.ref
            if net_name:
                name_to_pids[net_name].append(ppid)
                cluster_names[uf_physical.find(ppid)].add(net_name)
                power_names.add(net_name)

    for sp, spid in sheet_pin_entries:
        if sp.name:
            # Sheet pin acts as a local net connection point on this sheet
            cluster_names[uf_physical.find(spid)].add(sp.name)

    for net_name, pids in name_to_pids.items():
        if len(pids) > 1:
            base = pids[0]
            for other in pids[1:]:
                uf_logical.union(base, other)

    # Group everything by logical root
    logical_pins: Dict[int, List[NetPinRef]] = defaultdict(list)
    logical_wires: Dict[int, List[int]] = defaultdict(list)
    logical_labels: Dict[int, List[LabelGeometry]] = defaultdict(list)
    logical_sheet_pins: Dict[int, List[SheetPinGeometry]] = defaultdict(list)
    logical_clusters: Dict[int, Set[int]] = defaultdict(set)
    logical_names: Dict[int, Set[str]] = defaultdict(set)

    for sym, pin, ppid in pin_entries:
        lroot = uf_logical.find(ppid)
        proot = uf_physical.find(ppid)
        logical_clusters[lroot].add(proot)
        logical_names[lroot].update(cluster_names.get(proot, ()))
        logical_pins[lroot].append(
            NetPinRef(
                symbol_uuid=sym.uuid,
                symbol_ref=sym.ref,
                pin_number=pin.number,
                pin_name=pin.name,
                electrical_type=pin.electrical_type,
                pos=pin.connection_pos,
                is_power_symbol=sym.is_power,
                wire_cluster_id=proot,
            )
        )

    for idx, (p1, _) in enumerate(wire_pids):
        lroot = uf_logical.find(p1)
        proot = uf_physical.find(p1)
        logical_wires[lroot].append(idx)
        logical_clusters[lroot].add(proot)
        logical_names[lroot].update(cluster_names.get(proot, ()))

    for lbl, lpid in zip(labels, label_pids):
        lroot = uf_logical.find(lpid)
        logical_labels[lroot].append(lbl)
        if lbl.text:
            logical_names[lroot].add(lbl.text)

    for sp, spid in sheet_pin_entries:
        lroot = uf_logical.find(spid)
        logical_sheet_pins[lroot].append(sp)
        if sp.name:
            logical_names[lroot].add(sp.name)

    nets: Dict[str, NetConnectivity] = {}
    anon_idx = 1
    all_roots = (
        set(logical_pins.keys())
        | set(logical_wires.keys())
        | set(logical_labels.keys())
        | set(logical_sheet_pins.keys())
    )
    for lroot in sorted(all_roots):
        pins_on_net = logical_pins.get(lroot, [])
        wires_on_net = logical_wires.get(lroot, [])
        labels_on_net = logical_labels.get(lroot, [])
        sheet_pins_on_net = logical_sheet_pins.get(lroot, [])

        # Skip completely isolated single unconnected pin with no wire/label
        if len(pins_on_net) <= 1 and not wires_on_net and not labels_on_net and not sheet_pins_on_net:
            continue

        names = sorted(logical_names.get(lroot, ()))
        if names:
            net_name = names[0]
            if net_name in nets:
                net_name = f"{net_name}__{anon_idx}"
                anon_idx += 1
        else:
            net_name = f"Net-({anon_idx})"
            anon_idx += 1

        is_power = (
            any(p.is_power_symbol for p in pins_on_net)
            or net_name in power_names
            or any(kw in net_name.upper() for kw in POWER_NET_KEYWORDS)
        )

        nets[net_name] = NetConnectivity(
            name=net_name,
            is_power=is_power,
            pins=pins_on_net,
            wire_indices=wires_on_net,
            labels=labels_on_net,
            sheet_pins=sheet_pins_on_net,
            wire_cluster_ids=sorted(logical_clusters.get(lroot, ())),
        )

    return nets


def parse_schematic_root(
    root: List[Any],
    path: Path,
    lib_defs: Optional[Dict[str, _LibSymbolDef]] = None,
) -> ParsedSchematic:
    """Parse an already-loaded KiCad schematic S-expression AST into a ParsedSchematic."""
    if not isinstance(root, list) or not _is_tagged(root, "kicad_sch"):
        raise ValueError(f"Not a valid KiCad schematic AST: {path}")

    page_w, page_h = _parse_paper(root)
    usable_frame = Rect(
        SHEET_BORDER_MARGIN_MM,
        SHEET_BORDER_MARGIN_MM,
        page_w - SHEET_BORDER_MARGIN_MM,
        page_h - SHEET_BORDER_MARGIN_MM,
    )
    title_block_rect = Rect(
        page_w - SHEET_BORDER_MARGIN_MM - TITLE_BLOCK_WIDTH_MM,
        page_h - SHEET_BORDER_MARGIN_MM - TITLE_BLOCK_HEIGHT_MM,
        page_w - SHEET_BORDER_MARGIN_MM,
        page_h - SHEET_BORDER_MARGIN_MM,
    )

    if lib_defs is None:
        lib_defs = _parse_lib_symbols(root)

    symbols: List[SymbolGeometry] = []
    wires: List[WireGeometry] = []
    buses: List[WireGeometry] = []
    junctions: List[Point] = []
    no_connects: List[Point] = []
    labels: List[LabelGeometry] = []
    sheets: List[SheetGeometry] = []
    free_texts: List[Tuple[str, Point, float]] = []

    for child in root[1:]:
        if not isinstance(child, list) or not child:
            continue
        tag = _sym_name(child[0])

        if tag == "symbol":
            lib_id_node = _find_child(child, "lib_id")
            if lib_id_node is None or len(lib_id_node) < 2:
                continue
            lib_id = _str_val(lib_id_node[1])
            at_node = _find_child(child, "at")
            cx, cy, rot = _parse_at(at_node) if at_node else (0.0, 0.0, 0.0)
            mirror_node = _find_child(child, "mirror")
            mirror = _str_val(mirror_node[1]) if mirror_node and len(mirror_node) > 1 else None
            unit_node = _find_child(child, "unit")
            unit = int(_float_val(unit_node[1], 1)) if unit_node and len(unit_node) > 1 else 1
            uuid_node = _find_child(child, "uuid")
            uid = _str_val(uuid_node[1]) if uuid_node and len(uuid_node) > 1 else ""
            in_bom_node = _find_child(child, "in_bom")
            in_bom = _str_val(in_bom_node[1]).lower() != "no" if in_bom_node and len(in_bom_node) > 1 else True
            dnp_node = _find_child(child, "dnp")
            dnp = _str_val(dnp_node[1]).lower() == "yes" if dnp_node and len(dnp_node) > 1 else False

            props: Dict[str, PropertyInfo] = {}
            for pnode in _find_children(child, "property"):
                if len(pnode) < 3:
                    continue
                pname = _str_val(pnode[1])
                pval = _str_val(pnode[2])
                pat = _find_child(pnode, "at")
                px, py, prot = _parse_at(pat) if pat else (cx, cy, 0.0)
                eff_node = _find_child(pnode, "effects")
                hidden_eff, fsize = _parse_effects(eff_node)
                hidden = hidden_eff or _has_hide_flag(pnode)
                jh, jv = _parse_justify(eff_node)
                props[pname] = PropertyInfo(
                    name=pname,
                    value=pval,
                    pos=(px, py),
                    rotation=prot,
                    hidden=hidden,
                    font_size=fsize,
                    justify_h=jh,
                    justify_v=jv,
                )

            ref = props["Reference"].value if "Reference" in props else ""
            val = props["Value"].value if "Value" in props else ""

            lib_def = lib_defs.get(lib_id)
            is_power = (
                (lib_def is not None and lib_def.is_power)
                or lib_id.lower().startswith("power:")
                or ref.startswith("#PWR")
                or ref.startswith("#FLG")
            )

            body_rects: List[Rect] = []
            pins: List[PinGeometry] = []
            internal_texts: List[Tuple[str, Point]] = []
            if lib_def is not None:
                local_rects = list(lib_def.body_rects_by_unit.get(0, [])) + list(
                    lib_def.body_rects_by_unit.get(unit, [])
                )
                for lr in local_rects:
                    body_rects.append(_transform_lib_rect(lr, cx, cy, rot, mirror))

                local_texts = list(lib_def.texts_by_unit.get(0, [])) + list(
                    lib_def.texts_by_unit.get(unit, [])
                )
                for tstr, ltx, lty in local_texts:
                    tpos = _transform_lib_point(ltx, lty, cx, cy, rot, mirror)
                    internal_texts.append((tstr, tpos))

                local_pins = list(lib_def.pins_by_unit.get(0, [])) + list(
                    lib_def.pins_by_unit.get(unit, [])
                )
                for lp in local_pins:
                    conn_pos = _transform_lib_point(lp.x, lp.y, cx, cy, rot, mirror)
                    rad = math.radians(lp.angle)
                    bx_local = lp.x + lp.length * math.cos(rad)
                    by_local = lp.y + lp.length * math.sin(rad)
                    body_pos = _transform_lib_point(bx_local, by_local, cx, cy, rot, mirror)
                    out_dir = _transform_lib_vector(-math.cos(rad), -math.sin(rad), rot, mirror)
                    pins.append(
                        PinGeometry(
                            number=lp.number,
                            name=lp.name,
                            electrical_type=lp.electrical_type,
                            connection_pos=conn_pos,
                            body_pos=body_pos,
                            outward_dir=out_dir,
                            length=lp.length,
                            hidden=lp.hidden,
                        )
                    )

            if body_rects:
                body_bbox = body_rects[0]
                for r in body_rects[1:]:
                    body_bbox = body_bbox.union(r)
            else:
                body_bbox = Rect(cx - 1.27, cy - 1.27, cx + 1.27, cy + 1.27)

            full_bbox = body_bbox
            for pin in pins:
                px, py = pin.connection_pos
                full_bbox = full_bbox.union(Rect(px, py, px, py))

            symbols.append(
                SymbolGeometry(
                    uuid=uid,
                    ref=ref,
                    value=val,
                    lib_id=lib_id,
                    unit=unit,
                    pos=(cx, cy),
                    rotation=rot,
                    mirror=mirror,
                    is_power=is_power,
                    body_bbox=body_bbox,
                    full_bbox=full_bbox,
                    body_rects=body_rects,
                    pins=pins,
                    internal_texts=internal_texts,
                    properties=props,
                    in_bom=in_bom,
                    dnp=dnp,
                )
            )

        elif tag in ("wire", "bus"):
            pts_node = _find_child(child, "pts")
            uuid_node = _find_child(child, "uuid")
            uid = _str_val(uuid_node[1]) if uuid_node and len(uuid_node) > 1 else ""
            if pts_node:
                xys = [
                    (_float_val(xy[1]), _float_val(xy[2]))
                    for xy in _find_children(pts_node, "xy")
                    if len(xy) >= 3
                ]
                target = wires if tag == "wire" else buses
                for i in range(len(xys) - 1):
                    seg = Segment(xys[i][0], xys[i][1], xys[i + 1][0], xys[i + 1][1])
                    if seg.length > 1e-6:
                        target.append(WireGeometry(uuid=uid, seg=seg))

        elif tag == "junction":
            at_node = _find_child(child, "at")
            if at_node:
                jx, jy, _ = _parse_at(at_node)
                junctions.append((jx, jy))

        elif tag == "no_connect":
            at_node = _find_child(child, "at")
            if at_node:
                nx, ny, _ = _parse_at(at_node)
                no_connects.append((nx, ny))

        elif tag in ("label", "global_label", "hierarchical_label"):
            kind = "local" if tag == "label" else tag.replace("_label", "")
            text = _str_val(child[1]) if len(child) > 1 else ""
            at_node = _find_child(child, "at")
            lx, ly, lrot = _parse_at(at_node) if at_node else (0.0, 0.0, 0.0)
            shape_node = _find_child(child, "shape")
            shape = _str_val(shape_node[1]) if shape_node and len(shape_node) > 1 else None
            uuid_node = _find_child(child, "uuid")
            uid = _str_val(uuid_node[1]) if uuid_node and len(uuid_node) > 1 else ""
            _, fsize = _parse_effects(_find_child(child, "effects"))
            labels.append(
                LabelGeometry(
                    kind=kind,
                    text=text,
                    pos=(lx, ly),
                    rotation=lrot,
                    shape=shape,
                    uuid=uid,
                    font_size=fsize,
                )
            )

        elif tag == "sheet":
            at_node = _find_child(child, "at")
            size_node = _find_child(child, "size")
            uuid_node = _find_child(child, "uuid")
            sx, sy, _ = _parse_at(at_node) if at_node else (0.0, 0.0, 0.0)
            sw = _float_val(size_node[1], 25.4) if size_node and len(size_node) >= 3 else 25.4
            sh = _float_val(size_node[2], 25.4) if size_node and len(size_node) >= 3 else 25.4
            uid = _str_val(uuid_node[1]) if uuid_node and len(uuid_node) > 1 else ""
            sname = ""
            sfile = ""
            for pnode in _find_children(child, "property"):
                if len(pnode) >= 3:
                    pn = _str_val(pnode[1])
                    pv = _str_val(pnode[2])
                    if pn == "Sheetname":
                        sname = pv
                    elif pn == "Sheetfile":
                        sfile = pv
            spins: List[SheetPinGeometry] = []
            for spnode in _find_children(child, "pin"):
                if len(spnode) >= 3:
                    sp_name = _str_val(spnode[1])
                    sp_dir = _str_val(spnode[2])
                    sp_at = _find_child(spnode, "at")
                    spx, spy, sprot = _parse_at(sp_at) if sp_at else (sx, sy, 0.0)
                    spins.append(
                        SheetPinGeometry(name=sp_name, direction=sp_dir, pos=(spx, spy), rotation=sprot)
                    )
            sheets.append(
                SheetGeometry(
                    uuid=uid,
                    name=sname,
                    filename=sfile,
                    bbox=Rect(sx, sy, sx + sw, sy + sh),
                    pins=spins,
                )
            )

        elif tag in ("text", "text_box"):
            txt = _str_val(child[1]) if len(child) > 1 else ""
            at_node = _find_child(child, "at")
            tx, ty, _ = _parse_at(at_node) if at_node else (0.0, 0.0, 0.0)
            _, fsize = _parse_effects(_find_child(child, "effects"))
            free_texts.append((txt, (tx, ty), fsize))

    nets = _trace_nets(symbols, wires, junctions, labels, sheets)

    return ParsedSchematic(
        path=path,
        page_width=page_w,
        page_height=page_h,
        usable_frame=usable_frame,
        title_block_rect=title_block_rect,
        symbols=symbols,
        wires=wires,
        buses=buses,
        junctions=junctions,
        no_connects=no_connects,
        labels=labels,
        sheets=sheets,
        free_texts=free_texts,
        nets=nets,
    )


def parse_schematic(schematic_path: Path | str) -> ParsedSchematic:
    """Parse a KiCad .kicad_sch file into a geometric and electrical model."""
    path = Path(schematic_path).resolve()
    raw_text = path.read_text(encoding="utf-8")
    root = sexpdata.loads(raw_text)
    return parse_schematic_root(root, path)

