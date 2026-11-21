# Sheet-scope link wiring — known follow-ups

Date: 2026-11-20
Status: recorded at the end of the implementation of
`2026-11-18-sheet-link-wiring-design.md`

Every item here was raised by a code review during that work, triaged, and
deliberately **not** fixed. Each says why. Nothing here is a known defect in
shipped behaviour: the connectivity oracle (`kicad-cli sch export netlist`,
compared against the Python circuit) passes for all 12 fixtures in both modes,
and `kicad-cli sch erc` reports no more errors in wire mode than label mode.

## The one that matters

**Rebuild the two endpoint items' keepouts with the linked pins' labels
suppressed.** This is the difference between a feature that fires on real
boards and one that mostly does not.

An item's keepout comes from `symbol_rect(..., include_properties=True)`, sized
for every connected pin's net-name label — *including* the label of the very pin
being wired, which is suppressed precisely because it is being wired. So the
escape distance a pin needs grows with its net name, against a fixed
`MAX_ESCAPE = 10.16 mm`:

| net name length | 1 | 2 | 3 | 4 | **5** | **6** | 8 | 12 | 21 |
|---|---|---|---|---|---|---|---|---|---|
| `Device:D`, `AMS1117`, `LM317` side pins | 3.81 | 5.08 | 6.35 | 8.89 | 10.16 | 11.43 | 15.24 | 21.59 | 36.83 |
| `Conn_01x04` | 5.08 | 5.08 | 5.08 | 7.62 | 8.89 | 10.16 | 13.97 | 20.32 | 35.56 |

The cliff is at five characters (six for the connector), and **both** endpoints
must clear it. `MID`, `SIG`, `VOUT`, `SDA`, `SWDIO` route; `nRESET`, `CLKOUT`,
`SPI_CLK`, `USB_DP` and most real rail names do not.

Suppressing the linked pin's own label drops the horizontal budget to about
3.81 mm regardless of name length, against a vertical floor of 16.51 mm — a
clean separation the existing `MAX_ESCAPE` already enforces, and it makes the
vertical-pin exclusion principled rather than incidental (a vertically-drawn
symbol's pins point into its own Reference/Value text, which is never
suppressed).

Two cautions. The pipeline has to become detect → rebuild endpoint keepouts →
route, because the links are not known when the keepouts are first built. And
`symbol_rect` returns a *single* rectangle sized by the longest label on each
side, so suppressing one pin's label does not always free only that pin's band —
this needs its own small design, not a one-line edit.

Raising `MAX_ESCAPE` instead does **not** work: the worst horizontal case
(36.83 mm) exceeds the best vertical case (16.51 mm), so a larger cap starts
routing wires through property text before it finishes covering long-named
horizontal pins.

## Placement ordering decides whether a link routes at all

`TextFlowPlacer` sorts placement items by descending cell area and ignores
connectivity entirely, and a cell's width grows with its longest net name. So
which side of the gap each item lands on is decided by bbox area. When that puts
both of a link's pins facing *away* from the gap, no one-bend path fits and the
link falls back to a label.

Measured instances during implementation: 121.92 mm for two regulator fixtures,
66.04 mm for a two-diode fixture. Three of the four routable fixtures needed
their component declaration order or their net-name lengths engineered to route.

Three-segment "Z" paths that route *around* an item were built and reverted
(recoverable at commit `011ec36`): the shortest geometrically clear one measured
101.60 mm, and going around both keepouts costs at least ~96 mm by construction,
which the design's anti-goal ("a link wire snaking across the sheet; past a
length cap a label is better") forbids. The real fix is connectivity-aware
placement — an explicit non-goal of that project — at which point Z-paths become
worth revisiting.

## Code-quality follow-ups

- **`links.escape` reaches through the router for placement data**
  (`router.pin_point`, `router.placed`, `router.lib`). `Router` stores `placed`
  and `lib` solely so `escape` can reach them, which is the one place a caller's
  needs distorted the extracted abstraction. Passing
  `(point, rotation, lib_pin)` would keep `Router` about collisions only.
  Deliberately not done during the implementation: reshaping that signature
  touches the shared abstraction on the one code path where a defect shorts two
  nets. Note also the asymmetry on those lines — `router.placed.get(...)` is
  guarded while `router.lib[pin.ref]` is a bare index (safe today, since every
  `placed` key was indexed out of `lib` in `__init__`).
- **Each link is emitted as three collinear segments** sharing endpoints
  (`pin→escape`, `escape→escape`, `escape→pin`) rather than one merged wire.
  Electrically identical — KiCad joins collinear touching wires — but noisier in
  the file. Merging is a behavioural change and needs its own tests.
- **`tests/unit/kicad/local_wiring/local_wiring_cases.py` is 585 lines**,
  holding group fixtures, link fixtures, shared geometry predicates and two
  independent soundness assertions. Not a second implementation (the assertions
  are independent re-derivations, which is the right shape), but splitting the
  link builders and `assert_links_are_electrically_sound` into their own module
  would help.
- **`schematic_writer.py` reuses the name `routed`** in the `_add_local_wiring`
  summary block, where an enclosing loop bound the same name to a
  `RoutedGroup`. Legal and harmless today; a readability hazard for future edits.
- **`test_link_does_not_cross_a_sheet_symbol` cannot trigger under its
  fixture** — the child sheet is always the smallest placement item, so
  text-flow always places it last and it never lands between two groups. The
  property is actually covered by
  `test_links.py::test_link_blocked_by_an_item_in_between_falls_back` and
  `test_child_sheet_becomes_a_link_keepout`. Worth a cross-reference in its
  docstring so a future reader does not mistake it for the coverage.
- **Two test fixtures depend on placement order** that is itself a function of
  net-name length (`no_hub_horizontal` relies on a sort *tie* preserving
  declaration order). Both document the dependency at length, and breakage is
  loud — a changed ordering makes the link fall back to a label, which fails the
  fixture's "no label for this net" assertion. A sturdier construction would
  make the cells deliberately unequal but order-correct.

## Pre-existing issues found while doing this work

Neither was introduced here and neither was fixed.

- **Every net touching a `Regulator_Linear` symbol gets one duplicate
  hierarchical label** at the regulator's own pin. Visible in goldens committed
  before this work: `divider_feedback`'s `ADJ` has 3 pins but 4 labels and
  `VOUT` 2 pins but 3; `ldo_decoupling`'s `VIN` has 2 pins but 3. Connectivity is
  unaffected, since KiCad merges same-name labels at a point — which is why no
  test caught it — but a user sees two labels drawn on top of each other.
- **`tests/generation/*` is skipped wholesale when `kicad-cli` is absent**
  (`pytestmark`). The connectivity guarantee this feature leans on hardest
  therefore disappears on a host without KiCad. `tests/generation/test_link_fail_closed.py`
  was deliberately written without the `kicad-cli` helpers so that at least the
  keepout-completeness guard survives such a host.
- **`ruff` is not installed in this project environment**, so that gate — one of
  the three CLAUDE.md names — has never run here. `black` and `isort` are
  available via `uv run` and are clean.
