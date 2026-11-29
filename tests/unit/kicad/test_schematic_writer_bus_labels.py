"""Fast check that the schematic writer gives bus members LOCAL pin labels."""

from pathlib import Path

from circuit_synth import Bus, Component, Net, circuit
from circuit_synth.core.bus import BusRef
from circuit_synth.kicad.sch_gen.circuit_loader import Net as LoadedNet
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


def test_sheet_pin_stub_avoids_sheet_obstacles_but_not_its_own_sheet() -> None:
    """Parent-side stubs clear components and other sheets (finding 2)."""
    from circuit_synth.kicad.sch_gen import bus_drawing
    from circuit_synth.kicad.sch_gen.local_wiring.geometry import Rect

    x, y = 101.6, 50.8
    default = bus_drawing._default_lead("D[0..3]")
    own_sheet = Rect(76.2, 40.64, x, 76.2)
    # A component box the default stub's run (down from the lead end) hits.
    part = Rect(x + default - 1.27, y + 2.54, x + default + 5.08, y + 12.7)
    # The same box above, so the stub cannot just turn up instead.
    above = Rect(part.x1, y - 12.7, part.x2, y - 2.54)

    writer = SchematicWriter.__new__(SchematicWriter)
    writer._bus_label_texts_cache = {}
    writer._bus_obstacles = lambda exclude_refs=frozenset(): (
        [own_sheet, part, above],
        {},
    )
    members = ["D0", "D1", "D2", "D3"]
    ((label, drawing),) = writer._sheet_pin_stubs([(x, y, "D[0..3]", members)])

    assert label == "D[0..3]"
    lead = drawing.bus_segments[0]
    assert lead[0] == x and abs(lead[2] - lead[0]) >= default + 2.54 - 1e-6
    assert not any(r.intersects(part) for r in bus_drawing.drawing_rects(drawing))


def test_child_stub_has_no_entry_for_pass_through_member(tmp_path: Path) -> None:
    """A member only passing through a sheet into its child gets no entry (R5).

    The loader lists only nets with a pin on a sheet, so the pass-through
    net D2 is added to ``mid`` by hand, as a netlist naming it would.
    """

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

    json_path = tmp_path / "top.json"
    top().generate_json_netlist(str(json_path))
    _, subs = load_circuit_hierarchy(str(json_path))
    mid_circ = subs["mid"]
    d2 = LoadedNet("D2")
    d2.bus = BusRef("D", 3, 2)
    if isinstance(mid_circ.nets, dict):
        mid_circ.nets["D2"] = d2
    else:
        mid_circ.nets.append(d2)

    writer = SchematicWriter(mid_circ, subs, {})
    writer._add_components()
    writer._place_components()
    writer._add_pin_level_net_labels()
    writer._add_subcircuit_sheets()
    writer._add_bus_drawings()

    data = writer.schematic._data
    assert "D2" not in {lbl["text"] for lbl in data.get("labels", [])}
    # One drawing joins the hierarchical label to the leaf's sheet pin:
    # D0 and D1 get one entry each.
    assert len(data.get("bus_entries", [])) == 2
