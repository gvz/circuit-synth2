"""Layout polish must treat bus entries like every other schematic element."""

from types import SimpleNamespace

from circuit_synth.kicad.sch_gen.layout_polish import (
    _compute_content_bounds,
    polish_schematic_layout,
)


def _schematic(data: dict) -> SimpleNamespace:
    base = {
        "wires": [],
        "labels": [],
        "hierarchical_labels": [],
        "sheets": [],
        "bus_entries": [],
    }
    base.update(data)
    return SimpleNamespace(components=[], _data=base, set_paper_size=lambda _: None)


def test_polish_shifts_bus_entries() -> None:
    """Bus entry moves by the same delta as the bus wire and label."""
    sch = _schematic(
        {
            "wires": [
                {
                    "uuid": "w1",
                    "wire_type": "bus",
                    "points": [{"x": 5.08, "y": 5.08}, {"x": 5.08, "y": 15.24}],
                }
            ],
            "bus_entries": [
                {
                    "uuid": "e1",
                    "position": {"x": 5.08, "y": 7.62},
                    "size": {"x": 2.54, "y": 2.54},
                    "stroke_width": 0.0,
                    "stroke_type": "default",
                }
            ],
            "labels": [
                {
                    "uuid": "l1",
                    "text": "D[0..7]",
                    "position": {"x": 5.08, "y": 10.16},
                    "rotation": 0,
                    "size": 1.27,
                }
            ],
        }
    )
    polish_schematic_layout(sch, "A4")

    wire_pt = sch._data["wires"][0]["points"][0]
    entry = sch._data["bus_entries"][0]
    label = sch._data["labels"][0]
    dx = wire_pt["x"] - 5.08
    dy = wire_pt["y"] - 5.08
    assert dx > 0 or dy > 0, "content was expected to be shifted into the frame"
    assert abs(label["position"]["x"] - (5.08 + dx)) < 1e-3
    assert abs(label["position"]["y"] - (10.16 + dy)) < 1e-3
    assert abs(entry["position"]["x"] - (5.08 + dx)) < 1e-3
    assert abs(entry["position"]["y"] - (7.62 + dy)) < 1e-3
    assert entry["size"] == {"x": 2.54, "y": 2.54}


def test_bounds_include_bus_entry_far_end() -> None:
    """Bounds contain both the entry position and position + size."""
    sch = _schematic(
        {
            "bus_entries": [
                {
                    "uuid": "e1",
                    "position": {"x": 100.0, "y": 100.0},
                    "size": {"x": 2.54, "y": 2.54},
                }
            ]
        }
    )
    r = _compute_content_bounds(sch, [])
    assert r is not None
    assert r.x1 <= 100.0 and r.y1 <= 100.0
    assert r.x2 >= 102.54 and r.y2 >= 102.54


def test_bounds_include_negative_size_bus_entry() -> None:
    """A negative size must not shrink the bounds below the far end."""
    sch = _schematic(
        {
            "bus_entries": [
                {
                    "uuid": "e1",
                    "position": {"x": 100.0, "y": 100.0},
                    "size": {"x": -2.54, "y": -2.54},
                }
            ]
        }
    )
    r = _compute_content_bounds(sch, [])
    assert r is not None
    assert r.x1 <= 97.46 and r.y1 <= 97.46
    assert r.x2 >= 100.0 and r.y2 >= 100.0
