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

1. **Satellites must sit in line with their hub pin.** Hub pins are 2.54 mm
   apart, and a rotated two-pin part plus its 1.27 mm clearance is taller
   than that. Neighbouring satellites collide at every stub length
   (`STUB_LENGTHS` = 2.54 / 7.62 / 12.7 mm) and are demoted to labels
   (`layout.py`, "collides at every stub length": 25 of 25 on that sheet).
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
- On the `lan9645_switch` sheet at least 20 of the 25 strap resistors are
  wired (proposed threshold; the number is measured, then fixed in the
  plan).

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

- Inline placement runs first and is unchanged. A satellite that gets
  demoted for collision becomes a fan-out candidate instead.
- Candidates on one hub side are sorted by hub pin position. Slots are
  allocated outward from the hub in the same order, at a pitch of the
  tallest candidate rect plus `CLEARANCE`, in a column placed beyond the
  furthest inline satellite on that side.
- A candidate that finds no slot, or has no rotation that faces the slot,
  stays demoted.
- The group's `bbox` includes the slots, so the placer reserves the space.

### 2. Fan-out routing (`wires.py`)

- New step between "stub and chain links" and "remaining islands": for each
  fan-out satellite, route its hub-pin net as a Z-path with the vertical
  jog in a lane between the hub and the slot column.
- Lane order is chosen so no two Z-paths cross: lanes nearest the hub go to
  the pins farthest from the middle of the run, because a jog then spans
  only the rows beyond its own pin. The builder confirms this with a test
  of 12 adjacent pins.
- Each Z-path goes through `Router.try_path`; a rejection leaves that pin
  to a label as today.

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
- Two phases, each releasable on its own: (1) fan-out, (2) keepouts.
- Not committed yet; commit once you approve.

## Left to the builder

Slot pitch and the column gap, the length cap, the exact lane scheme, and
how to suppress a single pin's label inside `symbol_rect`.
