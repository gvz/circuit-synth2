"""End-to-end KiCad netlist & ERC verification for DifferentialPair and DifferentialBus."""

import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, Set

import pytest

from circuit_synth import Bus, Component, DifferentialBus, DifferentialPair, Net, circuit
from circuit_synth.core.differential_pair import is_differential_pair_net_name

R = dict(symbol="Device:R", footprint="Resistor_SMD:R_0603_1608Metric")


def _export_netlist_and_erc(top_sch: Path, tmp_path: Path):
    xml_out = tmp_path / "netlist.xml"
    erc_out = tmp_path / "erc.json"
    subprocess.run(
        [
            "kicad-cli",
            "sch",
            "export",
            "netlist",
            "--format",
            "kicadxml",
            "-o",
            str(xml_out),
            str(top_sch),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "kicad-cli",
            "sch",
            "erc",
            "--format",
            "json",
            "-o",
            str(erc_out),
            str(top_sch),
        ],
        capture_output=True,
    )
    erc_data = json.loads(erc_out.read_text())
    violations = [
        v for sheet in erc_data.get("sheets", []) for v in sheet.get("violations", [])
    ]
    return xml_out, violations


def _netlist_pin1_nets(xml_path: Path) -> Dict[str, Set[str]]:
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


def test_differential_pair_parent_child_end_to_end(tmp_path: Path, monkeypatch) -> None:
    if shutil.which("kicad-cli") is None:
        pytest.skip("kicad-cli not available")
    monkeypatch.chdir(tmp_path)

    @circuit(name="phy")
    def phy(usb: DifferentialPair):
        r1 = Component(ref="R", value="1k", **R)
        r2 = Component(ref="R", value="1k", **R)
        gnd = Net("GND_C")
        r1[1] += usb.p
        r1[2] += gnd
        r2[1] += usb.n
        r2[2] += gnd

    @circuit(name="top")
    def top():
        usb = DifferentialPair("USB", impedance=90)
        r1 = Component(ref="R", value="10k", **R)
        r2 = Component(ref="R", value="10k", **R)
        gnd = Net("GND_T")
        r1[1] += usb.p
        r1[2] += gnd
        r2[1] += usb.n
        r2[2] += gnd
        phy(usb)

    top().generate_kicad_project(
        project_name="dp_single", generate_pcb=False, update_source_refs=False
    )

    proj = tmp_path / "dp_single"
    top_sch = (proj / "top.kicad_sch").read_text()
    phy_sch = (proj / "phy.kicad_sch").read_text()
    assert '(pin "USB_P"' in top_sch
    assert '(pin "USB_N"' in top_sch
    assert '(hierarchical_label "USB_P"' in phy_sch
    assert '(hierarchical_label "USB_N"' in phy_sch

    xml_out, violations = _export_netlist_and_erc(proj / "top.kicad_sch", tmp_path)
    assert violations == [], violations

    nets = _netlist_pin1_nets(xml_out)
    values = dict(s.split("=") for s in nets.pop("__values__"))
    assert set(nets.keys()) == {"/USB_P", "/USB_N"}
    for net_name, refs in nets.items():
        short_name = net_name.rsplit("/", 1)[-1]
        assert is_differential_pair_net_name(short_name), net_name
        assert sorted(values[r] for r in refs) == ["10k", "1k"]


def test_differential_bus_indexed_parent_child_end_to_end(
    tmp_path: Path, monkeypatch
) -> None:
    if shutil.which("kicad-cli") is None:
        pytest.skip("kicad-cli not available")
    monkeypatch.chdir(tmp_path)

    @circuit(name="phy")
    def phy(mdi: DifferentialBus):
        gnd = Net("GND_C")
        for pair in mdi:
            for leg in pair:
                r = Component(ref="R", value="1k", **R)
                r[1] += leg
                r[2] += gnd

    @circuit(name="top")
    def top():
        mdi = DifferentialBus("ETH0_MDI", 4, impedance=100)
        gnd = Net("GND_T")
        for pair in mdi:
            for leg in pair:
                r = Component(ref="R", value="10k", **R)
                r[1] += leg
                r[2] += gnd
        phy(mdi)

    top().generate_kicad_project(
        project_name="dp_mdi", generate_pcb=False, update_source_refs=False
    )

    proj = tmp_path / "dp_mdi"
    # 8 members: drawn as the alias {ETH0_MDI}, members in the project file.
    expected_bus = "{ETH0_MDI}"
    pro = json.loads((proj / "top.kicad_pro").read_text())
    assert pro["schematic"]["bus_aliases"] == {
        "ETH0_MDI": [f"ETH0_MDI{i}_{s}" for i in range(4) for s in "PN"]
    }
    top_sch = (proj / "top.kicad_sch").read_text()
    phy_sch = (proj / "phy.kicad_sch").read_text()
    assert top_sch.count(f'(pin "{expected_bus}"') == 1
    assert '(pin "ETH0_MDI0_P"' not in top_sch
    assert f'(hierarchical_label "{expected_bus}"' in phy_sch
    assert '(label "ETH0_MDI0_P"' in phy_sch
    assert '(label "ETH0_MDI3_N"' in phy_sch
    assert '(hierarchical_label "ETH0_MDI0_P"' not in phy_sch

    xml_out, violations = _export_netlist_and_erc(proj / "top.kicad_sch", tmp_path)
    assert violations == [], violations

    nets = _netlist_pin1_nets(xml_out)
    values = dict(s.split("=") for s in nets.pop("__values__"))
    expected_nets = {f"/ETH0_MDI{i}_{s}" for i in range(4) for s in ("P", "N")}
    assert set(nets.keys()) == expected_nets
    for net_name, refs in nets.items():
        short_name = net_name.rsplit("/", 1)[-1]
        assert is_differential_pair_net_name(short_name), net_name
        assert sorted(values[r] for r in refs) == ["10k", "1k"]


def test_differential_bus_named_lanes_siblings_end_to_end(
    tmp_path: Path, monkeypatch
) -> None:
    if shutil.which("kicad-cli") is None:
        pytest.skip("kicad-cli not available")
    monkeypatch.chdir(tmp_path)

    @circuit(name="mac")
    def mac(sgmii: DifferentialBus):
        gnd = Net("GND_M")
        for leg in sgmii.nets:
            r = Component(ref="R", value="10k", **R)
            r[1] += leg
            r[2] += gnd

    @circuit(name="phy")
    def phy(sgmii: DifferentialBus):
        gnd = Net("GND_P")
        for leg in sgmii.nets:
            r = Component(ref="R", value="1k", **R)
            r[1] += leg
            r[2] += gnd

    @circuit(name="top")
    def top():
        sgmii = Bus.differential("SGMII0", lanes=("TX", "RX"), impedance=100)
        mac(sgmii)
        phy(sgmii)

    top().generate_kicad_project(
        project_name="dp_sib", generate_pcb=False, update_source_refs=False
    )

    proj = tmp_path / "dp_sib"
    expected_bus = "{SGMII0_TX_P SGMII0_TX_N SGMII0_RX_P SGMII0_RX_N}"
    top_sch = (proj / "top.kicad_sch").read_text()
    assert top_sch.count(f'(pin "{expected_bus}"') == 2
    for name in ("mac", "phy"):
        sub_sch = (proj / f"{name}.kicad_sch").read_text()
        assert f'(hierarchical_label "{expected_bus}"' in sub_sch, name

    xml_out, violations = _export_netlist_and_erc(proj / "top.kicad_sch", tmp_path)
    assert violations == [], violations

    nets = _netlist_pin1_nets(xml_out)
    values = dict(s.split("=") for s in nets.pop("__values__"))
    expected_nets = {
        "/SGMII0_TX_P",
        "/SGMII0_TX_N",
        "/SGMII0_RX_P",
        "/SGMII0_RX_N",
    }
    assert set(nets.keys()) == expected_nets
    for net_name, refs in nets.items():
        short_name = net_name.rsplit("/", 1)[-1]
        assert is_differential_pair_net_name(short_name), net_name
        assert sorted(values[r] for r in refs) == ["10k", "1k"]
