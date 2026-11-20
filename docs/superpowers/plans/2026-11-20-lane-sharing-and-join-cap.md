# Lane sharing and join cap Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let fan-out jogs with disjoint vertical spans share a lane, and cap step-2 island joins at 60 mm.

**Architecture:** `fanout._build` replaces index-ordered lanes with a longest-path lane layering over overlapping spans (pure function `_lane_depths`). `wires._join` skips candidate paths longer than `MAX_JOIN_LENGTH`.

**Tech Stack:** Python 3.13, pytest, KiCad symbol library, `kicad-cli`.

**Spec:** `docs/superpowers/specs/2026-11-20-lane-sharing-and-join-cap-design.md`

## Global Constraints

- Lane layering rule (verbatim from the spec): `d_j = 0` if no later candidate overlaps j, else `d_j = 1 + max(d_k)` over later k overlapping j; processed from the last candidate backwards. Overlap = closed spans `[row, slot]` intersect (touching endpoints overlap).
- Lane x = `base + sign * d * LANE_PITCH`; column = `base + sign * lanes * LANE_PITCH`, `lanes = max d + 1`. When every span overlaps, output must equal today's.
- `MAX_JOIN_LENGTH = 60.0` mm, measured with `router.path_length`; applies to every step-2 join.
- Label mode output unchanged; failure mode is always "leave the pin to a label"; never a doubtful wire.
- Type hints and docstrings on every function; no emojis in logs; black and isort clean.
- Test command (pytest-env must be disabled; this checkout's symbol dir lacks `Connector_Generic`). Baseline on this branch: **340 passed** for `tests/unit/kicad/local_wiring tests/generation`.
  `KICAD_SYMBOL_DIR=/nix/store/dh45qzljk72c4xpxdxl9zjm1rly1cv3s-kicad-symbols-5a6700bbb3/share/kicad/symbols .venv/bin/python -m pytest <paths> -p no:env -o addopts="" --tb=short` (written `PYTEST <paths>` below).
- Commits: `feat:`/`test:`/`docs:` prefix, no GitHub issue numbers, end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.

## Review Focus

- Two candidates on a shared lane must never touch or overlap (randomised property test, all four directions). Task 1.
- Touching span endpoints (`[0, 7.62]` and `[7.62, 15.24]`) count as overlapping. Task 1.
- A far third pin on a fanned net is labelled while the fan wire stays; a near one still joins. Task 2.
- A join at exactly the cap is accepted; one grid step over it is not. Task 2.

---

### Task 1: Lane sharing in `fanout.py`

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/local_wiring/fanout.py` (`_build`, new `_lane_depths`)
- Test: `tests/unit/kicad/local_wiring/test_fanout.py`

**Interfaces:**
- Consumes: existing `_slot_rows`, `_build`, `allocate_fan` signatures (unchanged).
- Produces: `_lane_depths(spans: Sequence[Tuple[float, float]]) -> List[int]`: `spans[n] = (row, slot)` of the n-th jogged candidate in sorted order (row <= slot); returns depth per candidate (0 = innermost). `allocate_fan`'s signature and result shape do not change.

- [ ] **Step 1: Write the failing tests** in `test_fanout.py`:
  - `test_lane_depths_disjoint_spans_share_depth_zero`: `_lane_depths([(0, 7.62), (20.32, 27.94)]) == [0, 0]`.
  - `test_lane_depths_overlapping_spans_nest`: `_lane_depths([(0, 7.62), (2.54, 15.24), (5.08, 22.86)]) == [2, 1, 0]`.
  - `test_lane_depths_mixed`: `_lane_depths([(0, 7.62), (2.54, 10.16), (30.48, 38.1)]) == [1, 0, 0]`.
  - `test_lane_depths_touching_endpoints_overlap`: `_lane_depths([(0, 7.62), (7.62, 15.24)]) == [1, 0]`.
  - `test_disjoint_clusters_use_fewer_lanes_than_jogs`: via `allocate_fan`, two clusters of three adjacent candidates (rows 2.54 apart, size 4.32) far apart on the cross axis: the number of distinct lane x coordinates among the jogged paths is 3, not 6, and the column coordinate is nearer the hub than with the six candidates in one adjacent run.
  - `test_shared_lanes_never_touch`: property test, `random.Random(seed)` with 200 scenarios over all four `outward` directions: random sorted unique rows (multiples of 1.27, some clustered and some far apart), sizes in [2, 6], `max_length=500`; for every pair of non-`None` slots `_paths_touch` is False and all coordinates are on the 1.27 grid. At least one scenario must produce a shared lane (count scenarios where lane count < jogged count and assert it is > 0).
  The existing tests (`test_later_candidates_get_inner_lanes`, `test_adjacent_candidates_fan_out_without_touching`, ...) must keep passing unchanged.

- [ ] **Step 2: Run to verify failure**

Run: `PYTEST tests/unit/kicad/local_wiring/test_fanout.py`
Expected: FAIL (`_lane_depths` not defined; sharing assertions fail)

- [ ] **Step 3: Implement** `_lane_depths` (backwards pass, O(n^2) is fine) and use it in `_build`: lane x for the n-th jogged candidate = `base + sign * depth * LANE_PITCH`, `lanes = max(depths) + 1` (0 when nothing is jogged), column = `base + sign * lanes * LANE_PITCH`.

- [ ] **Step 4: Run to verify pass**

Run: `PYTEST tests/unit/kicad/local_wiring tests/generation`
Expected: PASS (340 baseline plus the new tests; any golden diff is a bug in this change).

- [ ] **Step 5: Commit** `feat: Let fan-out jogs with disjoint spans share a lane`

---

### Task 2: Cap step-2 joins

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/local_wiring/wires.py` (`MAX_JOIN_LENGTH`, `_join`)
- Test: `tests/unit/kicad/local_wiring/test_wires.py`

**Interfaces:**
- Consumes: `router.path_length(points: List[Point]) -> float`, `router.paths`, `Router.try_path`.
- Produces: `MAX_JOIN_LENGTH: float = 60.0` in `wires.py`; `_join` signature unchanged.

- [ ] **Step 1: Write the failing tests** in `test_wires.py`, modelled on the existing `test_two_islands_on_one_net_are_joined` and `test_unjoinable_island_is_unwired_and_net_labelled` (use `with_layout` and an enlarged `bbox` so the router area is not the limiting factor):
  - `test_far_island_is_labelled_not_joined`: a three-pin signal net whose third pin sits more than 60 mm (Manhattan) from the main island: the two near pins stay wired together, the far pin is not in `wired_pins`, the net has a label anchor, the result is electrically sound.
  - `test_near_island_is_still_joined`: the same net with the third pin moved within 60 mm is joined as today.
  - `test_join_at_the_cap_is_accepted`: place the third pin so the shortest join path is exactly `MAX_JOIN_LENGTH` (import the constant) and assert it is joined; one 1.27 mm step further it is not.
  Verify the first test fails before the code change.

- [ ] **Step 2: Run to verify failure**

Run: `PYTEST tests/unit/kicad/local_wiring/test_wires.py -k "island or join"`
Expected: FAIL (`MAX_JOIN_LENGTH` missing / far island still joined)

- [ ] **Step 3: Implement** `MAX_JOIN_LENGTH` and, in `_join`, skip any path from `_paths(p, q)` whose `path_length` exceeds `MAX_JOIN_LENGTH` (with a 1e-6 tolerance) before calling `try_path`; log the skip at DEBUG.

- [ ] **Step 4: Run to verify pass**

Run: `PYTEST tests/unit/kicad/local_wiring tests/generation`
Expected: PASS. If an existing test or golden changes because it relied on a join over 60 mm, stop and report it rather than editing the expectation.

- [ ] **Step 5: Commit** `feat: Cap island joins at 60 mm so long ones stay labels`

---

### Task 3: Re-measure on the real board

**Files:**
- Modify: `docs/superpowers/specs/2026-11-20-fan-out-wiring-design.md` ("Measured result" section: add a dated subsection "After lane sharing and the join cap")

- [ ] **Step 1: Generate** the XZU65 board from `/home/oni/work/pcb_design_test` (read-only) in wire mode and label mode in fresh scratch directories under the scratchpad, with `local_wiring` DEBUG logs on, exactly as in the previous measurement (`KICAD_SYMBOL_DIR`/`KICAD_FOOTPRINT_DIR` set to the project's `symbols`/`footprints`, `PYTHONPATH` the project, the project's `.venv/bin/python`, `generate_pcb=False, draw_wires=True`). Do not use `rm -rf`.
- [ ] **Step 2: Count**: wires per sheet; strap resistors wired of 25 on `lan9645_switch`; for the unwired ones the limiting reason; the longest step-2 join anywhere (none above 60 mm); lanes used per hub side.
- [ ] **Step 3: Verify**: netlist from `kicad-cli sch export netlist` against the circuit (oracle helpers `kicad_pin_partition`, `python_pin_partition`) matches with zero differences; `kicad-cli sch erc` error count in wire mode no higher than label mode.
- [ ] **Step 4: Record the numbers** in the design doc. The criterion is "no worse than 16 of 25 and no join over 60 mm"; if it is worse, say so and why rather than adjusting the criterion.
- [ ] **Step 5: Commit** `docs: Record the fan-out result after lane sharing and the join cap`
