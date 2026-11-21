# Longer fan wires for two-pin nets — design

Date: 2026-11-21
Status: approved 2026-11-21
Follows: `2026-11-20-fan-out-wiring-design.md` and
`2026-11-20-lane-sharing-and-join-cap-design.md`.

## Intent

On the XZU65 board, 7 of the 25 strap resistors on `lan9645_switch` (R32, R33,
R38–R42) stay labels because the fan-out wire to them would be longer than
`FAN_MAX_LENGTH` (60 mm). The fan column has to clear the hub's label zone,
which is one rectangle per side as deep as the longest net name on that side
(about 30 mm on U11), so every fan wire there costs about 40 mm before it
jogs, and the dropped straps need 71–91 mm.

These satellites cannot become sheet links instead: every such link on the
board spans 113–446 mm, and the hub pins' rows are blocked by the group's own
satellites (measured 2026-11-21). The user prefers a longer wire in the
group's tidy parallel fan bundle to a label for these, so the cap goes up for
them.

## Goals

- A fan-out candidate whose net has exactly two pins on the sheet (the hub
  pin and the satellite pin) may have a fan path up to
  `FAN_MAX_LENGTH_SOLE = 90.0` mm. The wire is that net's whole wiring, so no
  step-2 join depends on it.
- Every other candidate keeps `FAN_MAX_LENGTH = 60.0` mm.
- No group wires fewer pins than today on the XZU65 board.

## Non-goals

- Changing `MAX_JOIN_LENGTH`, `MAX_LINK_LENGTH`, lane pitch or the slot-row
  scheme.
- Per-pin hub label outlines (the root cause of the 40 mm base cost). Recorded
  as a follow-up.
- Sheet-link changes (keepouts, connection-aware placement): measured to gain
  nothing on this board.

## Anti-goals

- Any electrical difference from the Python circuit.
- A group wiring fewer pins than before. A uniform 90 mm cap does exactly
  this on U12 (14 wired pins down to 10): its extra fanned decoupling caps sit
  on the many-pin `v_3v3` rail, their step-2 joins fail, `_settle` drops their
  wiring and the extra bodies block joins that worked before.

## Approaches

> Note (2026-11-21): the figures in Intent and Approaches (7 dropped straps,
> U11 43 to 48, R23 demoted) were measured before the board edit of
> 2026-11-21 10:02. The same-board measurement is in
> `2026-11-20-fan-out-wiring-design.md`, "After longer fan wires for two-pin
> nets"; it differs (U11 61 to 63, R32 gained, R23 stays split).

- **Longer cap for two-pin nets only (chosen).** Measured on XZU65 with a
  scratch patch: U11 fans 24 of 28 (was 21), wired pins 43 to 48, straps R32,
  R33, R40 and R42 wired; U12 unchanged at 14; all groups 160 to 165 wired
  pins. One satellite, R23, moves from fanned to label, because the newly kept
  straps take lanes and push its path past 60 mm.
- **Uniform 90 mm cap.** U11 fans 27 of 28 (54 wired pins) but U12 drops from
  14 to 10 (see Anti-goals). Rejected.
- **Overflow block / longer straight stubs.** Measured: straight stubs up to
  25 mm change nothing; up to 40 mm U11 falls from 53 to 31 wires. Any block
  outside the fan column is further from the hub than the column. Rejected.

## Design

1. `fanout.py`: add `FAN_MAX_LENGTH_SOLE: float = 90.0`. `allocate_fan` and
   `_build` take a per-candidate cap (`max_lengths: Sequence[float]`, one per
   `hub_points` entry) in place of the single `max_length`; the
   over-length rule and the "drop the single longest over-length candidate and
   recompute" loop are unchanged, evaluated against each candidate's own cap.
   When every cap equals `FAN_MAX_LENGTH` the output equals today's.
2. `layout.py` `place_fans`: for each candidate, cap = `FAN_MAX_LENGTH_SOLE`
   if `sat.net` has exactly two pins in `nets` (the sheet's `NetInfo` list),
   else `FAN_MAX_LENGTH`. Pins on other sheets are not counted: a net that
   also leaves the sheet still gets its label, attached to the fan wire as
   today.
3. No change to `wires.py`: fan paths are step-1b wires, not step-2 joins, so
   `MAX_JOIN_LENGTH` does not apply to them.

## Verification

- Unit (`test_fanout.py`): a candidate whose path is between 60 and 90 mm
  gets a slot with a 90 mm cap and none with a 60 mm cap; with all caps at
  60 mm the result equals the old single-cap call; the existing property test
  (no two paths touch) passes with mixed caps.
- Unit (`test_layout.py`): two otherwise identical fan candidates beyond
  60 mm, one on a two-pin net and one on a three-pin net: the first is placed
  with a fan path, the second is demoted.
- Full suite, the kicad-cli connectivity oracle and ERC on the fixtures;
  label-mode goldens unchanged.
- Re-measure XZU65 in wire and label mode: straps wired of 25, wired pins per
  group (none lower than today), longest fan wire (at most 90 mm), oracle with
  zero differences, ERC errors in wire mode no higher than label mode. Record
  in the fan-out design doc's "Measured result".

## Calls I made

- Value 90.0 mm, from the range the user accepted (70–90 mm).
- "Two pins" counts pins on this sheet only.
- R23 moving to a label is accepted, since the net gain is four straps; it is
  reported in the measurement, not hidden.
