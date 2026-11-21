"""Tests for the pure fan-out slot and lane allocation."""

import random
from typing import List, Optional, Sequence, Tuple

import pytest

from circuit_synth.kicad.sch_gen.local_wiring.fanout import (
    FAN_MAX_LENGTH,
    FAN_MAX_LENGTH_SOLE,
    FanSlot,
    _lane_depths,
    allocate_fan,
)
from circuit_synth.kicad.sch_gen.local_wiring.geometry import GRID, snap

Point = Tuple[float, float]
SIZE = 4.32
PITCH = 2.54
EDGE_GAP = 20.0


def _scenario(
    outward: Tuple[int, int],
    rows: List[float],
    max_lengths: Optional[Sequence[float]] = None,
) -> Tuple[List[Point], float, List[Optional[FanSlot]]]:
    """Build hub points for ``outward`` (rows along the cross axis) and allocate."""
    base = 101.6
    s = outward[0] + outward[1]
    pts: List[Point] = []
    for r in rows:
        r = snap(r)
        pts.append((base, r) if outward[0] else (r, base))
    edge = base + s * EDGE_GAP
    # 12 adjacent candidates displace the last by ~56 mm, so the default
    # 60 mm cap would legitimately reject it; lift the cap unless asked.
    kwargs = {"max_lengths": [500.0] * len(pts) if max_lengths is None else max_lengths}
    slots = allocate_fan(pts, [SIZE] * len(pts), outward, edge, **kwargs)
    return pts, edge, slots


def _cross(p: Point, outward: Tuple[int, int]) -> float:
    return p[1] if outward[0] else p[0]


def _out(p: Point, outward: Tuple[int, int]) -> float:
    return p[0] if outward[0] else p[1]


def _segments(path):
    return list(zip(path[:-1], path[1:]))


def _seg_touch(a, b) -> bool:
    (ax1, ay1), (ax2, ay2) = a
    (bx1, by1), (bx2, by2) = b
    return not (
        max(ax1, ax2) < min(bx1, bx2) - 1e-6
        or max(bx1, bx2) < min(ax1, ax2) - 1e-6
        or max(ay1, ay2) < min(by1, by2) - 1e-6
        or max(by1, by2) < min(ay1, ay2) - 1e-6
    )


def _paths_touch(a, b) -> bool:
    """True when any segment of ``a`` touches any segment of ``b``."""
    return any(_seg_touch(sa, sb) for sa in _segments(a) for sb in _segments(b))


def _on_grid(v: float) -> bool:
    return abs(v / GRID - round(v / GRID)) < 1e-3


ROWS_12 = [50.8 + 2.54 * i for i in range(12)]
OUTWARDS = [(-1, 0), (1, 0), (0, -1), (0, 1)]


def test_spaced_candidates_get_straight_paths():
    rows = [50.8 + 7.62 * i for i in range(4)]
    pts, _, slots = _scenario((1, 0), rows)
    for p, slot in zip(pts, slots):
        assert slot is not None
        assert len(slot.path) == 2
        assert slot.path[0] == p
        assert slot.pin_point[1] == p[1]


@pytest.mark.parametrize("outward", OUTWARDS)
def test_adjacent_candidates_fan_out_without_touching(outward):
    pts, _, slots = _scenario(outward, ROWS_12)
    assert all(isinstance(s, FanSlot) for s in slots)
    cross = [_cross(s.pin_point, outward) for s in slots]
    for a, b in zip(cross, cross[1:]):
        assert b - a >= 7.62 - 1e-6
    for i in range(len(slots)):
        for j in range(i + 1, len(slots)):
            assert not _paths_touch(slots[i].path, slots[j].path)
    for s in slots:
        for p in s.path:
            assert _on_grid(p[0]) and _on_grid(p[1])
        assert s.path[-1] == s.pin_point


@pytest.mark.parametrize("outward", OUTWARDS)
def test_later_candidates_get_inner_lanes(outward):
    _, _, slots = _scenario(outward, ROWS_12)
    sign = outward[0] + outward[1]
    lanes = [_out(s.path[1], outward) * sign for s in slots if len(s.path) == 4]
    assert len(lanes) >= 2
    for a, b in zip(lanes, lanes[1:]):
        assert b < a


def test_over_length_candidate_is_none():
    _, _, full = _scenario((1, 0), ROWS_12)
    _, _, cut = _scenario((1, 0), ROWS_12, max_lengths=[25.0] * len(ROWS_12))
    assert cut[-1] is None
    assert any(s is None for s in cut)
    kept = [s for s in cut if s is not None]
    assert kept
    n = len(kept)
    for a, b in zip(full[:n], cut[:n]):
        assert b is not None
        assert a.pin_point[1] == b.pin_point[1]


def _path_len(slot: FanSlot) -> float:
    return sum(
        abs(b[0] - a[0]) + abs(b[1] - a[1])
        for a, b in zip(slot.path[:-1], slot.path[1:])
    )


def _raw(outward, rows):
    """Hub points, sizes and edge for ``rows``, as ``_scenario`` builds them."""
    base = 101.6
    pts = [(base, snap(r)) if outward[0] else (snap(r), base) for r in rows]
    return pts, [SIZE] * len(pts), base + (outward[0] + outward[1]) * EDGE_GAP


def test_sole_cap_constant():
    assert FAN_MAX_LENGTH_SOLE == 90.0


@pytest.mark.parametrize("outward", OUTWARDS)
def test_default_caps_equal_explicit_sixty(outward):
    pts, sizes, edge = _raw(outward, ROWS_12)
    default = allocate_fan(pts, sizes, outward, edge)
    explicit = allocate_fan(
        pts, sizes, outward, edge, max_lengths=[FAN_MAX_LENGTH] * len(pts)
    )
    assert default == explicit


def test_own_cap_keeps_a_longer_candidate():
    # Dropping other over-cap candidates shortens the last one's path, so the
    # shared cap is 60 mm and the last candidate must still exceed 40 mm.
    n = len(ROWS_12)
    k = n - 1
    _, _, base = _scenario((1, 0), ROWS_12, max_lengths=[60.0] * n)
    assert base[k] is None
    caps = [60.0] * n
    caps[k] = 500.0
    _, _, slots = _scenario((1, 0), ROWS_12, max_lengths=caps)
    assert slots[k] is not None
    assert _path_len(slots[k]) > 40.0
    for i, s in enumerate(slots):
        if i != k and s is not None:
            assert _path_len(s) <= 60.0 + 1e-6


def test_drop_loop_uses_own_cap():
    rows = [50.8, 50.8 + 2.54]
    pts, sizes, edge = _raw((1, 0), rows)
    full = allocate_fan(pts, sizes, (1, 0), edge, max_lengths=[1e9, 1e9])
    assert full[0] is not None and full[1] is not None
    lengths = [_path_len(s) for s in full]
    long_i = lengths.index(max(lengths))
    short_i = 1 - long_i
    assert lengths[long_i] > lengths[short_i]
    caps = [0.0, 0.0]
    caps[long_i] = lengths[long_i] + 1
    caps[short_i] = lengths[short_i] - 1
    slots = allocate_fan(pts, sizes, (1, 0), edge, max_lengths=caps)
    assert slots[long_i] is not None
    assert slots[short_i] is None


def test_wrong_cap_count_raises():
    pts, sizes, edge = _raw((1, 0), [50.8, 53.34])
    with pytest.raises(ValueError, match="1.*2"):
        allocate_fan(pts, sizes, (1, 0), edge, max_lengths=[60.0])


@pytest.mark.parametrize("outward", OUTWARDS)
def test_every_outward_direction(outward):
    pts, edge, slots = _scenario(outward, ROWS_12)
    sign = outward[0] + outward[1]
    for s in slots:
        assert (_out(s.pin_point, outward) - edge) * sign > 0


def test_lane_depths_disjoint_spans_share_depth_zero() -> None:
    """Spans that do not overlap all sit on the innermost lane."""
    assert _lane_depths([(0, 7.62), (20.32, 27.94)]) == [0, 0]


def test_lane_depths_overlapping_spans_nest() -> None:
    """Mutually overlapping spans nest, later candidates innermost."""
    spans = [(0, 7.62), (2.54, 15.24), (5.08, 22.86)]
    assert _lane_depths(spans) == [2, 1, 0]


def test_lane_depths_mixed() -> None:
    """Only overlapping later spans raise the depth."""
    spans = [(0, 7.62), (2.54, 10.16), (30.48, 38.1)]
    assert _lane_depths(spans) == [1, 0, 0]


def test_lane_depths_touching_endpoints_overlap() -> None:
    """Spans that touch at an endpoint count as overlapping."""
    assert _lane_depths([(0, 7.62), (7.62, 15.24)]) == [1, 0]


def _jog_lanes(slots: Sequence[Optional[FanSlot]], outward: Tuple[int, int]):
    """Return the outward coordinates of the lanes used by jogged paths."""
    return {round(_out(s.path[1], outward), 4) for s in slots if s and len(s.path) == 4}


def test_disjoint_clusters_use_fewer_lanes_than_jogs() -> None:
    """Two far-apart adjacent runs share lanes and pull the column inward."""
    outward = (1, 0)
    cluster = [2.54 * i for i in range(3)]
    split = [101.6 + r for r in cluster] + [101.6 + 100.0 + r for r in cluster]
    _, _, shared = _scenario(outward, split)
    _, _, single = _scenario(outward, [101.6 + 2.54 * i for i in range(6)])
    jogged = [s for s in shared if s and len(s.path) == 4]
    assert len(jogged) == 4
    assert len(_jog_lanes(shared, outward)) == 2
    assert len(_jog_lanes(single, outward)) == 5
    col_shared = max(s.pin_point[0] for s in jogged)
    col_single = max(s.pin_point[0] for s in single if s and len(s.path) == 4)
    assert col_shared < col_single


def test_shared_lanes_never_touch() -> None:
    """Random scenarios: no two paths touch, all points on grid, lanes shared."""
    rng = random.Random(20261120)
    shared_scenarios = 0
    for _ in range(200):
        outward = rng.choice(OUTWARDS)
        n = rng.randint(2, 6)
        units = set()
        pos = rng.randint(0, 40)
        while len(units) < n:
            pos += rng.choice([2, 2, 2, 3, 4, 8, 20, 40])
            units.add(pos)
        rows = [50.8 + 1.27 * u for u in sorted(units)]
        caps = [rng.choice([60.0, 90.0, 500.0]) for _ in rows]
        _, _, slots = _scenario(outward, rows, max_lengths=caps)
        for slot, cap in zip(slots, caps):
            if slot is not None:
                assert _path_len(slot) <= cap + 1e-6
        kept = [s for s in slots if s is not None]
        for i in range(len(kept)):
            for j in range(i + 1, len(kept)):
                assert not _paths_touch(kept[i].path, kept[j].path)
        for s in kept:
            for p in s.path:
                assert _on_grid(p[0]) and _on_grid(p[1])
        jogged = [s for s in kept if len(s.path) == 4]
        if len(_jog_lanes(kept, outward)) < len(jogged):
            shared_scenarios += 1
    assert shared_scenarios > 0
