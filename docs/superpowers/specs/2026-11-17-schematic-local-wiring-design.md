# Local wiring for generated schematics — design

Date: 2026-11-17
Status: draft, awaiting approval

## Intent

Generated schematics today connect every non-power pin with a net label
(hierarchical labels, see below) and every power pin with a power symbol.
No `(wire ...)` element is ever emitted. With every connection a label,
following a signal means matching label names across the sheet by eye,
which makes the output hard to read.

Goal: inside small functional groups — typically one IC or connector plus
the passives hanging off its pins — draw real wires so signals can be
followed visually. Connections between groups and between sheets stay
labels; those are "look elsewhere" jumps anyway.

Typical user sheets contain a handful of parts, usually one such group.

Background on why no existing wire code is reused:
`WIRE_DRAWING_NOT_FUNCTIONAL.md` in the repo root.

## Goals

- Fresh generation (`Circuit.generate_kicad_project()` on an output
  directory with no existing project) draws wires for signal connections
  inside inferred groups.
- Parts of a group are placed so these wires are short and mostly
  straight: a two-pin part sits in line with the hub pin it connects to.
- Any connection that cannot be wired cleanly falls back to exactly what
  is generated today (a label at the pin). Output is never less correct or
  less readable than today.
- The generated schematic is automatically verified to be electrically
  identical to the Python circuit.

## Non-goals (this project)

- Re-generation / update of an existing project. The synchronizer path
  (`main_generator.py:427`, `_update_existing_project`) is untouched and
  emits no wires.
- Wires between groups, or across sheets.
- User-declared groups (e.g. a `with group(...)` API). Groups are inferred
  only. A declaration API may come later as an override.
- Wires on power nets. Power nets keep power symbols at each pin, exactly
  as today (`_add_power_symbol`).
- A general-purpose obstacle-avoiding router (e.g. grid A*). See
  Approaches.
- Fixing or reusing `ProjectGenerator`, `WireManager`,
  `ConnectionUpdater`, `WireRouter`, `ModernKiCadGenerator`.

## Anti-goals (failure even if it technically works)

- Any electrical difference from the Python circuit (missing connection,
  accidental short). The classic causes with wires: a wire endpoint or
  segment landing on another net's pin end, a T onto an unrelated wire,
  collinear overlap of two nets' wires.
- Long wires snaking across the sheet. A label beats that; long routes
  must fall back to labels.
- Wires passing through a symbol body or overlapping symbol/label text.
- Noticeable slowdown on handful-of-parts sheets.

## Success criteria

1. Connectivity check: for every generated sheet, the set of pins
   connected together in the `.kicad_sch` equals the Python circuit's
   nets — no missing connections, no extra ones. Implemented as a test
   helper that runs `kicad-cli sch export netlist` (KiCad 10.0.4 here;
   default `kicadsexpr` format, or `--format kicadxml`) on the generated
   root schematic and compares KiCad's pin partition with the Python
   circuit, applied to fixture circuits in both modes. KiCad is the
   authority on connectivity; tests using it are skipped when `kicad-cli`
   is not on `PATH`.
2. KiCad ERC (`kicad-cli sch erc`, available in this environment; see
   `tests/test_erc.py`) reports no new errors in wiring mode compared to
   label mode for the same circuit.
3. On the fixture circuits, every signal connection between a hub pin and
   a directly attached two-pin part is a wire (not a label), except
   satellites demoted by the collision rule (section 2). Demotion is
   acceptable; the adjacent-pins fixture asserts no overlaps and correct
   connectivity, and that at least the non-colliding satellites are wired.
   A stagger that always succeeds for N neighbouring pins is not required.

## Approaches considered

**A. Pin-aligned placement, minimal routing (chosen).**
Place each two-pin part in line with the hub pin it connects to, rotated
so its own pin faces the hub pin, at a fixed stub distance. The wire is
one straight segment. Chains (part connected to another part's free pin)
extend along the same line. Remaining in-group connections get a tiny
router: try 0–2 orthogonal bends, accept only if collision-free; else
label. Chosen because, for an IC plus a few passives, good placement does
most of the work; it yields hand-drawn-looking schematics; little routing
means few chances for accidental shorts; and it ships incrementally.
Trade-off: needs pattern rules (pin direction, rotation); unusual groups
get more labels (never worse than today).

**B. Group-aware loose placement + general grid router in
kicad-sch-api.** Handles any arrangement and is reusable upstream, but is
much more work across two repos, wire tidiness still depends on placement
(the hard part), and general routers produce correct but unnatural wiring.
Not chosen. If the minimal router in A ever needs to grow into a general
one, it moves to kicad-sch-api per CLAUDE.md's upstream rule.

**Dropped:** external layout engines (ELK / netlistsvg) — Java/Node
dependency, no knowledge of KiCad symbols or pin geometry.

## How it works today (relevant parts)

All in `src/circuit_synth/kicad/sch_gen/schematic_writer.py`,
`SchematicWriter.generate_s_expr()` (`:408`), per sheet:

1. `_add_components()` — adds symbols.
2. `_place_components()` (`:791`) — computes each component's bounding box
   via `SymbolBoundingBoxCalculator.calculate_bounding_box(lib_data,
   include_properties=True, pin_net_map=...)` (sized for the real label
   text on each pin), then packs all boxes (and child sheet boxes) with
   `place_with_text_flow(component_bboxes, spacing=15.0)`
   (`kicad/schematic/text_flow_placement.py`, snaps to 2.54 mm). It
   ignores connectivity entirely.
3. `_add_pin_level_net_labels()` (`:1335`) — for every net connection:
   computes the global pin position (pin x, −y, rotated by component
   rotation, offset by component position; `:1417–1443`); power nets get a
   power symbol at the pin, all other nets get a label at the pin.
   `_is_net_hierarchical()` (`:1084`) currently returns `True`
   unconditionally ("TEMPORARY"), so every non-power label is
   hierarchical. Labels are appended directly to `self.schematic._data`.
4. Sheets, ComponentUnits (debug bboxes only), annotations, lib_symbols.

## Design

### Mode switch

New keyword argument on `Circuit.generate_kicad_project()`, threaded down
to `SchematicWriter`: `draw_wires: bool = False`. Default off for this
project; label mode output must be byte-for-byte unchanged when off.
Flipping the default to on is a later, separate decision once proven.
Ignored (no effect) on the update/synchronizer path.

### 1. Group inference

Per sheet, from the circuit's nets:

- **Hub:** a component with 3 or more pins (ICs, connectors, regulators,
  transistors count). Each hub seeds one group.
- **Satellite:** a component with exactly 2 pins (R, C, L, D, LED,
  ferrite, ...).
- A satellite joins the hub with which it shares the most **signal**
  (non-power) nets; if none, the most power nets (this places decoupling
  caps next to their IC); ties → hub with the lower reference, for
  determinism.
- A satellite not sharing any net with a hub but sharing a signal net with
  a satellite already in a group joins that group as a **chain** member
  (transitively, breadth-first).
- Everything else (no hub on the sheet, satellites with no path to a hub,
  multi-unit components, components without symbol pin data) is
  **ungrouped** and handled exactly as today.

### 2. Group-internal placement

Positions are relative to the hub, computed before text-flow placement:

- For each satellite attached by a signal net to hub pin P: place it
  outward from P along P's direction (pin orientation combined with hub
  rotation), rotated so the satellite's axis is parallel to that
  direction and the connected pin faces P. Stub length: a fixed short
  distance (builder's call, on the 1.27 mm grid, e.g. 2.54–5.08 mm of
  wire).
- Decoupling-style satellites (both pins on power nets) are placed beside
  the hub's pin carrying the matching power net, with power symbols on
  both pins as today — no wires (power nets are out of scope).
- Chain members continue in line from the free pin of the satellite they
  attach to.
- Adjacent hub pins are 2.54 mm apart, less than a passive's width plus
  its reference/value text. Satellites on neighbouring pins must not
  collide: the builder chooses the mechanism (e.g. staggering stub
  lengths); any satellite that cannot be placed without overlap is
  demoted to ungrouped.
- All positions snap so that pin endpoints land on the 1.27 mm grid.

The group's overall bounding box (hub + satellites + their remaining
labels/power symbols + property text) becomes **one item** passed to
`place_with_text_flow()` in place of the individual component boxes. The
whole group is then translated to the position text-flow gives it.
Ungrouped components and sheets are packed as today.

### 3. Wire drawing

After placement, for each group:

- Each hub-pin → satellite-pin connection on a signal net: one straight
  wire between the two pin endpoints.
- Chain links: one straight wire between the two satellite pin ends.
- Nets with three or more pins inside the group (e.g. a divider's
  midpoint: hub FB pin + two resistors): the first connection is wired as
  above; each further pin is connected to the nearest point on the net's
  existing wires with 0–2 orthogonal bends, adding a junction where it
  lands mid-segment.
- Every candidate segment is collision-checked before being added: it
  must not touch any other net's pin endpoint or wire, must not run
  collinear-overlapping any wire, and must not cross a symbol body. On
  failure, that pin falls back to a label (step 4) instead.
- Wires and junctions are added to the schematic in the same way labels
  are today (builder verifies which kicad-sch-api path — `add_wire` /
  `_data["wires"]` / `_data["junctions"]` — survives `save()`).

### 4. Labels in wiring mode

- Pins of ungrouped components, and fallback pins: unchanged — label (or
  power symbol) at the pin.
- A net whose pins inside a group are all wired, and which has no other
  pins anywhere else on the sheet and does not leave the sheet, gets **no
  label** — the wire is the connection. (Requires a real
  local-vs-hierarchical check in wiring mode; see below.)
- A wired net that also connects elsewhere (other pins on the sheet, the
  parent sheet, or child sheets) keeps **exactly one** label, attached to
  its wiring so it does not overlap the wire (e.g. on a short
  perpendicular stub). Its type follows the hierarchy check.
- Hierarchy check: in wiring mode, and **only for wired nets**, use a real
  "does this net leave the sheet" test instead of `_is_net_hierarchical()`'s
  unconditional `True`. It must agree exactly with how sheet pins are
  chosen, so it reuses `sheet_interface.shared_net_names` (name-based,
  parent plus siblings) rather than the commented-out object-identity
  logic in `_is_net_hierarchical()` — if the two disagreed, a child sheet
  could get a local label where its parent has a sheet pin, silently
  breaking the connection. Labels on non-wired nets (ungrouped and
  fallback pins) keep today's behaviour in both modes, so a sheet with no
  hub produces output identical to label mode, and a test asserts that.

### 5. Verification

- New test helper: generate a project, export its netlist with
  `kicad-cli sch export netlist`, parse it, and assert the pin partition
  equals the Python circuit's nets (power nets included, via power
  symbols; net *names* may differ, the grouping of pins must not). Run it
  first against **label mode** to prove the helper on today's output,
  then against wiring mode. Skipped when `kicad-cli` is unavailable.
- kicad-sch-api's `ConnectivityAnalyzer` is not used: in 0.5.6 it builds
  nets only from wires, ignores labels/power symbols placed directly on
  pins, merges only local labels, and has global labels as a `TODO`, so
  it finds no nets on today's output. Fixing it upstream is worthwhile
  but separate from this project.
- Fixture circuits (small, deterministic): IC with decoupling caps;
  IC with pull-up and series resistor; resistor divider into an IC
  feedback pin (3-pin net + junction); passives on adjacent hub pins
  (collision/stagger); a two-sheet hierarchy where a wired net is shared
  with the parent; a sheet with no hub (everything ungrouped).
- ERC comparison via `kicad-cli sch erc` for each fixture: wiring mode
  adds no new errors relative to label mode.
- Regression: with `draw_wires=False`, existing generation tests stay
  green and output is unchanged.

## Code location

New package `src/circuit_synth/kicad/sch_gen/local_wiring/` (builder may
rename/split), roughly: group inference, group placement, wire/junction
emission with collision checks. `SchematicWriter` calls into it from
`_place_components()` and `_add_pin_level_net_labels()` only when
`draw_wires` is on. The pin-position math at `schematic_writer.py:1417–1443`
should be extracted into one shared helper rather than duplicated.

## Suggested delivery order

1. Connectivity-check test helper (kicad-cli netlist), proven on label
   mode.
2. `draw_wires` flag plumbing (no behaviour change yet).
3. Group inference (pure function, unit-tested).
4. Group placement for direct hub–satellite stubs + straight wires +
   group bbox into text-flow.
5. Labels in wiring mode (no-label internal nets, single label for shared
   nets, real hierarchy check).
6. Collision handling between neighbouring satellites, fallback to labels.
7. Chains and multi-pin nets with junctions.
8. ERC comparison on all fixtures.

Each step leaves `draw_wires=False` output unchanged and the connectivity
check green.

## Calls made by the designer (not decided by the user)

- `draw_wires` parameter name and default `False` for now.
- Hub = 3+ pins; satellite = exactly 2 pins; 3-pin parts are hubs.
- Satellite assignment rule (most shared signal nets, then power nets,
  then lowest reference).
- Decoupling caps placed beside the matching power pin, no wires.
- Purely internal wired nets get no label; shared wired nets get one.
- Real hierarchy check enabled in wiring mode only, for wired nets only,
  reusing `sheet_interface.shared_net_names`.
- Satellites that collide may be demoted to labels even on fixtures.
- Multi-unit components are ungrouped in this project.

## Left to the builder

- Stub length and stagger mechanism for neighbouring satellites.
- Exact placement of the single label on a wired net.
- Internal module structure and names.
- Which kicad-sch-api API path is used to emit wires/junctions.
