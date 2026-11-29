# Bug report: circuit-synth hierarchical sheets scramble nets shared across sibling subcircuits

## Summary

`Circuit.generate_kicad_project()`'s "natural hierarchy" feature (subcircuits
decorated with `@circuit` become child sheets of their parent) produces a
`.kicad_sch` hierarchy that *loads* and *looks* structurally correct, but the
real exported netlist is wrong whenever a net is referenced from more than
one sibling subcircuit: pins land on the wrong net, nets that should exist
are silently dropped, and some pins that should be connected come out
`unconnected-(...)` instead.

This was found while evaluating whether to split the XZU65 base board's
7 subsystem functions into separate schematic sheets for readability (see
the parent conversation / `docs/superpowers/plans/2026-11-15-xzu65-base-
board.md`). Every one of those subsystems shares at least `gnd` with the
others, so this bug blocks that approach entirely — it would silently
reintroduce the exact class of floating/misrouted-pin defect already found
and fixed twice elsewhere in that project (FT2232H VCCIO, FT2232H duplicate
power pins), just triggered by sheet-sharing instead of pin-name-sharing.

## Environment

- `circuit_synth` 0.12.1 (pip), installed from PyPI into a project `.venv`
- `kicad-cli` (KiCad) 10.0.4 — the real binary, not circuit-synth's own
  pre-render JSON, was used to check the exported netlist
- Python 3.13
- Reproduced on a from-scratch 2-component test project outside the real
  board's codebase, with real KiCad symbols (`Device:R`, `Device:C`) — not
  anything specific to the board's custom local symbols

## Minimal reproduction

```python
from circuit_synth import circuit, Component, Net

def make_part_plain():
    r = Component(symbol="Device:R", ref="R", value="1k",
                  footprint="Resistor_SMD:R_0402_1005Metric")
    return r

def wire_part_plain(c, mid_net, gnd):
    c["1"] += mid_net
    c["2"] += gnd

@circuit(name="sheet_a")
def sheet_a(holder, mid_net, gnd):
    r = make_part_plain()
    r["2"] += mid_net
    r["1"] += gnd
    holder["r"] = r

@circuit(name="sheet_b")
def sheet_b(mid_net, gnd):
    c = Component(symbol="Device:C", ref="C", value="100nF",
                  footprint="Capacitor_SMD:C_0402_1005Metric")
    wire_part_plain(c, mid_net, gnd)

@circuit(name="top")
def top():
    gnd = Net(name="gnd")
    mid_net = Net(name="r_c_mid")
    holder = {}
    sheet_a(holder, mid_net, gnd)
    sheet_b(mid_net, gnd)

c = top()
c.generate_kicad_project("hier_test_proj", generate_pcb=False)
```

Both `gnd` and `mid_net` are ordinary named `Net()` objects created once in
the parent (`top()`) and passed down to both sibling sheets — the textbook
pattern for cross-sheet nets, not a workaround. Intended wiring:

- `gnd` = {R1 pin 1, C1 pin 2}
- `r_c_mid` = {R1 pin 2, C1 pin 1}

Then export the real netlist from the generated project:

```
kicad-cli sch export netlist --format kicadsexpr -o netlist.net top.kicad_sch
```

## Expected

Two nets in the exported netlist:

```
(net (name "/gnd")     (node (ref "R1") (pin "1")) (node (ref "C1") (pin "2")))
(net (name "/r_c_mid") (node (ref "R1") (pin "2")) (node (ref "C1") (pin "1")))
```

## Actual

```
(net
    (code "1")
    (name "/gnd")
    (node (ref "C1") (pin "1"))
    (node (ref "R1") (pin "1")))
(net
    (code "2")
    (name "unconnected-(C1-Pad2)")
    (node (ref "C1") (pin "2")))
(net
    (code "3")
    (name "unconnected-(R1-Pad2)")
    (node (ref "R1") (pin "2")))
```

- `gnd` connects the *wrong* pin pair (C1 pin 1 + R1 pin 1, instead of
  C1 pin 2 + R1 pin 1).
- `r_c_mid` does not appear anywhere in the output — the net silently
  vanishes.
- C1 pin 2 and R1 pin 2, which should be connected to each other via
  `r_c_mid`, both come out as isolated `unconnected-(...)` nets instead.

Exit code of the `generate_kicad_project()` call and of `kicad-cli` is 0 in
both cases — nothing surfaces an error or warning. The only way to catch
this is to independently export and read the real netlist, which is how it
was found here.

## A simpler variant (no shared `Net`, raw pin-to-pin across sheets)

A first, even more direct reproduction — wiring two components' pins
directly to each other across sibling sheets, with no explicit intermediate
`Net` at all (`r["2"] += c["1"]`), which is this board project's dominant
wiring idiom — fails the same way: the cross-sheet pin-to-pin connection is
dropped, and a separately-wired `gnd` connection on each component vanishes
from the output entirely. Available on request / reproducible by removing
`mid_net`/`gnd` from the example above and wiring `r["2"] += c["1"]`
directly inside `sheet_b`, passing `r` itself (not a net) from `sheet_a` to
`sheet_b`.

## Suspected root cause (not confirmed — not read circuit-synth's own source for this)

Likely the same general failure mode as the FT2232H duplicate-pin-name bug
found and fixed in this board project's Task 7: circuit-synth's in-memory
model may track the net correctly across subcircuits, but the KiCad
schematic/sheet *writer* only emits a working hierarchical label/connection
for one reference to a given net name per some internal bookkeeping key,
and silently drops the others — here the "duplicate" axis is "net name
referenced by more than one sibling sheet" rather than "pin name repeated
within one symbol."

## Impact / workaround used

Did not proceed with splitting the XZU65 base board's subsystems into
`@circuit`-decorated sheets. Kept the board as a single flat schematic
sheet; pursuing only the net-renaming half of the original readability
plan (giving meaningful names to anonymous `N$xx` nets), which does not
touch sheet structure and is unaffected by this bug.

No workaround for the underlying bug was found or attempted beyond "don't
use multi-sheet hierarchy when sibling sheets share any net" — which, for
this board, ruled out hierarchy altogether, since every subsystem shares at
least `gnd`.

## Is this already known to the circuit-synth team?

Checked https://github.com/circuit-synth/circuit-synth's issue tracker
(2026-11-15). Not this exact bug, but squarely in a problem area they
already know is weak:

- A long series of closed `bug`-labeled issues about hierarchical labels
  being missing or inconsistent across subcircuits, all filed by the
  maintainer (`shanemmattner`) and closed Aug-Nov 2025: #427 ("Hierarchical
  labels not generated for net connections in subcircuits" — "Affects...
  all hierarchical circuits with net passing between parent/child"), #345
  ("New component added to existing net does not get hierarchical
  labels", fixed via PR #353), #538, #539, #380, #393, #415, #429, #71.
- **#346** ("CRITICAL: Power net semantics - hierarchical labels vs power
  symbols") names the actual mechanism closest to what's reproduced here:
  plain hierarchical labels are *sheet-local* in real KiCad semantics —
  quoting the issue, "Sheet A 'GND' does NOT connect to Sheet B 'GND'"
  unless a global power symbol is used instead of a plain net label.
  Circuit-synth emits plain hierarchical labels for every net regardless
  of whether it's meant to be sheet-local or globally shared, which is
  consistent with (part of) what was observed above.
- None of these match the exact symptom here: two *different* components'
  pins silently landing on the wrong net together, and a correctly-named
  net vanishing entirely rather than just failing to connect across
  sheets. The closed fixes addressed labels being *missing* or
  *inconsistent*, not wrong pins being paired. They also shipped (Oct-Nov
  2025) well before the version tested here (0.12.1, released
  2026-01-09), so this isn't simply the same already-fixed issue
  resurfacing on an old install.

## Suggested next step if revisiting this

File a new issue against https://github.com/circuit-synth/circuit-synth
with the reproduction above, referencing #346 for the likely-related
semantic background — no existing issue covers this exact failure mode,
so filing isn't a duplicate. Otherwise, re-check their tracker for a
newer report before re-attempting hierarchical sheets here.
