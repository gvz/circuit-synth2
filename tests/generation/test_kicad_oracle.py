"""Tests for the KiCad netlist oracle and label-mode golden snapshots."""

import re
import shutil
from pathlib import Path

import pytest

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
    broken = re.sub(r'\(hierarchical_label "ADJ".*?\n\t\)\n', "", text, flags=re.S)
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
