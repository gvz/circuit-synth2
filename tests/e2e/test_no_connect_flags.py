"""Component.no_connect() puts KiCad no-connect flags on the marked pins."""

import json
import shutil
import subprocess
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


def _unconnected_pins(erc_json: Path) -> set:
    report = json.loads(erc_json.read_text())
    found = set()
    for sheet in report.get("sheets", []):
        for v in sheet.get("violations", []):
            if v["type"] == "pin_not_connected":
                for item in v["items"]:
                    found.add(item["description"].split(" [")[0])
    return found


def test_no_connect_flags_silence_erc_only_for_marked_pins(
    tmp_path, monkeypatch, private_symbol_library
):
    if shutil.which("kicad-cli") is None:
        pytest.skip("kicad-cli not available")
    monkeypatch.chdir(tmp_path)
    private_symbol_library("Dual", TWO_UNIT_LIB)

    @circuit(name="nc")
    def nc():
        u = Component(
            symbol="Dual:DUAL", ref="U1", footprint="Resistor_SMD:R_0603_1608Metric"
        )
        u[1] += Net("A_I")
        u[2] += Net("A_O")
        u.no_connect(4)  # unit 2 pin; pin 3 deliberately left floating

        with pytest.raises(ValueError):
            u[4] += Net("X")

    nc().generate_kicad_project("nc", generate_pcb=False)
    sch = tmp_path / "nc" / "nc.kicad_sch"
    assert sch.read_text().count("(no_connect") == 1
    erc = tmp_path / "erc.json"
    subprocess.run(
        [
            "kicad-cli",
            "sch",
            "erc",
            "--format",
            "json",
            "--severity-error",
            "--output",
            str(erc),
            str(sch),
        ],
        capture_output=True,
    )
    unconnected = _unconnected_pins(erc)
    assert "Symbol U1 Pin 3" in unconnected
    assert "Symbol U1 Pin 4" not in unconnected
