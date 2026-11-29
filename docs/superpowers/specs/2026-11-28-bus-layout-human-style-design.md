# Bus layout like a human draws it — design

Date: 2026-11-28
Status: implemented. Deviations: pass-through child lead from sheet pin to hierarchical label is 2.54 mm; shape checker treats a free bus end within 1.27 mm of a sheet pin x (same y) as carrying the pin (writer places right-edge pins at sheet_right - 1.27).
Builds on: `2026-11-28-bus-support-design.md` (merged at `d07fbe31`).
Repo: circuit-synth only. kicad-sch-api needs no change.

## Intent

Buses now come out as real KiCad buses (ERC 0, netlist unchanged), but the
user's verdict on real output (`~/work/project_s/mppt/hardware/kicad`) is
"they work but are all over the place and do not look like humans would use
them". The goal of this round is purely visual: draw buses the way
experienced KiCad users do, so a reader can follow a bus from the sheet
edge to the chip.

### What humans do (measured)

Corpus: the 21 sheets with buses in `benchmarks/human_kicad_corpus`
(80 buses; SparkFun, Great Scott Gadgets, Glasgow, Antmicro, KiCad demos)
plus the KiCad 10.0.4 VME-WREN demo (7 sheets, incl. its root). Measured
with a throwaway S-expression script (bus nets, entries, entry spacing,
labels, member wires) and checked against rendered sheets.

1. **One comb per bus per sheet.** 77 of 80 buses have 2 or more entries.
   Entries sit at 2.54 mm pitch (the dominant spacing; gaps of 5.08–35 mm
   occur where pins are skipped), all face the same way, and the trunk ends
   at the last entry.
2. **Comb at the pins** (SparkFun RP2350 core, HackRF ADC/DAC): the trunk
   runs parallel to the chip's pin column, ~12.7 mm out. Each member pin
   has a straight wire to its entry, with the member name on that wire.
   Non-member pins in between are skipped; their labels end before the
   trunk. The hierarchical label sits at the trunk's end, one corner away.
3. **Breakout comb** (KiCad RoyalBlue54L demo), used when members are
   spread over the sheet: hierarchical label, a trunk directly below it,
   entries at 2.54 mm, 1.27–2.54 mm wires, member labels in a column.
   Pins elsewhere carry plain labels of the same name. Combs are stacked in
   one column at the sheet edge.
4. **Top level:** a bus runs straight from one sheet pin to the other
   (VME-WREN root: 19–34 mm links between facing sheet pins, longer
   Manhattan runs otherwise, T-joins when three sheets share it), often
   with the bus label on it. A label-only link is the exception.
5. **No bus fragments.** A bus with no entries only exists to join two
   things (hierarchical label to sheet pin, sheet pin to sheet pin).
   Two bus pieces joined only by the same local label on one sheet:
   1 of 80.

### What we draw today (same script, user's mppt + bms_eps output)

- About 45 of 75 bus pieces with entries have exactly one entry: the
  same-sheet group stubs (old goal 4), e.g. ten one-entry `{MPPT_ADC}`
  stubs on `ch_sensing_oc`, and `{SWDO SWCK}` / `{UART_TX UART_RX}` twice
  each on `ch_mcu_comms`.
- Child-sheet stubs sit in the top-left corner (`stub_left_of`), far from
  the chip, with a 20–35 mm lead from the hierarchical label to the trunk
  and the trunk running one pitch past the last entry.
- The pin-row wiring (stage 2) exists but rarely fires: `pin_row` refuses
  any gap. `{MPPT_ADC}` on PA0–PA3 + PA5 (PA4 unused) fails it.
- Parent sheets: every bus sheet pin gets a 7.6 mm stub plus label; no bus
  ever joins two sheets (13 such stubs on `project_s_bms_eps`).
- Child sheets whose members only pass through get a 15–30 mm bus with a
  hierarchical label and nothing at the other end.

## Goals

1. **No same-sheet group stubs** (user decision, 2026-11-28: "drop it").
   A bus that does not cross a sheet boundary gets no bus drawing; its
   members keep their plain net labels / wires, as before bus support.
   The `bus_groups` / `stub_beside` / `_add_group_bus_stubs` path goes.
2. **One bus drawing per bus per sheet.** On each sheet, everything a bus
   needs (the hub's pin row, the breakout entries, the hierarchical label,
   the sheet pins) is joined into one connected bus net by bus lines. A
   label-only join is a fallback, used only where no clean path exists,
   and is logged.
3. **Comb at the pins, with gaps.** The hub's member pins form a row when
   they face the same way and lie on one line, in any spacing that is a
   multiple of 2.54 mm. Pins between them that are not members are skipped;
   the trunk's offset is chosen so every label or wire on a skipped pin ends
   before it (the existing `_row_fits` collision check must still pass).
   If the hub's members are on more than one side, the side with the most
   members is the row (ties: the existing side order); the others are
   handled by goal 4.
4. **Breakout for the rest.** Members with a pin on this sheet but not in
   the row get entries on the same bus net: a short trunk at the
   hierarchical label (child) or on the bus near the sheet pin (parent),
   entries at 2.54 mm pitch, a 2.54 mm wire and the member label, as
   RoyalBlue does. Their pins keep their plain labels.
5. **Compact comb geometry**, wherever a comb is drawn:
   - the trunk ends at the last entry (no overshoot);
   - a hierarchical label sits at the trunk end with at most one pitch of
     lead (its text lies outside the bus, so no room for text is needed);
   - a local bus label lies on a segment of the bus, as today;
   - all entries of a comb face the same way.
6. **Child sheet placement.** When the hub row is wired, the child's
   hierarchical label goes at the row's lead end, next to the chip, not in
   the top-left column; the breakout entries (goal 4) sit on that lead.
   Without a row, the breakout comb stays in the column left of the
   content (as now, but compact per goal 5).
7. **Parent sheet: sheet pin to sheet pin.** First, bus sheet pins face
   their partner (user decision, 2026-11-28): a bus sheet pin goes on the
   left or right edge of its sheet symbol, whichever faces the other
   sheet(s) carrying that bus (by horizontal centre; ties and pins whose
   partners lie on both sides stay right), and bus pins on one edge are
   ordered by their partner's vertical position. Non-bus pins and the
   sheets themselves do not move. Today all pins sit on the right edge,
   so on a row of sheets (bms_eps root: five sheets at one y) a join would
   have to loop around a sheet. Then sheet pins of the same bus on
   one parent are joined by bus lines routed with `route_bus`: the second
   pin to the first, each further pin to the nearest point of the bus
   already drawn (a T-join, with a junction). If the parent itself holds
   member pins, its hub row / breakout joins the same net the same way.
   The bus label goes on one segment of the joined net. A pin that cannot
   be routed keeps today's stub + label and is logged.
8. **No dead fragments.** Never draw a bus that has fewer than two of:
   an entry, a hierarchical label, a sheet pin. A pass-through child (no
   member pins, bus goes on to a grandchild sheet) gets its hierarchical
   label joined to the grandchild's sheet pin by a bus line (goal 7's
   routing), as VME-WREN does.
9. **Verification.** On every bus e2e design: `kicad-cli sch erc` 0
   violations and the netlist equal to the `ENABLED=False` baseline, as
   today. New geometric checks on the same designs (see Testing).

## Non-goals

- Moving sheets, components or hierarchical labels for the sake of shorter
  buses (approach 3, possibly later). Placement stays as it is; only bus
  drawings, the edge and order of bus sheet pins (goal 7) and the position
  of a child's bus hierarchical label change.
- Comb at the pins without `draw_wires=True` (it needs the local-wiring
  collision model). Without it, child sheets get the breakout comb only.
- More than one routed comb per bus per sheet (a second chip with member
  pins uses plain labels, as today).
- kicad-sch-api changes, aliases, `.kicad_pro` handling: unchanged.
- Publishing: no PyPI release, no GitHub writes.

## Anti-goals

- Any netlist change versus the `ENABLED=False` baseline, or any new ERC
  violation.
- A bus crossing a component body, a wire, another bus or a label; a
  member wire crossing the trunk of its own comb.
- Bus pieces joined only by repeated labels where a clean path existed.
- Members getting two entries on one sheet.

## Constraints

- 1.27 mm grid; entries 2.54 × 2.54 mm; bus lines 2-point segments only.
- Runs after `_add_subcircuit_sheets` and before `layout_polish`, as now;
  polish already shifts and bounds buses and entries.
- `KICAD_SYMBOL_DIR` from the nix store for tests; kicad-cli 10.0.4.
- Bus-free designs: output byte-identical to today.

## Approaches considered

1. **Rework the current planner (chosen by the user).** Remove group
   stubs; relax `pin_row`; make every comb compact; route sheet pin to
   sheet pin on the parent with the existing `route_bus`. Reuses the
   router, collision model and tests. Medium size.
2. **New per-sheet bus planner.** Collect every end point of a bus on a
   sheet and join them with one tree router. Cleaner, handles three or
   more sheets natively, but about twice the work and discards tested
   code.
3. **Approach 1 plus placement.** Also move sheets and labels so bus pins
   face each other. Closest to the human look, but changes placement for
   every design. Too risky for this round.

## Calls made by the author (check these)

- **Single-sheet buses draw nothing** (follows from "drop it"), rather than
  a single trunk joining the groups.
- **Gap rule:** any multiple of 2.54 mm between consecutive row members is
  accepted; no maximum. Long gaps are what SparkFun's `{BUTTONS}` /
  `{PWR_IO}` do (35 mm). If this looks wrong on real output, cap it later.
- **Row side** is the side with most hub members; others become breakout
  entries on the same net rather than a second comb.
- **T-joins** for three or more sheet pins, nearest point first, rather than
  a chain from pin to pin.
- **The parent's bus label** goes on the longest segment of the joined net.
- **Pass-through child:** routed hierarchical label to grandchild sheet
  pin; if that fails, today's bare stub at each end.
- **Fallback stubs are not dead fragments.** Goal 8 counts a local bus
  label as an end when the same label sits on another bus piece of that
  sheet (a real label join, which KiCad needs so the sheet pin is
  connected). What goal 8 forbids is a piece with only one end, e.g. a
  hierarchical label on a bus leading nowhere. The geometry check uses the
  same rule; the new fixtures are built so no fallback fires.
- **`draw_wires=False`:** routed joins (goals 7, 8) and the comb at the pins
  need the local-wiring collision model, so they run only with
  `draw_wires=True`. Without it, sheet pins still face their partner
  (goal 7, pure geometry) and every comb is compact (goal 5), but parents
  keep stub + label joins. The user's projects all use `draw_wires=True`.

## Testing

- Existing bus e2e designs keep ERC 0 and baseline netlists. Tests that
  assert the dropped behaviour (`test_single_sheet_bus_gets_group_stubs`,
  the bare sibling stubs) are rewritten to assert the new one.
- A geometry helper over generated sheets (port of the study script)
  asserting, per sheet:
  - every bus net has ≥2 of {entry, hierarchical label, sheet pin};
  - no trunk extends past its last entry;
  - a hierarchical label on a bus is at most one pitch from the trunk end;
  - all entries of one comb face the same way;
  - on a parent, two sheet pins of the same bus are on one bus net when
    a clean path exists (fixture designed so it does).
- New fixtures: a hub with a gap in its member pins (wired as a row); a
  hub with members on two sides (row + breakout on one net); three
  sibling sheets sharing a bus (T-join); a pass-through child.
- Manual acceptance: regenerate the user's mppt and bms_eps projects and
  compare renders with the human examples (not committed; that project is
  outside this repo).

## Left to the builder

- Exact trunk offset and lead lengths within the rules above.
- Whether breakout entries hang off the row's lead or off a separate short
  branch of the same net.
- How the parent-side join reuses `_route_to_hub` / `route_bus`.
- Which existing helpers (`stub_left_of`, `boundary_stubs`) are adapted or
  replaced.
