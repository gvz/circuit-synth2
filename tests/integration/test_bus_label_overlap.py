#!/usr/bin/env python3
"""
Regression test: net labels on bus-like nets must not overlap each other.

A microcontroller whose port pins connect to a 2x10 header and a few pull-up
resistors produces many long labels (``BUS_DATA_PB0`` ...). Previously:

- placement sized every label as 3 characters, so neighbouring symbols were
  packed too tightly and their labels ran into each other,
- placement put the symbol origin at the bounding box center, although the
  box is asymmetric when labels sit on one side only,
- power symbols were attached to the wrong pin when two pins share the same
  (empty) pin name, e.g. Device:R, stacking GND on top of a signal label.
"""

import re
from itertools import combinations
from pathlib import Path
from typing import List, Tuple

import pytest

from circuit_synth import Component, Net, circuit

LABEL_SIZE = 1.27  # KiCad default label text size (mm)
CHAR_WIDTH = 0.9 * LABEL_SIZE  # Conservative average glyph advance of KiCad font
HALF_THICKNESS = 0.6  # Half of the label height, slightly under 2.54mm pitch / 2

Box = Tuple[float, float, float, float]


def _label_box(x: float, y: float, angle: float, text: str) -> Box:
    """Approximate the drawn extent of a net label in schematic coords.

    Sized for a hierarchical label (arrow shape + text); conservative for
    local labels, which have no shape.
    """
    length = LABEL_SIZE + len(text) * CHAR_WIDTH  # shape arrow + text
    angle = round(angle) % 360
    if angle == 0:  # text extends to the right
        return (x, y - HALF_THICKNESS, x + length, y + HALF_THICKNESS)
    if angle == 180:  # text extends to the left
        return (x - length, y - HALF_THICKNESS, x, y + HALF_THICKNESS)
    if angle == 90:  # text extends upwards (negative y in schematic coords)
        return (x - HALF_THICKNESS, y - length, x + HALF_THICKNESS, y)
    # 270: text extends downwards
    return (x - HALF_THICKNESS, y, x + HALF_THICKNESS, y + length)


def _overlaps(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _parse_labels(content: str) -> List[Tuple[str, float, float, float]]:
    pattern = re.compile(
        r'\((?:hierarchical_)?label "([^"]+)".*?\(at ([\d.\-]+) ([\d.\-]+) ([\d.\-]+)\)',
        re.DOTALL,
    )
    return [
        (m.group(1), float(m.group(2)), float(m.group(3)), float(m.group(4)))
        for m in pattern.finditer(content)
    ]


def _parse_power_symbols(content: str) -> List[Tuple[float, float]]:
    pattern = re.compile(
        r'\(lib_id "power:[^"]+"\)\s*\(at ([\d.\-]+) ([\d.\-]+) [\d.\-]+\)'
    )
    return [(float(m.group(1)), float(m.group(2))) for m in pattern.finditer(content)]


@pytest.fixture(scope="module")
def bus_schematic(tmp_path_factory) -> str:
    port_pins = [
        "PB0", "PB1", "PB2", "PB3", "PB4", "PB5",
        "PC0", "PC1", "PC2", "PC3", "PC4", "PC5",
        "PD0", "PD1", "PD2", "PD3", "PD4", "PD5", "PD6", "PD7",
    ]  # fmt: skip

    @circuit(name="bus_labels")
    def bus_labels():
        mcu = Component(
            symbol="MCU_Microchip_ATmega:ATmega48PV-10P",
            ref="U1",
            footprint="Package_DIP:DIP-28_W7.62mm",
        )
        header = Component(
            symbol="Connector_Generic:Conn_02x10_Odd_Even",
            ref="J1",
            footprint="Connector_PinHeader_2.54mm:PinHeader_2x10_P2.54mm_Vertical",
        )
        gnd = Net("GND")
        nets = []
        for index, pin_name in enumerate(port_pins):
            net = Net(f"BUS_DATA_{pin_name}")
            mcu[pin_name] += net
            header[index + 1] += net
            nets.append(net)
        for index in range(4):
            resistor = Component(
                symbol="Device:R",
                ref=f"R{index + 1}",
                value="10k",
                footprint="Resistor_SMD:R_0603_1608Metric",
            )
            resistor[1] += nets[index]
            resistor[2] += gnd

    project_dir = tmp_path_factory.mktemp("bus") / "bus_labels"
    bus_labels().generate_kicad_project(
        str(project_dir), generate_pcb=False, force_regenerate=True
    )
    return (project_dir / "bus_labels.kicad_sch").read_text()


def test_bus_labels_do_not_overlap(bus_schematic: str) -> None:
    labels = _parse_labels(bus_schematic)
    assert len(labels) >= 40, f"expected labels for every bus pin, got {len(labels)}"

    # Identical labels at an identical anchor are drawn on top of each other
    # harmlessly; only distinct anchors are checked.
    unique = sorted(set(labels))
    boxes = [(lbl, _label_box(x, y, a, lbl)) for (lbl, x, y, a) in unique]

    collisions = [
        (a[0], b[0]) for a, b in combinations(boxes, 2) if _overlaps(a[1], b[1])
    ]
    assert (
        not collisions
    ), f"{len(collisions)} overlapping labels, e.g. {collisions[:5]}"


def test_power_symbols_not_on_signal_labels(bus_schematic: str) -> None:
    label_anchors = {
        (round(x, 2), round(y, 2)) for (_, x, y, _) in _parse_labels(bus_schematic)
    }
    power_anchors = {
        (round(x, 2), round(y, 2)) for (x, y) in _parse_power_symbols(bus_schematic)
    }

    assert power_anchors, "expected GND power symbols"
    shared = label_anchors & power_anchors
    assert not shared, f"power symbols placed on signal label anchors: {sorted(shared)}"
