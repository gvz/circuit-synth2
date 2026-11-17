"""Synthetic group fixtures shared by the local-wiring unit tests.

Each builder returns ``(group, lib, nets, layout)`` for the single group its
nets form, using real KiCad symbol data. Net names and power flags match the
circuits in ``tests/generation/wiring_fixtures.py``.
"""

from circuit_synth.kicad.kicad_symbol_cache import SymbolLibCache
from circuit_synth.kicad.sch_gen.local_wiring.groups import (
    NetInfo,
    PinRef,
    infer_groups,
)
from circuit_synth.kicad.sch_gen.local_wiring.layout import layout_group

R, C = "Device:R", "Device:C"
LM317 = "Regulator_Linear:LM317_TO-220"
AMS1117 = "Regulator_Linear:AMS1117-3.3"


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


def lib_pin(lib_data, number):
    """Return the library pin dict with this number."""
    return next(p for p in lib_data["pins"] if p["number"] == number)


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
