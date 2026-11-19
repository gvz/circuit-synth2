"""KiCad netlist oracle: compare KiCad's own netlist export to the Python netlist."""

import json
import math
import os
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, FrozenSet, List, Set, Tuple

PinPartition = Set[FrozenSet[Tuple[str, str]]]


@dataclass
class GeneratedProject:
    """Paths produced by one generate_kicad_project() run."""

    project_dir: Path
    root_sch: Path
    json_path: Path
    sheets: List[Path]


def _drop_small(groups: Dict[str, Set[Tuple[str, str]]]) -> PinPartition:
    return {frozenset(g) for g in groups.values() if len(g) >= 2}


def kicad_pin_partition(root_sch: Path) -> PinPartition:
    """Export KiCad's netlist for root_sch and return its pin groupings.

    Power-symbol nodes (ref starting with '#') and nets with fewer than two
    nodes are dropped.
    """
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out.xml"
        subprocess.run(
            [
                "kicad-cli",
                "sch",
                "export",
                "netlist",
                "--format",
                "kicadxml",
                "-o",
                str(out),
                str(root_sch),
            ],
            check=True,
            capture_output=True,
        )
        tree = ET.parse(out)
    groups: Dict[str, Set[Tuple[str, str]]] = {}
    for i, net in enumerate(tree.getroot().iter("net")):
        nodes = {
            (n.get("ref"), n.get("pin"))
            for n in net.iter("node")
            if not n.get("ref", "").startswith("#")
        }
        groups[f"{i}:{net.get('name')}"] = nodes
    return _drop_small(groups)


def python_pin_partition(json_path: Path) -> PinPartition:
    """Return pin groupings from the circuit JSON, merged by net name across levels."""
    data = json.loads(Path(json_path).read_text())
    groups: Dict[str, Set[Tuple[str, str]]] = {}

    def walk(level: dict) -> None:
        for name, net in level.get("nets", {}).items():
            # Child sheets may store a net as a bare node list.
            nodes = net if isinstance(net, list) else net.get("nodes", [])
            for node in nodes:
                groups.setdefault(name, set()).add(
                    (node["component"], str(node["pin"]["number"]))
                )
        for sub in level.get("subcircuits", []):
            walk(sub)

    walk(data)
    return _drop_small(groups)


def generate(
    fixture: Callable[[], object], out_dir: Path, draw_wires: bool = False
) -> GeneratedProject:
    """Generate a KiCad project from a fixture circuit inside out_dir."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = "proj"
    kwargs = {"draw_wires": True} if draw_wires else {}
    old = os.getcwd()
    os.chdir(out_dir)
    try:
        result = fixture().generate_kicad_project(name, generate_pcb=False, **kwargs)
    finally:
        os.chdir(old)
    project_dir = (out_dir / name).resolve()
    json_path = Path(result["json_path"])
    if not json_path.is_absolute():
        json_path = out_dir / json_path
    sheets = sorted(project_dir.glob("*.kicad_sch"))
    root_sch = project_dir / f"{json_path.stem}.kicad_sch"
    return GeneratedProject(project_dir, root_sch, json_path, sheets)


def erc_error_count(root_sch: Path) -> int:
    """Run KiCad's ERC on root_sch and return the total error-severity count.

    kicad-cli reports violations per sheet in a hierarchical project, so
    this sums violations across every sheet entry in the report.
    """
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "erc.json"
        subprocess.run(
            [
                "kicad-cli",
                "sch",
                "erc",
                "--format",
                "json",
                "--severity-error",
                "-o",
                str(out),
                str(root_sch),
            ],
            check=True,
            capture_output=True,
        )
        report = json.loads(out.read_text())
    return sum(len(sheet["violations"]) for sheet in report.get("sheets", []))


def strip_uuids(text: str) -> str:
    """Replace every uuid value (and uuid segments of instance paths) with a placeholder."""
    text = re.sub(r'\(uuid\s+(?:"[^"]*"|[^\s)]+)\)', "(uuid X)", text)
    return re.sub(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        "UUID",
        text,
    )


_NUM = r"(-?\d+(?:\.\d+)?)"

_WIRE_RE = re.compile(
    r"\(wire\s*\(pts\s*\(xy\s+" + _NUM + r"\s+" + _NUM + r"\)\s*"
    r"\(xy\s+" + _NUM + r"\s+" + _NUM + r"\)",
    re.S,
)
_POWER_RE = re.compile(
    r'\(symbol\s*\(lib_id\s+"power:[^"]*"\)\s*\(at\s+' + _NUM + r"\s+" + _NUM,
    re.S,
)
_SHEET_RE = re.compile(
    r"\(sheet\s+\(at\s+" + _NUM + r"\s+" + _NUM + r"\)\s*"
    r"\(size\s+" + _NUM + r"\s+" + _NUM + r"\)",
    re.S,
)


def wire_segments(root_sch: Path) -> List[Tuple[float, float, float, float]]:
    """Return every wire segment of a sheet as (x1, y1, x2, y2).

    Args:
        root_sch: Path to a ``.kicad_sch`` file.

    Returns:
        One tuple per ``(wire ...)`` element, in file order.
    """
    text = Path(root_sch).read_text()
    return [tuple(float(v) for v in m.groups()) for m in _WIRE_RE.finditer(text)]


def power_symbol_origins(root_sch: Path) -> List[Tuple[float, float]]:
    """Return the origin of every placed power symbol on a sheet.

    Only symbol *instances* match: a ``(symbol ...)`` whose first child is a
    ``(lib_id "power:...")``. The ``lib_symbols`` definitions name their
    symbol directly instead of through ``lib_id``, so they are skipped.

    Args:
        root_sch: Path to a ``.kicad_sch`` file.

    Returns:
        One (x, y) per power symbol instance, in file order.
    """
    text = Path(root_sch).read_text()
    return [(float(m.group(1)), float(m.group(2))) for m in _POWER_RE.finditer(text)]


def sheet_symbol_rects(root_sch: Path) -> List[Tuple[float, float, float, float]]:
    """Return every child-sheet symbol's box as (x1, y1, x2, y2).

    Args:
        root_sch: Path to a ``.kicad_sch`` file.

    Returns:
        One tuple per ``(sheet ...)`` element, from its ``(at x y)`` origin
        and ``(size w h)``, in file order.
    """
    text = Path(root_sch).read_text()
    out: List[Tuple[float, float, float, float]] = []
    for m in _SHEET_RE.finditer(text):
        x, y, w, h = (float(v) for v in m.groups())
        out.append((x, y, x + w, y + h))
    return out


def distance_from_point_to_segment(
    p: Tuple[float, float], seg: Tuple[float, float, float, float]
) -> float:
    """Return the shortest distance from a point to a line segment.

    Args:
        p: The point (x, y).
        seg: The segment (x1, y1, x2, y2).

    Returns:
        The Euclidean distance in millimetres.
    """
    px, py = p
    x1, y1, x2, y2 = seg
    dx, dy = x2 - x1, y2 - y1
    length_sq = dx * dx + dy * dy
    if length_sq == 0.0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / length_sq))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def segment_intersects_rect(
    seg: Tuple[float, float, float, float],
    rect: Tuple[float, float, float, float],
) -> bool:
    """Return whether a segment touches or crosses a rectangle.

    Uses the Liang-Barsky slab clip, so it is exact for any segment
    orientation and counts a segment that only grazes an edge as touching.

    Args:
        seg: The segment (x1, y1, x2, y2).
        rect: The rectangle (x1, y1, x2, y2), corners in either order.

    Returns:
        True if any point of the segment lies inside or on the rectangle.
    """
    x1, y1, x2, y2 = seg
    rx1, rx2 = sorted((rect[0], rect[2]))
    ry1, ry2 = sorted((rect[1], rect[3]))
    t0, t1 = 0.0, 1.0
    for delta, start, lo, hi in ((x2 - x1, x1, rx1, rx2), (y2 - y1, y1, ry1, ry2)):
        if delta == 0.0:
            if start < lo or start > hi:
                return False
            continue
        for sign, bound in ((-1.0, lo), (1.0, hi)):
            t = (bound - start) / delta
            if sign * delta > 0:
                t1 = min(t1, t)
            else:
                t0 = max(t0, t)
        if t0 > t1:
            return False
    return True
