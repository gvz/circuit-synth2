"""End-to-end check of vector bus generation using kicad-cli's netlister."""

import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, Set

import pytest

from circuit_synth import Bus, Component, Net, circuit

R = dict(symbol="Device:R", footprint="Resistor_SMD:R_0603_1608Metric")


def _netlist_pin1_nets(xml_path: Path) -> Dict[str, Set[str]]:
    """Map net name -> refs of resistors whose pin 1 is on that net."""
    root = ET.parse(xml_path).getroot()
    values = {
        c.get("ref"): c.findtext("value") for c in root.findall("./components/comp")
    }
    result: Dict[str, Set[str]] = {}
    for net in root.findall("./nets/net"):
        refs = {
            n.get("ref")
            for n in net.findall("node")
            if n.get("pin") == "1" and values.get(n.get("ref")) in ("10k", "1k")
        }
        if refs:
            result[net.get("name")] = refs
    result["__values__"] = {f"{r}={v}" for r, v in values.items()}
    return result


def test_bus_generation_end_to_end(tmp_path: Path, monkeypatch) -> None:
    if shutil.which("kicad-cli") is None:
        pytest.skip("kicad-cli not available")
    monkeypatch.chdir(tmp_path)

    @circuit(name="child")
    def child(data):
        r1 = Component(ref="R", value="1k", **R)
        r2 = Component(ref="R", value="1k", **R)
        gnd = Net("GND_C")
        r1[1] += data[0]
        r1[2] += gnd
        r2[1] += data[1]
        r2[2] += gnd

    @circuit(name="top")
    def top():
        data = Bus("D", 2)
        r1 = Component(ref="R", value="10k", **R)
        r2 = Component(ref="R", value="10k", **R)
        gnd = Net("GND_T")
        r1[1] += data[0]
        r1[2] += gnd
        r2[1] += data[1]
        r2[2] += gnd
        child(data)

    top().generate_kicad_project(
        project_name="bus", generate_pcb=False, update_source_refs=False
    )

    top_sch = (tmp_path / "bus" / "top.kicad_sch").read_text()
    child_sch = (tmp_path / "bus" / "child.kicad_sch").read_text()
    assert top_sch.count('(pin "D[0..1]"') == 1
    assert '(pin "D0"' not in top_sch
    assert '(pin "D1"' not in top_sch
    assert '(hierarchical_label "D[0..1]"' in child_sch
    assert '(label "D0"' in child_sch
    assert '(label "D1"' in child_sch
    assert '(hierarchical_label "D0"' not in child_sch
    assert '(hierarchical_label "D1"' not in child_sch

    out = tmp_path / "out.xml"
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
            str(tmp_path / "bus" / "top.kicad_sch"),
        ],
        check=True,
        capture_output=True,
    )
    nets = _netlist_pin1_nets(out)
    values = dict(s.split("=") for s in nets.pop("__values__"))
    assert len(nets) == 2, nets
    groups = list(nets.values())
    for refs in groups:
        assert sorted(values[r] for r in refs) == ["10k", "1k"], (refs, values)
    assert groups[0].isdisjoint(groups[1])


def test_bus_shared_only_between_siblings(tmp_path: Path, monkeypatch) -> None:
    """A bus the parent only passes to two children still connects them."""
    if shutil.which("kicad-cli") is None:
        pytest.skip("kicad-cli not available")
    monkeypatch.chdir(tmp_path)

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

    top().generate_kicad_project(
        project_name="sib", generate_pcb=False, update_source_refs=False
    )

    proj = tmp_path / "sib"
    top_sch = (proj / "top.kicad_sch").read_text()
    assert top_sch.count('(pin "D[0..1]"') == 2
    for name in ("mcu", "mem"):
        child_sch = (proj / f"{name}.kicad_sch").read_text()
        assert '(hierarchical_label "D[0..1]"' in child_sch, name

    out = tmp_path / "out.xml"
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
            str(proj / "top.kicad_sch"),
        ],
        check=True,
        capture_output=True,
    )
    nets = _netlist_pin1_nets(out)
    values = dict(s.split("=") for s in nets.pop("__values__"))
    assert len(nets) == 2, nets
    groups = list(nets.values())
    for refs in groups:
        assert sorted(values[r] for r in refs) == ["10k", "1k"], (refs, values)
    assert groups[0].isdisjoint(groups[1])
