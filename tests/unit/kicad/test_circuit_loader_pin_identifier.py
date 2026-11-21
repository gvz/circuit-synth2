"""Net connections loaded from circuit JSON must identify pins uniquely."""

from circuit_synth.kicad.sch_gen.circuit_loader import _parse_circuit


def _resistor_circuit(pin_name: str) -> dict:
    """Two-pin resistor whose pins share the same name (as in KiCad 10 Device:R)."""
    return {
        "name": "loader_pins",
        "components": {
            "R1": {"symbol": "Device:R", "value": "10k", "footprint": ""},
        },
        "nets": {
            "SIG": {
                "nodes": [
                    {
                        "component": "R1",
                        "pin": {"number": "1", "name": pin_name, "type": "passive"},
                    }
                ]
            },
            "GND": {
                "nodes": [
                    {
                        "component": "R1",
                        "pin": {"number": "2", "name": pin_name, "type": "passive"},
                    }
                ]
            },
        },
    }


def _connections(circuit) -> dict:
    nets = circuit.nets.values() if isinstance(circuit.nets, dict) else circuit.nets
    return {net.name: net.connections for net in nets}


def test_empty_pin_names_use_pin_number() -> None:
    circuit = _parse_circuit(_resistor_circuit(""), {})

    assert _connections(circuit) == {"SIG": [("R1", "1")], "GND": [("R1", "2")]}


def test_duplicate_pin_names_use_pin_number() -> None:
    circuit = _parse_circuit(_resistor_circuit("GND"), {})

    assert _connections(circuit) == {"SIG": [("R1", "1")], "GND": [("R1", "2")]}
