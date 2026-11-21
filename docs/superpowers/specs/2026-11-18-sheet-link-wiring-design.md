# Sheet-scope link wiring — design

Date: 2026-11-18
Status: draft, awaiting approval

Follows on from `2026-11-17-schematic-local-wiring-design.md`, which is
implemented on branch `feat/local-wiring`. That project deliberately listed
"wires between groups" as a non-goal. This one lifts exactly one case of it.

## Intent

Local wiring today wires only a hub's own satellites. Group inference
(`local_wiring/groups.py`) uses `HUB_MIN_PINS = 3` and
`SATELLITE_PINS = 2`, so a net between two components with three or more
pins each — IC to IC, IC to connector, the SPI/UART/GPIO nets that carry
the signals a reader most wants to follow — is never a wiring candidate.
Both ends get labels.

Goal: wire a net whose two pins sit in two *different* placement items,
when a short orthogonal path between them is provably clear. Everything
that is not provably clear keeps today's label.

Scoping notes this design argues from: `HUB_TO_HUB_WIRING.md` in the repo
root (the original sketch; this design diverges from it, see "Divergences
from the sketch").

## Goals

- In wiring mode (`draw_wires=True`), a signal net with exactly two pins
  on a sheet, in two different placement items, neither already wired, is
  drawn as a wire when a clear path exists.
- The path is short and orthogonal: an escape stub straight out of each
  pin, and a trunk between the two escape points with at most two bends.
- Any link that cannot be routed within the clearance and length rules
  falls back to exactly today's output: a label at each pin.
- Label mode (`draw_wires=False`) output stays byte-for-byte unchanged.
- Group wiring is never weakened: the link pass only ever *adds* wires. A
  failed link leaves every group wire and every `wired_pins` entry exactly
  as the group pass produced it.

## Non-goals

- Nets with three or more pins spanning two items (for example `VOUT` in
  the `wired_net_two_groups` fixture: `U1.VO`, `R1.1`, `J1.1`). Joining a
  remote pin onto a net's *existing* wire island needs a target point in
  the middle of another item's reserved space, which is the case with no
  clean escape direction. These keep today's one-label-per-island
  behaviour. Listed as future work below.
- Re-generation / the synchronizer path. Untouched, as before.
- Power nets. Still power symbols at every pin.
- A general obstacle-avoiding router (grid A*, rip-up and retry). The link
  router tries a bounded, enumerable set of paths and gives up.
- Moving components to make a link routable. Placement is text-flow's
  decision and is not revisited.
- Changing the `draw_wires` default.

## Anti-goals (failure even if it technically works)

- Any electrical difference from the Python circuit. The new hazard class
  is a link wire crossing the open sheet: landing on a foreign pin point,
  on a foreign label's anchor point, or running collinear with a foreign
  wire.
- A link wire snaking across the sheet. Past a length cap a label is
  better, and the router must prefer the label.
- A link wire crossing a symbol body, a hierarchical sheet symbol, a
  power symbol graphic, or label text.
- Losing a group wire because a link failed.
- A link-pass exception falling back to grid placement and discarding good
  group placement.

## Success criteria

1. The existing connectivity oracle (`kicad-cli sch export netlist`, via
   `tests/generation/kicad_oracle.py`) reports the same pin partition as
   the Python circuit for every fixture, in both modes. New fixtures join
   the existing parameterised test, so this is automatic.
2. `kicad-cli sch erc` reports no more errors in wiring mode than in label
   mode, for every fixture including the new ones. Also automatic via the
   existing parameterised ERC test.
3. On the `hub_to_hub` fixture the net between the two hubs is a wire and
   has no label.
4. On the `link_past_power` fixture the link is wired and no wire overlaps
   a power symbol or a label.
5. The label-mode golden snapshots in `tests/generation/golden/` are
   unchanged.

## Design

### What counts as a link

Computed after group routing, from final state only — no new group
inference. A net is a **link** when all of:

- it is not a power net;
- no group wire exists on it (so group routing neither wired nor tried
  and failed on it within one group);
- it has exactly two pins resolvable on this sheet;
- neither pin is in the group pass's `wired_pins`;
- each pin's component is a link-eligible endpoint (see below) and belongs
  to exactly one placement item;
- the two items differ.

"Both pins in the same item" is excluded on purpose: the group router
already owns that case and already decided. A link must not reach back
into a group to retry it.

**Link-eligible endpoint:** a component with symbol pin data, single-unit,
and three or more pins. The pin-count floor is the hub-to-hub restriction
this design is named for; it is relaxed in a second step (see "Delivery
order") so that a sheet of two-pin passives also gets links, which changes
the `no_hub` fixture from all-labels to wired.

### Placement items and keepouts

A **placement item** is one box text-flow placed: a group
(`GROUP_<hub>`), a standalone component (`<ref>_U<unit>`), or a child
sheet (`SHEET_<name>`). Each gets a keepout rectangle in sheet
coordinates:

- group: its `GroupLayout.bbox` (already the union of every member's
  `symbol_rect(include_properties=True)`);
- standalone component: the union of its own
  `symbol_rect(..., include_properties=True)` translated to its position
  and a rebuild of the cell text flow reserved for it (its
  `component_bboxes` width and height centred on its placement point). The
  union is used because the symbol's extent is not centred on its origin,
  so neither rectangle covers the other. The rebuild is centred on the
  *post-snap* centre text flow wrote back, so it can sit up to 1.27 mm off
  the cell actually reserved on each axis; the union with the symbol rect
  is what keeps the keepout covering the symbol regardless;
- child sheet: a rebuild of the cell text flow reserved (`bbox_width` ×
  `bbox_height` centred on its placement point), which spans the sheet
  symbol and its pin labels -- with the same up-to-1.27 mm post-snap offset,
  and no symbol rect to union with.

Multi-unit components get a keepout but are never link endpoints, and
their pins are deliberately *not* given to the router: per-unit pin
geometry is not computed anywhere in this codebase, so the only safe
treatment is a keepout no link may enter, which puts their pins out of
reach.

Keepouts are what makes this tractable without an autorouter.
`place_with_text_flow(..., spacing=15.0)` lays cells out 15 mm apart, then
snaps each cell centre to the 2.54 mm grid (`text_flow_placement.py`), which
can move either neighbour by up to 1.27 mm -- so the guaranteed minimum gap
between two item cells is 12.46 mm, not 15 mm. The argument holds at
12.46 mm: the space between keepouts is empty except for other links.

### Routing one link

Two phases, symmetric at both ends:

1. **Escape.** From the pin's connection point, one straight segment along
   the pin's outward direction (`pin_outward`), to the first 1.27 mm grid
   point at least `CLEARANCE` outside the pin's own item keepout. This
   segment may enter *its own* item's keepout (that is the space the
   suppressed label would have taken) but nothing else's. Capped at
   `MAX_ESCAPE`; beyond that the link falls back to labels. A pin whose
   outward direction points back into its own group therefore fails here,
   which is the intended outcome.
2. **Trunk.** Between the two escape points: straight if aligned,
   otherwise an L (one bend), each candidate collision-checked whole. No
   keepout exemption applies. Rejected if the total Manhattan length of
   escape stubs plus trunk exceeds `MAX_LINK_LENGTH`.

Links are routed in net-name order, each one's segments becoming an
obstacle for the next.

Collision rules are exactly the group router's, reused unchanged: a
segment may not touch a foreign pin point, may not touch or run collinear
with a foreign wire, may not cross a symbol body, and must stay inside the
routable area. Crossing interiors are allowed — KiCad does not connect a
crossing, and crossings are normal in schematics. Two additions for sheet
scope: the keepout rectangles above, and the free ends of group label
stubs as foreign connection points (they are label anchors, so a wire
touching one would join that net).

The routable area is the paper size's usable rectangle from
`SHEET_SIZES` in `kicad/schematic/text_flow_placement.py`, so no link is
drawn across the page border or the title block.

### Labels on links

A link's two pins are suppressed from pin-level labelling, exactly as
group-wired pins already are. A link net that leaves the sheet gets
exactly one label on a perpendicular stub off its trunk, reusing the group
router's label placement; the stub's base becomes a junction. If that
label cannot be placed, the link is dropped and both pins fall back to
labels. A link net internal to the sheet gets no label at all — the wire
is the connection.

### Failure containment

The link pass runs after group placement and routing, inside its own
try/except. On any exception it logs and yields no links; group placement
and wiring stand. This is deliberately *not* folded into the existing
placement try/except, whose handler falls back to grid placement and
throws away the group layouts.

## Code location

New modules under the existing package
`src/circuit_synth/kicad/sch_gen/local_wiring/`:

- `router.py` — the collision-checking router and segment geometry,
  extracted from `wires.py` and generalised with keepouts. Shared by group
  and link routing; `wires.py` keeps re-exporting its public names so
  nothing outside the package changes.
- `links.py` — link detection and link routing.

`plan.py` gains the sheet-level orchestration; `schematic_writer.py` gains
one call and writes the resulting wires, junctions and labels through the
paths `_add_local_wiring` already uses.

## Divergences from the sketch

`HUB_TO_HUB_WIRING.md` proposed a `HubLink` type produced by a second pass
in `groups.py`. This design does not touch `groups.py`: link detection
needs post-placement state (what got wired, what item each ref landed in),
which group inference does not have and should not learn. The sketch's
other four touchpoints hold, with `wires.py` split rather than extended.

## Future work (explicitly not in this project)

- **Suppressing the linked pin's own label from the escape budget.** Measured
  during implementation, and the sharpest limitation this design ships with.
  The escape must clear the item keepout, because the trunk carries no
  exemption. The keepout is `symbol_rect(..., include_properties=True)`, sized
  for every connected pin's net-name label — including the label of the very
  pin being wired, which is suppressed precisely because it is being wired.
  So a long net name inflates the escape distance past `MAX_ESCAPE` and the
  link falls back to a label. Distance needed, by symbol and net name:

  | symbol | pin faces | `"A"` | `"VOUT"` | `"SPI1_MOSI_3V3"` | `"lan9645_vdd_ah_3v3_sw"` |
  |---|---|---|---|---|---|
  | `Device:R` | up / down | 17.78 | 25.40 | 50.80 | 76.20 |
  | `Device:C` | up / down | 16.51 | 24.13 | 48.26 | 74.93 |
  | `Device:D` | left / right | 3.81 | 8.89 | 24.13 | 36.83 |
  | `Conn_01x02`, `Conn_01x04` | left | 5.08 | 7.62 | 22.86 | 35.56 |
  | `AMS1117`, `LM317` side pins | left / right | 3.81 | 8.89 | 24.13 | 36.83 |
  | `AMS1117`, `LM317` pin 1 | down | 16.51 | 24.13 | 46.99 | 67.31 |

  Against `MAX_ESCAPE = 8 * GRID = 10.16 mm`, only short-named horizontal pins
  clear it. Raising the constant is not the fix: the worst horizontal case
  (36.83 mm) exceeds the best vertical case (16.51 mm), so no single value
  separates "should route" from "must not route" — a larger cap would start
  routing wires through property text before it finished covering long-named
  horizontal pins.

  The fix is to rebuild the two endpoint items' keepouts with the linked pins'
  labels suppressed (`layout.NO_LABEL`) once `find_links` has chosen them, so
  the pipeline becomes detect, rebuild endpoint keepouts, route. That drops the
  horizontal budget to about 3.81 mm independent of net-name length, against a
  vertical floor of 16.51 mm — a clean gap the existing `MAX_ESCAPE` already
  separates. It also makes the vertical-pin exclusion principled rather than
  incidental: a vertically-drawn symbol's pins point into its own
  Reference/Value/Footprint text, which is never suppressed, so those pins stay
  correctly unroutable.

  `link_long_net_name` in `tests/generation/wiring_fixtures.py` pins the current
  boundary, asserting the fallback is clean rather than letting it be a silent
  cliff.

- Joining a remote pin onto a net's existing wire island (three-plus-pin
  nets across items). Needs a target point inside another item's reserved
  space and an approach corridor; the natural precondition is extending
  each group's island outward to an escape point of its own.
- ~~Z-paths (three segments) for links whose two escape directions are
  parallel, where an L is geometrically impossible. Cheap to add on top of
  the trunk phase; last in the delivery order so it can be dropped.~~ Built
  and measured (commits `011ec36`, `610647d`), then reverted under ruling
  R21. The mechanism itself is correct — `router.z_paths` enumerates the
  three-segment polylines it was designed to enumerate — but on the fixture
  built to exercise the away-facing case (`no_hub_reversed`), the shortest
  geometrically clear candidate measured 101.60 mm against the 8-candidate
  set {73.66, 96.52, 101.60, 104.14, 114.30, 127.00, 170.18} mm, all over
  `MAX_LINK_LENGTH` (60.0 mm); the rest were blocked by a symbol body, a
  keepout, or the sheet edge. Routing around both of a link's keepouts costs
  at least ~96 mm by construction, so no crossbar rule and no cap below
  ~100 mm makes this case reachable — and the "Anti-goals" list above (a
  label beats a snaking wire past the cap) rules out raising the cap to
  fit it. The real limitation is upstream, in placement: `TextFlowPlacer`
  sorts items by descending cell area and ignores connectivity, which is why
  a link's pins end up facing away from each other in the first place.
  Connectivity-aware placement is the useful future work here — it is what
  would stop away-facing cases from arising at all — and once it exists,
  Z-paths become worth revisiting as the mitigation for whatever away-facing
  cases remain. The implementation is recoverable from `011ec36`.
- **A link wire crossing a group's label text.** A link trunk may run as
  close as `CLEARANCE` (1.27 mm) outside a keepout edge, and a group's
  keepout is only its `GroupLayout.bbox`. A group label sits at the end of a
  `LABEL_STUB` (2.54 mm) perpendicular off one of the group's wires, and its
  *text* then extends outward from that anchor -- so label glyphs can reach
  past the bbox into exactly the band a link trunk may use. Link routing
  seeds each group label's anchor *point* as an obstacle (`extra_points`),
  never its glyphs, so a link can in principle cross group label text, which
  the "Anti-goals" list rules out. Reachable by construction; not observed in
  any shipped fixture. The fix is to give each label anchor a text-sized
  rectangle rather than a point.
- Collapsing the three rotation implementations in this codebase into one
  (`local_wiring/geometry.py::_rotate`,
  `schematic/geometry_utils.py`, `symbol_geometry.py`). The first two
  disagree in sign for 90/270 degrees, which implies a latent synchronizer
  bug for rotated symbols. Pre-existing; out of scope here.

## Delivery order

1. Extract and generalise the router (`router.py`), no behaviour change.
2. Link detection (`find_links`), pure function.
3. Link routing (`escape`, `route_links`).
4. Sheet-level orchestration in `plan.py`.
5. Writer integration plus the new fixtures and end-to-end tests.
6. Relax the endpoint pin-count floor so two-pin components can be link
   endpoints; `no_hub` becomes wired.
7. Z-paths.

Every step leaves label mode unchanged and the connectivity oracle green.

## Calls made by the designer (not decided by the user)

- Links are detected from post-placement state, not from group inference.
- Exactly two pins on the sheet; three-plus-pin nets stay labelled.
- Both pins in the same item is out of scope by construction.
- Escape direction is the pin's outward direction only; no bends inside a
  keepout.
- Keepout for a standalone component is the union of its symbol rect and
  its reserved cell.
- Multi-unit components are keepouts with no pins given to the router.
- The link pass gets its own exception boundary.
- Hub-only endpoints first, relaxed in a later step.

## Left to the builder

- `MAX_ESCAPE` and `MAX_LINK_LENGTH` values (starting points suggested in
  the plan).
- Internal naming inside `router.py` after the extraction.
- Whether `_place_label` needs any change for link trunks.
