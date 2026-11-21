"""Unit tests for Bus and BusRef."""

import pytest

from circuit_synth import Component, Net, circuit
from circuit_synth.core.bus import Bus, BusRef


def test_bus_members_are_named_nets():
    data = Bus("DATA", 8)
    assert len(data) == 8
    assert [n.name for n in data] == [f"DATA{i}" for i in range(8)]
    assert isinstance(data[3], Net)
    assert data[3].bus == BusRef("DATA", 8, 3)
    assert data.label == "DATA[0..7]"


def test_bus_index_out_of_range():
    with pytest.raises(IndexError):
        Bus("A", 2)[2]


@pytest.mark.parametrize("name", ["", "1A", "D1", "DA TA", "A-B"])
def test_bus_rejects_bad_names(name):
    with pytest.raises(ValueError):
        Bus(name, 4)


@pytest.mark.parametrize("width", [0, -1, 2.5, True])
def test_bus_rejects_bad_width(width):
    with pytest.raises(ValueError):
        Bus("DATA", width)


def test_net_bus_roundtrip():
    net = Bus("ADDR", 4)[1]
    d = net.to_dict()
    assert d["bus"] == {"name": "ADDR", "width": 4, "index": 1}
    assert Net.from_dict(d).bus == BusRef("ADDR", 4, 1)


def test_plain_net_has_no_bus_key():
    assert "bus" not in Net("X").to_dict()
    assert Net.from_dict({"name": "X"}).bus is None
    assert Net("X").bus is None


def test_busref_label_and_dict():
    ref = BusRef("D", 4, 2)
    assert ref.label == "D[0..3]"
    assert BusRef.from_dict(ref.to_dict()) == ref


def test_exporter_writes_bus_for_members_only():
    @circuit(name="t")
    def t():
        r = Component(symbol="Device:R", ref="R", value="1k")
        data = Bus("D", 2)
        other = Net("X")
        r[1] += data[0]
        r[2] += other

    nets = t().to_dict()["nets"]
    assert nets["D0"]["bus"] == {"name": "D", "width": 2, "index": 0}
    assert "bus" not in nets["X"]


def test_exporter_keeps_bus_for_member_net_owned_by_parent():
    @circuit(name="kid")
    def kid(data):
        r = Component(symbol="Device:R", ref="R", value="1k")
        r[1] += data[0]
        r[2] += Net("G")

    @circuit(name="par")
    def par():
        kid(Bus("D", 2))

    sub = par().to_dict()["subcircuits"][0]
    assert sub["nets"]["D0"]["bus"] == {"name": "D", "width": 2, "index": 0}
    assert len(sub["nets"]["D0"]["nodes"]) == 1


def test_bus_rejects_overlapping_bus_with_same_name():
    Bus("COL", 2)
    with pytest.raises(ValueError, match="COL0"):
        Bus("COL", 4)


def test_bus_rejects_same_bus_created_twice():
    Bus("TWICE", 2)
    with pytest.raises(ValueError, match="TWICE0"):
        Bus("TWICE", 2)


def test_bus_rejects_existing_plain_net_member_name():
    Net("PLN1")
    with pytest.raises(ValueError, match=r"PLN1.*PLN\[1\]|PLN\[1\].*PLN1"):
        Bus("PLN", 2)


def test_bus_collision_check_is_per_circuit():
    @circuit(name="inner")
    def inner():
        Bus("SCOPE", 2)

    @circuit(name="outer")
    def outer():
        Bus("SCOPE", 2)
        inner()

    outer()
