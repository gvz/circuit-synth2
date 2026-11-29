# What it'd take to wire hub-to-hub nets

Today `local_wiring/groups.py` only wires 2-pin satellites onto one hub
(`HUB_MIN_PINS=3`, `SATELLITE_PINS=2`). A net between two ≥3-pin components
(IC to IC, IC to connector) is never considered.

- **`groups.py`**: add a second pass over nets with pins on exactly two hub
  refs and nothing else, emitting a new `HubLink(ref_a, pin_a, ref_b, pin_b,
  net)` — not a `Group`/`Satellite`, those assume one hub with orbiting
  satellites, not two independent hubs.
- **`layout.py`**: no group-relative layout needed; both hubs already get
  independent positions from text-flow placement. Links resolve *after*
  placement, not as part of a group's local layout.
- **`plan.py`**: after `_place_and_route_groups()`, add a second pass that
  takes the now-placed hub positions and routes each `HubLink` — a new
  function, not `route_group` (that lays out one hub + satellites in
  group-local coordinates; this takes two already-placed points).
- **`wires.py`**: add `route_link()` — Manhattan-route point-to-point between
  two arbitrary placed pins, with collision checks against every other
  component on the sheet, not just group members.
- **`schematic_writer.py`**: call the new pass next to `_add_local_wiring`,
  and exclude linked nets from getting a label the way wired satellite nets
  already are (`label_predicate`).

**Real scope jump**: the current router only works because it owns a tight
group's whole layout and can guarantee clear space. A hub-to-hub link
crosses the open sheet between two independently-placed components, so it
needs genuine collision avoidance against unrelated components — that's an
autorouter problem, not a local-wiring one.
