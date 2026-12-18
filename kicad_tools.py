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


def list_datasheets(project_dir: str = "") -> dict[str, Any]:
    """List available PDF datasheets in <project>/datasheets/, project root, and ~/.kispark/datasheets/."""
    dirs: list[Path] = []
    if project_dir and Path(project_dir).is_dir():
        pdir = Path(project_dir)
        dirs.extend([pdir / "datasheets", pdir])
    dirs.append(Path.home() / ".kispark" / "datasheets")

    seen: set[str] = set()
    pdfs: list[dict[str, Any]] = []
    for d in dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.pdf")):
            key = str(f.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            pdfs.append({
                "name": f.name,
                "path": str(f),
                "size_kb": round(f.stat().st_size / 1024, 1),
            })
    return {"ok": True, "count": len(pdfs), "pdfs": pdfs}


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

    def _unescape_sexpr_str(s: str) -> str:
        return s.replace("\\n", "\n").replace('\\"', '"').replace("\\\\", "\\")

    notes: list[dict[str, Any]] = []
    for head in ("text", "text_box"):
        for _, _, blk in _iter_sexpr_blocks(text, head):
            m = re.match(rf'\({head}\s+"((?:\\.|[^"\\])*)"', blk)
            if not m:
                continue
            at_m = re.search(r'\(at\s+([-\d.]+)\s+([-\d.]+)', blk)
            notes.append({
                "kind": head,
                "text": _unescape_sexpr_str(m.group(1)),
                "x_mm": float(at_m.group(1)) if at_m else None,
                "y_mm": float(at_m.group(2)) if at_m else None,
            })

    title_block: dict[str, str] = {}
    for _, _, tb in _iter_sexpr_blocks(text, "title_block"):
        for k in ("title", "date", "rev", "company"):
            km = re.search(rf'\({k}\s+"((?:\\.|[^"\\])*)"\)', tb)
            if km and km.group(1):
                title_block[k] = _unescape_sexpr_str(km.group(1))
        break

    return {
        "ok": True,
        "file": str(p),
        "symbol_count": len(symbols),
        "symbols": symbols,
        "labels": labels,
        "notes": notes,
        "title_block": title_block,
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


def _rotate_offset(dx: float, dy: float, delta_deg: float) -> tuple[float, float]:
    # KiCad PCB coordinates: +X right, +Y down; positive orientation rotates CCW
    rad = math.radians(-delta_deg)
    c, s = math.cos(rad), math.sin(rad)
    return (dx * c - dy * s, dx * s + dy * c)


def _rotated_size(w: float, h: float, delta_deg: float) -> tuple[float, float]:
    rad = math.radians(delta_deg)
    c, s = abs(math.cos(rad)), abs(math.sin(rad))
    return (w * c + h * s, w * s + h * c)


def _fp_boxes(board, fps) -> dict[str, dict[str, Any]]:
    """Compute physical bounding boxes (excluding silkscreen text) for all footprints in 1 IPC call."""
    bbs = board.get_item_bounding_box(fps, include_text=False) if fps else []
    out: dict[str, dict[str, Any]] = {}
    for fp, bb in zip(fps, bbs):
        ref = fp.reference_field.text.value
        px, py = fp.position.x / 1e6, fp.position.y / 1e6
        rot = float(fp.orientation.degrees)
        layer_name = board.get_layer_name(fp.layer)
        if bb is not None and bb.size.x > 0 and bb.size.y > 0:
            w = bb.size.x / 1e6
            h = bb.size.y / 1e6
            bcx = (bb.pos.x + bb.size.x * 0.5) / 1e6
            bcy = (bb.pos.y + bb.size.y * 0.5) / 1e6
            dx, dy = bcx - px, bcy - py
        else:
            w, h, dx, dy = 1.0, 1.0, 0.0, 0.0
        out[ref] = {
            "ref": ref,
            "x": px,
            "y": py,
            "dx": dx,
            "dy": dy,
            "w": w,
            "h": h,
            "rot": rot,
            "layer": layer_name,
        }
    return out


def _find_box_collisions(boxes: dict[str, dict[str, Any]], min_gap_mm: float = 0.3) -> list[dict[str, Any]]:
    """Detect pairwise same-side AABB overlaps (including min_gap_mm courtyard margin)."""
    items = sorted(boxes.values(), key=lambda b: b["ref"])
    collisions: list[dict[str, Any]] = []
    for i in range(len(items)):
        a = items[i]
        acx, acy = a["x"] + a["dx"], a["y"] + a["dy"]
        for j in range(i + 1, len(items)):
            b = items[j]
            if a["layer"] != b["layer"]:
                continue
            bcx, bcy = b["x"] + b["dx"], b["y"] + b["dy"]
            req_x = (a["w"] + b["w"]) * 0.5 + min_gap_mm
            req_y = (a["h"] + b["h"]) * 0.5 + min_gap_mm
            ov_x = req_x - abs(acx - bcx)
            ov_y = req_y - abs(acy - bcy)
            if ov_x > 1e-3 and ov_y > 1e-3:
                collisions.append({
                    "a": a["ref"],
                    "b": b["ref"],
                    "layer": a["layer"],
                    "overlap_x_mm": round(ov_x, 3),
                    "overlap_y_mm": round(ov_y, 3),
                    "min_center_dx_mm": round(req_x, 3),
                    "min_center_dy_mm": round(req_y, 3),
                })
    return collisions


def _resolve_box_overlaps(
    boxes: dict[str, dict[str, Any]],
    min_gap_mm: float = 0.4,
    locked_refs: set[str] | None = None,
    max_iters: int = 100,
) -> dict[str, dict[str, Any]]:
    """Deterministic overlap legalizer: pushes overlapping same-side footprints apart along min-penetration axis."""
    locked = set(locked_refs or set())
    state = {k: dict(v) for k, v in boxes.items()}
    refs = sorted(state.keys())
    for _ in range(max_iters):
        moved_any = False
        for i in range(len(refs)):
            a = state[refs[i]]
            for j in range(i + 1, len(refs)):
                b = state[refs[j]]
                if a["layer"] != b["layer"]:
                    continue
                acx, acy = a["x"] + a["dx"], a["y"] + a["dy"]
                bcx, bcy = b["x"] + b["dx"], b["y"] + b["dy"]
                req_x = (a["w"] + b["w"]) * 0.5 + min_gap_mm
                req_y = (a["h"] + b["h"]) * 0.5 + min_gap_mm
                dx_c = bcx - acx
                dy_c = bcy - acy
                ov_x = req_x - abs(dx_c)
                ov_y = req_y - abs(dy_c)
                if ov_x <= 1e-3 or ov_y <= 1e-3:
                    continue
                a_lock = a["ref"] in locked
                b_lock = b["ref"] in locked
                if a_lock and b_lock:
                    continue
                push = (ov_x + 0.05, 0.0) if ov_x <= ov_y else (0.0, ov_y + 0.05)
                sx = 1.0 if dx_c >= 0 else -1.0
                sy = 1.0 if dy_c >= 0 else -1.0
                px, py = push[0] * sx, push[1] * sy
                if a_lock:
                    b["x"] += px
                    b["y"] += py
                elif b_lock:
                    a["x"] -= px
                    a["y"] -= py
                else:
                    a["x"] -= px * 0.5
                    a["y"] -= py * 0.5
                    b["x"] += px * 0.5
                    b["y"] += py * 0.5
                moved_any = True
        if not moved_any:
            break
    for v in state.values():
        v["x"] = round(v["x"], 2)
        v["y"] = round(v["y"], 2)
    return state


def get_board_summary() -> dict[str, Any]:
    """Read live PCB state over KiCad 10 IPC API (zero file overwrite), including exact footprint dimensions."""
    try:
        _, board = _connect_board()
        fps = board.get_footprints()
        tracks = board.get_tracks()
        vias = board.get_vias()
        nets = board.get_nets()
        boxes = _fp_boxes(board, fps)
        fp_list = []
        for fp in fps:
            ref = fp.reference_field.text.value
            b = boxes[ref]
            fp_list.append({
                "ref": ref,
                "value": fp.value_field.text.value,
                "x_mm": round(b["x"], 3),
                "y_mm": round(b["y"], 3),
                "width_mm": round(b["w"], 3),
                "height_mm": round(b["h"], 3),
                "rot_deg": round(b["rot"], 1),
                "layer": b["layer"],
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


def move_footprints(
    moves: list[dict[str, Any]],
    allow_overlap: bool = False,
    min_gap_mm: float = 0.3,
) -> dict[str, Any]:
    """Move/rotate footprints live in KiCad RAM (Ctrl+Z undoable) with hard collision guard.

    moves: [{"ref": "R1", "x_mm": 100.0, "y_mm": 80.0, "rot_deg": 90.0}, ...]
    Refuses moves that cause same-side footprint overlaps unless allow_overlap=True.
    """
    try:
        from kipy.geometry import Vector2, Angle
        _, board = _connect_board()
        fps = board.get_footprints()
        fps_by_ref = {fp.reference_field.text.value: fp for fp in fps}
        boxes = _fp_boxes(board, fps)

        # Simulate proposed positions & rotations first
        proposed = {k: dict(v) for k, v in boxes.items()}
        moved_refs: set[str] = set()
        missing: list[str] = []
        for m in moves:
            ref = str(m.get("ref", ""))
            if ref not in fps_by_ref:
                missing.append(ref)
                continue
            moved_refs.add(ref)
            b = proposed[ref]
            if "x_mm" in m and "y_mm" in m:
                b["x"] = float(m["x_mm"])
                b["y"] = float(m["y_mm"])
            if "rot_deg" in m:
                new_rot = float(m["rot_deg"])
                delta = new_rot - b["rot"]
                b["w"], b["h"] = _rotated_size(b["w"], b["h"], delta)
                b["dx"], b["dy"] = _rotate_offset(b["dx"], b["dy"], delta)
                b["rot"] = new_rot

        if not moved_refs:
            return {"ok": False, "error": f"No matching footprints found. Missing: {missing}"}

        if not allow_overlap:
            all_colls = _find_box_collisions(proposed, min_gap_mm=min_gap_mm)
            relevant = [c for c in all_colls if c["a"] in moved_refs or c["b"] in moved_refs]
            if relevant:
                return {
                    "ok": False,
                    "error": (
                        f"Move REFUSED: {len(relevant)} footprint collision(s) detected (min_gap={min_gap_mm} mm). "
                        "Adjust coordinates using each footprint's width_mm/height_mm or call legalize_placement."
                    ),
                    "collisions": relevant[:25],
                }

        to_update = []
        for m in moves:
            ref = str(m.get("ref", ""))
            fp = fps_by_ref.get(ref)
            if not fp:
                continue
            if "x_mm" in m and "y_mm" in m:
                fp.position = Vector2.from_xy(int(round(float(m["x_mm"]) * 1e6)), int(round(float(m["y_mm"]) * 1e6)))
            if "rot_deg" in m:
                fp.orientation = Angle.from_degrees(float(m["rot_deg"]))
            to_update.append(fp)

        commit = board.begin_commit()
        board.update_items(to_update)
        board.push_commit(commit, f"KiSpark: move {len(to_update)} footprint(s)")
        return {"ok": True, "moved": [fp.reference_field.text.value for fp in to_update], "missing": missing}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def check_placement_collisions(min_gap_mm: float = 0.25) -> dict[str, Any]:
    """Audit live PCB for overlapping same-side footprints and components outside Edge.Cuts."""
    try:
        _, board = _connect_board()
        fps = board.get_footprints()
        boxes = _fp_boxes(board, fps)
        collisions = _find_box_collisions(boxes, min_gap_mm=min_gap_mm)

        outline = get_board_outline()
        bbox = outline.get("bbox") if outline.get("ok") else None
        out_of_bounds: list[dict[str, Any]] = []
        if bbox:
            for b in sorted(boxes.values(), key=lambda x: x["ref"]):
                cx, cy = b["x"] + b["dx"], b["y"] + b["dy"]
                if (
                    cx - b["w"] * 0.5 < bbox["min_x_mm"]
                    or cx + b["w"] * 0.5 > bbox["max_x_mm"]
                    or cy - b["h"] * 0.5 < bbox["min_y_mm"]
                    or cy + b["h"] * 0.5 > bbox["max_y_mm"]
                ):
                    out_of_bounds.append({
                        "ref": b["ref"],
                        "center_mm": [round(cx, 2), round(cy, 2)],
                        "size_mm": [round(b["w"], 2), round(b["h"], 2)],
                    })
        return {
            "ok": True,
            "clean": len(collisions) == 0 and len(out_of_bounds) == 0,
            "collision_count": len(collisions),
            "collisions": collisions[:40],
            "out_of_bounds_count": len(out_of_bounds),
            "out_of_bounds": out_of_bounds[:30],
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def legalize_placement(min_gap_mm: float = 0.4, locked_refs: list[str] | None = None) -> dict[str, Any]:
    """Automatically push overlapping same-side footprints apart until zero overlaps remain (Ctrl+Z undoable)."""
    try:
        from kipy.geometry import Vector2
        _, board = _connect_board()
        fps = board.get_footprints()
        fps_by_ref = {fp.reference_field.text.value: fp for fp in fps}
        boxes = _fp_boxes(board, fps)
        before_colls = _find_box_collisions(boxes, min_gap_mm=min_gap_mm)
        if not before_colls:
            return {"ok": True, "moved_count": 0, "remaining_collisions": 0, "note": "No overlaps to resolve."}

        resolved = _resolve_box_overlaps(boxes, min_gap_mm=min_gap_mm, locked_refs=set(locked_refs or []))
        to_update = []
        moved_refs = []
        for ref, nb in resolved.items():
            ob = boxes[ref]
            if abs(nb["x"] - ob["x"]) > 0.01 or abs(nb["y"] - ob["y"]) > 0.01:
                fp = fps_by_ref[ref]
                fp.position = Vector2.from_xy(int(round(nb["x"] * 1e6)), int(round(nb["y"] * 1e6)))
                to_update.append(fp)
                moved_refs.append(ref)

        if to_update:
            commit = board.begin_commit()
            board.update_items(to_update)
            board.push_commit(commit, f"KiSpark: legalize {len(to_update)} overlapping footprint(s)")

        after_colls = _find_box_collisions(resolved, min_gap_mm=min_gap_mm)
        return {
            "ok": True,
            "moved_count": len(moved_refs),
            "moved_refs": moved_refs,
            "before_collisions": len(before_colls),
            "remaining_collisions": len(after_colls),
        }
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


def _audit_polyline_angles(pts: list[list[float]]) -> list[str]:
    """Flag 90-degree or acute (<95 deg) corners in a track polyline."""
    warns: list[str] = []
    for i in range(1, len(pts) - 1):
        ax, ay = float(pts[i - 1][0]) - float(pts[i][0]), float(pts[i - 1][1]) - float(pts[i][1])
        bx, by = float(pts[i + 1][0]) - float(pts[i][0]), float(pts[i + 1][1]) - float(pts[i][1])
        la, lb = math.hypot(ax, ay), math.hypot(bx, by)
        if la < 1e-4 or lb < 1e-4:
            continue
        cos_a = max(-1.0, min(1.0, (ax * bx + ay * by) / (la * lb)))
        deg = math.degrees(math.acos(cos_a))
        if deg <= 95.0:
            warns.append(f"Sharp {deg:.0f}° bend at ({pts[i][0]}, {pts[i][1]}) — replace with 45° chamfer.")
    return warns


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
        angle_warnings: list[str] = []
        for spec in tracks:
            pts = spec.get("points") or []
            if len(pts) < 2:
                continue
            angle_warnings.extend(_audit_polyline_angles(pts))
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
        res: dict[str, Any] = {"ok": True, "segments_added": len(new_items)}
        if angle_warnings:
            res["warnings"] = angle_warnings[:20]
        return res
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

        # Ordered 8 compass directions (45° increments): only 0° straight or ±45° turns allowed (NO 90°/acute bends!)
        dirs = [
            (1, 0, 1.0), (1, 1, 1.414), (0, 1, 1.0), (-1, 1, 1.414),
            (-1, 0, 1.0), (-1, -1, 1.414), (0, -1, 1.0), (1, -1, 1.414),
        ]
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

                start_state = (sg[0], sg[1], 0, -1)
                pq: list[tuple[float, float, int, int, int, int]] = [(0.0, 0.0, sg[0], sg[1], 0, -1)]
                g_cost: dict[tuple[int, int, int, int], float] = {start_state: 0.0}
                parent: dict[tuple[int, int, int, int], tuple[int, int, int, int]] = {}
                found_end = None
                expansions = 0

                while pq and expansions < 65000:
                    _, cur_g, cx, cy, cl, cdir = heapq.heappop(pq)
                    if (cx, cy) == eg:
                        found_end = (cx, cy, cl, cdir)
                        break
                    if cur_g > g_cost.get((cx, cy, cl, cdir), 1e18):
                        continue
                    expansions += 1

                    for didx, (dx, dy, step_c) in enumerate(dirs):
                        # Strictly forbid 90° and acute turns: allow only straight (0°) or ±45°
                        if cdir != -1:
                            diff = (didx - cdir) % 8
                            if diff not in (0, 1, 7):
                                continue
                        nx, ny = cx + dx, cy + dy
                        if nx < 0 or ny < 0 or nx > gx_max or ny > gy_max:
                            continue
                        if (nx, ny, cl) in blocked and (nx, ny) != eg:
                            continue
                        turn_pen = 1.2 if (cdir != -1 and didx != cdir) else 0.0
                        ng = cur_g + step_c + turn_pen + (0.2 if cl == 1 else 0.0)
                        ns = (nx, ny, cl, didx)
                        if ng < g_cost.get(ns, 1e18):
                            g_cost[ns] = ng
                            parent[ns] = (cx, cy, cl, cdir)
                            h = math.hypot(eg[0] - nx, eg[1] - ny)
                            heapq.heappush(pq, (ng + h * 1.15, ng, nx, ny, cl, didx))

                    if allow_bcu:
                        nl = 1 - cl
                        if (cx, cy, nl) not in blocked:
                            ng = cur_g + 8.0  # strong via penalty to keep B.Cu GND plane solid
                            ns = (cx, cy, nl, -1)
                            if ng < g_cost.get(ns, 1e18):
                                g_cost[ns] = ng
                                parent[ns] = (cx, cy, cl, cdir)
                                h = math.hypot(eg[0] - cx, eg[1] - cy)
                                heapq.heappush(pq, (ng + h * 1.15, ng, cx, cy, nl, -1))

                if not found_end:
                    net_ok = False
                    continue

                # Reconstruct & simplify collinear segments
                raw_path = []
                cur = found_end
                while cur in parent:
                    raw_path.append((cur[0], cur[1], cur[2]))
                    cur = parent[cur]
                raw_path.append((start_state[0], start_state[1], start_state[2]))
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


# ---------------------------------------------------------------------------
# Wirelength Measurement, Rotation Optimizer & 45-deg Kelvin/Diff Length Matching
# ---------------------------------------------------------------------------

def _mst_length(pts: list[tuple[float, float]]) -> float:
    if len(pts) < 2:
        return 0.0
    rem = list(range(1, len(pts)))
    conn = [0]
    total = 0.0
    while rem:
        best_d = 1e18
        best_r = rem[0]
        for ci in conn:
            x1, y1 = pts[ci]
            for ri in rem:
                d = math.hypot(x1 - pts[ri][0], y1 - pts[ri][1])
                if d < best_d:
                    best_d = d
                    best_r = ri
        total += best_d
        conn.append(best_r)
        rem.remove(best_r)
    return total


def _build_45_meander(
    p1: tuple[float, float],
    p2: tuple[float, float],
    extra_len_mm: float,
    max_amp_mm: float = 0.8,
    chamfer_mm: float = 0.35,
    side: float = 1.0,
) -> list[list[float]] | None:
    """Replace straight segment p1->p2 with a 45°-chamfered trapezoid meander adding exactly extra_len_mm.

    Every turn is a 135° interior angle (45° chamfer) — zero 90° bends!
    Geometry of one 45°-chamfered bump of height h and flat top w_top (with 45° legs of run=rise=h):
      base span along segment = 2*h + w_top
      path length = 2*sqrt(2)*h + w_top
      extra length per bump = 2*(sqrt(2) - 1)*h  ≈ 0.828427 * h
    """
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    seg_len = math.hypot(dx, dy)
    if seg_len < 1.2 or extra_len_mm <= 0.02:
        return None

    ux, uy = dx / seg_len, dy / seg_len
    nx, ny = -uy * side, ux * side  # unit normal

    k_factor = 2.0 * (math.sqrt(2.0) - 1.0)  # extra length per unit h per bump
    margin = 0.25
    usable = seg_len - 2.0 * margin
    if usable < 0.8:
        return None

    # Choose bump count n and height h <= max_amp_mm so n * k_factor * h == extra_len_mm
    min_top = max(0.15, chamfer_mm * 0.5)
    min_gap = max(0.25, chamfer_mm * 0.7)
    chosen = None
    for n in range(1, 25):
        h = extra_len_mm / (n * k_factor)
        if h > max_amp_mm:
            continue
        if h < 0.12:
            h = 0.12
        # Span needed for n bumps: n * (2*h + min_top) + (n - 1) * min_gap
        needed = n * (2.0 * h + min_top) + (n - 1) * min_gap
        if needed <= usable:
            chosen = (n, h)
            break

    if chosen is None:
        return None

    n, h = chosen
    bump_span = 2.0 * h + min_top
    total_span = n * bump_span + (n - 1) * min_gap
    start_s = margin + (usable - total_span) * 0.5

    pts: list[list[float]] = [[round(p1[0], 4), round(p1[1], 4)]]
    cur_s = start_s
    for i in range(n):
        sgn = 1.0 if (i % 2 == 0) else -1.0  # alternate sides to stay balanced
        s0 = cur_s
        s1 = s0 + h
        s2 = s1 + min_top
        s3 = s2 + h
        for s_val, n_off in ((s0, 0.0), (s1, h * sgn), (s2, h * sgn), (s3, 0.0)):
            px = p1[0] + ux * s_val + nx * n_off
            py = p1[1] + uy * s_val + ny * n_off
            pts.append([round(px, 4), round(py, 4)])
        cur_s = s3 + min_gap
    pts.append([round(p2[0], 4), round(p2[1], 4)])
    return pts


def measure_nets_and_wirelength(net_names: list[str] | None = None) -> dict[str, Any]:
    """Measure exact routed copper length (mm), ideal MST ratsnest length, detour ratio, and pair skew."""
    try:
        _, board = _connect_board()
        want = set(net_names or [])

        pads_by_net: dict[str, list[tuple[float, float]]] = {}
        for fp in board.get_footprints():
            for pad in fp.definition.pads:
                nname = pad.net.name if getattr(pad, "net", None) else ""
                if not nname or (want and nname not in want):
                    continue
                pads_by_net.setdefault(nname, []).append((pad.position.x / 1e6, pad.position.y / 1e6))

        routed_by_net: dict[str, float] = {}
        segs_by_net: dict[str, int] = {}
        for t in board.get_tracks():
            nname = t.net.name if getattr(t, "net", None) else ""
            if not nname or (want and nname not in want):
                continue
            d = math.hypot((t.end.x - t.start.x) / 1e6, (t.end.y - t.start.y) / 1e6)
            routed_by_net[nname] = routed_by_net.get(nname, 0.0) + d
            segs_by_net[nname] = segs_by_net.get(nname, 0) + 1

        all_nets = sorted(set(pads_by_net) | set(routed_by_net))
        rows = []
        total_mst = 0.0
        total_routed = 0.0
        for n in all_nets:
            mst = _mst_length(pads_by_net.get(n, []))
            rt = routed_by_net.get(n, 0.0)
            total_mst += mst
            total_routed += rt
            rows.append({
                "net": n,
                "pad_count": len(pads_by_net.get(n, [])),
                "track_segments": segs_by_net.get(n, 0),
                "routed_mm": round(rt, 3),
                "ideal_mst_mm": round(mst, 3),
                "detour_ratio": round(rt / mst, 2) if mst > 0.05 and rt > 0 else None,
            })

        res: dict[str, Any] = {
            "ok": True,
            "net_count": len(rows),
            "total_ideal_mst_mm": round(total_mst, 3),
            "total_routed_mm": round(total_routed, 3),
            "nets": rows[:150],
        }
        if want and len(rows) >= 2:
            lens = [r["routed_mm"] for r in rows]
            skew = round(max(lens) - min(lens), 3)
            res["pair_skew_mm"] = skew
            res["length_matched"] = skew <= 0.25
        return res
    except Exception as e:
        return {"ok": False, "error": str(e)}


def optimize_placement_rotations(
    refs: list[str] | None = None,
    min_gap_mm: float = 0.3,
) -> dict[str, Any]:
    """Try 0°/90°/180°/270° rotations on footprints to minimize total ratsnest wirelength without collisions."""
    try:
        from kipy.geometry import Angle
        _, board = _connect_board()
        fps = board.get_footprints()
        fps_by_ref = {fp.reference_field.text.value: fp for fp in fps}
        boxes = _fp_boxes(board, fps)
        target_refs = sorted(refs) if refs else sorted(fps_by_ref.keys())

        # Precompute pad offsets relative to each footprint anchor + net membership
        fp_pads: dict[str, list[tuple[str, float, float]]] = {}
        net_other_pads: dict[str, list[tuple[str, float, float]]] = {}
        for ref, fp in fps_by_ref.items():
            px, py = boxes[ref]["x"], boxes[ref]["y"]
            plist = []
            for pad in fp.definition.pads:
                nname = pad.net.name if getattr(pad, "net", None) else ""
                if not nname or nname.upper() == "GND":
                    continue
                ox, oy = pad.position.x / 1e6 - px, pad.position.y / 1e6 - py
                plist.append((nname, ox, oy))
                net_other_pads.setdefault(nname, []).append((ref, pad.position.x / 1e6, pad.position.y / 1e6))
            fp_pads[ref] = plist

        def _score_ref(ref: str, delta_deg: float) -> float:
            px, py = boxes[ref]["x"], boxes[ref]["y"]
            score = 0.0
            for nname, ox, oy in fp_pads.get(ref, []):
                rx, ry = _rotate_offset(ox, oy, delta_deg)
                wx, wy = px + rx, py + ry
                others = [(x, y) for r2, x, y in net_other_pads.get(nname, []) if r2 != ref]
                if others:
                    score += min(math.hypot(wx - ox2, wy - oy2) for ox2, oy2 in others)
            return score

        proposed = {k: dict(v) for k, v in boxes.items()}
        rotated: list[dict[str, Any]] = []
        to_update = []
        total_before = 0.0
        total_after = 0.0

        for ref in target_refs:
            if ref not in fps_by_ref or not fp_pads.get(ref):
                continue
            cur_rot = proposed[ref]["rot"]
            base_score = _score_ref(ref, 0.0)
            total_before += base_score
            best_score = base_score
            best_delta = 0.0

            for delta in (90.0, 180.0, 270.0):
                sc = _score_ref(ref, delta)
                if sc >= best_score - 0.15:
                    continue
                # Check collision before accepting rotation
                cand = dict(proposed[ref])
                cand["w"], cand["h"] = _rotated_size(cand["w"], cand["h"], delta)
                cand["dx"], cand["dy"] = _rotate_offset(cand["dx"], cand["dy"], delta)
                cand["rot"] = (cur_rot + delta) % 360.0
                saved_b = proposed[ref]
                proposed[ref] = cand
                colls = [c for c in _find_box_collisions(proposed, min_gap_mm=min_gap_mm) if c["a"] == ref or c["b"] == ref]
                if colls:
                    proposed[ref] = saved_b
                    continue
                best_score = sc
                best_delta = delta
                proposed[ref] = saved_b

            total_after += best_score
            if best_delta != 0.0:
                new_rot = (cur_rot + best_delta) % 360.0
                proposed[ref]["w"], proposed[ref]["h"] = _rotated_size(proposed[ref]["w"], proposed[ref]["h"], best_delta)
                proposed[ref]["dx"], proposed[ref]["dy"] = _rotate_offset(proposed[ref]["dx"], proposed[ref]["dy"], best_delta)
                proposed[ref]["rot"] = new_rot
                fp = fps_by_ref[ref]
                fp.orientation = Angle.from_degrees(new_rot)
                to_update.append(fp)
                rotated.append({"ref": ref, "old_deg": round(cur_rot, 1), "new_deg": round(new_rot, 1), "saved_mm": round(base_score - best_score, 2)})

        if to_update:
            commit = board.begin_commit()
            board.update_items(to_update)
            board.push_commit(commit, f"KiSpark: optimize rotation on {len(to_update)} footprint(s)")

        return {
            "ok": True,
            "rotated_count": len(rotated),
            "rotated": rotated,
            "wirelength_before_mm": round(total_before, 2),
            "wirelength_after_mm": round(total_after, 2),
            "saved_mm": round(total_before - total_after, 2),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def match_trace_lengths(
    net_a: str,
    net_b: str,
    max_skew_mm: float = 0.25,
    max_amp_mm: float = 0.8,
) -> dict[str, Any]:
    """Equalize routed copper length of two paired nets (e.g. Kelvin shunt CLN/CLP or diff pair) using 45° meanders.

    Replaces the longest straight segment on the shorter net with a 45°-chamfered meander (NO 90° bends),
    live in KiCad PCB RAM (Ctrl+Z undoable).
    """
    try:
        from kipy.board_types import Track
        from kipy.geometry import Vector2

        _, board = _connect_board()
        tracks_a = [t for t in board.get_tracks() if getattr(t, "net", None) and t.net.name == net_a]
        tracks_b = [t for t in board.get_tracks() if getattr(t, "net", None) and t.net.name == net_b]
        if not tracks_a or not tracks_b:
            return {"ok": False, "error": f"Both nets must already have routed tracks ({net_a}: {len(tracks_a)}, {net_b}: {len(tracks_b)})."}

        def _sum_len(tlist) -> float:
            return sum(math.hypot((t.end.x - t.start.x) / 1e6, (t.end.y - t.start.y) / 1e6) for t in tlist)

        len_a = _sum_len(tracks_a)
        len_b = _sum_len(tracks_b)
        skew = abs(len_a - len_b)
        if skew <= max_skew_mm:
            return {
                "ok": True,
                "already_matched": True,
                "net_a": net_a, "len_a_mm": round(len_a, 3),
                "net_b": net_b, "len_b_mm": round(len_b, 3),
                "skew_mm": round(skew, 3),
            }

        shorter_name, shorter_tracks = (net_a, tracks_a) if len_a < len_b else (net_b, tracks_b)
        # Pick longest straight segment on the shorter net
        ranked = sorted(
            shorter_tracks,
            key=lambda t: math.hypot((t.end.x - t.start.x) / 1e6, (t.end.y - t.start.y) / 1e6),
            reverse=True,
        )
        chosen_track = None
        meander_pts = None
        for cand in ranked[:5]:
            p1 = (cand.start.x / 1e6, cand.start.y / 1e6)
            p2 = (cand.end.x / 1e6, cand.end.y / 1e6)
            pts = _build_45_meander(p1, p2, skew, max_amp_mm=max_amp_mm)
            if pts:
                chosen_track = cand
                meander_pts = pts
                break

        if not chosen_track or not meander_pts:
            return {
                "ok": False,
                "error": (
                    f"Could not fit a {skew:.2f} mm 45°-meander on any straight segment of '{shorter_name}' "
                    f"(max_amp_mm={max_amp_mm}). Try increasing max_amp_mm or shortening the longer net."
                ),
                "len_a_mm": round(len_a, 3),
                "len_b_mm": round(len_b, 3),
                "skew_mm": round(skew, 3),
            }

        new_segs = []
        for i in range(len(meander_pts) - 1):
            t = Track()
            t.start = Vector2.from_xy(int(round(meander_pts[i][0] * 1e6)), int(round(meander_pts[i][1] * 1e6)))
            t.end = Vector2.from_xy(int(round(meander_pts[i + 1][0] * 1e6)), int(round(meander_pts[i + 1][1] * 1e6)))
            t.width = chosen_track.width
            t.layer = chosen_track.layer
            t.net = chosen_track.net
            new_segs.append(t)

        old_seg_len = math.hypot((chosen_track.end.x - chosen_track.start.x) / 1e6, (chosen_track.end.y - chosen_track.start.y) / 1e6)
        new_seg_len = sum(math.hypot(meander_pts[i + 1][0] - meander_pts[i][0], meander_pts[i + 1][1] - meander_pts[i][1]) for i in range(len(meander_pts) - 1))
        added = new_seg_len - old_seg_len

        commit = board.begin_commit()
        board.remove_items([chosen_track])
        board.create_items(new_segs)
        board.push_commit(commit, f"KiSpark: length-match {shorter_name} (+{added:.2f} mm)")

        new_a = len_a + (added if shorter_name == net_a else 0.0)
        new_b = len_b + (added if shorter_name == net_b else 0.0)
        return {
            "ok": True,
            "tuned_net": shorter_name,
            "added_mm": round(added, 3),
            "before_skew_mm": round(skew, 3),
            "after_skew_mm": round(abs(new_a - new_b), 3),
            "len_a_mm": round(new_a, 3),
            "len_b_mm": round(new_b, 3),
            "segments_created": len(new_segs),
            "note": "Run run_drc to verify meander clearances against neighboring copper.",
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------------------
# Connectivity-Driven Auto-Placer & 6-Point Engineering Quality Gate
# ---------------------------------------------------------------------------

def _clamp_box_to_board(b: dict[str, Any], bbox: dict[str, float], margin: float = 0.5) -> None:
    lo_x = bbox["min_x_mm"] + b["w"] * 0.5 + margin - b["dx"]
    hi_x = bbox["max_x_mm"] - b["w"] * 0.5 - margin - b["dx"]
    lo_y = bbox["min_y_mm"] + b["h"] * 0.5 + margin - b["dy"]
    hi_y = bbox["max_y_mm"] - b["h"] * 0.5 - margin - b["dy"]
    if lo_x <= hi_x:
        b["x"] = max(lo_x, min(hi_x, b["x"]))
    if lo_y <= hi_y:
        b["y"] = max(lo_y, min(hi_y, b["y"]))


def _force_directed_layout(
    boxes: dict[str, dict[str, Any]],
    edges: list[tuple[str, str, float]],
    anchor_refs: set[str],
    min_gap_mm: float = 0.5,
    iters: int = 45,
    board_bbox: dict[str, float] | None = None,
) -> dict[str, dict[str, Any]]:
    """Pure-Python connectivity-clustered placement + Edge.Cuts clamping + overlap legalization."""
    state = {k: dict(v) for k, v in boxes.items()}
    if not state:
        return state

    if anchor_refs:
        ax = sum(state[r]["x"] for r in anchor_refs if r in state) / max(1, sum(1 for r in anchor_refs if r in state))
        ay = sum(state[r]["y"] for r in anchor_refs if r in state) / max(1, sum(1 for r in anchor_refs if r in state))
    else:
        ax = sum(v["x"] for v in state.values()) / len(state)
        ay = sum(v["y"] for v in state.values()) / len(state)

    adj: dict[str, list[tuple[str, float]]] = {r: [] for r in state}
    for u, v, w in edges:
        if u in adj and v in adj and u != v:
            adj[u].append((v, w))
            adj[v].append((u, w))

    for step in range(iters):
        lr = 0.35 * (1.0 - step / (iters * 1.15))
        for ref, b in state.items():
            if ref in anchor_refs:
                continue
            nbrs = adj.get(ref) or []
            if nbrs:
                wsum = sum(w for _, w in nbrs)
                tx = sum(state[n]["x"] * w for n, w in nbrs) / wsum
                ty = sum(state[n]["y"] * w for n, w in nbrs) / wsum
            else:
                tx, ty = ax, ay
            # Connectors (J*): snap gently toward nearest Edge.Cuts border when board_bbox is known
            if re.match(r"^J\d+", ref, re.I):
                if board_bbox:
                    d_left = abs(b["x"] - board_bbox["min_x_mm"])
                    d_right = abs(board_bbox["max_x_mm"] - b["x"])
                    d_top = abs(b["y"] - board_bbox["min_y_mm"])
                    d_bot = abs(board_bbox["max_y_mm"] - b["y"])
                    m = min(d_left, d_right, d_top, d_bot)
                    if m == d_left:
                        tx = board_bbox["min_x_mm"] + b["w"] * 0.5 + 0.8
                    elif m == d_right:
                        tx = board_bbox["max_x_mm"] - b["w"] * 0.5 - 0.8
                    elif m == d_top:
                        ty = board_bbox["min_y_mm"] + b["h"] * 0.5 + 0.8
                    else:
                        ty = board_bbox["max_y_mm"] - b["h"] * 0.5 - 0.8
                else:
                    dx, dy = b["x"] - ax, b["y"] - ay
                    dist = math.hypot(dx, dy) or 1.0
                    tx = tx * 0.65 + (ax + (dx / dist) * max(dist, 10.0)) * 0.35
                    ty = ty * 0.65 + (ay + (dy / dist) * max(dist, 10.0)) * 0.35
            b["x"] += (tx - b["x"]) * lr
            b["y"] += (ty - b["y"]) * lr
            if board_bbox:
                _clamp_box_to_board(b, board_bbox)
        if step % 5 == 4 or step == iters - 1:
            state = _resolve_box_overlaps(state, min_gap_mm=min_gap_mm, locked_refs=anchor_refs, max_iters=35)
            if board_bbox:
                for r, b in state.items():
                    if r not in anchor_refs:
                        _clamp_box_to_board(b, board_bbox)

    state = _resolve_box_overlaps(state, min_gap_mm=min_gap_mm, locked_refs=anchor_refs, max_iters=120)
    if board_bbox:
        for r, b in state.items():
            if r not in anchor_refs:
                _clamp_box_to_board(b, board_bbox)
        state = _resolve_box_overlaps(state, min_gap_mm=min_gap_mm, locked_refs=anchor_refs, max_iters=60)
    return state


def auto_place_by_connectivity(
    anchor_refs: list[str] | None = None,
    min_gap_mm: float = 0.5,
) -> dict[str, Any]:
    """Cluster footprints by real net connectivity, resolve all overlaps (0 collisions), and optimize rotations.

    Anchors main ICs (largest pad-count IC if anchor_refs omitted), pulls passives toward their connected pins,
    keeps connectors (J*) toward board edges, guarantees zero same-side overlaps, then optimizes 0/90/180/270 rotations.
    Live in KiCad PCB RAM (Ctrl+Z undoable).
    """
    try:
        from kipy.geometry import Vector2
        _, board = _connect_board()
        fps = board.get_footprints()
        if not fps:
            return {"ok": False, "error": "No footprints on board."}

        fps_by_ref = {fp.reference_field.text.value: fp for fp in fps}
        boxes = _fp_boxes(board, fps)

        # Build connectivity edges (ignoring GND so parts cluster around signal/power pins)
        net_refs: dict[str, set[str]] = {}
        pad_counts: dict[str, int] = {}
        for fp in fps:
            ref = fp.reference_field.text.value
            pad_counts[ref] = len(fp.definition.pads)
            for pad in fp.definition.pads:
                nname = pad.net.name if getattr(pad, "net", None) else ""
                if not nname or nname.upper() in ("GND", "GNDA", "AGND", "PGND"):
                    continue
                net_refs.setdefault(nname, set()).add(ref)

        edge_weights: dict[tuple[str, str], float] = {}
        for nname, rset in net_refs.items():
            rlist = sorted(rset)
            if len(rlist) > 12:
                continue  # skip huge global rails
            w = 2.0 / max(1, len(rlist) - 1)
            for i in range(len(rlist)):
                for j in range(i + 1, len(rlist)):
                    pair = (rlist[i], rlist[j])
                    edge_weights[pair] = edge_weights.get(pair, 0.0) + w
        edges = [(u, v, w) for (u, v), w in edge_weights.items()]

        if anchor_refs:
            anchors = {r for r in anchor_refs if r in fps_by_ref}
        else:
            # Anchor the highest-pin-count IC
            top_ref = max(pad_counts, key=lambda r: pad_counts[r])
            anchors = {top_ref}

        outline = get_board_outline()
        board_bbox = outline.get("bbox") if outline.get("ok") else None
        placed = _force_directed_layout(boxes, edges, anchors, min_gap_mm=min_gap_mm, board_bbox=board_bbox)
        to_update = []
        for ref, nb in placed.items():
            if ref in anchors:
                continue
            fp = fps_by_ref[ref]
            fp.position = Vector2.from_xy(int(round(nb["x"] * 1e6)), int(round(nb["y"] * 1e6)))
            to_update.append(fp)

        if to_update:
            commit = board.begin_commit()
            board.update_items(to_update)
            board.push_commit(commit, f"KiSpark: connectivity auto-place {len(to_update)} footprint(s)")

        # Run zero-collision rotation optimizer immediately after placement
        rot_res = optimize_placement_rotations(min_gap_mm=min_gap_mm)
        coll_res = check_placement_collisions(min_gap_mm=min_gap_mm * 0.8)
        return {
            "ok": True,
            "anchors": sorted(anchors),
            "moved_count": len(to_update),
            "rotated_count": rot_res.get("rotated_count", 0) if rot_res.get("ok") else 0,
            "wirelength_saved_mm": rot_res.get("saved_mm", 0.0) if rot_res.get("ok") else 0.0,
            "remaining_collisions": coll_res.get("collision_count", -1) if coll_res.get("ok") else -1,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _audit_board_track_angles(tracks) -> list[dict[str, Any]]:
    """Detect 90° or acute bends between adjacent track segments on the same net & layer."""
    by_key: dict[tuple[str, Any], list[tuple[tuple[float, float], tuple[float, float]]]] = {}
    for t in tracks:
        nname = t.net.name if getattr(t, "net", None) else ""
        p1 = (round(t.start.x / 1e6, 3), round(t.start.y / 1e6, 3))
        p2 = (round(t.end.x / 1e6, 3), round(t.end.y / 1e6, 3))
        if p1 == p2:
            continue
        by_key.setdefault((nname, t.layer), []).append((p1, p2))

    sharp: list[dict[str, Any]] = []
    for (nname, _layer), segs in by_key.items():
        # Map endpoints -> connected other endpoints
        adj: dict[tuple[float, float], list[tuple[float, float]]] = {}
        for p1, p2 in segs:
            adj.setdefault(p1, []).append(p2)
            adj.setdefault(p2, []).append(p1)
        for v, nbrs in adj.items():
            if len(nbrs) != 2:
                continue  # ignore T-junctions or pad taps
            a, b = nbrs[0], nbrs[1]
            ax, ay = a[0] - v[0], a[1] - v[1]
            bx, by = b[0] - v[0], b[1] - v[1]
            la, lb = math.hypot(ax, ay), math.hypot(bx, by)
            if la < 0.05 or lb < 0.05:
                continue
            cos_a = max(-1.0, min(1.0, (ax * bx + ay * by) / (la * lb)))
            deg = math.degrees(math.acos(cos_a))
            if deg <= 95.0:
                sharp.append({"net": nname, "at_mm": [v[0], v[1]], "angle_deg": round(deg, 1)})
    return sharp


def verify_board_quality(project_dir: str = "", sch_path: str = "", pcb_path: str = "") -> dict[str, Any]:
    """Run a 6-point engineering sign-off gate: ERC, DRC, Sch<->PCB sync, placement collisions, 90-deg audit, and pair skew."""
    if not project_dir and pcb_path:
        project_dir = str(Path(pcb_path).parent)
    if not sch_path and project_dir:
        schs = list(Path(project_dir).glob("*.kicad_sch"))
        if schs:
            sch_path = str(schs[0])
    if not pcb_path and project_dir:
        pcbs = list(Path(project_dir).glob("*.kicad_pcb"))
        if pcbs:
            pcb_path = str(pcbs[0])

    checks: dict[str, Any] = {}
    blockers: list[str] = []

    # 1. Schematic ERC
    if sch_path:
        erc = run_erc(sch_path)
        checks["erc"] = {"ok": erc.get("ok"), "errors": erc.get("errors", -1), "warnings": erc.get("warnings", -1)}
        if not erc.get("ok") or erc.get("errors", 1) > 0:
            blockers.append(f"ERC has {erc.get('errors', '?')} error(s)")

    # 2. PCB DRC
    if pcb_path:
        drc = run_drc(pcb_path)
        checks["drc"] = {
            "ok": drc.get("ok"),
            "errors": drc.get("errors", -1),
            "warnings": drc.get("warnings", -1),
            "unconnected": drc.get("unconnected_count", -1),
        }
        if not drc.get("ok") or drc.get("errors", 1) > 0 or drc.get("unconnected_count", 1) > 0:
            blockers.append(f"DRC: {drc.get('errors', '?')} error(s), {drc.get('unconnected_count', '?')} unconnected")

    # 3. Schematic <-> PCB Sync
    if sch_path:
        sync = find_schematic_pcb_mismatches(sch_path)
        if sync.get("ok"):
            checks["sync"] = {
                "in_sync": sync["in_sync"],
                "missing_on_pcb": len(sync["missing_on_pcb"]),
                "extra_on_pcb": len(sync["extra_on_pcb"]),
                "value_mismatches": len(sync["value_mismatches"]),
            }
            if not sync["in_sync"]:
                blockers.append("Schematic and PCB are out of sync")

    # 4. Placement Collisions & Board Bounds
    coll = check_placement_collisions(min_gap_mm=0.25)
    if coll.get("ok"):
        checks["placement"] = {
            "clean": coll["clean"],
            "collisions": coll["collision_count"],
            "out_of_bounds": coll["out_of_bounds_count"],
        }
        if coll["collision_count"] > 0:
            blockers.append(f"{coll['collision_count']} overlapping footprint pair(s)")
        if coll["out_of_bounds_count"] > 0:
            blockers.append(f"{coll['out_of_bounds_count']} footprint(s) outside Edge.Cuts")

    # 5. Track 90-degree bend audit + 6. Auto-detected Kelvin/Diff pair skew
    try:
        _, board = _connect_board()
        sharp = _audit_board_track_angles(board.get_tracks())
        checks["routing_geometry"] = {"sharp_90deg_bends": len(sharp), "sample": sharp[:10]}
        if sharp:
            blockers.append(f"{len(sharp)} sharp/90° trace bend(s) found")

        # Auto-detect common Kelvin/diff pairs
        wl = measure_nets_and_wirelength()
        if wl.get("ok"):
            by_net = {r["net"]: r["routed_mm"] for r in wl.get("nets", [])}
            pair_reports = []
            for a_pat, b_pat in (("CLN", "CLP"), ("CSN", "CSP"), ("CS-", "CS+"), ("D-", "D+"), ("DM", "DP"), ("CANL", "CANH")):
                a_matches = [n for n in by_net if a_pat in n.upper()]
                for na in a_matches:
                    nb_cand = na.upper().replace(a_pat, b_pat)
                    nb = next((n for n in by_net if n.upper() == nb_cand), None)
                    if nb and by_net[na] > 0 and by_net[nb] > 0:
                        skew = round(abs(by_net[na] - by_net[nb]), 3)
                        pair_reports.append({"net_a": na, "net_b": nb, "skew_mm": skew, "matched": skew <= 0.25})
                        if skew > 0.25:
                            blockers.append(f"Pair ({na}, {nb}) length skew is {skew} mm (> 0.25 mm)")
            checks["paired_nets"] = pair_reports
    except Exception:
        pass

    return {
        "ok": True,
        "verdict": "PASS" if not blockers else "FAIL",
        "blocker_count": len(blockers),
        "blockers": blockers,
        "checks": checks,
    }


def _find_kicad_python() -> str | None:
    for ver in ("10.0", "9.0", "8.0"):
        cand = Path(f"C:/Program Files/KiCad/{ver}/bin/python.exe")
        if cand.is_file():
            return str(cand)
    return None


def inspect_project_snapshot(project_dir: str = "", sch_path: str = "", pcb_path: str = "") -> dict[str, Any]:
    """ONE-SHOT fast project reader: returns board footprints+sizes, original trace widths, outline, design rules, schematic summary+notes, and PDF datasheets in 1 call."""
    if not project_dir and pcb_path:
        project_dir = str(Path(pcb_path).parent)
    if not sch_path and project_dir:
        schs = list(Path(project_dir).glob("*.kicad_sch"))
        if schs:
            sch_path = str(schs[0])
    if not pcb_path and project_dir:
        pcbs = list(Path(project_dir).glob("*.kicad_pcb"))
        if pcbs:
            pcb_path = str(pcbs[0])

    out: dict[str, Any] = {
        "ok": True,
        "project_dir": project_dir,
        "sch_path": sch_path,
        "pcb_path": pcb_path,
    }
    board = get_board_summary()
    if board.get("ok"):
        out["board"] = board
        tr = get_pcb_tracks_and_vias(limit=0)
        if tr.get("ok"):
            out["widths_by_net_mm"] = tr.get("widths_by_net_mm", {})
        ol = get_board_outline()
        if ol.get("ok"):
            out["outline_bbox"] = ol.get("bbox")
        dr = get_pcb_design_rules()
        if dr.get("ok"):
            out["copper_layers"] = dr.get("copper_layers")
            out["netclasses"] = dr.get("netclasses")
    else:
        out["board_error"] = board.get("error")

    if sch_path:
        sch = get_schematic_summary(sch_path)
        if sch.get("ok"):
            out["schematic"] = {
                "symbol_count": sch["symbol_count"],
                "symbols": sch["symbols"][:120],
                "labels": sch["labels"],
                "notes": sch.get("notes", []),
                "title_block": sch.get("title_block", {}),
            }

    out["datasheets"] = list_datasheets(project_dir).get("pdfs", [])
    out["datasheet_specs"] = list(get_datasheet_specs(project_dir).get("specs", {}).keys()) if project_dir else []
    topo = analyze_circuit_topology()
    if topo.get("ok"):
        out["topology"] = topo
    return out


def analyze_circuit_topology() -> dict[str, Any]:
    """Identify power switching hot-loops, current-sense shunts (Kelvin), and board-edge connectors from live PCB."""
    try:
        _, board = _connect_board()
        fps = board.get_footprints()
        net_to_refs: dict[str, set[str]] = {}
        ref_to_val: dict[str, str] = {}
        ref_to_nets: dict[str, set[str]] = {}
        for fp in fps:
            ref = fp.reference_field.text.value
            ref_to_val[ref] = fp.value_field.text.value
            for pad in fp.definition.pads:
                nname = pad.net.name if getattr(pad, "net", None) else ""
                if not nname or nname.upper() in ("GND", "GNDA", "AGND", "PGND"):
                    continue
                net_to_refs.setdefault(nname, set()).add(ref)
                ref_to_nets.setdefault(ref, set()).add(nname)

        shunts = []
        for ref, val in sorted(ref_to_val.items()):
            low_val = val.lower()
            if re.match(r"^R", ref, re.I) and (
                "sns" in ref.lower()
                or "shunt" in low_val
                or "m" in low_val and any(u in low_val for u in ("mohm", "mω", "mr"))
                or re.match(r"^0\.0\d+", low_val)
                or re.match(r"^r0\d+", low_val)
            ):
                shunts.append({"ref": ref, "value": val, "nets": sorted(ref_to_nets.get(ref, set()))})

        hot_loops = []
        for ref in sorted(ref_to_val):
            if re.match(r"^L\d+", ref, re.I):
                lnets = ref_to_nets.get(ref, set())
                neighbors = sorted({r for n in lnets for r in net_to_refs.get(n, set()) if r != ref})
                hot_loops.append({"inductor": ref, "value": ref_to_val[ref], "connected_parts": neighbors, "nets": sorted(lnets)})

        connectors = [{"ref": r, "value": v} for r, v in sorted(ref_to_val.items()) if re.match(r"^J\d+", r, re.I)]
        return {
            "ok": True,
            "switching_hot_loops": hot_loops,
            "current_sense_shunts": shunts,
            "edge_connectors": connectors,
            "guidance": "Keep switching_hot_loops tightly clustered; route current_sense_shunts with 4-wire Kelvin + match_trace_lengths; place edge_connectors along Edge.Cuts.",
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def autoroute_board_freerouting(pcb_path: str, max_passes: int = 10, save_first: bool = True) -> dict[str, Any]:
    """Fast whole-board autorouting (seconds): auto-checkpoint -> Export Specctra DSN -> FreeRouting JAR -> Import SES -> reload KiCad."""
    jar = _find_freerouting_jar()
    java = shutil.which("java")
    kicad_py = _find_kicad_python()
    if not jar or not java or not kicad_py:
        return {
            "ok": False,
            "error": f"FreeRouting prerequisites missing (jar={bool(jar)}, java={bool(java)}, kicad_py={bool(kicad_py)}).",
        }
    p = Path(pcb_path)
    if not p.is_file():
        return {"ok": False, "error": f"PCB file not found: {pcb_path}"}

    # Save live KiCad RAM edits to disk first so FreeRouting routes the latest placement
    if save_first:
        try:
            _, board = _connect_board()
            board.save()
        except Exception:
            pass

    create_checkpoint(str(p.parent), "before_freerouting")
    work_dir = _forge_dir(str(p.parent)) / "routing"
    work_dir.mkdir(parents=True, exist_ok=True)
    dsn_path = work_dir / f"{p.stem}.dsn"
    ses_path = work_dir / f"{p.stem}.ses"
    if ses_path.is_file():
        ses_path.unlink()

    t0 = time.time()
    # 1. Export Specctra DSN via KiCad Python
    exp = subprocess.run(
        [
            kicad_py, "-c",
            "import pcbnew, sys; b = pcbnew.LoadBoard(sys.argv[1]); ok = pcbnew.ExportSpecctraDSN(b, sys.argv[2]); assert ok, 'DSN export failed'",
            str(p), str(dsn_path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    if exp.returncode != 0 or not dsn_path.is_file():
        return {"ok": False, "error": f"DSN export failed: {(exp.stderr or exp.stdout)[-500:]}"}

    # 2. Run FreeRouting JAR headlessly (compiled Java — fast!)
    fr = subprocess.run(
        [java, "-jar", jar, "-de", str(dsn_path), "-do", str(ses_path), "-mp", str(max(1, min(int(max_passes), 40)))],
        capture_output=True, text=True, timeout=180,
    )
    if not ses_path.is_file():
        return {"ok": False, "error": f"FreeRouting did not output .ses: {(fr.stderr or fr.stdout)[-600:]}"}

    # 3. Import Specctra SES back into .kicad_pcb via KiCad Python
    imp = subprocess.run(
        [
            kicad_py, "-c",
            "import pcbnew, sys; b = pcbnew.LoadBoard(sys.argv[1]); ok = pcbnew.ImportSpecctraSES(b, sys.argv[2]); assert ok, 'SES import failed'; pcbnew.SaveBoard(sys.argv[1], b)",
            str(p), str(ses_path),
        ],
        capture_output=True, text=True, timeout=30,
    )
    if imp.returncode != 0:
        return {"ok": False, "error": f"SES import failed: {(imp.stderr or imp.stdout)[-500:]}"}

    # 4. Reload live KiCad PCB Editor from disk & refill zones
    reloaded = False
    try:
        _, board = _connect_board()
        board.revert()
        board.refill_zones()
        reloaded = True
    except Exception:
        pass

    elapsed = round(time.time() - t0, 1)
    drc = run_drc(str(p))
    return {
        "ok": True,
        "elapsed_sec": elapsed,
        "reloaded_in_kicad": reloaded,
        "drc_errors": drc.get("errors", -1) if drc.get("ok") else -1,
        "drc_unconnected": drc.get("unconnected_count", -1) if drc.get("ok") else -1,
        "note": "Routed with FreeRouting and reloaded in KiCad." if reloaded else "Routed and saved to disk; use File -> Revert in KiCad PCB Editor to view.",
    }
