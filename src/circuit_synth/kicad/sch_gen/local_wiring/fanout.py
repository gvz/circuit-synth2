"""Pure fan-out geometry: slot rows and lane columns for crowded hub pins.

When satellite rectangles are wider than the pin pitch of a hub side, the
satellites cannot sit on their own pin rows. This module assigns each
candidate a slot row (pushed forward along the cross axis so rectangles do
not overlap) and, for displaced candidates, a lane in a free band beyond the
hub edge. It has no dependency on KiCad symbols.
"""

import logging
import math
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .geometry import snap
from .layout import CLEARANCE
from .router import Point

logger = logging.getLogger(__name__)

LANE_PITCH: float = 2.54
FAN_MAX_LENGTH: float = 60.0
FAN_MAX_LENGTH_SOLE: float = 90.0


@dataclass(frozen=True)
class FanSlot:
    """A satellite slot and the wire path reaching it.

    Attributes:
        pin_point: Where the satellite's own pin lands.
        path: Points from the hub pin point to ``pin_point``; 2 points if
            straight, 4 if jogged.
    """

    pin_point: Point
    path: Tuple[Point, ...]


def _slot_rows(rows: Sequence[float], sizes: Sequence[float]) -> List[float]:
    """Push slot rows forward so neighbouring rectangles keep clearance."""
    slots: List[float] = []
    for i, row in enumerate(rows):
        if i == 0:
            slots.append(row)
            continue
        gap = sizes[i - 1] / 2 + sizes[i] / 2 + CLEARANCE
        pitch = math.ceil(gap / LANE_PITCH - 1e-9) * LANE_PITCH
        slots.append(max(row, slots[-1] + pitch))
    return slots


def _lane_depths(spans: Sequence[Tuple[float, float]]) -> List[int]:
    """Assign each jogged candidate a lane depth (0 is nearest the hub).

    ``spans[n]`` is the closed ``(row, slot)`` interval of the n-th jogged
    candidate in sorted order. Candidates are processed from the last one
    backwards; a candidate sits one lane outside every later candidate whose
    span intersects its own (touching endpoints intersect), and on depth 0
    when none does.
    """
    depths = [0] * len(spans)
    for j in range(len(spans) - 1, -1, -1):
        lo, hi = spans[j]
        overlapping = [
            depths[k]
            for k in range(j + 1, len(spans))
            if spans[k][0] <= hi + 1e-6 and lo <= spans[k][1] + 1e-6
        ]
        depths[j] = 1 + max(overlapping) if overlapping else 0
    return depths


def _build(
    order: Sequence[int],
    hub_points: Sequence[Point],
    sizes: Sequence[float],
    outward: Tuple[int, int],
    edge: float,
    max_lengths: Sequence[float],
) -> Tuple[dict, Optional[int]]:
    """Allocate for the candidates in ``order``.

    ``max_lengths[i]`` caps the path of ``hub_points[i]``. Returns the slots and
    the index of the longest path among candidates over their own cap, if any.
    """
    on_x = outward[0] != 0
    sign = outward[0] if on_x else outward[1]

    def out(p: Point) -> float:
        return p[0] if on_x else p[1]

    def cross(p: Point) -> float:
        return p[1] if on_x else p[0]

    def pt(o: float, c: float) -> Point:
        return (snap(o), snap(c)) if on_x else (snap(c), snap(o))

    rows = [cross(hub_points[i]) for i in order]
    slots = _slot_rows(rows, [sizes[i] for i in order])
    jogged = [n for n, (r, s) in enumerate(zip(rows, slots)) if abs(s - r) > 1e-6]
    depths = _lane_depths([(rows[n], slots[n]) for n in jogged])
    lanes = max(depths) + 1 if depths else 0
    base = edge + sign * CLEARANCE
    column = base + sign * lanes * LANE_PITCH
    lane_of = {n: base + sign * d * LANE_PITCH for n, d in zip(jogged, depths)}

    result: dict = {}
    worst: Optional[Tuple[float, int]] = None
    for n, i in enumerate(order):
        hub = hub_points[i]
        start = pt(out(hub), cross(hub))
        if n in lane_of:
            lane = lane_of[n]
            path = (
                start,
                pt(lane, rows[n]),
                pt(lane, slots[n]),
                pt(column, slots[n]),
            )
        else:
            path = (start, pt(column, rows[n]))
        length = sum(
            abs(b[0] - a[0]) + abs(b[1] - a[1]) for a, b in zip(path[:-1], path[1:])
        )
        if length > max_lengths[i] + 1e-6 and (worst is None or length >= worst[0]):
            worst = (length, i)
        result[i] = FanSlot(pin_point=path[-1], path=path)
    return result, (worst[1] if worst else None)


def allocate_fan(
    hub_points: Sequence[Point],
    sizes: Sequence[float],
    outward: Tuple[int, int],
    edge: float,
    max_lengths: Optional[Sequence[float]] = None,
) -> List[Optional[FanSlot]]:
    """Assign slots and lanes to candidates on one hub side.

    Args:
        hub_points: Hub pin points of the candidates on the side.
        sizes: Per-candidate satellite rectangle extent along the cross axis.
        outward: Unit direction pointing away from the hub (one axis nonzero).
        edge: Coordinate, on the outward axis, of the side's free edge.
        max_lengths: Per-candidate longest permitted path, parallel to
            ``hub_points``; a longer candidate gets no slot. ``None`` applies
            ``FAN_MAX_LENGTH`` to every candidate.

    Returns:
        One entry per ``hub_points`` item, in the same order; ``None`` means
        the candidate has no slot.

    Raises:
        ValueError: ``max_lengths`` length differs from ``hub_points``.
    """
    if max_lengths is None:
        max_lengths = [FAN_MAX_LENGTH] * len(hub_points)
    elif len(max_lengths) != len(hub_points):
        raise ValueError(
            f"max_lengths has {len(max_lengths)} entries "
            f"for {len(hub_points)} hub points"
        )
    on_x = outward[0] != 0
    order = sorted(
        range(len(hub_points)), key=lambda i: hub_points[i][1 if on_x else 0]
    )
    out: List[Optional[FanSlot]] = [None] * len(hub_points)
    while order:
        slots, longest = _build(order, hub_points, sizes, outward, edge, max_lengths)
        if longest is None:
            for i, slot in slots.items():
                out[i] = slot
            break
        logger.debug("Fan-out dropped over-length candidate %d", longest)
        order = [i for i in order if i != longest]
    return out


def _slot_rows_centered(rows: Sequence[float], sizes: Sequence[float]) -> List[float]:
    """Spread slot rows symmetrically (up and down) around crowded pin clusters.

    Uses Pool-Adjacent-Violators merging so every consecutive pair keeps at
    least ``pitch`` clearance on the ``LANE_PITCH`` grid while minimizing
    maximum displacement from each pin's true row.
    """
    n = len(rows)
    if n == 0:
        return []
    cum: List[float] = [0.0]
    for i in range(1, n):
        gap = sizes[i - 1] / 2 + sizes[i] / 2 + CLEARANCE
        pitch = math.ceil(gap / LANE_PITCH - 1e-9) * LANE_PITCH
        cum.append(cum[-1] + pitch)

    # Stack of clusters: [start_idx, end_idx, base_pos]
    clusters: List[List[float]] = []

    def _cluster_base(lo: int, hi: int) -> float:
        mid_k = (lo + hi) // 2
        return snap(rows[mid_k] - (cum[mid_k] - cum[lo]))

    for i in range(n):
        lo, hi = i, i
        base = _cluster_base(lo, hi)
        while clusters:
            p_lo, p_hi, p_base = int(clusters[-1][0]), int(clusters[-1][1]), clusters[-1][2]
            prev_last = p_base + (cum[p_hi] - cum[p_lo])
            req_gap = cum[lo] - cum[p_hi]
            if base < prev_last + req_gap - 1e-6:
                clusters.pop()
                lo = p_lo
                base = _cluster_base(lo, hi)
            else:
                break
        clusters.append([float(lo), float(hi), base])

    slots: List[float] = [0.0] * n
    for c_lo, c_hi, base in clusters:
        lo_i, hi_i = int(c_lo), int(c_hi)
        for k in range(lo_i, hi_i + 1):
            slots[k] = snap(base + (cum[k] - cum[lo_i]))
    return slots


def _build_bidirectional(
    order: Sequence[int],
    hub_points: Sequence[Point],
    sizes: Sequence[float],
    outward: Tuple[int, int],
    edge: float,
    max_lengths: Sequence[float],
) -> Tuple[dict, Optional[int]]:
    """Allocate symmetrically centered fan-out slots and non-crossing lanes."""
    on_x = outward[0] != 0
    sign = outward[0] if on_x else outward[1]

    def out(p: Point) -> float:
        return p[0] if on_x else p[1]

    def cross(p: Point) -> float:
        return p[1] if on_x else p[0]

    def pt(o: float, c: float) -> Point:
        return (snap(o), snap(c)) if on_x else (snap(c), snap(o))

    rows = [cross(hub_points[i]) for i in order]
    slots = _slot_rows_centered(rows, [sizes[i] for i in order])

    # Downward jogs (slot > row) nest bottom-to-top; upward jogs (slot < row)
    # nest top-to-bottom. By monotonicity of rows and slots, upward and downward
    # spans are pairwise disjoint and safely share lane depths starting at 0.
    down_idx = [n for n, (r, s) in enumerate(zip(rows, slots)) if s > r + 1e-6]
    up_idx = [n for n, (r, s) in enumerate(zip(rows, slots)) if s < r - 1e-6]

    depth_of: dict = {}
    if down_idx:
        down_depths = _lane_depths([(rows[n], slots[n]) for n in down_idx])
        for n, d in zip(down_idx, down_depths):
            depth_of[n] = d
    if up_idx:
        up_spans = [(slots[n], rows[n]) for n in up_idx]
        up_depths = [0] * len(up_spans)
        for j in range(len(up_spans)):
            lo, hi = up_spans[j]
            overlapping = [
                up_depths[k]
                for k in range(j)
                if up_spans[k][0] <= hi + 1e-6 and lo <= up_spans[k][1] + 1e-6
            ]
            up_depths[j] = 1 + max(overlapping) if overlapping else 0
        for n, d in zip(up_idx, up_depths):
            depth_of[n] = d

    lanes = (max(depth_of.values()) + 1) if depth_of else 0
    base = edge + sign * CLEARANCE
    column = base + sign * lanes * LANE_PITCH
    lane_of = {n: base + sign * d * LANE_PITCH for n, d in depth_of.items()}

    result: dict = {}
    worst: Optional[Tuple[float, int]] = None
    for n, i in enumerate(order):
        hub = hub_points[i]
        start = pt(out(hub), cross(hub))
        if n in lane_of:
            lane = lane_of[n]
            path = (
                start,
                pt(lane, rows[n]),
                pt(lane, slots[n]),
                pt(column, slots[n]),
            )
        else:
            path = (start, pt(column, rows[n]))
        length = sum(
            abs(b[0] - a[0]) + abs(b[1] - a[1]) for a, b in zip(path[:-1], path[1:])
        )
        if length > max_lengths[i] + 1e-6 and (worst is None or length >= worst[0]):
            worst = (length, i)
        result[i] = FanSlot(pin_point=path[-1], path=path)
    return result, (worst[1] if worst else None)


def allocate_fan_bidirectional(
    hub_points: Sequence[Point],
    sizes: Sequence[float],
    outward: Tuple[int, int],
    edge: float,
    max_lengths: Optional[Sequence[float]] = None,
) -> List[Optional[FanSlot]]:
    """Assign symmetrically centered slots and non-crossing lanes for dense IC banks."""
    if max_lengths is None:
        max_lengths = [FAN_MAX_LENGTH] * len(hub_points)
    elif len(max_lengths) != len(hub_points):
        raise ValueError(
            f"max_lengths has {len(max_lengths)} entries "
            f"for {len(hub_points)} hub points"
        )
    on_x = outward[0] != 0
    order = sorted(
        range(len(hub_points)), key=lambda i: hub_points[i][1 if on_x else 0]
    )
    out: List[Optional[FanSlot]] = [None] * len(hub_points)
    while order:
        slots, longest = _build_bidirectional(
            order, hub_points, sizes, outward, edge, max_lengths
        )
        if longest is None:
            for i, slot in slots.items():
                out[i] = slot
            break
        logger.debug("Bidirectional fan-out dropped over-length candidate %d", longest)
        order = [i for i in order if i != longest]
    return out

