# Fan-out wiring (phase 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Wire the satellites of a large hub that today fall back to labels, by placing them in a fan-out column beside the hub and joining each to its pin with a short one-jog wire.

**Architecture:** A pure geometry function (`fanout.allocate_fan`) turns hub pin points into slot positions and Z-paths. `layout_group` calls it for stub satellites it could not place inline and records the paths on `GroupLayout.fan`. `route_group` adds those paths through the existing collision-checked `Router.try_path`. Every failure falls back to a label.

**Tech Stack:** Python 3.13, pytest, KiCad symbol library, `kicad-cli` (connectivity oracle and ERC).

**Spec:** `docs/superpowers/specs/2026-11-20-fan-out-wiring-design.md` (phase 1 only; phase 2, the keepout rebuild, gets its own plan).

## Global Constraints

- Label mode (`draw_wires=False`) output is byte-for-byte unchanged; groups with no collision-demoted stub satellite lay out and route exactly as before.
- All coordinates stay on the 1.27 mm grid (`geometry.GRID`); lanes and slot pitch are multiples of 2.54 mm.
- Fan constants: `LANE_PITCH = 2.54`, `FAN_MAX_LENGTH = 60.0` (mm, total Manhattan length of one wire), slot pitch = satellite rectangle cross-axis extent + `CLEARANCE` (1.27), rounded up to 2.54.
- The failure mode is always "leave the pin to a label", never a doubtful wire.
- Type hints and docstrings on every function; no emojis in log text; black and isort clean (`black`, `isort` before each commit).
- Test command (this checkout's `tests/test_data/kicad_symbols` lacks `Connector_Generic`, and pytest-env pins it, so disable that plugin). Baseline before any change: **279 passed**.
  `KICAD_SYMBOL_DIR=/nix/store/dh45qzljk72c4xpxdxl9zjm1rly1cv3s-kicad-symbols-5a6700bbb3/share/kicad/symbols .venv/bin/python -m pytest <paths> -p no:env -o addopts="" --tb=short`
  Below this is written `PYTEST <paths>`.
- Commits: `feat:`/`test:`/`docs:` prefix, no GitHub issue numbers, end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.

## Review Focus

- A hub with pins on **both sides** (e.g. `Connector_Generic:Conn_02x06_Odd_Even`) fans each side independently. Test in Task 2.
- A hub side whose outward direction is vertical (pins on the top or bottom edge) must use the swapped axes. Test in Task 1.
- A chain member hanging off a fan candidate, or a satellite on two hub pins, stays demoted without crashing. Test in Task 2.
- A stored fan path that no longer matches its pins (scattered placement) is ignored, never drawn. Test in Task 3.
- `draw_wires=False` and existing fixtures unchanged. Covered by the full baseline run in Task 4.

---

### Task 1: Pure fan-out geometry

**Files:**
- Create: `src/circuit_synth/kicad/sch_gen/local_wiring/fanout.py`
- Test: `tests/unit/kicad/local_wiring/test_fanout.py`

**Interfaces:**
- Consumes: `geometry.GRID`, `geometry.snap`, `layout.CLEARANCE`, `router.Point`.
- Produces:
  - `LANE_PITCH: float = 2.54`, `FAN_MAX_LENGTH: float = 60.0`
  - `@dataclass(frozen=True) class FanSlot: pin_point: Point; path: Tuple[Point, ...]` (`pin_point` is where the satellite's own pin lands; `path` runs hub pin point to `pin_point`, 2 points if straight, 4 if jogged)
  - `allocate_fan(hub_points: Sequence[Point], sizes: Sequence[float], outward: Tuple[int, int], edge: float, max_length: float = FAN_MAX_LENGTH) -> List[Optional[FanSlot]]`. Result is in the order of `hub_points`; `None` means no slot. `sizes[i]` is candidate i's rectangle extent along the cross axis; `edge` is the coordinate, on the outward axis, of the free edge of the side.

- [ ] **Step 1: Write the failing tests** in `test_fanout.py`. Build candidates as hub points on one side at a 2.54 pitch, with `sizes = 4.32`, `edge` 20 mm beyond the pins. Tests:
  - `test_spaced_candidates_get_straight_paths`: points 7.62 apart, all paths have 2 points, each `pin_point` is on its hub row.
  - `test_adjacent_candidates_fan_out_without_touching`: 12 points 2.54 apart; every result is a `FanSlot`; slot rows increase with index and differ by at least 7.62; no two paths share any point or overlap (write a `_paths_touch(a, b)` helper that tests every segment pair, collinear overlap included); all coordinates on the 1.27 grid.
  - `test_later_candidates_get_inner_lanes`: among jogged paths the lane coordinate gets nearer the hub as the index grows.
  - `test_over_length_candidate_is_none`: `max_length=25` makes the far candidates `None` and leaves the others valid and untouched.
  - `test_every_outward_direction`: parametrize `outward` over `(-1,0),(1,0),(0,-1),(0,1)` by building the same scenario with x and y swapped/negated; the same assertions hold, and every `pin_point` lies beyond `edge` in the outward direction.

- [ ] **Step 2: Run to verify failure**

Run: `PYTEST tests/unit/kicad/local_wiring/test_fanout.py`
Expected: FAIL (`ModuleNotFoundError: ...fanout`)

- [ ] **Step 3: Implement `fanout.py`.** The algorithm:
  1. Pick axes: outward axis is x when `outward[0] != 0`, else y; the other axis is the cross axis, increasing coordinate is "forward". Sort candidates by cross coordinate.
  2. Slot rows by forward push: first slot = its pin row; each next slot = `max(own row, previous slot + pitch)` where `pitch = ceil((size_prev/2 + size_this/2 + CLEARANCE) / 2.54) * 2.54`.
  3. Candidates whose slot equals their row take a straight path. The others (the jogged ones, in sorted order) get lane coordinates `edge + s*CLEARANCE + k*LANE_PITCH` along the outward axis, with `s` the outward sign and `k` counting down, so the first jogged candidate gets the outermost lane and the last the innermost. The column (the satellite's pin) is one `LANE_PITCH` beyond the outermost lane. Straight candidates use the same column coordinate.
  4. A candidate whose path length exceeds `max_length` is `None`; drop it and recompute until no candidate is dropped (dropping one frees a lane and a slot row).
  5. Round all coordinates with `snap`.

- [ ] **Step 4: Run to verify pass**

Run: `PYTEST tests/unit/kicad/local_wiring/test_fanout.py`
Expected: PASS

- [ ] **Step 5: Commit** `feat: Add fan-out slot and lane allocation`

---

### Task 2: Fan-out in `layout_group`

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/local_wiring/layout.py` (`GroupLayout`, `layout_group`, `translate`)
- Modify: `tests/unit/kicad/local_wiring/local_wiring_cases.py` (new builders, `GROUP_FIXTURES`)
- Test: `tests/unit/kicad/local_wiring/test_layout.py`

**Interfaces:**
- Consumes: `fanout.allocate_fan`, `fanout.FanSlot` (Task 1); existing `layout_group`, `_facing_rotation`, `_lib_pin`, `symbol_rect`.
- Produces:
  - `GroupLayout.fan: Dict[str, Tuple[Point, ...]]` (default empty): per fan satellite reference, its wire path in layout coordinates. `translate` shifts every point by the snapped (dx, dy).
  - Builders in `local_wiring_cases.py`: `wide_header(n: int = 12, net_prefix: str = "vdd_io_c_1v8_")` returns `build(...)` for `Connector_Generic:Conn_01x{n:02d}` hub `J1` with `R1..Rn`, each `Ri` pin 1 on net `f"{net_prefix}{i}"` with `J1` pin `i`, pin 2 on `f"OUT_{i}"`; `two_sided_header()` the same on `Connector_Generic:Conn_02x06_Odd_Even` with 12 resistors. Add `"wide_header": wide_header, "two_sided_header": two_sided_header` to `GROUP_FIXTURES`.

- [ ] **Step 1: Write the failing tests** in `test_layout.py`:
  - `test_wide_header_places_every_satellite_in_a_fan`: `wide_header()` has `layout.demoted == set()`, `len(layout.fan) == 12`, each fan path starts at the hub pin point and ends at the satellite's own pin point (use `pin_position`).
  - `test_fan_satellites_never_overlap_anything`: no two placed rects (via the module's `placed_rects` helper) intersect with `CLEARANCE`, and every fan satellite's rect lies beyond the hub rect on the hub pin's outward side.
  - `test_two_sided_header_fans_each_side`: `two_sided_header()` has fan paths whose first segment leaves the hub in both `+x` and `-x`.
  - `test_groups_without_collisions_have_no_fan`: for every builder in the old fixture list (`divider`, `ldo_decoupling`, `adjacent_pins`, ...), `layout.fan == {}`.
  - `test_fan_translate_shifts_paths`: `translate(layout, 5.08, -2.54)` moves each path point by exactly that.
  - `test_chain_off_a_fan_candidate_stays_demoted`: a `wide_header(n=4)` variant with a capacitor chained to `R1` pin 2 has it in `layout.demoted` and does not raise.

- [ ] **Step 2: Run to verify failure**

Run: `PYTEST tests/unit/kicad/local_wiring/test_layout.py`
Expected: FAIL (`wide_header` not defined / `GroupLayout` has no `fan`)

- [ ] **Step 3: Implement.**
  - `GroupLayout` gains `fan: Dict[str, Tuple[Point, ...]] = field(default_factory=dict)`; `translate` copies it shifted.
  - In `layout_group`'s satellite loop, a stub satellite whose anchor is the hub and that hits the existing "collides at every stub length" case is appended to `fan_candidates` instead of `demoted`.
  - After the loop and before `_validate`: group `fan_candidates` by `pin_outward(0, hub_pin)` of their anchor. For each side compute `edge`: the furthest outward extent of the hub's collision rect (computed with all of the side's candidates counted as wired, so their labels are suppressed) and of every already placed rect, on that side. Call `allocate_fan` with the hub pin points and each candidate's rect extent across the side (`rect(ref, rot, wired)` with its facing rotation). For each non-`None` slot: place the satellite so its own pin lands on `slot.pin_point` (`x = pin_point.x - px`, `y = pin_point.y - py` as in the inline code), keep it if `free(...)`, else demote; add it to `order` and record `fan[ref] = slot.path`. Candidates with `None` or no facing rotation are demoted with a `logger.debug`.
  - Add `logger.info("Fan-out placed %d of %d satellites on %s", ...)` per hub.

- [ ] **Step 4: Run to verify pass**

Run: `PYTEST tests/unit/kicad/local_wiring`
Expected: PASS, including every pre-existing layout and wires test.

- [ ] **Step 5: Commit** `feat: Place stub satellites that cannot sit in line in a fan-out column`

---

### Task 3: Route the fan paths

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/local_wiring/wires.py` (`route_group`)
- Test: `tests/unit/kicad/local_wiring/test_wires.py`

**Interfaces:**
- Consumes: `GroupLayout.fan` (Task 2); existing `Router.try_path`, `placed_pin`.
- Produces: no new public names; `route_group` additionally wires fan satellites.

- [ ] **Step 1: Write the failing tests** in `test_wires.py`:
  - `test_wide_header_every_net_is_wired`: `route_group` on `wide_header()` with `NEVER` returns a `WiringResult` where all 12 `J1`/`Ri` pin pairs are in `wired_pins` and no net needs a label; `assert_wiring_is_electrically_sound` passes.
  - `test_wide_header_with_net_label_keeps_one_label_per_net`: with `ALWAYS`, one `LabelAnchor` per net.
  - `test_stale_fan_path_is_ignored`: scatter one satellite with `with_layout`, keep `layout.fan`; the pins of that satellite are not in `wired_pins`, nothing raises, wiring stays sound.
  - `test_two_sided_header_is_electrically_sound`.
  The new `GROUP_FIXTURES` entries already pull both builders into the parametrized soundness, foreign-pin and random-placement tests.

- [ ] **Step 2: Run to verify failure**

Run: `PYTEST tests/unit/kicad/local_wiring/test_wires.py`
Expected: FAIL (fan nets unwired)

- [ ] **Step 3: Implement** a step between "stub and chain links" and "remaining pins" in `route_group`: for each satellite in `group.satellites` with `ref in layout.fan`, skip unless the path's first point equals the anchor pin point and its last point equals the own pin point (within `_EPS`) and both pins carry `sat.net`; then `router.try_path(list(path), sat.net)` and on success `router.wired.update((own, anchor))`.

- [ ] **Step 4: Run to verify pass**

Run: `PYTEST tests/unit/kicad/local_wiring`
Expected: PASS

- [ ] **Step 5: Commit** `feat: Route fan-out wires with the collision-checked router`

---

### Task 4: End-to-end fixture and oracle

**Files:**
- Modify: `tests/generation/wiring_fixtures.py` (new circuit, `FIXTURES`)
- Test: `tests/generation/test_local_wiring_e2e.py`

**Interfaces:**
- Consumes: the whole pipeline.
- Produces: fixture `wide_header` (a `@circuit`) in `FIXTURES`: `Connector_Generic:Conn_01x12` as `J1`, twelve `_r(f"R{n}")`, `J1[n] += Net(f"VDD_IO_C_{n}")`, `Rn[1]` on the same net, `Rn[2]` on `Net(f"OUT_{n}")`. Net names are 12 characters so the hub label zone blocks inline placement.

- [ ] **Step 1: Add the fixture and the test** `test_wide_header_is_wired_not_labelled`: generate with `draw_wires=True`; `text.count("(wire") >= 12` and at most 12 of the `VDD_IO_C_*` nets have a label (the nets are internal, so none should). `test_wire_mode_matches_python_netlist` and `test_wiring_adds_no_erc_errors` parametrize over `FIXTURES` and pick the fixture up automatically.

- [ ] **Step 2: Run to verify failure, then implement is already done**

Run: `PYTEST tests/generation -k wide_header`
Expected after Tasks 1-3: PASS. If it fails, fix the cause in layout or wires (not by relaxing the oracle) before continuing.

- [ ] **Step 3: Run the full baseline**

Run: `PYTEST tests/unit/kicad/local_wiring tests/generation`
Expected: all of the 279 baseline tests plus the new ones pass; any golden-file diff means label mode or an old fixture changed, which is a bug.

- [ ] **Step 4: Commit** `test: Add the wide-header fixture to the connectivity oracle`

---

### Task 5: Measure on the real board and record it

**Files:**
- Modify: `docs/superpowers/specs/2026-11-20-fan-out-wiring-design.md` (a "Measured result" section)

- [ ] **Step 1: Generate** the board from `/home/oni/work/pcb_design_test` into a fresh scratch directory with wiring debug logs on (the same script used during the spike: `KICAD_SYMBOL_DIR`, `KICAD_FOOTPRINT_DIR` set to the project's `symbols` and `footprints`, `PYTHONPATH` the project, that project's `.venv/bin/python`, `generate_pcb=False, draw_wires=True`).
- [ ] **Step 2: Count**: wires per sheet; for `lan9645_switch`, how many of the 25 strap resistors are wired, how many were demoted and why (grep "Fan-out placed" and "collides").
- [ ] **Step 3: Verify**: `kicad-cli sch export netlist` of the generated root against the circuit (use the oracle helpers `kicad_pin_partition` and `python_pin_partition`) and `kicad-cli sch erc` error count no higher than label mode.
- [ ] **Step 4: Write the numbers into the design doc.** If the strap count is below 15, record which limit stopped the rest (length cap, lane budget, collision) and propose lane sharing as the next step; do not change the thresholds to match.
- [ ] **Step 5: Commit** `docs: Record the measured fan-out result on the XZU65 board`
