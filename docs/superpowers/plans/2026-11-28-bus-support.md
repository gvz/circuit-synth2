# Real KiCad Bus Support Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Generated schematics draw circuit-synth buses as real KiCad buses (bus lines, bus entries, bus labels, aliases), and kicad-sch-api reads and writes those elements without loss.

**Architecture:** kicad-sch-api (local checkout) gains parse/write support for `(bus …)`, `(bus_entry …)` and legacy `(bus_alias …)`. circuit-synth gets a pure-geometry module `bus_drawing.py` that produces bus stubs and pin-row bus wiring as plain data, and `schematic_writer.py` writes that data into `schematic._data` (the same path existing wires, labels and junctions use; `write_schematic_file` serialises `_data` with `_parser._schematic_data_to_sexp`).

**Tech Stack:** Python 3.13, kicad-sch-api (sexpdata), pytest, `kicad-cli` 10.0.4 for ERC and netlist export, uv.

**Spec:** `docs/superpowers/specs/2026-11-28-bus-support-design.md`

## Global Constraints

- Nothing is published: no PyPI release, no GitHub issue/PR/push/tag, for either repo. Local commits only.
- kicad-sch-api checkout: `~/work/project_s/kicad-sch-api` (already cloned, at 0.5.6 = installed version). No version bump.
- circuit-synth uses it via `[tool.uv.sources] kicad-sch-api = { path = "../kicad-sch-api", editable = true }`.
- All coordinates on the 1.27 mm grid; bus entry size 2.54 × 2.54 mm.
- Netlist connectivity and net names must not change versus today; ERC must stay at 0 violations.
- Never use named group syntax `NAME{A B}` (KiCad renames members to `NAME.A`).
- Stage 1 stubs (boundary and single-sheet group stubs) run with or without `draw_wires`; stage 2 pin-row wiring and bus routing run only with `draw_wires=True`.
- No raw S-expression injection in circuit-synth; missing support goes into kicad-sch-api.
- Tests needing KiCad: `export KICAD_SYMBOL_DIR=$(find /nix/store -maxdepth 4 -type d -path "*share/kicad/symbols" | head -1)`; skip when `kicad-cli` is missing.
- kicad-sch-api's `pytest.ini` enforces `--cov-fail-under=80`; run single files with `--no-cov`.
- Logging: no emojis in new log lines; temporary `CYCLE n:` logs removed before commit.

## Review Focus

1. **Stubs must not collide with neighbouring sheet pins.** Sheet pins sit every 2.54 mm on the sheet's right edge; a bus stub that runs parallel to the edge crosses its neighbours' labels unless it first leaves the edge far enough. Expected: no hard defects. Pinned by `test_parent_stub_clears_neighbour_pins` in Task 5.
2. **A sheet that only passes a bus between two children.** Expected: a bare stub (bus line and `D[0..n]` label) at each sheet pin, no entries, no dangling member labels, ERC 0. Pinned by `test_sibling_only_bus_gets_bare_stubs` in Task 5.
3. **Bus of width 1, and buses with long names.** `Bus("EN", 1)` gives `EN[0..0]`; a 32-bit bus gives a long stub. Expected: still on grid, inside the frame, ERC 0. Pinned by `test_stub_width_one_and_wide` in Task 4 and `test_wide_bus_stays_in_frame` in Task 5.
4. **Layout polish moves the sheet after the bus is drawn.** Expected: bus lines and entries move with the labels on them. Pinned by `test_polish_shifts_bus_entries` in Task 3.
5. **A hand-drawn KiCad bus in a loaded schematic.** Expected: it survives load and save unchanged. Pinned by `test_kicad_saved_bus_round_trip` in Task 2.

---

## File Structure

kicad-sch-api (`~/work/project_s/kicad-sch-api`):
- Modify `kicad_sch_api/core/parser.py` — dispatch `bus`, `bus_entry`, `bus_alias`; serialise `bus_entries`, `bus_aliases`.
- Modify `kicad_sch_api/parsers/elements/wire_parser.py` — `bus` tag on write, `_parse_bus_entry`, `_bus_entry_to_sexp`, alias parse/write.
- Modify `kicad_sch_api/core/formatter.py` — format rules for `bus`, `bus_entry`, `bus_alias`.
- Modify `kicad_sch_api/core/schematic.py` — `add_bus`, `add_bus_entry`, `_sync_bus_entries_to_data` called from `save`.
- Test `tests/test_bus_elements.py` (drop xfails), new `tests/test_bus_round_trip.py`, fixture `tests/reference_kicad_projects/bus/bus.kicad_sch`.

circuit-synth:
- Modify `pyproject.toml` — uv path source.
- Create `src/circuit_synth/kicad/sch_gen/bus_drawing.py` — pure geometry: stubs, pin-row wiring, membership rules.
- Modify `src/circuit_synth/kicad/sch_gen/schematic_writer.py` — replace `_add_bus_hierarchical_labels` with `_add_bus_drawings`; write bus data into `_data`; skip pin labels for pin-row wired members.
- Modify `src/circuit_synth/kicad/sch_gen/layout_polish.py` — bounds and shift include `bus_entries`.
- Modify `src/circuit_synth/kicad/sch_gen/main_generator.py` — bus aliases into `.kicad_pro`.
- Tests: `tests/unit/kicad/test_bus_drawing.py`, `tests/unit/kicad/test_layout_polish_bus.py`, `tests/e2e/test_bus_generation.py` (extend), new `tests/e2e/test_bus_drawing_e2e.py`.

Shared e2e helper (define once in `tests/e2e/test_bus_drawing_e2e.py`, reuse): `_kicad_check(project_dir: Path, top: str) -> Tuple[int, Dict[str, Set[str]]]` returns (ERC violation count from `kicad-cli sch erc --severity-all --format json`, net name → set of `REF.PIN`) from `kicad-cli sch export netlist --format kicadxml`. Netlist equality in every e2e test is checked against the same design generated with bus drawing disabled (module flag `bus_drawing.ENABLED = False` via monkeypatch), so "unchanged connectivity" is measured, not assumed.

---

### Task 1: Bus wires in kicad-sch-api

**Files:**
- Modify: `~/work/project_s/kicad-sch-api/kicad_sch_api/core/parser.py:265-268` (dispatch), `kicad_sch_api/parsers/elements/wire_parser.py:28-70,131-174`, `kicad_sch_api/core/formatter.py:106,282,470`
- Test: `~/work/project_s/kicad-sch-api/tests/test_bus_elements.py`

**Interfaces:**
- Produces: a wire dict with `"wire_type": "bus"` in `schematic_data["wires"]` is written as `(bus (pts …) (stroke …) (uuid …))`; parsing `(bus …)` yields the same dict shape as `_parse_wire` with `"wire_type": "bus"`.

- [ ] **Step 1: Set up the checkout's test env.** `cd ~/work/project_s/kicad-sch-api && uv sync && uv run pytest --no-cov -q tests/test_bus_elements.py` — expected: passes with 4 xfailed.
- [ ] **Step 2: Remove the `xfail` markers** on `test_create_bus_wire` and `test_bus_wire_with_label`. Run them — expected: FAIL (`wire_type` is `"wire"`).
- [ ] **Step 3: Implement.** `_parse_wire(item)` sets `wire_type` from `str(item[0])` (`"bus"` or `"wire"`); parser dispatch sends `bus` to `_parse_wire`; `_wire_to_sexp` emits `Symbol("bus")` when `wire_data.get("wire_type") == "bus"`. Add `bus` to the formatter wherever `wire` appears.
- [ ] **Step 4: Run** `uv run pytest --no-cov -q tests/test_bus_elements.py tests/test_wire_operations.py` — expected: both bus-wire tests PASS, nothing else regresses.
- [ ] **Step 5: Commit** in kicad-sch-api: `feat: Parse and write bus wires`.

### Task 2: Bus entries, aliases and public API in kicad-sch-api

**Files:**
- Modify: `kicad_sch_api/parsers/elements/wire_parser.py`, `kicad_sch_api/core/parser.py` (dispatch + serialiser loop after wires/junctions), `kicad_sch_api/core/formatter.py`, `kicad_sch_api/core/schematic.py:535-590` (save) and near `add_wire` (line 661)
- Create: `tests/test_bus_round_trip.py`, `tests/reference_kicad_projects/bus/bus.kicad_sch`
- Test: `tests/test_bus_elements.py`

**Interfaces:**
- Produces: `schematic_data["bus_entries"]`: list of `{"uuid": str, "position": {"x", "y"}, "size": {"x", "y"}, "stroke_width": float, "stroke_type": str}`; written as `(bus_entry (at x y) (size dx dy) (stroke (width w) (type t)) (uuid u))` — no rotation field (KiCad encodes direction by the sign of `size`).
- Produces: `schematic_data["bus_aliases"]`: list of `{"name": str, "members": List[str]}`, parsed from and written back as legacy `(bus_alias "NAME" (members "A" "B"))`.
- Produces: `Schematic.add_bus(points: Sequence[Union[Point, Tuple[float, float]]]) -> str` (uuid; creates a `WireType.BUS` wire) and `Schematic.add_bus_entry(position, size=(2.54, 2.54)) -> str` (uuid); `save()` syncs `bus_entries` like wires.

- [ ] **Step 1: Make the KiCad-saved fixture.** Hand-write a minimal `bus.kicad_sch` (KiCad 10 header, empty `lib_symbols`) with one `(bus …)` of 3 points, two `(bus_entry …)` with sizes `(2.54 2.54)` and `(2.54 -2.54)`, a `(wire …)` from each entry end, `label "D[0..1]"` on the bus, `label "D0"`/`"D1"` on the wires, and one `(bus_alias "DATA" (members "D0" "D1"))`. Normalise it through KiCad with `kicad-cli sch upgrade --force bus.kicad_sch`, then check with `kicad-cli sch erc`. Expected: the file is rewritten in KiCad's own formatting; whether KiCad keeps `bus_alias` in the file or moves it to a `.kicad_pro` is noted in the test docstring (spec: KiCad 10 moves aliases to the project).
- [ ] **Step 2: Write the failing tests** in `tests/test_bus_round_trip.py`:
  - `test_kicad_saved_bus_round_trip`: `ksa.load_schematic(fixture)`, `save` to tmp, parse both files with `sexpdata`; the multiset of top-level `bus`, `bus_entry`, `wire`, `label` and `bus_alias` elements is equal (compare as normalised lists, uuids included).
  - `test_add_bus_and_entry_api`: new schematic, `add_bus([(50.8, 50.8), (50.8, 63.5)])`, `add_bus_entry((50.8, 53.34))`, save, reload: `len([w for w in sch.wires if w.wire_type == WireType.BUS]) == 1`, `len(sch.bus_entries) == 1`, entry size `(2.54, 2.54)`.
  - `test_generated_bus_passes_erc` (skip without `kicad-cli`): the saved file from the previous test plus a wire and a label per entry gives 0 ERC errors.
  - Remove the xfails on `test_bus_entry_round_trip` and `test_complete_8bit_data_bus`.
- [ ] **Step 3: Run** `uv run pytest --no-cov -q tests/test_bus_round_trip.py tests/test_bus_elements.py` — expected: FAIL (entries and aliases dropped).
- [ ] **Step 4: Implement** `_parse_bus_entry`, `_bus_entry_to_sexp`, `_parse_bus_alias`, `_bus_alias_to_sexp`, the dispatch and serialiser entries (KiCad's element order: copy where KiCad put them in the upgraded fixture), the formatter rules, `add_bus`, `add_bus_entry`, `_sync_bus_entries_to_data` (called in `save` next to `_sync_wires_to_data`).
- [ ] **Step 5: Run** the two files, then the whole suite `uv run pytest -q` — expected: all pass, coverage ≥ 80 %.
- [ ] **Step 6: Commit** in kicad-sch-api: `feat: Parse and write bus entries and bus aliases`.

### Task 3: Point circuit-synth at the checkout; layout polish knows bus entries

**Files:**
- Modify: `pyproject.toml` (add `[tool.uv.sources]`), `uv.lock` (via `uv sync`)
- Modify: `src/circuit_synth/kicad/sch_gen/layout_polish.py:286-395` (`_compute_content_bounds`, `_shift_schematic`)
- Create: `tests/unit/kicad/test_layout_polish_bus.py`

**Interfaces:**
- Consumes: Task 2's `bus_entries` dict shape.
- Produces: `_shift_schematic` moves `position` of every `bus_entries` item by (dx, dy); `_compute_content_bounds` includes each entry's `position` and `position + size`. Bus wires need nothing new (they live in `wires`).

- [ ] **Step 1: Switch the dependency.** Add the uv source, `uv sync`, then `uv run python -c "import kicad_sch_api, sys; print(kicad_sch_api.__file__)"` — expected: path under `~/work/project_s/kicad-sch-api`. Run `uv run pytest tests/e2e/test_bus_generation.py -q` — expected: 2 passed.
- [ ] **Step 2: Write the failing tests:**
  - `test_polish_shifts_bus_entries`: a schematic whose `_data` has one bus wire from (5.08, 5.08) to (5.08, 15.24), one bus entry at (5.08, 7.62) and a label on the bus (content outside the frame margin so polish must shift it); after `polish_schematic_layout`, the entry position moved by the same (dx, dy) as the label and the bus wire.
  - `test_bounds_include_bus_entry_far_end`: `_compute_content_bounds` with only a bus entry at (100, 100) size (2.54, 2.54) returns a rect containing (102.54, 102.54).
- [ ] **Step 3: Run** `uv run pytest tests/unit/kicad/test_layout_polish_bus.py -q` — expected: FAIL.
- [ ] **Step 4: Implement** the two additions.
- [ ] **Step 5: Run** the new tests plus `tests/unit/kicad -q` — expected: PASS.
- [ ] **Step 6: Commit:** `build: Use local kicad-sch-api checkout; polish bus entries`.

### Task 4: Bus stub geometry (pure)

**Files:**
- Create: `src/circuit_synth/kicad/sch_gen/bus_drawing.py`
- Create: `tests/unit/kicad/test_bus_drawing.py`

**Interfaces:**
- Produces:
  ```python
  Seg = Tuple[float, float, float, float]          # x1, y1, x2, y2

  @dataclass(frozen=True)
  class LabelSpec:
      text: str
      x: float
      y: float
      rotation: float                              # same convention as LabelAnchor

  @dataclass(frozen=True)
  class BusDrawing:
      bus_segments: Tuple[Seg, ...]
      entries: Tuple[Tuple[float, float, float, float], ...]   # at_x, at_y, size_x, size_y
      member_wires: Tuple[Seg, ...]
      bus_label: LabelSpec
      member_labels: Tuple[LabelSpec, ...]
      anchor: Tuple[float, float]                  # point a sheet pin / hierarchical label attaches to
      def bbox(self) -> Rect: ...                  # Rect from local_wiring.geometry, includes label text estimates

  ENABLED: bool = True

  def stub(anchor: Tuple[float, float], outward: Tuple[int, int], bus_label: str,
           members: Sequence[str], lead: Optional[float] = None) -> BusDrawing: ...
  ```
- Geometry rule (the tests check these invariants, the builder picks offsets): the bus leaves `anchor` along `outward` for `lead` (default: just past the `bus_label` text, rounded up to 2.54 mm, so the label sits on this lead segment without crossing the turn), turns 90° and runs `len(members) * 2.54 + 2.54` mm. Entry *k* starts on that run at 2.54 mm pitch and goes one 2.54 × 2.54 step away from the bus; a 2.54 mm member wire continues from the entry's far end; member label *k* sits on that wire's free end. `members == []` gives only the lead segment and the bus label (bare stub).

- [ ] **Step 1: Write the failing tests:**
  - `test_stub_on_grid`: `stub((58.42, 21.59), (1, 0), "D[0..3]", ["D0", "D1", "D2", "D3"])`: every coordinate is a multiple of 1.27 (tol 1e-6).
  - `test_stub_entries_touch_bus_and_wires`: each entry's start lies on a bus segment; each entry's far end equals the start of exactly one member wire; 4 entries at distinct positions.
  - `test_stub_labels`: `bus_label.text == "D[0..3]"` and its point lies on `bus_segments[0]`; member label texts in order `D0..D3`, each at a member wire's free end; first bus segment starts at the anchor.
  - `test_bare_stub`: `members=[]` → no entries, no member wires, one bus segment, bus label present.
  - `test_stub_width_one_and_wide`: `["EN0"]` and 32 members both satisfy the invariants above.
  - `test_stub_outward_left`: `outward=(-1, 0)` mirrors the geometry (all x ≤ anchor x).
- [ ] **Step 2: Run** `uv run pytest tests/unit/kicad/test_bus_drawing.py -q` — expected: FAIL (module missing).
- [ ] **Step 3: Implement** `LabelSpec`, `BusDrawing`, `stub`, `ENABLED` in `bus_drawing.py`; reuse `local_wiring.geometry.snap` and `Rect`.
- [ ] **Step 4: Run** — expected: PASS.
- [ ] **Step 5: Commit:** `feat: Add bus stub geometry`.

### Task 5: Stage 1 — stubs at sheet boundaries

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/bus_drawing.py` (membership rule), `src/circuit_synth/kicad/sch_gen/schematic_writer.py:488,2270-2296` (replace `_add_bus_hierarchical_labels`), `:2425-2545` (`_add_subcircuit_sheets`: parent stubs replace the bus pin's sibling-join label)
- Create: `tests/e2e/test_bus_drawing_e2e.py`
- Modify: `tests/e2e/test_bus_generation.py` (its string asserts on label placement may change; connectivity asserts stay)

**Interfaces:**
- Consumes: `stub`, `BusDrawing`, `LabelSpec`, `ENABLED` (Task 4); `buses_shared_with_parent`, `collapse_bus_pins` (`bus_labels.py`); `shared_net_names` (`sheet_pins.py`).
- Produces:
  - `members_with_pins(bus: BusRef, member_names: Sequence[str], pinned_nets: Set[str]) -> List[str]` in `bus_drawing.py`: the members, in bus order, that have a component pin on this sheet or continue into a child sheet of it.
  - `SchematicWriter._write_bus_drawing(drawing: BusDrawing, hierarchical: bool) -> None`: appends bus segments to `_data["wires"]` with `"wire_type": "bus"`, entries to `_data["bus_entries"]`, member wires to `_data["wires"]`, member labels via `_append_net_label`, the bus label as a local label (parent) or the stub's hierarchical label at `drawing.anchor` (child, `hierarchical=True`).
  - `SchematicWriter._add_bus_drawings() -> None` replaces `_add_bus_hierarchical_labels` at line 488. Child side: one stub per bus shared with the parent, placed at a free spot inside the frame. Parent side (in `_add_subcircuit_sheets`): for each bus sheet pin, `stub(anchor=(pin_x, pin_y), outward=(1, 0), …)` with `members_with_pins(...)`.
  - With `ENABLED = False`, today's output is produced unchanged (used as the netlist baseline).

- [ ] **Step 1: Write the failing tests** in `tests/e2e/test_bus_drawing_e2e.py` (skip without `kicad-cli`), each generating into `tmp_path` and comparing with the same design generated with `bus_drawing.ENABLED = False`:
  - `test_hierarchical_bus_is_drawn`: the 4-bit design from the spec (`Bus("D", 4)`, 4 × 10k on top, 4 × 1k in child). Top sheet has ≥ 1 `(bus ` element and 4 `(bus_entry `; child has ≥ 1 `(bus `, 4 `(bus_entry `, and its `hierarchical_label "D[0..3]"` sits on a bus segment end. ERC 0; netlist equals baseline.
  - `test_sibling_only_bus_gets_bare_stubs`: the `top → mcu(data), mem(data)` design from `test_bus_shared_only_between_siblings`. Top sheet: 2 `(bus ` stubs, 0 `(bus_entry `, 2 `label "D[0..1]"`. ERC 0; netlist equals baseline.
  - `test_parent_stub_clears_neighbour_pins`: a child with a 4-bit bus plus three plain shared nets (sheet pins above and below the bus pin). `evaluate_schematic(top, run_erc_check=True)` (from `circuit_synth.quality_assurance.schematic_eval.metrics`): `tier0.passed` and `hard_defects.total` not greater than the baseline's.
  - `test_wide_bus_stays_in_frame`: a 32-bit bus to a child; `tier0.out_of_frame_count == 0` and `tier0.off_grid_count == 0` on both sheets.
- [ ] **Step 2: Run** `uv run pytest tests/e2e/test_bus_drawing_e2e.py -q` — expected: FAIL (no `(bus ` elements).
- [ ] **Step 3: Implement** `members_with_pins`, `_write_bus_drawing`, `_add_bus_drawings` and the parent-side stubs. Work in cycles: generate, open the `.kicad_sch` text, run ERC, adjust.
- [ ] **Step 4: Run** the new file plus `tests/e2e/test_bus_generation.py tests/unit/test_bus.py tests/unit/kicad -q` — expected: PASS.
- [ ] **Step 5: Commit:** `feat: Draw bus stubs at sheet boundaries`.

### Task 6: Stage 1 — stubs between component groups on one sheet

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/bus_drawing.py`, `src/circuit_synth/kicad/sch_gen/schematic_writer.py` (`_add_bus_drawings`)
- Test: `tests/unit/kicad/test_bus_drawing.py`, `tests/e2e/test_bus_drawing_e2e.py`

**Interfaces:**
- Consumes: Task 5's writer helpers; `self._wiring_routed` (`RoutedGroup.layout.placed` refs) for groups when `draw_wires=True`.
- Produces:
  - `bus_groups(bus_members: Sequence[str], pins_by_net: Dict[str, Set[str]], groups: Sequence[Set[str]]) -> List[Tuple[Set[str], List[str]]]` in `bus_drawing.py`: each group (set of refs) that holds member pins, with its members in bus order. Components not in any group count as a one-component group. Returns `[]` when fewer than two groups hold members.
  - `stub_side(member_pin_positions: Sequence[Tuple[float, float, Tuple[int, int]]]) -> Tuple[int, int]`: the outward direction shared by most member pins (tie: right, then down).
  - On each sheet with ≥ 2 such groups, every group gets a stub beside that side, outside the group's keepout. When a sheet has group stubs, its boundary stubs (Task 5) are drawn bare, so member entries appear once per group, not twice.

- [ ] **Step 1: Write the failing tests:**
  - `test_bus_groups_needs_two_groups`: members on refs in one group → `[]`; members spread over `{U1}` and `{U2, R1}` → two entries with the right member lists.
  - `test_stub_side_majority`: three pins facing left, one facing up → `(-1, 0)`.
  - `test_single_sheet_bus_gets_group_stubs` (e2e): one sheet, `Bus("A", 4)` connecting a `Connector_Generic:Conn_01x04` (J1) to a second `Conn_01x04` (J2), `draw_wires=False`. Sheet has 2 `label "A[0..3]"` on bus segments, 8 `(bus_entry `. ERC 0; netlist equals baseline.
  - `test_single_group_bus_gets_no_stub` (e2e): `Bus("A", 2)` whose members only touch one resistor pair inside one wiring group (`draw_wires=True`) → 0 `(bus ` elements.
  - `test_group_stubs_with_draw_wires` (e2e): same as the first e2e test with `draw_wires=True`; `evaluate_schematic`: `tier0.passed`, hard defects not above baseline.
- [ ] **Step 2: Run** — expected: FAIL.
- [ ] **Step 3: Implement** `bus_groups`, `stub_side` and the group pass in `_add_bus_drawings`. Stub placement must use the sheet's existing collision data (component unit bboxes and group keepouts) so it lands on free space.
- [ ] **Step 4: Run** the unit and e2e files — expected: PASS.
- [ ] **Step 5: Commit:** `feat: Draw bus stubs between component groups on one sheet`.

### Task 7: Stage 2 — wire entries to the main component's pin row, route the bus to it

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/bus_drawing.py`, `src/circuit_synth/kicad/sch_gen/schematic_writer.py` (`_add_bus_drawings`, `_add_pin_level_net_labels` wired-pin skip at line ~2085)
- Test: `tests/unit/kicad/test_bus_drawing.py`, `tests/e2e/test_bus_drawing_e2e.py`

**Interfaces:**
- Consumes: Tasks 4–6; `local_wiring.router.Router` (`try_path`, `blocked`) for collision checks.
- Produces:
  - `bus_hub(groups: Sequence[Tuple[Set[str], List[str]]], member_pins: Dict[str, List[Tuple[str, str]]], multi_unit: Set[str]) -> Optional[str]`: reference with the most member pins on the sheet; ties → lowest reference by `pin_sort_key`-style natural order; multi-unit refs never qualify.
  - `pin_row(pins: Sequence[Tuple[str, float, float, Tuple[int, int]]]) -> bool` (net, x, y, outward): all pins share one outward direction and lie on one line at 2.54 mm pitch.
  - `row_wiring(pins: Sequence[Tuple[str, float, float, Tuple[int, int]]], bus_label: str, offset: float) -> BusDrawing`: bus line parallel to the row at `offset` beyond the pin ends, one entry per pin facing it, a wire from each entry to its pin, member label on that wire.
  - Row wiring replaces the stub of *every* group (Task 6) or hub whose member pins pass `pin_row` (spec goal 4: "the stub at a group whose member pins form a row is wired straight to those pins"); groups failing `pin_row` keep their Task 6 stub.
  - Row-wired pins are added to the wired-pin set so `_add_pin_level_net_labels` skips them.
  - Bus routing: try a bus path from the boundary stub's end to the row wiring's bus line with `Router` (Manhattan, collision-checked, bus segments treated as wires of a pseudo-net named after the bus label). Success: the two drawings are joined by bus segments. Failure: both stay as separate stubs joined by the `D[0..n]` label. Only when `draw_wires=True`.

- [ ] **Step 1: Write the failing tests:**
  - `test_pin_row_true_and_false`: four right-facing pins at x=50.8, y=25.4..33.02 step 2.54 → True; one pin facing up → False; pitch 5.08 → False.
  - `test_bus_hub_tie_and_multi_unit`: U2 and U1 with 4 member pins each → `"U1"`; U1 multi-unit → `"U2"`.
  - `test_row_wiring_connects_each_pin`: each member wire ends at its pin; entries touch bus line; on grid.
  - `test_hub_pins_wired_in_child` (e2e, `draw_wires=True`): child sheet with a `Conn_01x04` holding `D0..D3` from a parent `Bus("D", 4)`. In the child: 4 `(wire ` ending at the connector pins, no pin-level `label "D0"` at a connector pin position, and either a bus path from the hierarchical label to the row or a second `label "D[0..3]"`. ERC 0; netlist equals baseline.
  - `test_single_sheet_rows_wired` (e2e, `draw_wires=True`): the J1/J2 design from Task 6 → both connectors' pins wired from entries (8 `(wire ` ending at connector pins), 2 `label "A[0..3]"`. ERC 0; netlist equals baseline.
  - `test_stage2_off_without_draw_wires` (e2e): same design with `draw_wires=False` produces the Task 5 output (no wires to the connector pins).
- [ ] **Step 2: Run** — expected: FAIL.
- [ ] **Step 3: Implement** `bus_hub`, `pin_row`, `row_wiring`, the routing attempt and the label skip.
- [ ] **Step 4: Run** all bus unit and e2e tests — expected: PASS.
- [ ] **Step 5: Commit:** `feat: Wire buses to the main component's pin row`.

### Task 8: Group buses and bus aliases

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/schematic_writer.py`, `src/circuit_synth/kicad/sch_gen/main_generator.py:~1581` (project file), `src/circuit_synth/kicad/sch_gen/bus_labels.py` (alias label text)
- Test: `tests/e2e/test_bus_drawing_e2e.py`

**Interfaces:**
- Consumes: Tasks 5–7 (group buses use the same drawing; `BusRef.members` gives member order).
- Produces: `alias_label(ref: BusRef) -> Tuple[str, Optional[Tuple[str, List[str]]]]` in `bus_labels.py`: for a group bus with more than 4 members returns (`"{NAME}"`, (`NAME`, members)); otherwise (`ref.label`, `None`). The project file gets `"schematic": {"bus_aliases": {NAME: [members…]}}` (exact JSON shape: copy what KiCad 10 writes, see Step 1).

- [ ] **Step 1: Verify alias support in KiCad 10.0.4.** Take the Task 2 fixture, move the alias into a `.kicad_pro` next to it (open the fixture's project in `kicad-cli` once if needed to learn the exact JSON shape), replace the bus label by `{DATA}`, run ERC and netlist export. Expected: 0 ERC errors and `D0`/`D1` connected as before. **If not:** skip Steps 3–4 alias parts, keep full `{A_P A_N …}` labels, and record that in the spec's "Calls" section.
- [ ] **Step 2: Write the failing tests:**
  - `test_differential_bus_is_drawn`: `DifferentialBus("USB", lanes=("D",))` (2 members) to a child → stubs with 2 entries, label `{USB_D_P USB_D_N}`, no alias in `.kicad_pro`. ERC 0; netlist equals baseline (exact `_P`/`_N` names).
  - `test_wide_group_bus_uses_alias`: `DifferentialBus("ETH0_MDI", 4)` (8 members) → `.kicad_pro` has alias `ETH0_MDI` with 8 members; sheet pin, labels and hierarchical label read `{ETH0_MDI}`. ERC 0; netlist equals baseline.
- [ ] **Step 3: Run** — expected: FAIL.
- [ ] **Step 4: Implement** `alias_label` and the project-file write; use `alias_label` wherever bus label text is produced for group buses.
- [ ] **Step 5: Run** — expected: PASS.
- [ ] **Step 6: Commit:** `feat: Draw group buses and write bus aliases`.

### Task 9: Goldens and full regression

**Files:**
- Modify: schematic golden files containing buses (find with `git grep -l '\[0\.\.' tests` and `git grep -l '{' -- '*.kicad_sch'` in test goldens)

- [ ] **Step 1: Run the full circuit-synth suite** `uv run pytest -q` — expected: only golden-file comparisons involving buses fail; list them.
- [ ] **Step 2: Confirm connectivity** for each failing golden: regenerate, then compare `kicad-cli sch export netlist` of old and new — expected: identical nets.
- [ ] **Step 3: Regenerate** those schematic goldens (use the repo's existing regeneration script or test flag; netlist goldens must not change — `git diff --stat -- '*.net'` shows nothing).
- [ ] **Step 4: Run** `uv run pytest -q` and, in kicad-sch-api, `uv run pytest -q` — expected: all green, coverage gates met.
- [ ] **Step 5: Update** `.claude/skills/circuit-synth-board-design/SKILL.md` line 27 (Buses row) to say buses are drawn with bus lines and entries, stubs at sheet boundaries and between groups, and pin-row wiring with `draw_wires=True`.
- [ ] **Step 6: Commit:** `test: Regenerate bus schematic goldens; document drawn buses`.
