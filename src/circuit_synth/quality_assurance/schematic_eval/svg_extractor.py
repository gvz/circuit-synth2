"""Extract exact rendered text geometry from KiCad's SVG export."""

from __future__ import annotations

import logging
import math
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Optional, Tuple

from .models import ParsedSchematic, Point, Rect, TextBox

logger = logging.getLogger(__name__)

_SVG_NS = {"svg": "http://www.w3.org/2000/svg"}
_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_STROKE_COLOR_RE = re.compile(r"stroke:\s*(#[0-9A-Fa-f]{3,8})")
_OVERBAR_RE = re.compile(r"~\{([^}]*)\}")


def find_kicad_cli() -> Optional[str]:
    """Locate kicad-cli executable on the system."""
    try:
        from ...core.kicad_validator import get_kicad_paths

        paths = get_kicad_paths()
        cli = paths.get("kicad-cli")
        if cli:
            return str(cli)
    except Exception:
        pass
    return shutil.which("kicad-cli")


def _normalize_text(s: str) -> str:
    """Normalize KiCad overbar/formatting markers for matching."""
    s = _OVERBAR_RE.sub(r"\1", s)
    return s.strip()


def _parse_path_bbox(d_attr: str) -> Optional[Rect]:
    """Extract axis-aligned bounding box from an SVG path 'd' attribute (M/L/H/V/C/Q)."""
    if not d_attr:
        return None
    # KiCad stroked-text emits M x y L x y (and occasionally relative/curve coords).
    # Tokenize commands and numbers to handle absolute/relative moves cleanly.
    tokens = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d_attr)
    xs: List[float] = []
    ys: List[float] = []
    cmd = ""
    cx, cy = 0.0, 0.0
    i = 0
    n = len(tokens)

    def _next_float() -> float:
        nonlocal i
        v = float(tokens[i])
        i += 1
        return v

    while i < n:
        tok = tokens[i]
        if tok.isalpha():
            cmd = tok
            i += 1
            if cmd in ("Z", "z"):
                continue
            continue

        if cmd in ("M", "L", "T"):
            if i + 1 >= n:
                break
            cx, cy = _next_float(), _next_float()
            xs.append(cx)
            ys.append(cy)
            if cmd == "M":
                cmd = "L"
        elif cmd in ("m", "l", "t"):
            if i + 1 >= n:
                break
            cx += _next_float()
            cy += _next_float()
            xs.append(cx)
            ys.append(cy)
            if cmd == "m":
                cmd = "l"
        elif cmd == "H":
            cx = _next_float()
            xs.append(cx)
            ys.append(cy)
        elif cmd == "h":
            cx += _next_float()
            xs.append(cx)
            ys.append(cy)
        elif cmd == "V":
            cy = _next_float()
            xs.append(cx)
            ys.append(cy)
        elif cmd == "v":
            cy += _next_float()
            xs.append(cx)
            ys.append(cy)
        elif cmd == "C":
            if i + 5 >= n:
                break
            for _ in range(3):
                px, py = _next_float(), _next_float()
                xs.append(px)
                ys.append(py)
            cx, cy = xs[-1], ys[-1]
        elif cmd == "c":
            if i + 5 >= n:
                break
            ox, oy = cx, cy
            for _ in range(3):
                px, py = ox + _next_float(), oy + _next_float()
                xs.append(px)
                ys.append(py)
            cx, cy = xs[-1], ys[-1]
        elif cmd in ("Q", "S"):
            if i + 3 >= n:
                break
            for _ in range(2):
                px, py = _next_float(), _next_float()
                xs.append(px)
                ys.append(py)
            cx, cy = xs[-1], ys[-1]
        elif cmd in ("q", "s"):
            if i + 3 >= n:
                break
            ox, oy = cx, cy
            for _ in range(2):
                px, py = ox + _next_float(), oy + _next_float()
                xs.append(px)
                ys.append(py)
            cx, cy = xs[-1], ys[-1]
        elif cmd == "A":
            if i + 6 >= n:
                break
            _next_float()  # rx
            _next_float()  # ry
            _next_float()  # rot
            _next_float()  # large-arc
            _next_float()  # sweep
            cx, cy = _next_float(), _next_float()
            xs.append(cx)
            ys.append(cy)
        elif cmd == "a":
            if i + 6 >= n:
                break
            _next_float()
            _next_float()
            _next_float()
            _next_float()
            _next_float()
            cx += _next_float()
            cy += _next_float()
            xs.append(cx)
            ys.append(cy)
        else:
            i += 1

    if not xs:
        return None
    return Rect(min(xs), min(ys), max(xs), max(ys))


def export_schematic_svg(
    schematic_path: Path,
    exclude_drawing_sheet: bool = True,
    kicad_cli: Optional[str] = None,
) -> Optional[str]:
    """Run ``kicad-cli sch export svg`` for page 1 and return SVG XML text."""
    cli = kicad_cli or find_kicad_cli()
    if not cli:
        return None

    with tempfile.TemporaryDirectory(prefix="cs_eval_svg_") as tmpdir:
        cmd = [
            cli,
            "sch",
            "export",
            "svg",
            "--pages",
            "1",
            "-o",
            tmpdir,
        ]
        if exclude_drawing_sheet:
            cmd.append("--exclude-drawing-sheet")
        cmd.append(str(schematic_path))

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except Exception as exc:
            logger.warning("kicad-cli SVG export failed: %s", exc)
            return None

        if proc.returncode != 0:
            logger.warning("kicad-cli SVG export returned %d: %s", proc.returncode, proc.stderr.strip())
            return None

        # KiCad names the output <stem>.svg (or first svg in tmpdir)
        expected = Path(tmpdir) / f"{schematic_path.stem}.svg"
        if expected.exists():
            return expected.read_text(encoding="utf-8")
        svgs = sorted(Path(tmpdir).glob("*.svg"))
        if svgs:
            return svgs[0].read_text(encoding="utf-8")
        return None


def parse_svg_stroked_texts(svg_xml: str) -> List[TextBox]:
    """Extract every <g class='stroked-text'> bounding box from a KiCad SVG."""
    root = ET.fromstring(svg_xml)
    parent_map = {child: parent for parent in root.iter() for child in parent}

    boxes: List[TextBox] = []
    seen_exact: set[tuple[str, int, int, int, int, str]] = set()
    for g in root.findall(".//svg:g[@class='stroked-text']", _SVG_NS):
        desc_el = g.find("svg:desc", _SVG_NS)
        text = desc_el.text if (desc_el is not None and desc_el.text) else ""

        bbox: Optional[Rect] = None
        for path_el in g.findall("svg:path", _SVG_NS):
            pb = _parse_path_bbox(path_el.attrib.get("d", ""))
            if pb is not None:
                bbox = pb if bbox is None else bbox.union(pb)

        if bbox is None or (bbox.width < 1e-4 and bbox.height < 1e-4):
            continue

        # Slight half-stroke expansion (~0.076mm for KiCad's 0.1524mm default stroke)
        bbox = bbox.expand(0.076)

        color = ""
        par = parent_map.get(g)
        if par is not None:
            m = _STROKE_COLOR_RE.search(par.attrib.get("style", ""))
            if m:
                color = m.group(1).upper()

        # KiCad 10 plots stroked text in multiple passes at identical coordinates;
        # deduplicate byte-identical passes (within 0.01mm) while keeping distinct overlaps.
        dedup_key = (
            text,
            int(round(bbox.x1 * 100)),
            int(round(bbox.y1 * 100)),
            int(round(bbox.x2 * 100)),
            int(round(bbox.y2 * 100)),
            color,
        )
        if dedup_key in seen_exact:
            continue
        seen_exact.add(dedup_key)

        boxes.append(TextBox(text=text, bbox=bbox, color=color, source="svg"))

    return boxes


def _build_owner_candidates(
    parsed: ParsedSchematic,
) -> List[Tuple[str, str, str, Point, Optional[Rect]]]:
    """Build (normalized_text, owner_kind, owner_id, anchor_point, optional_owner_bbox)."""
    candidates: List[Tuple[str, str, str, Point, Optional[Rect]]] = []

    for sym in parsed.symbols:
        sym_id = sym.uuid or sym.ref
        if sym.is_power:
            val_prop = sym.properties.get("Value")
            if val_prop and not val_prop.hidden and val_prop.value:
                candidates.append(
                    (_normalize_text(val_prop.value), "power_name", sym_id, val_prop.pos, sym.full_bbox)
                )
            elif sym.value:
                candidates.append(
                    (_normalize_text(sym.value), "power_name", sym_id, sym.pos, sym.full_bbox)
                )
        else:
            for pname, pinfo in sym.properties.items():
                if pinfo.hidden or not pinfo.value:
                    continue
                if pname == "Reference":
                    kind = "symbol_ref"
                elif pname == "Value":
                    kind = "symbol_value"
                else:
                    kind = "symbol_prop"
                for line in pinfo.value.splitlines():
                    nl = _normalize_text(line)
                    if nl:
                        candidates.append((nl, kind, sym_id, pinfo.pos, sym.full_bbox))

        for pin in sym.pins:
            if pin.hidden:
                continue
            mid = (
                (pin.connection_pos[0] + pin.body_pos[0]) / 2.0,
                (pin.connection_pos[1] + pin.body_pos[1]) / 2.0,
            )
            if pin.number:
                candidates.append(
                    (_normalize_text(pin.number), "pin_number", sym_id, mid, sym.full_bbox)
                )
            if pin.name and pin.name != "~":
                candidates.append(
                    (_normalize_text(pin.name), "pin_name", sym_id, pin.body_pos, sym.body_bbox)
                )

        for itxt, ipos in sym.internal_texts:
            for line in itxt.splitlines():
                nl = _normalize_text(line)
                if nl:
                    candidates.append((nl, "symbol_internal_text", sym_id, ipos, sym.body_bbox))

    for lbl in parsed.labels:
        lbl_id = lbl.uuid or f"{lbl.kind}:{lbl.text}:{lbl.pos[0]:.2f},{lbl.pos[1]:.2f}"
        kind = f"{lbl.kind}_label"
        candidates.append((_normalize_text(lbl.text), kind, lbl_id, lbl.pos, None))

    for sh in parsed.sheets:
        sh_id = sh.uuid or sh.name
        if sh.name:
            candidates.append(
                (_normalize_text(sh.name), "sheet_text", sh_id, (sh.bbox.x1, sh.bbox.y1), sh.bbox)
            )
        if sh.filename:
            candidates.append(
                (
                    _normalize_text(f"File: {sh.filename}"),
                    "sheet_text",
                    sh_id,
                    (sh.bbox.x1, sh.bbox.y2),
                    sh.bbox,
                )
            )
            candidates.append(
                (_normalize_text(sh.filename), "sheet_text", sh_id, (sh.bbox.x1, sh.bbox.y2), sh.bbox)
            )
        for sp in sh.pins:
            candidates.append((_normalize_text(sp.name), "sheet_pin", sh_id, sp.pos, sh.bbox))

    for idx, (ftext, fpos, _) in enumerate(parsed.free_texts):
        ft_id = f"free_text_{idx}"
        for line in ftext.splitlines():
            nl = _normalize_text(line)
            if nl:
                candidates.append((nl, "free_text", ft_id, fpos, None))

    return candidates


def attach_text_owners(boxes: List[TextBox], parsed: ParsedSchematic) -> List[TextBox]:
    """Associate each rendered SVG TextBox with its semantic owner in ParsedSchematic."""
    candidates = _build_owner_candidates(parsed)
    by_text: dict[str, List[Tuple[str, str, Point, Optional[Rect]]]] = {}
    for norm_txt, kind, oid, anchor, obbox in candidates:
        by_text.setdefault(norm_txt, []).append((kind, oid, anchor, obbox))

    for tb in boxes:
        norm = _normalize_text(tb.text)
        matches = by_text.get(norm)
        if not matches:
            continue
        best_dist = float("inf")
        best_kind = "unknown"
        best_oid = ""
        for kind, oid, anchor, _ in matches:
            # Color tie-break bonus matching KiCad default theme
            dist = tb.bbox.distance_to_point(anchor)
            if tb.color == "#A90000" and kind in ("pin_number", "global_label"):
                dist *= 0.5
            elif tb.color == "#725600" and kind in ("hierarchical_label", "sheet_text"):
                dist *= 0.5
            elif tb.color == "#006464" and kind in (
                "symbol_ref",
                "symbol_value",
                "symbol_prop",
                "pin_name",
                "power_name",
                "sheet_pin",
            ):
                dist *= 0.8
            if dist < best_dist:
                best_dist = dist
                best_kind = kind
                best_oid = oid

        # Only accept reasonably proximate semantic match (< 25mm)
        if best_dist <= 25.0:
            tb.owner_kind = best_kind
            tb.owner_id = best_oid

    return boxes


def estimate_text_boxes(parsed: ParsedSchematic) -> List[TextBox]:
    """Fallback heuristic text box estimator when kicad-cli SVG export is disabled/unavailable."""
    boxes: List[TextBox] = []

    def _approx_rect(
        text: str,
        pos: Point,
        rot: float,
        font_size: float,
        justify_h: str = "center",
        justify_v: str = "center",
    ) -> Rect:
        lines = text.splitlines() or [text]
        max_chars = max(1, max(len(line) for line in lines))
        w = max_chars * font_size * 0.72
        h = len(lines) * font_size * 1.15
        if int(round(rot)) % 180 == 90:
            # Vertical text reads bottom-to-top: horizontal justify maps along -Y, vertical along +X
            if justify_h == "left":
                y1, y2 = pos[1] - w, pos[1]
            elif justify_h == "right":
                y1, y2 = pos[1], pos[1] + w
            else:
                y1, y2 = pos[1] - w / 2.0, pos[1] + w / 2.0
            if justify_v == "top":
                x1, x2 = pos[0], pos[0] + h
            elif justify_v == "bottom":
                x1, x2 = pos[0] - h, pos[0]
            else:
                x1, x2 = pos[0] - h / 2.0, pos[0] + h / 2.0
            return Rect(x1, y1, x2, y2)

        if justify_h == "left":
            x1, x2 = pos[0], pos[0] + w
        elif justify_h == "right":
            x1, x2 = pos[0] - w, pos[0]
        else:
            x1, x2 = pos[0] - w / 2.0, pos[0] + w / 2.0
        if justify_v == "top":
            y1, y2 = pos[1], pos[1] + h
        elif justify_v == "bottom":
            y1, y2 = pos[1] - h, pos[1]
        else:
            y1, y2 = pos[1] - h / 2.0, pos[1] + h / 2.0
        return Rect(x1, y1, x2, y2)

    for sym in parsed.symbols:
        sym_id = sym.uuid or sym.ref
        for pname, pinfo in sym.properties.items():
            if pinfo.hidden or not pinfo.value:
                continue
            if sym.is_power and pname == "Reference":
                continue
            kind = (
                "power_name"
                if sym.is_power
                else ("symbol_ref" if pname == "Reference" else "symbol_value" if pname == "Value" else "symbol_prop")
            )
            boxes.append(
                TextBox(
                    text=pinfo.value,
                    bbox=_approx_rect(
                        pinfo.value,
                        pinfo.pos,
                        pinfo.rotation,
                        pinfo.font_size,
                        justify_h=pinfo.justify_h,
                        justify_v=pinfo.justify_v,
                    ),
                    owner_kind=kind,
                    owner_id=sym_id,
                    source="estimated",
                )
            )

    for lbl in parsed.labels:
        lbl_id = lbl.uuid or f"{lbl.kind}:{lbl.text}:{lbl.pos[0]:.2f},{lbl.pos[1]:.2f}"
        w = max(1, len(lbl.text)) * lbl.font_size * 0.78
        h = lbl.font_size * 1.15
        angle = int(round(lbl.rotation)) % 360
        if angle == 0:
            rect = Rect(lbl.pos[0], lbl.pos[1] - h - 0.3, lbl.pos[0] + w, lbl.pos[1] - 0.3)
        elif angle == 180:
            rect = Rect(lbl.pos[0] - w, lbl.pos[1] - h - 0.3, lbl.pos[0], lbl.pos[1] - 0.3)
        elif angle == 90:
            rect = Rect(lbl.pos[0] - h - 0.3, lbl.pos[1] - w, lbl.pos[0] - 0.3, lbl.pos[1])
        else:
            rect = Rect(lbl.pos[0] - h - 0.3, lbl.pos[1], lbl.pos[0] - 0.3, lbl.pos[1] + w)
        boxes.append(
            TextBox(
                text=lbl.text,
                bbox=rect,
                owner_kind=f"{lbl.kind}_label",
                owner_id=lbl_id,
                source="estimated",
            )
        )

    return boxes


def extract_text_boxes(
    parsed: ParsedSchematic,
    use_svg: bool = True,
    kicad_cli: Optional[str] = None,
) -> Tuple[List[TextBox], str]:
    """Extract rendered text boxes (via KiCad SVG when available, else fallback estimate)."""
    if use_svg:
        svg_xml = export_schematic_svg(
            parsed.path, exclude_drawing_sheet=True, kicad_cli=kicad_cli
        )
        if svg_xml is not None:
            boxes = parse_svg_stroked_texts(svg_xml)
            attach_text_owners(boxes, parsed)
            return (boxes, "svg")
    return (estimate_text_boxes(parsed), "estimated")
