"""Fast check that the schematic writer gives bus members LOCAL pin labels."""

from pathlib import Path

from circuit_synth import Bus, Component, Net, circuit
from circuit_synth.kicad.sch_gen.circuit_loader import load_circuit_hierarchy
from circuit_synth.kicad.sch_gen.schematic_writer import SchematicWriter

R = dict(symbol="Device:R", footprint="Resistor_SMD:R_0603_1608Metric")


def test_bus_member_pin_labels_are_local(tmp_path: Path) -> None:
    @circuit(name="top")
    def top():
        data = Bus("D", 2)
        gnd = Net("GND_T")
        for n in data:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    json_path = tmp_path / "top.json"
    top().generate_json_netlist(str(json_path))
    root, subs = load_circuit_hierarchy(str(json_path))

    writer = SchematicWriter(root, subs, {})
    writer._add_components()
    writer._place_components()
    writer._add_pin_level_net_labels()

    data = writer.schematic._data
    local = sorted(lbl["text"] for lbl in data.get("labels", []))
    hier = sorted(lbl["text"] for lbl in data.get("hierarchical_labels", []))
    # Single-sheet design: no parent, so no net gets a hierarchical label.
    assert local == ["D0", "D1", "GND_T", "GND_T"]
    assert hier == []
