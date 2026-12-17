"""Deterministic, quota-saving KiCad 10 engineering tools for KiSpark.

Provides safe schematic/PCB inspection, datasheet constraint extraction,
checkpoint/rollback, live KiCad IPC edits, and kicad-cli ERC/DRC verification.
"""

from __future__ import annotations

import heapq
import json
import math
import os
import re
import shutil
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any


def find_kicad_cli() -> str | None:
    env_cli = os.environ.get("KICAD_CLI", "").strip()
    if env_cli and os.path.isfile(env_cli):
        return env_cli
    found = shutil.which("kicad-cli")
    if found:
        return found
    for ver in ("10.0", "9.0", "8.0"):
        cand = Path(f"C:/Program Files/KiCad/{ver}/bin/kicad-cli.exe")
        if cand.is_file():
            return str(cand)
    return None


def find_kicad_share_dir() -> Path | None:
    for ver in ("10.0", "9.0", "8.0"):
        cand = Path(f"C:/Program Files/KiCad/{ver}/share/kicad")
        if cand.is_dir():
            return cand
    return None


def _forge_dir(project_dir: str) -> Path:
    d = Path(project_dir) / ".kispark"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# Checkpoints & Safety
# ---------------------------------------------------------------------------

def create_checkpoint(project_dir: str, label: str = "manual") -> dict[str, Any]:
    """Snapshot all .kicad_sch, .kicad_pcb, .kicad_pro files in project_dir."""
    pdir = Path(project_dir)
    if not pdir.is_dir():
        return {"ok": False, "error": f"Project directory not found: {project_dir}"}
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_label = re.sub(r"[^a-zA-Z0-9_-]+", "_", label).strip("_")[:40] or "snap"
    cid = f"{ts}_{safe_label}"
    cdir = _forge_dir(project_dir) / "checkpoints" / cid
    cdir.mkdir(parents=True, exist_ok=True)

    copied: list[str] = []
    for ext in ("*.kicad_sch", "*.kicad_pcb", "*.kicad_pro"):
        for f in pdir.glob(ext):
            shutil.copy2(f, cdir / f.name)
            copied.append(f.name)

    meta = {
        "id": cid,
        "label": label,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "files": copied,
    }
    (cdir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return {"ok": True, "checkpoint": meta}


def list_checkpoints(project_dir: str) -> dict[str, Any]:
    croot = _forge_dir(project_dir) / "checkpoints"
    if not croot.is_dir():
        return {"ok": True, "checkpoints": []}
    items: list[dict[str, Any]] = []
    for d in sorted(croot.iterdir(), reverse=True):
        meta_path = d / "meta.json"
        if meta_path.is_file():
            try:
                items.append(json.loads(meta_path.read_text(encoding="utf-8")))
            except Exception:
                pass
    return {"ok": True, "checkpoints": items[:30]}


def rollback_checkpoint(project_dir: str, checkpoint_id: str) -> dict[str, Any]:
    """Restore schematic/PCB files from a saved checkpoint (creates a safety backup first)."""
    pdir = Path(project_dir)
    cdir = _forge_dir(project_dir) / "checkpoints" / checkpoint_id
    if not cdir.is_dir():
        return {"ok": False, "error": f"Checkpoint not found: {checkpoint_id}"}

    # Always snapshot current state before overwriting
    create_checkpoint(project_dir, f"before_rollback_{checkpoint_id[:15]}")
    restored: list[str] = []
    for f in cdir.iterdir():
        if f.name == "meta.json":
            continue
        shutil.copy2(f, pdir / f.name)
        restored.append(f.name)
    return {"ok": True, "restored": restored, "checkpoint_id": checkpoint_id}


def _check_autosave_guard(sch_path: Path) -> str | None:
    """Warn/block if KiCad has a newer _autosave file (unsaved Schematic Editor edits)."""
    autosave = sch_path.parent / f"_autosave-{sch_path.name}"
    if autosave.is_file() and autosave.stat().st_mtime > sch_path.stat().st_mtime:
        return (
            f"Refused: '{autosave.name}' is newer than '{sch_path.name}'. "
            "Save (Ctrl+S) or discard unsaved edits in KiCad Schematic Editor first."
        )
    return None


# ---------------------------------------------------------------------------
# Datasheet Extraction & Constraints Gate
# ---------------------------------------------------------------------------

def extract_datasheet(pdf_path: str, query: str = "", max_chars: int = 12000) -> dict[str, Any]:
    """Extract text from a PDF datasheet with local caching to save AI tokens."""
    p = Path(pdf_path)
    if not p.is_file():
        return {"ok": False, "error": f"PDF not found: {pdf_path}"}

    cache_path = p.with_suffix(p.suffix + ".forge_cache.txt")
    if cache_path.is_file() and cache_path.stat().st_mtime >= p.stat().st_mtime:
        full_text = cache_path.read_text(encoding="utf-8", errors="replace")
        page_count = full_text.count("\n--- PAGE ")
    else:
        from pypdf import PdfReader
        reader = PdfReader(str(p))
        page_count = len(reader.pages)
        chunks: list[str] = []
        for idx, page in enumerate(reader.pages, 1):
            txt = (page.extract_text() or "").strip()
            if txt:
                chunks.append(f"\n--- PAGE {idx} ---\n{txt}")
        full_text = "\n".join(chunks)
        try:
            cache_path.write_text(full_text, encoding="utf-8")
        except Exception:
            pass

    if query.strip():
        terms = [t.lower() for t in re.split(r"\s+", query.strip()) if t]
        pages = full_text.split("\n--- PAGE ")
        matched = []
        for pg in pages:
            low = pg.lower()
            score = sum(low.count(t) for t in terms)
            if score > 0:
                matched.append((score, "--- PAGE " + pg))
        matched.sort(key=lambda x: x[0], reverse=True)
        out = "\n".join(m[1] for m in matched)[:max_chars]
        return {
            "ok": True,
            "file": p.name,
            "pages": page_count,
            "query": query,
            "matched_pages": len(matched),
            "excerpt": out,
        }

    return {
        "ok": True,
        "file": p.name,
        "pages": page_count,
        "excerpt": full_text[:max_chars],
        "truncated": len(full_text) > max_chars,
    }


def _specs_path(project_dir: str) -> Path:
    return _forge_dir(project_dir) / "datasheet_specs.json"


def get_datasheet_specs(project_dir: str) -> dict[str, Any]:
    sp = _specs_path(project_dir)
    if not sp.is_file():
        return {"ok": True, "specs": {}}
    try:
        return {"ok": True, "specs": json.loads(sp.read_text(encoding="utf-8"))}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def save_datasheet_spec(
    project_dir: str,
    part_name: str,
    spec: dict[str, Any],
    approved: bool = False,
) -> dict[str, Any]:
    """Save extracted datasheet constraints (pinout, rails, decoupling, keepouts) for review."""
    sp = _specs_path(project_dir)
    data: dict[str, Any] = {}
    if sp.is_file():
        try:
            data = json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[part_name] = {
        "part_name": part_name,
        "approved": approved,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        **spec,
    }
    sp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"ok": True, "part_name": part_name, "approved": approved, "total_specs": len(data)}


# ---------------------------------------------------------------------------
# Schematic Inspection, Safe Edits, Library Search & ERC
# ---------------------------------------------------------------------------

def _iter_sexpr_blocks(text: str, head: str):
    """Yield top-level/nested S-expression blocks starting with `(<head> `."""
    needle = f"({head}"
    i = 0
    n = len(text)
    while True:
        idx = text.find(needle, i)
        if idx == -1:
            break
        after = idx + len(needle)
        if after < n and text[after] not in (" ", "\t", "\r", "\n"):
            i = after
            continue
        depth = 0
        in_str = False
        esc = False
        j = idx
        while j < n:
            ch = text[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        yield idx, j + 1, text[idx : j + 1]
                        i = j + 1
                        break
            j += 1
        else:
            break


def _prop_value(block: str, prop_name: str) -> str:
    m = re.search(rf'\(property\s+"{re.escape(prop_name)}"\s+"((?:\\.|[^"\\])*)"', block)
    return m.group(1) if m else ""


def get_schematic_summary(sch_path: str) -> dict[str, Any]:
    """Return a compact token-saving summary of a .kicad_sch file."""
    p = Path(sch_path)
    if not p.is_file():
        return {"ok": False, "error": f"Schematic not found: {sch_path}"}
    text = p.read_text(encoding="utf-8", errors="replace")

    symbols: list[dict[str, str]] = []
    for _, _, blk in _iter_sexpr_blocks(text, "symbol"):
        # Skip library definitions inside (lib_symbols ...) which have no (uuid ...)
        if "(lib_id " not in blk:
            continue
        ref = _prop_value(blk, "Reference")
        if not ref or ref.startswith("#"):
            continue
        lib_m = re.search(r'\(lib_id\s+"([^"]+)"\)', blk)
        symbols.append({
            "ref": ref,
            "value": _prop_value(blk, "Value"),
            "footprint": _prop_value(blk, "Footprint"),
            "datasheet": _prop_value(blk, "Datasheet"),
            "lib_id": lib_m.group(1) if lib_m else "",
        })

    labels = sorted(set(re.findall(r'\((?:global_label|label|hierarchical_label)\s+"([^"]+)"', text)))
    sheets = re.findall(r'\(property\s+"Sheetfile"\s+"([^"]+)"', text)
    return {
        "ok": True,
        "file": str(p),
        "symbol_count": len(symbols),
        "symbols": symbols,
        "labels": labels,
        "sub_sheets": sheets,
    }


def update_symbol_property(
    sch_path: str,
    reference: str,
    property_name: str,
    new_value: str,
) -> dict[str, Any]:
    """Safely update a symbol property (Value, Footprint, Datasheet, etc.) with checkpoint."""
    p = Path(sch_path)
    if not p.is_file():
        return {"ok": False, "error": f"Schematic not found: {sch_path}"}
    guard = _check_autosave_guard(p)
    if guard:
        return {"ok": False, "error": guard}

    text = p.read_text(encoding="utf-8")
    target_span = None
    for start, end, blk in _iter_sexpr_blocks(text, "symbol"):
        if "(lib_id " not in blk:
            continue
        if _prop_value(blk, "Reference") == reference:
            target_span = (start, end, blk)
            break

    if not target_span:
        return {"ok": False, "error": f"Symbol reference '{reference}' not found in {p.name}"}

    start, end, blk = target_span
    escaped = new_value.replace("\\", "\\\\").replace('"', '\\"')
    pat = re.compile(rf'(\(property\s+"{re.escape(property_name)}"\s+)"(?:\\.|[^"\\])*"')
    if not pat.search(blk):
        return {"ok": False, "error": f"Property '{property_name}' not found on {reference}"}

    create_checkpoint(str(p.parent), f"sch_prop_{reference}_{property_name}")
    new_blk = pat.sub(rf'\1"{escaped}"', blk, count=1)
    new_text = text[:start] + new_blk + text[end:]
    p.write_text(new_text, encoding="utf-8")
    return {
        "ok": True,
        "reference": reference,
        "property": property_name,
        "value": new_value,
        "note": "Saved to disk. If Schematic Editor is open, use File -> Revert to reload.",
    }


def _insert_before_sch_end(text: str, snippet: str) -> str:
    idx = text.rfind(")")
    if idx == -1:
        raise ValueError("Invalid .kicad_sch: missing closing ')'")
    return text[:idx].rstrip() + "\n" + snippet.rstrip() + "\n)\n"


def _check_balanced_parens(text: str) -> bool:
    depth = 0
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    return False
    return depth == 0 and not in_str


def _extract_lib_symbol_def(lib_id: str) -> str | None:
    """Extract a symbol S-expression from KiCad's installed .kicad_sym library and qualify its name."""
    if ":" not in lib_id:
        return None
    lib_name, sym_name = lib_id.split(":", 1)
    share = find_kicad_share_dir()
    if not share:
        return None
    lib_file = share / "symbols" / f"{lib_name}.kicad_sym"
    if not lib_file.is_file():
        return None
    txt = lib_file.read_text(encoding="utf-8", errors="replace")
    for _, _, blk in _iter_sexpr_blocks(txt, "symbol"):
        m = re.match(r'\(symbol\s+"([^"]+)"', blk)
        if m and m.group(1) == sym_name:
            # KiCad schematic lib_symbols requires the top symbol name to be "<lib>:<sym>"
            return re.sub(
                r'^\(symbol\s+"[^"]+"',
                f'(symbol "{lib_id}"',
                blk,
                count=1,
            )
    return None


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
    """Insert a symbol from KiCad libraries into .kicad_sch with auto-checkpoint."""
    p = Path(sch_path)
    if not p.is_file():
        return {"ok": False, "error": f"Schematic not found: {sch_path}"}
    guard = _check_autosave_guard(p)
    if guard:
        return {"ok": False, "error": guard}

    text = p.read_text(encoding="utf-8")
    # Ensure lib_symbol definition exists inside (lib_symbols ...)
    if f'(symbol "{lib_id}"' not in text:
        sym_def = _extract_lib_symbol_def(lib_id)
        if not sym_def:
            return {"ok": False, "error": f"Symbol '{lib_id}' not found in installed KiCad symbol libraries."}
        ls_idx = text.find("(lib_symbols")
        if ls_idx != -1:
            for s, e, blk in _iter_sexpr_blocks(text[ls_idx:], "lib_symbols"):
                abs_e = ls_idx + e
                text = text[: abs_e - 1].rstrip() + "\n    " + sym_def + "\n  )" + text[abs_e:]
                break

    uid = str(uuid.uuid4())
    esc_val = value.replace("\\", "\\\\").replace('"', '\\"')
    esc_fp = footprint.replace("\\", "\\\\").replace('"', '\\"')
    sym_inst = (
        f'  (symbol (lib_id "{lib_id}") (at {x_mm:.2f} {y_mm:.2f} {angle:g}) (unit 1)\n'
        f'    (in_bom yes) (on_board yes) (dnp no)\n'
        f'    (uuid "{uid}")\n'
        f'    (property "Reference" "{reference}" (at {x_mm:.2f} {y_mm - 2.54:.2f} 0) (effects (font (size 1.27 1.27))))\n'
        f'    (property "Value" "{esc_val}" (at {x_mm:.2f} {y_mm + 2.54:.2f} 0) (effects (font (size 1.27 1.27))))\n'
        f'    (property "Footprint" "{esc_fp}" (at {x_mm:.2f} {y_mm:.2f} 0) (effects (font (size 1.27 1.27)) hide))\n'
        f'    (property "Datasheet" "" (at {x_mm:.2f} {y_mm:.2f} 0) (effects (font (size 1.27 1.27)) hide))\n'
        f'  )'
    )
    new_text = _insert_before_sch_end(text, sym_inst)
    if not _check_balanced_parens(new_text):
        return {"ok": False, "error": "Aborted: generated schematic S-expression has unbalanced parentheses."}

    create_checkpoint(str(p.parent), f"sch_add_{reference}")
    p.write_text(new_text, encoding="utf-8")
    return {"ok": True, "added": reference, "lib_id": lib_id, "at": [x_mm, y_mm], "uuid": uid}


def add_schematic_wires(sch_path: str, wires: list[dict[str, Any]]) -> dict[str, Any]:
    """Add wires to .kicad_sch. wires=[{"x1": 100.0, "y1": 80.0, "x2": 110.0, "y2": 80.0}, ...]."""
    p = Path(sch_path)
    if not p.is_file():
        return {"ok": False, "error": f"Schematic not found: {sch_path}"}
    guard = _check_autosave_guard(p)
    if guard:
        return {"ok": False, "error": guard}
    if not wires:
        return {"ok": False, "error": "No wires provided."}

    lines = []
    for w in wires:
        uid = str(uuid.uuid4())
        lines.append(
            f'  (wire (pts (xy {float(w["x1"]):.2f} {float(w["y1"]):.2f}) '
            f'(xy {float(w["x2"]):.2f} {float(w["y2"]):.2f})) '
            f'(stroke (width 0) (type default)) (uuid "{uid}"))'
        )
    text = p.read_text(encoding="utf-8")
    new_text = _insert_before_sch_end(text, "\n".join(lines))
    if not _check_balanced_parens(new_text):
        return {"ok": False, "error": "Aborted: unbalanced parentheses."}

    create_checkpoint(str(p.parent), f"sch_wires_{len(wires)}")
    p.write_text(new_text, encoding="utf-8")
    return {"ok": True, "wires_added": len(wires)}


def add_schematic_labels(sch_path: str, labels: list[dict[str, Any]]) -> dict[str, Any]:
    """Add net labels to .kicad_sch. labels=[{"name": "VCC_3V3", "x": 100.0, "y": 80.0, "kind": "global_label", "angle": 0}]."""
    p = Path(sch_path)
    if not p.is_file():
        return {"ok": False, "error": f"Schematic not found: {sch_path}"}
    guard = _check_autosave_guard(p)
    if guard:
        return {"ok": False, "error": guard}
    if not labels:
        return {"ok": False, "error": "No labels provided."}

    lines = []
    for lb in labels:
        kind = str(lb.get("kind") or "label")
        if kind not in ("label", "global_label", "hierarchical_label"):
            kind = "label"
        name = str(lb["name"]).replace('"', '\\"')
        x, y = float(lb["x"]), float(lb["y"])
        ang = float(lb.get("angle", 0))
        uid = str(uuid.uuid4())
        shape = f' (shape {lb.get("shape", "bidirectional")})' if kind != "label" else ""
        lines.append(
            f'  ({kind} "{name}"{shape} (at {x:.2f} {y:.2f} {ang:g}) '
            f'(effects (font (size 1.27 1.27))) (uuid "{uid}"))'
        )
    text = p.read_text(encoding="utf-8")
    new_text = _insert_before_sch_end(text, "\n".join(lines))
    if not _check_balanced_parens(new_text):
        return {"ok": False, "error": "Aborted: unbalanced parentheses."}

    create_checkpoint(str(p.parent), f"sch_labels_{len(labels)}")
    p.write_text(new_text, encoding="utf-8")
    return {"ok": True, "labels_added": len(labels)}


def rename_schematic_label(sch_path: str, old_name: str, new_name: str) -> dict[str, Any]:
    """Rename all label / global_label / hierarchical_label instances from old_name to new_name."""
    p = Path(sch_path)
    if not p.is_file():
        return {"ok": False, "error": f"Schematic not found: {sch_path}"}
    guard = _check_autosave_guard(p)
    if guard:
        return {"ok": False, "error": guard}

    text = p.read_text(encoding="utf-8")
    pat = re.compile(rf'(\((?:global_label|hierarchical_label|label)\s+)"{re.escape(old_name)}"')
    esc_new = new_name.replace("\\", "\\\\").replace('"', '\\"')
    new_text, count = pat.subn(rf'\1"{esc_new}"', text)
    if count == 0:
        return {"ok": False, "error": f"Label '{old_name}' not found."}

    create_checkpoint(str(p.parent), f"sch_rename_{old_name}")
    p.write_text(new_text, encoding="utf-8")
    return {"ok": True, "old_name": old_name, "new_name": new_name, "occurrences": count}


def delete_schematic_items(
    sch_path: str,
    references: list[str] | None = None,
    labels: list[str] | None = None,
) -> dict[str, Any]:
    """Delete symbols by Reference and/or net labels by name from .kicad_sch with auto-checkpoint."""
    p = Path(sch_path)
    if not p.is_file():
        return {"ok": False, "error": f"Schematic not found: {sch_path}"}
    guard = _check_autosave_guard(p)
    if guard:
        return {"ok": False, "error": guard}

    want_refs = set(references or [])
    want_labels = set(labels or [])
    if not want_refs and not want_labels:
        return {"ok": False, "error": "Provide references and/or labels to delete."}

    text = p.read_text(encoding="utf-8")
    spans: list[tuple[int, int]] = []
    removed_refs: list[str] = []
    removed_labels: list[str] = []

    if want_refs:
        for s, e, blk in _iter_sexpr_blocks(text, "symbol"):
            if "(lib_id " not in blk:
                continue
            ref = _prop_value(blk, "Reference")
            if ref in want_refs:
                spans.append((s, e))
                removed_refs.append(ref)

    if want_labels:
        for head in ("label", "global_label", "hierarchical_label"):
            for s, e, blk in _iter_sexpr_blocks(text, head):
                m = re.match(rf'\({head}\s+"([^"]+)"', blk)
                if m and m.group(1) in want_labels:
                    spans.append((s, e))
                    removed_labels.append(m.group(1))

    if not spans:
        return {"ok": False, "error": "No matching items found to delete."}

    spans.sort(key=lambda x: x[0], reverse=True)
    new_text = text
    for s, e in spans:
        new_text = new_text[:s] + new_text[e:]
    if not _check_balanced_parens(new_text):
        return {"ok": False, "error": "Aborted: unbalanced parentheses after deletion."}

    create_checkpoint(str(p.parent), "sch_delete_items")
    p.write_text(new_text, encoding="utf-8")
    return {"ok": True, "removed_refs": removed_refs, "removed_labels": removed_labels}


def get_schematic_symbol_pins(lib_id: str) -> dict[str, Any]:
    """Extract pin numbers, names, electrical types, and local (x, y) offsets from KiCad .kicad_sym."""
    sym_def = _extract_lib_symbol_def(lib_id)
    if not sym_def:
        return {"ok": False, "error": f"Symbol '{lib_id}' not found in KiCad symbol libraries."}
    pins: list[dict[str, Any]] = []
    for _, _, pblk in _iter_sexpr_blocks(sym_def, "pin"):
        head_m = re.match(r'\(pin\s+(\S+)\s+(\S+)', pblk)
        at_m = re.search(r'\(at\s+([-\d.]+)\s+([-\d.]+)(?:\s+([-\d.]+))?\)', pblk)
        len_m = re.search(r'\(length\s+([-\d.]+)\)', pblk)
        name_m = re.search(r'\(name\s+"([^"]*)"', pblk)
        num_m = re.search(r'\(number\s+"([^"]*)"', pblk)
        pins.append({
            "number": num_m.group(1) if num_m else "",
            "name": name_m.group(1) if name_m else "",
            "etype": head_m.group(1) if head_m else "",
            "x_mm": float(at_m.group(1)) if at_m else 0.0,
            "y_mm": float(at_m.group(2)) if at_m else 0.0,
            "angle": float(at_m.group(3) or 0) if at_m else 0.0,
            "length_mm": float(len_m.group(1)) if len_m else 0.0,
        })
    return {"ok": True, "lib_id": lib_id, "pin_count": len(pins), "pins": pins}


def add_schematic_junctions(sch_path: str, points: list[dict[str, Any]]) -> dict[str, Any]:
    """Add wire junctions to .kicad_sch. points=[{"x": 100.0, "y": 80.0}, ...]."""
    p = Path(sch_path)
    if not p.is_file():
        return {"ok": False, "error": f"Schematic not found: {sch_path}"}
    guard = _check_autosave_guard(p)
    if guard:
        return {"ok": False, "error": guard}
    if not points:
        return {"ok": False, "error": "No points provided."}

    lines = [
        f'  (junction (at {float(pt["x"]):.2f} {float(pt["y"]):.2f}) (diameter 0) (color 0 0 0 0) (uuid "{uuid.uuid4()}"))'
        for pt in points
    ]
    new_text = _insert_before_sch_end(p.read_text(encoding="utf-8"), "\n".join(lines))
    if not _check_balanced_parens(new_text):
        return {"ok": False, "error": "Aborted: unbalanced parentheses."}
    create_checkpoint(str(p.parent), f"sch_junctions_{len(points)}")
    p.write_text(new_text, encoding="utf-8")
    return {"ok": True, "junctions_added": len(points)}


def add_schematic_no_connects(sch_path: str, points: list[dict[str, Any]]) -> dict[str, Any]:
    """Add no-connect flags (X) on unused pins in .kicad_sch. points=[{"x": 100.0, "y": 80.0}, ...]."""
    p = Path(sch_path)
    if not p.is_file():
        return {"ok": False, "error": f"Schematic not found: {sch_path}"}
    guard = _check_autosave_guard(p)
    if guard:
        return {"ok": False, "error": guard}
    if not points:
        return {"ok": False, "error": "No points provided."}

    lines = [
        f'  (no_connect (at {float(pt["x"]):.2f} {float(pt["y"]):.2f}) (uuid "{uuid.uuid4()}"))'
        for pt in points
    ]
    new_text = _insert_before_sch_end(p.read_text(encoding="utf-8"), "\n".join(lines))
    if not _check_balanced_parens(new_text):
        return {"ok": False, "error": "Aborted: unbalanced parentheses."}
    create_checkpoint(str(p.parent), f"sch_noconnect_{len(points)}")
    p.write_text(new_text, encoding="utf-8")
    return {"ok": True, "no_connects_added": len(points)}


def search_kicad_libraries(query: str, kind: str = "both", limit: int = 25) -> dict[str, Any]:
    """Search installed KiCad 10 symbol and/or footprint libraries."""
    share = find_kicad_share_dir()
    if not share:
        return {"ok": False, "error": "KiCad share/kicad directory not found."}
    q = query.strip().lower()
    if not q:
        return {"ok": False, "error": "Empty query."}

    results: dict[str, list[str]] = {}
    if kind in ("symbol", "symbols", "both"):
        syms: list[str] = []
        sym_dir = share / "symbols"
        if sym_dir.is_dir():
            for lib_file in sorted(sym_dir.glob("*.kicad_sym")):
                txt = lib_file.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r'\(symbol\s+"([^"]+)"', txt):
                    name = m.group(1)
                    if "_" in name and name.rsplit("_", 1)[-1].isdigit():
                        continue  # skip sub-unit like Foo_1_1
                    if q in name.lower() or q in lib_file.stem.lower():
                        syms.append(f"{lib_file.stem}:{name}")
                        if len(syms) >= limit:
                            break
                if len(syms) >= limit:
                    break
        results["symbols"] = syms

    if kind in ("footprint", "footprints", "both"):
        fps: list[str] = []
        fp_dir = share / "footprints"
        if fp_dir.is_dir():
            for pretty in sorted(fp_dir.glob("*.pretty")):
                for mod in pretty.glob("*.kicad_mod"):
                    full = f"{pretty.stem}:{mod.stem}"
                    if q in full.lower():
                        fps.append(full)
                        if len(fps) >= limit:
                            break
                if len(fps) >= limit:
                    break
        results["footprints"] = fps

    return {"ok": True, "query": query, **results}


def run_erc(sch_path: str) -> dict[str, Any]:
    """Run kicad-cli schematic ERC and return structured violations."""
    cli = find_kicad_cli()
    if not cli:
        return {"ok": False, "error": "kicad-cli not found."}
    p = Path(sch_path)
    if not p.is_file():
        return {"ok": False, "error": f"Schematic not found: {sch_path}"}

    out_json = _forge_dir(str(p.parent)) / "last_erc.json"
    proc = subprocess.run(
        [cli, "sch", "erc", "--format", "json", "--output", str(out_json), str(p)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if not out_json.is_file():
        return {"ok": False, "error": proc.stderr or proc.stdout or f"ERC exit {proc.returncode}"}

    report = json.loads(out_json.read_text(encoding="utf-8", errors="replace"))
    violations: list[dict[str, Any]] = []
    for sheet in report.get("sheets", []):
        for v in sheet.get("violations", []):
            violations.append({
                "severity": v.get("severity"),
                "type": v.get("type"),
                "description": v.get("description"),
                "items": [it.get("description") for it in v.get("items", [])],
            })
    errors = sum(1 for v in violations if v.get("severity") == "error")
    warnings = sum(1 for v in violations if v.get("severity") == "warning")
    return {
        "ok": True,
        "errors": errors,
        "warnings": warnings,
        "total": len(violations),
        "violations": violations[:60],
    }


# ---------------------------------------------------------------------------
# Live PCB IPC Tools (kicad-python) & DRC
# ---------------------------------------------------------------------------

def _connect_board():
    from kipy import KiCad
    kicad = KiCad()
    board = kicad.get_board()
    return kicad, board


def get_board_summary() -> dict[str, Any]:
    """Read live PCB state over KiCad 10 IPC API (zero file overwrite)."""
    try:
        _, board = _connect_board()
        fps = board.get_footprints()
        tracks = board.get_tracks()
        vias = board.get_vias()
        nets = board.get_nets()
        fp_list = []
        for fp in fps:
            pos = fp.position
            fp_list.append({
                "ref": fp.reference_field.text.value,
                "value": fp.value_field.text.value,
                "x_mm": round(pos.x / 1e6, 3),
                "y_mm": round(pos.y / 1e6, 3),
                "rot_deg": round(fp.orientation.degrees, 1),
                "layer": str(fp.layer),
            })
        fp_list.sort(key=lambda x: x["ref"])
        return {
            "ok": True,
            "board_name": getattr(board, "name", ""),
            "footprint_count": len(fp_list),
            "track_count": len(tracks),
            "via_count": len(vias),
            "net_count": len(nets),
            "footprints": fp_list[:200],
        }
    except Exception as e:
        return {"ok": False, "error": f"KiCad IPC unavailable (open PCB Editor & enable KiCad API): {e}"}


def move_footprints(moves: list[dict[str, Any]]) -> dict[str, Any]:
    """Move/rotate footprints live in KiCad RAM (undoable via Ctrl+Z).

    moves: [{"ref": "R1", "x_mm": 100.0, "y_mm": 80.0, "rot_deg": 90.0}, ...]
    """
    try:
        from kipy.geometry import Vector2, Angle
        _, board = _connect_board()
        fps_by_ref = {fp.reference_field.text.value: fp for fp in board.get_footprints()}
        to_update = []
        missing = []
        for m in moves:
            ref = str(m.get("ref", ""))
            fp = fps_by_ref.get(ref)
            if not fp:
                missing.append(ref)
                continue
            if "x_mm" in m and "y_mm" in m:
                fp.position = Vector2.from_xy(int(round(float(m["x_mm"]) * 1e6)), int(round(float(m["y_mm"]) * 1e6)))
            if "rot_deg" in m:
                fp.orientation = Angle.from_degrees(float(m["rot_deg"]))
            to_update.append(fp)

        if not to_update:
            return {"ok": False, "error": f"No matching footprints found. Missing: {missing}"}

        commit = board.begin_commit()
        board.update_items(to_update)
        board.push_commit(commit, f"KiSpark: move {len(to_update)} footprint(s)")
        return {"ok": True, "moved": [fp.reference_field.text.value for fp in to_update], "missing": missing}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def highlight_items(refs: list[str] | None = None) -> dict[str, Any]:
    """Select/highlight footprints live in KiCad PCB Editor so the user sees AI progress."""
    try:
        _, board = _connect_board()
        want = set(refs or [])
        targets = [fp for fp in board.get_footprints() if fp.reference_field.text.value in want]
        board.clear_selection()
        if targets:
            board.add_to_selection(targets)
        return {"ok": True, "highlighted": [fp.reference_field.text.value for fp in targets]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def get_pcb_pads_and_nets(refs: list[str] | None = None, net_name: str = "") -> dict[str, Any]:
    """Return exact pad coordinates (x_mm, y_mm), pad numbers, and net names from live KiCad PCB."""
    try:
        _, board = _connect_board()
        want_refs = set(refs or [])
        pads_out = []
        for fp in board.get_footprints():
            ref = fp.reference_field.text.value
            if want_refs and ref not in want_refs:
                continue
            for pad in fp.definition.pads:
                nname = pad.net.name if getattr(pad, "net", None) else ""
                if net_name and nname != net_name:
                    continue
                pos = pad.position
                pads_out.append({
                    "ref": ref,
                    "pad": pad.number,
                    "net": nname,
                    "x_mm": round(pos.x / 1e6, 3),
                    "y_mm": round(pos.y / 1e6, 3),
                })
        return {"ok": True, "count": len(pads_out), "pads": pads_out[:300]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def add_pcb_tracks(tracks: list[dict[str, Any]]) -> dict[str, Any]:
    """Add copper tracks live in KiCad PCB RAM (Ctrl+Z undoable).

    tracks=[{"net": "GND", "layer": "F.Cu", "width_mm": 0.25, "points": [[x1,y1],[x2,y2],...]}]
    """
    try:
        from kipy.board_types import Track
        from kipy.geometry import Vector2

        _, board = _connect_board()
        nets_by_name = {n.name: n for n in board.get_nets()}
        new_items = []
        for spec in tracks:
            pts = spec.get("points") or []
            if len(pts) < 2:
                continue
            layer_name = str(spec.get("layer") or "F.Cu")
            layer = board.get_layer_by_name(layer_name)
            width_nm = int(round(float(spec.get("width_mm", 0.25)) * 1e6))
            net_obj = nets_by_name.get(str(spec.get("net") or ""))
            for i in range(len(pts) - 1):
                t = Track()
                t.start = Vector2.from_xy(int(round(float(pts[i][0]) * 1e6)), int(round(float(pts[i][1]) * 1e6)))
                t.end = Vector2.from_xy(int(round(float(pts[i + 1][0]) * 1e6)), int(round(float(pts[i + 1][1]) * 1e6)))
                t.width = width_nm
                if layer is not None:
                    t.layer = layer
                if net_obj is not None:
                    t.net = net_obj
                new_items.append(t)

        if not new_items:
            return {"ok": False, "error": "No valid track segments provided (each track needs >=2 points)."}

        commit = board.begin_commit()
        board.create_items(new_items)
        board.push_commit(commit, f"KiSpark: add {len(new_items)} track segment(s)")
        return {"ok": True, "segments_added": len(new_items)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def add_pcb_vias(vias: list[dict[str, Any]]) -> dict[str, Any]:
    """Add vias live in KiCad PCB RAM (Ctrl+Z undoable).

    vias=[{"net": "GND", "x_mm": 100.0, "y_mm": 80.0, "diameter_mm": 0.6, "drill_mm": 0.3}]
    """
    try:
        from kipy.board_types import Via
        from kipy.geometry import Vector2

        _, board = _connect_board()
        nets_by_name = {n.name: n for n in board.get_nets()}
        new_items = []
        for spec in vias:
            v = Via()
            v.position = Vector2.from_xy(int(round(float(spec["x_mm"]) * 1e6)), int(round(float(spec["y_mm"]) * 1e6)))
            v.diameter = int(round(float(spec.get("diameter_mm", 0.6)) * 1e6))
            v.drill_diameter = int(round(float(spec.get("drill_mm", 0.3)) * 1e6))
            net_obj = nets_by_name.get(str(spec.get("net") or ""))
            if net_obj is not None:
                v.net = net_obj
            new_items.append(v)

        if not new_items:
            return {"ok": False, "error": "No vias provided."}

        commit = board.begin_commit()
        board.create_items(new_items)
        board.push_commit(commit, f"KiSpark: add {len(new_items)} via(s)")
        return {"ok": True, "vias_added": len(new_items)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def delete_pcb_tracks_and_vias(
    net_names: list[str] | None = None,
    layer: str = "",
    delete_all: bool = False,
) -> dict[str, Any]:
    """Delete tracks and/or vias by net name or layer live in KiCad PCB RAM (Ctrl+Z undoable)."""
    try:
        _, board = _connect_board()
        want_nets = set(net_names or [])
        if not delete_all and not want_nets and not layer:
            return {"ok": False, "error": "Specify net_names, layer, or delete_all=True."}

        target_layer = board.get_layer_by_name(layer) if layer else None
        to_remove = []
        for t in board.get_tracks():
            if delete_all:
                to_remove.append(t)
                continue
            net_ok = (not want_nets) or (getattr(t, "net", None) and t.net.name in want_nets)
            lay_ok = (target_layer is None) or (t.layer == target_layer)
            if net_ok and lay_ok:
                to_remove.append(t)
        if not layer:
            for v in board.get_vias():
                if delete_all or (want_nets and getattr(v, "net", None) and v.net.name in want_nets):
                    to_remove.append(v)

        if not to_remove:
            return {"ok": True, "removed": 0}

        commit = board.begin_commit()
        board.remove_items(to_remove)
        board.push_commit(commit, f"KiSpark: delete {len(to_remove)} track/via item(s)")
        return {"ok": True, "removed": len(to_remove)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def get_pcb_tracks_and_vias(net_name: str = "", layer: str = "", limit: int = 300) -> dict[str, Any]:
    """Read existing PCB tracks (with width_mm, layer, net, start/end) and vias (with diameter/drill)."""
    try:
        _, board = _connect_board()
        target_layer = board.get_layer_by_name(layer) if layer else None
        tracks_out = []
        width_by_net: dict[str, set[float]] = {}
        for t in board.get_tracks():
            nname = t.net.name if getattr(t, "net", None) else ""
            if net_name and nname != net_name:
                continue
            if target_layer is not None and t.layer != target_layer:
                continue
            w_mm = round(t.width / 1e6, 4)
            width_by_net.setdefault(nname, set()).add(w_mm)
            if len(tracks_out) < limit:
                tracks_out.append({
                    "net": nname,
                    "layer": board.get_layer_name(t.layer),
                    "width_mm": w_mm,
                    "start_mm": [round(t.start.x / 1e6, 3), round(t.start.y / 1e6, 3)],
                    "end_mm": [round(t.end.x / 1e6, 3), round(t.end.y / 1e6, 3)],
                })

        vias_out = []
        for v in board.get_vias():
            nname = v.net.name if getattr(v, "net", None) else ""
            if net_name and nname != net_name:
                continue
            if len(vias_out) < limit:
                vias_out.append({
                    "net": nname,
                    "x_mm": round(v.position.x / 1e6, 3),
                    "y_mm": round(v.position.y / 1e6, 3),
                    "diameter_mm": round(v.diameter / 1e6, 4),
                    "drill_mm": round(v.drill_diameter / 1e6, 4),
                })

        widths_summary = {k: sorted(vals) for k, vals in sorted(width_by_net.items())}
        return {
            "ok": True,
            "track_count": len(tracks_out),
            "via_count": len(vias_out),
            "widths_by_net_mm": widths_summary,
            "tracks": tracks_out,
            "vias": vias_out,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def get_pcb_design_rules() -> dict[str, Any]:
    """Read copper layer count, stackup info, and netclass rules (clearance, track width, via size)."""
    try:
        _, board = _connect_board()
        nets = board.get_nets()
        nc_map = board.get_netclass_for_nets(nets) if nets else {}
        seen: dict[str, dict[str, Any]] = {}
        for net_obj in nets:
            nc = nc_map.get(net_obj.name)
            if not nc:
                continue
            if nc.name not in seen:
                seen[nc.name] = {
                    "name": nc.name,
                    "clearance_mm": round(nc.clearance / 1e6, 4) if nc.clearance is not None else None,
                    "track_width_mm": round(nc.track_width / 1e6, 4) if nc.track_width is not None else None,
                    "via_diameter_mm": round(nc.via_diameter / 1e6, 4) if nc.via_diameter is not None else None,
                    "via_drill_mm": round(nc.via_drill / 1e6, 4) if nc.via_drill is not None else None,
                    "nets": [],
                }
            seen[nc.name]["nets"].append(net_obj.name)
        return {
            "ok": True,
            "copper_layers": board.get_copper_layer_count(),
            "netclasses": list(seen.values()),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def get_board_outline() -> dict[str, Any]:
    """Read current Edge.Cuts outline shapes and bounding box from live KiCad PCB."""
    try:
        _, board = _connect_board()
        edge_layer = board.get_layer_by_name("Edge.Cuts")
        shapes = [s for s in board.get_shapes() if s.layer == edge_layer]
        xs: list[float] = []
        ys: list[float] = []
        items_out = []
        for s in shapes:
            bb = board.get_item_bounding_box(s)
            if bb:
                xs.extend([bb.pos.x / 1e6, (bb.pos.x + bb.size.x) / 1e6])
                ys.extend([bb.pos.y / 1e6, (bb.pos.y + bb.size.y) / 1e6])
            items_out.append(type(s).__name__)
        bbox = {
            "min_x_mm": round(min(xs), 3),
            "min_y_mm": round(min(ys), 3),
            "max_x_mm": round(max(xs), 3),
            "max_y_mm": round(max(ys), 3),
            "width_mm": round(max(xs) - min(xs), 3),
            "height_mm": round(max(ys) - min(ys), 3),
        } if xs and ys else None
        return {"ok": True, "shape_count": len(shapes), "types": items_out, "bbox": bbox}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def set_board_outline(
    min_x_mm: float,
    min_y_mm: float,
    max_x_mm: float,
    max_y_mm: float,
    line_width_mm: float = 0.1,
) -> dict[str, Any]:
    """Replace Edge.Cuts with a rectangular board outline live in KiCad PCB RAM (Ctrl+Z undoable)."""
    try:
        from kipy.board_types import BoardSegment
        from kipy.geometry import Vector2

        if max_x_mm <= min_x_mm or max_y_mm <= min_y_mm:
            return {"ok": False, "error": "Invalid outline coordinates: max must be > min."}

        _, board = _connect_board()
        edge_layer = board.get_layer_by_name("Edge.Cuts")
        old_edges = [s for s in board.get_shapes() if s.layer == edge_layer]

        corners = [
            (min_x_mm, min_y_mm),
            (max_x_mm, min_y_mm),
            (max_x_mm, max_y_mm),
            (min_x_mm, max_y_mm),
        ]
        new_segs = []
        w_nm = int(round(line_width_mm * 1e6))
        for i in range(4):
            x1, y1 = corners[i]
            x2, y2 = corners[(i + 1) % 4]
            seg = BoardSegment()
            seg.layer = edge_layer
            seg.attributes.stroke.width = w_nm
            seg.start = Vector2.from_xy(int(round(x1 * 1e6)), int(round(y1 * 1e6)))
            seg.end = Vector2.from_xy(int(round(x2 * 1e6)), int(round(y2 * 1e6)))
            new_segs.append(seg)

        commit = board.begin_commit()
        if old_edges:
            board.remove_items(old_edges)
        board.create_items(new_segs)
        board.push_commit(
            commit,
            f"KiSpark: set board outline {max_x_mm - min_x_mm:.2f}x{max_y_mm - min_y_mm:.2f} mm",
        )
        return {
            "ok": True,
            "removed_edges": len(old_edges),
            "width_mm": round(max_x_mm - min_x_mm, 3),
            "height_mm": round(max_y_mm - min_y_mm, 3),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def flip_footprints(refs: list[str]) -> dict[str, Any]:
    """Flip footprints between F.Cu and B.Cu live in KiCad PCB RAM (Ctrl+Z undoable)."""
    try:
        _, board = _connect_board()
        want = set(refs)
        targets = [fp for fp in board.get_footprints() if fp.reference_field.text.value in want]
        if not targets:
            return {"ok": False, "error": f"No matching footprints found for {refs}"}
        commit = board.begin_commit()
        flipped = board.flip_items(targets)
        board.push_commit(commit, f"KiSpark: flip {len(flipped)} footprint(s)")
        return {"ok": True, "flipped_count": len(flipped)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def manage_pcb_zones(
    action: str = "list",
    net_name: str = "GND",
    layer: str = "B.Cu",
    points: list[list[float]] | None = None,
    clearance_mm: float = 0.2,
    min_thickness_mm: float = 0.2,
) -> dict[str, Any]:
    """Manage copper pour zones live in KiCad PCB RAM: action='list'|'add'|'delete'|'refill'."""
    try:
        _, board = _connect_board()
        if action == "list":
            zones_out = []
            for z in board.get_zones():
                zones_out.append({
                    "name": z.name,
                    "net": z.net.name if getattr(z, "net", None) else "",
                    "layers": [board.get_layer_name(l) for l in z.layers],
                    "filled": bool(z.filled),
                    "clearance_mm": round(z.clearance / 1e6, 4),
                })
            return {"ok": True, "count": len(zones_out), "zones": zones_out}

        if action == "refill":
            board.refill_zones()
            return {"ok": True, "action": "refill"}

        if action == "delete":
            to_del = [z for z in board.get_zones() if not net_name or (getattr(z, "net", None) and z.net.name == net_name)]
            if not to_del:
                return {"ok": True, "removed": 0}
            commit = board.begin_commit()
            board.remove_items(to_del)
            board.push_commit(commit, f"KiSpark: delete {len(to_del)} zone(s)")
            return {"ok": True, "removed": len(to_del)}

        if action == "add":
            from kipy.board_types import Zone, PolygonWithHoles, PolyLineNode
            if not points or len(points) < 3:
                return {"ok": False, "error": "Provide points=[[x1,y1],[x2,y2],...] (>=3 points) to add a zone."}
            nets_by_name = {n.name: n for n in board.get_nets()}
            net_obj = nets_by_name.get(net_name)
            if not net_obj:
                return {"ok": False, "error": f"Net '{net_name}' not found on board."}
            z = Zone()
            z.net = net_obj
            z.layers = [board.get_layer_by_name(layer)]
            z.clearance = int(round(clearance_mm * 1e6))
            z.min_thickness = int(round(min_thickness_mm * 1e6))
            poly = PolygonWithHoles()
            for pt in points:
                poly.outline.append(PolyLineNode.from_xy(int(round(float(pt[0]) * 1e6)), int(round(float(pt[1]) * 1e6))))
            poly.outline.closed = True
            z.outline = poly
            commit = board.begin_commit()
            board.create_items([z])
            board.push_commit(commit, f"KiSpark: add {net_name} zone on {layer}")
            board.refill_zones()
            return {"ok": True, "added_net": net_name, "layer": layer}

        return {"ok": False, "error": f"Unknown zone action: {action}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def add_pcb_text(
    text: str,
    x_mm: float,
    y_mm: float,
    layer: str = "F.Silkscreen",
    size_mm: float = 1.0,
    angle_deg: float = 0.0,
) -> dict[str, Any]:
    """Add silkscreen or copper text live in KiCad PCB RAM (Ctrl+Z undoable)."""
    try:
        from kipy.board_types import BoardText
        from kipy.geometry import Vector2, Angle

        _, board = _connect_board()
        bt_item = BoardText()
        bt_item.value = text
        bt_item.layer = board.get_layer_by_name(layer)
        bt_item.position = Vector2.from_xy(int(round(x_mm * 1e6)), int(round(y_mm * 1e6)))
        bt_item.attributes.size = Vector2.from_xy(int(round(size_mm * 1e6)), int(round(size_mm * 1e6)))
        bt_item.attributes.angle = Angle.from_degrees(angle_deg)
        commit = board.begin_commit()
        board.create_items([bt_item])
        board.push_commit(commit, f"KiSpark: add text '{text[:20]}'")
        return {"ok": True, "text": text, "layer": layer, "at": [x_mm, y_mm]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def run_drc(pcb_path: str) -> dict[str, Any]:
    """Run kicad-cli PCB DRC and return structured violations."""
    cli = find_kicad_cli()
    if not cli:
        return {"ok": False, "error": "kicad-cli not found."}
    p = Path(pcb_path)
    if not p.is_file():
        return {"ok": False, "error": f"PCB not found: {pcb_path}"}

    out_json = _forge_dir(str(p.parent)) / "last_drc.json"
    proc = subprocess.run(
        [cli, "pcb", "drc", "--format", "json", "--output", str(out_json), str(p)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if not out_json.is_file():
        return {"ok": False, "error": proc.stderr or proc.stdout or f"DRC exit {proc.returncode}"}

    report = json.loads(out_json.read_text(encoding="utf-8", errors="replace"))
    violations = [
        {
            "severity": v.get("severity"),
            "type": v.get("type"),
            "description": v.get("description"),
        }
        for v in report.get("violations", [])
    ]
    unconnected = [
        {"description": u.get("description")}
        for u in report.get("unconnected_items", [])
    ]
    errors = sum(1 for v in violations if v.get("severity") == "error")
    warnings = sum(1 for v in violations if v.get("severity") == "warning")
    return {
        "ok": True,
        "errors": errors,
        "warnings": warnings,
        "unconnected_count": len(unconnected),
        "violations": violations[:60],
        "unconnected": unconnected[:40],
    }


def audit_against_datasheets(project_dir: str, sch_path: str = "") -> dict[str, Any]:
    """Cross-check saved datasheet specs against the project's schematic symbols."""
    specs_res = get_datasheet_specs(project_dir)
    if not specs_res.get("ok"):
        return specs_res
    specs = specs_res.get("specs", {})
    if not specs:
        return {"ok": True, "status": "no_specs", "message": "No datasheet specs saved yet."}

    if not sch_path:
        sch_files = list(Path(project_dir).glob("*.kicad_sch"))
        sch_path = str(sch_files[0]) if sch_files else ""

    sch_summary = get_schematic_summary(sch_path) if sch_path else {"symbols": []}
    sym_values = " ".join(
        f"{s.get('ref','')} {s.get('value','')} {s.get('lib_id','')}"
        for s in sch_summary.get("symbols", [])
    ).lower()

    findings = []
    for name, spec in specs.items():
        findings.append({
            "part_name": name,
            "approved": bool(spec.get("approved")),
            "present_in_schematic": name.lower() in sym_values,
            "required_caps": spec.get("decoupling_caps", []),
            "voltage_rails": spec.get("voltage_rails", []),
            "notes": spec.get("notes", ""),
        })
    return {"ok": True, "checked_parts": len(findings), "findings": findings}


# ---------------------------------------------------------------------------
# Datasheet Auto-Download, Schematic <-> PCB Sync, Vision Render & Autorouter
# ---------------------------------------------------------------------------

def fetch_datasheet_url(project_dir: str, url: str, filename: str = "") -> dict[str, Any]:
    """Download a PDF datasheet from URL into <project>/datasheets/ (max 25MB) and cache text."""
    import requests
    if not url.lower().startswith(("http://", "https://")):
        return {"ok": False, "error": "URL must start with http:// or https://"}
    pdir = Path(project_dir)
    if not pdir.is_dir():
        return {"ok": False, "error": f"Project directory not found: {project_dir}"}

    ds_dir = pdir / "datasheets"
    ds_dir.mkdir(parents=True, exist_ok=True)
    if not filename:
        tail = url.split("?")[0].rstrip("/").split("/")[-1]
        filename = tail if tail.lower().endswith(".pdf") else "datasheet.pdf"
    safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", Path(filename).name)
    if not safe_name.lower().endswith(".pdf"):
        safe_name += ".pdf"

    try:
        resp = requests.get(url, timeout=30, stream=True, headers={"User-Agent": "KiSpark/1.0"})
        if resp.status_code >= 400:
            return {"ok": False, "error": f"HTTP {resp.status_code} downloading datasheet."}
        chunks = []
        total = 0
        for ch in resp.iter_content(65536):
            total += len(ch)
            if total > 25 * 1024 * 1024:
                return {"ok": False, "error": "Datasheet exceeds 25 MB safety cap."}
            chunks.append(ch)
        raw = b"".join(chunks)
        if not raw.startswith(b"%PDF"):
            return {"ok": False, "error": "Downloaded file is not a valid PDF (missing %PDF header)."}
        dest = ds_dir / safe_name
        dest.write_bytes(raw)
        ext = extract_datasheet(str(dest), "", 3000)
        return {
            "ok": True,
            "path": str(dest),
            "filename": safe_name,
            "size_kb": round(len(raw) / 1024, 1),
            "pages": ext.get("pages", 0),
            "excerpt": ext.get("excerpt", "")[:1500],
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def find_schematic_pcb_mismatches(sch_path: str) -> dict[str, Any]:
    """Compare schematic symbols against live KiCad PCB footprints (missing, extra, value/footprint drift)."""
    sch = get_schematic_summary(sch_path)
    if not sch.get("ok"):
        return sch
    pcb = get_board_summary()
    if not pcb.get("ok"):
        return pcb

    sch_map = {s["ref"]: s for s in sch.get("symbols", [])}
    pcb_map = {f["ref"]: f for f in pcb.get("footprints", [])}

    missing_on_pcb = [
        {"ref": r, "value": sch_map[r]["value"], "footprint": sch_map[r]["footprint"]}
        for r in sorted(set(sch_map) - set(pcb_map))
    ]
    extra_on_pcb = [
        {"ref": r, "value": pcb_map[r]["value"]}
        for r in sorted(set(pcb_map) - set(sch_map))
    ]
    value_mismatches = []
    for r in sorted(set(sch_map) & set(pcb_map)):
        sv = (sch_map[r].get("value") or "").strip()
        pv = (pcb_map[r].get("value") or "").strip()
        if sv and pv and sv != pv:
            value_mismatches.append({"ref": r, "schematic_value": sv, "pcb_value": pv})

    in_sync = not (missing_on_pcb or extra_on_pcb or value_mismatches)
    return {
        "ok": True,
        "in_sync": in_sync,
        "schematic_count": len(sch_map),
        "pcb_count": len(pcb_map),
        "missing_on_pcb": missing_on_pcb,
        "extra_on_pcb": extra_on_pcb,
        "value_mismatches": value_mismatches,
        "action_hint": (
            "Schematic and PCB are in sync."
            if in_sync
            else "If missing_on_pcb is non-empty, press F8 (Update PCB from Schematic) in KiCad PCB Editor after saving schematic."
        ),
    }


def render_board(pcb_path: str, side: str = "top", width: int = 1200, height: int = 800) -> dict[str, Any]:
    """Render PCB to a PNG image via kicad-cli pcb render for visual inspection."""
    cli = find_kicad_cli()
    if not cli:
        return {"ok": False, "error": "kicad-cli not found."}
    p = Path(pcb_path)
    if not p.is_file():
        return {"ok": False, "error": f"PCB not found: {pcb_path}"}
    if side not in ("top", "bottom", "left", "right", "front", "back"):
        side = "top"

    rdir = _forge_dir(str(p.parent)) / "renders"
    rdir.mkdir(parents=True, exist_ok=True)
    fname = f"pcb_{side}_{int(time.time())}.png"
    out_png = rdir / fname
    proc = subprocess.run(
        [
            cli, "pcb", "render",
            "--side", side,
            "--width", str(max(320, min(int(width), 2400))),
            "--height", str(max(240, min(int(height), 1800))),
            "--background", "opaque",
            "--quality", "basic",
            "--output", str(out_png),
            str(p),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if not out_png.is_file():
        return {"ok": False, "error": proc.stderr or proc.stdout or f"pcb render exited {proc.returncode}"}
    return {
        "ok": True,
        "side": side,
        "file": str(out_png),
        "image_name": fname,
        "size_kb": round(out_png.stat().st_size / 1024, 1),
    }


def render_schematic(sch_path: str) -> dict[str, Any]:
    """Export schematic to SVG via kicad-cli sch export svg for visual inspection."""
    cli = find_kicad_cli()
    if not cli:
        return {"ok": False, "error": "kicad-cli not found."}
    p = Path(sch_path)
    if not p.is_file():
        return {"ok": False, "error": f"Schematic not found: {sch_path}"}

    rdir = _forge_dir(str(p.parent)) / "renders"
    rdir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [cli, "sch", "export", "svg", "--output", str(rdir), str(p)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    svgs = sorted(rdir.glob("*.svg"), key=lambda x: x.stat().st_mtime, reverse=True)
    if not svgs:
        return {"ok": False, "error": proc.stderr or proc.stdout or f"sch export svg exited {proc.returncode}"}
    out_svg = svgs[0]
    return {
        "ok": True,
        "file": str(out_svg),
        "image_name": out_svg.name,
        "size_kb": round(out_svg.stat().st_size / 1024, 1),
    }


def _find_freerouting_jar() -> str | None:
    docs = Path.home() / "Documents" / "KiCad"
    for ver in ("10.0", "9.0"):
        jdir = docs / ver / "3rdparty" / "plugins" / "app_freerouting_kicad-plugin" / "jar"
        if jdir.is_dir():
            jars = sorted(jdir.glob("freerouting*.jar"), reverse=True)
            if jars:
                return str(jars[0])
    return None


def autoroute_nets(
    net_names: list[str],
    width_mm: float = 0.25,
    clearance_mm: float = 0.2,
    grid_mm: float = 0.25,
    via_diameter_mm: float = 0.6,
    via_drill_mm: float = 0.3,
    allow_bcu: bool = True,
) -> dict[str, Any]:
    """Obstacle-aware 2-layer A* grid autorouter live over KiCad 10 IPC (Ctrl+Z undoable).

    Avoids other-net pads, tracks, and vias; routes on F.Cu (and B.Cu with auto-vias if allow_bcu=True).
    """
    try:
        from kipy.board_types import Track, Via
        from kipy.geometry import Vector2

        if not net_names:
            return {"ok": False, "error": "Provide at least one net name in net_names."}

        _, board = _connect_board()
        fcu = board.get_layer_by_name("F.Cu")
        bcu = board.get_layer_by_name("B.Cu")
        nets_by_name = {n.name: n for n in board.get_nets()}

        # Collect all pads grouped by net
        pads_by_net: dict[str, list[tuple[float, float]]] = {}
        all_pads: list[tuple[str, float, float]] = []
        for fp in board.get_footprints():
            for pad in fp.definition.pads:
                nname = pad.net.name if getattr(pad, "net", None) else ""
                x, y = pad.position.x / 1e6, pad.position.y / 1e6
                all_pads.append((nname, x, y))
                if nname:
                    pads_by_net.setdefault(nname, []).append((x, y))

        if not all_pads:
            return {"ok": False, "error": "No pads found on board."}

        # Bounding box with 3mm margin
        xs = [p[1] for p in all_pads]
        ys = [p[2] for p in all_pads]
        min_x, max_x = min(xs) - 3.0, max(xs) + 3.0
        min_y, max_y = min(ys) - 3.0, max(ys) + 3.0
        grid = max(0.1, min(float(grid_mm), 1.0))
        gx_max = int(math.ceil((max_x - min_x) / grid)) + 1
        gy_max = int(math.ceil((max_y - min_y) / grid)) + 1
        if gx_max * gy_max > 250000:
            grid = max(grid, math.sqrt((max_x - min_x) * (max_y - min_y) / 180000))
            gx_max = int(math.ceil((max_x - min_x) / grid)) + 1
            gy_max = int(math.ceil((max_y - min_y) / grid)) + 1

        def to_g(x: float, y: float) -> tuple[int, int]:
            return (int(round((x - min_x) / grid)), int(round((y - min_y) / grid)))

        def to_mm(ix: int, iy: int) -> tuple[float, float]:
            return (round(min_x + ix * grid, 3), round(min_y + iy * grid, 3))

        existing_tracks = [
            (
                t.net.name if getattr(t, "net", None) else "",
                0 if t.layer == fcu else (1 if t.layer == bcu else -1),
                t.start.x / 1e6, t.start.y / 1e6, t.end.x / 1e6, t.end.y / 1e6, t.width / 1e6,
            )
            for t in board.get_tracks()
        ]
        existing_vias = [
            (v.net.name if getattr(v, "net", None) else "", v.position.x / 1e6, v.position.y / 1e6, v.diameter / 1e6)
            for v in board.get_vias()
        ]

        keepout_r = max(1, int(math.ceil((clearance_mm + width_mm * 0.5 + 0.35) / grid)))

        def mark_disk(blocked: set[tuple[int, int, int]], cx: int, cy: int, rad: int, layer_idx: int) -> None:
            r2 = rad * rad
            for dx in range(-rad, rad + 1):
                for dy in range(-rad, rad + 1):
                    if dx * dx + dy * dy <= r2:
                        blocked.add((cx + dx, cy + dy, layer_idx))

        def mark_seg(blocked: set[tuple[int, int, int]], x1: float, y1: float, x2: float, y2: float, rad: int, lidx: int) -> None:
            dist = math.hypot(x2 - x1, y2 - y1)
            steps = max(1, int(math.ceil(dist / (grid * 0.7))))
            for s in range(steps + 1):
                t = s / steps
                ix, iy = to_g(x1 + (x2 - x1) * t, y1 + (y2 - y1) * t)
                mark_disk(blocked, ix, iy, rad, lidx)

        created_tracks: list[Any] = []
        created_vias: list[Any] = []
        routed_nets: list[str] = []
        failed_nets: list[str] = []
        newly_added_segs: list[tuple[str, int, float, float, float, float, float]] = []

        dirs = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0), (1, 1, 1.414), (1, -1, 1.414), (-1, 1, 1.414), (-1, -1, 1.414)]
        layers_allowed = [0, 1] if allow_bcu else [0]

        for nname in net_names:
            pts = pads_by_net.get(nname) or []
            net_obj = nets_by_name.get(nname)
            if len(pts) < 2 or not net_obj:
                failed_nets.append(f"{nname} (<2 pads or unknown net)")
                continue

            # Build obstacle map for all OTHER nets
            blocked: set[tuple[int, int, int]] = set()
            for pn, px, py in all_pads:
                if pn == nname:
                    continue
                gx, gy = to_g(px, py)
                for lidx in layers_allowed:
                    mark_disk(blocked, gx, gy, keepout_r, lidx)
            for tn, tl, x1, y1, x2, y2, tw in existing_tracks + newly_added_segs:
                if tn == nname or tl not in layers_allowed:
                    continue
                rad = max(1, int(math.ceil((clearance_mm + (width_mm + tw) * 0.5) / grid)))
                mark_seg(blocked, x1, y1, x2, y2, rad, tl)
            for vn, vx, vy, vd in existing_vias:
                if vn == nname:
                    continue
                gx, gy = to_g(vx, vy)
                rad = max(1, int(math.ceil((clearance_mm + (width_mm + vd) * 0.5) / grid)))
                for lidx in layers_allowed:
                    mark_disk(blocked, gx, gy, rad, lidx)

            # Minimum Spanning Tree (Prim) over net pads
            remaining = list(range(1, len(pts)))
            connected = [0]
            pairs: list[tuple[tuple[float, float], tuple[float, float]]] = []
            while remaining:
                best = None
                for ci in connected:
                    for ri in remaining:
                        d = math.hypot(pts[ci][0] - pts[ri][0], pts[ci][1] - pts[ri][1])
                        if best is None or d < best[0]:
                            best = (d, ci, ri)
                assert best is not None
                pairs.append((pts[best[1]], pts[best[2]]))
                connected.append(best[2])
                remaining.remove(best[2])

            net_ok = True
            for p_start, p_end in pairs:
                sg = to_g(*p_start)
                eg = to_g(*p_end)
                # Ensure start/end cells are traversable
                for lidx in layers_allowed:
                    blocked.discard((sg[0], sg[1], lidx))
                    blocked.discard((eg[0], eg[1], lidx))

                start_state = (sg[0], sg[1], 0)
                pq: list[tuple[float, float, int, int, int]] = [(0.0, 0.0, sg[0], sg[1], 0)]
                g_cost: dict[tuple[int, int, int], float] = {start_state: 0.0}
                parent: dict[tuple[int, int, int], tuple[int, int, int]] = {}
                found_end = None
                expansions = 0

                while pq and expansions < 45000:
                    _, cur_g, cx, cy, cl = heapq.heappop(pq)
                    if (cx, cy) == eg:
                        found_end = (cx, cy, cl)
                        break
                    if cur_g > g_cost.get((cx, cy, cl), 1e18):
                        continue
                    expansions += 1

                    for dx, dy, step_c in dirs:
                        nx, ny = cx + dx, cy + dy
                        if nx < 0 or ny < 0 or nx > gx_max or ny > gy_max:
                            continue
                        ns = (nx, ny, cl)
                        if ns in blocked and (nx, ny) != eg:
                            continue
                        ng = cur_g + step_c + (0.15 if cl == 1 else 0.0)
                        if ng < g_cost.get(ns, 1e18):
                            g_cost[ns] = ng
                            parent[ns] = (cx, cy, cl)
                            h = math.hypot(eg[0] - nx, eg[1] - ny)
                            heapq.heappush(pq, (ng + h * 1.15, ng, nx, ny, cl))

                    if allow_bcu:
                        nl = 1 - cl
                        ns = (cx, cy, nl)
                        if ns not in blocked:
                            ng = cur_g + 6.0  # via penalty
                            if ng < g_cost.get(ns, 1e18):
                                g_cost[ns] = ng
                                parent[ns] = (cx, cy, cl)
                                h = math.hypot(eg[0] - cx, eg[1] - cy)
                                heapq.heappush(pq, (ng + h * 1.15, ng, cx, cy, nl))

                if not found_end:
                    net_ok = False
                    continue

                # Reconstruct & simplify collinear segments
                raw_path = []
                cur = found_end
                while cur in parent:
                    raw_path.append(cur)
                    cur = parent[cur]
                raw_path.append(start_state)
                raw_path.reverse()

                simplified = [raw_path[0]]
                for k in range(1, len(raw_path) - 1):
                    px0, py0, pl0 = simplified[-1]
                    px1, py1, pl1 = raw_path[k]
                    px2, py2, pl2 = raw_path[k + 1]
                    if pl0 == pl1 == pl2 and (px1 - px0) * (py2 - py1) == (py1 - py0) * (px2 - px1):
                        continue
                    simplified.append(raw_path[k])
                simplified.append(raw_path[-1])

                w_nm = int(round(width_mm * 1e6))
                for k in range(len(simplified) - 1):
                    x1, y1, l1 = simplified[k]
                    x2, y2, l2 = simplified[k + 1]
                    mx1, my1 = p_start if k == 0 else to_mm(x1, y1)
                    mx2, my2 = p_end if (k + 1) == len(simplified) - 1 else to_mm(x2, y2)
                    if l1 != l2:
                        v = Via()
                        v.position = Vector2.from_xy(int(round(mx1 * 1e6)), int(round(my1 * 1e6)))
                        v.diameter = int(round(via_diameter_mm * 1e6))
                        v.drill_diameter = int(round(via_drill_mm * 1e6))
                        v.net = net_obj
                        created_vias.append(v)
                    else:
                        if abs(mx1 - mx2) < 1e-4 and abs(my1 - my2) < 1e-4:
                            continue
                        t = Track()
                        t.start = Vector2.from_xy(int(round(mx1 * 1e6)), int(round(my1 * 1e6)))
                        t.end = Vector2.from_xy(int(round(mx2 * 1e6)), int(round(my2 * 1e6)))
                        t.width = w_nm
                        t.layer = fcu if l1 == 0 else bcu
                        t.net = net_obj
                        created_tracks.append(t)
                        newly_added_segs.append((nname, l1, mx1, my1, mx2, my2, width_mm))

            if net_ok:
                routed_nets.append(nname)
            else:
                failed_nets.append(nname)

        if created_tracks or created_vias:
            commit = board.begin_commit()
            board.create_items(created_tracks + created_vias)
            board.push_commit(commit, f"KiSpark: A* autoroute {len(routed_nets)} net(s)")

        return {
            "ok": True,
            "routed_nets": routed_nets,
            "failed_nets": failed_nets,
            "segments_added": len(created_tracks),
            "vias_added": len(created_vias),
            "grid_mm": round(grid, 3),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def run_freerouting(dsn_path: str, max_passes: int = 10) -> dict[str, Any]:
    """Run installed FreeRouting JAR headlessly on a Spectra .dsn file to produce a .ses routed session."""
    jar = _find_freerouting_jar()
    java = shutil.which("java")
    if not jar:
        return {"ok": False, "error": "FreeRouting JAR not found in KiCad 3rdparty plugins."}
    if not java:
        return {"ok": False, "error": "Java runtime not found in PATH."}
    p = Path(dsn_path)
    if not p.is_file():
        return {"ok": False, "error": f"DSN file not found: {dsn_path}. Export via File -> Export -> Specctra DSN in KiCad."}

    ses_path = p.with_suffix(".ses")
    proc = subprocess.run(
        [java, "-jar", jar, "-de", str(p), "-do", str(ses_path), "-mp", str(max(1, min(int(max_passes), 50)))],
        capture_output=True,
        text=True,
        timeout=180,
    )
    if not ses_path.is_file():
        return {"ok": False, "error": (proc.stderr or proc.stdout or f"FreeRouting exited {proc.returncode}")[-800:]}
    return {
        "ok": True,
        "ses_path": str(ses_path),
        "note": "Import routed session in KiCad PCB Editor via File -> Import -> Specctra Session (.ses).",
    }
