"""End-to-end checks for Stage 1 bus stubs drawn at sheet boundaries.

Every test generates the same design twice into ``tmp_path``: once with
``bus_drawing.ENABLED = False`` (today's label-only output, the baseline) and
once with stubs enabled, then compares ERC and the kicad-cli netlist.
"""

import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable, Dict, FrozenSet, Tuple

import pytest

from circuit_synth import Bus, Component, Net, circuit
from circuit_synth.kicad.sch_gen import bus_drawing
from circuit_synth.quality_assurance.schematic_eval.metrics import evaluate_schematic

pytestmark = pytest.mark.skipif(
    shutil.which("kicad-cli") is None, reason="kicad-cli not available"
)

R = dict(symbol="Device:R", footprint="Resistor_SMD:R_0603_1608Metric")


def _kicad_check(project_dir: Path, top: str) -> Tuple[int, Dict[str, FrozenSet[str]]]:
    """Return (ERC violation count over all sheets, net name -> {"REF.PIN"})."""
    sch = project_dir / f"{top}.kicad_sch"
    erc = project_dir / "erc.json"
    subprocess.run(
        [
            "kicad-cli",
            "sch",
            "erc",
            "--severity-all",
            "--format",
            "json",
            "-o",
            str(erc),
            str(sch),
        ],
        check=True,
        capture_output=True,
    )
    report = json.loads(erc.read_text())
    violations = sum(len(s.get("violations", [])) for s in report.get("sheets", []))

    xml = project_dir / "net.xml"
    subprocess.run(
        [
            "kicad-cli",
            "sch",
            "export",
            "netlist",
            "--format",
            "kicadxml",
            "-o",
            str(xml),
            str(sch),
        ],
        check=True,
        capture_output=True,
    )
    nets: Dict[str, FrozenSet[str]] = {}
    for net in ET.parse(xml).getroot().findall("./nets/net"):
        nets[net.get("name")] = frozenset(
            f"{n.get('ref')}.{n.get('pin')}" for n in net.findall("node")
        )
    return violations, nets


def _generate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    make_top: Callable[[], Callable],
    name: str,
    enabled: bool,
) -> Path:
    """Generate ``make_top()()`` as project ``name`` with stubs on or off."""
    work = tmp_path / ("on" if enabled else "off")
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(bus_drawing, "ENABLED", enabled)
    make_top()().generate_kicad_project(
        project_name=name, generate_pcb=False, update_source_refs=False
    )
    return work / name


def _both(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    make_top: Callable[[], Callable],
    name: str,
) -> Tuple[Path, Path]:
    """Generate baseline (stubs off) and drawn (stubs on) projects."""
    base = _generate(tmp_path, monkeypatch, make_top, name, enabled=False)
    drawn = _generate(tmp_path, monkeypatch, make_top, name, enabled=True)
    return base, drawn


def _four_bit() -> Callable:
    """The spec's design: Bus("D", 4), 4 x 10k on top, 4 x 1k in a child."""

    @circuit(name="child")
    def child(data):
        gnd = Net("GND_C")
        for n in data:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="top")
    def top():
        data = Bus("D", 4)
        gnd = Net("GND_T")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd
        child(data)

    return top


_NUM = r"(-?[0-9.]+)"


def _count(sch: str, token: str) -> int:
    """Number of ``(token ...)`` elements in ``sch`` (whitespace after the token)."""
    return len(re.findall(rf"\({token}\s", sch))


def _bus_endpoints(sch: str) -> set:
    """All (x, y) end points of ``(bus (pts ...))`` segments in ``sch``."""
    points = set()
    for m in re.finditer(r"\(bus\s+\(pts\s+(.*?)\)\s*\)", sch, re.S):
        for xy in re.finditer(rf"\(xy {_NUM} {_NUM}\)", m.group(1)):
            points.add((round(float(xy.group(1)), 2), round(float(xy.group(2)), 2)))
    return points


def test_hierarchical_bus_is_drawn(tmp_path: Path, monkeypatch) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _four_bit, "b4")

    top_sch = (drawn / "top.kicad_sch").read_text()
    child_sch = (drawn / "child.kicad_sch").read_text()
    assert _count(top_sch, "bus") >= 1
    assert _count(top_sch, "bus_entry") == 4
    assert _count(child_sch, "bus") >= 1
    assert _count(child_sch, "bus_entry") == 4

    m = re.search(
        rf'\(hierarchical_label "D\[0\.\.3\]".*?\(at {_NUM} {_NUM}', child_sch, re.S
    )
    assert m, "child has no D[0..3] hierarchical label"
    at = (round(float(m.group(1)), 2), round(float(m.group(2)), 2))
    assert at in _bus_endpoints(child_sch), (at, _bus_endpoints(child_sch))

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _siblings() -> Callable:
    """top -> mcu(data), mem(data); top itself has no components."""

    @circuit(name="mcu")
    def mcu(data):
        gnd = Net("GND_U")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="mem")
    def mem(data):
        gnd = Net("GND_M")
        for n in data:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="top")
    def top():
        data = Bus("D", 2)
        mcu(data)
        mem(data)

    return top


def test_sibling_only_bus_gets_bare_stubs(tmp_path: Path, monkeypatch) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _siblings, "sib")

    top_sch = (drawn / "top.kicad_sch").read_text()
    assert _count(top_sch, "bus") == 2
    assert _count(top_sch, "bus_entry") == 0
    assert top_sch.count('(label "D[0..1]"') == 2

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _neighbours() -> Callable:
    """A child with a 4-bit bus plus plain shared nets above and below its pin."""

    @circuit(name="periph")
    def periph(data, alpha, mid, zulu):
        gnd = Net("GND_P")
        for n in [*data, alpha, mid, zulu]:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="top")
    def top():
        data = Bus("D", 4)
        # Pins are sorted by name: ALPHA_LONG_NET, D[0..3], MID_NET, ZULU_NET
        alpha = Net("ALPHA_LONG_NET")
        mid = Net("MID_NET")
        zulu = Net("ZULU_NET")
        gnd = Net("GND_T")
        for n in [*data, alpha, mid, zulu]:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd
        periph(data, alpha, mid, zulu)

    return top


def test_parent_stub_clears_neighbour_pins(tmp_path: Path, monkeypatch) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _neighbours, "nb")

    base_eval = evaluate_schematic(base / "top.kicad_sch", run_erc_check=True)
    drawn_eval = evaluate_schematic(drawn / "top.kicad_sch", run_erc_check=True)
    assert drawn_eval.tier0.passed, drawn_eval.tier0
    assert drawn_eval.hard_defects.total <= base_eval.hard_defects.total, [
        d.message for d in drawn_eval.defects if d.severity == "hard"
    ]

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _wide() -> Callable:
    """A 32-bit bus passed to a child."""

    @circuit(name="child")
    def child(data):
        gnd = Net("GND_C")
        for n in data:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="top")
    def top():
        data = Bus("D", 32)
        gnd = Net("GND_T")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd
        child(data)

    return top


def test_wide_bus_stays_in_frame(tmp_path: Path, monkeypatch) -> None:
    drawn = _generate(tmp_path, monkeypatch, _wide, "wide", enabled=True)

    for name in ("top", "child"):
        text = (drawn / f"{name}.kicad_sch").read_text()
        assert _count(text, "bus_entry") == 32, name
        report = evaluate_schematic(drawn / f"{name}.kicad_sch", run_erc_check=False)
        assert report.tier0.out_of_frame_count == 0, (name, report.tier0)
        assert report.tier0.off_grid_count == 0, (name, report.tier0)


def _pass_through() -> Callable:
    """top -> mid -> leaf; mid uses only D1, D0 and D2 pass through to leaf."""

    @circuit(name="leaf")
    def leaf(data):
        gnd = Net("GND_L")
        for n in data:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="mid")
    def mid(data):
        r = Component(ref="R", value="4k7", **R)
        r[1] += data[1]
        r[2] += data[0]
        leaf(data)

    @circuit(name="top")
    def top():
        data = Bus("D", 3)
        gnd = Net("GND_T")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd
        mid(data)

    return top


def test_pass_through_member_stays_on_the_bus(tmp_path: Path, monkeypatch) -> None:
    """A member with no pin on the middle sheet gets no entry or label there.

    KiCad 10 reports ``label_dangling`` for a member label on a sheet where
    no pin uses that member, even with a same-named partner label on the
    sheet. So D2 passes through mid inside the bus only.
    """
    base, drawn = _both(tmp_path, monkeypatch, _pass_through, "pt")

    mid_sch = (drawn / "mid.kicad_sch").read_text()
    # Child-side stub and parent-side stub at the leaf pin: D0 and D1 each.
    assert _count(mid_sch, "bus_entry") == 4
    assert '(label "D2"' not in mid_sch

    erc, nets = _kicad_check(drawn, "top")
    base_erc, base_nets = _kicad_check(base, "top")
    assert erc == 0, erc
    assert nets == base_nets
