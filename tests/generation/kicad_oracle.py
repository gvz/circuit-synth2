"""KiCad netlist oracle: compare KiCad's own netlist export to the Python netlist."""

import json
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
