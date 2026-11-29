# Real KiCad bus support — design

Date: 2026-11-28
Status: draft, awaiting approval
Touches two repos: `kicad-sch-api` (local checkout, never published) and
circuit-synth.

## Intent

A circuit-synth `Bus` (and `DifferentialBus`) should come out of generation
as a bus a KiCad user recognises: a bus line, a 45° bus entry where each
member leaves it, a `D[0..7]` label on the bus and `D0` … `D7` labels on the
member wires. Two reasons, both assumed by the author and not contradicted by
the user:

- **Readability.** Today a bus is only label names. On screen it looks like
  scattered labels; the eye cannot follow `D[0..7]` from the sheet pin to
  the chip.
- **Fidelity.** `kicad-sch-api` drops `(bus …)` and `(bus_entry …)` on load,
  so any bus drawn by hand in KiCad is lost on a load/save cycle.

### Current state (measured 2026-11-28, KiCad 10.0.4, kicad-sch-api 0.5.6)

- A 4-bit `Bus("D", 4)` passed to a child sheet generates: top sheet — a
  `label "D[0..3]"` on the sheet pin `D[0..3]` plus `label "D0"`… on the
  resistor pins; child sheet — a free-floating `hierarchical_label
  "D[0..3]"` at (25.4, 15.24) plus `label "D0"`… on the pins. Zero `(bus)`,
  `(bus_entry)` or `(wire)` elements.
- KiCad treats this as a real bus: ERC 0 violations, netlist `/D0`…`/D3`
  each join the right pins. Renaming the bus to `Q[0..3]` splits the nets
  (8 ERC errors), so connectivity flows through bus membership, not a side
  path. Removing the top-level `D[0..3]` label makes ERC report
  "sheet pin not connected".
- `kicad-sch-api` 0.5.6 has `WireType.BUS`, a `BusEntry` dataclass and a
  `BusEntryCollection`, but `core/parser.py` dispatches only `wire`;
  `(bus …)`, `(bus_entry …)` and `(bus_alias …)` fall through and are
  dropped. `_wire_to_sexp` always writes `(wire …)`, even for
  `WireType.BUS`. Bus entries in `_data` are never serialised.
- KiCad 10 writes bus entries as `(bus_entry (at x y) (size dx dy) …)`.
  Bus aliases are no longer written into the `.kicad_sch`; they live in the
  project file (`schematic.bus_aliases` in `.kicad_pro`). The sheet parser
  still reads a legacy `(bus_alias …)` token.
- circuit-synth only emits bus syntax for buses that cross a sheet
  boundary (`bus_labels.buses_shared_with_parent`,
  `schematic_writer._add_bus_hierarchical_labels`). A bus used on a single
  sheet comes out as plain `D0`… labels.

## Goals

1. **kicad-sch-api round trip.** Load, save and reload a schematic containing
   `(bus …)`, `(bus_entry …)` and a legacy `(bus_alias …)`; every element
   survives with geometry, stroke and uuid intact. `WireType.BUS` wires are
   written as `(bus …)`. Public `Schematic.add_bus(points)` and
   `Schematic.add_bus_entry(position, size)` exist and are tested.
2. **Stage 1 — bus stub at the sheet boundary.** For every bus crossing a
   sheet boundary, on both sides:
   - parent: a bus line leaves the sheet pin `D[0..n]`, carrying the
     `D[0..n]` label, with one bus entry per member; each entry ends in a
     short wire carrying the member label `D0`, `D1`, …;
   - child: the hierarchical label `D[0..n]` sits on the end of a bus line
     (no longer free-floating), with the same entries and member labels.
   Component pins keep their existing member labels. ERC stays at 0
   violations and the netlist is unchanged.
3. **Stage 2 — route to the main component.** On each sheet, the component
   with the most member pins of a bus (the *bus hub*) gets the bus line
   extended to it. Entries whose member pins sit in a row on one side of
   that component are wired straight to the pin (wire from entry to pin,
   member label on that wire, no separate pin label). Members on other
   components keep stage 1 behaviour (entry + label at the stub, label at
   the pin).
4. **Single-sheet buses (user requirement).** A bus that stays on one sheet
   but links different groups of components gets a stub at each group that
   holds member pins: a bus line next to that group carrying the
   `D[0..n]` label, one entry per member that group uses, and the member
   label on each entry wire. The stubs connect to each other through the
   shared `D[0..n]` label, as KiCad connects same-named bus labels on a
   sheet. A *group* is a local-wiring group when `draw_wires=True`, and each
   component on its own otherwise. A bus whose members all sit in one group
   gets no stub (its members are wired or labelled inside the group as
   today). With stage 2, the stub at a group whose member pins form a row
   is wired straight to those pins, as in goal 3; other stubs keep labels
   at the pins.
5. **Group buses.** `DifferentialBus` (`{A_P A_N …}`) gets the same
   treatment. For buses with more than 4 members, a bus alias named after
   the bus (e.g. `ETH0_MDI`) is written to `.kicad_pro` and the label becomes
   `{ETH0_MDI}`, so labels stay short. Exact member net names are preserved.
6. **Verification on every stage.** `kicad-cli sch erc` reports 0 violations
   and `kicad-cli sch export netlist` gives the same nets as before the
   change, on the existing bus e2e tests and on new fixtures.

## Non-goals

- Converting a hand-drawn KiCad bus into a Python `Bus` in
  `kicad_to_python`. Loading must preserve it (goal 1); turning it into a
  `Bus` object is a follow-up.
- Buses in the update / regeneration (synchronizer) path beyond not losing
  them.
- Routing a bus to more than one component on a sheet. Second and further
  components use labels.
- Publishing: no PyPI release, no GitHub writes, for either repo.

## Anti-goals (would count as failure even if it works)

- Any change in netlist connectivity or net names compared to today.
- New ERC violations, or a bus line that crosses a component body or another
  wire without being visually distinct.
- Named group syntax `NAME{A B}`, because KiCad renames members to
  `NAME.A`, which would break exact `_P`/`_N` names.
- Working around kicad-sch-api in circuit-synth (raw S-expression
  injection). Missing support is added in kicad-sch-api.

## Constraints

- kicad-sch-api lives in a local checkout at
  `~/work/project_s/kicad-sch-api`, cloned read-only. circuit-synth uses it
  via `[tool.uv.sources] kicad-sch-api = { path = "../kicad-sch-api",
  editable = true }`. No version bumps or releases.
- Everything on the 1.27 mm grid; bus-entry size 2.54 × 2.54 mm (KiCad
  default), so the entry's wire end lands on the 2.54 mm pin grid.
- `layout_polish.polish_schematic_layout` shifts and bounds-checks wires,
  labels and junctions after placement. Bus lines and bus entries must be
  included in `_compute_content_bounds` and `_shift_schematic`, or they will
  drift away from the labels they carry.
- Stage 1 runs regardless of `draw_wires`, because the bus labels are
  already emitted today. Stage 2 runs only with `draw_wires=True`, because it
  reuses the local-wiring router and its collision model.
- Test-first, per CLAUDE.md; ERC + netlist via `kicad-cli` (10.x on PATH,
  `KICAD_SYMBOL_DIR` set from the nix store).

## Approaches considered

1. **Bus stub at the sheet boundary only.** Least work, almost no risk to
   layout, ERC stays clean. The bus only looks like a bus at the sheet edge;
   the link to the chip is still by name.
2. **Full routed bus.** Bus line from the sheet pin to every component with
   member pins, every entry wired to its pin. Looks most like a hand-drawn
   schematic, but needs a multi-target bus router next to `local_wiring`,
   with turns and collisions; fragile on busy sheets.
3. **Hybrid (chosen).** Stage 1 stub everywhere, then route the bus to the
   one component holding most members and wire entries straight to its pin
   row; everything else falls back to stage 1. Gives the real bus look where
   it matters with a safe fallback, and the stages ship independently.

The user chose 3.

## Design

### kicad-sch-api (local checkout)

- `core/parser.py`: dispatch `bus` → `_parse_wire` with `wire_type="bus"`,
  `bus_entry` → new `_parse_bus_entry` into `schematic_data["bus_entries"]`,
  legacy `bus_alias` → `schematic_data["bus_aliases"]` (read-only, for
  preservation).
- `parsers/elements/wire_parser.py`: `_wire_to_sexp` writes `bus` when
  `wire_type == "bus"`; new `_bus_entry_to_sexp`.
- Serialiser order follows KiCad's own file order (check against a file KiCad
  saved: bus entries and buses sit with wires and junctions).
- `Schematic.add_bus(points, stroke_width=0)` and
  `Schematic.add_bus_entry(position, size=(2.54, 2.54))`, backed by the
  existing `WireCollection` / `BusEntryCollection`, so `schematic.wires` and
  `schematic.bus_entries` reflect them and `save()` writes them.
- Tests: round trip of a KiCad-saved fixture with bus + entries; byte-level
  or structural equality after load/save; `add_*` APIs; ERC of a generated
  file with `kicad-cli`.

### circuit-synth

New module `kicad/sch_gen/bus_drawing.py` (pure geometry, unit-testable),
called from `schematic_writer.generate_s_expr` after sheets are placed
(stage 1 needs sheet-pin positions) and before `layout_polish`.

- **Input:** sheet-pin or hierarchical-label anchor + side, the bus
  (`BusRef`), member names in order, and (stage 2) the hub's member pin
  positions from the local-wiring layout.
- **Stage 1 geometry:** bus line leaves the anchor perpendicular to the
  sheet edge, runs parallel to it for `width` × 2.54 mm; one entry per
  member every 2.54 mm; each entry's free end gets a 2.54 mm wire and the
  member label. The `D[0..n]` label sits on the first segment of the bus
  line. The child's hierarchical label moves onto the end of its bus line.
- **Stage 2 geometry:** if the hub's member pins are collinear on one side
  at 2.54 mm pitch, extend the bus line to run parallel to that pin row at a
  fixed offset (e.g. 5.08 mm beyond the pin ends and their labels), entries
  facing the pins, wire from entry to pin. The hub's member pins are marked
  wired so `_add_pin_level_net_labels` skips them. If the row test fails or
  the path collides (local-wiring `Router` collision model), stay at
  stage 1.
- **Aliases:** written into `.kicad_pro` under `schematic.bus_aliases` by the
  project file generator (`main_generator.py` / `modern_generator.py`),
  only for group buses with more than 4 members.
- **Polish:** `layout_polish` shifts and bounds-checks `wires` with
  `wire_type == "bus"` and `bus_entries`.

## Calls made by the author (check these)

- **Entries only where they lead somewhere.** On a sheet, a bus entry and
  member label are drawn only for members that have a pin on that sheet.
  (Revised during Task 5: an entry for a member that only passes through to
  a further child sheet leaves its member label without a pin, which KiCad
  10.0.4 ERC reports as `label_dangling`; the member still connects through
  the bus label, so ERC 0 wins.) A sheet that only passes a bus
  between two children (the "siblings" case in
  `tests/e2e/test_bus_generation.py`) gets a bus stub with the `D[0..n]`
  label at each sheet pin and no entries, so no member label dangles.
- **Single-sheet stubs are stage 1.** Goal 4's stubs run with or without
  `draw_wires`; without it, every component holding member pins counts as
  its own group. Only the straight-to-pin wiring of goal 4 needs stage 2.
- **Where a group's stub goes.** Beside the side of the group where most of
  its member pins are, outside the group's keepout, so it never crosses the
  group's wires or labels.
- **No double entries.** When a sheet has group stubs (goal 4), its
  boundary stubs (goal 2) are drawn bare (bus line + `D[0..n]` label), so
  each member gets its entry at the group that uses it, not twice.
- **Bus hub ties** are broken by the lowest reference (`U1` before `U2`).
  Multi-unit symbols, already excluded from local-wiring groups, are not
  bus hubs; their members stay at stage 1.
- **Aliases are verified before they are used.** If `kicad-cli` 10.0.4 does
  not resolve an alias read from `.kicad_pro` during ERC/netlist export,
  aliases are dropped and the full `{A_P A_N …}` label stays.
  (Verified during Task 8: with `"schematic": {"bus_aliases": {"ETH0_MDI":
  ["ETH0_MDI0_P", …]}}` in `.kicad_pro` and every label reading
  `{ETH0_MDI}`, kicad-cli 10.0.4 ERC reports 0 violations and the netlist
  equals the full-label one; without the entry ERC reports 48 violations
  (`net_not_bus_member`, `isolated_pin_label`). Group buses with more than
  4 members use the alias, named after the bus; a name shared by two group
  buses with different members gets no alias.)
- **Golden files change.** Schematic goldens that contain buses will change
  (new bus elements); they are regenerated once the stage passes ERC and the
  netlist comparison. Netlist goldens must not change.

## Left to the builder

- Exact offsets and label positions, as long as everything is on the grid,
  inside the frame, and ERC is clean.
- How stage 2 shares the local-wiring router and its keepouts.
- Whether to keep `_add_bus_hierarchical_labels` and extend it or replace
  it with the new module.
- Fixture choice for the stage 2 test (a small MCU-like symbol with a row of
  data pins on one side is enough).
- Whether the alias threshold of 4 members is right after seeing real
  label lengths; adjust and note it.
