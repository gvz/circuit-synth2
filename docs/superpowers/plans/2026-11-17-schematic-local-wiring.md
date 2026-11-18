# Local Wiring for Generated Schematics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** With `draw_wires=True`, fresh `Circuit.generate_kicad_project()` output draws real wires inside inferred hub-plus-passives groups, falling back to today's labels wherever a wire can't be drawn cleanly.

**Architecture:** A new pure-Python package `circuit_synth/kicad/sch_gen/local_wiring/` infers groups from nets, lays each group out relative to its hub (two-pin parts in line with the hub pin they connect to), and emits wire segments, junctions and label anchors with collision checks. `SchematicWriter` calls it from `_place_components()` (one text-flow item per group) and `_add_pin_level_net_labels()` (skip wired pins, write wires/junctions into `self.schematic._data`). KiCad's own netlist export (`kicad-cli`) is the test oracle.

**Tech Stack:** Python 3.13, pytest, kicad-sch-api 0.5.6 (`_data` dict serialization), `kicad-cli` 10.0.4 (`sch export netlist`, `sch erc`).

**Spec:** `docs/superpowers/specs/2026-11-17-schematic-local-wiring-design.md`

## Global Constraints

- `draw_wires: bool = False` everywhere it appears; with `False`, every generated `.kicad_sch` is unchanged (compared with UUIDs stripped) versus the commit this plan starts from.
- `draw_wires` has no effect on the update/synchronizer path (`main_generator.py:427`, `_update_existing_project`).
- Power nets (`net.is_power`) are never wired; they keep power symbols via the existing `_add_power_symbol` path.
- Only signal connections inside one group on one sheet are wired. Nothing between groups or across sheets.
- Hub = component with ≥ 3 distinct pin numbers in `SymbolLibCache.get_symbol_data(lib_id)["pins"]`; satellite = exactly 2. Multi-unit components and components without pin data are ungrouped.
- All wire endpoints, junctions and pin endpoints lie on the 1.27 mm grid; group translations snap to 2.54 mm.
- Label-mode `_is_net_hierarchical()` keeps returning `True` unconditionally.
- "Does this wired net leave the sheet" = name in `globally_shared_net_names(all circuits)` (same module as `shared_net_names`; true for every name a sheet pin could carry, so it can only keep extra labels, never drop a needed one). Kept labels use today's label type.
- Decoupling (power-only) satellites go in a row below the hub rather than beside the power pin: both ends get power symbols, so a row avoids the symbols colliding with the hub's own power symbol at that pin.
- Tests that need KiCad call `pytest.importorskip`-style skip when `shutil.which("kicad-cli")` is `None`.
- Run tests with KiCad symbols available: `export KICAD_SYMBOL_DIR=/nix/store/dh45qzljk72c4xpxdxl9zjm1rly1cv3s-kicad-symbols-5a6700bbb3/share/kicad/symbols` (CI has KiCad installed).
- No emojis in new log lines (CLAUDE.md). Type hints and docstrings on all new public functions.

## Review Focus

- A satellite whose both pins connect to the same hub (e.g. C across two hub pins): expect one pin as a stub, the other routed or labelled, connectivity intact. → Task 3 `test_satellite_on_two_hub_pins`; Task 7 fixture `bridge_across_hub`, oracle-checked.
- A sheet with two hubs sharing a satellite candidate: deterministic assignment (most shared signal nets, then lowest hub ref). → Task 3 `test_tie_breaks_on_lowest_hub_ref`.
- Wired net that also continues to another group on the same sheet: must keep a label so the other group's pin still joins it. → Task 7 fixture `wired_net_two_groups`, oracle-checked.
- Hub rotated or hub pins on all four sides (connector on left, IC pins top/bottom): direction math must hold for every pin orientation. → Task 2 property test over rotations 0/90/180/270.
- Group larger than the sheet's free area / many groups: text-flow must still place them (A4 → A3 selection) without overlap. → Task 6 test `test_group_items_go_through_text_flow` asserts group bbox passed as one item.

---

### Task 1: KiCad netlist oracle and label-mode golden snapshots

**Files:**
- Create: `tests/generation/kicad_oracle.py`
- Create: `tests/generation/wiring_fixtures.py`
- Create: `tests/generation/test_kicad_oracle.py`
- Create: `tests/generation/golden/` (one `<fixture>/<sheet>.kicad_sch.stripped` per sheet, generated in Step 5)

**Interfaces:**
- Produces:
  - `kicad_pin_partition(root_sch: Path) -> set[frozenset[tuple[str, str]]]` — runs `kicad-cli sch export netlist --format kicadxml -o <tmp>.xml <root_sch>`, parses `<net><node ref= pin=/>`, drops nodes whose `ref` starts with `#`, drops nets with < 2 nodes.
  - `python_pin_partition(json_path: Path) -> set[frozenset[tuple[str, str]]]` — reads the circuit JSON written by `generate_kicad_project()` (`result["json_path"]`): nets at every level (`nets` and recursively `subcircuits[*]`) as `{name: {"nodes": [{"component": ref, "pin": {"number": n}}]}}`, unions nodes by net **name** across levels, dedups, drops nets with < 2 nodes.
  - `generate(fixture: Callable[[], Circuit], out_dir: Path, draw_wires: bool = False) -> GeneratedProject` where `GeneratedProject` is a dataclass `(project_dir: Path, root_sch: Path, json_path: Path, sheets: list[Path])`. Calls `fixture().generate_kicad_project(name, generate_pcb=False, draw_wires=draw_wires)` with cwd = `out_dir` (pass `draw_wires` only when True until Task 4 adds the parameter).
  - `strip_uuids(text: str) -> str` — replaces every `(uuid "...")` and `(uuid ...)` value with `(uuid X)`.
  - `FIXTURES: dict[str, Callable[[], Circuit]]` in `wiring_fixtures.py` with the circuits below.

Fixture circuits (`@circuit` functions, net names as given):

| name | contents |
|---|---|
| `ldo_decoupling` | `Regulator_Linear:AMS1117-3.3` U1; C1 (VIN–GND), C2 (VOUT–GND); nets `VIN`,`VOUT` signal, `GND` power |
| `transistor_switch` | `Device:Q_NPN` Q1; R1 base (`CTRL`–B as net `BASE`), R2 collector pull-up (`+5V` power – C as net `COLL`); E to `GND` |
| `divider_feedback` | `Regulator_Linear:LM317_TO-220` U1; R1 `VOUT`–`ADJ`, R2 `ADJ`–`GND` (3-pin net `ADJ`) |
| `adjacent_pins` | `Connector_Generic:Conn_01x04` J1; R1..R4, each from pin n to its own net `SIG_n`'s other side `OUT_n` |
| `bridge_across_hub` | `Regulator_Linear:LM317_TO-220` U1; C1 between `VOUT` and `ADJ` |
| `two_sheet_shared` | root: `ldo_decoupling`; child sheet `load`: `Device:LED` D1 + `Device:R` R5 on `VOUT`→`LED_A`→`GND` |
| `no_hub` | R1, R2, C1 only (no hub) on nets `A`,`B`,`GND` |

Task 7 adds one more fixture, `wired_net_two_groups`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_label_mode_matches_python_netlist(name, tmp_path):
    proj = generate(FIXTURES[name], tmp_path)
    assert kicad_pin_partition(proj.root_sch) == python_pin_partition(proj.json_path)

def test_oracle_detects_a_missing_connection(tmp_path):
    proj = generate(FIXTURES["divider_feedback"], tmp_path)
    text = proj.root_sch.read_text()
    # delete every ADJ label -> ADJ pins become singletons
    broken = re.sub(r'\(hierarchical_label "ADJ".*?\n  \)\n', "", text, flags=re.S)
    proj.root_sch.write_text(broken)
    assert kicad_pin_partition(proj.root_sch) != python_pin_partition(proj.json_path)

def test_generation_is_deterministic(tmp_path):
    a = generate(FIXTURES["two_sheet_shared"], tmp_path / "a")
    b = generate(FIXTURES["two_sheet_shared"], tmp_path / "b")
    for sa, sb in zip(sorted(a.sheets), sorted(b.sheets)):
        assert strip_uuids(sa.read_text()) == strip_uuids(sb.read_text())
```

- [ ] **Step 2: Run, expect FAIL** — `uv run pytest tests/generation/test_kicad_oracle.py -v` → ImportError on `kicad_oracle`.
- [ ] **Step 3: Implement** `kicad_oracle.py` and `wiring_fixtures.py` per Interfaces. If the regex in `test_oracle_detects_a_missing_connection` doesn't match the formatter's layout, adapt the regex (not the assertion).
- [ ] **Step 4: Run, expect PASS.** If `test_generation_is_deterministic` fails, find the non-UUID nondeterminism and extend `strip_uuids` only if it is a timestamp/path; otherwise stop and report.
- [ ] **Step 5: Write golden snapshots** with a one-off script that, for every fixture, writes `strip_uuids(sheet.read_text())` to `tests/generation/golden/<fixture>/<sheet name>.kicad_sch.stripped`. Add:

```python
@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_label_mode_output_unchanged(name, tmp_path):
    proj = generate(FIXTURES[name], tmp_path)
    for sheet in proj.sheets:
        golden = GOLDEN / name / f"{sheet.name}.stripped"
        assert strip_uuids(sheet.read_text()) == golden.read_text()
```

- [ ] **Step 6: Run whole file, expect PASS.**
- [ ] **Step 7: Commit** — `test: Add KiCad netlist oracle and label-mode golden snapshots`

### Task 2: Pin geometry helpers

**Files:**
- Create: `src/circuit_synth/kicad/sch_gen/local_wiring/__init__.py`, `.../local_wiring/geometry.py`
- Modify: `src/circuit_synth/kicad/sch_gen/schematic_writer.py:1417-1443` (use the helper)
- Test: `tests/unit/kicad/local_wiring/test_geometry.py`

**Interfaces:**
- Produces:
  - `GRID: float = 1.27`; `snap(v: float, grid: float = GRID) -> float` (rounds to grid, then `round(..., 4)`).
  - `pin_position(comp_x: float, comp_y: float, rotation: float, pin: dict) -> tuple[float, float]` — exactly the math at `schematic_writer.py:1417-1443` (lib y flipped, then rotated by `rotation`).
  - `pin_outward(rotation: float, pin: dict) -> tuple[int, int]` — unit axis vector in schematic coordinates pointing away from the body (lib direction `orientation + 180`, y flipped, rotated like `pin_position`).
  - `@dataclass(frozen=True) class Rect: x1: float; y1: float; x2: float; y2: float` with `union(other) -> Rect`, `intersects(other: Rect, clearance: float = 0.0) -> bool`, `contains(x, y) -> bool`, `translated(dx, dy) -> Rect`, `width`, `height`, `center`.
  - `symbol_rect(lib_data: dict, rotation: float, pin_net_map: dict[str, str], include_properties: bool) -> Rect` — `SymbolBoundingBoxCalculator.calculate_bounding_box(...)` converted to schematic coordinates relative to the component origin and rotated; follow the conversion used in `_create_component_units` (`schematic_writer.py:1836`).

- [ ] **Step 1: Failing tests**

```python
R = {"number": "1", "x": 0.0, "y": 3.81, "orientation": 270.0}   # Device:R pin 1
def test_pin_position_matches_writer_math():
    assert pin_position(100, 100, 0, R) == pytest.approx((100, 96.19))

@pytest.mark.parametrize("rot", [0, 90, 180, 270])
@pytest.mark.parametrize("pin", [R, {"number": "2", "x": 0.0, "y": -3.81, "orientation": 90.0},
                                 {"number": "B", "x": -5.08, "y": 0.0, "orientation": 0.0}])
def test_outward_points_away_from_body(rot, pin):
    px, py = pin_position(0, 0, rot, pin)
    dx, dy = pin_outward(rot, pin)
    assert abs(dx) + abs(dy) == 1
    assert px * dx + py * dy > 0          # pin end lies on the outward side of the origin

def test_rect_intersects_with_clearance():
    assert Rect(0, 0, 1, 1).intersects(Rect(1.5, 0, 2, 1), clearance=0.6)
    assert not Rect(0, 0, 1, 1).intersects(Rect(1.5, 0, 2, 1), clearance=0.4)
```

- [ ] **Step 2: Run, expect FAIL** — `uv run pytest tests/unit/kicad/local_wiring/test_geometry.py -v`.
- [ ] **Step 3: Implement `geometry.py`**; replace the inline math in `_add_pin_level_net_labels` with `pin_position(...)`.
- [ ] **Step 4: Run geometry tests and `tests/generation/test_kicad_oracle.py`, expect PASS** (golden unchanged proves the refactor).
- [ ] **Step 5: Commit** — `refactor: Extract schematic pin geometry helpers`

### Task 3: Group inference

**Files:**
- Create: `src/circuit_synth/kicad/sch_gen/local_wiring/groups.py`
- Test: `tests/unit/kicad/local_wiring/test_groups.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class PinRef:
    ref: str
    pin: str            # pin number

@dataclass(frozen=True)
class NetInfo:
    name: str
    is_power: bool
    pins: tuple[PinRef, ...]

@dataclass
class Satellite:
    ref: str
    kind: Literal["stub", "chain", "power"]
    own_pin: str            # satellite pin facing the anchor
    anchor: PinRef          # hub pin (stub/power) or other satellite's free pin (chain)
    net: str                # net joining own_pin and anchor

@dataclass
class Group:
    hub: str
    satellites: list[Satellite]   # in attachment order: stubs, then power, then chains (BFS)

def infer_groups(pin_counts: dict[str, int], nets: list[NetInfo],
                 excluded: set[str]) -> tuple[list[Group], set[str]]:
    """Return (groups sorted by hub ref, ungrouped refs)."""
```

Rules (from spec §1): hub ≥ 3 pins, satellite == 2, `excluded` refs are ungrouped. A satellite joins the hub with the most shared signal nets; if none, the most shared power nets (kind `power`, anchor = hub pin on that power net with the lowest pin number); ties → lowest hub ref (string compare).

Stub anchors — **each hub pin anchors at most one stub**: within a group, assign stub satellites in order of (number of candidate hub pins ascending, ref); each takes its lowest-numbered still-free candidate hub pin (candidates = hub pins on signal nets it shares); `own_pin` = its pin on that net. A satellite with no free candidate left is ungrouped. Its other pin, even if on another hub net, is not a stub — Task 6 routes it or it is labelled. Chains: BFS from each group's satellites over signal nets to not-yet-assigned satellites with no hub connection; anchor = the parent's free pin; each free pin anchors at most one chain.

- [ ] **Step 1: Failing tests** (synthetic data, no KiCad)

```python
def test_divider_gives_each_hub_pin_one_stub(): ...
    # U1(3 pins): ADJ=1, VO=2; R1: 1=VOUT 2=ADJ; R2: 1=ADJ 2=GND(power)
    # R2 has one candidate (U1.1) -> assigned first: stub anchored U1.1, own_pin "1"
    # R1 has two (U1.1, U1.2); U1.1 taken -> stub anchored U1.2, own_pin "1"
def test_decoupling_cap_is_power_kind(): ...       # C1 VIN(power)-GND(power) -> kind "power"
def test_satellite_on_two_hub_pins(): ...          # C1 VOUT-ADJ both hub nets -> one Satellite, stub on U1.1 (own pin on ADJ)
def test_satellite_without_free_hub_pin_is_ungrouped(): ...  # R1, R2 both only on ADJ -> R1 stub, R2 ungrouped
def test_tie_breaks_on_lowest_hub_ref(): ...       # R shared equally by U2 and U1 -> joins U1
def test_chain_member_without_hub_contact(): ...   # U1.2 - R1 - net X - R2 - net Y(no hub) -> R2 chain anchored R1 free pin
def test_no_hub_everything_ungrouped(): ...
def test_excluded_refs_are_ungrouped(): ...
```

Write each with concrete `NetInfo`/`pin_counts` and assert the full `Group` lists.

- [ ] **Step 2: Run, expect FAIL.** — `uv run pytest tests/unit/kicad/local_wiring/test_groups.py -v`
- [ ] **Step 3: Implement `infer_groups`.**
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** — `feat: Infer hub-and-passive groups for local wiring`

### Task 4: `draw_wires` plumbing

**Files:**
- Modify: `src/circuit_synth/core/circuit.py:608` (signature, docstring, pass-through at `:760`)
- Modify: `src/circuit_synth/kicad/sch_gen/main_generator.py:662` (`generate_project` param) and both `SchematicWriter(...)` calls (`:806`, `:910`)
- Modify: `src/circuit_synth/kicad/sch_gen/schematic_writer.py:277` (`__init__(..., draw_wires: bool = False)` → `self.draw_wires`)
- Test: `tests/generation/test_draw_wires_flag.py`

**Interfaces:**
- Produces: `Circuit.generate_kicad_project(..., draw_wires: bool = False)`; `SchematicWriter.draw_wires: bool`.

- [ ] **Step 1: Failing test** — monkeypatch `SchematicWriter.__init__` to record `draw_wires`, generate `two_sheet_shared` with `draw_wires=True`, assert every writer instance (root and child) saw `True`; a second test asserts `False` by default.
- [ ] **Step 2: Run, expect FAIL** (unexpected keyword).
- [ ] **Step 3: Thread the parameter.** Do not pass it to `_update_existing_project`.
- [ ] **Step 4: Run new test + `tests/generation/test_kicad_oracle.py`, expect PASS.**
- [ ] **Step 5: Commit** — `feat: Add draw_wires option to generate_kicad_project`

### Task 5: Group layout

**Files:**
- Create: `src/circuit_synth/kicad/sch_gen/local_wiring/layout.py`
- Test: `tests/unit/kicad/local_wiring/test_layout.py` (uses real `SymbolLibCache` data; needs `KICAD_SYMBOL_DIR`)

**Interfaces:**
- Consumes: `Group`, `Satellite`, `PinRef`, `NetInfo` (Task 3); `pin_position`, `pin_outward`, `symbol_rect`, `Rect`, `snap` (Task 2).
- Produces:

```python
@dataclass
class Placed:
    ref: str
    x: float
    y: float
    rotation: int          # 0/90/180/270

@dataclass
class GroupLayout:
    hub: str
    placed: dict[str, Placed]        # hub at (0, 0), rotation 0
    bbox: Rect                       # union of symbol_rect(include_properties=True) of all placed
    demoted: set[str]                # satellites that could not be placed

def layout_group(group: Group, lib: dict[str, dict], nets: list[NetInfo]) -> GroupLayout
def translate(layout: GroupLayout, dx: float, dy: float) -> GroupLayout
```

`lib` maps ref → `SymbolLibCache` lib_data. Placement rules:
- **stub:** choose rotation r ∈ {0, 90, 180, 270} so `pin_outward(r, own_pin) == -pin_outward(0, hub_pin)`; position so the satellite's `own_pin` endpoint = hub pin endpoint + outward × `STUB` with `STUB = 2.54`.
- **chain:** same rule with the anchor satellite's free pin and its outward direction.
- **power:** rotation 0, placed in a row below the hub's `symbol_rect` (top edge 5.08 below it, 7.62 pitch, left to right in satellite order).
- **collision:** a candidate's `symbol_rect(include_properties=True, pin_net_map=<its unwired pins → net names>)` must not intersect any already-placed rect with clearance 1.27. On collision retry `STUB` = 7.62 then 12.7; still colliding → add to `demoted`, do not place.
- Positions snapped with `snap()`.

- [ ] **Step 1: Failing tests**

```python
def test_stub_resistor_faces_hub_pin():          # divider: R1 own_pin endpoint == U1 ADJ endpoint + outward*2.54
def test_adjacent_pins_never_overlap():         # adjacent_pins: all placed rects pairwise non-intersecting;
                                                 # placed ∪ demoted == {R1..R4}
def test_power_caps_row_below_hub():            # ldo: C1, C2 y > hub rect y2, rotation 0
def test_all_pin_endpoints_on_grid():           # every pin_position of every placed comp is a multiple of 1.27 (tol 1e-3)
def test_translate_moves_everything():
```

- [ ] **Step 2: Run, expect FAIL.** — `uv run pytest tests/unit/kicad/local_wiring/test_layout.py -v`
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** — `feat: Lay out local wiring groups around their hub`

### Task 6: Wire routing within a group

**Files:**
- Create: `src/circuit_synth/kicad/sch_gen/local_wiring/wires.py`
- Test: `tests/unit/kicad/local_wiring/test_wires.py`

**Interfaces:**
- Consumes: `GroupLayout`, `Placed` (Task 5); `Group`, `PinRef`, `NetInfo` (Task 3); geometry (Task 2).
- Produces:

```python
@dataclass(frozen=True)
class Segment:
    x1: float; y1: float; x2: float; y2: float
    net: str

@dataclass
class LabelAnchor:
    net: str
    x: float; y: float
    rotation: float

@dataclass
class WiringResult:
    segments: list[Segment]
    junctions: list[tuple[float, float]]
    wired_pins: set[PinRef]
    labels: list[LabelAnchor]        # one per wired net that needs a label

def route_group(layout: GroupLayout, group: Group, lib: dict[str, dict],
                nets: list[NetInfo], needs_label: Callable[[str], bool]) -> WiringResult
```

Algorithm:
1. For each non-demoted stub/chain satellite: one straight segment anchor endpoint → own_pin endpoint on `net`.
2. For each signal net with further group pins not yet wired (e.g. R1 pin 2 on 3-pin `ADJ`, or C1's second pin in `bridge_across_hub`): for each such pin, candidate paths to the nearest point of the net's existing segments — or, if the net has none yet, to the endpoint of that net's lowest-numbered hub pin — in order: straight (if axis-aligned), horizontal-then-vertical, vertical-then-horizontal. First collision-free candidate wins; a junction is added where its end lands strictly inside an existing segment, or where ≥ 3 wire ends meet at a non-pin point.
3. Collision check for a candidate segment on net N — reject if it: passes through or ends on any pin endpoint of another net (all group components, all pins); overlaps collinearly or touches (endpoint-on-segment) any segment of another net; intersects any placed component's body rect (`symbol_rect(include_properties=False)` shrunk by 0.1 mm).
4. A net with `needs_label(net)` True gets one `LabelAnchor`: a 2.54 mm perpendicular segment from the midpoint of its first segment (side chosen so the stub passes the collision check; try both), label at its free end, rotation pointing away. If neither side fits, **unwire the whole net** (remove its segments/junctions, drop its pins from `wired_pins`).
5. Pins that could not be wired are simply absent from `wired_pins` (the writer labels them).

- [ ] **Step 1: Failing tests** (build layouts via Task 5 on fixtures' data)

```python
def test_divider_adj_net_fully_wired():                   # ADJ: >= 2 segments, all 3 ADJ pins in wired_pins
def test_junction_where_branch_lands_mid_segment():       # synthetic: branch ending strictly inside a segment -> 1 junction there;
                                                          # every junction lies strictly inside some same-net segment or joins >= 3 ends
def test_segments_never_touch_foreign_pins():             # for every fixture group: no segment contains a pin endpoint of another net
def test_label_anchor_when_net_needs_label():             # needs_label=lambda n: True -> one LabelAnchor per wired net
def test_no_label_anchor_for_internal_net():              # needs_label=lambda n: False -> labels == []
def test_unwire_net_when_label_does_not_fit():            # synthetic obstacle around both sides -> net pins not in wired_pins
```

- [ ] **Step 2: Run, expect FAIL.** — `uv run pytest tests/unit/kicad/local_wiring/test_wires.py -v`
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** — `feat: Route wires inside local wiring groups`

### Task 7: Writer integration

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/schematic_writer.py` — `_place_components` (`:791`), `_add_pin_level_net_labels` (`:1335`); add `_plan_local_wiring(self) -> None`
- Modify: `tests/generation/wiring_fixtures.py` — add `wired_net_two_groups`: `divider_feedback` plus a second hub `Connector_Generic:Conn_01x04` J1 with pin 1 on `VOUT`. `VOUT` is wired inside U1's group and also has a pin in J1's group, so it must keep a label.
- Test: `tests/generation/test_local_wiring_e2e.py`

**Interfaces:**
- Consumes: everything from Tasks 2–6; `globally_shared_net_names` (already cached as `self._globally_shared_net_names()`).
- Produces: wiring-mode schematics.

Integration:
- `_plan_local_wiring` (only when `self.draw_wires`): build `NetInfo`s from `self.circuit.nets` (pin identifiers mapped to numbers via `find_pin_by_identifier`), `pin_counts` from distinct pin numbers in lib data, `excluded` = multi-unit refs and refs without lib pin data; run `infer_groups` and `layout_group`; store `self._wiring_groups: list[tuple[Group, GroupLayout]]`.
- `_place_components`: when `draw_wires`, replace each grouped component's text-flow item with one item `GROUP_<hub>` sized `layout.bbox.width × layout.bbox.height`; after `place_with_text_flow`, `translate` each layout so its bbox center = returned center (translation snapped to 2.54), then set every placed component's `position` and `rotation`. Ungrouped components and sheets unchanged. Then run `route_group` per group with `needs_label = lambda n: n in self._globally_shared_net_names() or <n has pins outside this group on this sheet>`; store results.
- `_add_pin_level_net_labels`: skip `(ref, pin)` in any `wired_pins`; for each `LabelAnchor`, emit one label with the same type logic as today (`_is_net_hierarchical`), at the anchor. Append segments to `self.schematic._data["wires"]` as `{"uuid": str(uuid4()), "points": [{"x": x1, "y": y1}, {"x": x2, "y": y2}]}` and junctions to `self.schematic._data["junctions"]` as `{"uuid": ..., "position": {"x": x, "y": y}, "diameter": 0}`.

- [ ] **Step 1: Failing tests**

```python
@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_wire_mode_matches_python_netlist(name, tmp_path):
    proj = generate(FIXTURES[name], tmp_path, draw_wires=True)
    assert kicad_pin_partition(proj.root_sch) == python_pin_partition(proj.json_path)

LABEL = r'\((?:hierarchical_label|label|global_label) "{}"'

def test_divider_adj_is_wired_not_labelled(tmp_path):
    proj = generate(FIXTURES["divider_feedback"], tmp_path, draw_wires=True)
    text = proj.root_sch.read_text()
    assert text.count("(wire") >= 2
    assert not re.search(LABEL.format("ADJ"), text)   # internal, fully wired -> no label
                                                      # (pin names in lib_symbols also contain "ADJ")

def test_shared_net_keeps_one_label(tmp_path):
    proj = generate(FIXTURES["wired_net_two_groups"], tmp_path, draw_wires=True)
    assert re.search(LABEL.format("VOUT"), proj.root_sch.read_text())

def test_adjacent_pins_wire_what_fits(tmp_path):
    proj = generate(FIXTURES["adjacent_pins"], tmp_path, draw_wires=True)
    assert proj.root_sch.read_text().count("(wire") >= 1   # demotion allowed, but not of everything

def test_no_hub_identical_to_label_mode(tmp_path):
    a = generate(FIXTURES["no_hub"], tmp_path / "a")
    b = generate(FIXTURES["no_hub"], tmp_path / "b", draw_wires=True)
    assert strip_uuids(a.root_sch.read_text()) == strip_uuids(b.root_sch.read_text())

def test_group_items_go_through_text_flow(tmp_path, monkeypatch):
    # spy on place_with_text_flow; for divider_feedback expect one "GROUP_U1" item and no "U1_U1"/"R1_U1"/"R2_U1"
```

Add `wired_net_two_groups` to the golden snapshots (re-run Task 1 Step 5 script for that fixture only).

- [ ] **Step 2: Run, expect FAIL.** — `uv run pytest tests/generation/test_local_wiring_e2e.py -v`
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run e2e + `tests/generation/test_kicad_oracle.py` + `tests/unit/kicad/local_wiring/`, expect PASS.** Open one generated `divider_feedback` schematic in `kicad-cli sch export svg` and look at it; note anything ugly in the commit message rather than fixing it here.
- [ ] **Step 5: Commit** — `feat: Draw local wires in generated schematics when draw_wires is set`

### Task 8: ERC comparison and regression sweep

**Files:**
- Modify: `tests/generation/kicad_oracle.py` — add `erc_error_count(root_sch: Path) -> int` (`kicad-cli sch erc --format json --severity-error -o <tmp>.json <root_sch>`, sum violations over all sheets).
- Test: `tests/generation/test_local_wiring_erc.py`

- [ ] **Step 1: Failing test**

```python
@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_wiring_adds_no_erc_errors(name, tmp_path):
    a = generate(FIXTURES[name], tmp_path / "labels")
    b = generate(FIXTURES[name], tmp_path / "wires", draw_wires=True)
    assert erc_error_count(b.root_sch) <= erc_error_count(a.root_sch)
```

- [ ] **Step 2: Run, expect FAIL** (missing `erc_error_count`).
- [ ] **Step 3: Implement `erc_error_count`.** If a fixture then fails on real ERC errors, fix the cause in `local_wiring/` (not the test) and add a unit test reproducing it.
- [ ] **Step 4: Run full suite** — `uv run pytest tests/ -x -q`; expect no new failures compared with a run on the plan's starting commit (record that baseline before starting Task 1).
- [ ] **Step 5: Commit** — `test: Check local wiring adds no KiCad ERC errors`

### Task 9: Property-text legibility inside groups

Added after Task 7's visual check (ruling R17). Task 5 accepted that Reference/Value
property text is excluded from the collision check (ruling R8) — without that, every
satellite was demoted and nothing got wired. The rendered output shows the cost: in
`ldo_decoupling`, C1's "10uF" collides with its own "C1" reference and with the
adjacent GND power symbol; C2 renders as "C2 10uF" over the symbol body. The spec
lists "wires passing through a symbol body or overlapping symbol/label text" as an
anti-goal, and label mode does *not* have this problem, so it is a regression.

Root cause: group satellites are rotated 90°/270° so their pins face the hub, but
KiCad renders property text horizontally regardless of symbol rotation. The default
property offsets (which assume an unrotated symbol) then push text sideways into
neighbours.

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/local_wiring/layout.py` (emit per-member property offsets) or a new `local_wiring/text.py`
- Modify: `src/circuit_synth/kicad/sch_gen/schematic_writer.py` (apply the offsets when writing grouped components)
- Test: `tests/unit/kicad/local_wiring/test_text.py`, plus an e2e assertion

**Interfaces:**
- Produces: for each placed member, the Reference and Value text positions in
  schematic coordinates, chosen so each text rect clears every other member's body
  rect, every wire segment, every power symbol and every other property text in the
  group.

- [ ] **Step 1: Write the failing test** — a geometric check over all fixture groups:
  build the group layout + wiring, compute each member's Reference/Value text rect
  from the chosen offsets, and assert pairwise non-overlap against bodies, segments,
  power symbols and other text rects. It must FAIL on current code (`ldo_decoupling`
  is the known offender).
- [ ] **Step 2: Run, expect FAIL** — `uv run pytest tests/unit/kicad/local_wiring/test_text.py -q -p no:env`
- [ ] **Step 3: Implement.** For a rotated satellite, place Reference/Value
  perpendicular to the stub direction (text stays horizontal); fall back to the
  opposite side when the first choice collides; leave the text where it is today
  when neither side fits (never demote a satellite for a text collision, and never
  change connectivity).
- [ ] **Step 4: Run, expect PASS**, plus `tests/generation tests/unit/kicad/local_wiring`
  green — connectivity, ERC and `test_label_mode_output_unchanged` must be unaffected.
- [ ] **Step 5: Re-render** `ldo_decoupling`, `divider_feedback`, `transistor_switch`
  and `adjacent_pins` in wire mode, look at them, and record in the report that the
  collisions above are gone.
- [ ] **Step 6: Commit** — `fix: Place property text clear of symbols and wires in wired groups`
