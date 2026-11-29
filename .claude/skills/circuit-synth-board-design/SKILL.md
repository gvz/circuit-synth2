---
name: circuit-synth-board-design
description: Use when designing a KiCad schematic with circuit-synth, making it readable (wires vs labels, sheet structure, multi-unit symbols, buses, differential pairs, no-connects), checking it with ERC/netlist tests, or taking it to a placed and autorouted PCB (net classes, .kicad_dru rules, stackup, placement, KiCadRoutingTools, DRC).
---

# circuit-synth board design: schematic to routed PCB

Distilled from two real projects: a 6-layer SoM base board (LAN9645 switch, ~200 parts) and a dual-channel MPPT board (307 parts). Facts below were measured, not assumed. Items marked (check) came from memory in the source threads, so verify them.

## 1. Verify with the exported netlist, not the generator

- Run `kicad-cli sch erc` and export the netlist with `kicad-cli`. Compare it with the Python circuit. Passing board tests and 0 ERC errors both missed silent miswiring several times.
- Keep a **netlist-diff test**: same parts and same pin-to-net map before and after every refactor. Part refs renumber when creation order changes, so compare structurally (a one-step local hash of each pin's neighbours), not by ref. Full propagation hashes break because one real change ripples into every net through GND.
- ERC test must fail on **any** violation on the whole board, not only on the parts you just touched.
- On NixOS set `KICAD_SYMBOL_DIR` (see memory `env-kicad-symbol-dir`).
- Same-named nets merge in KiCad. A copy-paste rename that gives two nets one name creates a short no test sees unless it reads the real netlist.
- `net += pin` in circuit-synth **moves** a pin to the new net rather than merging. Join the pin to the existing net object.
- Unused pins: `Component.no_connect(*pins)`. It writes real no-connect flags. Wiring a marked pin raises. Flags are set by name so a forgotten pin still shows in ERC.

## 2. Schematic readability

| Lever | Effect / rule |
|---|---|
| `draw_wires=True` | Biggest win. Mean readability 44 to 95 on the MPPT board. Surfaces text collisions to fix afterwards. |
| Sheet split | Wires cannot cross a sheet boundary. Nets that end on another sheet must be hierarchical labels. Put parts on their partner's sheet (e.g. AC-coupling caps and oscillator on the switch sheet) so nets become local and wireable. Merge near-empty sheets. |
| Local vs hierarchical labels | A net gets a hierarchical label only if the parent sheet has a sheet pin for it. Otherwise local label. Removes `hier_label_mismatch` ERC errors. |
| Buses | `Bus` / `DifferentialBus` for signal groups crossing sheets. Create them in the **parent** sheet and pass them down, or they cannot cross. Buses need numbered names (`NAME0`, `NAME1`). Netlist stays unchanged. |
| Power nets | Make `gnd` a power net so every pin gets a GND symbol, not a label. Needs the power flag on every sheet and no sheet pin for power nets. |
| Net names | Name every `N$..` auto-net (`lan9645_strap_boot_mode0`). A wired net shows no label, so KiCad names it `Net-(U9-SW)`. Tests must find such nets through a neighbouring pin, not by name. Differential legs that are wired still need a `_P`/`_N` label for the PCB router. |
| Pin spacing | Keep pin pitch >= 3.81 mm (1.5x grid) so wires fit. Pins on the 1.27 mm grid. Off-grid pins fail to snap. |
| Pin names | Show them inside the body. Make bodies wide enough: about 1.1 mm per character, longest left name + longest right name + gap. |
| Value field | Give every IC and connector a `value` (the part type), or no Value text is written. |
| Pin names unique | Duplicate pin names broke the exporter. Prefix the pad (`A3 V_IO_X0`) and register bare-pad aliases. Lookups go by pin **number**. |
| Symbol layout | Power pins on top, GND on bottom, signals left and right. Vertical pins are poorly planned by the wire router. |
| Passives | 2-pin parts with one wire per hub pin are the happy case. Parallel decoupling banks, dividers and RC filters fall back to labels and need explicit wiring passes. |
| Visual grouping | Frames plus bold titles per functional block. Collision-check titles. |
| Reuse | Identical channels: one shared hierarchical sheet instanced twice (KiCad per-instance `(instances ...)` annotations), with the single differing strap exposed as a sheet pin. It also enables Replicate Layout in the PCB editor. |

Label overlap on adjacent pins less than one text height apart is a writer problem: stagger/shorten labels or wire the pins. Placement cannot fix it.

## 3. Multi-unit symbols (power/logic split, huge connectors)

Splitting is worth it only if the generator handles units. Required in circuit-synth:
- each pin carries its unit (parse `Name_<unit>_<style>`; unit 0 = shared),
- net labels go on the unit that owns the pin (`{ref}_unit{n}`), not unit 1,
- each unit is written with its own `(unit n)` instance,
- placement sizes each unit from its **own** pins and places every unit,
- the wire planner skips multi-unit parts, so those get labels only.

Failure mode when not handled: labels land on the wrong pin silently, tests and ERC pass. Always run the netlist diff after a split.
Size limit: a 240-pin connector in one unit is 460 mm tall. Cut into functional units of <= 40 pins (ground in even chunks), name each unit, and the sheet fits on A1.

## 4. Constraints for routing (net classes + `.kicad_dru`)

Generate both from code on every build:
1. **Net classes** in `.kicad_pro`: width, clearance, vias, diff-pair width/gap.
2. **Custom rules** in `.kicad_dru`: skew, max length, via count, layer limits. Checked by DRC after routing.

Hard-won rules:
- KiCad drops **all** custom rules if one line fails to parse, and `kicad-cli` reports no parse error. "0 violations" proves nothing. Test with a probe board where each track breaks exactly one rule and assert each rule fires by name.
- `pcbnew` save wipes net classes from `.kicad_pro`. Re-apply them after saving.
- Set board minimums (0.127 mm track/clearance) in `.kicad_pro`; KiCad's 0.2 mm default blocks fine-pitch fanout. Do not use catch-all min-width rules, they force GND down to 0.127.
- Net-class clearance must stay <= 0.15 mm for fine-pitch ICs. Put wider spacing in track-only DRC rules (`_drc_only`) that the router ignores.
- Router rule subset: conditions using `A.Type` or `A.inDiffPair()` are not parsed by KiCadRoutingTools `--kicad-rules`. Use net-class and net-name conditions only. Add a guard test.
- Diff pairs: legs must end in uppercase `_P` / `_N` or the router will not pair them. Solve width for target Z0 (100 ohm, USB 90 ohm) given the real stackup; if width falls under 0.127 mm keep 0.13 and widen the gap.
- Typical classes: diff pairs (skew, length, outer layers only), power by current (12 V >= 3 mm, 1.5 A 0.55 mm, 1 A 0.35 mm), SW node (<= 15 mm, >= 1 mm from feedback), feedback (<= 25 mm), crystal (<= 10 mm, no vias), HV clearance by IPC-2221B, quiet analog away from SW/HB, Kelvin sense areas.
- Net classes and rules do not cover pours: draw GND and supply planes before autorouting.

## 5. PCB generation and placement

- Build the board with KiCad's own `pcbnew` Python API (system Python, run as subprocess, skip if absent), not circuit-synth PCB placement, which is only rough `hierarchical`/`spiral`.
- Netlist gives each part's sheet name: use it for placement groups. Refuse to build if any symbol pin lacks a footprint pad. Compare pad names, not just counts (pins 1..240 vs pads `A1..D60` connected nothing).
- Real footprints first. Placeholder connector footprints make a board unbuildable. `kicad-cli pcb import` reads Altium; extract the footprint, drop caches/UUIDs/nets/3D, normalise mounting hole pads, fix open courtyards.
- Fixed-position parts (module connectors, mounting holes) stay at vendor coordinates in every placement iteration. Tell any reviewer.
- Check exposed pads exist (LAN9645 TQFP-128 needed a pad 129 with thermal vias and split paste).
- Place by explicit grids: buck row, aligned LDO columns, signal-flow chain for interfaces, jacks centred on their IC, decoupling in a ring with >= 0.6 mm gaps for escape, feedback dividers at the regulator pin, 12 V bulk caps at the input connector.
- Put **point-of-load regulators next to the IC they feed**. 1.4 A core current across 100 mm cost 20+ open connections.
- Rotate the hub so each pin side faces the connector it serves; otherwise high-speed pins loop around the chip.
- Passive reference text on the fab layer, not silkscreen.
- Aesthetic score loop (reviewer model scores 0-9, change code, rerun, stop at target or 5 iterations) went 4 to 6 only. Fix real bugs first (reversed connectors, overlaps); expect fine tuning, not structure, from the reviewer.

## 6. Stackup and layer count

- 0.4 mm pitch hub (LAN9645) plus 100 ohm pairs: **6 layers is the minimum**. 4 layers at 0.21 mm prepreg needs 0.205 mm pair width, wider than the 0.25 mm pins allow, giving 18/40 MDI legs failed. With 0.1 mm prepreg and split power islands, pairs routed 18/19 but power islands still fragmented.
- 6-layer order: top signal, GND, signal, supply, GND, bottom signal (outer layers 0.11 mm over ground).
- 0.635 mm pitch connector inner rows cannot escape except via-in-pad (filled and capped, an advanced fab option).
- Stitched GND pours on outer layers: via about every 4 mm wherever clear of other copper. Zones are saved unfilled; run DRC with `--refill-zones`.
- Document the decision (and why the 4-layer attempt failed) in a design-notes file.

## 7. Autorouting with KiCadRoutingTools

Order that worked: IC fanout (`qfn_fanout.py`, restore `.kicad_pro` afterwards, it overwrites it) then differential pairs on outer layers only (`--layers` limited, router ignores layer rules), then signals, then power, then planes and pours, then DRC.
- Run under a memory cap (an earlier run exhausted RAM).
- `--no-bga-zones` when dense connectors are mis-detected as BGA; otherwise nets from their pads fail.
- Power-first ordering walls in strap/SPI pins of fine-pitch ICs. Route signals before power.
- A finer grid (0.05 mm) did not help; the blocker was ordering and placement, not pad spacing.
- `--rip-existing-nets` has no effect in `--kicad-rules` mode.
- A router that pairs by name cannot pair `Net-(U11-S0_TXP)` legs; name them.
- Expect the fine-pitch hub to stay partly unrouted (about 60 open on 27-32 nets, 370-440 DRC errors on that board). Plan hand routing around it. Power islands on a plane layer only work if the regulator is local.
- 6-layer vs 4-layer comparison metric set: pairs routed coupled, unrouted connections, DRC errors by type, plane pads connected.
- Symmetric multi-channel boards: route channel A, clone copper to channel B (guard against non-matching pads), route the shared root last. Pre-lay the high-current trunk and Kelvin taps first. Layer-aware keepouts around HV and quiet analog, rectangular keepouts (10-vertex polygons slowed rasterisation).

## 8. Design review checklist (found real defects)

Check these before PCB work; each was a board-killer in the source projects:
- Every ground pin of every connector on `gnd`. Every pin of each supply input connected (vendor manual rule).
- All power inputs listed in the module manual wired; connector current rating versus summed rating.
- Datasheet pin connection rules (e.g. RTN_PLL to its decoupling cap only, never to the supply).
- Symbol numbering equals footprint pad numbering (RJ45 symbol 1-8 vs pads R1-R10/L1-L4).
- TX/RX crossed on point-to-point serial links (both ends driving one pair).
- Reference clock source and which input actually exists on the module. Read the manual's clock table before declaring a feature unavailable.
- Config EEPROM for USB-JTAG parts, VBUS sense, reset reachable from the host, always-on rail for debug bridge, input protection (fuse, reverse polarity, TVS), PWR_FLAG on nets driven only through passives (and ferrites), no floating supply pins on unused banks.
- Library pinouts copied from KiCad's standard symbols where they exist, not invented.
- Check the MCU pin exists on the chosen package/variant (PB2 did not on UFQFPN48-SMPS).
- Stock check the BOM (JLCPCB) before schematic capture.
- State what was not verified (datasheet values from memory) in the hand-off.

## 9. circuit-synth bugs seen (fix upstream, then verify)

Check whether still present in the installed version:
- every unit written as `(unit 1)`; labels placed from unit 1 origin
- `comp["NAME"] += net` stored an alias entry, so name-wired pins were exported twice (double GND symbols, 100 s generation)
- power flag lost on sheets that borrow a power net; power nets got sheet pins
- `no_connect` pin list leaking into the file as a component field
- wired differential legs lost their label
- impedance stored on nets but not turned into KiCad net classes (generate them yourself)

## Common mistakes

| Mistake | Fix |
|---|---|
| Trust "tests pass, ERC clean" after a symbol change | Diff the exported netlist |
| Hunt for a net by name when it is wired | Find it via a component pin |
| Route power before signals around a fine-pitch IC | Signals first |
| Put 4 layers under a 0.4 mm pitch gigabit switch | 6 layers |
| Regulator 100 mm from the IC it feeds | Place beside it |
| Trust a `.kicad_dru` that "loads" | Probe board that trips each rule |
