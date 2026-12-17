"""KiCad Forge stdio MCP server — gives OpenCode and Antigravity structured KiCad tools."""

from __future__ import annotations

from typing import Any
try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    from mcp.server.fastmcp import FastMCP
import kicad_tools as kt

mcp = FastMCP("kicad-forge")


@mcp.tool()
def create_checkpoint(project_dir: str, label: str = "ai_edit") -> dict[str, Any]:
    """Create a timestamped backup checkpoint of schematic & PCB files before editing."""
    return kt.create_checkpoint(project_dir, label)


@mcp.tool()
def list_checkpoints(project_dir: str) -> dict[str, Any]:
    """List saved backup checkpoints for a KiCad project."""
    return kt.list_checkpoints(project_dir)


@mcp.tool()
def rollback_checkpoint(project_dir: str, checkpoint_id: str) -> dict[str, Any]:
    """Restore schematic & PCB files from a previous checkpoint."""
    return kt.rollback_checkpoint(project_dir, checkpoint_id)


@mcp.tool()
def extract_datasheet(pdf_path: str, query: str = "", max_chars: int = 12000) -> dict[str, Any]:
    """Extract text/tables from a component PDF datasheet (cached locally to save tokens)."""
    return kt.extract_datasheet(pdf_path, query=query, max_chars=max_chars)


@mcp.tool()
def get_datasheet_specs(project_dir: str) -> dict[str, Any]:
    """Read saved datasheet constraints (pinouts, rails, decoupling caps, keepouts) for this project."""
    return kt.get_datasheet_specs(project_dir)


@mcp.tool()
def save_datasheet_spec(project_dir: str, part_name: str, spec: dict[str, Any]) -> dict[str, Any]:
    """Save extracted datasheet constraints for user review before schematic/PCB implementation."""
    return kt.save_datasheet_spec(project_dir, part_name, spec, approved=False)


@mcp.tool()
def get_schematic_summary(sch_path: str) -> dict[str, Any]:
    """Return compact JSON summary of symbols, values, footprints, and labels in a .kicad_sch."""
    return kt.get_schematic_summary(sch_path)


@mcp.tool()
def update_symbol_property(sch_path: str, reference: str, property_name: str, new_value: str) -> dict[str, Any]:
    """Safely update a symbol property (Value, Footprint, Datasheet) in .kicad_sch with auto-checkpoint."""
    return kt.update_symbol_property(sch_path, reference, property_name, new_value)


@mcp.tool()
def add_schematic_symbol(
    sch_path: str,
    lib_id: str,
    reference: str,
    value: str,
    x_mm: float,
    y_mm: float,
    footprint: str = "",
    angle: float = 0.0,
) -> dict[str, Any]:
    """Insert a symbol from KiCad libraries into .kicad_sch (auto-injects lib_symbol + checkpoint)."""
    return kt.add_schematic_symbol(sch_path, lib_id, reference, value, x_mm, y_mm, footprint=footprint, angle=angle)


@mcp.tool()
def add_schematic_wires(sch_path: str, wires: list[dict[str, Any]]) -> dict[str, Any]:
    """Add wires to .kicad_sch. wires=[{x1, y1, x2, y2}, ...]."""
    return kt.add_schematic_wires(sch_path, wires)


@mcp.tool()
def add_schematic_labels(sch_path: str, labels: list[dict[str, Any]]) -> dict[str, Any]:
    """Add net labels to .kicad_sch. labels=[{name, x, y, kind='label'|'global_label', angle=0}]."""
    return kt.add_schematic_labels(sch_path, labels)


@mcp.tool()
def rename_schematic_label(sch_path: str, old_name: str, new_name: str) -> dict[str, Any]:
    """Rename all occurrences of a net label in .kicad_sch with auto-checkpoint."""
    return kt.rename_schematic_label(sch_path, old_name, new_name)


@mcp.tool()
def delete_schematic_items(sch_path: str, references: list[str] | None = None, labels: list[str] | None = None) -> dict[str, Any]:
    """Delete symbols by Reference and/or labels by name from .kicad_sch with auto-checkpoint."""
    return kt.delete_schematic_items(sch_path, references=references, labels=labels)


@mcp.tool()
def search_kicad_libraries(query: str, kind: str = "both", limit: int = 25) -> dict[str, Any]:
    """Search installed KiCad 10 symbol and/or footprint libraries."""
    return kt.search_kicad_libraries(query, kind=kind, limit=limit)


@mcp.tool()
def run_erc(sch_path: str) -> dict[str, Any]:
    """Run KiCad schematic Electrical Rules Check (ERC) via kicad-cli."""
    return kt.run_erc(sch_path)


@mcp.tool()
def get_board_summary() -> dict[str, Any]:
    """Read live PCB state (footprints, positions, nets, tracks, vias) over KiCad 10 IPC API."""
    return kt.get_board_summary()


@mcp.tool()
def get_pcb_pads_and_nets(refs: list[str] | None = None, net_name: str = "") -> dict[str, Any]:
    """Read exact pad (x_mm, y_mm) coordinates, pad numbers, and net names from live KiCad PCB."""
    return kt.get_pcb_pads_and_nets(refs=refs, net_name=net_name)


@mcp.tool()
def move_footprints(moves: list[dict[str, Any]]) -> dict[str, Any]:
    """Move/rotate footprints live in KiCad PCB Editor RAM (Ctrl+Z undoable). moves=[{ref, x_mm, y_mm, rot_deg}]."""
    return kt.move_footprints(moves)


@mcp.tool()
def add_pcb_tracks(tracks: list[dict[str, Any]]) -> dict[str, Any]:
    """Add copper tracks live in KiCad PCB RAM (Ctrl+Z undoable). tracks=[{net, layer, width_mm, points:[[x,y],...]}]."""
    return kt.add_pcb_tracks(tracks)


@mcp.tool()
def add_pcb_vias(vias: list[dict[str, Any]]) -> dict[str, Any]:
    """Add vias live in KiCad PCB RAM (Ctrl+Z undoable). vias=[{net, x_mm, y_mm, diameter_mm, drill_mm}]."""
    return kt.add_pcb_vias(vias)


@mcp.tool()
def delete_pcb_tracks_and_vias(net_names: list[str] | None = None, layer: str = "", delete_all: bool = False) -> dict[str, Any]:
    """Delete tracks/vias by net name or layer live in KiCad PCB RAM (Ctrl+Z undoable)."""
    return kt.delete_pcb_tracks_and_vias(net_names=net_names, layer=layer, delete_all=delete_all)


@mcp.tool()
def highlight_items(refs: list[str]) -> dict[str, Any]:
    """Highlight footprints live in KiCad PCB Editor so the user sees what you are working on."""
    return kt.highlight_items(refs)


@mcp.tool()
def run_drc(pcb_path: str) -> dict[str, Any]:
    """Run KiCad PCB Design Rules Check (DRC) via kicad-cli."""
    return kt.run_drc(pcb_path)


@mcp.tool()
def audit_against_datasheets(project_dir: str, sch_path: str = "") -> dict[str, Any]:
    """Cross-check schematic symbols against saved datasheet specifications."""
    return kt.audit_against_datasheets(project_dir, sch_path=sch_path)


if __name__ == "__main__":
    mcp.run()
