"""Unit tests for DifferentialPair, DifferentialBus, and strict _P/_N validation."""

import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

import circuit_synth as cs
from circuit_synth import (
    Bus,
    BusRef,
    Component,
    DifferentialBus,
    DifferentialPair,
    Net,
    circuit,
    is_differential_pair_net_name,
    validate_differential_pair_name,
    validate_differential_pair_nets,
    validate_differential_pairs,
    validate_naming,
)
from circuit_synth.kicad.sch_gen.bus_labels import (
    buses_shared_with_parent,
    collapse_bus_pins,
)
from circuit_synth.kicad.sch_gen.circuit_loader import load_circuit_hierarchy


# ---------------------------------------------------------------------------
# Strict naming helper tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["USB_P", "USB_N", "ETH0_MDI0_P", "ETH0_MDI0_N", "SGMII_TX_P", "A_N"],
)
def test_is_differential_pair_net_name_accepts_strict_upper(name):
    assert is_differential_pair_net_name(name) is True


@pytest.mark.parametrize(
    "name",
    [
        "",
        "_P",
        "_N",
        "USB_p",
        "USB_n",
        "USB_DP",
        "USB_DN",
        "USB_DM",
        "USB+",
        "USB-",
        "ETH0_MDI0",
        "USB__P",
        "USB_P_P",
        "USB_DP_P",
        "1USB_P",
    ],
)
def test_is_differential_pair_net_name_rejects_non_canonical(name):
    assert is_differential_pair_net_name(name) is False


@pytest.mark.parametrize(
    "bad_base",
    [
        "",
        "1USB",
        "USB DATA",
        "USB+",
        "USB-",
        "USB_",
        "USB_P",
        "USB_N",
        "USB_p",
        "USB_n",
        "USB_DP",
        "USB_DN",
        "USB_DM",
        "USB_dp",
        "USB_dn",
        "USB_dm",
        "USB_POS",
        "USB_NEG",
        "USB_pos",
        "USB_neg",
        "USB_PLUS",
        "USB_MINUS",
    ],
)
def test_validate_differential_pair_name_rejects_invalid(bad_base):
    with pytest.raises(ValueError):
        validate_differential_pair_name(bad_base)


def test_validate_differential_pair_nets_strict():
    assert validate_differential_pair_nets("USB_P", "USB_N") == ("USB_P", "USB_N")
    assert validate_differential_pair_nets("ETH0_MDI0_P", "ETH0_MDI0_N") == (
        "ETH0_MDI0_P",
        "ETH0_MDI0_N",
    )

    for bad_p, bad_n in [
        ("USB_p", "USB_n"),
        ("USB_P", "USB_n"),
        ("USB_p", "USB_N"),
        ("USB_DP", "USB_DN"),
        ("USB_DP", "USB_DM"),
        ("USB+", "USB-"),
        ("USB_P", "ETH_N"),
        ("USB_N", "USB_P"),
    ]:
        with pytest.raises(ValueError):
            validate_differential_pair_nets(bad_p, bad_n)


# ---------------------------------------------------------------------------
# DifferentialPair tests
# ---------------------------------------------------------------------------


def test_differential_pair_creates_strict_upper_p_and_n_nets():
    usb = DifferentialPair("USB", impedance=90, trace_current=100, skew_ps=5)

    assert usb.name == "USB"
    assert isinstance(usb.p, Net)
    assert isinstance(usb.n, Net)
    assert usb.p.name == "USB_P"
    assert usb.n.name == "USB_N"
    assert usb.p.differential_pair == "USB"
    assert usb.n.differential_pair == "USB"
    assert usb.p.impedance == 90
    assert usb.n.impedance == 90
    assert usb.p.trace_current == 100
    assert usb.n.trace_current == 100
    assert usb.p.properties == {"skew_ps": 5}
    assert usb.n.properties == {"skew_ps": 5}
    assert usb.p.properties is not usb.n.properties
    assert usb.p.is_power is False
    assert usb.n.is_power is False
    assert usb.p.bus is None
    assert usb.n.bus is None
    assert usb.label is None
    assert usb.nets == (usb.p, usb.n)
    assert len(usb) == 2

    p, n = usb
    assert p is usb.p
    assert n is usb.n
    assert usb[0] is usb.p
    assert usb[1] is usb.n
    assert usb["P"] is usb.p
    assert usb["N"] is usb.n


def test_differential_pair_allows_trailing_digit_in_base_name():
    lane = DifferentialPair("ETH0_MDI0", impedance=100)
    assert lane.p.name == "ETH0_MDI0_P"
    assert lane.n.name == "ETH0_MDI0_N"


def test_differential_pair_never_auto_detected_as_power():
    sense = DifferentialPair("VCC_SENSE")
    assert sense.p.is_power is False
    assert sense.n.is_power is False


def test_differential_pair_rejects_lowercase_and_invalid_keys():
    usb = DifferentialPair("USB")
    for bad_key in ("p", "n", "+", "-", "DP", "DN", True, False):
        with pytest.raises(KeyError):
            _ = usb[bad_key]
    with pytest.raises(IndexError):
        _ = usb[2]
    with pytest.raises(IndexError):
        _ = usb[-1]


def test_differential_pair_grouped_mode_attaches_group_bus_ref():
    usb = DifferentialPair("USB", impedance=90, grouped=True)
    expected_members = ("USB_P", "USB_N")
    assert usb.p.bus == BusRef("USB", 2, 0, members=expected_members)
    assert usb.n.bus == BusRef("USB", 2, 1, members=expected_members)
    assert usb.label == "{USB_P USB_N}"


def test_differential_pair_rejects_collisions():
    DifferentialPair("USB")
    with pytest.raises(ValueError, match="USB_P"):
        DifferentialPair("USB")

    Net("CAN_N")
    with pytest.raises(ValueError, match="CAN_N"):
        DifferentialPair("CAN")


def test_differential_pair_collision_check_is_per_circuit():
    @circuit(name="inner")
    def inner():
        DifferentialPair("USB")

    @circuit(name="outer")
    def outer():
        DifferentialPair("USB")
        inner()

    outer()


# ---------------------------------------------------------------------------
# DifferentialBus & Bus.differential tests
# ---------------------------------------------------------------------------


def test_differential_bus_indexed_lanes():
    mdi = DifferentialBus("ETH0_MDI", 4, impedance=100)

    assert mdi.name == "ETH0_MDI"
    assert len(mdi) == 4
    assert mdi.lanes is None
    assert [p.name for p in mdi] == [f"ETH0_MDI{i}" for i in range(4)]
    assert [n.name for n in mdi.nets] == [
        "ETH0_MDI0_P",
        "ETH0_MDI0_N",
        "ETH0_MDI1_P",
        "ETH0_MDI1_N",
        "ETH0_MDI2_P",
        "ETH0_MDI2_N",
        "ETH0_MDI3_P",
        "ETH0_MDI3_N",
    ]
    assert all(is_differential_pair_net_name(n.name) for n in mdi.nets)
    assert (
        mdi.label
        == "{ETH0_MDI0_P ETH0_MDI0_N ETH0_MDI1_P ETH0_MDI1_N ETH0_MDI2_P ETH0_MDI2_N ETH0_MDI3_P ETH0_MDI3_N}"
    )

    pair2 = mdi[2]
    assert isinstance(pair2, DifferentialPair)
    assert pair2.p.name == "ETH0_MDI2_P"
    assert pair2.n.name == "ETH0_MDI2_N"
    assert pair2.p.impedance == 100
    assert pair2.n.impedance == 100
    assert pair2.p.differential_pair == "ETH0_MDI2"
    assert pair2.p.bus == BusRef(
        "ETH0_MDI", 8, 4, members=tuple(n.name for n in mdi.nets)
    )
    assert pair2.n.bus == BusRef(
        "ETH0_MDI", 8, 5, members=tuple(n.name for n in mdi.nets)
    )


def test_differential_bus_named_lanes_and_factory():
    sgmii = Bus.differential("SGMII0", lanes=("TX", "RX"), impedance=100)

    assert isinstance(sgmii, DifferentialBus)
    assert len(sgmii) == 2
    assert sgmii.lanes == ("TX", "RX")
    assert sgmii["TX"].p.name == "SGMII0_TX_P"
    assert sgmii["TX"].n.name == "SGMII0_TX_N"
    assert sgmii["RX"].p.name == "SGMII0_RX_P"
    assert sgmii["RX"].n.name == "SGMII0_RX_N"
    assert sgmii[0] is sgmii["TX"]
    assert sgmii[1] is sgmii["RX"]
    assert sgmii.label == "{SGMII0_TX_P SGMII0_TX_N SGMII0_RX_P SGMII0_RX_N}"


def test_differential_bus_validation_errors():
    with pytest.raises(ValueError):
        DifferentialBus("ETH")  # neither width nor lanes
    with pytest.raises(ValueError):
        DifferentialBus("ETH", 2, lanes=("TX", "RX"))  # both width and lanes
    with pytest.raises(ValueError):
        DifferentialBus("ETH0", 2)  # indexed name ends in digit
    for bad_width in (0, -1, True, 2.5):
        with pytest.raises(ValueError):
            DifferentialBus("ETH", bad_width)
    for bad_lanes in (
        (),
        "TX",
        ("TX", "TX"),
        ("P", "N"),
        ("DP", "DN"),
        ("TX_P", "RX_P"),
        ("TX_",),
        ("TX+",),
    ):
        with pytest.raises(ValueError):
            DifferentialBus("SGMII", lanes=bad_lanes)


def test_differential_bus_indexing_errors():
    mdi = DifferentialBus("MDI", 2)
    with pytest.raises(IndexError):
        _ = mdi[2]
    with pytest.raises(IndexError):
        _ = mdi[True]
    with pytest.raises(KeyError):
        _ = mdi["TX"]

    sgmii = DifferentialBus("SGMII", lanes=("TX", "RX"))
    with pytest.raises(KeyError):
        _ = sgmii["CLK"]


def test_differential_bus_collision_rejected():
    DifferentialBus("MDI", 2)
    with pytest.raises(ValueError, match="MDI0_P"):
        DifferentialBus("MDI", 4)


# ---------------------------------------------------------------------------
# Serialization, loader, and bus_labels integration
# ---------------------------------------------------------------------------


def test_group_busref_and_net_roundtrip():
    vec = BusRef("DATA", 4, 1)
    assert "members" not in vec.to_dict()
    assert BusRef.from_dict(vec.to_dict()) == vec

    sgmii = DifferentialBus("SGMII", lanes=("TX", "RX"), impedance=100)
    d = sgmii["RX"].n.to_dict()
    assert d["differential_pair"] == "SGMII_RX"
    assert d["bus"] == {
        "name": "SGMII",
        "width": 4,
        "index": 3,
        "members": ["SGMII_TX_P", "SGMII_TX_N", "SGMII_RX_P", "SGMII_RX_N"],
    }
    restored = Net.from_dict(d)
    assert restored.differential_pair == "SGMII_RX"
    assert restored.bus == sgmii["RX"].n.bus
    assert restored.bus.label == "{SGMII_TX_P SGMII_TX_N SGMII_RX_P SGMII_RX_N}"


def test_exporter_and_loader_preserve_differential_pair_and_group_bus(tmp_path: Path):
    @circuit(name="phy")
    def phy(usb: DifferentialPair, sgmii: DifferentialBus):
        r1 = Component(symbol="Device:R", ref="R", value="100")
        r2 = Component(symbol="Device:R", ref="R", value="100")
        r1[1] += usb.p
        r1[2] += usb.n
        r2[1] += sgmii["TX"].p
        r2[2] += sgmii["TX"].n

    @circuit(name="top")
    def top():
        usb = DifferentialPair("USB", impedance=90)
        sgmii = DifferentialBus("SGMII", lanes=("TX", "RX"), impedance=100)
        r = Component(symbol="Device:R", ref="R", value="90")
        r[1] += usb.p
        r[2] += usb.n
        phy(usb, sgmii)

    json_path = tmp_path / "top.json"
    top().generate_json_netlist(str(json_path))
    data = json.loads(json_path.read_text())

    assert data["nets"]["USB_P"]["differential_pair"] == "USB"
    assert data["nets"]["USB_N"]["differential_pair"] == "USB"
    sub = data["subcircuits"][0]
    assert sub["nets"]["USB_P"]["differential_pair"] == "USB"
    assert sub["nets"]["USB_P"]["impedance"] == 90
    assert sub["nets"]["SGMII_TX_P"]["differential_pair"] == "SGMII_TX"
    assert sub["nets"]["SGMII_TX_P"]["bus"]["members"] == [
        "SGMII_TX_P",
        "SGMII_TX_N",
        "SGMII_RX_P",
        "SGMII_RX_N",
    ]

    root, subs = load_circuit_hierarchy(str(json_path))
    root_nets = {n.name: n for n in root.nets}
    phy_nets = {n.name: n for n in subs["phy"].nets}
    assert root_nets["USB_P"].differential_pair == "USB"
    assert phy_nets["SGMII_TX_P"].differential_pair == "SGMII_TX"
    assert (
        phy_nets["SGMII_TX_P"].bus.label
        == "{SGMII_TX_P SGMII_TX_N SGMII_RX_P SGMII_RX_N}"
    )


def test_bus_labels_preserves_group_bus_members():
    members = ("SGMII_TX_P", "SGMII_TX_N", "SGMII_RX_P", "SGMII_RX_N")
    child_nets = [
        NS(name=m, bus=BusRef("SGMII", 4, idx, members=members))
        for idx, m in enumerate(members)
    ]
    assert collapse_bus_pins(["SGMII_TX_P", "SGMII_TX_N", "GND"], child_nets) == [
        "GND",
        "{SGMII_TX_P SGMII_TX_N SGMII_RX_P SGMII_RX_N}",
    ]

    child = NS(name="child", nets=child_nets, components=["R1"], child_instances=[])
    parent = NS(
        name="root",
        nets=[NS(name="SGMII_TX_P", bus=None)],
        components=["R2"],
        child_instances=[{"sub_name": "child"}],
    )
    shared = buses_shared_with_parent(child, {"root": parent, "child": child})
    assert shared == [BusRef("SGMII", 4, 0, members=members)]
    assert shared[0].label == "{SGMII_TX_P SGMII_TX_N SGMII_RX_P SGMII_RX_N}"


# ---------------------------------------------------------------------------
# QA validation tests (validate_differential_pairs / validate_naming)
# ---------------------------------------------------------------------------


def test_validate_differential_pairs_accepts_strict_upper_and_non_diff_nets():
    @circuit(name="good")
    def good():
        usb = DifferentialPair("USB", impedance=90)
        mdi = DifferentialBus("ETH0_MDI", 2, impedance=100)
        Net("RESET_N")  # single-ended active-low signal
        Net("+3V3")
        Net("-5V")
        r = Component(symbol="Device:R", ref="R", value="100")
        r[1] += usb.p
        r[2] += usb.n
        _ = mdi

    c = good()
    assert validate_differential_pairs(c) == []
    assert [i for i in validate_naming(c) if i.severity == "error"] == []


@pytest.mark.parametrize(
    "pos,neg",
    [
        ("USB_p", "USB_n"),
        ("USB_P", "USB_n"),
        ("USB_p", "USB_N"),
        ("USB_DP", "USB_DN"),
        ("USB_DP", "USB_DM"),
        ("usb_dp", "usb_dm"),
        ("ETH_TX+", "ETH_TX-"),
        ("D+", "D-"),
        ("ADC_POS", "ADC_NEG"),
        ("VIN_PLUS", "VIN_MINUS"),
    ],
)
def test_validate_differential_pairs_flags_non_canonical_pairs(pos, neg):
    @circuit(name="bad")
    def bad():
        Net(pos)
        Net(neg)

    c = bad()
    issues = validate_differential_pairs(c)
    assert len(issues) == 1
    assert issues[0].severity == "error"
    assert issues[0].check_type == "naming"
    assert "_P" in issues[0].message and "_N" in issues[0].message

    # Also surfaced through validate_naming()
    naming_errors = [i for i in validate_naming(c) if i.severity == "error"]
    assert len(naming_errors) == 1


def test_validate_differential_pairs_checks_subcircuits_and_incomplete_tagged_pairs():
    @circuit(name="sub")
    def sub():
        Net("SGMII_TX+")
        Net("SGMII_TX-")

    @circuit(name="top")
    def top():
        sub()

    c = top()
    issues = validate_differential_pairs(c)
    assert len(issues) == 1
    assert "SGMII_TX+" in issues[0].message

    # Incomplete tagged differential pair
    c2 = cs.Circuit("incomplete")
    p = Net.from_dict({"name": "CLK_P", "differential_pair": "CLK"})
    c2._nets["CLK_P"] = p
    issues2 = validate_differential_pairs(c2)
    assert any("CLK_N" in i.message for i in issues2)
