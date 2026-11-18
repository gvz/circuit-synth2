"""Tests for ``local_wiring.plan`` (synthetic data, no KiCad).

``plan.py`` is the pure orchestration layer ``SchematicWriter`` calls when
``draw_wires`` is set (see Task 7). These tests exercise it directly, apart
from the writer and from ``route_group``'s own routing/labelling mechanics
(covered by ``test_wires.py``).
"""

import pytest

from circuit_synth.kicad.sch_gen.local_wiring.geometry import Rect, snap
from circuit_synth.kicad.sch_gen.local_wiring.groups import NetInfo, PinRef
from circuit_synth.kicad.sch_gen.local_wiring.layout import (
    TRANSLATE_GRID,
    GroupLayout,
    Placed,
)
from circuit_synth.kicad.sch_gen.local_wiring.plan import (
    build_net_infos,
    center_layout,
    label_predicate,
    pin_count,
)


def N(name, *pins, power=False):
    return NetInfo(name, power, tuple(PinRef(r, p) for r, p in pins))


def _resolve_by_number(pins, identifier):
    """Minimal pin resolver: match a pin dict by its ``number`` string."""
    return next((p for p in pins if str(p.get("number")) == identifier), None)


# --- build_net_infos -------------------------------------------------------


def test_build_net_infos_drops_connections_to_refs_with_no_lib_data():
    """A connection to a ref missing from ``lib`` (plan.py's ``data = lib.get(ref)``
    / ``if not data: continue`` branch) is dropped, not raised or KeyError'd."""
    lib = {"R1": {"pins": [{"number": "1"}, {"number": "2"}]}}
    nets = [("NET1", False, [("UNKNOWN_REF", "1"), ("R1", "1")])]

    out = build_net_infos(nets, lib, _resolve_by_number)

    assert out == [N("NET1", ("R1", "1"))]


def test_build_net_infos_drops_connections_whose_pin_identifier_does_not_resolve():
    """A connection whose identifier ``resolve_pin`` can't find (the
    ``pin = resolve_pin(...)`` / ``if pin is None: continue`` branch) is
    dropped rather than crashing on ``pin.get("number")``."""
    lib = {"R1": {"pins": [{"number": "1"}, {"number": "2"}]}}
    nets = [("NET2", False, [("R1", "99")])]

    out = build_net_infos(nets, lib, _resolve_by_number)

    assert out == [N("NET2")]


def test_build_net_infos_preserves_power_flag_and_dedupes_pins():
    lib = {"R1": {"pins": [{"number": "1"}, {"number": "2"}]}}
    # The same (ref, identifier) connection listed twice must not duplicate
    # the resulting PinRef.
    nets = [("GND", True, [("R1", "2"), ("R1", "2")])]

    out = build_net_infos(nets, lib, _resolve_by_number)

    assert out == [N("GND", ("R1", "2"), power=True)]


# --- pin_count ---------------------------------------------------------


def test_pin_count_dedupes_duplicate_pin_numbers():
    """Multi-unit symbols repeat pin numbers across sub-units; pin_count must
    count distinct numbers, not raw pin dict entries."""
    lib_data = {
        "pins": [
            {"number": "1"},
            {"number": "2"},
            {"number": "1"},  # duplicate, e.g. a second unit's pin 1
        ]
    }

    assert pin_count(lib_data) == 2


def test_pin_count_empty_when_no_pins():
    assert pin_count({"pins": []}) == 0
    assert pin_count({}) == 0


# --- center_layout -------------------------------------------------------


def _single_member_layout(bbox: Rect) -> GroupLayout:
    return GroupLayout(
        hub="U1",
        placed={"U1": Placed("U1", 0.0, 0.0, 0)},
        bbox=bbox,
    )


def test_center_layout_snaps_translation_to_2_54mm():
    layout = _single_member_layout(Rect(-2.0, -3.0, 2.0, 3.0))  # center (0, 0)
    target_x, target_y = 10.3, -7.6  # not multiples of TRANSLATE_GRID

    centered = center_layout(layout, target_x, target_y)

    dx = snap(target_x, TRANSLATE_GRID)
    dy = snap(target_y, TRANSLATE_GRID)
    assert centered.bbox.center == pytest.approx((dx, dy))
    assert centered.placed["U1"].x == round(dx, 4)
    assert centered.placed["U1"].y == round(dy, 4)
    # The requested target is not itself grid-aligned; snapping must have
    # actually moved the result off of it to prove this isn't a no-op copy.
    assert (dx, dy) != (target_x, target_y)


def test_center_layout_is_a_no_op_when_already_centered_on_a_grid_point():
    layout = _single_member_layout(Rect(-2.0, -3.0, 2.0, 3.0))
    centered = center_layout(layout, 0.0, 0.0)
    assert centered.bbox.center == (0.0, 0.0)
    assert centered.placed["U1"].x == 0.0
    assert centered.placed["U1"].y == 0.0


# --- label_predicate -------------------------------------------------------


def _layout(members):
    return GroupLayout(
        hub="U1",
        placed={ref: Placed(ref, 0.0, 0.0, 0) for ref in members},
        bbox=Rect(0.0, 0.0, 0.0, 0.0),
    )


def test_label_predicate_false_for_a_net_fully_inside_the_group():
    layout = _layout({"U1", "R1"})
    nets = [N("ADJ", ("U1", "1"), ("R1", "2"))]

    needs_label = label_predicate(layout, nets, shared_names=set())

    assert needs_label("ADJ") is False


def test_label_predicate_true_for_a_net_with_a_pin_outside_the_group_but_not_globally_shared():
    """This is the branch Task 7's review found untestable: a net that has a
    pin on a ref outside this group's placed members, on the same sheet,
    that is *not* in ``shared_names`` (so the only reason it needs a label is
    the "leaves this group" check, not the "leaves this sheet" check)."""
    layout = _layout({"U1", "R1"})
    nets = [N("VOUT", ("U1", "2"), ("R1", "1"), ("J1", "1"))]

    needs_label = label_predicate(layout, nets, shared_names=set())

    assert needs_label("VOUT") is True


def test_label_predicate_true_for_a_globally_shared_net_even_if_fully_inside_the_group():
    layout = _layout({"U1", "R1"})
    nets = [N("ADJ", ("U1", "1"), ("R1", "2"))]

    needs_label = label_predicate(layout, nets, shared_names={"ADJ"})

    assert needs_label("ADJ") is True


def test_label_predicate_false_for_a_net_not_present_at_all():
    layout = _layout({"U1", "R1"})
    nets = [N("ADJ", ("U1", "1"), ("R1", "2"))]

    needs_label = label_predicate(layout, nets, shared_names=set())

    assert needs_label("SOME_OTHER_NET") is False
