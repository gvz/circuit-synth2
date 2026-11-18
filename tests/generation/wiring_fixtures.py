"""Small circuits used to test schematic wiring against KiCad's netlist."""

from typing import Callable, Dict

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
        "wired_net_two_groups": wired_net_two_groups,
    }.items()
}
