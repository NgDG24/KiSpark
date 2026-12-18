"""KiSpark stdio MCP server — gives OpenCode and Antigravity structured KiCad tools."""

from __future__ import annotations

from typing import Any
try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    from mcp.server.fastmcp import FastMCP
import kicad_tools as kt

mcp = FastMCP("kispark")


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
def list_datasheets(project_dir: str = "") -> dict[str, Any]:
    """List all uploaded/available PDF datasheets in the project and ~/.kispark/datasheets/."""
    return kt.list_datasheets(project_dir)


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
def get_schematic_symbol_pins(lib_id: str) -> dict[str, Any]:
    """Extract pin numbers, names, electrical types, and local (x, y) offsets from KiCad .kicad_sym."""
    return kt.get_schematic_symbol_pins(lib_id)


@mcp.tool()
def add_schematic_junctions(sch_path: str, points: list[dict[str, Any]]) -> dict[str, Any]:
    """Add wire junctions to .kicad_sch. points=[{x, y}, ...]."""
    return kt.add_schematic_junctions(sch_path, points)


@mcp.tool()
def add_schematic_no_connects(sch_path: str, points: list[dict[str, Any]]) -> dict[str, Any]:
    """Add no-connect (X) flags on unused pins in .kicad_sch. points=[{x, y}, ...]."""
    return kt.add_schematic_no_connects(sch_path, points)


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
def move_footprints(
    moves: list[dict[str, Any]],
    allow_overlap: bool = False,
    min_gap_mm: float = 0.3,
) -> dict[str, Any]:
    """Move/rotate footprints live in KiCad PCB Editor RAM (Ctrl+Z undoable) with hard collision guard.

    Refuses overlapping same-side moves unless allow_overlap=True.
    """
    return kt.move_footprints(moves, allow_overlap=allow_overlap, min_gap_mm=min_gap_mm)


@mcp.tool()
def check_placement_collisions(min_gap_mm: float = 0.25) -> dict[str, Any]:
    """Audit live PCB for overlapping same-side footprints and components outside Edge.Cuts."""
    return kt.check_placement_collisions(min_gap_mm=min_gap_mm)


@mcp.tool()
def legalize_placement(min_gap_mm: float = 0.4, locked_refs: list[str] | None = None) -> dict[str, Any]:
    """Automatically push overlapping same-side footprints apart until zero overlaps remain (Ctrl+Z undoable)."""
    return kt.legalize_placement(min_gap_mm=min_gap_mm, locked_refs=locked_refs)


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
def get_pcb_tracks_and_vias(net_name: str = "", layer: str = "", limit: int = 300) -> dict[str, Any]:
    """Read existing PCB tracks (with width_mm, layer, net, start/end) and vias (diameter/drill)."""
    return kt.get_pcb_tracks_and_vias(net_name=net_name, layer=layer, limit=limit)


@mcp.tool()
def get_pcb_design_rules() -> dict[str, Any]:
    """Read copper layer count and netclass rules (clearance, track width, via size) from live PCB."""
    return kt.get_pcb_design_rules()


@mcp.tool()
def get_board_outline() -> dict[str, Any]:
    """Read current Edge.Cuts outline shapes and bounding box from live KiCad PCB."""
    return kt.get_board_outline()


@mcp.tool()
def set_board_outline(
    min_x_mm: float,
    min_y_mm: float,
    max_x_mm: float,
    max_y_mm: float,
    line_width_mm: float = 0.1,
) -> dict[str, Any]:
    """Replace Edge.Cuts with a rectangular board outline live in KiCad PCB RAM (Ctrl+Z undoable)."""
    return kt.set_board_outline(min_x_mm, min_y_mm, max_x_mm, max_y_mm, line_width_mm=line_width_mm)


@mcp.tool()
def flip_footprints(refs: list[str]) -> dict[str, Any]:
    """Flip footprints between F.Cu and B.Cu live in KiCad PCB RAM (Ctrl+Z undoable)."""
    return kt.flip_footprints(refs)


@mcp.tool()
def manage_pcb_zones(
    action: str = "list",
    net_name: str = "GND",
    layer: str = "B.Cu",
    points: list[list[float]] | None = None,
    clearance_mm: float = 0.2,
    min_thickness_mm: float = 0.2,
) -> dict[str, Any]:
    """Manage copper pour zones live in KiCad PCB RAM: action='list'|'add'|'delete'|'refill'."""
    return kt.manage_pcb_zones(
        action=action,
        net_name=net_name,
        layer=layer,
        points=points,
        clearance_mm=clearance_mm,
        min_thickness_mm=min_thickness_mm,
    )


@mcp.tool()
def add_pcb_text(
    text: str,
    x_mm: float,
    y_mm: float,
    layer: str = "F.Silkscreen",
    size_mm: float = 1.0,
    angle_deg: float = 0.0,
) -> dict[str, Any]:
    """Add silkscreen or copper text live in KiCad PCB RAM (Ctrl+Z undoable)."""
    return kt.add_pcb_text(text, x_mm, y_mm, layer=layer, size_mm=size_mm, angle_deg=angle_deg)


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


@mcp.tool()
def fetch_datasheet_url(project_dir: str, url: str, filename: str = "") -> dict[str, Any]:
    """Download a PDF datasheet from URL into <project>/datasheets/ and cache extracted text."""
    return kt.fetch_datasheet_url(project_dir, url, filename=filename)


@mcp.tool()
def find_schematic_pcb_mismatches(sch_path: str) -> dict[str, Any]:
    """Compare schematic symbols against live KiCad PCB footprints (missing, extra, value drift)."""
    return kt.find_schematic_pcb_mismatches(sch_path)


@mcp.tool()
def render_board(pcb_path: str, side: str = "top", width: int = 1200, height: int = 800) -> dict[str, Any]:
    """Render PCB to a PNG image via kicad-cli pcb render for visual inspection."""
    return kt.render_board(pcb_path, side=side, width=width, height=height)


@mcp.tool()
def render_schematic(sch_path: str) -> dict[str, Any]:
    """Export schematic to SVG via kicad-cli sch export svg for visual inspection."""
    return kt.render_schematic(sch_path)


@mcp.tool()
def autoroute_nets(
    net_names: list[str],
    width_mm: float = 0.25,
    clearance_mm: float = 0.2,
    grid_mm: float = 0.25,
    via_diameter_mm: float = 0.6,
    via_drill_mm: float = 0.3,
    allow_bcu: bool = True,
) -> dict[str, Any]:
    """Obstacle-aware 2-layer A* grid autorouter live over KiCad 10 IPC (Ctrl+Z undoable)."""
    return kt.autoroute_nets(
        net_names=net_names,
        width_mm=width_mm,
        clearance_mm=clearance_mm,
        grid_mm=grid_mm,
        via_diameter_mm=via_diameter_mm,
        via_drill_mm=via_drill_mm,
        allow_bcu=allow_bcu,
    )


@mcp.tool()
def run_freerouting(dsn_path: str, max_passes: int = 10) -> dict[str, Any]:
    """Run installed FreeRouting JAR headlessly on a Specctra .dsn file to generate .ses."""
    return kt.run_freerouting(dsn_path, max_passes=max_passes)


@mcp.tool()
def measure_nets_and_wirelength(net_names: list[str] | None = None) -> dict[str, Any]:
    """Measure exact routed copper length (mm), ideal MST ratsnest length, detour ratio, and pair skew."""
    return kt.measure_nets_and_wirelength(net_names=net_names)


@mcp.tool()
def optimize_placement_rotations(refs: list[str] | None = None, min_gap_mm: float = 0.3) -> dict[str, Any]:
    """Rotate footprints (0/90/180/270 deg) to minimize total ratsnest wirelength without collisions (Ctrl+Z undoable)."""
    return kt.optimize_placement_rotations(refs=refs, min_gap_mm=min_gap_mm)


@mcp.tool()
def match_trace_lengths(
    net_a: str,
    net_b: str,
    max_skew_mm: float = 0.25,
    max_amp_mm: float = 0.8,
) -> dict[str, Any]:
    """Equalize routed copper length of two paired nets (e.g. Kelvin shunt CLN/CLP or diff pair) using 45-deg meanders."""
    return kt.match_trace_lengths(net_a, net_b, max_skew_mm=max_skew_mm, max_amp_mm=max_amp_mm)


@mcp.tool()
def auto_place_by_connectivity(anchor_refs: list[str] | None = None, min_gap_mm: float = 0.5) -> dict[str, Any]:
    """Cluster footprints by net connectivity, resolve all overlaps (0 collisions), and optimize rotations (Ctrl+Z undoable)."""
    return kt.auto_place_by_connectivity(anchor_refs=anchor_refs, min_gap_mm=min_gap_mm)


@mcp.tool()
def verify_board_quality(project_dir: str = "", sch_path: str = "", pcb_path: str = "") -> dict[str, Any]:
    """Run 6-point engineering sign-off gate: ERC, DRC, Sch<->PCB sync, placement collisions, 90-deg audit, and pair skew."""
    return kt.verify_board_quality(project_dir=project_dir, sch_path=sch_path, pcb_path=pcb_path)


@mcp.tool()
def inspect_project_snapshot(project_dir: str = "", sch_path: str = "", pcb_path: str = "") -> dict[str, Any]:
    """ONE-SHOT fast reader: returns board footprints+sizes, trace widths, outline, rules, schematic+notes, and PDFs in 1 call."""
    return kt.inspect_project_snapshot(project_dir=project_dir, sch_path=sch_path, pcb_path=pcb_path)


@mcp.tool()
def autoroute_board_freerouting(pcb_path: str, max_passes: int = 10) -> dict[str, Any]:
    """Fast whole-board autorouting in seconds via compiled FreeRouting JAR (auto-checkpoint, DSN->SES, reload KiCad, DRC)."""
    return kt.autoroute_board_freerouting(pcb_path, max_passes=max_passes)


@mcp.tool()
def analyze_circuit_topology() -> dict[str, Any]:
    """Identify power switching hot-loops, current-sense shunts (Kelvin), and board-edge connectors from live PCB."""
    return kt.analyze_circuit_topology()


if __name__ == "__main__":
    mcp.run()
