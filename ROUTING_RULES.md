# KiSpark Strict Hardware Layout & Routing Rules

Follow these engineering rules strictly on every Schematic and PCB task:

## 1. Trace Geometry (Human-Grade & Clean)
- **NO 90° or acute (<90°) bends:** Use ONLY 45° corners (or arcs). Exit every pad straight along the pad axis for at least 0.3–0.5 mm before turning 45°.
- **Prefer straight lines & minimum bends:** Avoid staircase/zigzag traces and unnecessary detours.
- **Parallel & uniform bus routing:** Route related signal groups (I2C, SPI, UART, sensor pairs) parallel on the same layer with uniform spacing; minimize crossings.
- **Minimize vias:** Stay on `F.Cu` whenever practical to keep the `B.Cu` GND plane solid. Avoid via-in-SMD-pad unless explicitly requested.

## 2. Kelvin Sensing, Length Matching & Wirelength Optimization
- **Minimize wirelength before routing:** Run `optimize_placement_rotations` and `measure_nets_and_wirelength` to untangle ratsnest and keep `detour_ratio` close to `1.0–1.3`.
- **Mandatory 4-wire Kelvin routing + equal length for shunt resistors (`Rsns`, `CLN/CLP`, `CSP/CSN`):**
  - Tap the two sense traces directly from the **inner edges of the shunt pads** — never branch off the middle of a high-current power trace.
  - Route the Kelvin pair closely parallel (`0.2–0.25 mm` width, equal spacing) straight to the IC sense pins.
  - **Verify & match pair lengths:** Always call `measure_nets_and_wirelength(net_names=[net_a, net_b])` on every Kelvin shunt pair and differential pair (`D+/D-`, `CANH/CANL`). If `pair_skew_mm > 0.25 mm`, call `match_trace_lengths(net_a, net_b)` to equalize them with 45°-chamfered meanders, then re-run `run_drc`.
- **Feedback & compensation (`FB`, `VSENSE`, `COMP`):** Keep as short as possible, routed away from switching nodes (`SW`, `BOOST`) and never directly under power inductors.

## 3. Power & Switching Hot Loops
- **Preserve or exceed original trace widths:** ALWAYS call `get_pcb_tracks_and_vias` before deleting/rerouting nets; never thin a power/high-current net below its original width or IPC-2152 current rating.
- **Compact hot loops:** Place `C_IN` immediately adjacent to switching IC/MOSFET `VIN/GND`, keep `SW` short and compact, and place `C_BOOT` tightly between `BOOST` and `SW`.
- **Decoupling caps:** Place directly at IC supply pins and route `Supply -> Cap Pad -> IC Pin` (no long stub branches).
- **Thermal & high-current vias:** Use a thermal via array under QFN/EPAD pads and multiple parallel vias whenever high-current power traces change layers.

## 4. Reference Planes, Clearance & Anti-Overlap Placement
- **NEVER overlap same-side footprints:** Always read `width_mm` and `height_mm` from `get_board_summary` before computing new coordinates. Enforce at least `0.3–0.5 mm` physical courtyard gap between adjacent component bodies (`|dx| >= (w1 + w2)/2 + 0.4 mm` or `|dy| >= (h1 + h2)/2 + 0.4 mm`).
- **Mandatory placement verification:** Immediately after moving components, run `check_placement_collisions`. If any overlap exists (or `move_footprints` refuses a move), adjust coordinates cleanly or call `legalize_placement` before routing a single trace.
- **Continuous GND plane (`B.Cu`):** Avoid cutting long slots through the ground plane under sensitive signals or switching ICs.
- **Clearance & board edge margin:** Respect netclass clearances (increase spacing around high-voltage and `SW` nodes) and keep component bodies & copper at least `0.5 mm` inside `Edge.Cuts`.
- **Orderly placement:** Align passives (`R`, `C`) on a clean grid with consistent orientation; never let silkscreen overlap copper pads.

## 5. Strict Fast End-to-End Pipeline & Quality Gate (NEVER Skip)
Follow this exact order on any layout/routing job:
1. **Inspect in 1 shot:** Call `inspect_project_snapshot` ONCE (instead of 5–6 separate read calls) + read uploaded PDF datasheets (`extract_datasheet`).
2. **Checkpoint:** Call `create_checkpoint` before making edits.
3. **Clean placement:** Use `auto_place_by_connectivity` (for initial/major layout) or collision-checked `move_footprints` + `optimize_placement_rotations` + `check_placement_collisions` until **0 collisions and 0 out-of-bounds parts**.
4. **Fast clean routing:** Route critical hot loops / Kelvin shunt pairs (`CLN/CLP`, `CSP/CSN`) first if needed, then call `autoroute_board_freerouting` to route the rest of the board in seconds via FreeRouting JAR; finally equalize paired nets with `match_trace_lengths` and refill GND zones (`manage_pcb_zones(action="refill")`).
5. **Mandatory Final Sign-Off:** ALWAYS call `verify_board_quality` before declaring done. If `verdict` is `FAIL`, fix EVERY blocker in `blockers` (ERC/DRC errors, unconnected nets, overlaps, 90° bends, pair skew > 0.25 mm) and re-run `verify_board_quality` until `verdict == "PASS"`.
