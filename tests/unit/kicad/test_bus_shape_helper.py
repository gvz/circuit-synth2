"""Tests for the bus shape checker used by the bus layout tests."""

from tests.e2e.bus_shape import bus_shape_problems


def _bus(x1, y1, x2, y2):
    return f"(bus (pts (xy {x1} {y1}) (xy {x2} {y2})))"


def _entry(x, y, sx=2.54, sy=2.54):
    return f"(bus_entry (at {x} {y}) (size {sx} {sy}))"


def _hlabel(name, x, y):
    return f'(hierarchical_label "{name}" (shape input) (at {x} {y} 180))'


def _label(name, x, y):
    return f'(label "{name}" (at {x} {y} 0))'


def _sheet_pin(name, x, y):
    return (
        f'(sheet (at 0 0) (size {x + 1.27} 50) '
        f'(pin "{name}" input (at {x} {y} 0)))'
    )


def _sch(*items):
    return "(kicad_sch (version 20250114) " + " ".join(items) + ")"


def _comb(trunk_end=15.24):
    return _sch(
        _hlabel("D[0..1]", 10, 10),
        _bus(10, 10, 12.54, 10),
        _bus(12.54, 10, 12.54, trunk_end),
        _entry(12.54, 12.7),
        _entry(12.54, 15.24),
    )


def test_clean_comb_has_no_problems():
    assert bus_shape_problems(_comb()) == []


def test_overshoot_is_reported():
    problems = bus_shape_problems(_comb(17.78))
    assert len(problems) == 1
    assert "free end" in problems[0]


def test_dead_lead_is_reported():
    text = _sch(_hlabel("D[0..1]", 10, 10), _bus(10, 10, 25.24, 10))
    problems = bus_shape_problems(text)
    assert any("ends" in p for p in problems)
    assert any("long" in p for p in problems)


def test_label_join_counts_as_end():
    text = _sch(
        _sheet_pin("D[0..1]", 10, 10),
        _bus(10, 10, 15.08, 10),
        _label("X", 15.08, 10),
        _sheet_pin("D[0..1]", 10, 30),
        _bus(10, 30, 15.08, 30),
        _label("X", 15.08, 30),
    )
    assert bus_shape_problems(text) == []


def test_sheet_pin_within_tolerance_counts():
    text = _sch(
        _sheet_pin("D", 10, 10),
        _bus(11.27, 10, 15.08, 10),
        _label("X", 15.08, 10),
        _hlabel("D", 20, 20),
        _bus(20, 20, 22.54, 20),
        _label("X", 22.54, 20),
    )
    assert bus_shape_problems(text) == []


def test_mixed_entry_directions_reported():
    text = _sch(
        _hlabel("D[0..1]", 10, 10),
        _bus(10, 10, 12.54, 10),
        _bus(12.54, 10, 12.54, 15.24),
        _entry(12.54, 12.7, 2.54, 2.54),
        _entry(12.54, 15.24, -2.54, 2.54),
    )
    problems = bus_shape_problems(text)
    assert any("size" in p for p in problems)


def test_sheet_pin_exactly_one_grid_step_counts_despite_float_error():
    # 58.42 - 57.15 is 1.2700000000000031 in floating point.
    text = _sch(
        _sheet_pin("D", 57.15, 21.59),
        _bus(58.42, 21.59, 63.5, 21.59),
        _label("X", 63.5, 21.59),
        _hlabel("D", 20, 20),
        _bus(20, 20, 22.54, 20),
        _label("X", 22.54, 20),
    )
    assert bus_shape_problems(text) == []


def test_sheet_pin_beyond_tolerance_is_no_end():
    text = _sch(
        _sheet_pin("D", 57.15, 21.59),
        _bus(58.47, 21.59, 63.5, 21.59),
        _label("X", 63.5, 21.59),
        _hlabel("D", 20, 20),
        _bus(20, 20, 22.54, 20),
        _label("X", 22.54, 20),
    )
    assert any("free end at (58.47" in p for p in bus_shape_problems(text))


def test_label_join_to_hierarchical_label_counts_as_end():
    # A sheet-pin stub named like the child stub's hierarchical label.
    joined = _sch(
        _sheet_pin("D[0..1]", 10, 10),
        _bus(10, 10, 15.08, 10),
        _label("D[0..1]", 15.08, 10),
        _hlabel("D[0..1]", 30, 30),
        _bus(30, 30, 32.54, 30),
        _bus(32.54, 30, 32.54, 35.08),
        _entry(32.54, 32.54),
        _entry(32.54, 35.08),
    )
    assert bus_shape_problems(joined) == []
    other = joined.replace('(label "D[0..1]"', '(label "E[0..1]"')
    assert any("1 ends" in p for p in bus_shape_problems(other))
