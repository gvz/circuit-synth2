"""Synthetic group and link fixtures shared by the local-wiring unit tests.

Each group builder returns ``(group, lib, nets, layout)`` for the single group
its nets form, using real KiCad symbol data. Net names and power flags match
the circuits in ``tests/generation/wiring_fixtures.py``.

The link builders (``link_scene`` and friends) instead return
``(placed, lib, nets, items)``: several standalone placement items on an open
sheet, the input link routing works on.
"""

from typing import Optional

from circuit_synth.kicad.kicad_symbol_cache import SymbolLibCache
from circuit_synth.kicad.sch_gen.local_wiring.geometry import (
    GRID,
    Rect,
    pin_position,
    snap,
    symbol_rect,
)
from circuit_synth.kicad.sch_gen.local_wiring.groups import (
    NetInfo,
    PinRef,
    infer_groups,
)
from circuit_synth.kicad.sch_gen.local_wiring.layout import (
    Placed,
    _pin_net_map,
    layout_group,
)
from circuit_synth.kicad.sch_gen.local_wiring.links import LinkItem, link_item

R, C = "Device:R", "Device:C"
LM317 = "Regulator_Linear:LM317_TO-220"
AMS1117 = "Regulator_Linear:AMS1117-3.3"
CONN4 = "Connector_Generic:Conn_01x04"


def N(name, *pins, power=False):
    """Build a NetInfo from (ref, pin) tuples."""
    return NetInfo(name, power, tuple(PinRef(r, p) for r, p in pins))


def build(symbols: dict[str, str], nets: list[NetInfo]):
    """Return (group, lib, nets, layout) for the single group the nets form."""
    lib = {ref: SymbolLibCache.get_symbol_data(sym) for ref, sym in symbols.items()}
    counts = {ref: len({p["number"] for p in d["pins"]}) for ref, d in lib.items()}
    groups, _ = infer_groups(counts, nets, set())
    assert len(groups) == 1
    return groups[0], lib, nets, layout_group(groups[0], lib, nets)


def divider():
    """LM317 with a feedback divider on ADJ (divider_feedback)."""
    return build(
        {"U1": LM317, "R1": R, "R2": R},
        [
            N("VOUT", ("U1", "2"), ("R1", "1")),
            N("ADJ", ("U1", "1"), ("R1", "2"), ("R2", "1")),
            N("GND", ("R2", "2"), power=True),
        ],
    )


def transistor_switch():
    """NPN switch with base resistor and collector pull-up."""
    return build(
        {"Q1": "Device:Q_NPN", "R1": R, "R2": R},
        [
            N("CTRL", ("R1", "1")),
            N("BASE", ("R1", "2"), ("Q1", "B")),
            N("+5V", ("R2", "1"), power=True),
            N("COLL", ("R2", "2"), ("Q1", "C")),
            N("GND", ("Q1", "E"), power=True),
        ],
    )


def adjacent_pins():
    """Four-pin header driving four series resistors."""
    nets = []
    for n in range(1, 5):
        nets.append(N(f"SIG_{n}", ("J1", str(n)), (f"R{n}", "1")))
        nets.append(N(f"OUT_{n}", (f"R{n}", "2")))
    symbols = {"J1": "Connector_Generic:Conn_01x04"}
    symbols.update({f"R{n}": R for n in range(1, 5)})
    return build(symbols, nets)


def ldo_power_rails():
    """AMS1117 whose rails are all power nets, so both caps are power satellites."""
    return build(
        {"U1": AMS1117, "C1": C, "C2": C},
        [
            N("VIN", ("U1", "3"), ("C1", "1"), power=True),
            N("VOUT", ("U1", "2"), ("C2", "1"), power=True),
            N("GND", ("U1", "1"), ("C1", "2"), ("C2", "2"), power=True),
        ],
    )


def ldo_decoupling():
    """AMS1117 with decoupling caps; VIN/VOUT are signal nets, GND is power."""
    return build(
        {"U1": AMS1117, "C1": C, "C2": C},
        [
            N("VIN", ("U1", "3"), ("C1", "1")),
            N("VOUT", ("U1", "2"), ("C2", "1")),
            N("GND", ("U1", "1"), ("C1", "2"), ("C2", "2"), power=True),
        ],
    )


def bridge_across_hub():
    """Capacitor bridging the VOUT and ADJ pins of an LM317."""
    return build(
        {"U1": LM317, "C1": C},
        [
            N("VOUT", ("U1", "2"), ("C1", "1")),
            N("ADJ", ("U1", "1"), ("C1", "2")),
        ],
    )


def two_hub_pins_one_net():
    """One net on two hub pins, each with its own stub resistor (two islands)."""
    return build(
        {"J1": "Connector_Generic:Conn_01x08", "R1": R, "R2": R},
        [
            N("SIG", ("J1", "1"), ("J1", "8"), ("R1", "1"), ("R2", "1")),
            N("A", ("R1", "2")),
            N("B", ("R2", "2")),
        ],
    )


def chain_reaches_hub():
    """Chain link R1.2-R2.1 whose net also has hub pin U1.1 (hand-built group).

    ``infer_groups`` never produces this (a chain member has no hub contact),
    but the router must still join the third pin to the chain wire.
    """
    from circuit_synth.kicad.sch_gen.local_wiring.groups import Group, Satellite

    symbols = {"U1": LM317, "R1": R, "R2": R}
    nets = [
        N("VOUT", ("U1", "2"), ("R1", "1")),
        N("MID", ("R1", "2"), ("R2", "1"), ("U1", "1")),
        N("END", ("R2", "2")),
    ]
    lib = {ref: SymbolLibCache.get_symbol_data(sym) for ref, sym in symbols.items()}
    group = Group(
        "U1",
        [
            Satellite("R1", "stub", "1", PinRef("U1", "2"), "VOUT"),
            Satellite("R2", "chain", "1", PinRef("R1", "2"), "MID"),
        ],
    )
    return group, lib, nets, layout_group(group, lib, nets)


def series_loop():
    """Two stubs whose free pins share a net: U1.2-R1-[LOOP]-R2-U1.1."""
    return build(
        {"U1": LM317, "R1": R, "R2": R},
        [
            N("VOUT", ("U1", "2"), ("R1", "1")),
            N("LOOP", ("R1", "2"), ("R2", "1")),
            N("ADJ", ("U1", "1"), ("R2", "2")),
        ],
    )


def skip_unconnected_hub_pin():
    """J1.1 and J1.3 share a net; J1.2 between them has no net at all."""
    return build(
        {"J1": "Connector_Generic:Conn_01x04", "R1": R},
        [
            N("SIG", ("J1", "1"), ("J1", "3"), ("R1", "1")),
            N("X", ("R1", "2")),
            N("Y", ("J1", "4")),
        ],
    )


def _header_with_resistors(symbol: str, n: int, net_prefix: str):
    """Hub ``J1`` (``symbol``) with ``R1..Rn``, each on its own hub pin.

    ``Ri`` pin 1 shares net ``f"{net_prefix}{i}"`` with ``J1`` pin ``i``;
    ``Ri`` pin 2 is alone on ``f"OUT_{i}"``.
    """
    nets = []
    for i in range(1, n + 1):
        nets.append(N(f"{net_prefix}{i}", ("J1", str(i)), (f"R{i}", "1")))
        nets.append(N(f"OUT_{i}", (f"R{i}", "2")))
    symbols = {"J1": symbol}
    symbols.update({f"R{i}": R for i in range(1, n + 1)})
    return build(symbols, nets)


def wide_header(n: int = 12, net_prefix: str = "vdd_io_c_1v8_"):
    """Single-row header whose adjacent pins each drive a series resistor.

    With long net names no inline stub fits, so the satellites need a fan.
    """
    return _header_with_resistors(f"Connector_Generic:Conn_01x{n:02d}", n, net_prefix)


def wide_header_shared(n: int = 12):
    """``wide_header(n)`` with a test point added to every fanned net.

    Each ``vdd_io_c_1v8_i`` net gains pin 1 of the one-pin part ``TPi``, so it
    has three pins and keeps the 60 mm fan cap. ``TPi`` belongs to no group.
    """
    nets = []
    for i in range(1, n + 1):
        nets.append(
            N(f"vdd_io_c_1v8_{i}", ("J1", str(i)), (f"R{i}", "1"), (f"TP{i}", "1"))
        )
        nets.append(N(f"OUT_{i}", (f"R{i}", "2")))
    symbols = {"J1": f"Connector_Generic:Conn_01x{n:02d}"}
    symbols.update({f"R{i}": R for i in range(1, n + 1)})
    symbols.update({f"TP{i}": "Connector:TestPoint" for i in range(1, n + 1)})
    return build(symbols, nets)


def wide_header_mixed(n: int = 12):
    """``wide_header(n)`` with a test point on every even-numbered fanned net.

    Even ``vdd_io_c_1v8_i`` nets gain pin 1 of the one-pin part ``TPi`` and
    have three pins (60 mm fan cap); odd nets keep two pins (90 mm cap). Both
    caps therefore apply to otherwise identical candidates on one hub.
    """
    nets = []
    for i in range(1, n + 1):
        pins = [("J1", str(i)), (f"R{i}", "1")]
        if i % 2 == 0:
            pins.append((f"TP{i}", "1"))
        nets.append(N(f"vdd_io_c_1v8_{i}", *pins))
        nets.append(N(f"OUT_{i}", (f"R{i}", "2")))
    symbols = {"J1": f"Connector_Generic:Conn_01x{n:02d}"}
    symbols.update({f"R{i}": R for i in range(1, n + 1)})
    symbols.update({f"TP{i}": "Connector:TestPoint" for i in range(2, n + 1, 2)})
    return build(symbols, nets)


def wide_header_with_third_pin():
    """Wide header whose first net also lands on a second hub pin.

    ``R1`` pin 1 shares ``vdd_io_c_1v8_1`` with ``J1`` pins 1 and 6, so the
    net has three pins and one of them belongs to a fanned satellite.
    """
    nets = []
    for i in range(1, 5):
        pins = [("J1", str(i)), (f"R{i}", "1")]
        if i == 1:
            pins.append(("J1", "6"))
        nets.append(N(f"vdd_io_c_1v8_{i}", *pins))
        nets.append(N(f"OUT_{i}", (f"R{i}", "2")))
    symbols = {"J1": "Connector_Generic:Conn_01x06"}
    symbols.update({f"R{i}": R for i in range(1, 5)})
    return build(symbols, nets)


def two_sided_header():
    """Two-row header (pins on both sides) with 12 series resistors."""
    return _header_with_resistors(
        "Connector_Generic:Conn_02x06_Odd_Even", 12, "vdd_io_c_1v8_"
    )


def lib_pin(lib_data, number):
    """Return the library pin dict with this number."""
    return next(p for p in lib_data["pins"] if p["number"] == number)


LINK_SCENE_CORNER: tuple[float, float] = (40.0, 40.0)  # first keepout's corner
LINK_SCENE_GAP: float = 15.0  # text-flow spacing between item cells
PLACE_GRID: float = 2 * GRID  # item origins land here, so pins stay on GRID


def item_keepout(lib_data: dict, rotation: int, ref: str, nets: list[NetInfo]) -> Rect:
    """Return a standalone item's keepout rectangle, relative to its origin.

    Args:
        lib_data: Symbol data from ``SymbolLibCache``.
        rotation: Item rotation in degrees.
        ref: Reference of the component the item holds.
        nets: All nets of the sheet. Every connected pin is sized with its
            net name, the way ``layout._pin_net_map`` does with an empty
            wired set (nothing is wired before link routing runs).

    Returns:
        The keepout rectangle relative to the symbol origin.
    """
    pin_nets = {(p.ref, p.pin): n.name for n in nets for p in n.pins}
    net_map = _pin_net_map(ref, lib_data, pin_nets, set())
    return symbol_rect(lib_data, rotation, net_map, True)


def link_items(
    symbols: dict[str, str],
    nets: list[NetInfo],
    corners: dict[str, tuple[float, float]],
    rotations: Optional[dict[str, int]] = None,
) -> tuple[dict[str, Placed], dict[str, dict], list[NetInfo], dict[str, LinkItem]]:
    """Build a link scene whose items sit at given keepout corners.

    Args:
        symbols: Library id per reference; each reference becomes its own item.
        nets: All nets of the sheet.
        corners: Wanted top-left keepout corner per reference, in sheet
            coordinates. Origins are snapped to 2.54 mm afterwards, so a
            keepout can land up to 1.27 mm off the wanted corner.
        rotations: Item rotation per reference (0 for references left out).

    Returns:
        ``(placed, lib, nets, items)``, ``items`` keyed ``f"{ref}_U1"``.
    """
    rotations = rotations or {}
    lib = {ref: SymbolLibCache.get_symbol_data(sym) for ref, sym in symbols.items()}
    placed: dict[str, Placed] = {}
    items: dict[str, LinkItem] = {}
    for ref in symbols:
        rotation = rotations.get(ref, 0)
        local = item_keepout(lib[ref], rotation, ref, nets)
        corner_x, corner_y = corners[ref]
        x = snap(corner_x - local.x1, PLACE_GRID)
        y = snap(corner_y - local.y1, PLACE_GRID)
        placed[ref] = Placed(ref, x, y, rotation)
        key = f"{ref}_U1"
        items[key] = link_item(key, [ref], [local.translated(x, y)])
    return placed, lib, nets, items


def link_scene(
    symbols: dict[str, str],
    nets: list[NetInfo],
    gap: float = LINK_SCENE_GAP,
    rotations: Optional[dict[str, int]] = None,
) -> tuple[dict[str, Placed], dict[str, dict], list[NetInfo], dict[str, LinkItem]]:
    """Lay each symbol out as its own item in a left-to-right row.

    Keepout tops are aligned and each keepout starts ``gap`` mm right of the
    previous one's right edge, the way ``place_with_text_flow`` spaces item
    cells.

    Args:
        symbols: Library id per reference, in row order.
        nets: All nets of the sheet.
        gap: Space between neighbouring keepouts.
        rotations: Item rotation per reference (0 for references left out).

    Returns:
        ``(placed, lib, nets, items)``, ``items`` keyed ``f"{ref}_U1"``.
    """
    rotations = rotations or {}
    corners: dict[str, tuple[float, float]] = {}
    x = LINK_SCENE_CORNER[0]
    for ref, sym in symbols.items():
        data = SymbolLibCache.get_symbol_data(sym)
        local = item_keepout(data, rotations.get(ref, 0), ref, nets)
        corners[ref] = (x, LINK_SCENE_CORNER[1])
        x += local.width + gap
    return link_items(symbols, nets, corners, rotations)


def crossing_link_scene() -> (
    tuple[dict[str, Placed], dict[str, dict], list[NetInfo], dict[str, LinkItem]]
):
    """Three connector items whose two links have to cross one another.

    ``U1`` and ``U2`` face each other in a row, so net ``CROSS`` is one
    straight trunk down the corridor between them. ``U3`` sits a row below,
    shifted right so that its escape column falls in the middle of that
    corridor; net ``DOWN`` therefore runs out of ``U2``, turns down inside
    the corridor and crosses the ``CROSS`` trunk on its way to ``U3``.

    ``DOWN`` is longer than ``MAX_LINK_LENGTH``: a row pitch is wider than
    the cap allows, so a caller wanting it routed has to raise the cap.

    Returns:
        ``(placed, lib, nets, items)``.
    """
    symbols = {"U1": CONN4, "U2": CONN4, "U3": CONN4}
    rotations = {"U1": 180, "U3": 180}  # U1/U3 pins face right, U2's face left
    nets = [
        N("CROSS", ("U1", "1"), ("U2", "4")),  # the two pins at the same y
        N("DOWN", ("U2", "1"), ("U3", "1")),
    ]
    row = {ref: symbols[ref] for ref in ("U1", "U2")}
    _, _, _, row_items = link_scene(row, nets, rotations=rotations)
    left = row_items["U1_U1"].keepout
    right = row_items["U2_U1"].keepout
    width = item_keepout(SymbolLibCache.get_symbol_data(CONN4), 180, "U3", nets).width
    corners = {
        "U1": (left.x1, left.y1),
        "U2": (right.x1, right.y1),
        "U3": (
            (left.x2 + right.x1) / 2 - width,  # right keepout edge mid-corridor
            max(left.y2, right.y2) + LINK_SCENE_GAP,  # one row down
        ),
    }
    return link_items(symbols, nets, corners, rotations)


GROUP_FIXTURES = {
    "ldo_decoupling": ldo_decoupling,
    "transistor_switch": transistor_switch,
    "divider_feedback": divider,
    "adjacent_pins": adjacent_pins,
    "bridge_across_hub": bridge_across_hub,
    "two_hub_pins_one_net": two_hub_pins_one_net,
    "chain_reaches_hub": chain_reaches_hub,
    "series_loop": series_loop,
    "skip_unconnected_hub_pin": skip_unconnected_hub_pin,
    "wide_header": wide_header,
    "two_sided_header": two_sided_header,
}

_EPS = 1e-6


def _on_grid(v: float) -> bool:
    from circuit_synth.kicad.sch_gen.local_wiring.geometry import GRID

    return abs(v / GRID - round(v / GRID)) * GRID < 1e-4


def _same(p, q) -> bool:
    return abs(p[0] - q[0]) < _EPS and abs(p[1] - q[1]) < _EPS


def _on_seg(pt, seg, interior: bool = False) -> bool:
    """True if ``pt`` lies on axis-aligned ``seg`` (strictly inside if ``interior``)."""
    (x1, y1), (x2, y2) = (seg.x1, seg.y1), (seg.x2, seg.y2)
    inside = (
        min(x1, x2) - _EPS <= pt[0] <= max(x1, x2) + _EPS
        and min(y1, y2) - _EPS <= pt[1] <= max(y1, y2) + _EPS
    )
    if not inside:
        return False
    if interior:
        return not (_same(pt, (x1, y1)) or _same(pt, (x2, y2)))
    return True


def _ends(seg):
    return [(seg.x1, seg.y1), (seg.x2, seg.y2)]


def _touch(a, b) -> bool:
    """Any contact between two segments other than a perpendicular crossing.

    Collinear overlap always puts an endpoint of one on the other, so checking
    endpoints covers it; a crossing of two interiors does not connect in KiCad.
    """
    return any(_on_seg(e, b) for e in _ends(a)) or any(_on_seg(e, a) for e in _ends(b))


def assert_wiring_is_electrically_sound(result, layout, lib, nets) -> None:
    """Check a WiringResult the way KiCad would connect it.

    Wire ends meeting at a point connect; a wire end on another wire's interior
    connects only with a junction there; a pin connects to a wire end on its
    endpoint. Asserts: geometry on grid and axis-aligned; every pin in
    ``wired_pins`` is connected to all other wired pins of its net; no two
    different nets (or a net and an unconnected pin) touch anywhere.
    """
    from circuit_synth.kicad.sch_gen.local_wiring.geometry import pin_position

    pin_net = {(p.ref, p.pin): n.name for n in nets for p in n.pins}
    power = {n.name for n in nets if n.is_power}
    pins = {}  # PinRef -> (point, net or None)
    for ref, pl in layout.placed.items():
        for pin in lib[ref]["pins"]:
            pt = pin_position(pl.x, pl.y, pl.rotation, pin)
            pins[PinRef(ref, pin["number"])] = (pt, pin_net.get((ref, pin["number"])))

    segs = result.segments
    for s in segs:
        assert s.net not in power, f"power net {s.net} wired"
        for v in (s.x1, s.y1, s.x2, s.y2):
            assert _on_grid(v), f"{s} off grid"
        assert (abs(s.x1 - s.x2) < _EPS) != (abs(s.y1 - s.y2) < _EPS), f"{s} skewed"
    for j in result.junctions:
        assert _on_grid(j[0]) and _on_grid(j[1]), f"junction {j} off grid"
        touching = {s.net for s in segs if _on_seg(j, s)}
        assert len(touching) == 1, f"junction {j} touches nets {touching}"
    for lab in result.labels:
        assert _on_grid(lab.x) and _on_grid(lab.y)
        assert any(
            s.net == lab.net and any(_same((lab.x, lab.y), e) for e in _ends(s))
            for s in segs
        ), f"label {lab} not on a wire end of its net"
        assert all(
            s.net == lab.net for s in segs if _on_seg((lab.x, lab.y), s)
        ), f"label {lab} touches a foreign wire"

    # (b) no two nets touch
    for i, a in enumerate(segs):
        for b in segs[i + 1 :]:
            if a.net != b.net:
                assert not _touch(a, b), f"{a} touches {b}"
        for ref_pin, (pt, net) in pins.items():
            if _on_seg(pt, a):
                assert net == a.net, f"{a} touches pin {ref_pin} of net {net}"

    # (a) connectivity with KiCad's rules (union-find over segments and pins)
    parent = {}

    def find(k):
        parent.setdefault(k, k)
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    def union(a, b):
        parent[find(a)] = find(b)

    junctions = list(result.junctions)
    for i, a in enumerate(segs):
        for j, b in enumerate(segs):
            if i >= j:
                continue
            if any(_same(e, f) for e in _ends(a) for f in _ends(b)):
                union(("s", i), ("s", j))
            for e in _ends(a):
                if _on_seg(e, b, interior=True) and any(_same(e, q) for q in junctions):
                    union(("s", i), ("s", j))
            for e in _ends(b):
                if _on_seg(e, a, interior=True) and any(_same(e, q) for q in junctions):
                    union(("s", i), ("s", j))
        for ref_pin, (pt, _) in pins.items():
            if any(_same(pt, e) for e in _ends(a)):
                union(("s", i), ("p", ref_pin))
    for p in result.wired_pins:
        assert p in pins, f"wired pin {p} not placed"
        assert pins[p][1] == pin_net.get((p.ref, p.pin))
    by_net = {}
    for p in result.wired_pins:
        by_net.setdefault(pins[p][1], []).append(p)
    for net, members in by_net.items():
        assert net is not None and net not in power
        assert len(members) >= 2, f"net {net} has a single wired pin"
        roots = {find(("p", p)) for p in members}
        assert len(roots) == 1, f"net {net} wired pins not all connected: {members}"
    for i, s in enumerate(segs):
        members = by_net.get(s.net, [])
        assert members, f"{s} belongs to a net with no wired pins"
        assert find(("s", i)) == find(
            ("p", members[0])
        ), f"{s} is not connected to the wired pins of {s.net}"
    for lab in result.labels:
        members = by_net.get(lab.net, [])
        assert members, f"label {lab} on a net with no wired pins"
        ends = [
            i
            for i, s in enumerate(segs)
            if s.net == lab.net and any(_same((lab.x, lab.y), e) for e in _ends(s))
        ]
        assert {find(("s", i)) for i in ends} == {
            find(("p", members[0]))
        }, f"label {lab} not connected to the wired pins of {lab.net}"


def assert_links_are_electrically_sound(result, placed, lib, nets, items) -> None:
    """Check a link ``WiringResult`` the way KiCad would connect it.

    Seven checks, in order: (1) every segment is axis-aligned with both
    endpoints on the 1.27 mm grid; (2) no segment touches a pin point of
    another net or of an unconnected pin; (3) no two segments of different
    nets touch or overlap (interiors that merely cross do not connect);
    (4) no segment enters a keepout other than those of the two items owning
    its own net's pins; (5) every pin in ``wired_pins`` is an endpoint of a
    segment of its net; (6) each wired net's segments and wired pins form
    exactly one connected piece; (7) ``junctions`` holds exactly the points
    where a segment end lies strictly inside another segment of the same net,
    or where three or more same-net ends meet off-pin.

    Args:
        result: The ``WiringResult`` returned by ``route_links``.
        placed: Placement the links were routed on.
        lib: Symbol library data per reference.
        nets: All nets of the sheet.
        items: Placement items by key, as passed to ``route_links``.
    """
    from circuit_synth.kicad.sch_gen.local_wiring.router import Router
    from circuit_synth.kicad.sch_gen.local_wiring.wires import _islands

    pin_net = {(p.ref, p.pin): n.name for n in nets for p in n.pins}
    net_pins = {n.name: list(n.pins) for n in nets}
    pins = {}  # PinRef -> (point, net or None)
    for ref, pl in placed.items():
        for pin in lib[ref]["pins"]:
            number = str(pin["number"])
            pins[PinRef(ref, number)] = (
                pin_position(pl.x, pl.y, pl.rotation, pin),
                pin_net.get((ref, number)),
            )
    item_of_ref = {ref: key for key in sorted(items) for ref in sorted(items[key].refs)}
    segs = result.segments

    # (1) geometry
    for s in segs:
        assert (abs(s.x1 - s.x2) < _EPS) != (abs(s.y1 - s.y2) < _EPS), f"{s} skewed"
        for v in (s.x1, s.y1, s.x2, s.y2):
            assert _on_grid(v), f"{s} off grid"

    # (2) no segment touches a foreign or unconnected pin
    for s in segs:
        for ref_pin, (pt, net) in pins.items():
            if _on_seg(pt, s):
                assert net == s.net, f"{s} touches pin {ref_pin} of net {net}"

    # (3) no two nets touch; a crossing is not a connection
    for i, a in enumerate(segs):
        for b in segs[i + 1 :]:
            if a.net != b.net:
                assert not _touch(a, b), f"{a} touches {b}"

    # (4) only the two items owning the net's pins may be entered
    for s in segs:
        allowed = {
            item_of_ref[p.ref] for p in net_pins.get(s.net, []) if p.ref in item_of_ref
        }
        box = Rect(min(s.x1, s.x2), min(s.y1, s.y2), max(s.x1, s.x2), max(s.y1, s.y2))
        for key, item in items.items():
            if key not in allowed:
                assert not box.intersects(item.keepout), f"{s} enters keepout {key}"

    # (5) every wired pin is a wire end of its net
    for p in result.wired_pins:
        assert p in pins, f"wired pin {p} not placed"
        pt, net = pins[p]
        assert net is not None, f"wired pin {p} has no net"
        assert any(
            s.net == net and any(_same(pt, e) for e in _ends(s)) for s in segs
        ), f"wired pin {p} is not a wire end of {net}"

    # (6) each wired net is exactly one connected piece
    router = Router(placed, lib, nets, Rect(-1e4, -1e4, 1e4, 1e4))
    router.segments = list(segs)
    by_net = {}
    for p in result.wired_pins:
        by_net.setdefault(pins[p][1], []).append(p)
    for net, members in by_net.items():
        assert len(members) >= 2, f"net {net} has a single wired pin"
        ordered = sorted(members, key=lambda p: (p.ref, p.pin))
        islands = _islands(router, net, ordered)
        assert len(islands) == 1, f"net {net} is not one connected piece: {islands}"
        assert islands[0][1], f"net {net} has wired pins but no wire"
    for s in segs:
        assert by_net.get(s.net), f"{s} belongs to a net with no wired pins"

    # (7) junctions are exactly the points KiCad needs one at
    pin_points = [pt for pt, _ in pins.values()]
    needed = set()
    for s in segs:
        same = [t for t in segs if t.net == s.net]
        for end in _ends(s):
            if any(_on_seg(end, t, interior=True) for t in same):
                needed.add(end)
            elif not any(_same(end, pt) for pt in pin_points):
                meeting = sum(1 for t in same for e in _ends(t) if _same(e, end))
                if meeting >= 3:
                    needed.add(end)
    for j in result.junctions:
        assert any(_same(j, e) for e in needed), f"junction {j} is not needed"
    for e in needed:
        assert any(_same(j, e) for j in result.junctions), f"missing junction at {e}"
