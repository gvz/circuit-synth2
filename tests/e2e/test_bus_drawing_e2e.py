"""End-to-end checks for Stage 1 bus stubs drawn at sheet boundaries.

Every test generates the same design twice into ``tmp_path``: once with
``bus_drawing.ENABLED = False`` (today's label-only output, the baseline) and
once with stubs enabled, then compares ERC and the kicad-cli netlist.
"""

import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable, Dict, FrozenSet, List, Tuple

import pytest

from tests.e2e.bus_shape import bus_shape_problems
from circuit_synth import Bus, Component, DifferentialBus, Net, circuit
from circuit_synth.core.bus import BusRef
from circuit_synth.kicad.sch_gen import bus_drawing
from circuit_synth.quality_assurance.schematic_eval.metrics import evaluate_schematic
from circuit_synth.quality_assurance.schematic_eval.parser import parse_schematic

pytestmark = pytest.mark.skipif(
    shutil.which("kicad-cli") is None, reason="kicad-cli not available"
)

R = dict(symbol="Device:R", footprint="Resistor_SMD:R_0603_1608Metric")


def _kicad_check(project_dir: Path, top: str) -> Tuple[int, Dict[str, FrozenSet[str]]]:
    """Return (ERC violation count over all sheets, net name -> {"REF.PIN"})."""
    sch = project_dir / f"{top}.kicad_sch"
    erc = project_dir / "erc.json"
    subprocess.run(
        [
            "kicad-cli",
            "sch",
            "erc",
            "--severity-all",
            "--format",
            "json",
            "-o",
            str(erc),
            str(sch),
        ],
        check=True,
        capture_output=True,
    )
    report = json.loads(erc.read_text())
    violations = sum(len(s.get("violations", [])) for s in report.get("sheets", []))

    xml = project_dir / "net.xml"
    subprocess.run(
        [
            "kicad-cli",
            "sch",
            "export",
            "netlist",
            "--format",
            "kicadxml",
            "-o",
            str(xml),
            str(sch),
        ],
        check=True,
        capture_output=True,
    )
    nets: Dict[str, FrozenSet[str]] = {}
    for net in ET.parse(xml).getroot().findall("./nets/net"):
        nets[net.get("name")] = frozenset(
            f"{n.get('ref')}.{n.get('pin')}" for n in net.findall("node")
        )
    return violations, nets


CONN4 = dict(
    symbol="Connector_Generic:Conn_01x04",
    footprint="Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
)


def _generate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    make_top: Callable[[], Callable],
    name: str,
    enabled: bool,
    draw_wires: bool = False,
) -> Path:
    """Generate ``make_top()()`` as project ``name`` with stubs on or off."""
    work = tmp_path / ("on" if enabled else "off")
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(bus_drawing, "ENABLED", enabled)
    make_top()().generate_kicad_project(
        project_name=name,
        generate_pcb=False,
        update_source_refs=False,
        draw_wires=draw_wires,
    )
    return work / name


def _both(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    make_top: Callable[[], Callable],
    name: str,
    draw_wires: bool = False,
) -> Tuple[Path, Path]:
    """Generate baseline (stubs off) and drawn (stubs on) projects."""
    base = _generate(tmp_path, monkeypatch, make_top, name, False, draw_wires)
    drawn = _generate(tmp_path, monkeypatch, make_top, name, True, draw_wires)
    _assert_shape_clean(drawn)
    return base, drawn


def _four_bit() -> Callable:
    """The spec's design: Bus("D", 4), 4 x 10k on top, 4 x 1k in a child."""

    @circuit(name="child")
    def child(data):
        gnd = Net("GND_C")
        for n in data:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="top")
    def top():
        data = Bus("D", 4)
        gnd = Net("GND_T")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd
        child(data)

    return top


_NUM = r"(-?[0-9.]+)"


def _count(sch: str, token: str) -> int:
    """Number of ``(token ...)`` elements in ``sch`` (whitespace after the token)."""
    return len(re.findall(rf"\({token}\s", sch))


def _bus_endpoints(sch: str) -> set:
    """All (x, y) end points of ``(bus (pts ...))`` segments in ``sch``."""
    points = set()
    for m in re.finditer(r"\(bus\s+\(pts\s+(.*?)\)\s*\)", sch, re.S):
        for xy in re.finditer(rf"\(xy {_NUM} {_NUM}\)", m.group(1)):
            points.add((round(float(xy.group(1)), 2), round(float(xy.group(2)), 2)))
    return points


def test_hierarchical_bus_is_drawn(tmp_path: Path, monkeypatch) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _four_bit, "b4")

    top_sch = (drawn / "top.kicad_sch").read_text()
    child_sch = (drawn / "child.kicad_sch").read_text()
    assert _count(top_sch, "bus") >= 1
    assert _count(top_sch, "bus_entry") == 4
    assert _count(child_sch, "bus") >= 1
    assert _count(child_sch, "bus_entry") == 4
    assert bus_shape_problems(child_sch) == []

    m = re.search(
        rf'\(hierarchical_label "D\[0\.\.3\]".*?\(at {_NUM} {_NUM}', child_sch, re.S
    )
    assert m, "child has no D[0..3] hierarchical label"
    at = (round(float(m.group(1)), 2), round(float(m.group(2)), 2))
    assert at in _bus_endpoints(child_sch), (at, _bus_endpoints(child_sch))

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _siblings() -> Callable:
    """top -> mcu(data), mem(data); top itself has no components."""

    @circuit(name="mcu")
    def mcu(data):
        gnd = Net("GND_U")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="mem")
    def mem(data):
        gnd = Net("GND_M")
        for n in data:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="top")
    def top():
        data = Bus("D", 2)
        mcu(data)
        mem(data)

    return top


def _sheet_pin_points(sch: str, name: str) -> List[Tuple[float, float]]:
    """Points of every sheet pin ``name``: a right-edge pin's point moved onto
    the edge (the writer puts it 1.27 mm inside; bus lines start on the edge)."""
    points = []
    for sheet in _sheet_symbols(sch):
        for pin, x, y, _, justify in sheet["pins"]:
            if pin == name:
                points.append((sheet["x2"] if justify == "right" else x, y))
    return points


def _assert_one_bus_net(sch: str, points: List[Tuple[float, float]]) -> list:
    """Assert ``points`` all lie on one bus net; return that net's segments."""
    net = _bus_net_of(sch, points[0])
    assert net, f"no bus at {points[0]}"
    for p in points[1:]:
        assert any(_on_seg_pt(p, s) for s in net), (p, net)
    return net


def _labels_on_net(sch: str, pattern: str, net: list) -> int:
    """Number of local labels matching ``pattern`` anchored on ``net``."""
    return sum(any(_on_seg_pt(p, s) for s in net) for p in _label_points(sch, pattern))


def _junctions(sch: str) -> List[Tuple[float, float]]:
    """``(x, y)`` of every junction in ``sch``."""
    return [
        (round(float(a), 2), round(float(b), 2))
        for a, b in re.findall(rf"\(junction\s+\(at {_NUM} {_NUM}\)", sch)
    ]


def test_sibling_bus_pins_joined(tmp_path: Path, monkeypatch) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _siblings, "sib", draw_wires=True)

    top_sch = (drawn / "top.kicad_sch").read_text()
    pins = _sheet_pin_points(top_sch, "D[0..1]")
    assert len(pins) == 2
    net = _assert_one_bus_net(top_sch, pins)
    assert _labels_on_net(top_sch, r"D\[0\.\.1\]", net) == 1
    assert top_sch.count('(label "D[0..1]"') == 1
    assert _count(top_sch, "bus_entry") == 0
    assert bus_shape_problems(top_sch) == []

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def test_sibling_bus_pins_joined_without_wires(tmp_path: Path, monkeypatch) -> None:
    """draw_wires=False: the two facing pins share a row and nothing lies
    between the sheets, so one straight bus line joins them (no stubs)."""
    base, drawn = _both(tmp_path, monkeypatch, _siblings, "sib")

    top_sch = (drawn / "top.kicad_sch").read_text()
    pins = _sheet_pin_points(top_sch, "D[0..1]")
    assert len(pins) == 2
    assert pins[0][1] == pins[1][1], "fixture: facing pins on one row"
    net = _assert_one_bus_net(top_sch, pins)
    assert len(_bus_segments(top_sch)) == len(net) == 1
    (x1, y1, x2, y2) = net[0]
    assert y1 == y2 and {x1, x2} == {pins[0][0], pins[1][0]}
    assert top_sch.count('(label "D[0..1]"') == 1
    assert _labels_on_net(top_sch, r"D\[0\.\.1\]", net) == 1
    assert bus_shape_problems(top_sch) == []

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _three_siblings() -> Callable:
    """top -> mcu(data), mem(data), dsp(data); top itself has no components."""

    def leaf(name: str, value: str) -> Callable:
        @circuit(name=name)
        def sheet(data):
            gnd = Net(f"GND_{name.upper()}")
            for n in data:
                r = Component(ref="R", value=value, **R)
                r[1] += n
                r[2] += gnd

        return sheet

    mcu, mem, dsp = leaf("mcu", "10k"), leaf("mem", "1k"), leaf("dsp", "4k7")

    @circuit(name="top")
    def top():
        data = Bus("D", 2)
        mcu(data)
        mem(data)
        dsp(data)

    return top


def _siblings_parent_pins() -> Callable:
    """top -> mcu(data), mem(data); top's own resistors hold D0 and D1 too."""

    @circuit(name="mcu")
    def mcu(data):
        gnd = Net("GND_U")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="mem")
    def mem(data):
        gnd = Net("GND_M")
        for n in data:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="top")
    def top():
        data = Bus("D", 2)
        gnd = Net("GND_T")
        for n in data:
            r = Component(ref="R", value="4k7", **R)
            r[1] += n
            r[2] += gnd
        mcu(data)
        mem(data)

    return top


def test_three_sibling_bus_t_join(tmp_path: Path, monkeypatch) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _three_siblings, "sib3", draw_wires=True)

    top_sch = (drawn / "top.kicad_sch").read_text()
    pins = _sheet_pin_points(top_sch, "D[0..1]")
    assert len(pins) == 3
    net = _assert_one_bus_net(top_sch, pins)
    assert len(net) == len(_bus_segments(top_sch)), "a bus piece off the net"
    assert any(any(_on_seg_pt(j, s) for s in net) for j in _junctions(top_sch))
    assert _labels_on_net(top_sch, r"D\[0\.\.1\]", net) == 1
    assert bus_shape_problems(top_sch) == []

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def test_three_sibling_bus_without_wires_joins_facing_pair(
    tmp_path: Path, monkeypatch
) -> None:
    """draw_wires=False, three sheets in a row: the middle sheet blocks a
    straight line to the first, so only the facing middle/right pair is
    joined; the first sheet's pin keeps a labelled stub (label join)."""
    base, drawn = _both(tmp_path, monkeypatch, _three_siblings, "sib3")

    top_sch = (drawn / "top.kicad_sch").read_text()
    pins = sorted(_sheet_pin_points(top_sch, "D[0..1]"))
    assert len(pins) == 3
    pair = _assert_one_bus_net(top_sch, pins[1:])
    assert len(pair) == 1 and pair[0][1] == pair[0][3], pair
    stub = _bus_net_of(top_sch, pins[0])
    assert stub and not any(_on_seg_pt(pins[1], s) for s in stub)
    assert _labels_on_net(top_sch, r"D\[0\.\.1\]", pair) == 1
    assert _labels_on_net(top_sch, r"D\[0\.\.1\]", stub) == 1
    assert bus_shape_problems(top_sch) == []

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


@pytest.mark.parametrize("draw_wires", [False, True])
def test_parent_member_pins_get_entries_once(
    tmp_path: Path, monkeypatch, draw_wires: bool
) -> None:
    """Parent resistors on D0/D1 plus two child sheets: one set of entries.

    With draw_wires the entries hang off the joined bus at the first sheet
    pin (a T, with a junction); without it neither straight line clears the
    second sheet, so both pins keep labelled stubs and only the first
    carries the entries.
    """
    base, drawn = _both(
        tmp_path, monkeypatch, _siblings_parent_pins, "spp", draw_wires=draw_wires
    )

    top_sch = (drawn / "top.kicad_sch").read_text()
    pins = sorted(_sheet_pin_points(top_sch, "D[0..1]"))
    assert len(pins) == 2
    assert _count(top_sch, "bus_entry") == 2
    entries = _entry_starts(top_sch)
    if draw_wires:
        net = _assert_one_bus_net(top_sch, pins)
        assert all(any(_on_seg_pt(e, s) for s in net) for e in entries)
        assert any(any(_on_seg_pt(j, s) for s in net) for j in _junctions(top_sch))
        assert top_sch.count('(label "D[0..1]"') == 1
    else:
        first, second = (_bus_net_of(top_sch, p) for p in pins)
        assert not any(_on_seg_pt(pins[1], s) for s in first)
        assert all(any(_on_seg_pt(e, s) for s in first) for e in entries)
        assert top_sch.count('(label "D[0..1]"') == 2
    assert bus_shape_problems(top_sch) == []

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _neighbours() -> Callable:
    """A child with a 4-bit bus plus plain shared nets above and below its pin."""

    @circuit(name="periph")
    def periph(data, alpha, mid, zulu):
        gnd = Net("GND_P")
        for n in [*data, alpha, mid, zulu]:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="top")
    def top():
        data = Bus("D", 4)
        # Pins are sorted by name: ALPHA_LONG_NET, D[0..3], MID_NET, ZULU_NET
        alpha = Net("ALPHA_LONG_NET")
        mid = Net("MID_NET")
        zulu = Net("ZULU_NET")
        gnd = Net("GND_T")
        for n in [*data, alpha, mid, zulu]:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd
        periph(data, alpha, mid, zulu)

    return top


def test_parent_stub_clears_neighbour_pins(tmp_path: Path, monkeypatch) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _neighbours, "nb")

    base_eval = evaluate_schematic(base / "top.kicad_sch", run_erc_check=True)
    drawn_eval = evaluate_schematic(drawn / "top.kicad_sch", run_erc_check=True)
    assert drawn_eval.tier0.passed, drawn_eval.tier0
    assert drawn_eval.hard_defects.total <= base_eval.hard_defects.total, [
        d.message for d in drawn_eval.defects if d.severity == "hard"
    ]

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _wide() -> Callable:
    """A 32-bit bus passed to a child."""

    @circuit(name="child")
    def child(data):
        gnd = Net("GND_C")
        for n in data:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="top")
    def top():
        data = Bus("D", 32)
        gnd = Net("GND_T")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd
        child(data)

    return top


def test_wide_bus_stays_in_frame(tmp_path: Path, monkeypatch) -> None:
    drawn = _generate(tmp_path, monkeypatch, _wide, "wide", enabled=True)

    for name in ("top", "child"):
        text = (drawn / f"{name}.kicad_sch").read_text()
        assert _count(text, "bus_entry") == 32, name
        report = evaluate_schematic(drawn / f"{name}.kicad_sch", run_erc_check=False)
        assert report.tier0.out_of_frame_count == 0, (name, report.tier0)
        assert report.tier0.off_grid_count == 0, (name, report.tier0)


def _pass_through() -> Callable:
    """top -> mid -> leaf; mid uses only D1, D0 and D2 pass through to leaf."""

    @circuit(name="leaf")
    def leaf(data):
        gnd = Net("GND_L")
        for n in data:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="mid")
    def mid(data):
        r = Component(ref="R", value="4k7", **R)
        r[1] += data[1]
        r[2] += data[0]
        leaf(data)

    @circuit(name="top")
    def top():
        data = Bus("D", 3)
        gnd = Net("GND_T")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd
        mid(data)

    return top


def _hier_points(sch: str, text: str) -> List[Tuple[float, float]]:
    """Anchors of every hierarchical label ``text`` in ``sch``."""
    return [
        (round(float(m.group(1)), 2), round(float(m.group(2)), 2))
        for m in re.finditer(
            rf'\(hierarchical_label "{re.escape(text)}"\s+\(shape \w+\)\s+'
            rf"\(at {_NUM} {_NUM}",
            sch,
        )
    ]


def _assert_shape_clean(project_dir: Path) -> None:
    """Assert ``bus_shape_problems`` is empty on every sheet of the project."""
    for path in sorted(project_dir.glob("*.kicad_sch")):
        assert bus_shape_problems(path.read_text()) == [], path.name


@pytest.mark.parametrize("draw_wires", [False, True])
def test_pass_through_member_stays_on_the_bus(
    tmp_path: Path, monkeypatch, draw_wires: bool
) -> None:
    """A member with no pin on the middle sheet gets no entry or label there.

    KiCad 10 reports ``label_dangling`` for a member label on a sheet where
    no pin uses that member, even with a same-named partner label on the
    sheet. So D2 passes through mid inside the bus only. The mid sheet's
    hierarchical label sits on the bus that leaves the leaf's sheet pin, and
    D0 and D1 get one entry each on it.
    """
    base, drawn = _both(tmp_path, monkeypatch, _pass_through, "pt", draw_wires)

    mid_sch = (drawn / "mid.kicad_sch").read_text()
    assert _count(mid_sch, "bus_entry") == 2
    assert '(label "D2"' not in mid_sch
    (pin,) = _sheet_pin_points(mid_sch, "D[0..2]")
    net = _bus_net_of(mid_sch, pin)
    (hier,) = _hier_points(mid_sch, "D[0..2]")
    assert any(_on_seg_pt(hier, s) for s in net), (hier, net)
    assert all(any(_on_seg_pt(e, s) for s in net) for e in _entry_starts(mid_sch))
    assert '(label "D[0..2]"' not in mid_sch
    _assert_shape_clean(drawn)

    erc, nets = _kicad_check(drawn, "top")
    base_erc, base_nets = _kicad_check(base, "top")
    assert erc == 0, erc
    assert nets == base_nets


@pytest.mark.parametrize("draw_wires", [False, True])
def test_pass_through_fallback_gives_one_entry_per_member(
    tmp_path: Path, monkeypatch, draw_wires: bool
) -> None:
    """No room for mid's breakout: the fallback stubs still give D0, D1 one entry.

    The sheet pin gets a labelled stub and the child stub carries the
    members crossing into the parent; a member must not be on both.
    """
    from circuit_synth.kicad.sch_gen.schematic_writer import SchematicWriter

    monkeypatch.setattr(SchematicWriter, "_breakout_stub", lambda *a, **k: None)
    base, drawn = _both(tmp_path, monkeypatch, _pass_through, "ptf", draw_wires)

    mid_sch = (drawn / "mid.kicad_sch").read_text()
    assert _count(mid_sch, "bus_entry") == 2
    for name in ("D0", "D1"):
        # One member label at the entry, one at the resistor pin.
        assert len(_label_points(mid_sch, name)) == 2, name

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0, erc
    assert nets == base_nets


def _row_pass_through() -> Callable:
    """top -> mid -> leaf; on mid every member sits on one Conn_01x04 row."""

    @circuit(name="leaf")
    def leaf(data):
        gnd = Net("GND_L")
        for n in data:
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="mid")
    def mid(data):
        j = Component(ref="J", **CONN4)
        for i, n in enumerate(data):
            j[i + 1] += n
        leaf(data)

    @circuit(name="top")
    def top():
        data = Bus("D", 4)
        gnd = Net("GND_T")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd
        mid(data)

    return top


@pytest.mark.parametrize("draw_wires", [False, True])
def test_row_pass_through_label_on_the_bus(
    tmp_path: Path, monkeypatch, draw_wires: bool
) -> None:
    """Mid's members on one connector: its hierarchical label joins that net.

    One entry per member, the hierarchical label and the leaf's sheet pin
    on one bus net, a lead of at most 5.08 mm to the label.
    """
    base, drawn = _both(tmp_path, monkeypatch, _row_pass_through, "rpt", draw_wires)

    mid_sch = (drawn / "mid.kicad_sch").read_text()
    assert _count(mid_sch, "bus_entry") == 4
    (pin,) = _sheet_pin_points(mid_sch, "D[0..3]")
    net = _bus_net_of(mid_sch, pin)
    (hier,) = _hier_points(mid_sch, "D[0..3]")
    assert any(_on_seg_pt(hier, s) for s in net), (hier, net)
    assert all(any(_on_seg_pt(e, s) for s in net) for e in _entry_starts(mid_sch))
    assert sorted(_bus_segments(mid_sch)) == sorted(net)
    _assert_shape_clean(drawn)

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0, erc
    assert nets == base_nets


#: Direction a label's text runs from its anchor, by rotation.
_TEXT_DIRS = {0.0: (1, 0), 90.0: (0, -1), 180.0: (-1, 0), 270.0: (0, 1)}


def _bus_leads(sch_path: Path) -> List[Tuple[str, float, float]]:
    """``(label text, lead length, text length)`` of every bus label's lead.

    A lead is the bus segment a bus label sits on: a local label at one end
    with its text running over the segment, or a hierarchical label at one
    end pointing away from it. The text length is the writer's label
    estimate (``bus_drawing.label_text_rect``) of the drawn text.
    """
    parsed = parse_schematic(sch_path)
    segs = [(b.seg.x1, b.seg.y1, b.seg.x2, b.seg.y2) for b in parsed.buses]
    leads = []
    for lab in parsed.labels:
        if lab.kind not in ("local", "hierarchical"):
            continue
        if "{" not in lab.text and "[" not in lab.text:
            continue
        dx, dy = _TEXT_DIRS[float(lab.rotation) % 360]
        if lab.kind == "hierarchical":
            dx, dy = -dx, -dy
        lx, ly = lab.pos
        text = bus_drawing.label_text_rect(
            bus_drawing.LabelSpec(lab.text, 0.0, 0.0, 0.0)
        ).width
        for x1, y1, x2, y2 in segs:
            for (sx, sy), (ex, ey) in (((x1, y1), (x2, y2)), ((x2, y2), (x1, y1))):
                if abs(sx - lx) > 1e-3 or abs(sy - ly) > 1e-3:
                    continue
                if (ex - sx) * dx + (ey - sy) * dy > 0:
                    leads.append((lab.text, abs(ex - sx) + abs(ey - sy), text))
    return leads


def _bus_geometry_problems(project_dir: Path, slack: float = 3 * 2.54) -> List[str]:
    """Bus drawing defects on every sheet of ``project_dir`` (empty: clean).

    Reports any bus segment entering the inside of a sheet box or of a
    symbol's body-and-pins box, and any lead longer than its drawn label
    text plus ``slack`` mm.
    """
    problems = []
    eps = 0.01
    for sch_path in sorted(project_dir.glob("*.kicad_sch")):
        parsed = parse_schematic(sch_path)
        boxes = [(f"sheet {sh.name}", sh.bbox) for sh in parsed.sheets]
        boxes += [(sy.ref, sy.full_bbox) for sy in parsed.symbols if not sy.is_power]
        for bus in parsed.buses:
            s = bus.seg
            for name, r in boxes:
                if (
                    max(s.x1, s.x2) > r.x1 + eps
                    and min(s.x1, s.x2) < r.x2 - eps
                    and max(s.y1, s.y2) > r.y1 + eps
                    and min(s.y1, s.y2) < r.y2 - eps
                ):
                    problems.append(
                        f"{sch_path.name}: bus ({s.x1}, {s.y1})-({s.x2}, {s.y2}) "
                        f"enters {name}"
                    )
        for text, lead, text_len in _bus_leads(sch_path):
            if lead > text_len + slack:
                problems.append(
                    f"{sch_path.name}: {text} lead {lead:.2f} mm for "
                    f"{text_len:.2f} mm of text"
                )
    return problems


def _bus_segments(sch: str) -> list:
    """All ``(x1, y1, x2, y2)`` segments of ``(bus (pts ...))`` in ``sch``."""
    segs = []
    for m in re.finditer(r"\(bus\s+\(pts((?:\s*\(xy [^)]*\))+)", sch):
        pts = [
            (float(a), float(b))
            for a, b in re.findall(rf"\(xy {_NUM} {_NUM}\)", m.group(1))
        ]
        segs.extend((*p, *q) for p, q in zip(pts, pts[1:]))
    return segs


def _two_connectors() -> Callable:
    """One sheet: Bus("A", 4) joins J1 and J2 (Conn_01x04) pin for pin."""

    @circuit(name="top")
    def top():
        data = Bus("A", 4)
        j1 = Component(ref="J1", **CONN4)
        j2 = Component(ref="J2", **CONN4)
        for i, n in enumerate(data):
            j1[i + 1] += n
            j2[i + 1] += n

    return top


@pytest.mark.parametrize("draw_wires", [False, True])
def test_single_sheet_bus_draws_no_bus(
    tmp_path: Path, monkeypatch, draw_wires: bool
) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _two_connectors, "jj", draw_wires)

    sch = (drawn / "top.kicad_sch").read_text()
    assert _count(sch, "bus") == 0
    assert _count(sch, "bus_entry") == 0

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _one_group() -> Callable:
    """Bus("A", 2) used only by J1 and its two resistors (one wiring group)."""

    @circuit(name="top")
    def top():
        data = Bus("A", 2)
        gnd = Net("GND_X")
        j1 = Component(ref="J1", **CONN4)
        for i, n in enumerate(data):
            r = Component(ref="R", value="1k", **R)
            j1[i + 1] += n
            r[1] += n
            r[2] += gnd
        j1[3] += gnd
        j1[4] += gnd

    return top


def test_single_group_bus_gets_no_stub(tmp_path: Path, monkeypatch) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _one_group, "og", draw_wires=True)

    sch = (drawn / "top.kicad_sch").read_text()
    assert _count(sch, "bus") == 0
    assert _count(sch, "bus_entry") == 0

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _connector_pins(sch: str) -> set:
    """Pin points of every placed ``Conn_01x04`` (rotation 0: pins on the left)."""
    points = set()
    for m in re.finditer(
        rf'\(lib_id "Connector_Generic:Conn_01x04"\)\s*\(at {_NUM} {_NUM} {_NUM}\)', sch
    ):
        x, y, rot = (float(v) for v in m.groups())
        assert rot == 0, "helper assumes unrotated connectors"
        for k in range(4):
            points.add((round(x - 5.08, 2), round(y - 2.54 + 2.54 * k, 2)))
    return points


def _wire_segments(sch: str) -> list:
    """All ``(x1, y1, x2, y2)`` of ``(wire (pts ...))`` in ``sch``."""
    segs = []
    for m in re.finditer(r"\(wire\s+\(pts((?:\s*\(xy [^)]*\))+)", sch):
        pts = [
            (round(float(a), 2), round(float(b), 2))
            for a, b in re.findall(rf"\(xy {_NUM} {_NUM}\)", m.group(1))
        ]
        segs.extend((*p, *q) for p, q in zip(pts, pts[1:]))
    return segs


def _wires_ending_at(sch: str, points: set) -> int:
    """Number of wire segments with an end point in ``points``."""
    return sum(1 for s in _wire_segments(sch) if s[:2] in points or s[2:] in points)


def _label_points(sch: str, pattern: str) -> set:
    """Anchors of local labels whose text matches ``pattern``."""
    return {
        (round(float(m.group(1)), 2), round(float(m.group(2)), 2))
        for m in re.finditer(rf'\(label "{pattern}"\s+\(at {_NUM} {_NUM}', sch, re.S)
    }


def _bus_net_of(sch: str, start: tuple) -> list:
    """Bus segments connected (end to end or end on segment) to ``start``."""
    segs = _bus_segments(sch)
    reached = [start]
    net: list = []
    changed = True
    while changed:
        changed = False
        for s in segs:
            if s in net:
                continue
            ends = [s[:2], s[2:]]
            touch = any(_on_seg_pt(p, s) for p in reached) or any(
                _on_seg_pt(e, t) for e in ends for t in net
            )
            if touch:
                net.append(s)
                reached.extend(ends)
                changed = True
    return net


def _on_seg_pt(p: tuple, s: tuple) -> bool:
    x, y = p
    x1, y1, x2, y2 = s
    return (
        min(x1, x2) - 1e-6 <= x <= max(x1, x2) + 1e-6
        and min(y1, y2) - 1e-6 <= y <= max(y1, y2) + 1e-6
    )


def _entry_starts(sch: str) -> list:
    """``(x, y)`` bus-side points of every ``(bus_entry (at x y) ...)``."""
    return [
        (round(float(a), 2), round(float(b), 2))
        for a, b in re.findall(rf"\(bus_entry\s+\(at {_NUM} {_NUM}\)", sch)
    ]


def _child_connector() -> Callable:
    """Parent Bus("D", 4) on 4 resistors; the child holds one Conn_01x04."""

    @circuit(name="child")
    def child(data):
        j = Component(ref="J", **CONN4)
        for i, n in enumerate(data):
            j[i + 1] += n

    @circuit(name="top")
    def top():
        data = Bus("D", 4)
        gnd = Net("GND_T")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd
        child(data)

    return top


def test_hub_pins_wired_in_child(tmp_path: Path, monkeypatch) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _child_connector, "hub", draw_wires=True)

    sch = (drawn / "child.kicad_sch").read_text()
    pins = _connector_pins(sch)
    assert len(pins) == 4
    assert _wires_ending_at(sch, pins) == 4
    assert not (_label_points(sch, r"D\d") & pins), "pin-level member label left"
    assert _count(sch, "bus_entry") == 4

    # The entries reach the hierarchical label either over bus segments or
    # through a second D[0..3] label on the entries' bus.
    m = re.search(
        rf'\(hierarchical_label "D\[0\.\.3\]".*?\(at {_NUM} {_NUM}', sch, re.S
    )
    assert m, "child has no D[0..3] hierarchical label"
    hier = (round(float(m.group(1)), 2), round(float(m.group(2)), 2))
    from_hier = _bus_net_of(sch, hier)
    # This design routes: bus segments join the hierarchical label's stub to
    # the row's bus line, reaching every entry.
    routed = all(any(_on_seg_pt(e, s) for s in from_hier) for e in _entry_starts(sch))
    assert routed, "bus not routed from the hierarchical label to the row"

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _parent_hub() -> Callable:
    """Parent J (Conn_01x04) holds D0..D3; the bus continues into a child."""

    @circuit(name="child")
    def child(data):
        gnd = Net("GND_C")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd

    @circuit(name="top")
    def top():
        data = Bus("D", 4)
        j = Component(ref="J", **CONN4)
        for i, n in enumerate(data):
            j[i + 1] += n
        child(data)

    return top


def _sheet_pin_stub_start(sch: str, name: str) -> tuple:
    """Bus end point at the sheet pin ``name`` (within 1.3 mm of the pin).

    The sheet pin is written 1.27 mm inside the sheet edge; its stub starts
    on the edge.
    """
    m = re.search(rf'\(pin "{re.escape(name)}" \w+\s+\(at {_NUM} {_NUM}', sch, re.S)
    assert m, f"no sheet pin {name}"
    px, py = float(m.group(1)), float(m.group(2))
    near = [
        p
        for p in _bus_endpoints(sch)
        if abs(p[0] - px) <= 1.3 and abs(p[1] - py) < 1e-6
    ]
    assert near, f"no bus starts at sheet pin {name}"
    return near[0]


def test_parent_hub_pins_wired(tmp_path: Path, monkeypatch) -> None:
    """Parent-side hub: J's pins wired at a row, the sheet pin joined to it.

    The sheet pin's bus is routed to the row's lead end: one bus net, named
    once (by the row's D[0..3] label), with entries only at the row.
    """
    base, drawn = _both(tmp_path, monkeypatch, _parent_hub, "ph", draw_wires=True)

    sch = (drawn / "top.kicad_sch").read_text()
    pins = _connector_pins(sch)
    assert len(pins) == 4
    assert _wires_ending_at(sch, pins) == 4
    assert not (_label_points(sch, r"D\d") & pins), "pin-level member label left"
    # Only the row has entries: the sheet pin carries no row-wired member.
    assert _count(sch, "bus_entry") == 4

    sheet_bus = _bus_net_of(sch, _sheet_pin_stub_start(sch, "D[0..3]"))
    assert sheet_bus, "no bus at the sheet pin"
    entries = _entry_starts(sch)
    assert all(
        any(_on_seg_pt(e, s) for s in sheet_bus) for e in entries
    ), "sheet pin not joined to the row"
    assert len(sheet_bus) == len(_bus_segments(sch)), "a bus piece off the net"
    assert _labels_on_net(sch, r"D\[0\.\.3\]", sheet_bus) == 1
    assert sch.count('(label "D[0..3]"') == 1
    assert bus_shape_problems(sch) == []

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _diff_bus(make_bus: Callable[[], DifferentialBus]) -> Callable:
    """``make_bus()`` on top (10k per leg) passed to a child (1k per leg)."""

    @circuit(name="child")
    def child(lanes):
        gnd = Net("GND_C")
        for pair in lanes:
            for leg in pair:
                r = Component(ref="R", value="1k", **R)
                r[1] += leg
                r[2] += gnd

    @circuit(name="top")
    def top():
        lanes = make_bus()
        gnd = Net("GND_T")
        for pair in lanes:
            for leg in pair:
                r = Component(ref="R", value="10k", **R)
                r[1] += leg
                r[2] += gnd
        child(lanes)

    return top


def _bus_aliases(project_dir: Path) -> dict:
    """The ``schematic.bus_aliases`` of the project's ``.kicad_pro`` ({} if absent)."""
    (pro,) = project_dir.glob("*.kicad_pro")
    data = json.loads(pro.read_text())
    return data.get("schematic", {}).get("bus_aliases") or {}


def test_differential_bus_is_drawn(tmp_path: Path, monkeypatch) -> None:
    def usb() -> Callable:
        return _diff_bus(lambda: DifferentialBus("USB", lanes=("D",)))

    base, drawn = _both(tmp_path, monkeypatch, usb, "dusb")

    label = "{USB_D_P USB_D_N}"
    top_sch = (drawn / "top.kicad_sch").read_text()
    child_sch = (drawn / "child.kicad_sch").read_text()
    assert _count(top_sch, "bus_entry") == 2
    assert _count(child_sch, "bus_entry") == 2
    assert f'(pin "{label}"' in top_sch
    assert f'(label "{label}"' in top_sch
    assert f'(hierarchical_label "{label}"' in child_sch
    assert _bus_aliases(drawn) == {}

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets
    assert {"/USB_D_P", "/USB_D_N"} <= set(nets)


def test_wide_group_bus_uses_alias(tmp_path: Path, monkeypatch) -> None:
    def mdi() -> Callable:
        return _diff_bus(lambda: DifferentialBus("ETH0_MDI", 4))

    base, drawn = _both(tmp_path, monkeypatch, mdi, "dmdi")

    members = [f"ETH0_MDI{i}_{s}" for i in range(4) for s in "PN"]
    assert _bus_aliases(drawn) == {"ETH0_MDI": members}
    top_sch = (drawn / "top.kicad_sch").read_text()
    child_sch = (drawn / "child.kicad_sch").read_text()
    assert '(pin "{ETH0_MDI}"' in top_sch
    assert '(label "{ETH0_MDI}"' in top_sch
    assert '(hierarchical_label "{ETH0_MDI}"' in child_sch
    full = "{" + " ".join(members) + "}"
    assert full not in top_sch and full not in child_sch
    assert _count(top_sch, "bus_entry") == 8
    assert _count(child_sch, "bus_entry") == 8
    # The parent's sheet-pin stub carries the 8 entries; it turns away from
    # the resistors' pin labels instead of growing a long lead.
    problems = _bus_geometry_problems(drawn)
    assert bus_shape_problems(top_sch) == []
    assert not problems, problems

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets
    assert {f"/{m}" for m in members} <= set(nets)
    assert all(len(nets[f"/{m}"]) == 2 for m in members)


def test_wide_group_bus_logs_alias(tmp_path: Path, monkeypatch, caplog) -> None:
    """Bus logs name a wide group bus by its drawn alias, not its member list."""
    import logging

    def mdi() -> Callable:
        return _diff_bus(lambda: DifferentialBus("ETH0_MDI", 4))

    caplog.set_level(logging.INFO, logger="circuit_synth.kicad.sch_gen")
    _generate(tmp_path, monkeypatch, mdi, "lmdi", True, draw_wires=True)

    members = [f"ETH0_MDI{i}_{s}" for i in range(4) for s in "PN"]
    full = "{" + " ".join(members) + "}"
    bus_logs = [
        r.getMessage()
        for r in caplog.records
        if r.name.startswith("circuit_synth.kicad.sch_gen") and "bus" in r.getMessage()
    ]
    assert any("{ETH0_MDI}" in m for m in bus_logs), bus_logs
    assert not [m for m in bus_logs if full in m]


CONN8 = dict(
    symbol="Connector_Generic:Conn_01x08",
    footprint="Connector_PinHeader_2.54mm:PinHeader_1x08_P2.54mm_Vertical",
)


def _mixed() -> Callable:
    """MCU hub, a bus into a child, a same-sheet group bus and an aliased bus.

    U (ATmega328P-P) holds D0..D7 (continuing into child ``mem``) and
    A0..A3 (shared with J on the same sheet); eight 10k resistors hold the
    legs of DifferentialBus("ETH0_MDI", 4), which continues into ``phy``.
    """

    @circuit(name="mem")
    def mem(data):
        j = Component(ref="J", **CONN8)
        for i, n in enumerate(data):
            j[i + 1] += n

    @circuit(name="phy")
    def phy(mdi):
        gnd = Net("GND_PHY")
        for pair in mdi:
            for leg in pair:
                r = Component(ref="R", value="49R9", **R)
                r[1] += leg
                r[2] += gnd

    @circuit(name="top")
    def top():
        vcc = Net("VCC")
        gnd = Net("GND")
        data = Bus("D", 8)
        addr = Bus("A", 4)
        u1 = Component(
            ref="U",
            symbol="MCU_Microchip_ATmega:ATmega328P-P",
            footprint="Package_DIP:DIP-28_W7.62mm",
        )
        u1["VCC"] += vcc
        u1["AVCC"] += vcc
        u1["GND"] += gnd
        for i, n in enumerate(data):
            u1[f"PD{i}"] += n
        for i, n in enumerate(addr):
            u1[f"PC{i}"] += n
        j2 = Component(ref="J", **CONN4)
        for i, n in enumerate(addr):
            j2[i + 1] += n
        mdi = DifferentialBus("ETH0_MDI", 4)
        for pair in mdi:
            for leg in pair:
                r = Component(ref="R", value="10k", **R)
                r[1] += leg
                r[2] += gnd
        phy(mdi)
        mem(data)

    return top


@pytest.mark.parametrize("draw_wires", [False, True])
def test_mixed_design_bus_geometry(
    tmp_path: Path, monkeypatch, draw_wires: bool
) -> None:
    """Every kind of bus on one design: no bus line through a box, short leads."""
    base, drawn = _both(tmp_path, monkeypatch, _mixed, "mix", draw_wires=draw_wires)

    top_sch = (drawn / "top.kicad_sch").read_text()
    assert '(pin "{ETH0_MDI}"' in top_sch
    assert _count(top_sch, "bus") > 0
    problems = _bus_geometry_problems(drawn)
    assert not problems, problems
    # The hub row the far D[0..7] sheet pin cannot reach (draw_wires) ends in
    # the bus label: a label join, no free bus end.
    _assert_shape_clean(drawn)

    # The MCU's unused pins give the same ERC findings with and without buses.
    erc, nets = _kicad_check(drawn, "top")
    base_erc, base_nets = _kicad_check(base, "top")
    assert erc == base_erc
    assert nets == base_nets


CONN8 = dict(
    symbol="Connector_Generic:Conn_01x08",
    footprint="Connector_PinHeader_2.54mm:PinHeader_1x08_P2.54mm_Vertical",
)
SR = dict(symbol="74xx:74HC595", footprint="Package_SO:SOIC-16_3.9x9.9mm_P1.27mm")


def _symbol_pins(
    sch: str, lib_id: str, offsets: Dict[str, Tuple[float, float]]
) -> Dict[str, Tuple[float, float]]:
    """Sheet points of the pins ``offsets`` (name -> symbol x, y up) of ``lib_id``.

    Assumes one unrotated placement.
    """
    points: Dict[str, Tuple[float, float]] = {}
    for m in re.finditer(
        rf'\(lib_id "{re.escape(lib_id)}"\)\s*\(at {_NUM} {_NUM} {_NUM}\)', sch
    ):
        x, y, rot = (float(v) for v in m.groups())
        assert rot == 0, "helper assumes unrotated symbols"
        for name, (dx, dy) in offsets.items():
            points[name] = (round(x + dx, 2), round(y - dy, 2))
    return points


def _conn8_pins(sch: str) -> Dict[str, Tuple[float, float]]:
    """Pin number -> sheet point of the placed ``Conn_01x08``."""
    offsets = {str(k): (-5.08, 7.62 - 2.54 * (k - 1)) for k in range(1, 9)}
    return _symbol_pins(sch, "Connector_Generic:Conn_01x08", offsets)


#: 74HC595 pins used by the tests: name -> symbol offset (x, y up).
_SR_PINS = {
    "QA": (10.16, 10.16),
    "QB": (10.16, 7.62),
    "QC": (10.16, 5.08),
    "SER": (-10.16, 10.16),
}


def _hier_at(sch: str, text: str) -> Tuple[float, float]:
    """Anchor of the hierarchical label ``text``."""
    m = re.search(
        rf'\(hierarchical_label "{re.escape(text)}".*?\(at {_NUM} {_NUM}', sch, re.S
    )
    assert m, f"no hierarchical label {text}"
    return round(float(m.group(1)), 2), round(float(m.group(2)), 2)


def _gap_row() -> Callable:
    """Child J1 (Conn_01x08): D0, D1 on pins 1, 2, D2 on pin 4; pin 3 on X.

    X's resistor sits on the parent, so pin 3 carries a pin label (the gap
    the row's bus passes). A resistor on X inside the child would become a
    local-wiring stub on pin 3, wired straight through the row's bus space.
    """

    @circuit(name="child")
    def child(data, x):
        j = Component(ref="J", **CONN8)
        j[1] += data[0]
        j[2] += data[1]
        j[4] += data[2]
        j[3] += x
        j.no_connect(5, 6, 7, 8)

    @circuit(name="top")
    def top():
        data = Bus("D", 3)
        x = Net("X")
        gnd = Net("GND_T")
        for n in (*data, x):
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd
        child(data, x)

    return top


def test_hub_row_with_gap_is_wired(tmp_path: Path, monkeypatch) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _gap_row, "gap", draw_wires=True)

    sch = (drawn / "child.kicad_sch").read_text()
    pins = _conn8_pins(sch)
    members = {pins["1"], pins["2"], pins["4"]}
    assert _wires_ending_at(sch, members) >= 3
    assert not (_label_points(sch, r"D\d") & members), "pin-level member label left"
    assert _count(sch, "bus_entry") == 3
    hier_net = _bus_net_of(sch, _hier_at(sch, "D[0..2]"))
    assert all(
        any(_on_seg_pt(e, s) for s in hier_net) for e in _entry_starts(sch)
    ), "entries not on the hierarchical label's bus"
    assert bus_shape_problems(sch) == []

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _gap_row_wired() -> Callable:
    """The brief's gap design: X's resistor sits in the child, on J1 pin 3."""

    @circuit(name="child")
    def child(data):
        j = Component(ref="J", **CONN8)
        j[1] += data[0]
        j[2] += data[1]
        j[4] += data[2]
        x = Net("X")
        gnd = Net("GND_C")
        j[3] += x
        r = Component(ref="R", value="1k", **R)
        r[1] += x
        r[2] += gnd
        j[5] += gnd
        j.no_connect(6, 7, 8)

    @circuit(name="top")
    def top():
        data = Bus("D", 3)
        gnd = Net("GND_T")
        for n in data:
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += gnd
        child(data)

    return top


def test_gap_pin_wired_to_child_resistor(tmp_path: Path, monkeypatch) -> None:
    """Outcome pinned: the row falls back to the stub.

    Local wiring puts R1 straight out from J1 pin 3, its wire ending on R1
    12.7 mm out. The row offset clears that wire (bus line 17.78 mm out),
    but the bus line then runs over R1's body, so the row does not fit and
    the child keeps its stub with all three entries; the pins keep their
    labels.
    """
    base, drawn = _both(tmp_path, monkeypatch, _gap_row_wired, "gapw", draw_wires=True)

    sch = (drawn / "child.kicad_sch").read_text()
    pins = _conn8_pins(sch)
    members = {pins["1"], pins["2"], pins["4"]}
    labelled = set()
    for name in ("D0", "D1", "D2"):
        labelled |= _label_points(sch, name) & members
    assert labelled == members, "row wired: member pins lost their labels"
    assert _count(sch, "bus_entry") == 3
    # The wire J1.3 - R1 stays as local wiring drew it.
    assert _wires_ending_at(sch, {pins["3"]}) == 1
    hier_net = _bus_net_of(sch, _hier_at(sch, "D[0..2]"))
    assert all(any(_on_seg_pt(e, s) for s in hier_net) for e in _entry_starts(sch))
    assert bus_shape_problems(sch) == []

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _group_bus(name: str, members: Tuple[str, ...]) -> List[Net]:
    """Nets of an unnamed group bus ``{members...}`` (as DifferentialBus makes)."""
    nets = []
    for i, member in enumerate(members):
        net = Net(member)
        net.bus = BusRef(name, len(members), i, members=members)
        nets.append(net)
    return nets


def _shift_register(members: Tuple[str, ...]) -> Callable[[], Callable]:
    """Factory: child U1 (74HC595) holds the group bus ``members``, each on
    the pin named by its prefix (``QA_N`` -> QA); top puts a 10k on each."""

    def make() -> Callable:
        @circuit(name="child")
        def child(sig):
            u = Component(ref="U", **SR)
            used = set()
            for net in sig:
                pin = net.name.split("_")[0]
                u[pin] += net
                used.add(pin)
            free = ["QA", "QB", "QC", "QD", "QE", "QF", "QG", "QH", "QH'", "SER"]
            free += ["SRCLK", "RCLK", "~{SRCLR}", "~{OE}", "VCC", "GND"]
            u.no_connect(*[p for p in free if p not in used])

        @circuit(name="top")
        def top():
            sig = _group_bus("SIG", members)
            gnd = Net("GND_T")
            for n in sig:
                r = Component(ref="R", value="10k", **R)
                r[1] += n
                r[2] += gnd
            child(sig)

        return top

    return make


def test_hub_two_sides_row_plus_breakout(tmp_path: Path, monkeypatch) -> None:
    make = _shift_register(("QA_N", "QB_N", "QC_N", "SER_N"))
    base, drawn = _both(tmp_path, monkeypatch, make, "sr4", draw_wires=True)

    sch = (drawn / "child.kicad_sch").read_text()
    pins = _symbol_pins(sch, "74xx:74HC595", _SR_PINS)
    row = {pins["QA"], pins["QB"], pins["QC"]}
    assert _wires_ending_at(sch, row) >= 3
    assert not (_label_points(sch, r"Q[ABC]_N") & row), "pin-level member label left"
    assert _count(sch, "bus_entry") == 4
    # SER keeps its pin label; a breakout entry carries SER_N on the same bus.
    assert pins["SER"] in _label_points(sch, "SER_N")
    assert len(_label_points(sch, "SER_N")) == 2
    hier_net = _bus_net_of(sch, _hier_at(sch, "{QA_N QB_N QC_N SER_N}"))
    assert all(any(_on_seg_pt(e, s) for s in hier_net) for e in _entry_starts(sch))
    assert bus_shape_problems(sch) == []

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def test_single_member_side_falls_back(tmp_path: Path, monkeypatch) -> None:
    make = _shift_register(("QA_N", "SER_N"))
    base, drawn = _both(tmp_path, monkeypatch, make, "sr2", draw_wires=True)

    sch = (drawn / "child.kicad_sch").read_text()
    pins = _symbol_pins(sch, "74xx:74HC595", _SR_PINS)
    # No row: both pins keep their labels; a stub_left_of comb carries both.
    assert pins["QA"] in _label_points(sch, "QA_N")
    assert pins["SER"] in _label_points(sch, "SER_N")
    assert _count(sch, "bus_entry") == 2
    hier_net = _bus_net_of(sch, _hier_at(sch, "{QA_N SER_N}"))
    assert all(any(_on_seg_pt(e, s) for s in hier_net) for e in _entry_starts(sch))
    assert bus_shape_problems(sch) == []

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _sheet_symbols(sch: str) -> List[dict]:
    """Sheet symbols of ``sch``: box and ``(name, x, y, rotation, justify)`` per pin."""
    sheets = []
    for block in re.split(r"\n\t\(", sch):
        if not block.startswith("sheet\n"):
            continue
        at = re.search(rf"\n\t\t\(at {_NUM} {_NUM}\)", block)
        size = re.search(rf"\n\t\t\(size {_NUM} {_NUM}\)", block)
        pins = [
            (
                m.group(1),
                float(m.group(2)),
                float(m.group(3)),
                float(m.group(4)),
                m.group(5),
            )
            for m in re.finditer(
                rf'\n\t\t\(pin "([^"]+)" \w+\s+\(at {_NUM} {_NUM} {_NUM}\)'
                r"(?:(?!\n\t\t\().)*?\(justify (\w+)\)",
                block,
                re.S,
            )
        ]
        x, y = float(at.group(1)), float(at.group(2))
        w, h = float(size.group(1)), float(size.group(2))
        sheets.append({"x1": x, "y1": y, "x2": x + w, "y2": y + h, "pins": pins})
    return sheets


def _assert_pins_face_partner(sch: str) -> int:
    """Assert every bus sheet pin sits on the edge toward its partner sheets.

    Returns:
        The number of left-edge pins.
    """
    sheets = _sheet_symbols(sch)
    left = 0
    for own in sheets:
        centre = (own["x1"] + own["x2"]) / 2
        for name, x, _, rot, justify in own["pins"]:
            if "[" not in name:
                continue
            partners = [
                (s["x1"] + s["x2"]) / 2
                for s in sheets
                if s is not own and any(p[0] == name for p in s["pins"])
            ]
            if partners and all(c < centre for c in partners):
                assert abs(x - own["x1"]) < 1e-6 and rot == 180, (name, x, rot, own)
                assert justify == "left", (name, justify)
                left += 1
            else:
                assert abs(x - own["x2"]) <= 1.27 + 1e-6 and rot == 0, (
                    name,
                    x,
                    rot,
                    own,
                )
                assert justify == "right", (name, justify)
    return left


@pytest.mark.parametrize("draw_wires", [False, True])
def test_bus_pins_face_partner(tmp_path: Path, monkeypatch, draw_wires: bool) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _siblings, "face", draw_wires)

    top_sch = (drawn / "top.kicad_sch").read_text()
    assert len(_sheet_symbols(top_sch)) == 2
    assert _assert_pins_face_partner(top_sch) == 1

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets


def _plain_siblings() -> Callable:
    """top -> mcu(a, b), mem(a, b) sharing plain nets, no bus."""

    @circuit(name="mcu")
    def mcu(a, b):
        r = Component(ref="R", value="10k", **R)
        r[1] += a
        r[2] += b

    @circuit(name="mem")
    def mem(a, b):
        r = Component(ref="R", value="1k", **R)
        r[1] += a
        r[2] += b

    @circuit(name="top")
    def top():
        a, b = Net("SIG_A"), Net("SIG_B")
        mcu(a, b)
        mem(a, b)

    return top


def test_bus_free_sheet_pins_unchanged(tmp_path: Path, monkeypatch) -> None:
    drawn = _generate(tmp_path, monkeypatch, _plain_siblings, "plain", True)

    top_sch = (drawn / "top.kicad_sch").read_text()
    sheets = _sheet_symbols(top_sch)
    assert len(sheets) == 2
    for sheet in sheets:
        assert len(sheet["pins"]) == 2
        for name, x, _, rot, justify in sheet["pins"]:
            assert rot == 0 and abs(x - sheet["x2"]) <= 1.27 + 1e-6, (name, x, rot)
            assert justify == "right", (name, justify)


#: ATmega328P-P pins used by the MCU hub test: name -> symbol offset (x, y up).
_MCU_PINS = {
    "PB4": (15.24, 20.32),
    "PB5": (15.24, 17.78),
    "XTAL2/PB7": (15.24, 12.7),
    "PC0": (15.24, 7.62),
    "PC1": (15.24, 5.08),
    "PC2": (15.24, 2.54),
    "PC4": (15.24, -2.54),
}
MCU = dict(
    symbol="MCU_Microchip_ATmega:ATmega328P-P", footprint="Package_DIP:DIP-28_W7.62mm"
)
CAP = dict(symbol="Device:C", footprint="Capacitor_SMD:C_0603_1608Metric")


def _mcu_hub() -> Callable:
    """Child MCU (ATmega328P-P) with two buses on its right pin column.

    A[0..3] on PC0, PC1, PC2, PC4 (gap PC3) and B[0..2] on PB4, PB5, PB7
    (gap PB6). PD0 and PD1 each carry a 10k and a 100n that local wiring
    places in front of the column, below A's row. A's row fits only when the
    collision check ignores the margin-inflated keep-outs of those
    passives; B's row sits right above A's, so its lead fits only at its
    far (top) end.
    """

    @circuit(name="mcu")
    def mcu(adc, ctl):
        u = Component(ref="U", **MCU)
        for pin, n in zip(("PC0", "PC1", "PC2", "PC4"), adc):
            u[pin] += n
        for pin, n in zip(("PB4", "PB5", "XTAL2/PB7"), ctl):
            u[pin] += n
        ref = Net("REF_N")
        for pin in ("PD0", "PD1"):
            n = Net(f"N_{pin}")
            u[pin] += n
            r = Component(ref="R", value="10k", **R)
            r[1] += n
            r[2] += ref
            c = Component(ref="C", value="100n", **CAP)
            c[1] += n
            c[2] += ref
        used = {"23", "24", "25", "27", "18", "19", "10", "2", "3"}
        u.no_connect(*[str(k) for k in range(1, 29) if str(k) not in used])

    @circuit(name="top")
    def top():
        adc = Bus("A", 4)
        ctl = Bus("B", 3)
        gnd = Net("GND_T")
        for n in (*adc, *ctl):
            r = Component(ref="R", value="1k", **R)
            r[1] += n
            r[2] += gnd
        mcu(adc, ctl)

    return top


def test_mcu_hub_rows_wired_past_passives(tmp_path: Path, monkeypatch) -> None:
    base, drawn = _both(tmp_path, monkeypatch, _mcu_hub, "mcuhub", draw_wires=True)

    sch = (drawn / "mcu.kicad_sch").read_text()
    pins = _symbol_pins(sch, MCU["symbol"], _MCU_PINS)
    rows = {
        "A[0..3]": {pins[p] for p in ("PC0", "PC1", "PC2", "PC4")},
        "B[0..2]": {pins[p] for p in ("PB4", "PB5", "XTAL2/PB7")},
    }
    assert _count(sch, "bus_entry") == 7
    for text, row in rows.items():
        assert _wires_ending_at(sch, row) >= len(row), text
        assert not (_label_points(sch, r"[AB]\d") & row), "pin-level member label left"
        hier = _hier_at(sch, text)
        hier_net = _bus_net_of(sch, hier)
        on_net = [
            e for e in _entry_starts(sch) if any(_on_seg_pt(e, s) for s in hier_net)
        ]
        assert len(on_net) == len(row), text
        # The hierarchical label sits beside the chip, not in the left column.
        assert hier[0] > max(x for x, _ in row), text
    # B's lead leaves at its far (top) end: the label is above B's lowest pin.
    assert _hier_at(sch, "B[0..2]")[1] < pins["XTAL2/PB7"][1]
    assert bus_shape_problems(sch) == []

    erc, nets = _kicad_check(drawn, "top")
    _, base_nets = _kicad_check(base, "top")
    assert erc == 0
    assert nets == base_nets
