# Longer fan wires for two-pin nets Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a fan-out wire reach 90 mm when its net has exactly two pins on the sheet, keeping 60 mm for every other fan wire.

**Architecture:** `fanout.allocate_fan` takes one length cap per candidate instead of one shared cap; `layout.place_fans` picks each candidate's cap from the pin count of its net. Nothing else changes.

**Tech Stack:** Python 3.13, pytest, KiCad symbol library, `kicad-cli`.

**Spec:** `docs/superpowers/specs/2026-11-21-longer-fan-wires-design.md`

## Global Constraints

- `FAN_MAX_LENGTH = 60.0` mm (unchanged); new `FAN_MAX_LENGTH_SOLE: float = 90.0` mm, both in `fanout.py`.
- A candidate gets `FAN_MAX_LENGTH_SOLE` only if `sat.net` has exactly two pins in the sheet's `nets` (`NetInfo.pins`); pins on other sheets are not counted.
- With every cap equal to `FAN_MAX_LENGTH`, `allocate_fan` output must equal today's.
- `MAX_JOIN_LENGTH`, `MAX_LINK_LENGTH`, `LANE_PITCH`, slot rows: unchanged. Label-mode output unchanged.
- Failure mode is always "leave the pin to a label"; never a doubtful wire.
- Type hints and docstrings on every function; no emojis in logs; black and isort clean.
- Test command (pytest-env must be disabled; this checkout's default symbol dir lacks `Connector_Generic`), written `PYTEST <paths>` below:
  `KICAD_SYMBOL_DIR=/nix/store/dh45qzljk72c4xpxdxl9zjm1rly1cv3s-kicad-symbols-5a6700bbb3/share/kicad/symbols .venv/bin/python -m pytest <paths> -p no:env -o addopts="" --tb=short`
  Baseline on `main` (42f70cc): **350 passed** for `tests/unit/kicad/local_wiring tests/generation`.
- Commits: `feat:`/`test:`/`docs:` prefix, no issue numbers, end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

- A two-pin candidate kept at 60–90 mm must not push a 60 mm-capped neighbour into a touching or overlapping path: the property test runs with mixed caps. Task 1.
- The drop loop must judge each candidate against its own cap. A 75 mm two-pin path is fine while a 61 mm many-pin one is dropped, even though the two-pin path is longer. Task 1.
- A net with two pins on this sheet that also leaves the sheet still counts as two-pin (it keeps its label on the fan wire). Task 2.
- A three-pin net whose third pin is a part outside the group (for example a test point) keeps the 60 mm cap. Task 2.
- Existing fan assertions that hard-code `FAN_MAX_LENGTH` must check the candidate's own cap instead, not be loosened to 90 for every candidate. Task 2.

---

### Task 1: Per-candidate caps in `fanout.py`

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/local_wiring/fanout.py` (`FAN_MAX_LENGTH_SOLE`, `_build`, `allocate_fan`)
- Test: `tests/unit/kicad/local_wiring/test_fanout.py`

**Interfaces:**
- Produces: `FAN_MAX_LENGTH_SOLE: float = 90.0`.
- Produces: `allocate_fan(hub_points: Sequence[Point], sizes: Sequence[float], outward: Tuple[int, int], edge: float, max_lengths: Optional[Sequence[float]] = None) -> List[Optional[FanSlot]]`. `max_lengths[i]` is the cap for `hub_points[i]`. `None` means `FAN_MAX_LENGTH` for every candidate. A length different from `len(hub_points)` raises `ValueError`. The `max_length` keyword is removed.
- Produces: `_build(order, hub_points, sizes, outward, edge, max_lengths: Sequence[float])`. "Worst" is the longest path among the candidates over their own cap, with the same 1e-6 tolerance and the same tie rule (`>=`).

- [ ] **Step 1: Write the failing tests** in `test_fanout.py`
  - Update `test_over_length_candidate_is_none` to pass `max_lengths=[25.0] * len(ROWS_12)` (behaviour unchanged).
  - `test_default_caps_equal_explicit_sixty`: for each `outward` in `OUTWARDS`, `allocate_fan(pts, sizes, outward, edge)` equals `allocate_fan(..., max_lengths=[FAN_MAX_LENGTH] * n)` for the `ROWS_12` scenario.
  - `test_own_cap_keeps_a_longer_candidate`: in the `ROWS_12` scenario with `(1, 0)`:
    - With all caps 25.0, candidate `k` is `None`.
    - Choose `k` as the last index, which `test_over_length_candidate_is_none` already shows is dropped at 25.0.
    - Set only `max_lengths[k] = 500.0`: candidate `k` gets a slot whose path length exceeds 25.0.
    - Every other non-`None` slot has a path length <= 25.0 + 1e-6.
  - `test_drop_loop_uses_own_cap`: two candidates whose uncapped paths are A > B.
    - Use caps A + 1 and B - 1.
    - Assert A keeps its slot and B is `None`.
    - Rows and edge are your choice; derive A and B from an uncapped call (`max_lengths=[1e9, 1e9]`).
  - `test_wrong_cap_count_raises`: `allocate_fan(pts, sizes, (1, 0), edge, max_lengths=[60.0])` with two points raises `ValueError`.
  - Extend `test_shared_lanes_never_touch` with mixed caps:
    - Each scenario draws per-candidate caps from {60.0, 90.0, 500.0}.
    - The no-touch and on-grid assertions are unchanged.
    - Every non-`None` slot's path length is <= its own cap + 1e-6.

- [ ] **Step 2: Run to verify failure**

Run: `PYTEST tests/unit/kicad/local_wiring/test_fanout.py`
Expected: FAIL (`max_lengths` unexpected keyword; `FAN_MAX_LENGTH_SOLE` not importable)

- [ ] **Step 3: Implement** the interfaces above. Keep `FAN_MAX_LENGTH` as the default. Raise `ValueError` with a message naming both lengths.

- [ ] **Step 4: Run to verify pass**

Run: `PYTEST tests/unit/kicad/local_wiring/test_fanout.py`
Expected: PASS. `layout.py` still calls `allocate_fan(points, sizes, side, edge)` and must keep working unchanged.

- [ ] **Step 5: Commit** `feat: Give each fan-out candidate its own length cap`

---

### Task 2: Two-pin nets get the 90 mm cap in `layout.py`

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/local_wiring/layout.py` (`place_fans` inside `layout_group`)
- Modify: `tests/unit/kicad/local_wiring/local_wiring_cases.py` (new builder `wide_header_shared`, registered next to `wide_header`)
- Test: `tests/unit/kicad/local_wiring/test_layout.py`, `tests/generation/test_local_wiring_e2e.py`

**Interfaces:**
- Consumes: `allocate_fan(..., max_lengths=...)`, `FAN_MAX_LENGTH`, `FAN_MAX_LENGTH_SOLE` from Task 1.
- Produces: `fan_cap(net: str, nets: List[NetInfo]) -> float` in `layout.py`. It returns `FAN_MAX_LENGTH_SOLE` when the net named `net` has exactly two pins in `nets`, else `FAN_MAX_LENGTH`. Import the constants from `fanout` inside the function, as `place_fans` does, to avoid the circular import.
- Produces: `wide_header_shared(n: int = 12)` in `local_wiring_cases.py`. It is `wide_header(n)` with one extra pin on each `vdd_io_c_1v8_i` net: pin 1 of a one-pin part `TPi`, symbol `Connector:TestPoint`. So each of those nets has three pins, and `TPi` belongs to no group.

- [ ] **Step 1: Write the failing tests**
  - `test_fan_cap_counts_sheet_pins` (`test_layout.py`): call `fan_cap` on hand-built `NetInfo` lists.
    - Two pins: `FAN_MAX_LENGTH_SOLE`.
    - Three pins: `FAN_MAX_LENGTH`.
    - One pin: `FAN_MAX_LENGTH`.
    - Net absent: `FAN_MAX_LENGTH`.
  - `test_two_pin_fan_may_exceed_sixty`: `group, lib, nets, layout = wide_header()`.
    - At least one `layout.fan` path is longer than `FAN_MAX_LENGTH`.
    - Every path is <= `FAN_MAX_LENGTH_SOLE` + 1e-6.
  - `test_shared_net_fan_stays_at_sixty`: `wide_header_shared()`.
    - Every `layout.fan` path is <= `FAN_MAX_LENGTH` + 1e-6.
    - `len(layout.fan)` is less than `len(wide_header().fan)`. Same hub geometry; only the nets' pin counts differ.
  - Change `_assert_fan_paths_join_pins` to take `nets`. Its length assertion becomes `<= fan_cap(sat.net, nets) + 1e-6`. Update its callers.
  - `test_wide_header_wires_the_fanned_nets` (e2e):
    - Raise the floor from 5 to the wired count you measure after Step 3, provided it is higher than 5.
    - Fix the docstring, which still says "The 60 mm wire cap".

- [ ] **Step 2: Run to verify failure**

Run: `PYTEST tests/unit/kicad/local_wiring/test_layout.py`
Expected: FAIL (`fan_cap` missing; no fan path longer than 60 mm)

- [ ] **Step 3: Implement** `fan_cap`. In `place_fans`, pass `max_lengths=[fan_cap(s.net, nets) for s, _ in cands]` to `allocate_fan`. It must be recomputed with `cands` on every pass of the drop loop, because the list shrinks.

- [ ] **Step 4: Run to verify pass**

Run: `PYTEST tests/unit/kicad/local_wiring tests/generation`
Expected: PASS, at 350 plus the new tests. Label-mode goldens unchanged. If any other existing test or golden changes, stop and report it rather than editing the expectation.

- [ ] **Step 5: Commit** `feat: Allow 90 mm fan wires on two-pin nets`

---

### Task 3: Re-measure on the real board

**Files:**
- Modify: `docs/superpowers/specs/2026-11-20-fan-out-wiring-design.md` (add a dated subsection "After longer fan wires for two-pin nets" to "Measured result")

- [ ] **Step 1: Generate** the XZU65 board from `/home/oni/work/pcb_design_test` (read-only) in wire mode and label mode.
  - Use fresh scratch directories under the scratchpad, with `circuit_synth.kicad.sch_gen.local_wiring` at DEBUG.
  - Set `KICAD_SYMBOL_DIR`/`KICAD_FOOTPRINT_DIR` to the project's `xzu65_base_board/symbols` and `/footprints`, and `PYTHONPATH` to the project.
  - Use the project's `.venv/bin/python` and `generate_pcb=False`, with `draw_wires` True or False.
  - Do not use `rm -rf`. Each run needs a new, empty directory, because an existing project triggers the update path.
- [ ] **Step 2: Count:**
  - wires and wired pins per group (from the `Group X:` INFO lines);
  - strap resistors wired of 25 on `lan9645_switch`, naming the ones still labelled;
  - the longest fan wire;
  - the fan-out "placed N of M" per hub.
  - Expected from the design's scratch measurement: U11 48 wired pins (was 43), U12 14 (unchanged), all groups 165 (was 160), R32/R33/R40/R42 newly wired, R23 newly labelled.
- [ ] **Step 3: Verify:**
  - The netlist from `kicad-cli sch export netlist` against the circuit (oracle helpers `kicad_pin_partition`, `python_pin_partition` in `tests/generation/kicad_oracle.py`) matches with zero differences.
  - The `kicad-cli sch erc` error count in wire mode is no higher than in label mode.
  - No group has fewer wired pins than the baseline (U11 43, U12 14, U13 8, U14 3, power groups as logged in the previous measurement).
- [ ] **Step 4: Record the numbers** in the design doc. If a group lost wired pins or the oracle differs, say so and why. Don't adjust the criterion.
- [ ] **Step 5: Commit** `docs: Record the fan-out result after longer fan wires`
