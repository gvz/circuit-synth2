# Lane sharing and join cap for fan-out wiring — design

Date: 2026-11-20
Status: draft, awaiting approval
Follows: `2026-11-20-fan-out-wiring-design.md` (its "Measured result" and
next-step sections).

## Intent

Phase 1 fan-out wired 16 of the 25 strap resistors on the real
`lan9645_switch` sheet. The other 9 were dropped only by the 60 mm wire
cap, because every jog takes its own 2.54 mm lane and the lanes push the
column (and every wire) further from the hub. Separately, once a fanned net
has a third pin, the step-2 island join routes it with an uncapped L-path
(71-74 mm each on the real board), which is longer than a label is worth.

Two changes: (1) let jogs whose vertical spans do not overlap share a lane;
(2) cap the length of step-2 joins.

## Goals

- Fewer lanes for the same candidates, so the column sits closer and more
  candidates fit under `FAN_MAX_LENGTH`. Measured on the real board
  afterwards; the number is reported, not promised.
- No step-2 join longer than `MAX_JOIN_LENGTH` (60.0 mm, the same value as
  `FAN_MAX_LENGTH` and `MAX_LINK_LENGTH`). A pin whose join would exceed it
  stays a label, exactly as when no join path is free.
- Output for groups whose candidates all overlap, and for all label-mode
  output, is unchanged.

## Non-goals

- A different slot-row scheme, or centring the pushed rows (the pushed rows
  stay forward-only).
- Changing `FAN_MAX_LENGTH` or the lane pitch.
- Any change to phase 2 (keepouts).

## Anti-goals

- Any electrical difference from the Python circuit: two lanes sharing a
  coordinate must never produce touching or collinear-overlapping wires of
  different nets.

## Design

### 1. Lane sharing (`fanout.py`, `_build`)

Each jogged candidate has a vertical span `[row, slot]` on the cross axis
(slot >= row after the forward push). Two candidates *overlap* when their
closed spans intersect. Today lanes are assigned by index, later candidates
innermost (nearest the hub), which keeps overlapping jogs from crossing.

New rule: lane depth `d` (0 = innermost) is a longest-path layering over
overlapping later candidates, processed from the last candidate backwards:

    d_j = 0                              if no later candidate overlaps j
    d_j = 1 + max(d_k)  over later k overlapping j   otherwise

- Overlapping pairs therefore keep "later = strictly inner" (the existing
  non-crossing rule), and two candidates on the same depth never overlap, so
  they share a lane without their verticals touching: both spans are on the
  same x, but disjoint spans on the 1.27 mm grid are at least one grid unit
  apart.
- Pairs that do not overlap may take any depth. Their horizontals do not
  reach each other's vertical: a later candidate's rows lie beyond the
  earlier one's span, and the earlier one's slot row lies before the later
  one's span.
- Lane count = max depth + 1; lane x = `base + sign * d * LANE_PITCH`; the
  column = `base + sign * lanes * LANE_PITCH`. With no sharing this equals
  today's values, so groups whose candidates all overlap are unchanged.

### 2. Join cap (`wires.py`, `_join`)

`_join` tries `paths(p, q)` for each target in order of distance. A path
longer than `MAX_JOIN_LENGTH` (measured with `router.path_length`) is
skipped. If no path of acceptable length is free, the island stays
separate, `_settle` drops its wiring, and its pins fall back to labels (the
existing behaviour for an unjoinable island). The cap applies to every
join, fan or not; non-fan groups are compact, so it should not bite there,
and the existing tests and goldens will show if it does.

## Approaches considered

- *Lane sharing by interval colouring (chosen above):* small, local to
  `_build`, and provably the same layout when no spans are disjoint.
- *Per-side lane packing in `layout.py`:* wrong place; `fanout.py` is pure
  geometry and already owns lanes.
- *Join cap only for fanned nets:* smaller blast radius, but a special case
  with no reason behind it; a long join is equally poor on any net.
- *Labelling extra hub pins of a fanned net instead of capping:* gives up
  joins that are short and fine. The cap is the more precise rule.

## Verification

- Unit tests in `test_fanout.py`: disjoint clusters share a lane (lane count
  below jogged count, column nearer the hub); overlapping runs keep today's
  lane count; a randomised property test (many random row sets and sizes, all
  four directions) asserts no two paths of different candidates share a
  point or overlap.
- Unit test in `test_wires.py`: a net with a far third pin keeps its fan wire
  and labels the far pin; a near third pin still joins.
- Full suite plus the connectivity oracle and ERC on the fixtures.
- Re-measure the real board and update the "Measured result" section.

## Calls I made

- The join cap applies to every join (see above) with a value of 60.0 mm.
- No promised count for the real board; the criterion is "no worse than 16
  of 25, and no join over 60 mm".
