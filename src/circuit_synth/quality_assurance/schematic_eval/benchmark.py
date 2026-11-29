"""Phase 3: Paired benchmark harness, regression gate, and Tier 2 visual audit board."""

from __future__ import annotations

import contextlib
import html
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from .calibration import load_default_bands
from .metrics import ReadabilityBands, evaluate_schematic
from .models import SchematicEvalReport
from .svg_extractor import export_schematic_svg
from .visualizer import render_diagnostic_svg

PinPartition = Set[FrozenSet[Tuple[str, str]]]

_REPO_ROOT = Path(__file__).resolve().parents[4]
_HUMAN_CIRCUIT4_DIR = _REPO_ROOT / "tests" / "test_data" / "kicad9" / "kicad_projects" / "circuit4"


def _is_full_symbol_dir(path: Path) -> bool:
    return path.is_dir() and (path / "Device.kicad_sym").exists() and (path / "Regulator_Linear.kicad_sym").exists()


def ensure_kicad_symbol_dir() -> Optional[str]:
    """Ensure KICAD_SYMBOL_DIR is an absolute path to a full KiCad symbol library directory."""
    existing = os.environ.get("KICAD_SYMBOL_DIR")
    if existing:
        existing_p = Path(existing).resolve()
        if _is_full_symbol_dir(existing_p):
            os.environ["KICAD_SYMBOL_DIR"] = str(existing_p)
            return str(existing_p)

    # 1. Check versioned KiCad env vars
    for var in ("KICAD10_SYMBOL_DIR", "KICAD9_SYMBOL_DIR", "KICAD8_SYMBOL_DIR", "KICAD7_SYMBOL_DIR"):
        val = os.environ.get(var)
        if val:
            vp = Path(val).resolve()
            if _is_full_symbol_dir(vp):
                os.environ["KICAD_SYMBOL_DIR"] = str(vp)
                return str(vp)

    # 2. Inspect kicad-cli wrapper script (common on NixOS/Linux installs)
    kicad_cli = shutil.which("kicad-cli")
    if kicad_cli:
        try:
            text = Path(kicad_cli).read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"KICAD\d*_SYMBOL_DIR=[^']*'(?P<path>/[^']+)'", text)
            if m:
                mp = Path(m.group("path")).resolve()
                if _is_full_symbol_dir(mp):
                    os.environ["KICAD_SYMBOL_DIR"] = str(mp)
                    return str(mp)
        except OSError:
            pass

    # 3. Standard OS installation paths
    candidates = [
        Path("/usr/share/kicad/symbols"),
        Path("/usr/local/share/kicad/symbols"),
        Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport/symbols"),
    ]
    for cand in candidates:
        if _is_full_symbol_dir(cand):
            os.environ["KICAD_SYMBOL_DIR"] = str(cand.resolve())
            return str(cand.resolve())

    return None


@dataclass(frozen=True)
class BenchmarkSpec:
    """Definition of one circuit-synth benchmark circuit."""

    name: str
    description: str
    builder: Callable[[], Any]
    human_ref_sheet: Optional[Path] = None
    human_ref_target_sheet: Optional[str] = None  # Sheet filename in generated project to pair with human_ref


def _make_default_benchmarks() -> Dict[str, BenchmarkSpec]:
    """Build the curated 10-circuit Phase 3 benchmark suite using circuit-synth APIs."""
    from circuit_synth import Component, Net, circuit

    R_FP = "Resistor_SMD:R_0603_1608Metric"
    C_FP = "Capacitor_SMD:C_0603_1608Metric"

    def _r(ref: str, value: str = "10k") -> Component:
        return Component(symbol="Device:R", ref=ref, value=value, footprint=R_FP)

    def _c(ref: str, value: str = "100nF") -> Component:
        return Component(symbol="Device:C", ref=ref, value=value, footprint=C_FP)

    @circuit(name="ldo_decoupling")
    def ldo_decoupling():
        vin, vout, gnd = Net("VIN"), Net("VOUT"), Net("GND")
        u1 = Component(
            symbol="Regulator_Linear:AMS1117-3.3",
            ref="U1",
            footprint="Package_TO_SOT_SMD:SOT-223-3_TabPin2",
        )
        c1, c2 = _c("C1", "10uF"), _c("C2", "10uF")
        u1["VI"] += vin
        u1["VO"] += vout
        u1["GND"] += gnd
        c1[1] += vin
        c1[2] += gnd
        c2[1] += vout
        c2[2] += gnd

    @circuit(name="transistor_switch")
    def transistor_switch():
        ctrl, base, coll = Net("CTRL"), Net("BASE"), Net("COLL")
        v5, gnd = Net("+5V"), Net("GND")
        q1 = Component(
            symbol="Device:Q_NPN",
            ref="Q1",
            footprint="Package_TO_SOT_SMD:SOT-23",
        )
        r1, r2 = _r("R1"), _r("R2")
        r1[1] += ctrl
        r1[2] += base
        q1["B"] += base
        r2[1] += v5
        r2[2] += coll
        q1["C"] += coll
        q1["E"] += gnd

    @circuit(name="divider_feedback")
    def divider_feedback():
        vout, adj, gnd = Net("VOUT"), Net("ADJ"), Net("GND")
        u1 = Component(
            symbol="Regulator_Linear:LM317_TO-220",
            ref="U1",
            footprint="Package_TO_SOT_THT:TO-220-3_Vertical",
        )
        r1, r2 = _r("R1", "240"), _r("R2", "1k")
        u1["VO"] += vout
        u1["ADJ"] += adj
        r1[1] += vout
        r1[2] += adj
        r2[1] += adj
        r2[2] += gnd

    @circuit(name="adjacent_pins")
    def adjacent_pins():
        j1 = Component(
            symbol="Connector_Generic:Conn_01x04",
            ref="J1",
            footprint="Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
        )
        for n in range(1, 5):
            r = _r(f"R{n}")
            sig, out = Net(f"SIG_{n}"), Net(f"OUT_{n}")
            j1[n] += sig
            r[1] += sig
            r[2] += out

    @circuit(name="wide_header")
    def wide_header():
        j1 = Component(
            symbol="Connector_Generic:Conn_01x12",
            ref="J1",
            footprint="Connector_PinHeader_2.54mm:PinHeader_1x12_P2.54mm_Vertical",
        )
        for n in range(1, 13):
            r = _r(f"R{n}")
            sig, out = Net(f"VDD_IO_C_{n}"), Net(f"OUT_{n}")
            j1[n] += sig
            r[1] += sig
            r[2] += out

    @circuit(name="bridge_across_hub")
    def bridge_across_hub():
        vout, adj = Net("VOUT"), Net("ADJ")
        u1 = Component(
            symbol="Regulator_Linear:LM317_TO-220",
            ref="U1",
            footprint="Package_TO_SOT_THT:TO-220-3_Vertical",
        )
        c1 = _c("C1")
        u1["VO"] += vout
        u1["ADJ"] += adj
        c1[1] += vout
        c1[2] += adj

    @circuit(name="load")
    def load_sub(vout, gnd):
        led_a = Net("LED_A")
        d1 = Component(
            symbol="Device:LED",
            ref="D1",
            value="LED",
            footprint="LED_SMD:LED_0603_1608Metric",
        )
        r5 = _r("R5", "330")
        r5[1] += vout
        r5[2] += led_a
        d1["A"] += led_a
        d1["K"] += gnd

    @circuit(name="two_sheet_shared")
    def two_sheet_shared():
        vin, vout, gnd = Net("VIN"), Net("VOUT"), Net("GND")
        u1 = Component(
            symbol="Regulator_Linear:AMS1117-3.3",
            ref="U1",
            footprint="Package_TO_SOT_SMD:SOT-223-3_TabPin2",
        )
        c1, c2 = _c("C1", "10uF"), _c("C2", "10uF")
        u1["VI"] += vin
        u1["VO"] += vout
        u1["GND"] += gnd
        c1[1] += vin
        c1[2] += gnd
        c2[1] += vout
        c2[2] += gnd
        load_sub(vout, gnd)

    @circuit(name="wired_net_two_groups")
    def wired_net_two_groups():
        vout, adj, gnd = Net("VOUT"), Net("ADJ"), Net("GND")
        j_a, j_b = Net("J_A"), Net("J_B")
        u1 = Component(
            symbol="Regulator_Linear:LM317_TO-220",
            ref="U1",
            footprint="Package_TO_SOT_THT:TO-220-3_Vertical",
        )
        j1 = Component(
            symbol="Connector_Generic:Conn_01x04",
            ref="J1",
            footprint="Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
        )
        r1, r2 = _r("R1", "240"), _r("R2", "1k")
        c3 = _c("C3")
        u1["VO"] += vout
        u1["ADJ"] += adj
        r1[1] += vout
        r1[2] += adj
        r2[1] += adj
        r2[2] += gnd
        j1[1] += vout
        j1[2] += j_a
        j1[3] += j_b
        c3[1] += j_a
        c3[2] += j_b

    @circuit(name="hub_to_hub")
    def hub_to_hub():
        vin, vout, gnd, adj, mid = Net("VIN"), Net("VOUT"), Net("GND"), Net("ADJ"), Net("MID")
        u1 = Component(
            symbol="Regulator_Linear:LM317_TO-220",
            ref="U1",
            footprint="Package_TO_SOT_THT:TO-220-3_Vertical",
        )
        u2 = Component(
            symbol="Regulator_Linear:AMS1117-3.3",
            ref="U2",
            footprint="Package_TO_SOT_SMD:SOT-223-3_TabPin2",
        )
        r1, r2 = _r("R1", "240"), _r("R2", "1k")
        c1 = _c("C1", "10uF")
        u1["VI"] += vin
        u1["VO"] += mid
        u1["ADJ"] += adj
        r1[1] += vin
        r1[2] += adj
        r2[1] += adj
        r2[2] += gnd
        u2["VI"] += mid
        u2["VO"] += vout
        u2["GND"] += gnd
        c1[1] += vout
        c1[2] += gnd

    @circuit(name="link_past_power")
    def link_past_power():
        gnd, v5 = Net("GND"), Net("+5V")
        sig, spare, vin = Net("SIG"), Net("SPARE"), Net("VIN")
        j1 = Component(
            symbol="Connector_Generic:Conn_01x04",
            ref="J1",
            footprint="Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
        )
        u1 = Component(
            symbol="Regulator_Linear:AMS1117-3.3",
            ref="U1",
            footprint="Package_TO_SOT_SMD:SOT-223-3_TabPin2",
        )
        c1 = _c("C1", "10uF")
        j1[1] += gnd
        j1[2] += sig
        j1[3] += v5
        j1[4] += spare
        u1["VI"] += vin
        u1["VO"] += sig
        u1["GND"] += gnd
        c1[1] += vin
        c1[2] += gnd

    human_reg = _HUMAN_CIRCUIT4_DIR / "regulator.kicad_sch"
    human_led = _HUMAN_CIRCUIT4_DIR / "led.kicad_sch"

    specs = [
        BenchmarkSpec(
            name="ldo_decoupling",
            description="AMS1117 LDO with input & output decoupling capacitors",
            builder=ldo_decoupling,
            human_ref_sheet=human_reg if human_reg.exists() else None,
            human_ref_target_sheet="ldo_decoupling.kicad_sch",
        ),
        BenchmarkSpec(
            name="transistor_switch",
            description="NPN transistor switch with base resistor and collector pull-up",
            builder=transistor_switch,
        ),
        BenchmarkSpec(
            name="divider_feedback",
            description="LM317 adjustable regulator with feedback divider on ADJ",
            builder=divider_feedback,
        ),
        BenchmarkSpec(
            name="adjacent_pins",
            description="4-pin header driving 4 series resistors",
            builder=adjacent_pins,
        ),
        BenchmarkSpec(
            name="wide_header",
            description="12-pin header driving 12 resistors over long net names (fan-out)",
            builder=wide_header,
        ),
        BenchmarkSpec(
            name="bridge_across_hub",
            description="Capacitor bridging two pin nets of an LM317",
            builder=bridge_across_hub,
        ),
        BenchmarkSpec(
            name="two_sheet_shared",
            description="Hierarchical LDO root sheet + child LED load sheet",
            builder=two_sheet_shared,
            human_ref_sheet=human_led if human_led.exists() else None,
            human_ref_target_sheet="load.kicad_sch",
        ),
        BenchmarkSpec(
            name="wired_net_two_groups",
            description="Two hub groups (LM317 + header) sharing a wired net",
            builder=wired_net_two_groups,
        ),
        BenchmarkSpec(
            name="hub_to_hub",
            description="Two regulator hub groups joined by a sheet-scope signal link",
            builder=hub_to_hub,
        ),
        BenchmarkSpec(
            name="link_past_power",
            description="Standalone connector linked to regulator past power symbols",
            builder=link_past_power,
        ),
    ]
    return {s.name: s for s in specs}


def _drop_small(groups: Dict[str, Set[Tuple[str, str]]]) -> PinPartition:
    return {frozenset(g) for g in groups.values() if len(g) >= 2}


def _kicad_pin_partition(root_sch: Path, kicad_cli: str = "kicad-cli") -> PinPartition:
    with tempfile.TemporaryDirectory(prefix="cs_eval_nl_") as tmp:
        out = Path(tmp) / "out.xml"
        subprocess.run(
            [
                kicad_cli,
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
            (n.get("ref") or "", n.get("pin") or "")
            for n in net.iter("node")
            if not (n.get("ref") or "").startswith("#")
        }
        groups[f"{i}:{net.get('name')}"] = nodes
    return _drop_small(groups)


def _python_pin_partition(json_path: Path) -> PinPartition:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    groups: Dict[str, Set[Tuple[str, str]]] = {}

    def walk(level: dict) -> None:
        for name, net in level.get("nets", {}).items():
            nodes = net if isinstance(net, list) else net.get("nodes", [])
            for node in nodes:
                groups.setdefault(name, set()).add(
                    (str(node["component"]), str(node["pin"]["number"]))
                )
        for sub in level.get("subcircuits", []):
            walk(sub)

    walk(data)
    return _drop_small(groups)


def verify_netlist_equivalence(
    root_sch: Path,
    json_path: Path,
    kicad_cli: Optional[str] = None,
) -> Tuple[Optional[bool], Optional[str]]:
    """Verify KiCad's exported netlist matches circuit-synth's Python netlist."""
    cli = kicad_cli or shutil.which("kicad-cli")
    if not cli or not json_path.exists():
        return (None, "kicad-cli or json netlist unavailable")
    try:
        k_part = _kicad_pin_partition(root_sch, kicad_cli=cli)
        p_part = _python_pin_partition(json_path)
        if k_part == p_part:
            return (True, None)
        missing = len(p_part - k_part)
        extra = len(k_part - p_part)
        return (False, f"Netlist mismatch (missing={missing} nets, extra={extra} nets)")
    except Exception as exc:
        return (False, f"Netlist export error: {exc}")


@dataclass
class BenchmarkSheetSummary:
    sheet_name: str
    schematic_path: str
    diagnostic_svg_path: Optional[str]
    clean_svg_path: Optional[str]
    tier0_pass: bool
    erc_errors: int
    erc_warnings: int
    out_of_frame: int
    off_grid: int
    hard_defects_total: int
    hard_defects_breakdown: Dict[str, int]
    readability_score: float
    subscores: Dict[str, float]
    key_features: Dict[str, float]
    top_defects: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sheet_name": self.sheet_name,
            "schematic_path": self.schematic_path,
            "diagnostic_svg_path": self.diagnostic_svg_path,
            "clean_svg_path": self.clean_svg_path,
            "tier0_pass": self.tier0_pass,
            "erc_errors": self.erc_errors,
            "erc_warnings": self.erc_warnings,
            "out_of_frame": self.out_of_frame,
            "off_grid": self.off_grid,
            "hard_defects_total": self.hard_defects_total,
            "hard_defects_breakdown": self.hard_defects_breakdown,
            "readability_score": round(self.readability_score, 2),
            "subscores": {k: round(v, 2) for k, v in self.subscores.items()},
            "key_features": {k: round(v, 4) for k, v in self.key_features.items()},
            "top_defects": self.top_defects,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "BenchmarkSheetSummary":
        return cls(
            sheet_name=str(d["sheet_name"]),
            schematic_path=str(d.get("schematic_path", "")),
            diagnostic_svg_path=d.get("diagnostic_svg_path"),
            clean_svg_path=d.get("clean_svg_path"),
            tier0_pass=bool(d["tier0_pass"]),
            erc_errors=int(d.get("erc_errors", 0)),
            erc_warnings=int(d.get("erc_warnings", 0)),
            out_of_frame=int(d.get("out_of_frame", 0)),
            off_grid=int(d.get("off_grid", 0)),
            hard_defects_total=int(d["hard_defects_total"]),
            hard_defects_breakdown={k: int(v) for k, v in d.get("hard_defects_breakdown", {}).items()},
            readability_score=float(d["readability_score"]),
            subscores={k: float(v) for k, v in d.get("subscores", {}).items()},
            key_features={k: float(v) for k, v in d.get("key_features", {}).items()},
            top_defects=list(d.get("top_defects", [])),
        )


@dataclass
class BenchmarkCircuitResult:
    name: str
    description: str
    draw_wires: bool
    netlist_ok: Optional[bool]
    netlist_error: Optional[str]
    erc_errors: int
    out_of_frame: int
    off_grid: int
    hard_defects_total: int
    hard_defects_breakdown: Dict[str, int]
    readability_score: float
    wire_vs_label_ratio: float
    sheets: List[BenchmarkSheetSummary]
    human_ref: Optional[BenchmarkSheetSummary] = None
    paired_sheet_name: Optional[str] = None

    def compare_key(self) -> Tuple[int, int, int, int, float]:
        """Lexicographic key: netlist_ok -> -erc_errors -> -(oof+off_grid) -> -hard_defects -> readability."""
        nl = 1 if self.netlist_ok is not False else 0
        geom_t0 = -(self.out_of_frame + self.off_grid)
        return (nl, -self.erc_errors, geom_t0, -self.hard_defects_total, round(self.readability_score, 4))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "draw_wires": self.draw_wires,
            "netlist_ok": self.netlist_ok,
            "netlist_error": self.netlist_error,
            "erc_errors": self.erc_errors,
            "out_of_frame": self.out_of_frame,
            "off_grid": self.off_grid,
            "hard_defects_total": self.hard_defects_total,
            "hard_defects_breakdown": self.hard_defects_breakdown,
            "readability_score": round(self.readability_score, 2),
            "wire_vs_label_ratio": round(self.wire_vs_label_ratio, 4),
            "sheets": [s.to_dict() for s in self.sheets],
            "human_ref": self.human_ref.to_dict() if self.human_ref else None,
            "paired_sheet_name": self.paired_sheet_name,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "BenchmarkCircuitResult":
        return cls(
            name=str(d["name"]),
            description=str(d.get("description", "")),
            draw_wires=bool(d.get("draw_wires", True)),
            netlist_ok=d.get("netlist_ok"),
            netlist_error=d.get("netlist_error"),
            erc_errors=int(d.get("erc_errors", 0)),
            out_of_frame=int(d.get("out_of_frame", 0)),
            off_grid=int(d.get("off_grid", 0)),
            hard_defects_total=int(d.get("hard_defects_total", 0)),
            hard_defects_breakdown={k: int(v) for k, v in d.get("hard_defects_breakdown", {}).items()},
            readability_score=float(d.get("readability_score", 0.0)),
            wire_vs_label_ratio=float(d.get("wire_vs_label_ratio", 0.0)),
            sheets=[BenchmarkSheetSummary.from_dict(s) for s in d.get("sheets", [])],
            human_ref=BenchmarkSheetSummary.from_dict(d["human_ref"]) if d.get("human_ref") else None,
            paired_sheet_name=d.get("paired_sheet_name"),
        )


@dataclass
class BenchmarkSuiteReport:
    label: str
    draw_wires: bool
    circuits: List[BenchmarkCircuitResult]
    summary: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "label": self.label,
            "draw_wires": self.draw_wires,
            "summary": self.summary,
            "circuits": [c.to_dict() for c in self.circuits],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    def save(self, path: Path | str) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(self.to_json(), encoding="utf-8")
        return out

    @classmethod
    def from_json_file(cls, path: Path | str) -> "BenchmarkSuiteReport":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            label=str(data.get("label", Path(path).stem)),
            draw_wires=bool(data.get("draw_wires", True)),
            circuits=[BenchmarkCircuitResult.from_dict(c) for c in data.get("circuits", [])],
            summary=dict(data.get("summary", {})),
        )


def _summarize_sheet_report(
    report: SchematicEvalReport,
    diag_svg_path: Optional[Path] = None,
    clean_svg_path: Optional[Path] = None,
) -> BenchmarkSheetSummary:
    hd = report.hard_defects
    f = report.features
    breakdown = {
        "text_text_overlaps": hd.text_text_overlaps,
        "text_wire_overlaps": hd.text_wire_overlaps,
        "text_symbol_overlaps": hd.text_symbol_overlaps,
        "symbol_symbol_overlaps": hd.symbol_symbol_overlaps,
        "wire_through_symbol": hd.wire_through_symbol,
        "four_way_junctions": hd.four_way_junctions,
        "power_orientation_violations": hd.power_orientation_violations,
        "detached_annotations": hd.detached_annotations,
    }
    key_feats = {
        "wire_vs_label_ratio": f.wire_vs_label_ratio,
        "crossings_per_net": f.crossings_per_net,
        "mean_bends_per_net": f.mean_bends_per_net,
        "wire_mst_ratio": f.wire_mst_ratio,
        "left_to_right_signal_flow": f.left_to_right_signal_flow,
        "passive_orientation_score": f.passive_orientation_score,
        "power_orientation_score": f.power_orientation_score,
        "normalized_net_span": f.normalized_net_span,
        "pin_collinearity_ratio": f.pin_collinearity_ratio,
        "component_alignment_score": f.component_alignment_score,
        "occupied_envelope_ratio": f.occupied_envelope_ratio,
    }
    top_defects = [
        {"category": d.category, "severity": d.severity, "message": d.message}
        for d in report.defects
        if d.severity in ("tier0", "hard")
    ][:12]
    return BenchmarkSheetSummary(
        sheet_name=Path(report.schematic_path).name,
        schematic_path=str(report.schematic_path),
        diagnostic_svg_path=str(diag_svg_path) if diag_svg_path else None,
        clean_svg_path=str(clean_svg_path) if clean_svg_path else None,
        tier0_pass=report.tier0.passed,
        erc_errors=report.tier0.erc_errors,
        erc_warnings=report.tier0.erc_warnings,
        out_of_frame=report.tier0.out_of_frame_count,
        off_grid=report.tier0.off_grid_count,
        hard_defects_total=hd.total,
        hard_defects_breakdown=breakdown,
        readability_score=report.score.readability_score,
        subscores=dict(report.score.subscores),
        key_features=key_feats,
        top_defects=top_defects,
    )


def _generate_circuit_project(
    spec: BenchmarkSpec,
    out_dir: Path,
    *,
    draw_wires: bool,
) -> Tuple[Path, Path, List[Path]]:
    """Generate a KiCad project quietly and return (root_sch, json_path, sheet_paths)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    proj_name = "proj"
    existing_proj = out_dir / proj_name
    if existing_proj.exists():
        shutil.rmtree(existing_proj)
    kwargs: Dict[str, Any] = {"generate_pcb": False}
    if draw_wires:
        kwargs["draw_wires"] = True

    old_cwd = os.getcwd()
    os.chdir(out_dir)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            circ = spec.builder()
            result = circ.generate_kicad_project(proj_name, **kwargs)
    finally:
        os.chdir(old_cwd)

    project_dir = (out_dir / proj_name).resolve()
    json_path = Path(result["json_path"])
    if not json_path.is_absolute():
        json_path = (out_dir / json_path).resolve()
    sheets = sorted(project_dir.glob("*.kicad_sch"))
    root_sch = project_dir / f"{json_path.stem}.kicad_sch"
    if not root_sch.exists() and sheets:
        root_sch = sheets[0]
    return (root_sch, json_path, sheets)


def run_benchmark_suite(
    *,
    circuit_names: Optional[Sequence[str]] = None,
    custom_specs: Optional[Sequence[BenchmarkSpec]] = None,
    draw_wires: bool = True,
    label: Optional[str] = None,
    artifacts_dir: Optional[Path | str] = None,
    bands: Optional[ReadabilityBands] = None,
    run_erc_check: bool = True,
    use_svg: bool = True,
    kicad_cli: Optional[str] = None,
) -> BenchmarkSuiteReport:
    """Generate and evaluate the Phase 3 benchmark suite of circuit-synth schematics."""
    ensure_kicad_symbol_dir()
    active_bands = bands or load_default_bands()

    if custom_specs is not None:
        specs = list(custom_specs)
    else:
        registry = _make_default_benchmarks()
        if circuit_names:
            missing = [n for n in circuit_names if n not in registry]
            if missing:
                raise ValueError(f"Unknown benchmark circuits: {missing}. Available: {sorted(registry)}")
            specs = [registry[n] for n in circuit_names]
        else:
            specs = list(registry.values())

    mode_label = label or ("wire_mode" if draw_wires else "label_mode")
    persistent_artifacts = Path(artifacts_dir).resolve() if artifacts_dir else None
    if persistent_artifacts:
        persistent_artifacts.mkdir(parents=True, exist_ok=True)

    results: List[BenchmarkCircuitResult] = []
    defect_totals: Dict[str, int] = {
        "text_text_overlaps": 0,
        "text_wire_overlaps": 0,
        "text_symbol_overlaps": 0,
        "symbol_symbol_overlaps": 0,
        "wire_through_symbol": 0,
        "four_way_junctions": 0,
        "power_orientation_violations": 0,
        "detached_annotations": 0,
    }

    with tempfile.TemporaryDirectory(prefix="cs_eval_bench_") as tmpdir:
        base_work = persistent_artifacts if persistent_artifacts else Path(tmpdir)

        for spec in specs:
            c_dir = base_work / spec.name
            root_sch, json_path, sheets = _generate_circuit_project(
                spec, c_dir, draw_wires=draw_wires
            )
            nl_ok, nl_err = verify_netlist_equivalence(root_sch, json_path, kicad_cli=kicad_cli)

            sheet_summaries: List[BenchmarkSheetSummary] = []
            c_breakdown: Dict[str, int] = {k: 0 for k in defect_totals}
            total_erc = 0
            total_oof = 0
            total_off_grid = 0
            total_hd = 0

            for sh in sheets:
                # Run ERC once on root_sch (KiCad ERC traverses the whole hierarchy from root)
                do_erc = run_erc_check and (sh.resolve() == root_sch.resolve())
                rep = evaluate_schematic(
                    sh,
                    run_erc_check=do_erc,
                    use_svg=use_svg,
                    bands=active_bands,
                    kicad_cli=kicad_cli,
                )
                diag_path: Optional[Path] = None
                clean_svg_path: Optional[Path] = None
                if persistent_artifacts and use_svg:
                    diag_out = c_dir / f"{sh.stem}_diagnostic.svg"
                    clean_out = c_dir / f"{sh.stem}_clean.svg"
                    clean_xml = export_schematic_svg(
                        sh, exclude_drawing_sheet=False, kicad_cli=kicad_cli
                    )
                    if clean_xml is not None:
                        clean_out.write_text(clean_xml, encoding="utf-8")
                        clean_svg_path = clean_out
                    rendered = render_diagnostic_svg(rep, diag_out, kicad_cli=kicad_cli)
                    if rendered is not None and diag_out.exists():
                        diag_path = diag_out

                ssum = _summarize_sheet_report(rep, diag_svg_path=diag_path, clean_svg_path=clean_svg_path)
                sheet_summaries.append(ssum)
                total_erc += ssum.erc_errors
                total_oof += ssum.out_of_frame
                total_off_grid += ssum.off_grid
                total_hd += ssum.hard_defects_total
                for k, v in ssum.hard_defects_breakdown.items():
                    c_breakdown[k] = c_breakdown.get(k, 0) + v
                    defect_totals[k] = defect_totals.get(k, 0) + v

            mean_read = (
                sum(s.readability_score for s in sheet_summaries) / len(sheet_summaries)
                if sheet_summaries
                else 0.0
            )
            mean_wvl = (
                sum(s.key_features.get("wire_vs_label_ratio", 0.0) for s in sheet_summaries)
                / len(sheet_summaries)
                if sheet_summaries
                else 0.0
            )

            human_summary: Optional[BenchmarkSheetSummary] = None
            if spec.human_ref_sheet and spec.human_ref_sheet.exists():
                h_rep = evaluate_schematic(
                    spec.human_ref_sheet,
                    run_erc_check=False,
                    use_svg=use_svg,
                    bands=active_bands,
                    kicad_cli=kicad_cli,
                )
                h_diag: Optional[Path] = None
                h_clean: Optional[Path] = None
                if persistent_artifacts and use_svg:
                    h_clean_out = c_dir / f"human_{spec.human_ref_sheet.stem}_clean.svg"
                    h_diag_out = c_dir / f"human_{spec.human_ref_sheet.stem}_diagnostic.svg"
                    h_clean_xml = export_schematic_svg(
                        spec.human_ref_sheet, exclude_drawing_sheet=False, kicad_cli=kicad_cli
                    )
                    if h_clean_xml is not None:
                        h_clean_out.write_text(h_clean_xml, encoding="utf-8")
                        h_clean = h_clean_out
                    h_rendered = render_diagnostic_svg(h_rep, h_diag_out, kicad_cli=kicad_cli)
                    if h_rendered is not None and h_diag_out.exists():
                        h_diag = h_diag_out
                human_summary = _summarize_sheet_report(
                    h_rep, diag_svg_path=h_diag, clean_svg_path=h_clean
                )

            results.append(
                BenchmarkCircuitResult(
                    name=spec.name,
                    description=spec.description,
                    draw_wires=draw_wires,
                    netlist_ok=nl_ok,
                    netlist_error=nl_err,
                    erc_errors=total_erc,
                    out_of_frame=total_oof,
                    off_grid=total_off_grid,
                    hard_defects_total=total_hd,
                    hard_defects_breakdown=c_breakdown,
                    readability_score=mean_read,
                    wire_vs_label_ratio=mean_wvl,
                    sheets=sheet_summaries,
                    human_ref=human_summary,
                    paired_sheet_name=spec.human_ref_target_sheet,
                )
            )

    n = max(1, len(results))
    summary = {
        "circuits_evaluated": len(results),
        "netlist_pass_count": sum(1 for r in results if r.netlist_ok is True),
        "netlist_fail_count": sum(1 for r in results if r.netlist_ok is False),
        "zero_hard_defect_circuits": sum(1 for r in results if r.hard_defects_total == 0),
        "total_erc_errors": sum(r.erc_errors for r in results),
        "total_out_of_frame": sum(r.out_of_frame for r in results),
        "total_off_grid": sum(r.off_grid for r in results),
        "total_hard_defects": sum(r.hard_defects_total for r in results),
        "mean_hard_defects": round(sum(r.hard_defects_total for r in results) / n, 2),
        "mean_readability_score": round(sum(r.readability_score for r in results) / n, 2),
        "mean_wire_vs_label_ratio": round(sum(r.wire_vs_label_ratio for r in results) / n, 4),
        "hard_defect_hotspots": dict(
            sorted(defect_totals.items(), key=lambda kv: kv[1], reverse=True)
        ),
    }

    return BenchmarkSuiteReport(
        label=mode_label,
        draw_wires=draw_wires,
        circuits=results,
        summary=summary,
    )


@dataclass
class CircuitDiffItem:
    name: str
    status: str  # "IMPROVED" | "REGRESSED" | "TIE" | "WARN_SOFT_DROP"
    regression_reasons: List[str]
    base_hard_defects: int
    cand_hard_defects: int
    base_readability: float
    cand_readability: float
    base_wire_ratio: float
    cand_wire_ratio: float
    base_erc: int
    cand_erc: int
    base_netlist_ok: Optional[bool]
    cand_netlist_ok: Optional[bool]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "regression_reasons": self.regression_reasons,
            "hard_defects": {"base": self.base_hard_defects, "cand": self.cand_hard_defects, "delta": self.cand_hard_defects - self.base_hard_defects},
            "readability": {"base": round(self.base_readability, 2), "cand": round(self.cand_readability, 2), "delta": round(self.cand_readability - self.base_readability, 2)},
            "wire_vs_label_ratio": {"base": round(self.base_wire_ratio, 4), "cand": round(self.cand_wire_ratio, 4), "delta": round(self.cand_wire_ratio - self.base_wire_ratio, 4)},
            "erc_errors": {"base": self.base_erc, "cand": self.cand_erc, "delta": self.cand_erc - self.base_erc},
            "netlist_ok": {"base": self.base_netlist_ok, "cand": self.cand_netlist_ok},
        }


@dataclass
class BenchmarkDiffReport:
    baseline_label: str
    candidate_label: str
    verdict: str  # "ACCEPT_IMPROVED" | "REJECT_REGRESSION" | "NEUTRAL"
    passed_regression_gate: bool
    items: List[CircuitDiffItem]
    total_hard_defects_delta: int
    mean_readability_delta: float
    mean_wire_ratio_delta: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "baseline_label": self.baseline_label,
            "candidate_label": self.candidate_label,
            "verdict": self.verdict,
            "passed_regression_gate": self.passed_regression_gate,
            "total_hard_defects_delta": self.total_hard_defects_delta,
            "mean_readability_delta": round(self.mean_readability_delta, 2),
            "mean_wire_ratio_delta": round(self.mean_wire_ratio_delta, 4),
            "circuits": [i.to_dict() for i in self.items],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)


def compare_benchmark_suites(
    baseline: BenchmarkSuiteReport,
    candidate: BenchmarkSuiteReport,
    *,
    soft_drop_tolerance: float = 2.0,
) -> BenchmarkDiffReport:
    """Compare candidate vs baseline under the lexicographic no-regression gate."""
    base_by_name = {c.name: c for c in baseline.circuits}
    cand_by_name = {c.name: c for c in candidate.circuits}
    common = [c.name for c in baseline.circuits if c.name in cand_by_name]

    items: List[CircuitDiffItem] = []
    any_hard_regression = False
    improved_count = 0

    for name in common:
        b = base_by_name[name]
        c = cand_by_name[name]
        reasons: List[str] = []

        if b.netlist_ok is True and c.netlist_ok is False:
            reasons.append("netlist_broken")
        if c.erc_errors > b.erc_errors:
            reasons.append(f"erc_errors +{c.erc_errors - b.erc_errors}")
        if c.out_of_frame > b.out_of_frame:
            reasons.append(f"out_of_frame +{c.out_of_frame - b.out_of_frame}")
        if c.off_grid > b.off_grid:
            reasons.append(f"off_grid +{c.off_grid - b.off_grid}")
        if c.hard_defects_total > b.hard_defects_total:
            reasons.append(f"hard_defects +{c.hard_defects_total - b.hard_defects_total}")

        if reasons:
            status = "REGRESSED"
            any_hard_regression = True
        elif c.compare_key() > b.compare_key():
            status = "IMPROVED"
            improved_count += 1
        elif (c.readability_score - b.readability_score) < -soft_drop_tolerance:
            status = "WARN_SOFT_DROP"
            reasons.append(f"readability {c.readability_score - b.readability_score:+.2f}")
        else:
            status = "TIE"

        items.append(
            CircuitDiffItem(
                name=name,
                status=status,
                regression_reasons=reasons,
                base_hard_defects=b.hard_defects_total,
                cand_hard_defects=c.hard_defects_total,
                base_readability=b.readability_score,
                cand_readability=c.readability_score,
                base_wire_ratio=b.wire_vs_label_ratio,
                cand_wire_ratio=c.wire_vs_label_ratio,
                base_erc=b.erc_errors,
                cand_erc=c.erc_errors,
                base_netlist_ok=b.netlist_ok,
                cand_netlist_ok=c.netlist_ok,
            )
        )

    n = max(1, len(items))
    hd_delta = sum(i.cand_hard_defects - i.base_hard_defects for i in items)
    read_delta = sum(i.cand_readability - i.base_readability for i in items) / n
    wvl_delta = sum(i.cand_wire_ratio - i.base_wire_ratio for i in items) / n

    if any_hard_regression:
        verdict = "REJECT_REGRESSION"
    elif improved_count > 0 and (hd_delta < 0 or read_delta > 0.05):
        verdict = "ACCEPT_IMPROVED"
    else:
        verdict = "NEUTRAL"

    return BenchmarkDiffReport(
        baseline_label=baseline.label,
        candidate_label=candidate.label,
        verdict=verdict,
        passed_regression_gate=not any_hard_regression,
        items=items,
        total_hard_defects_delta=hd_delta,
        mean_readability_delta=read_delta,
        mean_wire_ratio_delta=wvl_delta,
    )


def _read_svg_inline(path_str: Optional[str]) -> str:
    if not path_str:
        return '<div class="empty">SVG not available</div>'
    p = Path(path_str)
    if not p.exists():
        return f'<div class="empty">Missing SVG: {html.escape(p.name)}</div>'
    svg = p.read_text(encoding="utf-8", errors="ignore")
    # Strip XML declaration so SVG embeds cleanly inline inside HTML5
    svg = re.sub(r"<\?xml[^>]*\?>", "", svg, count=1).strip()
    return svg


def render_pairwise_audit_html(
    left: BenchmarkSuiteReport,
    right: Optional[BenchmarkSuiteReport],
    output_path: Path | str,
    *,
    title: str = "Tier 2 Visual & Pairwise Schematic Audit",
) -> Path:
    """Generate a self-contained HTML side-by-side audit board for human or VLM review.

    - If `right` is provided: compares `left` (Baseline) vs `right` (Candidate) per circuit,
      with a toggle between Clean SVG and Diagnostic Overlay SVG.
    - If `right` is None: displays each circuit's Clean SVG alongside its Diagnostic Overlay SVG
      (plus the Paired Human Reference when available).
    """
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    right_map = {c.name: c for c in right.circuits} if right else {}

    cards_html: List[str] = []
    for lc in left.circuits:
        rc = right_map.get(lc.name) if right else None
        l_sheet = lc.sheets[0] if lc.sheets else None
        if not l_sheet:
            continue

        if rc and rc.sheets:
            r_sheet = rc.sheets[0]
            hd_delta = rc.hard_defects_total - lc.hard_defects_total
            rd_delta = rc.readability_score - lc.readability_score
            badge_cls = "good" if (hd_delta < 0 or (hd_delta == 0 and rd_delta > 0.5)) else ("bad" if hd_delta > 0 else "neutral")
            badge_txt = f"HardDef {hd_delta:+d} | Read {rd_delta:+.1f}"
            left_title = f"{left.label}: HardDef={lc.hard_defects_total}, Read={lc.readability_score:.1f}, Wire={lc.wire_vs_label_ratio:.2f}"
            right_title = f"{right.label}: HardDef={rc.hard_defects_total}, Read={rc.readability_score:.1f}, Wire={rc.wire_vs_label_ratio:.2f}"
            left_diag = _read_svg_inline(l_sheet.diagnostic_svg_path)
            left_clean = _read_svg_inline(l_sheet.clean_svg_path)
            right_diag = _read_svg_inline(r_sheet.diagnostic_svg_path)
            right_clean = _read_svg_inline(r_sheet.clean_svg_path)
        else:
            badge_cls = "good" if lc.hard_defects_total == 0 else "bad"
            badge_txt = f"HardDef={lc.hard_defects_total} | Read={lc.readability_score:.1f}"
            left_title = f"{left.label} ({l_sheet.sheet_name}): HardDef={l_sheet.hard_defects_total}, Read={l_sheet.readability_score:.1f}"
            left_diag = _read_svg_inline(l_sheet.diagnostic_svg_path)
            left_clean = _read_svg_inline(l_sheet.clean_svg_path)
            if lc.human_ref:
                right_title = f"Human Ref ({lc.human_ref.sheet_name}): HardDef={lc.human_ref.hard_defects_total}, Read={lc.human_ref.readability_score:.1f}"
                right_diag = _read_svg_inline(lc.human_ref.diagnostic_svg_path)
                right_clean = _read_svg_inline(lc.human_ref.clean_svg_path)
            else:
                right_title = f"Clean KiCad Render ({l_sheet.sheet_name})"
                right_diag = left_clean
                right_clean = left_clean

        defects_li = "".join(
            f"<li><code>[{html.escape(d['category'])}]</code> {html.escape(d['message'])}</li>"
            for d in (rc.sheets[0].top_defects if (rc and rc.sheets) else l_sheet.top_defects)[:6]
        )
        defects_block = f'<ul class="defects">{defects_li}</ul>' if defects_li else '<div class="clean-note">Zero hard defects</div>'

        cards_html.append(
            f"""
            <section class="card">
              <div class="card-head">
                <div>
                  <h2>{html.escape(lc.name)}</h2>
                  <p class="desc">{html.escape(lc.description)}</p>
                </div>
                <span class="badge {badge_cls}">{html.escape(badge_txt)}</span>
              </div>
              <div class="grid">
                <div class="pane">
                  <div class="pane-title">{html.escape(left_title)}</div>
                  <div class="svg-wrap view-diag">{left_diag}</div>
                  <div class="svg-wrap view-clean" style="display:none">{left_clean}</div>
                </div>
                <div class="pane">
                  <div class="pane-title">{html.escape(right_title)}</div>
                  <div class="svg-wrap view-diag">{right_diag}</div>
                  <div class="svg-wrap view-clean" style="display:none">{right_clean}</div>
                </div>
              </div>
              {defects_block}
            </section>
            """
        )

    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>{html.escape(title)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; padding: 20px; background: #0f172a; color: #e2e8f0; }}
  header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; border-bottom: 1px solid #334155; padding-bottom: 12px; }}
  h1 {{ margin: 0; font-size: 20px; }}
  .controls button {{ background: #1e293b; color: #e2e8f0; border: 1px solid #475569; padding: 6px 12px; border-radius: 6px; cursor: pointer; margin-left: 8px; }}
  .controls button.active {{ background: #2563eb; border-color: #3b82f6; }}
  .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 14px; margin-bottom: 18px; }}
  .card-head {{ display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 10px; }}
  .card-head h2 {{ margin: 0; font-size: 16px; }}
  .desc {{ margin: 3px 0 0; font-size: 12px; color: #94a3b8; }}
  .badge {{ padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; }}
  .badge.good {{ background: #14532d; color: #86efac; }}
  .badge.bad {{ background: #7f1d1d; color: #fca5a5; }}
  .badge.neutral {{ background: #334155; color: #cbd5e1; }}
  .grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
  .pane {{ background: #0b1120; border: 1px solid #334155; border-radius: 8px; overflow: hidden; }}
  .pane-title {{ padding: 6px 10px; font-size: 12px; font-weight: 600; background: #172033; border-bottom: 1px solid #334155; }}
  .svg-wrap {{ background: #ffffff; padding: 6px; overflow: auto; max-height: 460px; }}
  .svg-wrap svg {{ width: 100%; height: auto; display: block; }}
  .defects {{ margin: 10px 0 0; padding-left: 18px; font-size: 12px; color: #fca5a5; }}
  .clean-note {{ margin-top: 8px; font-size: 12px; color: #86efac; }}
  .empty {{ padding: 30px; text-align: center; color: #64748b; font-size: 12px; }}
</style>
</head>
<body>
  <header>
    <h1>{html.escape(title)}</h1>
    <div class="controls">
      <button id="btn-diag" class="active" onclick="setMode('diag')">Diagnostic Overlay</button>
      <button id="btn-clean" onclick="setMode('clean')">Clean KiCad Render</button>
    </div>
  </header>
  {"".join(cards_html)}
  <script>
    function setMode(mode) {{
      document.querySelectorAll('.view-diag').forEach(el => el.style.display = mode === 'diag' ? 'block' : 'none');
      document.querySelectorAll('.view-clean').forEach(el => el.style.display = mode === 'clean' ? 'block' : 'none');
      document.getElementById('btn-diag').classList.toggle('active', mode === 'diag');
      document.getElementById('btn-clean').classList.toggle('active', mode === 'clean');
    }}
  </script>
</body>
</html>
"""
    out.write_text(doc, encoding="utf-8")
    return out
