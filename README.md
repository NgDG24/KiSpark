# KiSpark

A lightweight, datasheet-driven AI engineering plugin natively docked inside **KiCad 9 / 10** (PCB & Schematic Editor).

## Features
- **Multi-Backend AI:**
  - **OpenCode CLI** (auto-discovers models, isolated data/config dir, attached `kispark` MCP server)
  - **Antigravity CLI (`agy`)** (auto-discovers models + MCP server)
  - **Direct API (OpenAI-compatible):** built-in presets for **Nebius Token Factory**, **Nebius AI Studio**, **OpenCode Zen**, or any custom endpoint with live `/v1/models` discovery and native tool calling
- **Live Execution & Gemini-Style UI:** Markdown rendering (tables, code blocks, lists), auto-collapsing Thinking & Tool Steps drawer, inline 3D PCB / SVG Schematic previews, per-turn **Review Changes (Accept / Rollback)** bar, and 1-click zero-LLM **`Place`**, **`Route`**, and **`Audit`** buttons.
- **Fast Automated Workflow & Quality Gate (50 MCP / 47 Direct API tools):**
  - **1-Shot Context & Fast Autorouting:** `inspect_project_snapshot` (reads full board, sizes, trace widths, outline, schematic notes, and PDFs in 1 call) + `autoroute_board_freerouting` (automated Specctra DSN → compiled FreeRouting JAR → SES import & KiCad reload in seconds) + `autoroute_nets` (45°-only A* 2-layer IPC router)
  - **Anti-Overlap Placement & Length Matching:** `auto_place_by_connectivity`, hard collision guard in `move_footprints`, `check_placement_collisions`, `legalize_placement`, `optimize_placement_rotations`, `measure_nets_and_wirelength`, and 45°-chamfered `match_trace_lengths` (Kelvin shunt / differential pairs)
  - **6-Point Quality Gate & Strict Rules:** `verify_board_quality` (ERC + DRC + Sch↔PCB Sync + Collisions/Bounds + 90°-bend audit + Kelvin/Diff pair skew) guided by editable `ROUTING_RULES.md`
  - **Schematic & Sync:** `get_schematic_summary` (with graphic notes & title block), `get_schematic_symbol_pins`, `search_kicad_libraries`, `add_schematic_symbol`, `update_symbol_property`, `add_schematic_wires`, `add_schematic_labels`, `add_schematic_junctions`, `add_schematic_no_connects`, `rename_schematic_label`, `delete_schematic_items`, `find_schematic_pcb_mismatches`, `render_schematic`, `run_erc`
  - **PCB (Live KiCad IPC — `Ctrl+Z` undoable):** `get_board_summary` (with footprint dimensions), `get_pcb_pads_and_nets`, `get_pcb_tracks_and_vias`, `get_pcb_design_rules`, `get_board_outline`, `set_board_outline`, `flip_footprints`, `add_pcb_tracks` (with 90°-bend warnings), `add_pcb_vias`, `delete_pcb_tracks_and_vias`, `manage_pcb_zones`, `add_pcb_text`, `highlight_items`, `render_board`, `run_drc`
- **Datasheet Gate & Safety:**
  - Upload or download (`fetch_datasheet_url`) component PDF datasheets (`list_datasheets` auto-injected into AI context, parsed and cached locally) and approve extracted pinout/rail/decoupling specs before edits.
  - Automatic project checkpoints + 1-click rollback (`Checkpoints` tab), plus unsaved schematic `_autosave` guard.
  - Persistent local **Session History** (`History` tab) and **Active API** inspector button.

## Requirements
- **KiCad 9.0 or 10.0** with IPC API enabled (`Preferences → Plugins → ☑ Enable KiCad API`)
- **Python 3.10+** (Windows)
- At least one AI backend: **OpenCode CLI**, **Antigravity CLI (`agy`)**, or an OpenAI-compatible API key (**Nebius**, **OpenCode Zen**, etc.)

## Installation (Windows)

Download the latest release zip from **Releases**, extract it, and run:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Or clone from GitHub:

```powershell
git clone https://github.com/NgDG24/KiSpark.git
cd kispark
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Then restart KiCad, open any `.kicad_pcb` in **PCB Editor**, and launch **Tools → External Plugins → KiSpark**.

## License
MIT
