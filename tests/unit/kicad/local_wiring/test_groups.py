"""Tests for hub-and-passive group inference (synthetic data, no KiCad)."""

from circuit_synth.kicad.sch_gen.local_wiring.groups import (
    Group,
    NetInfo,
    PinRef,
    Satellite,
    infer_groups,
    pin_sort_key,
)


def P(ref, pin):
    return PinRef(ref, pin)


def N(name, *pins, power=False):
    return NetInfo(name, power, tuple(P(r, p) for r, p in pins))


def test_pin_sort_key_numeric_then_string():
    assert sorted(["10", "2", "B", "A", "1"], key=pin_sort_key) == [
        "1",
        "2",
        "10",
        "A",
        "B",
    ]


def divider_nets():
    return [
        N("ADJ", ("U1", "1"), ("R1", "2"), ("R2", "1")),
        N("VOUT", ("U1", "2"), ("R1", "1")),
        N("GND", ("U1", "3"), ("R2", "2"), power=True),
    ]


def test_divider_gives_each_hub_pin_one_stub():
    counts = {"U1": 3, "R1": 2, "R2": 2}
    groups, ungrouped = infer_groups(counts, divider_nets(), set())
    assert groups == [
        Group(
            "U1",
            [
                Satellite("R2", "stub", "1", P("U1", "1"), "ADJ"),
                Satellite("R1", "stub", "1", P("U1", "2"), "VOUT"),
            ],
        )
    ]
    assert ungrouped == set()


def test_decoupling_cap_is_power_kind():
    counts = {"U1": 3, "C1": 2}
    nets = [
        N("VIN", ("U1", "1"), ("C1", "1"), power=True),
        N("GND", ("U1", "2"), ("C1", "2"), power=True),
        N("OUT", ("U1", "3")),
    ]
    groups, ungrouped = infer_groups(counts, nets, set())
    assert groups == [Group("U1", [Satellite("C1", "power", "1", P("U1", "1"), "VIN")])]
    assert ungrouped == set()


def test_satellite_on_two_hub_pins():
    counts = {"U1": 3, "C1": 2}
    nets = [
        N("ADJ", ("U1", "1"), ("C1", "2")),
        N("VOUT", ("U1", "2"), ("C1", "1")),
    ]
    groups, _ = infer_groups(counts, nets, set())
    assert groups == [Group("U1", [Satellite("C1", "stub", "2", P("U1", "1"), "ADJ")])]


def test_satellite_without_free_hub_pin_is_ungrouped():
    counts = {"U1": 3, "R1": 2, "R2": 2}
    nets = [
        N("ADJ", ("U1", "1"), ("R1", "1"), ("R2", "1")),
        N("A", ("R1", "2")),
        N("B", ("R2", "2")),
    ]
    groups, ungrouped = infer_groups(counts, nets, set())
    assert groups == [Group("U1", [Satellite("R1", "stub", "1", P("U1", "1"), "ADJ")])]
    assert ungrouped == {"R2"}


def test_tie_breaks_on_lowest_hub_ref():
    counts = {"U1": 3, "U2": 4, "R1": 2}
    nets = [
        N("X", ("U2", "1"), ("R1", "1")),
        N("Y", ("U1", "2"), ("R1", "2")),
    ]
    groups, ungrouped = infer_groups(counts, nets, set())
    assert groups == [Group("U1", [Satellite("R1", "stub", "2", P("U1", "2"), "Y")])]
    assert ungrouped == {"U2"}


def test_chain_member_without_hub_contact():
    counts = {"U1": 3, "R1": 2, "R2": 2}
    nets = [
        N("A", ("U1", "2"), ("R1", "1")),
        N("X", ("R1", "2"), ("R2", "1")),
        N("Y", ("R2", "2")),
    ]
    groups, ungrouped = infer_groups(counts, nets, set())
    assert groups == [
        Group(
            "U1",
            [
                Satellite("R1", "stub", "1", P("U1", "2"), "A"),
                Satellite("R2", "chain", "1", P("R1", "2"), "X"),
            ],
        )
    ]
    assert ungrouped == set()


def test_no_hub_everything_ungrouped():
    counts = {"R1": 2, "R2": 2, "J1": 1}
    nets = [N("X", ("R1", "1"), ("R2", "1"), ("J1", "1"))]
    groups, ungrouped = infer_groups(counts, nets, set())
    assert groups == []
    assert ungrouped == {"R1", "R2", "J1"}


def test_excluded_refs_are_ungrouped():
    counts = {"U1": 3, "U2": 3, "R1": 2, "R2": 2}
    nets = [
        N("A", ("U1", "1"), ("R1", "1")),
        N("B", ("U2", "1"), ("R2", "1")),
    ]
    groups, ungrouped = infer_groups(counts, nets, {"U2", "R1"})
    assert groups == []
    assert ungrouped == {"U1", "U2", "R1", "R2"}


def test_excluded_ref_absent_from_pin_counts_is_ungrouped():
    groups, ungrouped = infer_groups({"U1": 3}, [], {"X9"})
    assert groups == []
    assert ungrouped == {"U1", "X9"}


def test_ungrouped_stub_candidate_is_not_chained():
    counts = {"U1": 3, "R1": 2, "R2": 2}
    nets = [
        N("ADJ", ("U1", "1"), ("R1", "1"), ("R2", "1")),
        N("A", ("R1", "2"), ("R2", "2")),
    ]
    groups, ungrouped = infer_groups(counts, nets, set())
    assert groups == [Group("U1", [Satellite("R1", "stub", "1", P("U1", "1"), "ADJ")])]
    assert ungrouped == {"R2"}


def test_unknown_refs_are_reported_ungrouped():
    nets = [N("X", ("U1", "1"), ("Z1", "1"), ("Z2", "1"))]
    groups, ungrouped = infer_groups({"U1": 1}, nets, {"Z2"})
    assert groups == []
    assert ungrouped == {"U1", "Z1", "Z2"}


def test_two_children_on_one_free_pin_only_first_chained():
    counts = {"U1": 3, "R1": 2, "R2": 2, "R3": 2}
    nets = [
        N("A", ("U1", "2"), ("R1", "1")),
        N("X", ("R1", "2"), ("R2", "1"), ("R3", "1")),
        N("Y2", ("R2", "2")),
        N("Y3", ("R3", "2")),
    ]
    groups, ungrouped = infer_groups(counts, nets, set())
    assert groups == [
        Group(
            "U1",
            [
                Satellite("R1", "stub", "1", P("U1", "2"), "A"),
                Satellite("R2", "chain", "1", P("R1", "2"), "X"),
            ],
        )
    ]
    assert ungrouped == {"R3"}


def test_chain_cycle_terminates():
    counts = {"U1": 3, "R1": 2, "R2": 2, "R3": 2}
    nets = [
        N("A", ("U1", "2"), ("R1", "1")),
        N("X", ("R1", "2"), ("R2", "1"), ("R3", "2")),
        N("Y", ("R2", "2"), ("R3", "1")),
    ]
    groups, ungrouped = infer_groups(counts, nets, set())
    assert groups == [
        Group(
            "U1",
            [
                Satellite("R1", "stub", "1", P("U1", "2"), "A"),
                Satellite("R2", "chain", "1", P("R1", "2"), "X"),
                Satellite("R3", "chain", "1", P("R2", "2"), "Y"),
            ],
        )
    ]
    assert ungrouped == set()


def test_hub_choice_counts_nets_not_pins():
    counts = {"U1": 3, "U2": 3, "R1": 2}
    nets = [
        N("N", ("U1", "1"), ("U1", "2"), ("U2", "1"), ("R1", "1")),
        N("M", ("U2", "2"), ("R1", "2")),
        N("K1", ("U1", "3")),
        N("K2", ("U2", "3")),
    ]
    groups, ungrouped = infer_groups(counts, nets, set())
    assert groups == [Group("U2", [Satellite("R1", "stub", "1", P("U2", "1"), "N")])]
    assert ungrouped == {"U1"}


def test_signal_hub_beats_power_hub():
    counts = {"U1": 3, "U2": 3, "R1": 2}
    nets = [
        N("VCC", ("U1", "1"), ("R1", "2"), power=True),
        N("S", ("U2", "1"), ("R1", "1")),
        N("K1", ("U1", "2")),
        N("K2", ("U2", "2")),
        N("K3", ("U1", "3")),
        N("K4", ("U2", "3")),
    ]
    groups, ungrouped = infer_groups(counts, nets, set())
    assert groups == [Group("U2", [Satellite("R1", "stub", "1", P("U2", "1"), "S")])]
    assert ungrouped == {"U1"}


def test_stub_pin_choice_is_numeric_not_lexicographic():
    counts = {"U1": 3, "R1": 2}
    nets = [
        N("B", ("U1", "10"), ("R1", "2")),
        N("A", ("U1", "2"), ("R1", "1")),
        N("K", ("U1", "3")),
    ]
    groups, _ = infer_groups(counts, nets, set())
    assert groups == [Group("U1", [Satellite("R1", "stub", "1", P("U1", "2"), "A")])]


def test_stub_order_counts_distinct_hub_pins():
    # R1 has two pairs on one hub pin (1 distinct candidate) and must go
    # before R0, which has two distinct candidates, despite R0 < R1 by ref.
    counts = {"U1": 3, "R0": 2, "R1": 2}
    nets = [
        N("A", ("U1", "1"), ("R0", "1"), ("R1", "1"), ("R1", "2")),
        N("B", ("U1", "2"), ("R0", "2")),
        N("K", ("U1", "3")),
    ]
    groups, _ = infer_groups(counts, nets, set())
    assert groups == [
        Group(
            "U1",
            [
                Satellite("R1", "stub", "1", P("U1", "1"), "A"),
                Satellite("R0", "stub", "2", P("U1", "2"), "B"),
            ],
        )
    ]


def test_excluded_satellite_is_never_chained():
    counts = {"U1": 3, "R1": 2, "R2": 2}
    nets = [
        N("A", ("U1", "2"), ("R1", "1")),
        N("X", ("R1", "2"), ("R2", "1")),
        N("Y", ("R2", "2")),
    ]
    groups, ungrouped = infer_groups(counts, nets, {"R2"})
    assert groups == [Group("U1", [Satellite("R1", "stub", "1", P("U1", "2"), "A")])]
    assert ungrouped == {"R2"}
