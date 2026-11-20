"""End-to-end tests: draw_wires=True schematics are electrically identical to the circuit."""

import re
import shutil
from pathlib import Path
from typing import List, Tuple

import pytest

from circuit_synth.kicad.sch_gen import schematic_writer
from circuit_synth.kicad.schematic import text_flow_placement

from .kicad_oracle import (
    distance_from_point_to_segment,
    generate,
    kicad_pin_partition,
    power_symbol_origins,
    python_pin_partition,
    segment_intersects_rect,
    sheet_symbol_rects,
    strip_uuids,
    wire_segments,
)
from .wiring_fixtures import FIXTURES

pytestmark = pytest.mark.skipif(
    shutil.which("kicad-cli") is None, reason="kicad-cli not installed"
)

LABEL = r'\((?:hierarchical_label|label|global_label) "{}"'
_LABEL_AT = (
    r'\((?:hierarchical_label|label|global_label) "{}"\s*'
    r"(?:\(shape \w+\)\s*)?\(at ([^)]*)\)"
)


def _label_positions(text: str, net: str) -> int:
    """Number of distinct ``(at ...)`` positions labelled with ``net``."""
    return len(set(re.findall(_LABEL_AT.format(re.escape(net)), text, re.S)))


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


def test_wide_header_wires_the_fanned_nets(tmp_path):
    """Long net names block inline placement; the fan column must wire them.

    The 60 mm wire cap leaves part of the header labelled, so the check is a
    floor on wired nets rather than all twelve.
    """
    proj = generate(FIXTURES["wide_header"], tmp_path / "wire", draw_wires=True)
    text = proj.root_sch.read_text()
    label_sch = generate(FIXTURES["wide_header"], tmp_path / "label").root_sch
    assert label_sch.read_text().count("(wire") == 0
    nets = [f"VDD_IO_C_{n}" for n in range(1, 13)]
    wired = [n for n in nets if not re.search(LABEL.format(n), text)]
    assert (
        len(wired) >= 5
    ), f"wires={text.count('(wire')} wired={len(wired)} labelled={12 - len(wired)}"
    assert text.count("(wire") >= len(wired)


def test_no_hub_identical_to_label_mode(tmp_path):
    """R1/R2/C1 have no hub, so the endpoint pin-count floor alone never
    excluded them -- they fail on geometry, not eligibility. Device:R and
    Device:C are drawn vertically, so their pins face up/down straight into
    their own Reference/Value/Footprint text; escaping that keepout needs
    19.05-25.40 mm against MAX_ESCAPE of 10.16 mm, so no pin here can ever
    be a link endpoint regardless of the pin-count relaxation below. This
    assertion stays true after that relaxation for that reason: the
    relaxation changes which *components* qualify, not which *geometry* is
    routable."""
    a = generate(FIXTURES["no_hub"], tmp_path / "a")
    b = generate(FIXTURES["no_hub"], tmp_path / "b", draw_wires=True)
    assert strip_uuids(a.root_sch.read_text()) == strip_uuids(b.root_sch.read_text())


def test_horizontal_two_pin_parts_get_linked(tmp_path):
    """D1 and D2 have two pins each, so before the endpoint relaxation
    neither qualified. Their pins face sideways, so unlike no_hub's
    resistors they can actually escape their keepouts."""
    proj = generate(FIXTURES["no_hub_horizontal"], tmp_path, draw_wires=True)
    text = proj.root_sch.read_text()
    assert text.count("(wire") >= 1
    assert not re.search(LABEL.format("MID"), text)
    assert kicad_pin_partition(proj.root_sch) == python_pin_partition(proj.json_path)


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


def test_hub_to_hub_net_is_wired_not_labelled(tmp_path):
    """MID's two pins sit in two different groups, so only a sheet-scope
    link can wire them. The net is internal to this sheet, so a wired MID
    needs no label at all."""
    proj = generate(FIXTURES["hub_to_hub"], tmp_path, draw_wires=True)
    text = proj.root_sch.read_text()
    assert not re.search(LABEL.format("MID"), text)
    assert kicad_pin_partition(proj.root_sch) == python_pin_partition(proj.json_path)


def test_link_past_power_is_wired(tmp_path):
    """SIG links a standalone connector item to a regulator group item."""
    proj = generate(FIXTURES["link_past_power"], tmp_path, draw_wires=True)
    assert not re.search(LABEL.format("SIG"), proj.root_sch.read_text())


def test_link_past_power_does_not_overlap_a_power_symbol(tmp_path):
    """SIG escapes J1 pin 2 between the power symbols on pins 1 and 3.

    Power symbols are written after routing and are not in the router's
    collision model, so only the item keepout keeps wires away from them.
    """
    proj = generate(FIXTURES["link_past_power"], tmp_path, draw_wires=True)
    origins = power_symbol_origins(proj.root_sch)
    segments = wire_segments(proj.root_sch)
    assert origins and segments
    for sx, sy in origins:
        for seg in segments:
            assert distance_from_point_to_segment((sx, sy), seg) >= 1.27


def test_shared_link_keeps_exactly_one_label(tmp_path):
    """MID is wired between the two groups but also leaves the sheet into the
    child subcircuit, so the wired run needs exactly one label to join it to
    the sheet pin."""
    proj = generate(FIXTURES["link_shared_with_sheet"], tmp_path, draw_wires=True)
    text = proj.root_sch.read_text()
    # One hierarchical label for the wired link. The sheet symbol's own pin
    # also carries a plain (label "MID") beside it, written by the sheet
    # renderer in both modes and unrelated to wiring (visible in the
    # committed label-mode golden), so the total is two.
    assert len(re.findall(r'\(hierarchical_label "MID"', text)) == 1
    assert len(re.findall(LABEL.format("MID"), text)) == 2


def test_link_does_not_cross_a_sheet_symbol(tmp_path):
    """The child sheet symbol is a placement item with its own keepout, so no
    link wire may run through it."""
    proj = generate(FIXTURES["link_shared_with_sheet"], tmp_path, draw_wires=True)
    rects = sheet_symbol_rects(proj.root_sch)
    assert rects  # the fixture has one
    segments = wire_segments(proj.root_sch)
    assert segments
    for rect in rects:
        for seg in segments:
            assert not segment_intersects_rect(seg, rect)


def test_child_sheet_becomes_a_link_keepout(tmp_path, monkeypatch):
    """The child sheet must reach link routing as a placement item.

    Text flow sorts items by descending area, and this fixture's sheet is
    the smallest item, so it lands to the right of both groups and the
    crossing test above never has a sheet in a link's way. This pins the
    keepout that would stop a link instead: the item handed to link routing
    under the sheet's placement key must cover the sheet symbol as drawn.
    """
    captured: List[dict] = []
    orig = schematic_writer.wiring_plan.route_sheet_links

    def spy(links, items, *args, **kwargs):
        captured.append(dict(items))
        return orig(links, items, *args, **kwargs)

    monkeypatch.setattr(schematic_writer.wiring_plan, "route_sheet_links", spy)
    proj = generate(FIXTURES["link_shared_with_sheet"], tmp_path, draw_wires=True)

    with_sheet = [items for items in captured if "SHEET_load" in items]
    assert with_sheet, f"no link item for the child sheet; got {captured}"
    keepout = with_sheet[0]["SHEET_load"].keepout
    assert not with_sheet[0]["SHEET_load"].refs  # a sheet is never an endpoint
    (x1, y1, x2, y2) = sheet_symbol_rects(proj.root_sch)[0]
    assert keepout.x1 <= x1 and keepout.x2 >= x2
    assert keepout.y1 <= y1 and keepout.y2 >= y2


def test_long_net_name_link_falls_back_cleanly(tmp_path):
    """The pin needs 36.83mm to clear its own keepout against MAX_ESCAPE of
    10.16mm, because the keepout is still sized for the label this pin is
    about to lose. The link must fall back to labels, and connectivity must
    be identical to label mode -- a failed link is never a wrong wire."""
    name = "lan9645_vdd_ah_3v3_sw"
    proj = generate(FIXTURES["link_long_net_name"], tmp_path, draw_wires=True)
    text = proj.root_sch.read_text()
    # Distinct label positions, not raw label count: the generator emits a
    # duplicate node for every Regulator_Linear pin (visible in the committed
    # label-mode goldens, e.g. three "VIN" labels for ldo_decoupling's two
    # VIN pins), so each pin here is labelled twice at one position.
    assert _label_positions(text, name) == 2  # both pins labelled
    assert kicad_pin_partition(proj.root_sch) == python_pin_partition(proj.json_path)


def test_label_mode_goldens_exist_for_the_new_fixtures():
    """A missing snapshot would silently exempt a fixture from the
    label-mode freeze that the golden comparison enforces."""
    golden = Path(__file__).parent / "golden"
    for name in (
        "hub_to_hub",
        "wide_header",
        "link_past_power",
        "link_shared_with_sheet",
        "link_long_net_name",
    ):
        assert (golden / name).is_dir()
