"""Tests for the KiCad netlist oracle and label-mode golden snapshots."""

import re
import shutil
from pathlib import Path
from typing import List

import pytest

from circuit_synth.kicad.sch_gen import schematic_writer

from .kicad_oracle import (
    generate,
    kicad_pin_partition,
    python_pin_partition,
    strip_uuids,
)
from .wiring_fixtures import FIXTURES

GOLDEN = Path(__file__).parent / "golden"

pytestmark = pytest.mark.skipif(
    shutil.which("kicad-cli") is None, reason="kicad-cli not installed"
)


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_label_mode_matches_python_netlist(name, tmp_path):
    proj = generate(FIXTURES[name], tmp_path)
    assert kicad_pin_partition(proj.root_sch) == python_pin_partition(proj.json_path)


def test_oracle_detects_a_missing_connection(tmp_path):
    proj = generate(FIXTURES["divider_feedback"], tmp_path)
    text = proj.root_sch.read_text()
    # delete every ADJ label -> ADJ pins become singletons
    broken, removed = re.subn(r'\t\(label "ADJ".*?\n\t\)\n', "", text, flags=re.S)
    assert removed > 0  # the sabotage must actually remove labels
    proj.root_sch.write_text(broken)
    assert kicad_pin_partition(proj.root_sch) != python_pin_partition(proj.json_path)


def test_generation_is_deterministic(tmp_path):
    a = generate(FIXTURES["two_sheet_shared"], tmp_path / "a")
    b = generate(FIXTURES["two_sheet_shared"], tmp_path / "b")
    for sa, sb in zip(sorted(a.sheets), sorted(b.sheets)):
        assert strip_uuids(sa.read_text()) == strip_uuids(sb.read_text())


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_label_mode_output_unchanged(name, tmp_path):
    proj = generate(FIXTURES[name], tmp_path)
    for sheet in proj.sheets:
        golden = GOLDEN / name / f"{sheet.name}.stripped"
        assert strip_uuids(sheet.read_text()) == golden.read_text()


def test_label_mode_pin_position_sees_only_zero_rotation(tmp_path, monkeypatch):
    """Pin the invariant guarding schematic_writer.py:1604's shared call site.

    ``_add_pin_level_net_labels`` calls ``local_wiring.geometry.pin_position``
    unconditionally, in both label and wire mode. That helper's rotation
    convention is the opposite sign from
    ``GeometryUtils.calculate_pin_label_position_from_dict`` (see the
    divergence comment at ``geometry_utils.py:315``), so the two agree only
    at rotation 0/180 and disagree at 90/270.

    In label mode (``draw_wires=False``) nothing on the fresh-generation
    path can currently set a plain component's rotation away from 0 (no
    Python ``Component`` rotation parameter exists, and
    ``component_placement/placement.py``'s rotation logic has no
    importers). This test pins that invariant directly at the call site:
    if a future change resurrects rotation for ordinary components, a
    nonzero value reaching ``pin_position`` here would silently mirror
    net label positions for 90/270-degree parts without breaking any
    netlist-equivalence check, and this test would be the only thing to
    catch it.
    """
    seen_rotations: List[float] = []
    original_pin_position = schematic_writer.pin_position

    def spy(comp_x: float, comp_y: float, rotation: float, pin: dict):
        seen_rotations.append(rotation)
        return original_pin_position(comp_x, comp_y, rotation, pin)

    monkeypatch.setattr(schematic_writer, "pin_position", spy)

    for name in sorted(FIXTURES):
        generate(FIXTURES[name], tmp_path / name)  # draw_wires=False: label mode

    assert seen_rotations, "expected _add_pin_level_net_labels to run at least once"
    assert all(rotation == 0 for rotation in seen_rotations), (
        "non-zero rotation reached the shared label-mode pin_position() "
        f"call site: {sorted(set(seen_rotations))}"
    )
