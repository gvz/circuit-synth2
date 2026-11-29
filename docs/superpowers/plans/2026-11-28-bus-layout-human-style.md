# Human-Style Bus Layout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Generated buses look like hand-drawn KiCad buses: one compact comb per bus per sheet, at the chip's pins where possible, and real bus lines between sheet pins on the parent.

**Architecture:** Rework the existing planner in `schematic_writer.py` (`_add_bus_drawings` and friends) and the pure geometry in `bus_drawing.py`. Remove same-sheet group stubs; relax the pin-row test; make stubs compact; put bus sheet pins on the edge facing their partner; join sheet pins with `route_bus`. A new test helper checks the shape rules measured on the human corpus.

**Tech Stack:** Python 3, pytest, kicad-sch-api (local editable checkout), kicad-cli 10.0.4.

**Spec:** `docs/superpowers/specs/2026-11-28-bus-layout-human-style-design.md` (builds on `2026-11-28-bus-support-design.md`).

## Global Constraints

- Every test run: `export KICAD_SYMBOL_DIR=$(find /nix/store -maxdepth 4 -type d -path "*share/kicad/symbols" | head -1)`.
- 1.27 mm grid; entries 2.54 × 2.54 mm; `(bus ...)` segments are 2-point only.
- On every bus e2e design: `kicad-cli sch erc` 0 violations and netlist equal to the `bus_drawing.ENABLED=False` baseline (existing `_both` / `_kicad_check` helpers in `tests/e2e/test_bus_drawing_e2e.py`).
- Bus-free designs: generated output unchanged.
- Comb at the pins and routed parent joins only with `draw_wires=True`; facing sheet pins and compact combs in both modes.
- No kicad-sch-api change. No PyPI release, no GitHub writes (no push, PR, issue). Local commits only.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

- A hub with only one member pin on its best side: no row, whole bus goes to the breakout comb, no crash (test in Task 4).
- A bus whose partner sheets lie on both sides of a sheet: its pin stays on the right edge (test in Task 5).
- A row member pin already wired by local wiring (no pin label): row refused, breakout used, netlist unchanged (existing check in `_try_bus_row`, kept; test in Task 4).
- One of three sheet pins cannot be routed: it gets stub + label and the routed net carries the same label, so KiCad still joins them (test in Task 6, fake router).
- Bus-free hierarchical design: all sheet pins stay on the right edge exactly as before (test in Task 5).

---

### Task 1: Bus shape checker (test helper)

**Files:**
- Create: `tests/e2e/bus_shape.py`
- Test: `tests/unit/kicad/test_bus_shape_helper.py`

**Interfaces:**
- Produces: `bus_shape_problems(sch_text: str) -> List[str]`, one message per broken rule, empty when clean. Later tasks assert `bus_shape_problems(text) == []` on generated sheets.

Rules (spec "Testing"), on bus nets = bus segments joined at shared points or T-contacts:
1. A free end (point used by one segment only, not touching another segment's interior) must carry an entry start, a hierarchical label, a sheet pin, or a local label. (Catches trunk overshoot and dead leads.)
2. Each bus net has at least two *ends* from: entries (each counts), hierarchical labels, sheet pins, and local bus labels whose text also appears on another bus net of the sheet.
3. All entries whose start lies on the same bus segment have the same `size` signs.
4. A bus segment ending at a hierarchical label is at most 5.08 mm long, unless an entry starts on it.

- [ ] **Step 1: Write failing tests** with hand-written minimal `.kicad_sch` snippets (only `bus`, `bus_entry`, `label`, `hierarchical_label`, `sheet`/`pin` tokens):
  - `test_clean_comb_has_no_problems`: hier label at (10,10); bus (10,10)-(12.54,10) and (12.54,10)-(12.54,15.24); entries at (12.54,12.7) and (12.54,15.24) size (2.54,2.54) → `[]`.
  - `test_overshoot_is_reported`: same, trunk to (12.54,17.78) → one problem mentioning `free end`.
  - `test_dead_lead_is_reported`: hier label + single 15.24 mm bus, nothing else → problems for rule 2 and rule 4.
  - `test_label_join_counts_as_end`: two separate bare stubs, each sheet pin + local label `{X}` → `[]`.
  - `test_mixed_entry_directions_reported`: two entries on one segment, sizes (2.54,2.54) and (-2.54,2.54) → rule 3 problem.
- [ ] **Step 2:** `pytest tests/unit/kicad/test_bus_shape_helper.py -v` → FAIL (module missing).
- [ ] **Step 3:** Implement with `sexpdata` (already a dependency), tolerance 0.01 mm.
- [ ] **Step 4:** Same command → PASS.
- [ ] **Step 5:** Commit `test: Add bus shape checker`.

### Task 2: Drop same-sheet group stubs

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/bus_drawing.py` (delete `bus_groups`, `stub_side`, `run_order`, `stub_beside` and private helpers only they use)
- Modify: `src/circuit_synth/kicad/sch_gen/schematic_writer.py` (`_add_bus_drawings`, `_add_group_bus_stubs` deleted, `_bus_group_plan` deleted, `_plan_bus_rows` loses the group candidates, `_add_subcircuit_sheets` and `_add_child_bus_stubs` lose `grouped_buses` / `grouped`)
- Test: `tests/e2e/test_bus_drawing_e2e.py`, `tests/unit/kicad/test_bus_drawing.py`

**Interfaces:**
- Produces: `_plan_bus_rows(self) -> Tuple[List[Tuple[str, FrozenSet[str], BusDrawing]], Dict[str, BusDrawing]]` (no `plan` argument); candidates are only the hub of each bus that crosses a sheet boundary here. `_add_child_bus_stubs(self, row_members, hub_rows, pending)`.

- [ ] **Step 1: Rewrite tests.**
  - Replace `test_single_sheet_bus_gets_group_stubs` with `test_single_sheet_bus_draws_no_bus` (fixture `_two_connectors`): drawn sheet has `_count(sch, "(bus ") == 0` and `_count(sch, "(bus_entry") == 0`; ERC 0; netlist equal to baseline.
  - Delete `test_group_stubs_with_draw_wires` and `test_single_sheet_rows_wired` (behaviour removed); keep `test_single_group_bus_gets_no_stub`.
  - Delete unit tests for removed functions: `test_bus_groups_*`, `test_stub_side_*`, `test_stub_beside_*`, `test_group_stub_entries_follow_pin_order`.
- [ ] **Step 2:** `pytest tests/e2e/test_bus_drawing_e2e.py -k single_sheet -v` → FAIL (buses still drawn).
- [ ] **Step 3:** Remove the code listed above. A bus that crosses no sheet boundary on a sheet gets no drawing; its members keep their pin labels.
- [ ] **Step 4:** `pytest tests/unit/kicad/test_bus_drawing.py tests/e2e/test_bus_drawing_e2e.py tests/e2e/test_bus_generation.py tests/e2e/test_differential_pair_generation.py -v` → PASS (`test_sibling_only_bus_gets_bare_stubs` still passes; it changes in Task 6).
- [ ] **Step 5:** Commit `refactor: Drop same-sheet bus group stubs`.

### Task 3: Compact stubs

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/bus_drawing.py` (`stub`, `stub_left_of`)
- Test: `tests/unit/kicad/test_bus_drawing.py`, `tests/e2e/test_bus_drawing_e2e.py`

**Interfaces:**
- Produces: `stub(...)` unchanged signature; the run ends at the last entry start (`n * 2.54` mm from C, not `(n + 1) * 2.54`). `stub_left_of(right_x, top_y, bus_label, members, lead=2.54)`: default lead is now one pitch (the hierarchical label's text is outside the bus).

- [ ] **Step 1: Tests.**
  - `test_stub_run_ends_at_last_entry`: `stub((0,0),(1,0),"D[0..2]",["D0","D1","D2"])` → second bus segment ends at the last entry's `(at_x, at_y)`.
  - `test_stub_left_of_lead_is_one_pitch`: drawing from `stub_left_of(100, 10, "{ADC}", ["A","B"])` has first segment length 2.54.
  - In `test_hierarchical_bus_is_drawn` add `assert bus_shape_problems(child_sch_text) == []` for the child sheet.
- [ ] **Step 2:** Run those tests → FAIL.
- [ ] **Step 3:** Change `stub` run length and `stub_left_of` default lead. Fix any existing unit test that pinned the old run length (`test_stub_entries_touch_bus_and_wires`, bbox tests) to the new geometry, not the reverse.
- [ ] **Step 4:** Unit + bus e2e suites (Task 2 Step 4 command) → PASS.
- [ ] **Step 5:** Commit `fix: Make bus stubs compact`.

### Task 4: Pin rows with gaps, row side, breakout on the row's net, hierarchical label at the row

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/bus_drawing.py` (`pin_row`, `row_offset`, new `best_side`, new `breakout_on_lead`)
- Modify: `src/circuit_synth/kicad/sch_gen/schematic_writer.py` (`_plan_bus_rows`, `_try_bus_row`, `_add_child_bus_stubs`)
- Test: `tests/unit/kicad/test_bus_drawing.py`, `tests/e2e/test_bus_drawing_e2e.py`

**Interfaces:**
- Consumes: `RowPin = Tuple[str, float, float, Tuple[int, int]]` (net, x, y, outward).
- Produces:
  - `pin_row(pins: Sequence[RowPin]) -> bool`: ≥2 pins, one outward direction, one line across it, consecutive spacing a positive multiple of 2.54 mm (gaps allowed).
  - `row_offset(members: Sequence[str], skipped: Sequence[str] = ()) -> float`: as now, widest over members **and** `skipped` (labels of non-member pins between the first and last row pin).
  - `best_side(pins: Sequence[RowPin]) -> List[RowPin]`: the pins of the outward direction holding most pins; ties in order right `(1,0)`, left `(-1,0)`, down `(0,1)`, up `(0,-1)`.
  - `breakout_on_lead(drawing: BusDrawing, members: Sequence[str]) -> BusDrawing`: lengthens the lead past `anchor` by `len(members) * 2.54 + 2.54` mm in the lead's direction, adds one entry per member at 2.54 mm pitch on that extension (all on one side, member wire 2.54 mm, member label at its end), moves `anchor` to the new lead end. With no members returns `drawing` unchanged.

Behaviour in `_try_bus_row` / `_plan_bus_rows`: the hub's member pins go through `best_side`; that side is tried as a row; skipped labels are the pin-label texts of the hub's other pins on that side lying strictly between the first and last row pin. Members with a pin on the sheet but not in the row (other side, other component) are returned so the caller can add them via `breakout_on_lead`; their pins keep their pin labels.

In `_add_child_bus_stubs`, for a bus with a hub row: no separate stub; the row drawing (with breakout) is written with `hierarchical=True`, so the hierarchical label sits at its anchor. Without a hub row: `stub_left_of` as now. Parent-side use of rows is Task 6.

- [ ] **Step 1: Unit tests.**
  - `test_pin_row_accepts_gap`: pins at y 0, 2.54, 5.08, 10.16 (same x, outward (1,0)) → True.
  - `test_pin_row_rejects_off_pitch_gap`: y 0, 3.81 → False; mixed outward → False; single pin → False.
  - `test_row_offset_counts_skipped_labels`: `row_offset(["A"], ["VERY_LONG_NAME"]) > row_offset(["A"])`.
  - `test_best_side_majority_and_tie`: 2 right + 1 left → right pins; 1 right + 1 left → right.
  - `test_breakout_on_lead_entries_on_lead`: every new entry start lies on a bus segment of the result; anchor is the far end of the lead; `bus_shape_problems` on a rendered snippet not needed here.
- [ ] **Step 2: E2E tests** (new fixtures in `tests/e2e/test_bus_drawing_e2e.py`, `draw_wires=True`):
  - `test_hub_row_with_gap_is_wired`: child with `Connector_Generic:Conn_01x08` (`J1`), bus `D` width 3 on pins 1, 2, 4; pin 3 on a net `X` shared with a resistor. Assert: in the child sheet each member's wire from an entry ends on its J1 pin (`_wires_ending_at(sch, _connector_pins(sch))` ≥ 3), no pin-level label `D0`/`D1`/`D2` at J1 pins, the hierarchical label `D[0..2]` is on the same bus net as the entries (`_bus_net_of`), `bus_shape_problems == []`, ERC 0, netlist = baseline.
  - `test_hub_two_sides_row_plus_breakout`: child with `74xx:74HC595` (`U1`); group bus with members on QA, QB, QC (right side) and SER (left side). Assert: three entries wired to QA–QC pins; SER has an entry on the same bus net with a member label, and its pin keeps a `SER`-named pin label; `bus_shape_problems == []`; ERC 0; netlist = baseline.
  - `test_single_member_side_falls_back`: same 74HC595 child but bus members QA (right) and SER (left) only → no row (best side has 1 pin); a compact `stub_left_of` comb with 2 entries; ERC 0; netlist = baseline.
- [ ] **Step 3:** Run new tests → FAIL.
- [ ] **Step 4:** Implement the interfaces above.
- [ ] **Step 5:** Task 2 Step 4 command → PASS; `test_hub_pins_wired_in_child` and `test_parent_hub_pins_wired` still pass.
- [ ] **Step 6:** Commit `feat: Wire buses to pin rows with gaps and breakout`.

### Task 5: Bus sheet pins face their partner

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/bus_drawing.py` (new `facing_side`; `boundary_stubs` gains `outward`)
- Modify: `src/circuit_synth/kicad/sch_gen/schematic_writer.py` (`_add_subcircuit_sheets`, `_sheet_pin_stubs`)
- Test: `tests/unit/kicad/test_bus_drawing.py`, `tests/e2e/test_bus_drawing_e2e.py`

**Interfaces:**
- Produces:
  - `facing_side(own: Rect, partners: Sequence[Rect]) -> int`: `-1` (left edge) when every partner's horizontal centre is left of `own`'s, else `1` (right edge). No partners → `1`.
  - `boundary_stubs(pins, obstacles, max_lead=254.0, outward=(1, 0))`: stubs leave toward `outward`.
  - Sheet pin dicts on the left edge: `position.x == sheet_x`, `"rotation": 180`, `"justify": "left"`. Right-edge pins unchanged.
  - `_deferred_parent_stubs` entries carry the edge: `(stub_pins, join_label_rects, outward)`.

Partners of a bus pin on sheet S: the other child sheets of the same parent that have a sheet pin for that bus, plus parent components holding member pins of it (their symbol box). Compute all children's rects (from `child_info` x, y, sheet_width, sheet_height, same snapping as today) before creating any sheet's pins. Pin order: right edge = non-bus pins in `pin_list` order, then right-facing bus pins; left edge = left-facing bus pins; bus pins on an edge sorted by mean partner centre y. Left-edge sheets need `sheet_x` on the 1.27 mm grid (already true).

- [ ] **Step 1: Unit tests.**
  - `test_facing_side`: partner fully left → -1; right → 1; one left one right → 1; none → 1.
  - `test_boundary_stubs_leave_left`: `boundary_stubs([(0, 0, "D[0..1]", ["D0","D1"])], [], outward=(-1, 0))` → every segment x ≤ 0.
- [ ] **Step 2: E2E.**
  - `test_bus_pins_face_partner`: fixture `_siblings` (two children sharing a bus). Parse the parent sheet; for each bus sheet pin, assert it sits on the edge toward the other sheet's centre (x == sheet x with rotation 180 when the partner is left, x within 1.27 of the right edge otherwise). ERC 0; netlist = baseline. Run with `draw_wires=False` and `True`.
  - `test_bus_free_sheet_pins_unchanged`: two children sharing plain nets (no bus): all sheet pins on the right edge, no `rotation 180` pins.
- [ ] **Step 3:** Run → FAIL.
- [ ] **Step 4:** Implement.
- [ ] **Step 5:** Task 2 Step 4 command → PASS.
- [ ] **Step 6:** Commit `feat: Put bus sheet pins on the edge facing their partner`.

### Task 6: Join parent sheet pins with bus lines

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/bus_drawing.py` (new `join_bus`)
- Modify: `src/circuit_synth/kicad/sch_gen/schematic_writer.py` (`_add_deferred_parent_stubs`, `_route_to_hub` reused or folded in)
- Test: `tests/unit/kicad/test_bus_drawing.py`, `tests/e2e/test_bus_drawing_e2e.py`

**Interfaces:**
- Consumes: `route_bus(router, start, end, net, spread=8)`, Task 4 row drawings (`hub_rows`), Task 5 edges.
- Produces: `join_bus(anchors: Sequence[Tuple[float, float, Tuple[int, int]]], route: Callable[[Tuple[float, float], Tuple[float, float]], Optional[List[Seg]]]) -> Tuple[List[Seg], List[int], List[Tuple[float, float]]]` → (segments, indices of anchors not joined, junction points).

`join_bus` algorithm: anchor 0 seeds the net with a 2.54 mm lead along its outward direction. For each further anchor (in input order), start at its point + 2.54 mm along its outward (that lead segment is included); targets are every endpoint of the net's segments and, for each net segment, the grid point on it closest to the start; try `route(start, target)` by increasing Manhattan distance; the first non-None wins; a target strictly inside a segment becomes a junction point. No route → index goes to the failed list.

In `_add_deferred_parent_stubs` (draw_wires=True only): per bus label, anchors = the hub row's anchor first (outward = the lead direction), else sheet pins sorted by x; then the remaining sheet pins. Members with a pin on the parent and not in a row get entries via a compact stub at anchor 0 (as today's stubs carry them) whose lead end replaces anchor 0's point. Write the net's segments as bus, junctions to `junctions`, one local bus label on the longest segment (midpoint, snapped; rotation 0 horizontal, 90 vertical). Failed pins: today's bare stub + label (`_sheet_pin_stubs`), logged at INFO. Without draw_wires: unchanged except edge (Task 5).

- [ ] **Step 1: Unit tests** (fake `route` returning an L path, or None for chosen pairs):
  - `test_join_bus_two_anchors_one_net`: two anchors facing each other → segments connect both lead ends; failed `[]`.
  - `test_join_bus_t_join_adds_junction`: third anchor whose nearest target is inside a segment → one junction at that point.
  - `test_join_bus_reports_failed_anchor`: route returns None for anchor 2 → failed `[2]`, others joined.
- [ ] **Step 2: E2E.**
  - Rewrite `test_sibling_only_bus_gets_bare_stubs` as `test_sibling_bus_pins_joined` (`draw_wires=True`): on the parent, the two `D[0..n]` sheet pins are on one bus net (`_bus_net_of` from one pin point reaches the other), exactly one bus label on it, `bus_shape_problems == []`, ERC 0, netlist = baseline. Keep a `draw_wires=False` variant asserting today's labelled stubs.
  - `test_three_sibling_bus_t_join`: three children sharing one bus → all three pins on one bus net, ≥1 junction on it, ERC 0, netlist = baseline.
  - `test_parent_hub_pins_wired` additionally: the sheet pin and the hub row are on one bus net.
- [ ] **Step 3:** Run → FAIL.
- [ ] **Step 4:** Implement.
- [ ] **Step 5:** Task 2 Step 4 command → PASS.
- [ ] **Step 6:** Commit `feat: Join bus sheet pins with routed bus lines`.

### Task 7: Pass-through child joins its sheet pin

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/schematic_writer.py` (`_add_child_bus_stubs`, `_add_deferred_parent_stubs` / `_sheet_pin_stubs`)
- Test: `tests/e2e/test_bus_drawing_e2e.py`

**Interfaces:**
- Consumes: Task 6 joins, Task 5 edges.

On a sheet that shares a bus with its parent, has no entries for it (no member pins here) and has a child sheet pin for it: no `stub_left_of` stub. The hierarchical label is written at the far end of that sheet pin's 2.54 mm-plus-label lead (stub with no members, written `hierarchical=True`), or, when the bus also has other ends on this sheet (Task 6 net), joined into that net as one more anchor. A bus with neither entries nor a child sheet pin here keeps today's behaviour (cannot happen for a crossing bus; log a warning if it does).

- [ ] **Step 1: E2E.** Extend `test_pass_through_member_stays_on_the_bus` (fixture `_pass_through`): on the mid sheet, the hierarchical label for the bus lies on the same bus net as the leaf's sheet pin; `bus_shape_problems == []` on every sheet; ERC 0; netlist = baseline. Both `draw_wires` modes.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Task 2 Step 4 command → PASS.
- [ ] **Step 5:** Commit `fix: Join pass-through bus labels to the sheet pin`.

### Task 8: Shape check everywhere, regression, real projects

**Files:**
- Modify: `tests/e2e/test_bus_drawing_e2e.py` (call `bus_shape_problems` in `_both` for every generated sheet of the drawn variant)
- Modify: `docs/superpowers/specs/2026-11-28-bus-layout-human-style-design.md` (Status line → "implemented", note any deviations)

- [ ] **Step 1:** Add the shape assertion to `_both`/`_generate` (drawn variant only) so every bus e2e test checks all sheets.
- [ ] **Step 2:** `pytest tests/e2e/test_bus_drawing_e2e.py tests/e2e/test_bus_generation.py tests/e2e/test_differential_pair_generation.py tests/unit/kicad -v` → PASS. Fix code, not the checker, unless the checker contradicts the spec.
- [ ] **Step 3:** Full suite `pytest -q -p no:cacheprovider` → failures equal the known baseline (142 failures before this work; the 2 `test_library_sourcing` failures are pre-existing). Report the numbers.
- [ ] **Step 4:** Regenerate the user's projects without committing anything there: `cd ~/work/project_s/mppt/hardware/kicad && uv run --project /home/oni/work/project_s/circuit-synth python build_schematic.py` (and the bms_eps build script used for `project_s_bms_eps`), into a scratch copy if the scripts write in place. Run the corpus study script (`/tmp/claude-1000/-home-oni-work-project-s-circuit-synth/6440bb8d-558b-4a64-8034-515ad454a9bf/scratchpad/busstudy/analyze.py`) on the output and render `ch_mcu_comms` and the bms_eps root with `kicad-cli sch export svg`. Note: the mppt channel/top sheets are written by the user's `make_multi_instance.py`, not circuit-synth, so only circuit-synth-generated sheets are expected to change. Report one-entry bus count before/after.
- [ ] **Step 5:** Commit `test: Check bus shape on all bus designs`.
