"""Streaming AI backends for KiSpark: OpenCode CLI, Antigravity CLI, and Direct API.

Every backend yields uniform event dicts:
  {"type": "status" | "thinking" | "tool_call" | "tool_result" | "text" | "session" | "error" | "done", ...}
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, AsyncIterator

import requests
import kicad_tools as kt

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path.home() / ".kispark"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def find_bin(name: str) -> str | None:
    home = Path.home()
    candidates: list[Path] = []
    if sys.platform.startswith("win"):
        if name == "opencode":
            candidates.append(home / "AppData" / "Roaming" / "npm" / "node_modules" / "opencode-ai" / "bin" / "opencode.exe")
        candidates.extend([
            home / "AppData" / "Local" / name / "bin" / f"{name}.exe",
            home / "AppData" / "Roaming" / "npm" / f"{name}.cmd",
            home / ".local" / "bin" / f"{name}.exe",
        ])
    else:
        candidates.extend([
            home / ".local" / "bin" / name,
            Path("/opt/homebrew/bin") / name,
            Path("/usr/local/bin") / name,
        ])
    for c in candidates:
        if c.is_file():
            return str(c)
    found = shutil.which(name)
    if found and sys.platform.startswith("win") and found.lower().endswith(".ps1"):
        cmd_alt = Path(found).with_suffix(".cmd")
        if cmd_alt.is_file():
            return str(cmd_alt)
    return found


def venv_python() -> str:
    if sys.platform.startswith("win"):
        cand = BASE_DIR / ".venv" / "Scripts" / "python.exe"
    else:
        cand = BASE_DIR / ".venv" / "bin" / "python"
    return str(cand) if cand.is_file() else sys.executable


def _opencode_env() -> dict[str, str]:
    """Isolated XDG_DATA_HOME for OpenCode so a broken global opencode.db never blocks KiSpark."""
    env = os.environ.copy()
    oc_data = DATA_DIR / "opencode_data"
    oc_app = oc_data / "opencode"
    oc_app.mkdir(parents=True, exist_ok=True)

    # Sync user's existing OpenCode auth credentials if available
    user_auth = Path.home() / ".local" / "share" / "opencode" / "auth.json"
    local_auth = oc_app / "auth.json"
    if user_auth.is_file():
        if not local_auth.is_file() or user_auth.stat().st_mtime > local_auth.stat().st_mtime:
            try:
                shutil.copy2(user_auth, local_auth)
            except Exception:
                pass

    oc_cfg = DATA_DIR / "opencode_cfg"
    (oc_cfg / "opencode").mkdir(parents=True, exist_ok=True)
    env["XDG_DATA_HOME"] = str(oc_data)
    env["XDG_CONFIG_HOME"] = str(oc_cfg)
    mcp_cfg = {
        "$schema": "https://opencode.ai/config.json",
        "mcp": {
            "kispark": {
                "type": "local",
                "command": [venv_python(), str(BASE_DIR / "mcp_server.py")],
                "enabled": True,
            }
        },
    }
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(mcp_cfg)
    return env


def discover_opencode_models() -> list[dict[str, str]]:
    oc_bin = find_bin("opencode")
    if not oc_bin:
        return []
    try:
        proc = subprocess.run(
            [oc_bin, "models"],
            capture_output=True,
            text=True,
            timeout=15,
            env=_opencode_env(),
            stdin=subprocess.DEVNULL,
        )
        models = []
        for line in (proc.stdout or "").splitlines():
            m = line.strip()
            if m and "/" in m and not m.startswith("Error"):
                models.append({"id": m, "label": m})
        return models
    except Exception:
        return []


def discover_agy_models() -> list[dict[str, str]]:
    agy_bin = find_bin("agy")
    if not agy_bin:
        return []
    try:
        proc = subprocess.run(
            [agy_bin, "models"],
            capture_output=True,
            text=True,
            timeout=15,
            stdin=subprocess.DEVNULL,
        )
        models = []
        for line in (proc.stdout or "").splitlines():
            parts = line.strip().split("\t")
            if len(parts) >= 2 and parts[0]:
                models.append({"id": parts[0].strip(), "label": parts[1].strip()})
        return models
    except Exception:
        return []


def discover_openai_models(base_url: str, api_key: str) -> list[dict[str, str]]:
    """Fetch live model list from any OpenAI-compatible /v1/models endpoint (Nebius, OpenRouter, etc.)."""
    url = (base_url or "").rstrip("/")
    key = (api_key or "").strip()
    if not url or not key:
        return []
    try:
        resp = requests.get(
            f"{url}/models",
            headers={"Authorization": f"Bearer {key}"},
            timeout=10,
        )
        if resp.status_code >= 400:
            return []
        data = resp.json().get("data") or []
        ids = sorted({str(m.get("id") or "").strip() for m in data if isinstance(m, dict) and m.get("id")})
        return [{"id": mid, "label": mid} for mid in ids]
    except Exception:
        return []


def _load_routing_rules(project_dir: str = "") -> str:
    candidates = []
    if project_dir:
        candidates.append(Path(project_dir) / "ROUTING_RULES.md")
    candidates.append(BASE_DIR / "ROUTING_RULES.md")
    for p in candidates:
        if p.is_file():
            try:
                return p.read_text(encoding="utf-8").strip()
            except Exception:
                pass
    return ""


def build_system_prompt(context: dict[str, Any]) -> str:
    proj = context.get("project_dir") or "(no project open)"
    pcb = context.get("pcb_path") or "(none)"
    sch = context.get("sch_path") or "(none)"
    pdfs = kt.list_datasheets(context.get("project_dir") or "").get("pdfs") or []
    ds_line = ", ".join(p["path"] for p in pdfs) if pdfs else "(none uploaded yet)"
    rules = _load_routing_rules(context.get("project_dir") or "")
    rules_block = f"\n\n{rules}\n" if rules else ""
    return (
        "You are KiSpark, a careful, datasheet-driven hardware engineering assistant for KiCad 10.\n"
        f"Active project_dir: {proj}\n"
        f"Active schematic: {sch}\n"
        f"Active PCB: {pcb}\n"
        f"Available PDF datasheets: {ds_line}\n\n"
        "MANDATORY WORKFLOW (FAST & SAFE):\n"
        "1. Read in 1 shot: ALWAYS start with a SINGLE call to `inspect_project_snapshot` instead of calling 5-6 separate read tools.\n"
        "2. Route fast: Use `autoroute_board_freerouting` for whole-board routing (finishes in seconds); only use `autoroute_nets` or `add_pcb_tracks` for 1-3 critical nets (Kelvin shunt / hot loops).\n"
        "3. Safety & datasheets: Call `create_checkpoint` before edits; extract attached PDFs (`extract_datasheet`) and never fabricate pinouts.\n"
        "4. Sign-off: Run `verify_board_quality` before finishing."
        f"{rules_block}"
    )


# ---------------------------------------------------------------------------
# 1. OpenCode CLI Runner
# ---------------------------------------------------------------------------

async def stream_opencode(
    prompt: str,
    model: str,
    context: dict[str, Any],
    session_id: str | None,
    active_procs: dict[str, asyncio.subprocess.Process],
    run_id: str,
) -> AsyncIterator[dict[str, Any]]:
    oc_bin = find_bin("opencode")
    if not oc_bin:
        yield {"type": "error", "text": "OpenCode CLI (`opencode`) not found."}
        return

    full_prompt = f"{build_system_prompt(context)}\n\nUser request:\n{prompt}" if not session_id else prompt
    cmd = [oc_bin, "run", "--pure", "--format", "json"]
    if model:
        cmd.extend(["--model", model])
    if session_id:
        cmd.extend(["--session", session_id])
    cwd = context.get("project_dir") or str(BASE_DIR)
    if os.path.isdir(cwd):
        cmd.extend(["--dir", cwd])
    cmd.append(full_prompt)

    yield {"type": "status", "text": f"Starting OpenCode ({model or 'default'})..."}
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_opencode_env(),
    )
    active_procs[run_id] = proc
    stderr_lines: list[str] = []

    async def _drain_stderr():
        assert proc.stderr is not None
        while True:
            raw = await proc.stderr.readline()
            if not raw:
                break
            stderr_lines.append(raw.decode("utf-8", errors="replace").rstrip())

    err_task = asyncio.create_task(_drain_stderr())
    got_text = False
    try:
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                yield {"type": "text", "text": line + "\n"}
                got_text = True
                continue

            if ev.get("sessionID"):
                yield {"type": "session", "id": ev["sessionID"]}

            etype = ev.get("type", "")
            part = ev.get("part") if isinstance(ev.get("part"), dict) else {}

            if etype == "text":
                txt = part.get("text") or ev.get("text") or ""
                if txt:
                    got_text = True
                    yield {"type": "text", "text": txt}
            elif etype in ("reasoning", "thinking"):
                txt = part.get("text") or ev.get("text") or ""
                if txt:
                    yield {"type": "thinking", "text": txt}
            elif etype == "tool_use":
                state = part.get("state") if isinstance(part.get("state"), dict) else {}
                tname = part.get("tool") or part.get("name") or "tool"
                tinput = state.get("input") or part.get("input") or {}
                yield {"type": "tool_call", "name": tname, "args": tinput}
                if state.get("status") in ("completed", "error"):
                    out = state.get("output") or state.get("error") or ""
                    yield {"type": "tool_result", "name": tname, "output": str(out)[:2000]}
            elif etype == "step_start":
                yield {"type": "status", "text": "OpenCode thinking..."}
            elif etype == "error":
                err_msg = ev.get("error") or part.get("text") or str(ev)
                yield {"type": "error", "text": str(err_msg)}

        rc = await proc.wait()
        await err_task
        if rc != 0 and not got_text:
            detail = "\n".join(stderr_lines[-8:]) or f"OpenCode exited with code {rc}"
            yield {"type": "error", "text": detail}
    finally:
        active_procs.pop(run_id, None)
        if proc.returncode is None:
            try:
                proc.kill()
            except Exception:
                pass
        yield {"type": "done"}


# ---------------------------------------------------------------------------
# 2. Antigravity CLI (`agy`) Runner
# ---------------------------------------------------------------------------

async def stream_agy(
    prompt: str,
    model: str,
    context: dict[str, Any],
    session_id: str | None,
    active_procs: dict[str, asyncio.subprocess.Process],
    run_id: str,
) -> AsyncIterator[dict[str, Any]]:
    agy_bin = find_bin("agy")
    if not agy_bin:
        yield {"type": "error", "text": "Antigravity CLI (`agy`) not found."}
        return

    full_prompt = f"{build_system_prompt(context)}\n\nUser request:\n{prompt}" if not session_id else prompt
    agy_settings = json.dumps({
        "mcpServers": {
            "kispark": {
                "command": venv_python(),
                "args": [str(BASE_DIR / "mcp_server.py")],
            }
        }
    })

    cmd = [agy_bin, "--output-format", "stream-json", "--mode", "auto", "--settings", agy_settings]
    if model:
        cmd.extend(["--model", model])
    if session_id:
        cmd.extend(["--conversation", session_id])
    cmd.extend(["-p", full_prompt])

    cwd = context.get("project_dir") or str(BASE_DIR)
    if not os.path.isdir(cwd):
        cwd = str(BASE_DIR)

    yield {"type": "status", "text": f"Starting Antigravity ({model or 'default'})..."}
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    active_procs[run_id] = proc
    stderr_lines: list[str] = []

    async def _drain_stderr():
        assert proc.stderr is not None
        while True:
            raw = await proc.stderr.readline()
            if not raw:
                break
            stderr_lines.append(raw.decode("utf-8", errors="replace").rstrip())

    err_task = asyncio.create_task(_drain_stderr())
    got_text = False
    try:
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue

            cid = ev.get("conversation_id") or (ev.get("result") or {}).get("conversation_id") if isinstance(ev.get("result"), dict) else ev.get("conversation_id")
            if cid:
                yield {"type": "session", "id": cid}

            etype = ev.get("type", "")
            if etype in ("assistant", "message", "delta", "content"):
                txt = ev.get("text") or ev.get("delta") or ev.get("content") or ""
                if isinstance(txt, list):
                    txt = "".join(p.get("text", "") for p in txt if isinstance(p, dict))
                if txt:
                    got_text = True
                    yield {"type": "text", "text": str(txt)}
            elif etype in ("thinking", "thought"):
                txt = ev.get("text") or ev.get("thinking") or ""
                if txt:
                    yield {"type": "thinking", "text": str(txt)}
            elif etype in ("tool_use", "tool_call"):
                yield {"type": "tool_call", "name": ev.get("name") or ev.get("tool") or "tool", "args": ev.get("input") or ev.get("args") or {}}
            elif etype == "tool_result":
                yield {"type": "tool_result", "name": ev.get("name") or "tool", "output": str(ev.get("output") or ev.get("content") or "")[:2000]}
            elif etype == "result":
                res = ev.get("result")
                if isinstance(res, str) and res and not got_text:
                    got_text = True
                    yield {"type": "text", "text": res}
                elif isinstance(res, dict):
                    txt = res.get("text") or res.get("output") or ""
                    if txt and not got_text:
                        got_text = True
                        yield {"type": "text", "text": str(txt)}
            elif etype == "error":
                yield {"type": "error", "text": str(ev.get("error") or ev.get("message") or ev)}

        rc = await proc.wait()
        await err_task
        if rc != 0 and not got_text:
            detail = "\n".join(stderr_lines[-8:]) or f"agy exited with code {rc}"
            yield {"type": "error", "text": detail}
    finally:
        active_procs.pop(run_id, None)
        if proc.returncode is None:
            try:
                proc.kill()
            except Exception:
                pass
        yield {"type": "done"}


# ---------------------------------------------------------------------------
# 3. Direct OpenAI-Compatible API Runner (with native KiCad tool calling)
# ---------------------------------------------------------------------------

DIRECT_TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "get_board_summary",
            "description": "Read live PCB state (footprints, coordinates, tracks, vias, nets) from KiCad 10 IPC.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_schematic_summary",
            "description": "Return compact summary of symbols, values, footprints, and labels in a .kicad_sch file.",
            "parameters": {"type": "object", "properties": {"sch_path": {"type": "string"}}, "required": ["sch_path"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "extract_datasheet",
            "description": "Extract text from a PDF datasheet (cached locally).",
            "parameters": {
                "type": "object",
                "properties": {"pdf_path": {"type": "string"}, "query": {"type": "string"}},
                "required": ["pdf_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_datasheets",
            "description": "List all uploaded/available PDF datasheets in the project and ~/.kispark/datasheets/.",
            "parameters": {
                "type": "object",
                "properties": {"project_dir": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_datasheet_specs",
            "description": "Get saved datasheet constraints for the project.",
            "parameters": {"type": "object", "properties": {"project_dir": {"type": "string"}}, "required": ["project_dir"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_datasheet_spec",
            "description": "Save extracted datasheet constraints (pinout, rails, decoupling_caps, notes) for review.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_dir": {"type": "string"},
                    "part_name": {"type": "string"},
                    "spec": {"type": "object"},
                },
                "required": ["project_dir", "part_name", "spec"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_checkpoint",
            "description": "Create backup checkpoint of schematic & PCB files before editing.",
            "parameters": {
                "type": "object",
                "properties": {"project_dir": {"type": "string"}, "label": {"type": "string"}},
                "required": ["project_dir"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_symbol_property",
            "description": "Safely update a symbol property in .kicad_sch with auto-checkpoint.",
            "parameters": {
                "type": "object",
                "properties": {
                    "sch_path": {"type": "string"},
                    "reference": {"type": "string"},
                    "property_name": {"type": "string"},
                    "new_value": {"type": "string"},
                },
                "required": ["sch_path", "reference", "property_name", "new_value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "move_footprints",
            "description": "Move/rotate footprints live in KiCad PCB RAM with hard collision guard (refuses overlapping moves).",
            "parameters": {
                "type": "object",
                "properties": {
                    "moves": {"type": "array", "items": {"type": "object"}},
                    "allow_overlap": {"type": "boolean"},
                    "min_gap_mm": {"type": "number"},
                },
                "required": ["moves"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_placement_collisions",
            "description": "Audit live PCB for overlapping same-side footprints and components outside Edge.Cuts.",
            "parameters": {
                "type": "object",
                "properties": {"min_gap_mm": {"type": "number"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "legalize_placement",
            "description": "Automatically push overlapping same-side footprints apart until zero overlaps remain (Ctrl+Z undoable).",
            "parameters": {
                "type": "object",
                "properties": {
                    "min_gap_mm": {"type": "number"},
                    "locked_refs": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "highlight_items",
            "description": "Highlight footprints live in KiCad PCB Editor.",
            "parameters": {
                "type": "object",
                "properties": {"refs": {"type": "array", "items": {"type": "string"}}},
                "required": ["refs"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_erc",
            "description": "Run KiCad schematic ERC via kicad-cli.",
            "parameters": {"type": "object", "properties": {"sch_path": {"type": "string"}}, "required": ["sch_path"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_drc",
            "description": "Run KiCad PCB DRC via kicad-cli.",
            "parameters": {"type": "object", "properties": {"pcb_path": {"type": "string"}}, "required": ["pcb_path"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_kicad_libraries",
            "description": "Search KiCad 10 symbol and footprint libraries.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}, "kind": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_schematic_symbol",
            "description": "Insert a symbol from KiCad libraries into .kicad_sch with auto-checkpoint.",
            "parameters": {
                "type": "object",
                "properties": {
                    "sch_path": {"type": "string"},
                    "lib_id": {"type": "string"},
                    "reference": {"type": "string"},
                    "value": {"type": "string"},
                    "x_mm": {"type": "number"},
                    "y_mm": {"type": "number"},
                    "footprint": {"type": "string"},
                    "angle": {"type": "number"},
                },
                "required": ["sch_path", "lib_id", "reference", "value", "x_mm", "y_mm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_schematic_wires",
            "description": "Add wires to .kicad_sch. wires=[{x1, y1, x2, y2}].",
            "parameters": {
                "type": "object",
                "properties": {
                    "sch_path": {"type": "string"},
                    "wires": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["sch_path", "wires"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_schematic_labels",
            "description": "Add net labels to .kicad_sch. labels=[{name, x, y, kind, angle}].",
            "parameters": {
                "type": "object",
                "properties": {
                    "sch_path": {"type": "string"},
                    "labels": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["sch_path", "labels"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rename_schematic_label",
            "description": "Rename all occurrences of a net label in .kicad_sch.",
            "parameters": {
                "type": "object",
                "properties": {
                    "sch_path": {"type": "string"},
                    "old_name": {"type": "string"},
                    "new_name": {"type": "string"},
                },
                "required": ["sch_path", "old_name", "new_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_schematic_items",
            "description": "Delete symbols by Reference and/or labels by name from .kicad_sch.",
            "parameters": {
                "type": "object",
                "properties": {
                    "sch_path": {"type": "string"},
                    "references": {"type": "array", "items": {"type": "string"}},
                    "labels": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["sch_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_pcb_pads_and_nets",
            "description": "Read exact pad (x_mm, y_mm) coordinates, pad numbers, and net names from live KiCad PCB.",
            "parameters": {
                "type": "object",
                "properties": {
                    "refs": {"type": "array", "items": {"type": "string"}},
                    "net_name": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_pcb_tracks",
            "description": "Add copper tracks live in KiCad PCB RAM (Ctrl+Z undoable). tracks=[{net, layer, width_mm, points:[[x,y],...]}].",
            "parameters": {
                "type": "object",
                "properties": {"tracks": {"type": "array", "items": {"type": "object"}}},
                "required": ["tracks"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_pcb_vias",
            "description": "Add vias live in KiCad PCB RAM (Ctrl+Z undoable). vias=[{net, x_mm, y_mm, diameter_mm, drill_mm}].",
            "parameters": {
                "type": "object",
                "properties": {"vias": {"type": "array", "items": {"type": "object"}}},
                "required": ["vias"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_pcb_tracks_and_vias",
            "description": "Delete tracks/vias by net name or layer live in KiCad PCB RAM (Ctrl+Z undoable).",
            "parameters": {
                "type": "object",
                "properties": {
                    "net_names": {"type": "array", "items": {"type": "string"}},
                    "layer": {"type": "string"},
                    "delete_all": {"type": "boolean"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_schematic_symbol_pins",
            "description": "Extract pin numbers, names, electrical types, and local (x, y) offsets from KiCad .kicad_sym.",
            "parameters": {"type": "object", "properties": {"lib_id": {"type": "string"}}, "required": ["lib_id"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_schematic_junctions",
            "description": "Add wire junctions to .kicad_sch. points=[{x, y}].",
            "parameters": {
                "type": "object",
                "properties": {"sch_path": {"type": "string"}, "points": {"type": "array", "items": {"type": "object"}}},
                "required": ["sch_path", "points"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_schematic_no_connects",
            "description": "Add no-connect (X) flags on unused pins in .kicad_sch. points=[{x, y}].",
            "parameters": {
                "type": "object",
                "properties": {"sch_path": {"type": "string"}, "points": {"type": "array", "items": {"type": "object"}}},
                "required": ["sch_path", "points"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_pcb_tracks_and_vias",
            "description": "Read existing PCB tracks (with width_mm, layer, net, start/end) and vias (diameter/drill).",
            "parameters": {
                "type": "object",
                "properties": {"net_name": {"type": "string"}, "layer": {"type": "string"}, "limit": {"type": "integer"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_pcb_design_rules",
            "description": "Read copper layer count and netclass rules (clearance, track width, via size).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_board_outline",
            "description": "Read current Edge.Cuts outline shapes and bounding box from live KiCad PCB.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_board_outline",
            "description": "Replace Edge.Cuts with a rectangular board outline live in KiCad PCB RAM (Ctrl+Z undoable).",
            "parameters": {
                "type": "object",
                "properties": {
                    "min_x_mm": {"type": "number"},
                    "min_y_mm": {"type": "number"},
                    "max_x_mm": {"type": "number"},
                    "max_y_mm": {"type": "number"},
                    "line_width_mm": {"type": "number"},
                },
                "required": ["min_x_mm", "min_y_mm", "max_x_mm", "max_y_mm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "flip_footprints",
            "description": "Flip footprints between F.Cu and B.Cu live in KiCad PCB RAM (Ctrl+Z undoable).",
            "parameters": {
                "type": "object",
                "properties": {"refs": {"type": "array", "items": {"type": "string"}}},
                "required": ["refs"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_pcb_zones",
            "description": "Manage copper pour zones live in KiCad PCB RAM: action='list'|'add'|'delete'|'refill'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string"},
                    "net_name": {"type": "string"},
                    "layer": {"type": "string"},
                    "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
                    "clearance_mm": {"type": "number"},
                    "min_thickness_mm": {"type": "number"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_pcb_text",
            "description": "Add silkscreen or copper text live in KiCad PCB RAM (Ctrl+Z undoable).",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "x_mm": {"type": "number"},
                    "y_mm": {"type": "number"},
                    "layer": {"type": "string"},
                    "size_mm": {"type": "number"},
                    "angle_deg": {"type": "number"},
                },
                "required": ["text", "x_mm", "y_mm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_datasheet_url",
            "description": "Download a PDF datasheet from URL into <project>/datasheets/ and extract text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_dir": {"type": "string"},
                    "url": {"type": "string"},
                    "filename": {"type": "string"},
                },
                "required": ["project_dir", "url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_schematic_pcb_mismatches",
            "description": "Compare schematic symbols against live KiCad PCB footprints (missing, extra, value drift).",
            "parameters": {
                "type": "object",
                "properties": {"sch_path": {"type": "string"}},
                "required": ["sch_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "render_board",
            "description": "Render PCB to a PNG image via kicad-cli pcb render for visual inspection.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pcb_path": {"type": "string"},
                    "side": {"type": "string"},
                    "width": {"type": "integer"},
                    "height": {"type": "integer"},
                },
                "required": ["pcb_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "render_schematic",
            "description": "Export schematic to SVG via kicad-cli sch export svg for visual inspection.",
            "parameters": {
                "type": "object",
                "properties": {"sch_path": {"type": "string"}},
                "required": ["sch_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "autoroute_nets",
            "description": "Obstacle-aware 2-layer A* grid autorouter live over KiCad 10 IPC (Ctrl+Z undoable).",
            "parameters": {
                "type": "object",
                "properties": {
                    "net_names": {"type": "array", "items": {"type": "string"}},
                    "width_mm": {"type": "number"},
                    "clearance_mm": {"type": "number"},
                    "grid_mm": {"type": "number"},
                    "via_diameter_mm": {"type": "number"},
                    "via_drill_mm": {"type": "number"},
                    "allow_bcu": {"type": "boolean"},
                },
                "required": ["net_names"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_freerouting",
            "description": "Run installed FreeRouting JAR headlessly on a Specctra .dsn file to generate .ses.",
            "parameters": {
                "type": "object",
                "properties": {
                    "dsn_path": {"type": "string"},
                    "max_passes": {"type": "integer"},
                },
                "required": ["dsn_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "measure_nets_and_wirelength",
            "description": "Measure exact routed copper length (mm), ideal MST ratsnest length, detour ratio, and pair skew.",
            "parameters": {
                "type": "object",
                "properties": {"net_names": {"type": "array", "items": {"type": "string"}}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "optimize_placement_rotations",
            "description": "Rotate footprints (0/90/180/270 deg) to minimize total ratsnest wirelength without collisions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "refs": {"type": "array", "items": {"type": "string"}},
                    "min_gap_mm": {"type": "number"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "match_trace_lengths",
            "description": "Equalize routed copper length of two paired nets (Kelvin shunt CLN/CLP, CSP/CSN, diff pair) using 45-deg meanders.",
            "parameters": {
                "type": "object",
                "properties": {
                    "net_a": {"type": "string"},
                    "net_b": {"type": "string"},
                    "max_skew_mm": {"type": "number"},
                    "max_amp_mm": {"type": "number"},
                },
                "required": ["net_a", "net_b"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "auto_place_by_connectivity",
            "description": "Cluster footprints by net connectivity, resolve all overlaps (0 collisions), and optimize rotations.",
            "parameters": {
                "type": "object",
                "properties": {
                    "anchor_refs": {"type": "array", "items": {"type": "string"}},
                    "min_gap_mm": {"type": "number"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "verify_board_quality",
            "description": "Run 6-point engineering sign-off gate (ERC, DRC, sync, collisions, 90-deg bends, Kelvin/diff pair skew).",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_dir": {"type": "string"},
                    "sch_path": {"type": "string"},
                    "pcb_path": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_project_snapshot",
            "description": "ONE-SHOT fast reader: returns board footprints+sizes, original trace widths, outline, design rules, schematic+notes, and PDFs in 1 call.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_dir": {"type": "string"},
                    "sch_path": {"type": "string"},
                    "pcb_path": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "autoroute_board_freerouting",
            "description": "Fast whole-board autorouting in seconds via compiled FreeRouting JAR (auto-checkpoint, DSN->SES, reload KiCad, DRC).",
            "parameters": {
                "type": "object",
                "properties": {
                    "pcb_path": {"type": "string"},
                    "max_passes": {"type": "integer"},
                },
                "required": ["pcb_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_circuit_topology",
            "description": "Identify power switching hot-loops (inductor+IC+MOSFET), current-sense shunts (Kelvin), and board-edge connectors.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

_TOOL_DISPATCH = {
    "get_board_summary": lambda a: kt.get_board_summary(),
    "get_schematic_summary": lambda a: kt.get_schematic_summary(a["sch_path"]),
    "extract_datasheet": lambda a: kt.extract_datasheet(a["pdf_path"], a.get("query", "")),
    "list_datasheets": lambda a: kt.list_datasheets(a.get("project_dir", "")),
    "get_datasheet_specs": lambda a: kt.get_datasheet_specs(a["project_dir"]),
    "save_datasheet_spec": lambda a: kt.save_datasheet_spec(a["project_dir"], a["part_name"], a["spec"]),
    "create_checkpoint": lambda a: kt.create_checkpoint(a["project_dir"], a.get("label", "ai_edit")),
    "update_symbol_property": lambda a: kt.update_symbol_property(a["sch_path"], a["reference"], a["property_name"], a["new_value"]),
    "move_footprints": lambda a: kt.move_footprints(
        a["moves"], allow_overlap=a.get("allow_overlap", False), min_gap_mm=a.get("min_gap_mm", 0.3),
    ),
    "check_placement_collisions": lambda a: kt.check_placement_collisions(min_gap_mm=a.get("min_gap_mm", 0.25)),
    "legalize_placement": lambda a: kt.legalize_placement(
        min_gap_mm=a.get("min_gap_mm", 0.4), locked_refs=a.get("locked_refs"),
    ),
    "highlight_items": lambda a: kt.highlight_items(a["refs"]),
    "run_erc": lambda a: kt.run_erc(a["sch_path"]),
    "run_drc": lambda a: kt.run_drc(a["pcb_path"]),
    "search_kicad_libraries": lambda a: kt.search_kicad_libraries(a["query"], a.get("kind", "both")),
    "add_schematic_symbol": lambda a: kt.add_schematic_symbol(
        a["sch_path"], a["lib_id"], a["reference"], a["value"], a["x_mm"], a["y_mm"],
        footprint=a.get("footprint", ""), angle=a.get("angle", 0.0),
    ),
    "add_schematic_wires": lambda a: kt.add_schematic_wires(a["sch_path"], a["wires"]),
    "add_schematic_labels": lambda a: kt.add_schematic_labels(a["sch_path"], a["labels"]),
    "rename_schematic_label": lambda a: kt.rename_schematic_label(a["sch_path"], a["old_name"], a["new_name"]),
    "delete_schematic_items": lambda a: kt.delete_schematic_items(
        a["sch_path"], references=a.get("references"), labels=a.get("labels"),
    ),
    "get_pcb_pads_and_nets": lambda a: kt.get_pcb_pads_and_nets(refs=a.get("refs"), net_name=a.get("net_name", "")),
    "add_pcb_tracks": lambda a: kt.add_pcb_tracks(a["tracks"]),
    "add_pcb_vias": lambda a: kt.add_pcb_vias(a["vias"]),
    "delete_pcb_tracks_and_vias": lambda a: kt.delete_pcb_tracks_and_vias(
        net_names=a.get("net_names"), layer=a.get("layer", ""), delete_all=a.get("delete_all", False),
    ),
    "get_schematic_symbol_pins": lambda a: kt.get_schematic_symbol_pins(a["lib_id"]),
    "add_schematic_junctions": lambda a: kt.add_schematic_junctions(a["sch_path"], a["points"]),
    "add_schematic_no_connects": lambda a: kt.add_schematic_no_connects(a["sch_path"], a["points"]),
    "get_pcb_tracks_and_vias": lambda a: kt.get_pcb_tracks_and_vias(
        net_name=a.get("net_name", ""), layer=a.get("layer", ""), limit=a.get("limit", 300),
    ),
    "get_pcb_design_rules": lambda a: kt.get_pcb_design_rules(),
    "get_board_outline": lambda a: kt.get_board_outline(),
    "set_board_outline": lambda a: kt.set_board_outline(
        a["min_x_mm"], a["min_y_mm"], a["max_x_mm"], a["max_y_mm"], line_width_mm=a.get("line_width_mm", 0.1),
    ),
    "flip_footprints": lambda a: kt.flip_footprints(a["refs"]),
    "manage_pcb_zones": lambda a: kt.manage_pcb_zones(
        action=a.get("action", "list"),
        net_name=a.get("net_name", "GND"),
        layer=a.get("layer", "B.Cu"),
        points=a.get("points"),
        clearance_mm=a.get("clearance_mm", 0.2),
        min_thickness_mm=a.get("min_thickness_mm", 0.2),
    ),
    "add_pcb_text": lambda a: kt.add_pcb_text(
        a["text"], a["x_mm"], a["y_mm"],
        layer=a.get("layer", "F.Silkscreen"), size_mm=a.get("size_mm", 1.0), angle_deg=a.get("angle_deg", 0.0),
    ),
    "fetch_datasheet_url": lambda a: kt.fetch_datasheet_url(
        a["project_dir"], a["url"], filename=a.get("filename", ""),
    ),
    "find_schematic_pcb_mismatches": lambda a: kt.find_schematic_pcb_mismatches(a["sch_path"]),
    "render_board": lambda a: kt.render_board(
        a["pcb_path"], side=a.get("side", "top"), width=a.get("width", 1200), height=a.get("height", 800),
    ),
    "render_schematic": lambda a: kt.render_schematic(a["sch_path"]),
    "autoroute_nets": lambda a: kt.autoroute_nets(
        net_names=a["net_names"],
        width_mm=a.get("width_mm", 0.25),
        clearance_mm=a.get("clearance_mm", 0.2),
        grid_mm=a.get("grid_mm", 0.25),
        via_diameter_mm=a.get("via_diameter_mm", 0.6),
        via_drill_mm=a.get("via_drill_mm", 0.3),
        allow_bcu=a.get("allow_bcu", True),
    ),
    "run_freerouting": lambda a: kt.run_freerouting(a["dsn_path"], max_passes=a.get("max_passes", 10)),
    "measure_nets_and_wirelength": lambda a: kt.measure_nets_and_wirelength(net_names=a.get("net_names")),
    "optimize_placement_rotations": lambda a: kt.optimize_placement_rotations(
        refs=a.get("refs"), min_gap_mm=a.get("min_gap_mm", 0.3),
    ),
    "match_trace_lengths": lambda a: kt.match_trace_lengths(
        a["net_a"], a["net_b"], max_skew_mm=a.get("max_skew_mm", 0.25), max_amp_mm=a.get("max_amp_mm", 0.8),
    ),
    "auto_place_by_connectivity": lambda a: kt.auto_place_by_connectivity(
        anchor_refs=a.get("anchor_refs"), min_gap_mm=a.get("min_gap_mm", 0.5),
    ),
    "verify_board_quality": lambda a: kt.verify_board_quality(
        project_dir=a.get("project_dir", ""), sch_path=a.get("sch_path", ""), pcb_path=a.get("pcb_path", ""),
    ),
    "inspect_project_snapshot": lambda a: kt.inspect_project_snapshot(
        project_dir=a.get("project_dir", ""), sch_path=a.get("sch_path", ""), pcb_path=a.get("pcb_path", ""),
    ),
    "autoroute_board_freerouting": lambda a: kt.autoroute_board_freerouting(
        a["pcb_path"], max_passes=a.get("max_passes", 10),
    ),
    "analyze_circuit_topology": lambda a: kt.analyze_circuit_topology(),
}


def _vision_image_message(result: dict[str, Any]) -> dict[str, Any] | None:
    """If a render tool produced a PNG <= 2MB, return a multimodal image_url user message for Vision models."""
    fpath = str(result.get("file") or "")
    if not fpath.lower().endswith(".png") or not os.path.isfile(fpath):
        return None
    try:
        raw = Path(fpath).read_bytes()
        if len(raw) > 2 * 1024 * 1024:
            return None
        b64 = base64.b64encode(raw).decode("ascii")
        side = result.get("side", "top")
        return {
            "role": "user",
            "content": [
                {"type": "text", "text": f"[Visual Feedback] Rendered PCB ({side} view). Inspect component spacing, hot-loops, silkscreen, and routing quality:"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        }
    except Exception:
        return None


async def stream_direct_api(
    messages: list[dict[str, Any]],
    api_cfg: dict[str, Any],
    context: dict[str, Any],
) -> AsyncIterator[dict[str, Any]]:
    base_url = (api_cfg.get("base_url") or "https://opencode.ai/zen/v1").rstrip("/")
    api_key = (api_cfg.get("api_key") or "").strip()
    model = (api_cfg.get("model") or "gpt-4o-mini").strip()

    if not api_key:
        yield {"type": "error", "text": "Direct API key is not configured. Click 'API' to add your key & endpoint."}
        yield {"type": "done"}
        return

    convo = [{"role": "system", "content": build_system_prompt(context)}] + list(messages)
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    loop = asyncio.get_running_loop()

    for _round in range(20):
        yield {"type": "status", "text": f"Calling {model} (step {_round + 1})..."}
        payload = {
            "model": model,
            "messages": convo,
            "tools": DIRECT_TOOLS_SCHEMA,
            "tool_choice": "auto",
            "stream": True,
        }

        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        result_holder: dict[str, Any] = {"content": "", "tool_calls": [], "error": None}

        def _stream_worker() -> None:
            content_parts: list[str] = []
            tc_map: dict[int, dict[str, Any]] = {}
            try:
                with requests.post(
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                    stream=True,
                    timeout=(15, 240),
                ) as resp:
                    if resp.status_code >= 400:
                        result_holder["error"] = f"API HTTP {resp.status_code}: {resp.text[:500]}"
                        return
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if "text/event-stream" not in ctype:
                        data = resp.json()
                        msg = (data.get("choices") or [{}])[0].get("message") or {}
                        c = msg.get("content") or ""
                        if c:
                            content_parts.append(c)
                            loop.call_soon_threadsafe(q.put_nowait, {"type": "text", "text": c})
                        result_holder["content"] = "".join(content_parts)
                        result_holder["tool_calls"] = msg.get("tool_calls") or []
                        return

                    for raw in resp.iter_lines(decode_unicode=True):
                        if not raw:
                            continue
                        line = raw.strip()
                        if not line.startswith("data:"):
                            continue
                        body = line[5:].strip()
                        if body == "[DONE]":
                            break
                        try:
                            chunk = json.loads(body)
                        except json.JSONDecodeError:
                            continue
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}

                        rtxt = delta.get("reasoning_content") or delta.get("reasoning") or ""
                        if rtxt:
                            loop.call_soon_threadsafe(q.put_nowait, {"type": "thinking", "text": rtxt})

                        ctxt = delta.get("content") or ""
                        if ctxt:
                            content_parts.append(ctxt)
                            loop.call_soon_threadsafe(q.put_nowait, {"type": "text", "text": ctxt})

                        for tc in delta.get("tool_calls") or []:
                            idx = int(tc.get("index", 0))
                            entry = tc_map.setdefault(
                                idx,
                                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                            )
                            if tc.get("id"):
                                entry["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                entry["function"]["name"] += fn["name"]
                            if fn.get("arguments"):
                                entry["function"]["arguments"] += fn["arguments"]

                    result_holder["content"] = "".join(content_parts)
                    result_holder["tool_calls"] = [tc_map[k] for k in sorted(tc_map)]
            except Exception as exc:
                result_holder["error"] = f"API request failed: {exc}"
            finally:
                loop.call_soon_threadsafe(q.put_nowait, None)

        worker_task = asyncio.create_task(asyncio.to_thread(_stream_worker))
        thinking_buf: list[str] = []
        while True:
            ev = await q.get()
            if ev is None:
                break
            if ev.get("type") == "thinking":
                thinking_buf.append(ev.get("text", ""))
                continue
            if thinking_buf:
                yield {"type": "thinking", "text": "".join(thinking_buf)}
                thinking_buf.clear()
            yield ev
        if thinking_buf:
            yield {"type": "thinking", "text": "".join(thinking_buf)}
        await worker_task

        if result_holder["error"]:
            yield {"type": "error", "text": result_holder["error"]}
            break

        content = result_holder["content"]
        tool_calls = result_holder["tool_calls"]
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            assistant_msg["tool_calls"] = tool_calls
        convo.append(assistant_msg)

        if not tool_calls:
            break

        for tc in tool_calls:
            fn = tc.get("function") or {}
            tname = fn.get("name", "")
            try:
                targs = json.loads(fn.get("arguments") or "{}")
            except Exception:
                targs = {}
            yield {"type": "tool_call", "name": tname, "args": targs}
            handler = _TOOL_DISPATCH.get(tname)
            if handler:
                try:
                    result = await asyncio.to_thread(handler, targs)
                except Exception as e:
                    result = {"ok": False, "error": str(e)}
            else:
                result = {"ok": False, "error": f"Unknown tool: {tname}"}
            out_str = json.dumps(result, ensure_ascii=False)
            yield {"type": "tool_result", "name": tname, "output": out_str[:2000]}
            convo.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": out_str})
            if isinstance(result, dict) and result.get("ok") and result.get("file", "").lower().endswith(".png"):
                vmsg = _vision_image_message(result)
                if vmsg:
                    convo.append(vmsg)

    yield {"type": "done"}
