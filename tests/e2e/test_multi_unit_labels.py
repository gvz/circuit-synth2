"""Net labels of a multi-unit part must sit on the unit that owns the pin."""

import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from circuit_synth import Component, Net, circuit


TWO_UNIT_LIB = """(kicad_symbol_lib (version 20231120) (generator test)
  (symbol "DUAL" (in_bom yes) (on_board yes)
    (property "Reference" "U" (at 0 0 0))
    (property "Value" "DUAL" (at 0 0 0))
    (property "Footprint" "" (at 0 0 0))
    (symbol "DUAL_1_1"
      (rectangle (start -5.08 5.08) (end 5.08 -5.08))
      (pin passive line (at -7.62 2.54 0) (length 2.54) (name "A_IN") (number "1"))
      (pin passive line (at 7.62 2.54 180) (length 2.54) (name "A_OUT") (number "2")))
    (symbol "DUAL_2_1"
      (rectangle (start -5.08 5.08) (end 5.08 -5.08))
      (pin passive line (at -7.62 2.54 0) (length 2.54) (name "B_IN") (number "3"))
      (pin passive line (at 7.62 2.54 180) (length 2.54) (name "B_OUT") (number "4")))))
"""


def test_multi_unit_pin_labels_land_on_their_own_unit(
    tmp_path: Path, monkeypatch, private_symbol_library
):
    if shutil.which("kicad-cli") is None:
        pytest.skip("kicad-cli not available")
    monkeypatch.chdir(tmp_path)
    private_symbol_library("Dual", TWO_UNIT_LIB)

    @circuit(name="mu")
    def mu():
        u = Component(
            symbol="Dual:DUAL",
            ref="U1",
            footprint="Resistor_SMD:R_0603_1608Metric",
        )
        u[1] += Net("A_I")
        u[2] += Net("A_O")
        u[3] += Net("B_I")
        u[4] += Net("B_O")

    mu().generate_kicad_project("mu", generate_pcb=False)
    sch = tmp_path / "mu" / "mu.kicad_sch"
    out = tmp_path / "n.xml"
    subprocess.run(
        [
            "kicad-cli",
            "sch",
            "export",
            "netlist",
            "--format",
            "kicadxml",
            "--output",
            str(out),
            str(sch),
        ],
        check=True,
        capture_output=True,
    )
    pins = {}
    for net in ET.parse(out).getroot().findall("./nets/net"):
        for node in net.findall("node"):
            pins[node.get("pin")] = net.get("name").lstrip("/")
    assert pins == {"1": "A_I", "2": "A_O", "3": "B_I", "4": "B_O"}
