"""End-to-end tests: draw_wires=True schematics are electrically identical to the circuit."""

import re
import shutil
from typing import List, Tuple

import pytest

from circuit_synth.kicad.schematic import text_flow_placement

from .kicad_oracle import (
    generate,
    kicad_pin_partition,
    python_pin_partition,
    strip_uuids,
)
from .wiring_fixtures import FIXTURES

pytestmark = pytest.mark.skipif(
    shutil.which("kicad-cli") is None, reason="kicad-cli not installed"
)

LABEL = r'\((?:hierarchical_label|label|global_label) "{}"'


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_wire_mode_matches_python_netlist(name, tmp_path):
    proj = generate(FIXTURES[name], tmp_path, draw_wires=True)
    assert kicad_pin_partition(proj.root_sch) == python_pin_partition(proj.json_path)


def test_divider_adj_is_wired_not_labelled(tmp_path):
    proj = generate(FIXTURES["divider_feedback"], tmp_path, draw_wires=True)
    text = proj.root_sch.read_text()
    assert text.count("(wire") >= 2
    # internal, fully wired -> no label (pin names in lib_symbols also contain "ADJ")
    assert not re.search(LABEL.format("ADJ"), text)


def test_wired_net_two_groups_forms_two_real_groups(tmp_path, monkeypatch):
    """J1 must become a real hub group (via its own satellite C3), not stay
    ungrouped for lack of a satellite. Otherwise this fixture never actually
    exercises a net with a pin in two different groups on the same sheet,
    and the label assertions below would be checking a single-group
    schematic that happens to also contain an unrelated, ungrouped J1.
    """
    calls: List[List[Tuple[str, float, float]]] = []
    orig = text_flow_placement.place_with_text_flow

    def spy(items, *args, **kwargs):
        calls.append(list(items))
        return orig(items, *args, **kwargs)

    monkeypatch.setattr(text_flow_placement, "place_with_text_flow", spy)
    generate(FIXTURES["wired_net_two_groups"], tmp_path, draw_wires=True)
    keys = {k for items in calls for k, _, _ in items}
    assert {"GROUP_U1", "GROUP_J1"} <= keys
    assert "J1_U1" not in keys


def test_shared_net_keeps_one_label(tmp_path):
    """VOUT is wired inside U1's group (U1.VO<->R1) and also lands on a pin
    inside J1's group (J1.1). Each group's own wire run needs its own VOUT
    label so the two otherwise-disconnected wire islands resolve to one net
    by name; the fully-internal nets of each group (ADJ inside U1's group,
    J_A/J_B inside J1's group) must not get a label.
    """
    proj = generate(FIXTURES["wired_net_two_groups"], tmp_path, draw_wires=True)
    text = proj.root_sch.read_text()
    assert len(re.findall(LABEL.format("VOUT"), text)) == 2
    for internal in ("ADJ", "J_A", "J_B"):
        assert not re.search(LABEL.format(internal), text)


def test_adjacent_pins_wire_what_fits(tmp_path):
    proj = generate(FIXTURES["adjacent_pins"], tmp_path, draw_wires=True)
    # demotion allowed, but not of everything
    assert proj.root_sch.read_text().count("(wire") >= 1


def test_no_hub_identical_to_label_mode(tmp_path):
    a = generate(FIXTURES["no_hub"], tmp_path / "a")
    b = generate(FIXTURES["no_hub"], tmp_path / "b", draw_wires=True)
    assert strip_uuids(a.root_sch.read_text()) == strip_uuids(b.root_sch.read_text())


def test_wire_mode_writes_junctions(tmp_path):
    # VOUT's label stub leaves a wire mid-segment, which needs a junction
    proj = generate(FIXTURES["wired_net_two_groups"], tmp_path, draw_wires=True)
    assert "(junction" in proj.root_sch.read_text()


def test_rotated_satellite_pins_match_kicad(tmp_path):
    # divider_feedback rotates R1 (90 or 270); a mirrored rotation convention
    # swaps its pins, which the oracle would report as a split VOUT/ADJ
    proj = generate(FIXTURES["divider_feedback"], tmp_path, draw_wires=True)
    text = proj.root_sch.read_text()
    assert re.search(r'\(lib_id "Device:R"\)\s*\(at \S+ \S+ (?:90|270)\)', text)
    assert kicad_pin_partition(proj.root_sch) == python_pin_partition(proj.json_path)


def test_group_items_go_through_text_flow(tmp_path, monkeypatch):
    calls: List[List[Tuple[str, float, float]]] = []
    orig = text_flow_placement.place_with_text_flow

    def spy(items, *args, **kwargs):
        calls.append(list(items))
        return orig(items, *args, **kwargs)

    monkeypatch.setattr(text_flow_placement, "place_with_text_flow", spy)
    generate(FIXTURES["divider_feedback"], tmp_path, draw_wires=True)
    keys = [k for items in calls for k, _, _ in items]
    assert "GROUP_U1" in keys
    assert not {"U1_U1", "R1_U1", "R2_U1"} & set(keys)
