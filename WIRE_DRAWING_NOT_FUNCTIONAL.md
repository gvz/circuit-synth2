# Wire-drawing exists in the codebase but is unreachable and broken

## Summary

circuit-synth has real wire-drawing/auto-routing infrastructure
(`WireManager`, `ConnectionUpdater`, `WireRouter`), but the schematic
generator that `Circuit.generate_kicad_project()` actually uses never calls
it — every generated schematic is placed-components-plus-labels only, no
`(wire ...)` elements anywhere. The *other* code path that does call it
(`NetlistExporter.generate_kicad_project()`) is reachable, but crashes on
import before it ever reaches the wire-drawing code, and has done so since
commit `1dace28` (2025-10-06). A third, unreferenced generator
(`ModernKiCadGenerator`) runs, but its connection step is a stub and it
emits no wires or labels at all.

## Three parallel, independent generator systems

- **`Circuit.generate_kicad_project()`** (`src/circuit_synth/core/circuit.py:608`)
  — what every normal call (`circuit.generate_kicad_project(...)`) goes
  through. Its own source comment is explicit: *"Use legacy system for
  positioning/hierarchy, modern API for file writing"*, immediately
  followed by `from ..kicad.sch_gen.main_generator import SchematicGenerator`.
  This is the "legacy" system — it places components and adds net labels
  (local/hierarchical) at pin positions. It never draws a wire.

- **`NetlistExporter.generate_kicad_project()`** (`src/circuit_synth/core/netlist_exporter.py:503`)
  — a *different* method on a *different* class, not called by anything in
  `Circuit`. For a fresh (non-existing) output directory, it imports
  `ProjectGenerator` (`src/circuit_synth/kicad/schematic/project_generator.py`),
  which constructs a `WireManager` and a `ConnectionUpdater` and does draw
  real `(wire ...)` elements.

- **`ModernKiCadGenerator.generate_schematic()`** (`src/circuit_synth/kicad/sch_gen/modern_generator.py:122`)
  — a kicad-sch-api based writer. Nothing in `src/`, `tests/` or
  `examples/` imports it. Its name matches the `"modern"` value returned by
  `get_recommended_generator()`, so it is likely the intended target of that
  unused switch. See "The modern generator is a stub" below.

Confirmed empirically: generated a real 8-sheet board through
`Circuit.generate_kicad_project()` and grepped every output `.kicad_sch`
file for `(wire` — zero matches across all of them.

There is even a half-wired config switch for this,
`get_recommended_generator()` (`src/circuit_synth/kicad/config.py:69`),
which returns `"modern"` when `kicad-sch-api` is available (it is, in this
environment) — but `Circuit.generate_kicad_project()` only *logs* that
recommendation (`generator_type=get_recommended_generator()`); it never
branches on it. The modern/wire-capable path is configured as recommended
and never actually used.

## What the wire-drawing code is actually for

`ConnectionUpdater`'s own docstring: *"functionality for updating wire
connections when components change, including automatic wire routing and
net management."* That reads as support for the bidirectional-sync
workflow — hand-maintain a schematic in KiCad, edit the Python source,
resync, and when a connection is new or changed, auto-route (Manhattan
style, via `WireRouter`) a wire for just that change. `ProjectGenerator`
also calls it for first-time creation of a project (not just updates), but
the class-level intent described in its own docstring is incremental
editing assistance, not "draw every connection in a freshly generated
board."

## It doesn't run at all

Tried calling the other path directly:

```python
from circuit_synth.core.netlist_exporter import NetlistExporter
exporter = NetlistExporter(circuit_obj)
exporter.generate_kicad_project(output_dir, project_name="...", force_create=True)
```

Result:

```
ModuleNotFoundError: No module named 'circuit_synth.kicad.schematic.layout_intermediate'
```

`project_generator.py` line 27 imports
`from .layout_intermediate import generate_layout_intermediate`.
`layout_intermediate.py` does not exist anywhere in this repository —

```
git log --all --oneline -- "*layout_intermediate*"
```

returns nothing, on any branch, at any commit, and
`git log --all -S "def generate_layout_intermediate"` is also empty — the
function was never defined anywhere.

The import was introduced by `1dace28` (2025-10-06, "Improve schematic
placement with ComponentUnit system and unified text-flow algorithm
(#139)"), which added the import line together with both call sites
(`project_generator.py:287` and `:511`). `project_generator.py` existed
before that commit (its oldest commit is `4cf83d8`, 2025-08-06, "remove
unused code"), so the fresh-project branch was broken by #139, not broken
from the start. Whether it worked before `1dace28` is unverified; checking
out `1dace28^` would answer that.

Since `1dace28`, `NetlistExporter.generate_kicad_project()`'s fresh-project
branch fails before `WireManager`/`ConnectionUpdater` ever execute, so
whether *they* work correctly on current code is untested and unknown.

Reproduced on this checkout:

```
$ uv run python -c "import circuit_synth.kicad.schematic.project_generator"
ModuleNotFoundError: No module named 'circuit_synth.kicad.schematic.layout_intermediate'
```

## The modern generator is a stub

`ModernKiCadGenerator` imports and runs, but does not draw wires:

- `_add_connections()` (`modern_generator.py:207`) iterates the nets, logs
  them, then hits `# For now, skip wire creation since we need proper
  connection data` / `# TODO: Implement proper connection mapping`. It does
  not read net pins either — every net logs `0 connections`.
- `_create_net_wires()` (`:243`) has no callers. By inspection, it would
  draw straight wires from the first component's *center* to each other
  component's center — not pin-to-pin, so it would not produce electrical
  connections in KiCad even if called.
- Components without a position default to `(100, 100)` (`:304`). The class
  docstring says placement is expected to come from the legacy system.

Tested with a 3-component circuit (R1, R2, C1 on VCC / MID / GND),
`KICAD_SYMBOL_DIR` set to a KiCad symbols directory:

```python
from circuit_synth.kicad.sch_gen.modern_generator import ModernKiCadGenerator
ModernKiCadGenerator(out_dir, "wiretest").generate_schematic(circuit_obj)
```

Result: all 3 symbols written; `(wire` 0, `(label` 0, `(junction` 0. The
generator's own validation reported `Components too close: R1 and R2
(distance: 0.00)` for every pair — all components stacked at one point.
The output has no connectivity whatsoever.

## Bottom line

As of this checkout, circuit-synth cannot produce a schematic with drawn
wires, in practice, from any of its three generators:

- The one actually used by `Circuit.generate_kicad_project()` never tries.
- The one that would try (`ProjectGenerator`) crashes on import first.
- The unreferenced `ModernKiCadGenerator` runs, but its wire step is a
  `TODO` stub; it emits no wires or labels.

Making this work would mean either writing a `layout_intermediate` module
from scratch with no existing reference for its expected contents beyond
its two call sites (or removing that dependency), then debugging
`WireManager`/`ConnectionUpdater`/`WireRouter` themselves once unblocked,
since none of them have run on current code — or implementing pin-to-pin
routing in `ModernKiCadGenerator` from scratch. That's
building a missing feature, not fixing a broken one — a different scope
of work than the net-connectivity and placement-sizing fixes already made
in this branch.
