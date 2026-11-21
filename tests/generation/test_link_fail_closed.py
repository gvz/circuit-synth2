"""Sheet-link routing abandons the pass when an item cannot get a keepout.

The link router has no autorouter. It is only safe because every placement
item on the sheet carries a keepout, which is what makes the space between
keepouts known-empty. A component missing from ``_wiring_lib`` has no pin
geometry and so no keepout -- yet KiCad draws its symbol from a separate
cache (``kicad/core/symbol_cache.py``, not the ``SymbolLibCache`` the
wiring planner reads) and may well give it pins. Routing on would treat
that symbol's cell as free space and a link landing on one of its pins
would silently join two nets, so the whole pass must fall back to labels.

These tests need no ``kicad-cli``: the hazard is entirely inside the
writer, so they live apart from the kicad-cli-gated oracle tests.
"""

from typing import Dict, List, Optional, Tuple

import pytest

from circuit_synth.kicad.sch_gen.schematic_writer import SchematicWriter

from .kicad_oracle import generate
from .wiring_fixtures import FIXTURES

DROPPED_REF = "R1"  # a satellite inside U1's group in the hub_to_hub fixture


def _link_states(
    monkeypatch: pytest.MonkeyPatch, drop: Optional[str]
) -> List[Optional[object]]:
    """Generate ``hub_to_hub`` in wire mode and return each sheet's links.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        drop: Component reference to remove from ``_wiring_lib`` just before
            the link pass runs, or ``None`` to leave the pass untouched.
            Dropping it here rather than in ``_plan_local_wiring`` leaves
            group inference, placement and routing working on the full
            library, so only the link pass sees the hole.

    Returns:
        The value of ``_wiring_links`` after the link pass, per writer.
    """
    states: List[Optional[object]] = []
    orig = SchematicWriter._route_sheet_links

    def spy(
        self: SchematicWriter,
        placement_map: Dict[str, tuple],
        reserved: Dict[str, Tuple[float, float]],
    ) -> None:
        if drop is not None:
            self._wiring_lib = {
                ref: data for ref, data in self._wiring_lib.items() if ref != drop
            }
        orig(self, placement_map, reserved)
        states.append(self._wiring_links)

    monkeypatch.setattr(SchematicWriter, "_route_sheet_links", spy)
    return states


def test_hub_to_hub_routes_links_when_every_item_has_a_keepout(
    tmp_path, monkeypatch
) -> None:
    """Control: without the hole, this fixture does route a link."""
    states = _link_states(monkeypatch, drop=None)
    generate(FIXTURES["hub_to_hub"], tmp_path, draw_wires=True)

    assert states, "the link pass never ran"
    assert any(s is not None and s.wiring.segments for s in states)


def test_component_without_pin_data_abandons_the_link_pass(
    tmp_path, monkeypatch
) -> None:
    """A component the link pass cannot give a keepout kills the whole pass."""
    states = _link_states(monkeypatch, drop=DROPPED_REF)
    generate(FIXTURES["hub_to_hub"], tmp_path, draw_wires=True)

    assert states, "the link pass never ran"
    assert all(s is None for s in states)
