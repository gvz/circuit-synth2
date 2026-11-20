# Fan-out wiring for large hubs — design

Date: 2026-11-20
Status: draft, awaiting approval
Builds on: `2026-11-17-schematic-local-wiring-design.md`,
`2026-11-18-sheet-link-wiring-design.md` and
`2026-11-18-sheet-link-wiring-followups.md`.

## Intent

Local wiring (`draw_wires=True`) works for a small IC with a few passives
and does nothing for a large one. On the `pcb_design_test` board
(`XZU65_Base_Board`), the `lan9645_switch` sheet has a 128-pin hub (U11) with
25 strap resistors and 3 capacitors. It produces **0 wires and 223
labels**. Two limits cause this:

1. **Satellites must sit in line with their hub pin, within 12.7 mm.** Two
   things collide at every stub length (`STUB_LENGTHS` = 2.54 / 7.62 /
   12.7 mm), and the part is demoted to a label (`layout.py`, "collides at
   every stub length": 25 of 25 on that sheet). Measured on a 12-pin
   header with 12 resistors:
   - *Neighbours:* a satellite's collision rectangle is 4.32 mm wide plus
     1.27 mm clearance, taller than the 2.54 mm pin pitch, so only every
     third pin can hold one (4 of 12 placed with 4-character net names).
   - *The hub's own label rectangle:* `symbol_rect` is one rectangle sized by
     the longest net-name label on that side. With 12-character names it
     reaches 28.7 mm out, past the longest stub, so **0 of 12** are placed.
     This is the case on the real board and the larger effect.
2. **The escape budget is too small.** A pin may travel at most
   `MAX_ESCAPE` = 10.16 mm to leave its item (`links.py:55`), but the item's
   keepout is sized for every connected pin's net label, including the
   label of the pin being wired. The 128-pin hub needs 31.75 mm and its
   resistors 22–34 mm, so all 26 sheet-scope links stay labels.

The goal: in a large group, parts that cannot sit in line with their pin
are fanned out beside the hub and wired with one bend, so the signal can
be followed with the eye. Labels stay for connections between groups.

## Goals

- A satellite that cannot sit in line with its hub pin is placed in a
  fan-out slot beside the hub and joined to its pin by a short wire with
  one jog (a Z-shaped path of three orthogonal segments).
- Satellites that fit in line keep today's placement, so existing fixtures
  and golden files are unchanged.
- Sheet-scope link keepouts are rebuilt without the label of the pin being
  wired, so net-name length no longer decides whether a link routes.
- On the `lan9645_switch` sheet at least 15 of the 25 strap resistors are
  wired (proposed threshold, lowered from 20 after measuring: wires there
  are at least 30 mm long because the satellites must clear the hub's
  28.7 mm label zone; the real count is measured in the last plan task).

## Non-goals

- Connectivity-aware placement of groups relative to each other.
- User-declared groups, and wiring in the regeneration/update path.
- Splitting one hub into per-side sub-groups. Only if fan-out proves
  insufficient on the 128-pin hub; then it is a follow-up.
- Wires longer than a label would be worth. A slot whose wires would
  exceed a length cap falls back to labels (cap proposed in the plan).
- A general-purpose autorouter.

## Anti-goals

- Any electrical difference from the Python circuit: a short, a missing
  connection, a wire touching a foreign pin end, a collinear overlap of two
  nets' wires. The connectivity oracle must keep passing for every fixture
  in both modes.
- Wires crossing each other inside a fan-out, or passing through a symbol
  body or its text.
- A change in output when `draw_wires=False`, or for groups that already
  wire fully today.

## Constraints

- Label mode output is byte-for-byte unchanged.
- Everything stays on the 1.27 mm grid; the failure mode is always "fall
  back to a label", never "emit a doubtful wire".
- The existing `Router.try_path` collision rules apply to every fan-out
  wire (foreign pin ends, foreign wires, symbol bodies).
- Verification is the existing one: `kicad-cli sch export netlist` against
  the Python circuit, plus `kicad-cli sch erc` no worse than label mode.

## Approaches

**A. Fan-out slots (chosen).** After inline placement, each satellite that
would be demoted is assigned a slot in a column beside its hub side. Slots
keep the order of their hub pins (so wires need not cross) with a pitch
tall enough for the part and its labels. Each slot is joined to its pin
with a Z-path whose vertical jog sits in its own lane. Trade-off: parts
move away from their pins and wires are longer than a straight stub, but
the result is orderly and all in one place.

**B. Staggered columns.** Alternate neighbours go in a near and a far
column. Rejected: the far part's wire runs through the near part (the same
collision, one column over).

**C. Per-side sub-groups of a big hub.** Each side or pin bank of the hub is
its own group. A larger change that still needs A inside each bank.
Deferred.

**D. Raise `MAX_ESCAPE`.** Rejected: the worst horizontal case (36.83 mm)
exceeds the best vertical case (16.51 mm), so a higher cap routes wires
through property text (follow-ups doc).

## Design

### 1. Fan-out placement (`layout.py`)

- Inline placement runs first and is unchanged. A stub satellite on a hub
  pin that gets demoted for collision becomes a fan-out candidate.
  Chain members hanging off a candidate stay demoted.
- Candidates are grouped by the hub pin's outward direction (one fan per
  hub side). A fan's column starts beyond the *free edge* of its side:
  the hub's collision rectangle (so past its label zone) and every placed
  satellite on that side.
- Candidates are sorted along the side. Slot rows are pushed forward in
  that order: a slot is the candidate's own pin row, or, if that is
  within one pitch of the previous slot, the previous slot plus the pitch.
  The pitch is the satellite rectangle's cross-axis extent plus
  `CLEARANCE`, rounded up to 2.54 mm. Every jog therefore goes the same
  way.
- A candidate whose slot equals its pin row gets a straight wire. Every
  other candidate gets one lane, in a gutter of 2.54 mm lanes between the
  free edge and the column. A candidate whose total wire would exceed
  `FAN_MAX_LENGTH` (60 mm, the same as `MAX_LINK_LENGTH`) stays demoted.
  Lane sharing between non-overlapping jogs is not done; it is the first
  thing to add if the measured count is short.
- A candidate with no rotation that faces its slot, or whose rectangle
  collides there, stays demoted.
- The group's `bbox` includes the slots, so the placer reserves the space.

### 2. Fan-out routing (`wires.py`)

- New step after "stub and chain links": for each fan-out satellite, add
  its precomputed path (2 points if straight, 4 points for the jog) through
  `Router.try_path`; a rejection leaves that pin to a label as today. A
  stored path whose end points no longer match the pins is ignored.
- Lane order: lanes get nearer the hub as the candidate index grows
  (later candidates inner). Checked by hand for the nesting case in which
  one pin's row lies inside an earlier jog's span: the inner lane is the
  only order in which no two paths cross or share a row segment. A test of
  12 adjacent pins confirms it.

### 3. Keepouts without the wired pin's label (`links.py`, `plan.py`)

As recorded in the follow-ups doc: detect links, rebuild the two endpoint
items' keepouts with the linked pins' labels suppressed, then route.
`symbol_rect` returns one rectangle sized by the longest label per side, so
this needs a small design of its own inside the plan: suppress per pin,
recompute per side. `MAX_ESCAPE` stays at 10.16 mm.

### 4. Fixtures and tests

- New fixture in `tests/generation/wiring_fixtures.py`: a wide hub with 12
  adjacent pins, each with a 10k resistor to a rail, so every inline
  placement collides.
- Unit tests in `tests/unit/kicad/local_wiring/` for slot allocation, lane
  order and the Z-path.
- Connectivity oracle and ERC tests extended to the new fixture.
- Re-run the board generation in `pcb_design_test` as the end-to-end
  measurement.

## Calls I made (change any of them)

- One-bend (Z) wires are acceptable inside a group. The 2-bend inter-group
  Z-paths were reverted for length; here the run is local and bounded.
- Strap resistors on `lan9645_switch` are the target case; the other sheets
  need connectivity-aware placement and are not addressed.
- Two phases, each releasable on its own: (1) fan-out, (2) keepouts. They
  get separate plans: phase 2 needs its own small design and is easier to
  judge once phase 1 has been measured on the real board.

## Left to the builder

Slot pitch and the column gap, the length cap, the exact lane scheme, and
how to suppress a single pin's label inside `symbol_rect`.
