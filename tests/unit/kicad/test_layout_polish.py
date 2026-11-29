"""Unit tests for human-style schematic layout polish and local wiring improvements."""

from types import SimpleNamespace

import pytest

from circuit_synth.kicad.sch_gen.layout_polish import (
    _build_property_sexp,
    _get_comp_unit,
    _is_power_component,
    _power_value_default_pos,
    polish_schematic_layout,
)
from circuit_synth.kicad.sch_gen.local_wiring.geometry import (
    Rect,
    pin_outward,
    pin_position,
)
from circuit_synth.kicad.sch_gen.local_wiring.groups import (
    NetInfo,
    PinRef,
    infer_groups,
)
from circuit_synth.kicad.sch_gen.local_wiring.layout import (
    Placed,
    _is_ground_net,
    layout_group,
)
from circuit_synth.kicad.sch_gen.local_wiring.router import (
    Router,
    Segment,
    place_label,
)
from circuit_synth.kicad.sch_gen.local_wiring.wires import route_group


def _two_pin_lib(pin1_y: float = 3.81, pin2_y: float = -3.81) -> dict:
    """Minimal vertical 2-pin passive (like Device:C / Device:R) in KiCad y-up coords."""
    return {
        "name": "C",
        "unit_count": 1,
        "pins": [
            {
                "number": "1",
                "name": "~",
                "x": 0.0,
                "y": pin1_y,
                "length": 1.27,
                "orientation": 270.0,
                "unit": 1,
            },
            {
                "number": "2",
                "name": "~",
                "x": 0.0,
                "y": pin2_y,
                "length": 1.27,
                "orientation": 90.0,
                "unit": 1,
            },
        ],
        "graphics": [
            {"shape_type": "rectangle", "start": (-1.27, -0.762), "end": (1.27, 0.762)}
        ],
    }


def _hub_lib(
    right_pins: list[tuple[str, float]] = (),
    left_pins: list[tuple[str, float]] = (),
) -> dict:
    """Minimal multi-pin hub with horizontal left/right pins."""
    pins = []
    for num, y in left_pins:
        pins.append(
            {
                "number": num,
                "name": f"P{num}",
                "x": -10.16,
                "y": y,
                "length": 2.54,
                "orientation": 0.0,
                "unit": 1,
            }
        )
    for num, y in right_pins:
        pins.append(
            {
                "number": num,
                "name": f"P{num}",
                "x": 10.16,
                "y": y,
                "length": 2.54,
                "orientation": 180.0,
                "unit": 1,
            }
        )
    all_ys = [p["y"] for p in pins] or [0.0]
    return {
        "name": "HUB",
        "unit_count": 1,
        "pins": pins,
        "graphics": [
            {
                "shape_type": "rectangle",
                "start": (-7.62, min(all_ys) - 2.54),
                "end": (7.62, max(all_ys) + 2.54),
            }
        ],
    }


@pytest.mark.parametrize(
    ("symbol_rot", "expected_prop_angle"),
    [(0.0, 0), (90.0, 270), (180.0, 180), (270.0, 90)],
)
def test_build_property_sexp_keeps_text_upright_horizontal(
    symbol_rot: float, expected_prop_angle: int
) -> None:
    sexp = _build_property_sexp("Reference", "R1", 50.0, 40.0, symbol_rot)
    at_clause = sexp[3]
    assert at_clause[1] == 50.0
    assert at_clause[2] == 40.0
    assert at_clause[3] == expected_prop_angle


def test_get_comp_unit_reads_internal_data_unit() -> None:
    wrapped = SimpleNamespace(_data=SimpleNamespace(unit=3), unit=1)
    assert _get_comp_unit(wrapped) == 3

    plain = SimpleNamespace(unit=2)
    assert _get_comp_unit(plain) == 2


def test_is_ground_net_classification() -> None:
    assert _is_ground_net("GND")
    assert _is_ground_net("DGND")
    assert _is_ground_net("VSS_CORE")
    assert not _is_ground_net("+3V3")
    assert not _is_ground_net("VDD_1V8")
    assert not _is_ground_net("VOUT")


def test_power_value_default_pos_canonical_orientations() -> None:
    # GND at 0 deg puts value below the symbol; +3V3 at 0 deg puts value above
    gx, gy, gj = _power_value_default_pos("power:GND", 100.0, 50.0, 0.0)
    assert (gx, gj) == (100.0, "center")
    assert gy > 50.0

    vx, vy, vj = _power_value_default_pos("power:+3V3", 100.0, 50.0, 0.0)
    assert (vx, vj) == (100.0, "center")
    assert vy < 50.0


def test_vertical_shunt_cap_to_gnd_aligns_pin_to_rail_with_gnd_down() -> None:
    lib = {
        "U1": _hub_lib(right_pins=[("1", 0.0), ("2", -2.54), ("3", -5.08)]),
        "C1": _two_pin_lib(),
    }
    nets = [
        NetInfo("VOUT", False, (PinRef("U1", "1"), PinRef("C1", "1"))),
        NetInfo("GND", True, (PinRef("C1", "2"),)),
        NetInfo("SIG_A", False, (PinRef("U1", "2"),)),
        NetInfo("SIG_B", False, (PinRef("U1", "3"),)),
    ]
    groups, _ = infer_groups({"U1": 3, "C1": 2}, nets, set())
    assert len(groups) == 1
    layout = layout_group(groups[0], lib, nets)
    assert "C1" in layout.placed
    c1 = layout.placed["C1"]

    # Free pin (pin 2, GND) must point straight down (0, +1); signal pin 1 aligned with U1 pin 1 y
    u1_p1 = pin_position(0.0, 0.0, 0, lib["U1"]["pins"][0])
    c1_p1 = pin_position(c1.x, c1.y, c1.rotation, lib["C1"]["pins"][0])
    c1_p2_out = pin_outward(c1.rotation, lib["C1"]["pins"][1])
    assert c1_p2_out == (0, 1)
    assert c1_p1[1] == pytest.approx(u1_p1[1])

    # Routing yields a single zero-bend horizontal segment
    res = route_group(layout, groups[0], lib, nets, needs_label=lambda _: False)
    vout_segs = [s for s in res.segments if s.net == "VOUT"]
    assert len(vout_segs) == 1
    assert vout_segs[0].y1 == pytest.approx(vout_segs[0].y2)


def test_vertical_pullup_to_vcc_points_power_pin_up() -> None:
    lib = {
        "U1": _hub_lib(right_pins=[("1", 0.0), ("2", -2.54), ("3", -5.08)]),
        "R1": _two_pin_lib(),
    }
    nets = [
        NetInfo("SDA", False, (PinRef("U1", "1"), PinRef("R1", "2"))),
        NetInfo("+3V3", True, (PinRef("R1", "1"),)),
        NetInfo("SIG_A", False, (PinRef("U1", "2"),)),
        NetInfo("SIG_B", False, (PinRef("U1", "3"),)),
    ]
    groups, _ = infer_groups({"U1": 3, "R1": 2}, nets, set())
    layout = layout_group(groups[0], lib, nets)
    assert "R1" in layout.placed
    r1 = layout.placed["R1"]
    # Free pin (pin 1, +3V3) must point straight up (0, -1)
    assert pin_outward(r1.rotation, lib["R1"]["pins"][0]) == (0, -1)


def test_vertical_shunt_steps_past_wide_adjacent_pin_labels() -> None:
    lib = {
        "J1": _hub_lib(
            right_pins=[("1", 10.16), ("2", 5.08), ("3", 2.54), ("4", 0.0)]
        ),
        "C1": _two_pin_lib(),
    }
    nets = [
        NetInfo("p0_mdi_ct", False, (PinRef("J1", "1"), PinRef("C1", "1"))),
        NetInfo("GND", True, (PinRef("C1", "2"),)),
        NetInfo("LONG_MDI_SIGNAL_0", False, (PinRef("J1", "2"),)),
        NetInfo("LONG_MDI_SIGNAL_1", False, (PinRef("J1", "3"),)),
        NetInfo("LONG_MDI_SIGNAL_2", False, (PinRef("J1", "4"),)),
    ]
    groups, _ = infer_groups({"J1": 4, "C1": 2}, nets, set())
    layout = layout_group(groups[0], lib, nets)
    # C1 must NOT be demoted even though J1's adjacent net labels extend > 12.7 mm
    assert "C1" in layout.placed
    assert "C1" not in layout.demoted


def test_place_label_steers_away_from_existing_labels_and_wires() -> None:
    lib = {"U1": _hub_lib(left_pins=[("1", 0.0), ("2", -2.54), ("3", -5.08)])}
    nets = [NetInfo("NET_A", False, (PinRef("U1", "1"),))]
    placed = {"U1": Placed("U1", 101.6, 101.6, 0)}
    router = Router(placed, lib, nets, Rect(25.4, 25.4, 177.8, 177.8))
    # Horizontal wire at y=76.2 from x=38.1 to x=63.5 (exact 1.27 mm grid, midpoint x=50.8)
    router.segments.append(Segment(38.1, 76.2, 63.5, 76.2, "NET_A"))
    # Put an existing unwired label blocking the upward direction across the entire wire
    router.placed_labels.append(Rect(35.0, 60.0, 66.0, 74.0))

    found = place_label(router, "NET_A")
    assert found is not None
    stub, anchor = found
    # Must steer downward (y > 76.2) to avoid the label above
    assert anchor.y > 76.2
    assert anchor.rotation == 270.0


def test_polish_keeps_power_symbol_reference_hidden() -> None:
    class _FakePos:
        def __init__(self, x: float, y: float) -> None:
            self.x = x
            self.y = y

    class _FakeComp:
        def __init__(self, ref: str, val: str, lib_id: str, x: float, y: float) -> None:
            self.reference = ref
            self.value = val
            self.lib_id = lib_id
            self.position = _FakePos(x, y)
            self.rotation = 0.0
            self.properties = {"__sexp_Reference": ["property", "Reference", ref]}
            self._data = SimpleNamespace(unit=1, hidden_properties=set())

    pwr = _FakeComp("#PWR001", "GND", "power:GND", 50.0, 50.0)
    sch = SimpleNamespace(
        components=[pwr],
        _data={"wires": [], "labels": [], "hierarchical_labels": [], "sheets": []},
        set_paper_size=lambda _: None,
    )
    polish_schematic_layout(sch, "A4")
    assert _is_power_component(pwr)
    assert "__sexp_Reference" not in pwr.properties
    assert "Reference" in pwr._data.hidden_properties
    assert "__sexp_Value" in pwr.properties


def test_polish_power_orientations_rotates_sideways_and_rescues_inverted() -> None:
    from circuit_synth.kicad.sch_gen.layout_polish import _polish_power_orientations

    class _FakePos:
        def __init__(self, x: float, y: float) -> None:
            self.x = x
            self.y = y

    class _FakePwr:
        def __init__(self, ref: str, val: str, lib_id: str, x: float, y: float, rot: float) -> None:
            self.reference = ref
            self.value = val
            self.lib_id = lib_id
            self.position = _FakePos(x, y)
            self.rotation = rot

    sideways = _FakePwr("#PWR001", "GND", "power:GND", 60.0, 60.0, 90.0)
    # Inverted GND sitting directly above a symbol body below it -> needs horizontal stub rescue
    inverted = _FakePwr("#PWR002", "GND", "power:GND", 100.0, 60.0, 180.0)
    data = {"wires": [{"uuid": "w0", "points": [{"x": 40.0, "y": 60.0}, {"x": 60.0, "y": 60.0}]}]}
    wire_segs = [(40.0, 60.0, 60.0, 60.0)]
    wire_boxes = [Rect(39.65, 59.65, 60.35, 60.35)]
    body_below_inverted = Rect(98.0, 60.5, 102.0, 68.0)

    _polish_power_orientations(
        [(0, sideways), (1, inverted)],
        frame=Rect(14.0, 14.0, 280.0, 190.0),
        pin_points=[(60.0, 60.0), (100.0, 60.0)],
        gfx_boxes=[body_below_inverted],
        wire_segs=wire_segs,
        label_rects=[],
        data=data,
        wire_boxes=wire_boxes,
        allow_wire_extensions=True,
    )
    assert sideways.rotation == 0.0
    assert (sideways.position.x, sideways.position.y) == (60.0, 60.0)
    assert inverted.rotation == 0.0
    assert inverted.position.x != 100.0
    assert len(data["wires"]) == 2


def test_polish_colliding_labels_rescues_overlapping_label_in_place() -> None:
    from circuit_synth.kicad.sch_gen.layout_polish import _polish_colliding_labels

    lb = {
        "text": "SPI_MOSI",
        "position": {"x": 80.0, "y": 80.0},
        "rotation": 0.0,
        "justify_h": "left",
        "justify_v": "bottom",
    }
    data = {"labels": [lb], "hierarchical_labels": [], "wires": []}
    # Block the rightward (rot=0) direction with a symbol body
    blocker = Rect(81.0, 77.0, 98.0, 83.0)
    _polish_colliding_labels(
        data=data,
        frame=Rect(14.0, 14.0, 280.0, 190.0),
        body_boxes=[blocker],
        gfx_boxes=[blocker],
        pin_text_boxes=[],
        sheet_text_boxes=[],
        pin_points=[(80.0, 80.0)],
        sheet_pin_points=[],
        wire_segs=[],
        wire_boxes=[],
        allow_wire_extensions=False,
    )
    assert lb["rotation"] != 0.0


def test_allocate_fan_bidirectional_crossing_free_and_higher_capacity() -> None:
    from circuit_synth.kicad.sch_gen.local_wiring.fanout import (
        allocate_fan,
        allocate_fan_bidirectional,
    )

    # Dense 14-pin bank on 3.81 mm pitch (like a large switch IC)
    pts = [(0.0, round(i * 3.81, 4)) for i in range(14)]
    sizes = [10.16] * 14
    caps = [60.0] * 14

    uni = allocate_fan(pts, sizes, (1, 0), edge=5.08, max_lengths=caps)
    bi = allocate_fan_bidirectional(pts, sizes, (1, 0), edge=5.08, max_lengths=caps)

    assert sum(s is not None for s in bi) > sum(s is not None for s in uni)

    # Verify zero orthogonal wire crossings among all allocated bidirectional fan paths
    segs = []
    for idx, slot in enumerate(bi):
        if slot is None:
            continue
        for a, b in zip(slot.path[:-1], slot.path[1:]):
            if abs(a[0] - b[0]) > 1e-6 or abs(a[1] - b[1]) > 1e-6:
                segs.append((idx, a[0], a[1], b[0], b[1]))
    for i, (ni, x1, y1, x2, y2) in enumerate(segs):
        for nj, u1, v1, u2, v2 in segs[i + 1 :]:
            if ni == nj:
                continue
            for (ax1, ay1, ax2, ay2), (bx1, by1, bx2, by2) in (
                ((x1, y1, x2, y2), (u1, v1, u2, v2)),
                ((u1, v1, u2, v2), (x1, y1, x2, y2)),
            ):
                if abs(ay1 - ay2) < 1e-6 and abs(bx1 - bx2) < 1e-6:
                    hx1, hx2 = min(ax1, ax2), max(ax1, ax2)
                    vy1, vy2 = min(by1, by2), max(by1, by2)
                    assert not (hx1 + 1e-4 < bx1 < hx2 - 1e-4 and vy1 + 1e-4 < ay1 < vy2 - 1e-4)


def test_place_with_text_flow_preserve_order_respects_caller_sequence() -> None:
    from circuit_synth.kicad.schematic.text_flow_placement import place_with_text_flow

    items = [("SMALL_SRC", 20.0, 20.0), ("BIG_SINK", 80.0, 60.0)]
    default_pos, _ = place_with_text_flow(items, spacing=10.0)
    ordered_pos, _ = place_with_text_flow(items, spacing=10.0, preserve_order=True)

    default_map = {ref: x for ref, x, _ in default_pos}
    ordered_map = {ref: x for ref, x, _ in ordered_pos}
    # Default sorts by area descending (BIG_SINK left of SMALL_SRC)
    assert default_map["BIG_SINK"] < default_map["SMALL_SRC"]
    # preserve_order keeps caller sequence (SMALL_SRC left of BIG_SINK)
    assert ordered_map["SMALL_SRC"] < ordered_map["BIG_SINK"]

