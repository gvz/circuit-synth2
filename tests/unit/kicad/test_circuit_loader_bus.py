"""Regression tests: the schematic loader reads bus membership from the netlist JSON."""

import json
from pathlib import Path

from circuit_synth.core.bus import BusRef
from circuit_synth.kicad.sch_gen.circuit_loader import load_circuit_hierarchy


def _write_circuit(tmp_path: Path, nets: dict) -> Path:
    data = {"name": "t", "components": {}, "nets": nets, "subcircuits": []}
    path = tmp_path / "t.json"
    path.write_text(json.dumps(data))
    return path


def _load_nets(tmp_path: Path, nets: dict) -> dict:
    top, _ = load_circuit_hierarchy(str(_write_circuit(tmp_path, nets)))
    return {net.name: net for net in top.nets}


def test_loader_reads_bus(tmp_path: Path) -> None:
    nets = _load_nets(
        tmp_path,
        {"D1": {"nodes": [], "bus": {"name": "D", "width": 2, "index": 1}}},
    )
    assert nets["D1"].bus == BusRef("D", 2, 1)


def test_loader_without_bus_key(tmp_path: Path) -> None:
    nets = _load_nets(
        tmp_path,
        {
            "VCC": {"nodes": [], "is_power": True},
            "OLD": [{"component": "R1", "pin": {"number": "1", "name": ""}}],
        },
    )
    assert nets["VCC"].bus is None
    assert nets["OLD"].bus is None
