"""draw_wires flag reaches every SchematicWriter."""

from typing import List

import pytest

from circuit_synth.kicad.sch_gen.schematic_writer import SchematicWriter

from .kicad_oracle import generate
from .wiring_fixtures import FIXTURES


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> List[bool]:
    """Record draw_wires for each SchematicWriter constructed."""
    values: List[bool] = []
    orig = SchematicWriter.__init__

    def spy(self, *args, **kwargs):
        orig(self, *args, **kwargs)
        values.append(self.draw_wires)

    monkeypatch.setattr(SchematicWriter, "__init__", spy)
    return values


def test_draw_wires_reaches_root_and_child_writers(seen, tmp_path):
    generate(FIXTURES["two_sheet_shared"], tmp_path, draw_wires=True)
    assert len(seen) >= 2
    assert all(v is True for v in seen)


def test_draw_wires_defaults_to_false(seen, tmp_path):
    generate(FIXTURES["two_sheet_shared"], tmp_path)
    assert len(seen) >= 2
    assert all(v is False for v in seen)
