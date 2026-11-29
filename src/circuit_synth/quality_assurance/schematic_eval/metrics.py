"""Tier 0, Tier 1A (hard defects), and Tier 1B (readability) schematic metrics."""

from __future__ import annotations

import logging
import math
import statistics
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from .models import (
    Defect,
    HardDefectSummary,
    LexicographicScore,
    NetPinRef,
    ParsedSchematic,
    Point,
    ReadabilityFeatures,
    Rect,
    SchematicEvalReport,
    Segment,
    SymbolGeometry,
    TextBox,
    Tier0Result,
)
from .parser import parse_schematic
from .svg_extractor import extract_text_boxes

logger = logging.getLogger(__name__)

GRID_MM = 1.27
GROUND_TOKENS = ("GND", "VSS", "AGND", "DGND", "PGND", "GNDA", "GNDD", "EARTH", "COM")
NEG_RAIL_PREFIXES = ("-", "VEE", "VNEG", "AVSS", "DVSS")
POS_RAIL_TOKENS = ("VCC", "VDD", "VBUS", "VBAT", "VIN", "VOUT", "+3V3", "+5V", "+12V", "+1V8", "+2V5", "3V3", "5V", "12V", "3.3V", "1.8V")
PASSIVE_PREFIXES = ("R", "C", "L", "D", "FB")


@dataclass(frozen=True)
class TargetBand:
    """Preferred range [low, high] with tolerance scale sigma for outside-band penalties."""

    low: float
    high: float
    sigma: float

    def score(self, value: float) -> float:
        """Return 100.0 inside [low, high], decaying smoothly outside."""
        if self.low <= value <= self.high:
            return 100.0
        dist = (self.low - value) if value < self.low else (value - self.high)
        z = dist / max(self.sigma, 1e-6)
        # Smooth Gaussian-like decay in [0, 100]
        return 100.0 * math.exp(-0.5 * z * z)


@dataclass(frozen=True)
class ReadabilityBands:
    """Target bands for scoring (Phase 2 replaces defaults with corpus-calibrated bands)."""

    wire_vs_label_ratio: TargetBand = TargetBand(0.65, 1.0, 0.25)
    crossings_per_net: TargetBand = TargetBand(0.0, 0.25, 0.45)
    mean_bends_per_net: TargetBand = TargetBand(0.0, 2.0, 1.8)
    wire_mst_ratio: TargetBand = TargetBand(1.0, 1.45, 0.45)
    left_to_right_flow: TargetBand = TargetBand(0.70, 1.0, 0.25)
    passive_orientation: TargetBand = TargetBand(0.75, 1.0, 0.25)
    power_orientation: TargetBand = TargetBand(0.80, 1.0, 0.25)
    normalized_net_span: TargetBand = TargetBand(0.02, 0.22, 0.15)
    pin_collinearity: TargetBand = TargetBand(0.45, 1.0, 0.30)
    component_alignment: TargetBand = TargetBand(0.60, 1.0, 0.30)
    occupied_envelope_ratio: TargetBand = TargetBand(0.12, 0.65, 0.22)
    short_label_threshold_mm: float = 45.0

    def to_dict(self) -> Dict[str, object]:
        band_fields = (
            "wire_vs_label_ratio",
            "crossings_per_net",
            "mean_bends_per_net",
            "wire_mst_ratio",
            "left_to_right_flow",
            "passive_orientation",
            "power_orientation",
            "normalized_net_span",
            "pin_collinearity",
            "component_alignment",
            "occupied_envelope_ratio",
        )
        out: Dict[str, object] = {}
        for name in band_fields:
            b: TargetBand = getattr(self, name)
            out[name] = {
                "low": round(b.low, 4),
                "high": round(b.high, 4),
                "sigma": round(b.sigma, 4),
            }
        out["short_label_threshold_mm"] = round(self.short_label_threshold_mm, 2)
        return out

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> "ReadabilityBands":
        defaults = cls()
        kwargs: Dict[str, object] = {}
        for name in (
            "wire_vs_label_ratio",
            "crossings_per_net",
            "mean_bends_per_net",
            "wire_mst_ratio",
            "left_to_right_flow",
            "passive_orientation",
            "power_orientation",
            "normalized_net_span",
            "pin_collinearity",
            "component_alignment",
            "occupied_envelope_ratio",
        ):
            raw = data.get(name)
            if isinstance(raw, dict):
                kwargs[name] = TargetBand(
                    low=float(raw["low"]),
                    high=float(raw["high"]),
                    sigma=max(float(raw["sigma"]), 1e-4),
                )
            else:
                kwargs[name] = getattr(defaults, name)
        if "short_label_threshold_mm" in data:
            kwargs["short_label_threshold_mm"] = float(data["short_label_threshold_mm"])
        return cls(**kwargs)  # type: ignore[arg-type]

    @classmethod
    def from_json_file(cls, path: Path | str) -> "ReadabilityBands":
        import json

        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        bands_dict = payload.get("bands", payload) if isinstance(payload, dict) else {}
        return cls.from_dict(bands_dict)


def _is_on_grid(p: Point, grid: float = GRID_MM, tol: float = 0.03) -> bool:
    for v in p:
        rem = abs(v - round(v / grid) * grid)
        if rem > tol:
            return False
    return True


def _quantize(p: Point, scale: float = 100.0) -> Tuple[int, int]:
    return (int(round(p[0] * scale)), int(round(p[1] * scale)))


def _classify_power_polarity(sym: SymbolGeometry) -> Optional[str]:
    """Return 'down' for ground/negative rails, 'up' for positive rails, or None if ambiguous."""
    label = (sym.value or sym.lib_id.split(":")[-1]).strip().upper()
    if not label:
        return None
    if any(tok in label for tok in GROUND_TOKENS):
        return "down"
    if label.startswith("-") or any(label.startswith(pref) for pref in NEG_RAIL_PREFIXES):
        return "down"
    if label.startswith("+") or any(tok in label for tok in POS_RAIL_TOKENS):
        return "up"
    return None


def _mst_length(points: List[Point]) -> float:
    """Compute Euclidean Minimum Spanning Tree length using Prim's algorithm."""
    n = len(points)
    if n < 2:
        return 0.0
    in_tree = [False] * n
    min_dist = [float("inf")] * n
    min_dist[0] = 0.0
    total = 0.0
    for _ in range(n):
        u = -1
        best = float("inf")
        for i in range(n):
            if not in_tree[i] and min_dist[i] < best:
                best = min_dist[i]
                u = i
        if u == -1:
            break
        in_tree[u] = True
        total += best
        ux, uy = points[u]
        for v in range(n):
            if not in_tree[v]:
                d = math.hypot(points[v][0] - ux, points[v][1] - uy)
                if d < min_dist[v]:
                    min_dist[v] = d
    return total


def _check_tier0(
    parsed: ParsedSchematic,
    text_boxes: List[TextBox],
    defects: List[Defect],
    run_erc_check: bool = True,
) -> Tier0Result:
    """Evaluate Tier 0 hard electrical and boundary gates."""
    erc_ran = False
    erc_errors = 0
    erc_warnings = 0
    erc_error_messages: List[str] = []

    if run_erc_check:
        try:
            from ..erc import run_erc

            erc_res = run_erc(parsed.path)
            erc_ran = True
            erc_errors = erc_res.error_count
            erc_warnings = erc_res.warning_count
            for v in erc_res.violations:
                if v.severity == "error":
                    erc_error_messages.append(f"[{v.type}] {v.description}")
                    defects.append(
                        Defect(
                            category="erc_error",
                            severity="tier0",
                            message=f"ERC error ({v.type}): {v.description}",
                            location=v.location,
                            metadata={"erc_type": v.type},
                        )
                    )
        except Exception as exc:
            logger.warning("Skipping ERC check due to error: %s", exc)

    # Out-of-frame & title block checks
    out_of_frame = 0
    frame = parsed.usable_frame
    tb_rect = parsed.title_block_rect

    for sym in parsed.symbols:
        if not frame.contains_rect(sym.full_bbox, tol=0.5):
            out_of_frame += 1
            defects.append(
                Defect(
                    category="out_of_frame",
                    severity="tier0",
                    message=f"Symbol {sym.ref or sym.value} extends outside usable sheet frame",
                    location=sym.pos,
                    bbox=sym.full_bbox,
                )
            )
        elif sym.body_bbox.intersects(tb_rect, clearance=-0.2):
            out_of_frame += 1
            defects.append(
                Defect(
                    category="out_of_frame",
                    severity="tier0",
                    message=f"Symbol {sym.ref or sym.value} overlaps title block",
                    location=sym.pos,
                    bbox=sym.body_bbox,
                )
            )

    for sh in parsed.sheets:
        if not frame.contains_rect(sh.bbox, tol=0.5):
            out_of_frame += 1
            defects.append(
                Defect(
                    category="out_of_frame",
                    severity="tier0",
                    message=f"Sheet '{sh.name}' extends outside usable frame",
                    location=sh.bbox.center,
                    bbox=sh.bbox,
                )
            )

    for lbl in parsed.labels:
        if not frame.contains_point(lbl.pos, tol=0.5):
            out_of_frame += 1
            defects.append(
                Defect(
                    category="out_of_frame",
                    severity="tier0",
                    message=f"Label '{lbl.text}' is outside usable sheet frame",
                    location=lbl.pos,
                )
            )

    for tb in text_boxes:
        if not frame.contains_rect(tb.bbox, tol=0.5):
            out_of_frame += 1
            defects.append(
                Defect(
                    category="out_of_frame",
                    severity="tier0",
                    message=f"Text '{tb.text}' clips outside usable sheet frame",
                    location=tb.bbox.center,
                    bbox=tb.bbox,
                )
            )

    # Off-grid checks (wire endpoints and connected pin tips)
    off_grid_pts: Set[Tuple[int, int]] = set()
    for w in parsed.wires:
        for p in (w.seg.p1, w.seg.p2):
            if not _is_on_grid(p):
                q = _quantize(p)
                if q not in off_grid_pts:
                    off_grid_pts.add(q)
                    defects.append(
                        Defect(
                            category="off_grid",
                            severity="tier0",
                            message=f"Wire endpoint ({p[0]:.2f}, {p[1]:.2f}) is off 1.27mm grid",
                            location=p,
                        )
                    )
    for sym in parsed.symbols:
        for pin in sym.pins:
            if not _is_on_grid(pin.connection_pos):
                q = _quantize(pin.connection_pos)
                if q not in off_grid_pts:
                    off_grid_pts.add(q)
                    defects.append(
                        Defect(
                            category="off_grid",
                            severity="tier0",
                            message=f"Pin {sym.ref}.{pin.number} at ({pin.connection_pos[0]:.2f}, {pin.connection_pos[1]:.2f}) is off 1.27mm grid",
                            location=pin.connection_pos,
                        )
                    )

    passed = (erc_errors == 0) and (out_of_frame == 0)
    return Tier0Result(
        passed=passed,
        erc_ran=erc_ran,
        erc_errors=erc_errors,
        erc_warnings=erc_warnings,
        out_of_frame_count=out_of_frame,
        off_grid_count=len(off_grid_pts),
        erc_error_messages=erc_error_messages,
    )


def _check_hard_defects(
    parsed: ParsedSchematic,
    text_boxes: List[TextBox],
    defects: List[Defect],
) -> HardDefectSummary:
    """Detect Tier 1A hard readability & reviewability defects (monotonic, target = 0)."""
    summary = HardDefectSummary()

    # 1. Text-on-text overlaps (using exact rendered SVG glyph bboxes)
    n_txt = len(text_boxes)
    shrunk_text = [tb.bbox.inset(0.06) for tb in text_boxes]
    for i in range(n_txt):
        ti = text_boxes[i]
        bi = shrunk_text[i]
        if bi.area <= 0.0:
            continue
        for j in range(i + 1, n_txt):
            tj = text_boxes[j]
            bj = shrunk_text[j]
            if bj.area <= 0.0:
                continue
            # Ignore multi-line lines belonging to the same free-text note or same property
            if (
                ti.owner_id
                and ti.owner_id == tj.owner_id
                and ti.owner_kind == tj.owner_kind
                and ti.owner_kind in ("free_text", "symbol_prop", "sheet_text")
            ):
                continue
            inter = bi.intersection(bj)
            if inter is None:
                continue
            min_area = min(bi.area, bj.area)
            if inter.area >= 0.05 and (inter.area / max(min_area, 1e-6)) >= 0.08:
                summary.text_text_overlaps += 1
                defects.append(
                    Defect(
                        category="text_text_overlap",
                        severity="hard",
                        message=f"Text '{ti.text}' ({ti.owner_kind}) overlaps '{tj.text}' ({tj.owner_kind})",
                        location=inter.center,
                        bbox=ti.bbox.union(tj.bbox),
                        metadata={"text_a": ti.text, "text_b": tj.text, "overlap_area_mm2": round(inter.area, 3)},
                    )
                )

    # 2. Text-on-wire overlaps
    for tb in text_boxes:
        # Inset slightly to avoid stroke-halo false positives right next to a wire
        core = tb.bbox.inset(0.14)
        if core.width <= 0.05 or core.height <= 0.05:
            continue
        hit_wire = False
        for w in parsed.wires:
            if core.segment_intersects(w.seg):
                summary.text_wire_overlaps += 1
                defects.append(
                    Defect(
                        category="text_wire_overlap",
                        severity="hard",
                        message=f"Text '{tb.text}' ({tb.owner_kind}) overlaps wire segment",
                        location=tb.bbox.center,
                        bbox=tb.bbox,
                        aux_segment=w.seg,
                    )
                )
                hit_wire = True
                break
        if hit_wire:
            continue

    # 3. Text-on-symbol-body overlaps
    non_power_symbols = [s for s in parsed.symbols if not s.is_power]
    for tb in text_boxes:
        core = tb.bbox.inset(0.12)
        if core.width <= 0.05 or core.height <= 0.05:
            continue
        for sym in non_power_symbols:
            sym_id = sym.uuid or sym.ref
            # Pin names, pin numbers, and symbol-internal graphic texts legitimately belong inside/on their own symbol
            if tb.owner_id == sym_id and tb.owner_kind in (
                "pin_name",
                "pin_number",
                "symbol_internal_text",
            ):
                continue
            # Unmatched internal pin-name / symbol graphic text (#006464) fully inside a multi-pin IC body
            if (
                tb.owner_kind == "unknown"
                and tb.color == "#006464"
                and len(sym.pins) >= 4
                and sym.body_bbox.contains_rect(core, tol=0.2)
            ):
                continue
            # Quick bbox reject
            if not core.intersects(sym.body_bbox):
                continue
            overlapped_rect: Optional[Rect] = None
            for brect in sym.body_rects:
                # Only treat genuine body shapes (not tiny decorative strokes) as collision bodies
                if brect.width < 0.4 and brect.height < 0.4:
                    continue
                if core.intersects(brect.inset(0.10)):
                    overlapped_rect = brect
                    break
            if overlapped_rect is not None:
                summary.text_symbol_overlaps += 1
                defects.append(
                    Defect(
                        category="text_symbol_overlap",
                        severity="hard",
                        message=f"Text '{tb.text}' ({tb.owner_kind}) overlaps symbol body {sym.ref}",
                        location=tb.bbox.center,
                        bbox=tb.bbox,
                        metadata={"symbol": sym.ref},
                    )
                )
                break

    # 4. Symbol-on-symbol body overlaps
    n_sym = len(non_power_symbols)
    for i in range(n_sym):
        sa = non_power_symbols[i]
        for j in range(i + 1, n_sym):
            sb = non_power_symbols[j]
            if not sa.body_bbox.intersects(sb.body_bbox):
                continue
            hit = False
            for ra in sa.body_rects:
                ra_in = ra.inset(0.12)
                if ra_in.area <= 0.01:
                    continue
                for rb in sb.body_rects:
                    rb_in = rb.inset(0.12)
                    if rb_in.area <= 0.01:
                        continue
                    inter = ra_in.intersection(rb_in)
                    if inter is not None and inter.area >= 0.08:
                        summary.symbol_symbol_overlaps += 1
                        defects.append(
                            Defect(
                                category="symbol_symbol_overlap",
                                severity="hard",
                                message=f"Symbol {sa.ref} body overlaps symbol {sb.ref} body",
                                location=inter.center,
                                bbox=inter,
                                metadata={"sym_a": sa.ref, "sym_b": sb.ref},
                            )
                        )
                        hit = True
                        break
                if hit:
                    break

    # 5. Wire passing through a symbol body interior (excluding 1-pin test points placed directly on wires)
    for w in parsed.wires:
        for sym in non_power_symbols:
            if len(sym.pins) <= 1 and (
                sym.ref.upper().startswith("TP") or "testpoint" in sym.lib_id.lower()
            ):
                continue
            if not w.seg.bbox.intersects(sym.body_bbox):
                continue
            for brect in sym.body_rects:
                if brect.width < 0.8 or brect.height < 0.8:
                    continue
                interior = brect.inset(0.25)
                if interior.width <= 0.1 or interior.height <= 0.1:
                    continue
                if interior.segment_intersects(w.seg):
                    summary.wire_through_symbol += 1
                    defects.append(
                        Defect(
                            category="wire_through_symbol",
                            severity="hard",
                            message=f"Wire passes through body of {sym.ref}",
                            location=interior.center,
                            bbox=brect,
                            aux_segment=w.seg,
                            metadata={"symbol": sym.ref},
                        )
                    )
                    break

    # 6. 4-way wire junctions (bad reviewability: ambiguous crossing vs connection)
    reported_4way: Set[Tuple[int, int]] = set()
    for jp in parsed.junctions:
        rays = 0
        for w in parsed.wires:
            if math.hypot(w.seg.x1 - jp[0], w.seg.y1 - jp[1]) < 0.05 or math.hypot(
                w.seg.x2 - jp[0], w.seg.y2 - jp[1]
            ) < 0.05:
                rays += 1
            elif w.seg.contains_point(jp, tol=0.05, interior_only=True):
                rays += 2
        if rays >= 4:
            q = _quantize(jp)
            if q not in reported_4way:
                reported_4way.add(q)
                summary.four_way_junctions += 1
                defects.append(
                    Defect(
                        category="four_way_junction",
                        severity="hard",
                        message=f"4-way wire junction ({rays} branches) at ({jp[0]:.2f}, {jp[1]:.2f})",
                        location=jp,
                        bbox=Rect(jp[0] - 1.5, jp[1] - 1.5, jp[0] + 1.5, jp[1] + 1.5),
                        metadata={"branch_count": rays},
                    )
                )
    endpoint_degree: Dict[Tuple[int, int], Tuple[Point, int]] = {}
    for w in parsed.wires:
        for p in (w.seg.p1, w.seg.p2):
            q = _quantize(p)
            if q in endpoint_degree:
                endpoint_degree[q] = (endpoint_degree[q][0], endpoint_degree[q][1] + 1)
            else:
                endpoint_degree[q] = (p, 1)
    for q, (pt, deg) in endpoint_degree.items():
        if deg >= 4 and q not in reported_4way:
            reported_4way.add(q)
            summary.four_way_junctions += 1
            defects.append(
                Defect(
                    category="four_way_junction",
                    severity="hard",
                    message=f"4-way wire meeting point ({deg} segments) at ({pt[0]:.2f}, {pt[1]:.2f})",
                    location=pt,
                    bbox=Rect(pt[0] - 1.5, pt[1] - 1.5, pt[0] + 1.5, pt[1] + 1.5),
                    metadata={"branch_count": deg},
                )
            )

    # 7. Power symbol orientation:
    #    - Inverted (GND pointing UP or +V pointing DOWN) -> hard defect
    #    - Sideways (90°/270°, common on dense horizontal IC pin banks) -> soft readability preference
    for sym in parsed.symbols:
        if not sym.is_power or not sym.pins:
            continue
        expected = _classify_power_polarity(sym)
        if expected is None:
            continue
        pin = sym.pins[0]
        dy_body = sym.body_bbox.center[1] - pin.connection_pos[1]
        dx_body = sym.body_bbox.center[0] - pin.connection_pos[0]
        if abs(dy_body) < 0.05 and abs(dx_body) < 0.05:
            dy_body = -pin.outward_dir[1]
            dx_body = -pin.outward_dir[0]

        inverted = False
        sideways = False
        if expected == "down":
            if dy_body < -0.1 and abs(dy_body) >= abs(dx_body) * 0.8:
                inverted = True
            elif not (dy_body > 0.1 and abs(dy_body) >= abs(dx_body) * 0.8):
                sideways = True
        elif expected == "up":
            if dy_body > 0.1 and abs(dy_body) >= abs(dx_body) * 0.8:
                inverted = True
            elif not (dy_body < -0.1 and abs(dy_body) >= abs(dx_body) * 0.8):
                sideways = True

        if inverted:
            summary.power_orientation_violations += 1
            defects.append(
                Defect(
                    category="power_orientation",
                    severity="hard",
                    message=f"Power symbol '{sym.value}' is inverted (should point {expected}, rotation={sym.rotation:.0f}°)",
                    location=sym.pos,
                    bbox=sym.full_bbox.expand(1.0),
                    metadata={"power_net": sym.value, "expected": expected, "rotation": sym.rotation, "mode": "inverted"},
                )
            )
        elif sideways:
            defects.append(
                Defect(
                    category="power_orientation",
                    severity="soft",
                    message=f"Power symbol '{sym.value}' is sideways (preferred: {expected}, rotation={sym.rotation:.0f}°)",
                    location=sym.pos,
                    bbox=sym.full_bbox.expand(0.6),
                    metadata={"power_net": sym.value, "expected": expected, "rotation": sym.rotation, "mode": "sideways"},
                )
            )

    # 8. Detached Ref/Value annotations (> 15mm from symbol bbox)
    text_by_owner: Dict[Tuple[str, str], List[TextBox]] = defaultdict(list)
    for tb in text_boxes:
        if tb.owner_id:
            text_by_owner[(tb.owner_id, tb.owner_kind)].append(tb)

    for sym in non_power_symbols:
        sym_id = sym.uuid or sym.ref
        for prop_name, owner_kind in (("Reference", "symbol_ref"), ("Value", "symbol_value")):
            pinfo = sym.properties.get(prop_name)
            if pinfo is None or pinfo.hidden or not pinfo.value:
                continue
            matched = text_by_owner.get((sym_id, owner_kind))
            if matched:
                dist = min(sym.full_bbox.distance_to_rect(tb.bbox) for tb in matched)
                loc = matched[0].bbox.center
                bbox = matched[0].bbox
            else:
                dist = sym.full_bbox.distance_to_point(pinfo.pos)
                loc = pinfo.pos
                bbox = Rect(pinfo.pos[0] - 2.0, pinfo.pos[1] - 1.0, pinfo.pos[0] + 2.0, pinfo.pos[1] + 1.0)
            if dist > 15.0:
                summary.detached_annotations += 1
                defects.append(
                    Defect(
                        category="detached_annotation",
                        severity="hard",
                        message=f"{prop_name} '{pinfo.value}' of {sym.ref} is {dist:.1f}mm away from symbol",
                        location=loc,
                        bbox=bbox,
                        aux_segment=Segment(loc[0], loc[1], sym.full_bbox.center[0], sym.full_bbox.center[1]),
                        metadata={"symbol": sym.ref, "distance_mm": round(dist, 2)},
                    )
                )

    return summary


def _compute_readability_features(
    parsed: ParsedSchematic,
    text_boxes: List[TextBox],
    text_source: str,
    defects: List[Defect],
    short_label_threshold_mm: float = 45.0,
) -> ReadabilityFeatures:
    """Compute Tier 1B continuous readability and reviewability metrics."""
    non_power_symbols = [s for s in parsed.symbols if not s.is_power]
    power_symbols = [s for s in parsed.symbols if s.is_power]

    feats = ReadabilityFeatures(
        component_count=len(non_power_symbols),
        power_symbol_count=len(power_symbols),
        wire_segment_count=len(parsed.wires),
        net_count=len(parsed.nets),
        label_count=len(parsed.labels),
        text_box_count=len(text_boxes),
        text_source=text_source,
    )

    # 1. Wire vs. label economy (nets not distributed by power symbols, with >=2 component pins)
    wired_conns = 0
    total_conns = 0
    short_label_pairs = 0
    for net in parsed.nets.values():
        if any(p.is_power_symbol for p in net.pins):
            continue
        sig_pins = [p for p in net.pins if not p.is_power_symbol]
        if len(sig_pins) >= 2:
            clusters = {p.wire_cluster_id for p in sig_pins}
            n_pins = len(sig_pins)
            n_clusters = len(clusters)
            total_conns += n_pins - 1
            wired_conns += n_pins - n_clusters

        # Short labeled pairs across distinct physical clusters on the same net
        if len(net.labels) >= 2:
            local_lbls = [l for l in net.labels if l.kind == "local"]
            if len(local_lbls) >= 2 and len(net.wire_cluster_ids) >= 2:
                lbl_clusters: List[Tuple[int, Point, str]] = []
                for lbl in local_lbls:
                    best_cid = -1
                    best_d = float("inf")
                    for pin in net.pins:
                        d = math.hypot(pin.pos[0] - lbl.pos[0], pin.pos[1] - lbl.pos[1])
                        if d < best_d:
                            best_d = d
                            best_cid = pin.wire_cluster_id
                    lbl_clusters.append((best_cid, lbl.pos, lbl.text))

                seen_cluster_pairs: Set[Tuple[int, int]] = set()
                for i in range(len(lbl_clusters)):
                    ci, pi, txt = lbl_clusters[i]
                    for j in range(i + 1, len(lbl_clusters)):
                        cj, pj, _ = lbl_clusters[j]
                        if ci == cj or ci == -1 or cj == -1:
                            continue
                        pair_key = (min(ci, cj), max(ci, cj))
                        if pair_key in seen_cluster_pairs:
                            continue
                        dist = math.hypot(pi[0] - pj[0], pi[1] - pj[1])
                        if dist <= short_label_threshold_mm:
                            seen_cluster_pairs.add(pair_key)
                            short_label_pairs += 1
                            defects.append(
                                Defect(
                                    category="short_labeled_net",
                                    severity="soft",
                                    message=f"Local labels for '{txt}' are only {dist:.1f}mm apart (consider direct wire)",
                                    location=((pi[0] + pj[0]) / 2.0, (pi[1] + pj[1]) / 2.0),
                                    aux_segment=Segment(pi[0], pi[1], pj[0], pj[1]),
                                    metadata={"net": txt, "distance_mm": round(dist, 2)},
                                )
                            )

    feats.wire_vs_label_ratio = (wired_conns / total_conns) if total_conns > 0 else 1.0
    feats.short_labeled_net_pairs = short_label_pairs

    # 2. Wire crossings (proper interior crossings without a junction dot)
    junction_qs = {_quantize(j) for j in parsed.junctions}
    crossings = 0
    n_wires = len(parsed.wires)
    for i in range(n_wires):
        si = parsed.wires[i].seg
        for j in range(i + 1, n_wires):
            sj = parsed.wires[j].seg
            pt = si.proper_crossing(sj)
            if pt is not None:
                is_junc = any(math.hypot(pt[0] - jp[0], pt[1] - jp[1]) < 0.1 for jp in parsed.junctions)
                if not is_junc:
                    crossings += 1
                    defects.append(
                        Defect(
                            category="wire_crossing",
                            severity="soft",
                            message=f"Wire crossing at ({pt[0]:.2f}, {pt[1]:.2f})",
                            location=pt,
                        )
                    )
    feats.wire_crossings = crossings
    wired_net_count = sum(1 for net in parsed.nets.values() if net.wire_indices)
    feats.crossings_per_net = crossings / max(1, wired_net_count)

    # 3. Wire bends, orthogonality, total wire length, and wire/MST ratio
    total_wire_len = 0.0
    non_ortho = 0
    endpoint_segs: Dict[Tuple[int, int], List[Segment]] = defaultdict(list)
    for w in parsed.wires:
        total_wire_len += w.seg.length
        if not w.seg.is_orthogonal:
            non_ortho += 1
        endpoint_segs[_quantize(w.seg.p1)].append(w.seg)
        endpoint_segs[_quantize(w.seg.p2)].append(w.seg)

    pin_qs = {_quantize(p.connection_pos) for s in parsed.symbols for p in s.pins}
    total_bends = 0
    for q, segs in endpoint_segs.items():
        if len(segs) == 2 and q not in junction_qs and q not in pin_qs:
            s1, s2 = segs[0], segs[1]
            v1 = (s1.x2 - s1.x1, s1.y2 - s1.y1)
            v2 = (s2.x2 - s2.x1, s2.y2 - s2.y1)
            l1 = max(s1.length, 1e-6)
            l2 = max(s2.length, 1e-6)
            cross = abs(v1[0] * v2[1] - v1[1] * v2[0]) / (l1 * l2)
            if cross > 0.05:
                total_bends += 1

    feats.total_wire_bends = total_bends
    feats.mean_bends_per_net = total_bends / max(1, wired_net_count)
    feats.total_wire_length_mm = total_wire_len
    feats.non_orthogonal_wires = non_ortho

    # Wire-to-MST length ratio + pin collinearity across physical wire clusters
    mst_total = 0.0
    actual_cluster_wire_total = 0.0
    collinear_pairs = 0
    total_wired_pairs = 0

    for net in parsed.nets.values():
        if not net.wire_indices:
            continue
        pins_by_cluster: Dict[int, List[Point]] = defaultdict(list)
        for p in net.pins:
            pins_by_cluster[p.wire_cluster_id].append(p.pos)
        for sp in net.sheet_pins:
            if len(net.wire_cluster_ids) == 1:
                pins_by_cluster[net.wire_cluster_ids[0]].append(sp.pos)

        net_mst = 0.0
        for pts in pins_by_cluster.values():
            uniq = list({_quantize(p): p for p in pts}.values())
            if len(uniq) >= 2:
                net_mst += _mst_length(uniq)
                if len(uniq) == 2:
                    total_wired_pairs += 1
                    if abs(uniq[0][0] - uniq[1][0]) < 0.1 or abs(uniq[0][1] - uniq[1][1]) < 0.1:
                        collinear_pairs += 1
                else:
                    for idx_a, pa in enumerate(uniq):
                        nearest = min(
                            (pb for idx_b, pb in enumerate(uniq) if idx_b != idx_a),
                            key=lambda pb: math.hypot(pb[0] - pa[0], pb[1] - pa[1]),
                        )
                        total_wired_pairs += 1
                        if abs(pa[0] - nearest[0]) < 0.1 or abs(pa[1] - nearest[1]) < 0.1:
                            collinear_pairs += 1

        if net_mst > 0.5:
            net_wire_len = sum(parsed.wires[i].seg.length for i in net.wire_indices)
            mst_total += net_mst
            actual_cluster_wire_total += net_wire_len

    feats.wire_mst_ratio = (
        max(1.0, actual_cluster_wire_total / mst_total) if mst_total > 0.5 else 1.0
    )
    if total_wired_pairs > 0:
        feats.pin_collinearity_ratio = collinear_pairs / total_wired_pairs
    elif total_conns > 0:
        # Anti-Goodhart: do not award 1.0 collinearity when zero local connections are wired
        feats.pin_collinearity_ratio = 0.0
    else:
        feats.pin_collinearity_ratio = 1.0

    # 4. Left-to-right signal flow
    flow_ok = 0
    flow_total = 0
    for net in parsed.nets.values():
        if net.is_power:
            continue
        sources = [
            p for p in net.pins if not p.is_power_symbol and p.electrical_type in ("output", "power_out")
        ]
        sinks = [
            p for p in net.pins if not p.is_power_symbol and p.electrical_type in ("input", "power_in")
        ]
        for src in sources:
            for snk in sinks:
                if src.symbol_uuid == snk.symbol_uuid:
                    continue
                flow_total += 1
                if snk.pos[0] >= src.pos[0] - 0.5:
                    flow_ok += 1
    feats.directed_flow_edges = flow_total
    feats.left_to_right_signal_flow = (flow_ok / flow_total) if flow_total > 0 else 1.0

    # 5. Passive orientation convention (shunt/pull-up/decoupling vertical; series horizontal)
    pin_net_is_power: Dict[Tuple[str, str], bool] = {}
    for net in parsed.nets.values():
        for p in net.pins:
            pin_net_is_power[(p.symbol_uuid, p.pin_number)] = net.is_power

    passive_checked = 0
    passive_ok = 0
    for sym in non_power_symbols:
        if len(sym.pins) != 2:
            continue
        ref_upper = sym.ref.upper()
        if not any(ref_upper.startswith(pref) and len(ref_upper) > len(pref) and ref_upper[len(pref)].isdigit() for pref in PASSIVE_PREFIXES):
            continue
        p1, p2 = sym.pins[0], sym.pins[1]
        dx = abs(p1.connection_pos[0] - p2.connection_pos[0])
        dy = abs(p1.connection_pos[1] - p2.connection_pos[1])
        is_horiz = dx > dy
        is_vert = dy > dx
        n1_pwr = pin_net_is_power.get((sym.uuid, p1.number), False)
        n2_pwr = pin_net_is_power.get((sym.uuid, p2.number), False)
        if n1_pwr or n2_pwr:
            passive_checked += 1
            if is_vert:
                passive_ok += 1
        else:
            passive_checked += 1
            if is_horiz:
                passive_ok += 1
    feats.passive_orientation_score = (passive_ok / passive_checked) if passive_checked > 0 else 1.0

    # 5b. Power orientation score (fraction of polar power symbols upright/downward vs sideways/inverted)
    pwr_checked = 0
    pwr_strict_ok = 0
    for sym in power_symbols:
        if not sym.pins:
            continue
        expected = _classify_power_polarity(sym)
        if expected is None:
            continue
        pwr_checked += 1
        pin = sym.pins[0]
        dy_body = sym.body_bbox.center[1] - pin.connection_pos[1]
        dx_body = sym.body_bbox.center[0] - pin.connection_pos[0]
        if abs(dy_body) < 0.05 and abs(dx_body) < 0.05:
            dy_body = -pin.outward_dir[1]
            dx_body = -pin.outward_dir[0]
        if expected == "down" and dy_body > 0.1 and abs(dy_body) >= abs(dx_body) * 0.8:
            pwr_strict_ok += 1
        elif expected == "up" and dy_body < -0.1 and abs(dy_body) >= abs(dx_body) * 0.8:
            pwr_strict_ok += 1
    feats.power_orientation_score = (pwr_strict_ok / pwr_checked) if pwr_checked > 0 else 1.0

    # 6. Spatial locality (net spans)
    spans: List[float] = []
    sheet_diag = math.hypot(parsed.usable_frame.width, parsed.usable_frame.height)
    for net in parsed.nets.values():
        if net.is_power:
            continue
        pts = [p.pos for p in net.pins if not p.is_power_symbol] + [sp.pos for sp in net.sheet_pins]
        if len(pts) >= 2:
            r = Rect.from_points(pts)
            spans.append(math.hypot(r.width, r.height))
    if spans:
        spans_sorted = sorted(spans)
        feats.median_net_span_mm = statistics.median(spans_sorted)
        p90_idx = min(len(spans_sorted) - 1, int(math.ceil(0.9 * len(spans_sorted))) - 1)
        feats.p90_net_span_mm = spans_sorted[p90_idx]
        feats.normalized_net_span = feats.median_net_span_mm / max(sheet_diag, 1.0)

    # 7. Density & frame utilization
    usable_area = max(parsed.usable_frame.area - parsed.title_block_rect.area, 1.0)
    sum_sym_area = sum(s.full_bbox.area for s in non_power_symbols)
    feats.bbox_fill_ratio = sum_sym_area / usable_area

    all_rects: List[Rect] = [s.full_bbox for s in parsed.symbols] + [w.seg.bbox for w in parsed.wires] + [sh.bbox for sh in parsed.sheets]
    if all_rects:
        env = all_rects[0]
        for r in all_rects[1:]:
            env = env.union(r)
        feats.occupied_envelope_ratio = env.area / usable_area

    # 8. Component alignment (share X or Y rail with at least one other component)
    if len(non_power_symbols) >= 2:
        aligned = 0
        for i, sa in enumerate(non_power_symbols):
            for j, sb in enumerate(non_power_symbols):
                if i == j:
                    continue
                if abs(sa.pos[0] - sb.pos[0]) <= 0.5 or abs(sa.pos[1] - sb.pos[1]) <= 0.5:
                    aligned += 1
                    break
        feats.component_alignment_score = aligned / len(non_power_symbols)
    else:
        feats.component_alignment_score = 1.0

    return feats


def _compute_lexicographic_score(
    tier0: Tier0Result,
    hard: HardDefectSummary,
    feats: ReadabilityFeatures,
    bands: ReadabilityBands,
) -> LexicographicScore:
    """Compute interpretable subscores [0, 100] and tiered hill-climbing score."""
    # Wiring economy: reward direct local wires, penalize short label pairs
    wire_ratio_sc = bands.wire_vs_label_ratio.score(feats.wire_vs_label_ratio)
    short_lbl_penalty = min(40.0, feats.short_labeled_net_pairs * 8.0)
    wiring_economy = max(0.0, wire_ratio_sc - short_lbl_penalty)

    # Wire simplicity (anti-Goodhart: deleting all wires cannot earn 100/100)
    cross_sc = bands.crossings_per_net.score(feats.crossings_per_net)
    bends_sc = bands.mean_bends_per_net.score(feats.mean_bends_per_net)
    mst_sc = bands.wire_mst_ratio.score(feats.wire_mst_ratio)
    non_ortho_pen = min(30.0, feats.non_orthogonal_wires * 5.0)
    wire_simplicity = max(0.0, (0.40 * cross_sc + 0.30 * bends_sc + 0.30 * mst_sc) - non_ortho_pen)
    if feats.wire_segment_count == 0 and feats.wire_vs_label_ratio < 1.0:
        wire_simplicity *= feats.wire_vs_label_ratio

    # Signal, passive & power flow
    flow_sc = bands.left_to_right_flow.score(feats.left_to_right_signal_flow)
    passive_sc = bands.passive_orientation.score(feats.passive_orientation_score)
    pwr_sc = bands.power_orientation.score(feats.power_orientation_score)
    signal_flow = 0.45 * flow_sc + 0.35 * passive_sc + 0.20 * pwr_sc

    # Spatial locality
    locality = bands.normalized_net_span.score(feats.normalized_net_span)

    # Alignment & rhythm
    collin_sc = bands.pin_collinearity.score(feats.pin_collinearity_ratio)
    align_sc = bands.component_alignment.score(feats.component_alignment_score)
    alignment = 0.55 * collin_sc + 0.45 * align_sc

    # Layout density
    layout_density = bands.occupied_envelope_ratio.score(feats.occupied_envelope_ratio)

    subscores = {
        "wiring_economy": wiring_economy,
        "wire_simplicity": wire_simplicity,
        "signal_flow": signal_flow,
        "locality": locality,
        "alignment": alignment,
        "layout_density": layout_density,
    }

    # Phase 1 balanced weights (Phase 2 will replace with Bradley-Terry fitted weights)
    weights = {
        "wiring_economy": 0.25,
        "wire_simplicity": 0.22,
        "signal_flow": 0.16,
        "locality": 0.14,
        "alignment": 0.13,
        "layout_density": 0.10,
    }
    readability_score = sum(subscores[k] * w for k, w in weights.items())

    return LexicographicScore(
        tier0_pass=tier0.passed,
        hard_defect_count=hard.total,
        readability_score=readability_score,
        subscores=subscores,
    )


def evaluate_parsed_schematic(
    parsed: ParsedSchematic,
    *,
    run_erc_check: bool = True,
    use_svg: bool = True,
    bands: Optional[ReadabilityBands] = None,
    kicad_cli: Optional[str] = None,
) -> SchematicEvalReport:
    """Evaluate an already-parsed schematic model."""
    if bands is not None:
        active_bands = bands
    else:
        from .calibration import load_default_bands

        active_bands = load_default_bands()

    text_boxes, text_source = extract_text_boxes(parsed, use_svg=use_svg, kicad_cli=kicad_cli)

    defects: List[Defect] = []
    tier0 = _check_tier0(parsed, text_boxes, defects, run_erc_check=run_erc_check)
    hard = _check_hard_defects(parsed, text_boxes, defects)
    features = _compute_readability_features(
        parsed,
        text_boxes,
        text_source,
        defects,
        short_label_threshold_mm=active_bands.short_label_threshold_mm,
    )
    score = _compute_lexicographic_score(tier0, hard, features, active_bands)

    return SchematicEvalReport(
        schematic_path=str(parsed.path),
        page_size_mm=(parsed.page_width, parsed.page_height),
        tier0=tier0,
        hard_defects=hard,
        features=features,
        score=score,
        defects=defects,
    )


def evaluate_schematic(
    schematic_path: Path | str,
    *,
    run_erc_check: bool = True,
    use_svg: bool = True,
    bands: Optional[ReadabilityBands] = None,
    kicad_cli: Optional[str] = None,
) -> SchematicEvalReport:
    """Evaluate a KiCad .kicad_sch file for readability and reviewability."""
    path = Path(schematic_path).resolve()
    parsed = parse_schematic(path)
    return evaluate_parsed_schematic(
        parsed,
        run_erc_check=run_erc_check,
        use_svg=use_svg,
        bands=bands,
        kicad_cli=kicad_cli,
    )
