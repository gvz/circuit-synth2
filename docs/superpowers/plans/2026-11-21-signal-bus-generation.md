# Signal Bus Generation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let users declare a vector bus in Python (`Bus("DATA", 8)`) and pass it to a subcircuit, so the KiCad schematic gets one bus sheet pin `DATA[0..7]` instead of one pin per member net.

**Architecture:** `Bus` is a thin container of ordinary `Net` objects named `DATA0…DATA7` (like `PinGroup` contains `Pin`s). Each member net carries a frozen `BusRef(name, width, index)`. It travels through the JSON netlist to `circuit_loader` and on to `schematic_writer`, which collapses member sheet pins into one vector pin. In each sheet, members get plain local labels on their pins, plus one vector hierarchical label when the bus crosses into that sheet from its parent. Netlist, PCB and connection code are unchanged because members are normal nets.

**Tech Stack:** Python 3.13, pytest, kicad-sch-api 0.5.5 (no changes needed), kicad-cli 10 for the end-to-end check.

**Spec:** Decisions from the 2026-11-21 session (no separate spec doc):
- Vector buses only (`NAME[0..N-1]`). **No group buses** (`NAME{A B}`).
- **No bus wire stubs**, no bus entries. KiCad matches members to labels by name.
- API: class approach, `Bus("DATA", 8)`, `bus[i]` is a `Net` named `DATA{i}`, iterable, `len()`.
- Verified in KiCad 10 with a hand-edited project: vector sheet pin + vector hierarchical label touching it in the parent + vector hierarchical label in the child + **local** member labels on pins gives a correct netlist. Hierarchical member labels in the child also connect, but add one `hier_label_mismatch` ERC error per member.

## Global Constraints

- Member net name = `f"{bus.name}{index}"`, indices `0..width-1` (KiCad vector member naming).
- Bus label text = `f"{name}[0..{width-1}]"`.
- Bus name must match `^[A-Za-z_][A-Za-z0-9_]*$` and must not end in a digit (`D1` + index 0 would collide with `D10`). Otherwise raise `ValueError`.
- `width` must be an `int >= 1`. Otherwise raise `ValueError`.
- JSON net entry gets `"bus": {"name": str, "width": int, "index": int}` only for member nets. Non-members carry no `"bus"` key (old JSON stays byte-identical).
- No new dependencies. Type hints on all new functions. No emojis in logs.

## Review Focus

1. Bus created in the parent but the child connects only some members (`data[0]`, `data[3]`) → still one full-width pin `DATA[0..7]`; the unused members are just unconnected. Test in Task 4.
2. A single member passed alone (`child(data[2])`) → it collapses to the vector pin too; the netlist is still correct. Test in Task 4.
3. JSON written before this change (no `"bus"` key) → loads exactly as before, with `net.bus is None`. Test in Task 3.
4. Two different buses passed into the same child → two vector pins, sorted by name, no duplicates. Test in Task 4.
5. A plain net that happens to be named like a member (`Net("DATA0")` with no bus) → never collapsed. Test in Task 4.

---

### Task 1: `Bus` and `BusRef` in core

**Files:**
- Create: `src/circuit_synth/core/bus.py`
- Modify: `src/circuit_synth/core/net.py` (`__init__`, `to_dict`, `from_dict`)
- Modify: `src/circuit_synth/core/__init__.py`, `src/circuit_synth/__init__.py` (export `Bus`, `BusRef`)
- Test: `tests/unit/test_bus.py`

**Interfaces:**
- Produces: `BusRef` (frozen dataclass: `name: str`, `width: int`, `index: int`; `label: str` property returning `f"{name}[0..{width-1}]"`; `to_dict() -> dict`; `@staticmethod from_dict(d: dict) -> BusRef`)
- Produces: `class Bus(name: str, width: int)` with `.name`, `.width`, `.label`, `__getitem__(i: int) -> Net`, `__iter__`, `__len__`, `__repr__`
- Produces: `Net.bus: Optional[BusRef]` (default `None`)

- [ ] **Step 1: Write failing tests** (they run inside the existing autouse `mock_active_circuit` fixture, so `Net()` can register):

```python
def test_bus_members_are_named_nets():
    data = Bus("DATA", 8)
    assert len(data) == 8
    assert [n.name for n in data] == [f"DATA{i}" for i in range(8)]
    assert isinstance(data[3], Net)
    assert data[3].bus == BusRef("DATA", 8, 3)
    assert data.label == "DATA[0..7]"

def test_bus_index_out_of_range():
    with pytest.raises(IndexError):
        Bus("A", 2)[2]

@pytest.mark.parametrize("name", ["", "1A", "D1", "DA TA", "A-B"])
def test_bus_rejects_bad_names(name):
    with pytest.raises(ValueError):
        Bus(name, 4)

@pytest.mark.parametrize("width", [0, -1, 2.5])
def test_bus_rejects_bad_width(width):
    with pytest.raises(ValueError):
        Bus("DATA", width)

def test_net_bus_roundtrip():
    net = Bus("ADDR", 4)[1]
    d = net.to_dict()
    assert d["bus"] == {"name": "ADDR", "width": 4, "index": 1}
    assert Net.from_dict(d).bus == BusRef("ADDR", 4, 1)

def test_plain_net_has_no_bus_key():
    assert "bus" not in Net("X").to_dict()
    assert Net.from_dict({"name": "X"}).bus is None
```

- [ ] **Step 2: Run** `uv run pytest -o addopts= tests/unit/test_bus.py -q`. Expected: FAIL, `ImportError: cannot import name 'Bus'`.
- [ ] **Step 3: Implement** `bus.py`. `Bus.__init__` validates, then creates the members eagerly as `Net(f"{name}{i}")` and sets `net.bus = BusRef(name, width, i)` on each. Members register with the active circuit through `Net.__init__`, just like hand-made nets. In `net.py`: `self.bus = None` in `__init__` and `from_dict`; `to_dict` adds `"bus"` only when it is set.
- [ ] **Step 4: Run** the same command. Expected: all pass.
- [ ] **Step 5: Commit** `feat: add Bus class for vector signal buses`

### Task 2: Carry bus info into the JSON netlist

**Files:**
- Modify: `src/circuit_synth/core/netlist_exporter.py:265-274` (the dict built per net in `to_dict`)
- Test: `tests/unit/test_bus.py`

**Interfaces:**
- Consumes: `Net.bus`, `BusRef.to_dict()` (Task 1)
- Produces: `circuit.to_dict()["nets"][name]["bus"] == {"name","width","index"}` for members only

- [ ] **Step 1: Write failing test**

```python
def test_exporter_writes_bus_for_members_only():
    @circuit(name="t")
    def t():
        r = Component(symbol="Device:R", ref="R", value="1k")
        data = Bus("D", 2); other = Net("X")
        r[1] += data[0]; r[2] += other
    nets = t().to_dict()["nets"]
    assert nets["D0"]["bus"] == {"name": "D", "width": 2, "index": 0}
    assert "bus" not in nets["X"]
```

- [ ] **Step 2: Run** it. Expected: FAIL, `KeyError: 'bus'`.
- [ ] **Step 3: Implement.** After building the per-net dict, add `"bus": net_obj.bus.to_dict()` when `net_obj.bus` is not None.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: export bus membership in JSON netlist`

### Task 3: Load bus info in `circuit_loader`

**Files:**
- Modify: `src/circuit_synth/kicad/sch_gen/circuit_loader.py` (`Net.__init__`, `Net.from_dict`, net parsing around lines 262-276)
- Test: `tests/unit/kicad/test_circuit_loader_bus.py`

**Interfaces:**
- Consumes: JSON `"bus"` key (Task 2), `BusRef.from_dict` (Task 1)
- Produces: loader `Net.bus: Optional[BusRef]`

- [ ] **Step 1: Write failing tests.** Reuse the `_write_circuit` helper pattern from `tests/unit/kicad/test_circuit_loader_pin_identifier.py`.
  - `test_loader_reads_bus`: a net `"D1"` with `"bus": {"name": "D", "width": 2, "index": 1}` → `net.bus == BusRef("D", 2, 1)`.
  - `test_loader_without_bus_key` (Review Focus 3): the old-format net dict and the old list format both give `net.bus is None`.
- [ ] **Step 2: Run** `uv run pytest -o addopts= tests/unit/kicad/test_circuit_loader_bus.py -q`. Expected: FAIL, `AttributeError: 'Net' object has no attribute 'bus'`.
- [ ] **Step 3: Implement.** Set `self.bus = None` in loader `Net.__init__`. Include `"bus"` in the `net_dict` built at ~line 268, and in `Net.from_dict` set `net.bus = BusRef.from_dict(b) if b else None`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: load bus membership in schematic circuit loader`

### Task 4: Writer emits vector sheet pins and bus labels

**Files:**
- Create: `src/circuit_synth/kicad/sch_gen/bus_labels.py` (pure helpers, no I/O)
- Modify: `src/circuit_synth/kicad/sch_gen/schematic_writer.py`:
  - `_add_subcircuit_sheets` (~line 1690, right before pin placement): `pin_list = collapse_bus_pins(pin_list, child_nets)`
  - `_add_pin_level_net_labels` (~line 1460, label type choice): a net whose `net.bus` is set gets `LabelType.LOCAL`
  - new method `_add_bus_hierarchical_labels(self) -> None`, called right after `_add_pin_level_net_labels` from wherever that is called in `generate_s_expr`
- Test: `tests/unit/kicad/test_bus_labels.py`

**Interfaces:**
- Consumes: loader `Net.bus` (Task 3), `BusRef.label` (Task 1)
- Produces: `collapse_bus_pins(pin_names: list[str], nets: Iterable[Net]) -> list[str]`, which replaces every member name with its bus label once, keeps plain names, and returns the result sorted
- Produces: `buses_shared_with_parent(circuit, all_subcircuits: dict) -> list[BusRef]`, which returns one `BusRef` per bus (index 0, deduplicated by name, sorted by name) whose member net names also appear in the parent circuit's nets. The parent is the circuit whose `child_instances` lists `circuit.name`. The root circuit has no parent, so the result is `[]`.

- [ ] **Step 1: Write failing tests for the helpers** (use small fake objects with `.name`, `.bus`, `.nets`, `.child_instances`):

```python
def test_collapse_full_bus():        # DATA0..DATA7 + GND -> ["DATA[0..7]", "GND"]
def test_collapse_partial_bus():     # only DATA0, DATA3 shared -> ["DATA[0..7]"]   (Review Focus 1, 2)
def test_collapse_two_buses():       # A0,A1,B0 -> ["A[0..1]", "B[0..2]"]            (Review Focus 4)
def test_plain_net_named_like_member_not_collapsed():  # Net "DATA0", bus=None -> ["DATA0"]  (Review Focus 5)
def test_shared_buses_root_is_empty():
def test_shared_buses_child_with_parent_net():  # child has D0 (bus D,2); parent has D0 -> [BusRef("D",2,0)]
def test_shared_buses_internal_bus_not_shared(): # bus only inside child -> []
```

- [ ] **Step 2: Run** `uv run pytest -o addopts= tests/unit/kicad/test_bus_labels.py -q`. Expected: FAIL, `ModuleNotFoundError`.
- [ ] **Step 3: Implement** both helpers in `bus_labels.py`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Wire the helpers into the writer.**
  - Sheet pins: the sheet-edge label loop already uses the pin name as label text, so a collapsed name produces both the vector pin and the vector edge label with no further change.
  - Member pin labels: `LOCAL` when `net.bus` is set.
  - `_add_bus_hierarchical_labels`: for each `BusRef` from `buses_shared_with_parent(self.circuit, self.all_subcircuits)`, add one hierarchical label with text `ref.label`, shape `"bidirectional"`, rotation `180.0`, at `(12.7, 12.7 + 2.54 * k)`. Write it into `self.schematic._data["hierarchical_labels"]` the same way `_add_pin_level_net_labels` does, with justify from `calculate_hierarchical_label_justify`.
- [ ] **Step 6: Run** the full unit suite: `uv run pytest -o addopts= -W ignore -q --continue-on-collection-errors tests/unit tests/test_hierarchical_synchronizer.py`. Expected: the same 8 failures and 4 collection errors as the 2026-11-21 baseline, and no new failures.
- [ ] **Step 7: Commit** `feat: generate vector bus sheet pins and labels`

### Task 5: End-to-end check with kicad-cli

**Files:**
- Test: `tests/e2e/test_bus_generation.py`

**Interfaces:**
- Consumes: the whole pipeline (`generate_kicad_project`)

- [ ] **Step 1: Write the test.** Skip if `shutil.which("kicad-cli")` is None. In `tmp_path`, build a top circuit with `data = Bus("D", 2)`, a 10k resistor on each member and a child `@circuit` that takes `data` and puts a 1k resistor on each member. Call `generate_kicad_project(project_name="bus", generate_pcb=False)`. Then:
  - assert `top.kicad_sch` contains `(pin "D[0..1]"` exactly once and has no `(pin "D0"` / `(pin "D1"`
  - assert `child.kicad_sch` contains `(hierarchical_label "D[0..1]"`
  - run `kicad-cli sch export netlist --format kicadxml` and parse it with `xml.etree.ElementTree`. Exactly two nets contain resistor pin 1 nodes: each has one top-sheet resistor and one child resistor, and D0's resistors are disjoint from D1's.
- [ ] **Step 2: Run** `uv run pytest -o addopts= tests/e2e/test_bus_generation.py -v`. Expected: PASS (Tasks 1-4 are done). If it fails, debug with the systematic-debugging skill instead of loosening the assertions.
- [ ] **Step 3: Commit** `test: end-to-end bus generation check with kicad-cli`
