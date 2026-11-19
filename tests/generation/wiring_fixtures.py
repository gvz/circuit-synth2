"""Small circuits used to test schematic wiring against KiCad's netlist."""

from typing import Callable, Dict, Tuple

from circuit_synth import Component, Net, circuit

R = "Resistor_SMD:R_0603_1608Metric"
C = "Capacitor_SMD:C_0603_1608Metric"


def _r(ref: str, value: str = "10k") -> Component:
    return Component(symbol="Device:R", ref=ref, value=value, footprint=R)


def _c(ref: str, value: str = "100nF") -> Component:
    return Component(symbol="Device:C", ref=ref, value=value, footprint=C)


@circuit(name="ldo_decoupling")
def ldo_decoupling():
    """AMS1117 with input and output decoupling capacitors."""
    vin, vout, gnd = Net("VIN"), Net("VOUT"), Net("GND")
    u1 = Component(
        symbol="Regulator_Linear:AMS1117-3.3",
        ref="U1",
        footprint="Package_TO_SOT_SMD:SOT-223-3_TabPin2",
    )
    c1, c2 = _c("C1", "10uF"), _c("C2", "10uF")
    u1["VI"] += vin
    u1["VO"] += vout
    u1["GND"] += gnd
    c1[1] += vin
    c1[2] += gnd
    c2[1] += vout
    c2[2] += gnd


@circuit(name="transistor_switch")
def transistor_switch():
    """NPN switch with base resistor and collector pull-up."""
    ctrl, base, coll = Net("CTRL"), Net("BASE"), Net("COLL")
    v5, gnd = Net("+5V"), Net("GND")
    q1 = Component(
        symbol="Device:Q_NPN", ref="Q1", footprint="Package_TO_SOT_SMD:SOT-23"
    )
    r1, r2 = _r("R1"), _r("R2")
    r1[1] += ctrl
    r1[2] += base
    q1["B"] += base
    r2[1] += v5
    r2[2] += coll
    q1["C"] += coll
    q1["E"] += gnd


@circuit(name="divider_feedback")
def divider_feedback():
    """LM317 with a feedback divider on ADJ."""
    vout, adj, gnd = Net("VOUT"), Net("ADJ"), Net("GND")
    u1 = Component(
        symbol="Regulator_Linear:LM317_TO-220",
        ref="U1",
        footprint="Package_TO_SOT_THT:TO-220-3_Vertical",
    )
    r1, r2 = _r("R1", "240"), _r("R2", "1k")
    u1["VO"] += vout
    u1["ADJ"] += adj
    r1[1] += vout
    r1[2] += adj
    r2[1] += adj
    r2[2] += gnd


@circuit(name="adjacent_pins")
def adjacent_pins():
    """Four-pin header driving four series resistors."""
    j1 = Component(
        symbol="Connector_Generic:Conn_01x04",
        ref="J1",
        footprint="Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
    )
    for n in range(1, 5):
        r = _r(f"R{n}")
        sig, out = Net(f"SIG_{n}"), Net(f"OUT_{n}")
        j1[n] += sig
        r[1] += sig
        r[2] += out


@circuit(name="bridge_across_hub")
def bridge_across_hub():
    """Capacitor bridging two pin nets of an LM317."""
    vout, adj = Net("VOUT"), Net("ADJ")
    u1 = Component(
        symbol="Regulator_Linear:LM317_TO-220",
        ref="U1",
        footprint="Package_TO_SOT_THT:TO-220-3_Vertical",
    )
    c1 = _c("C1")
    u1["VO"] += vout
    u1["ADJ"] += adj
    c1[1] += vout
    c1[2] += adj


@circuit(name="load")
def load(vout, gnd):
    """Child sheet: LED with series resistor from VOUT to GND."""
    led_a = Net("LED_A")
    d1 = Component(
        symbol="Device:LED",
        ref="D1",
        value="LED",
        footprint="LED_SMD:LED_0603_1608Metric",
    )
    r5 = _r("R5", "330")
    r5[1] += vout
    r5[2] += led_a
    d1["A"] += led_a
    d1["K"] += gnd


@circuit(name="two_sheet_shared")
def two_sheet_shared():
    """LDO decoupling on the root sheet plus a child load sheet."""
    vin, vout, gnd = Net("VIN"), Net("VOUT"), Net("GND")
    u1 = Component(
        symbol="Regulator_Linear:AMS1117-3.3",
        ref="U1",
        footprint="Package_TO_SOT_SMD:SOT-223-3_TabPin2",
    )
    c1, c2 = _c("C1", "10uF"), _c("C2", "10uF")
    u1["VI"] += vin
    u1["VO"] += vout
    u1["GND"] += gnd
    c1[1] += vin
    c1[2] += gnd
    c2[1] += vout
    c2[2] += gnd
    load(vout, gnd)


@circuit(name="wired_net_two_groups")
def wired_net_two_groups():
    """LM317 feedback divider plus a header J1 that forms its own group.

    J1 shares VOUT with U1's group (pin 1) but also gets its own satellite
    (C3, bridging pins 2 and 3) that touches nothing in U1's group, so J1
    becomes a real hub with a member of its own rather than staying
    ungrouped for lack of any satellite. VOUT is then wired inside U1's
    group *and* has a pin inside J1's group, which is the case the brief
    describes.
    """
    vout, adj, gnd = Net("VOUT"), Net("ADJ"), Net("GND")
    j_a, j_b = Net("J_A"), Net("J_B")
    u1 = Component(
        symbol="Regulator_Linear:LM317_TO-220",
        ref="U1",
        footprint="Package_TO_SOT_THT:TO-220-3_Vertical",
    )
    j1 = Component(
        symbol="Connector_Generic:Conn_01x04",
        ref="J1",
        footprint="Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
    )
    r1, r2 = _r("R1", "240"), _r("R2", "1k")
    c3 = _c("C3")
    u1["VO"] += vout
    u1["ADJ"] += adj
    r1[1] += vout
    r1[2] += adj
    r2[1] += adj
    r2[2] += gnd
    j1[1] += vout
    j1[2] += j_a
    j1[3] += j_b
    c3[1] += j_a
    c3[2] += j_b


@circuit(name="no_hub")
def no_hub():
    """Passives only, no multi-pin hub component."""
    a, b, gnd = Net("A"), Net("B"), Net("GND")
    r1, r2, c1 = _r("R1"), _r("R2"), _c("C1")
    r1[1] += a
    r1[2] += b
    r2[1] += b
    r2[2] += gnd
    c1[1] += a
    c1[2] += gnd


@circuit(name="no_hub_horizontal")
def no_hub_horizontal():
    """Two-pin parts whose pins face sideways, so links can reach them.

    Same shape as no_hub, but Device:D is drawn horizontally: pin 1 faces
    left and pin 2 faces right, so each pin escapes its own keepout in
    8.89 mm (under MAX_ESCAPE), where Device:R's vertical pins would need
    21.59 mm and never escape. No component has three pins, so group
    inference produces nothing and every part is its own placement item --
    which is exactly the situation the endpoint relaxation is for.

    VIN, MID and GND are all three characters long on purpose. TextFlowPlacer
    sorts placement items by descending cell area, and a cell's width grows
    with the length of the longest net name attached to it. If the names
    were different lengths, D1 and D2 would get different cell widths and
    the stable sort would place the wider one first regardless of
    declaration order -- which can easily put D2 to the left of D1. With
    all three names tied in length, D1's and D2's cells tie in area too, so
    the stable sort preserves declaration order: D1 lands left, D2 lands
    right. That is what makes MID's two pins -- D1 pin 2 (facing right) and
    D2 pin 1 (facing left) -- face each other across the gap instead of
    away from it. Renaming any one of these nets to a different length can
    silently break this fixture: the symptom is not a wrong wire but a
    quiet fallback to labels, because the only remaining path is too long
    for MAX_LINK_LENGTH.
    """
    vin, mid, gnd = Net("VIN"), Net("MID"), Net("GND")
    d1 = Component(symbol="Device:D", ref="D1", footprint="Diode_SMD:D_0603_1608Metric")
    d2 = Component(symbol="Device:D", ref="D2", footprint="Diode_SMD:D_0603_1608Metric")
    d1[1] += vin
    d1[2] += mid
    d2[1] += mid
    d2[2] += gnd


@circuit(name="no_hub_reversed")
def no_hub_reversed():
    """no_hub_horizontal with VIN renamed to A, which reverses the row order.

    The deliberate inverse of ``no_hub_horizontal``: ``A`` is one character
    where ``VIN`` is three, so D1's cell is narrower than D2's, text flow's
    descending-area sort puts D2 first and D1 lands to the *right* of D2.
    MID's two pins -- D2 pin 1 (facing left) and D1 pin 2 (facing right) --
    then both point *away* from the gap between the items instead of into
    it, so the only trunk between their escape points is the straight run
    back across both keepouts. That run measured 66.04 mm and was rejected
    for crossing both symbol bodies, which is why the net fell back to
    labels before three-segment paths existed.

    Nothing about this circuit is unusual: it is ``no_hub_horizontal`` with
    one net renamed, which is exactly how little it takes to flip the
    placement order and so which way a link's pins face.
    """
    a, mid, gnd = Net("A"), Net("MID"), Net("GND")
    d1 = Component(symbol="Device:D", ref="D1", footprint="Diode_SMD:D_0603_1608Metric")
    d2 = Component(symbol="Device:D", ref="D2", footprint="Diode_SMD:D_0603_1608Metric")
    d1[1] += a
    d1[2] += mid
    d2[1] += mid
    d2[2] += gnd


def _two_regulators(mid_name: str) -> Tuple[Net, Net]:
    """Build two regulator groups joined by a two-pin signal net.

    ``U1`` (LM317) owns ``R1``/``R2`` as an adjust divider off its input
    rail; ``U2`` (AMS1117) owns ``C1`` as its output decoupling satellite.
    The named net sits on ``U1.VO`` (facing right) and ``U2.VI`` (facing
    left) and on nothing else, so it is a link candidate: two pins in two
    different placement items.

    The divider hangs off ``VIN`` rather than ``U1``'s own output because
    ``U1.VO`` carries the link: a divider on it would give the net a third
    pin and disqualify it. ``U1``'s group is the larger of the two, which is
    what makes text flow (which sorts items by area, largest first) place it
    to the left of ``U2`` -- so ``U1.VO`` and ``U2.VI`` face each other
    across the gap instead of pointing away from it.

    Args:
        mid_name: Name of the net between the two regulators.

    Returns:
        The middle net and the ground net, for callers that pass them on to
        a child subcircuit.
    """
    vin, vout, gnd, adj = Net("VIN"), Net("VOUT"), Net("GND"), Net("ADJ")
    mid = Net(mid_name)
    u1 = Component(
        symbol="Regulator_Linear:LM317_TO-220",
        ref="U1",
        footprint="Package_TO_SOT_THT:TO-220-3_Vertical",
    )
    u2 = Component(
        symbol="Regulator_Linear:AMS1117-3.3",
        ref="U2",
        footprint="Package_TO_SOT_SMD:SOT-223-3_TabPin2",
    )
    r1, r2 = _r("R1", "240"), _r("R2", "1k")
    c1 = _c("C1", "10uF")
    u1["VI"] += vin
    u1["VO"] += mid
    u1["ADJ"] += adj
    r1[1] += vin
    r1[2] += adj
    r2[1] += adj
    r2[2] += gnd
    u2["VI"] += mid
    u2["VO"] += vout
    u2["GND"] += gnd
    c1[1] += vout
    c1[2] += gnd
    return mid, gnd


@circuit(name="hub_to_hub")
def hub_to_hub():
    """Two regulator groups joined by the two-pin signal net MID.

    The core link case: MID's only two pins are U1.VO and U2.VI, each inside
    a different group, so neither group's wiring pass can reach it. Wiring it
    needs a sheet-scope link routed across the gap text flow leaves between
    the two group cells.
    """
    _two_regulators("MID")


@circuit(name="link_past_power")
def link_past_power():
    """A standalone connector linked to a regulator group past two power pins.

    J1 has no two-pin satellite, so it stays a standalone placement item
    rather than becoming a group hub. SIG sits on J1 pin 2, between pin 1
    (GND) and pin 3 (+5V), which both get power symbols drawn on them, so
    SIG's escape stub out of J1 has to thread between those two power
    symbols without touching either.

    SIG is U1's output rather than its input because every Conn_01x04 pin
    faces left, so the connector has to sit to the right of the group it
    links to -- and the group's own pin therefore has to face right, which
    only U1.VO does.
    """
    gnd, v5 = Net("GND"), Net("+5V")
    sig, spare, vin = Net("SIG"), Net("SPARE"), Net("VIN")
    j1 = Component(
        symbol="Connector_Generic:Conn_01x04",
        ref="J1",
        footprint="Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
    )
    u1 = Component(
        symbol="Regulator_Linear:AMS1117-3.3",
        ref="U1",
        footprint="Package_TO_SOT_SMD:SOT-223-3_TabPin2",
    )
    c1 = _c("C1", "10uF")
    j1[1] += gnd
    j1[2] += sig
    j1[3] += v5
    j1[4] += spare
    u1["VI"] += vin
    u1["VO"] += sig
    u1["GND"] += gnd
    c1[1] += vin
    c1[2] += gnd


@circuit(name="link_shared_with_sheet")
def link_shared_with_sheet():
    """hub_to_hub plus a child sheet that MID also leaves the sheet through.

    MID is wired on the root sheet between the two groups *and* passed into
    the child ``load`` subcircuit, so the wired link still needs exactly one
    label. The child's sheet symbol is a third placement item competing for
    the space between the two groups, which the link must not cross.
    """
    mid, gnd = _two_regulators("MID")
    load(mid, gnd)


@circuit(name="link_long_net_name")
def link_long_net_name():
    """hub_to_hub with a 21-character net name, which cannot be linked.

    An item's keepout is sized from every connected pin's net-name label,
    including the label of the pin about to be wired (which is suppressed
    precisely because it is wired). A 21-character name therefore needs
    36.83 mm of escape to clear its own item against a MAX_ESCAPE of
    10.16 mm, so the link must fall back to labels. This fixture pins that
    measured boundary so it stays a visible limitation rather than a silent
    cliff; the spec's future-work section records the fix.
    """
    _two_regulators("lan9645_vdd_ah_3v3_sw")


FIXTURES: Dict[str, Callable[[], object]] = {
    n: f
    for n, f in {
        "ldo_decoupling": ldo_decoupling,
        "transistor_switch": transistor_switch,
        "divider_feedback": divider_feedback,
        "adjacent_pins": adjacent_pins,
        "bridge_across_hub": bridge_across_hub,
        "two_sheet_shared": two_sheet_shared,
        "no_hub": no_hub,
        "no_hub_horizontal": no_hub_horizontal,
        "no_hub_reversed": no_hub_reversed,
        "wired_net_two_groups": wired_net_two_groups,
        "hub_to_hub": hub_to_hub,
        "link_past_power": link_past_power,
        "link_shared_with_sheet": link_shared_with_sheet,
        "link_long_net_name": link_long_net_name,
    }.items()
}
