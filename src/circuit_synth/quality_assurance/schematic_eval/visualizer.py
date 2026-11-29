"""Generate diagnostic annotated SVGs highlighting schematic readability defects."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Dict, Optional, Tuple

from .models import Defect, SchematicEvalReport
from .svg_extractor import export_schematic_svg

# Category -> (stroke_color, fill_color, short_label)
CATEGORY_STYLE: Dict[str, Tuple[str, str, str]] = {
    "erc_error": ("#DC2626", "#FEE2E2", "ERC"),
    "out_of_frame": ("#B91C1C", "#FEE2E2", "FRAME"),
    "off_grid": ("#D97706", "#FEF3C7", "GRID"),
    "text_text_overlap": ("#E11D48", "#FFE4E6", "TXT-TXT"),
    "text_wire_overlap": ("#E11D48", "#FFE4E6", "TXT-WIRE"),
    "text_symbol_overlap": ("#E11D48", "#FFE4E6", "TXT-SYM"),
    "symbol_symbol_overlap": ("#BE123C", "#FFE4E6", "SYM-SYM"),
    "wire_through_symbol": ("#C2410C", "#FFEDD5", "WIRE-SYM"),
    "four_way_junction": ("#EA580C", "#FFEDD5", "4-WAY"),
    "power_orientation": ("#7C3AED", "#EDE9FE", "PWR-DIR"),
    "detached_annotation": ("#D97706", "#FEF3C7", "DETACH"),
    "short_labeled_net": ("#2563EB", "#DBEAFE", "SHORT-LBL"),
    "wire_crossing": ("#0891B2", "#CFFAFE", "CROSS"),
}


def _render_defect_svg(defect: Defect) -> str:
    stroke, fill, tag = CATEGORY_STYLE.get(
        defect.category, ("#64748B", "#F1F5F9", defect.category.upper()[:8])
    )
    parts = []
    title = html.escape(defect.message)
    is_soft = defect.severity == "soft"

    if defect.bbox is not None:
        r = defect.bbox.expand(0.35)
        dash = ' stroke-dasharray="1.2,0.8"' if is_soft else ""
        parts.append(
            f'<rect x="{r.x1:.3f}" y="{r.y1:.3f}" width="{r.width:.3f}" height="{r.height:.3f}" '
            f'fill="{fill}" fill-opacity="0.38" stroke="{stroke}" stroke-width="0.35"{dash}>'
            f"<title>{title}</title></rect>"
        )
        # Small tag badge above box
        parts.append(
            f'<text x="{r.x1:.3f}" y="{max(2.0, r.y1 - 0.45):.3f}" '
            f'font-family="monospace" font-size="1.6" font-weight="bold" fill="{stroke}">'
            f"{html.escape(tag)}</text>"
        )

    if defect.aux_segment is not None:
        s = defect.aux_segment
        dash = ' stroke-dasharray="1.5,1.0"' if defect.category in ("short_labeled_net", "detached_annotation") else ""
        parts.append(
            f'<line x1="{s.x1:.3f}" y1="{s.y1:.3f}" x2="{s.x2:.3f}" y2="{s.y2:.3f}" '
            f'stroke="{stroke}" stroke-width="0.45" stroke-opacity="0.85"{dash}>'
            f"<title>{title}</title></line>"
        )

    if defect.location is not None and defect.bbox is None:
        lx, ly = defect.location
        rad = 1.1 if is_soft else 1.7
        parts.append(
            f'<circle cx="{lx:.3f}" cy="{ly:.3f}" r="{rad:.2f}" '
            f'fill="{fill}" fill-opacity="0.55" stroke="{stroke}" stroke-width="0.35">'
            f"<title>{title}</title></circle>"
        )

    return "\n".join(parts)


def _render_hud_card(report: SchematicEvalReport) -> str:
    """Render compact scorecard HUD in top-left corner of the drawing frame."""
    t0_color = "#15803D" if report.tier0.passed else "#DC2626"
    t0_text = "PASS" if report.tier0.passed else "FAIL"
    hard_color = "#15803D" if report.hard_defects.total == 0 else "#E11D48"

    lines = [
        ("Schematic Eval (Phase 1)", "#0F172A", True),
        (
            f"Tier 0: {t0_text} (ERC err={report.tier0.erc_errors}, OOF={report.tier0.out_of_frame_count}, OffGrid={report.tier0.off_grid_count})",
            t0_color,
            True,
        ),
        (
            f"Hard Defects: {report.hard_defects.total}  |  Readability: {report.score.readability_score:.1f}/100",
            hard_color,
            True,
        ),
        (
            f"Overlaps: txt-txt={report.hard_defects.text_text_overlaps} txt-wire={report.hard_defects.text_wire_overlaps} "
            f"txt-sym={report.hard_defects.text_symbol_overlaps} sym-sym={report.hard_defects.symbol_symbol_overlaps}",
            "#334155",
            False,
        ),
        (
            f"Wire-sym={report.hard_defects.wire_through_symbol}  4-way={report.hard_defects.four_way_junctions}  "
            f"PwrDir={report.hard_defects.power_orientation_violations}  Detach={report.hard_defects.detached_annotations}",
            "#334155",
            False,
        ),
        (
            f"WireRatio={report.features.wire_vs_label_ratio:.2f}  Cross={report.features.wire_crossings}  "
            f"Bends/net={report.features.mean_bends_per_net:.1f}  MST={report.features.wire_mst_ratio:.2f}  "
            f"Flow={report.features.left_to_right_signal_flow:.2f}",
            "#334155",
            False,
        ),
    ]

    x0, y0 = 14.0, 14.0
    line_h = 2.6
    box_w = 104.0
    box_h = 3.0 + len(lines) * line_h + 1.5

    els = [
        f'<rect x="{x0:.2f}" y="{y0:.2f}" width="{box_w:.2f}" height="{box_h:.2f}" rx="1.2" '
        f'fill="#FFFFFF" fill-opacity="0.90" stroke="#334155" stroke-width="0.3"/>'
    ]
    for idx, (txt, col, bold) in enumerate(lines):
        weight = "bold" if bold else "normal"
        fsize = "2.1" if idx == 0 else "1.75"
        ty = y0 + 3.2 + idx * line_h
        els.append(
            f'<text x="{x0 + 2.0:.2f}" y="{ty:.2f}" font-family="monospace" '
            f'font-size="{fsize}" font-weight="{weight}" fill="{col}">{html.escape(txt)}</text>'
        )
    return "\n".join(els)


def render_diagnostic_svg(
    report: SchematicEvalReport,
    output_svg: Optional[Path | str] = None,
    *,
    include_soft: bool = True,
    kicad_cli: Optional[str] = None,
) -> Optional[str]:
    """Export KiCad SVG for the schematic and inject a diagnostic overlay layer."""
    sch_path = Path(report.schematic_path)
    base_svg = export_schematic_svg(
        sch_path, exclude_drawing_sheet=False, kicad_cli=kicad_cli
    )
    if base_svg is None:
        return None

    overlay_parts = ['<g id="schematic-eval-overlay">']
    for defect in report.defects:
        if not include_soft and defect.severity == "soft":
            continue
        overlay_parts.append(_render_defect_svg(defect))
    overlay_parts.append(_render_hud_card(report))
    overlay_parts.append("</g>")
    overlay = "\n".join(overlay_parts)

    closing_idx = base_svg.rfind("</svg>")
    if closing_idx == -1:
        annotated = base_svg + "\n" + overlay
    else:
        annotated = base_svg[:closing_idx] + "\n" + overlay + "\n" + base_svg[closing_idx:]

    if output_svg is not None:
        out_path = Path(output_svg)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(annotated, encoding="utf-8")

    return annotated
