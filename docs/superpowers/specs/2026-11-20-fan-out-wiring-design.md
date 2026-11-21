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

## Measured result

Phase 1 was measured on the XZU65 board (`pcb_design_test`, HEAD be989ed,
`draw_wires=True`, `generate_pcb=False`, fresh output directory).

Wires and labels per sheet, before the feature (earlier baseline) and after:

| Sheet | Wires before | Wires after | Labels (label mode) | Labels (wire mode) |
| --- | --- | --- | --- | --- |
| power | 83 | 117 | 206 | 113 |
| jtag_uart_bridge | 4 | 40 | 172 | 144 |
| lan9645_switch | 0 | 50 | 223 | 181 |
| connectors, ethernet_ports, mgmt_spi, sgmii_link, root | 0 | 0 | unchanged | unchanged |

`lan9645_switch` (hub U11): 28 fan-out candidates (R23-R47 and C25-C27), 19
placed, 9 demoted. The 9 demoted are all strap resistors (R23, R29, R32, R33,
R38, R39, R40, R41, R42), so **16 of the 25 strap resistors are wired**
(before: 0) and the three capacitors are wired too. The goal of at least 15
of 25 is met, by one.

Limiting factor for the 9 unwired: the 60 mm length cap (`FAN_MAX_LENGTH`).
Each demotion is preceded by a "Fan-out dropped over-length candidate" line
and followed by "Fan-out has no slot for <ref>"; 9 drops, 9 demotions, no
other cause. No candidate failed on collision or router rejection. An
earlier count of "Fan path ... rejected by the router" lines (16 on the
board, two attributed to C17 and C21) was an artifact, not real rejections:
every straight fan path was drawn in step 1 and then retried identically in
step 1b, where the router refused the self-overlap. Step 1b now skips fan
paths whose pins are already wired, so those lines no longer appear. The 9
unwired straps were dropped by the length cap, as measured above. The lane budget was not the binding limit: a side never needed more
than the 10 jogged wires present on the sheet (10 three-segment paths,
about 2.54 mm each), so the gutter stays under roughly 25 mm per side.
Other hubs: U10 4 of 4, U9 4 of 4, U13 4 of 4, U12 8 of 16; the single
satellites on U1-U8 and U14 stay on labels (their slot collides).

Wire lengths on `lan9645_switch`: 50 segments in 25 connected wire groups;
longest single segment 53.34 mm; longest groups 66.04 mm (2 segments),
55.88 mm (3 segments, three of them). The 185.42 mm group is a single net,
`lan9645_core_1v15`, not a short between nets. It has 6 wires: C27's
straight fan wire (104.14, 40.64) to (63.5, 40.64); two step-2 joins from
hub pins at y=71.12 and y=104.14 to (63.5, 40.64), meeting at a junction at
(63.5, 71.12); and a 2.54 mm label stub at (83.82, 40.64) ending in the
hierarchical label `lan9645_core_1v15`. Without the stub the total is
185.42 mm over 5 segments. No wire of another connected group touches or
crosses it, consistent with the netlist oracle's zero differences. The
66.04 mm group is not a fan path (those are capped at 60 mm).

Known limitation: step-2 island joins onto a fanned net are not length
capped (about 71-74 mm per join on lan9645). The 60 mm `FAN_MAX_LENGTH`
limits only the fan path itself. Phase 2 or the lane-sharing follow-up
should either cap `_join` path length or label the extra hub pins of fanned
nets instead of joining them with long wires.

### After lane sharing and the join cap (2026-11-20)

Measured at HEAD 82c3cb0 (lane sharing in `fanout.py`, 60 mm `MAX_JOIN_LENGTH`
in `wires.py`), same board and settings as above, fresh output directories.

| Quantity | Before | After |
| --- | --- | --- |
| Wires: power / jtag_uart_bridge / lan9645_switch / others | 117 / 40 / 50 / 0 | 117 / 40 / 53 / 0 |
| Labels on lan9645_switch (wire mode) | 181 | 181 |
| U11 candidates placed | 19 of 28 | 21 of 28 |
| Strap resistors wired (of 25): any wire / both pins | 16 / 15 | 18 / 15 |
| Capacitors C25-C27 wired | 3 of 3 | 3 of 3 |
| Longest step-2 join | 71-74 mm | 48.26 mm |
| Longest fan path | under 60 mm | 58.42 mm |
| Longest single wire segment on lan9645_switch | 53.34 mm | 40.64 mm |
| Oracle differences (135 groups) | 0 | 0 |
| ERC errors, wire vs label mode | 783 vs 810 | 783 vs 810 |

The criterion is met on the loose count (18 of 25, at least one pin wired).
Fully wired straps are unchanged at 15: R29 is newly fully wired, while R47,
fully wired before, now has its `N$37` pin on a label because that join is
60.96 mm, over the cap. Without the cap the strict count would be 16. No
accepted step-2 join is over 48.26 mm.

Still unwired (7 straps: R32, R33, R38, R39, R40, R41, R42): all limited by the
60 mm `FAN_MAX_LENGTH` fan cap. Each of the 7 drops ("Fan-out dropped
over-length candidate") is followed by "Fan-out has no slot for <ref>"; none
failed on collision or router rejection. R23 and R29 are now wired, which
accounts for the loose-count gain. R23 only gains its rail-side wire; its
`N$11` pin stays on a label, and R23 and R28 stay split even without the cap.

Lanes (probe wrapping `allocate_fan`): U11 left side 12 candidates, 9 placed, 4
jogged in 4 lanes (x -50.8 to -43.18, 2.54 mm pitch); right side 16
candidates, 12 placed, 8 jogged in 4 lanes (x 43.18 to 50.8). Sharing lets 8
jogs on the right use 4 lanes instead of 8. Other hubs use 3 to 4 lanes per
side.

Join cap: the debug log has 229 skip lines (111 distinct net/pin/length
combinations, 59 distinct pins, including U12 pins on `jtag_uart_bridge`).
Comparing with the cap disabled, the cap changes only `lan9645_switch`: 6 wire
segments (about 206 mm) become labels. These are 4 `lan9645_core_1v15` U11
pins and R47 pin 1 (`N$37`, 60.96 mm). The other skipped pins were already
labels because the router blocks their joins. Every other sheet has identical
wire and label counts with or without the cap. Judged acceptable: the nets
stay electrically complete (a wired island with unwired pins still gets a
label), and about 206 mm of long joins go away, as the design's anti-goal asks;
the cost is one strap (R47).

Verification with `kicad-cli`:

- Netlist oracle (`kicad_pin_partition` against `python_pin_partition` on
  the generated root): wire mode 135 groups vs 135, zero differences either
  way; label mode identical, and wire mode equals label mode exactly.
- ERC, wire mode 783 errors vs label mode 810. `pin_not_connected` is 748
  in both; `hier_label_mismatch` drops from 62 to 35. Warnings are equal
  (131 `lib_symbol_issues`, 3 `footprint_link_issues`). ERC is no worse.

Next step: lane sharing. Every jogged candidate gets its own 2.54 mm lane, so
the farthest slots on a crowded side grow past 60 mm. Jogs whose cross-axis
spans do not overlap can share a lane, shortening the later paths and
letting some of the 9 resistors (and the 12 left on U12) fit under the
unchanged cap. The cap and thresholds were not changed.

### After longer fan wires for two-pin nets (2026-11-21)

Measured at HEAD ea42c55 (per-candidate fan cap: 90 mm on a net with exactly
two pins on the sheet, 60 mm otherwise), `draw_wires=True`,
`generate_pcb=False`, fresh output directories. The board files in
`pcb_design_test/xzu65_base_board/` were edited at 10:02 on 2026-11-21, so the
numbers in the two subsections above come from the older board and are not
comparable with this one. The baseline here is the same current board
generated with the branch code and the fan cap forced to 60.0 mm (identical to
the previous behaviour, as the per-candidate cap defaults to the old constant).

| Quantity | Before (60 mm) | After (90 mm, two-pin nets) |
| --- | --- | --- |
| Wired pins, U11 (lan9645_switch) | 61 | 63 |
| Wired pins, U12 / U13 / U14 | 13 / 8 / 3 | 13 / 8 / 3 |
| Wired pins, U1 / U2-U8 each / U9 / U10 | 5 / 7 / 19 / 19 | unchanged |
| Wired pins, all groups | 177 | 179 |
| U11 fan-out placed | 27 of 28 | 28 of 28 |
| U12 fan-out placed | 12 of 16 | 12 of 16 |
| Wires: power / jtag_uart_bridge / lan9645_switch | 117 / 38 / 76 | 117 / 38 / 79 |
| Labels (wire mode): power / jtag_uart_bridge / lan9645_switch | 113 / 147 / 162 | 113 / 147 / 160 |
| Strap resistors with any wire (of 25) | 23 (R32, R38 none) | 24 (R38 none) |
| Strap resistors with both pins wired | 20 | 21 |
| Strap resistors not fully wired | R23, R28, R32, R38, R47 | R23, R28, R38, R47 |
| Longest single wire segment on lan9645_switch | 50.8 mm | 50.8 mm |
| Oracle differences (135 groups) | 0 | 0 |
| ERC errors, wire mode (label mode 810) | 779 | 778 |

No group wires fewer pins than the baseline. The change is confined to U11:
R32 gains its wire (the one candidate that missed the 60 mm cap) and U11 gains
two wired pins; the other sheets and hubs are identical. The scratch
measurement in the design predicted a larger gain (U11 48 from 43); on the
current board the baseline already wires 61 pins, so the room for gain is
small. Strap R23 stays split and R38 stays unwired.

The strap rows and the wired-pin rows count different things. "Wired pins" is
the per-group figure logged by `wires.py`: pins that sit on a routed net
island. The strap rows come from a geometric scan of the saved schematic (a
wire endpoint within 5.1 mm of the resistor's origin and no label on that wire
group), so they are per resistor, not per group pin. R32's fan wire adds its
hub pin and its pin 1 to the group count (+2, matching 27 to 28 placed); the
strap scan also credits the wire at R32's other end, which the group count
does not, so the strap delta (+1 resistor) and the pin delta (+2) are not
comparable. R32's ground join stays skipped at 147 mm in the after run.

Caps, from wrapping `allocate_fan` on the real code: 0 kept fan paths exceed
their own cap; 29 cap entries received the 90 mm cap across all `allocate_fan`
calls (drop-loop re-passes included, so this is not 29 distinct satellites);
2 kept paths exceed 60 mm (60.96 mm and 64.77 mm). The longest fan path is 64.77 mm;
the longest 60-capped path is 57.15 mm. The longest single wire segment on any
sheet is 50.8 mm.

Verification with `kicad-cli`:

- Netlist oracle: 135 groups vs 135, zero differences in wire mode, both
  before and after; after, wire mode equals label mode exactly.
- ERC, wire mode 778 errors (before 779) vs label mode 810. `pin_not_connected`
  is 748 in all; `hier_label_mismatch` is 30 after (31 before, 62 in label
  mode). Warnings are equal (131 `lib_symbol_issues`, 3
  `footprint_link_issues`). ERC is no worse.
