# KiCad Forge

A lightweight, datasheet-driven AI engineering plugin natively docked inside **KiCad 9 / 10** (PCB & Schematic Editor).

## Features
- **Multi-Backend AI:**
  - **OpenCode CLI** (auto-discovers models, isolated data/config dir, attached `kicad-forge` MCP server)
  - **Antigravity CLI (`agy`)** (auto-discovers models + MCP server)
  - **Direct API (OpenAI-compatible):** built-in presets for **Nebius Token Factory**, **Nebius AI Studio**, **OpenCode Zen**, or any custom endpoint with live `/v1/models` discovery and native tool calling
- **Live Execution Visibility:** streams every thinking step, tool call, and tool output directly in the docked panel, with live PCB component highlighting and a working **Stop** button.
- **Schematic & PCB Editing Tools (24 MCP / 21 Direct API tools):**
  - **Schematic:** `get_schematic_summary`, `search_kicad_libraries`, `add_schematic_symbol`, `update_symbol_property`, `add_schematic_wires`, `add_schematic_labels`, `rename_schematic_label`, `delete_schematic_items`, `run_erc`
  - **PCB (Live KiCad IPC — `Ctrl+Z` undoable):** `get_board_summary`, `get_pcb_pads_and_nets`, `move_footprints`, `add_pcb_tracks`, `add_pcb_vias`, `delete_pcb_tracks_and_vias`, `highlight_items`, `run_drc`
- **Datasheet Gate & Safety:**
  - Upload component PDF datasheets (parsed and cached locally to save tokens) and approve extracted pinout/rail/decoupling specs before edits.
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
git clone https://github.com/NgDG24/kicad-forge.git
cd kicad-forge
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Then restart KiCad, open any `.kicad_pcb` in **PCB Editor**, and launch **Tools → External Plugins → KiCad Forge**.

## License
MIT
