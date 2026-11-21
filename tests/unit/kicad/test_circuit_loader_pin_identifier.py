"""Regression tests: net connections must identify pins by their unique number.

Pin names are not unique (unnamed pins are "" or "~", ICs repeat names like
"GND"). Resolving a connection by name made every unnamed pin resolve to the
first pin of the symbol, placing all labels of a resistor on pin 1.
"""

import json
from pathlib import Path

from circuit_synth.kicad.sch_gen.circuit_loader import load_circuit_hierarchy
from circuit_synth.kicad.sch_gen.schematic_writer import find_pin_by_identifier


def _write_circuit(tmp_path: Path, nets: dict) -> Path:
    data = {"name": "t", "components": {}, "nets": nets, "subcircuits": []}
    path = tmp_path / "t.json"
    path.write_text(json.dumps(data))
    return path


def _node(ref: str, number: str, name: str) -> dict:
    return {"component": ref, "pin": {"number": number, "name": name}}


def _connections(tmp_path: Path, nets: dict) -> dict:
    top, _ = load_circuit_hierarchy(str(_write_circuit(tmp_path, nets)))
    return {net.name: net.connections for net in top.nets}


def test_unnamed_pins_use_pin_number(tmp_path: Path) -> None:
    conns = _connections(
        tmp_path,
        {
            "A": {"nodes": [_node("R1", "1", "")]},
            "B": {"nodes": [_node("R1", "2", "")]},
        },
    )
    assert conns == {"A": [("R1", "1")], "B": [("R1", "2")]}


def test_duplicate_pin_names_use_pin_number(tmp_path: Path) -> None:
    conns = _connections(
        tmp_path,
        {"GND": {"nodes": [_node("U1", "4", "GND"), _node("U1", "8", "GND")]}},
    )
    assert conns == {"GND": [("U1", "4"), ("U1", "8")]}


def test_name_used_when_number_missing(tmp_path: Path) -> None:
    conns = _connections(
        tmp_path, {"SDA": {"nodes": [{"component": "U1", "pin": {"name": "SDA"}}]}}
    )
    assert conns == {"SDA": [("U1", "SDA")]}


def test_find_pin_does_not_match_empty_identifier() -> None:
    pins = [{"number": "1", "name": ""}, {"number": "2", "name": ""}]
    assert find_pin_by_identifier(pins, "") is None
    assert find_pin_by_identifier(pins, "2") == pins[1]
