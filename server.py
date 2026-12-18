"""KiSpark local HTTP + SSE backend (127.0.0.1:8775)."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

import backends
import kicad_tools as kt

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path.home() / ".kispark"
DATA_DIR.mkdir(parents=True, exist_ok=True)
SETTINGS_PATH = DATA_DIR / "settings.json"
TOKEN_PATH = DATA_DIR / ".session_token"
SESSIONS_DIR = DATA_DIR / "sessions"
SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
PORT = int(os.environ.get("KISPARK_PORT", "8775"))

SESSION_TOKEN = os.environ.get("KISPARK_TOKEN") or secrets.token_urlsafe(32)
TOKEN_PATH.write_text(SESSION_TOKEN, encoding="utf-8")

# Runtime state
_context: dict[str, Any] = {"project_dir": "", "pcb_path": "", "sch_path": ""}
_active_procs: dict[str, asyncio.subprocess.Process] = {}
_direct_history: list[dict[str, Any]] = []
_cli_sessions: dict[str, str] = {}
_model_cache: dict[str, Any] = {}
_current_session: dict[str, Any] | None = None


def _session_path(sid: str) -> Path:
    safe = "".join(c for c in sid if c.isalnum() or c in ("_", "-"))
    return SESSIONS_DIR / f"{safe}.json"


def _save_session(sess: dict[str, Any]) -> None:
    sess["updated_at"] = datetime.now().isoformat(timespec="seconds")
    sess["cli_sessions"] = dict(_cli_sessions)
    sess["direct_history"] = list(_direct_history)
    _session_path(sess["id"]).write_text(json.dumps(sess, indent=2, ensure_ascii=False), encoding="utf-8")


def _new_session_obj(title: str = "New session", backend: str = "", model: str = "") -> dict[str, Any]:
    now = datetime.now()
    sid = f"{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    return {
        "id": sid,
        "title": title[:80],
        "created_at": now.isoformat(timespec="seconds"),
        "updated_at": now.isoformat(timespec="seconds"),
        "backend": backend,
        "model": model,
        "cli_sessions": {},
        "direct_history": [],
        "events": [],
    }


def _load_session_by_id(sid: str) -> dict[str, Any] | None:
    p = _session_path(sid)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _list_sessions_meta() -> list[dict[str, Any]]:
    items = []
    for p in sorted(SESSIONS_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            items.append({
                "id": d.get("id", p.stem),
                "title": d.get("title") or "Untitled",
                "updated_at": d.get("updated_at") or "",
                "backend": d.get("backend") or "",
                "model": d.get("model") or "",
                "event_count": len(d.get("events") or []),
                "active": bool(_current_session and _current_session.get("id") == d.get("id")),
            })
        except Exception:
            pass
    return items[:50]


def _load_settings() -> dict[str, Any]:
    if SETTINGS_PATH.is_file():
        try:
            return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "direct_api": {
            "base_url": "https://opencode.ai/zen/v1",
            "api_key": "",
            "model": "big-pickle",
        }
    }


def _save_settings(data: dict[str, Any]) -> None:
    SETTINGS_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


class LocalhostAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        host = (request.headers.get("host") or "").split(":")[0].lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            return JSONResponse({"error": "Forbidden host"}, status_code=403)
        if request.url.path == "/health":
            return await call_next(request)
        tok = request.headers.get("x-kispark-token") or request.query_params.get("token")
        if tok != SESSION_TOKEN:
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return await call_next(request)


async def health(_request: Request):
    return JSONResponse({"ok": True, "ready": True, "port": PORT})


async def ui_page(_request: Request):
    html = (BASE_DIR / "ui.html").read_text(encoding="utf-8")
    return HTMLResponse(html)


def _provider_label(base_url: str) -> str:
    u = (base_url or "").lower()
    if "tokenfactory.nebius" in u:
        return "Nebius Token Factory"
    if "nebius" in u:
        return "Nebius AI Studio"
    if "opencode.ai" in u:
        return "OpenCode Zen"
    if "openrouter.ai" in u:
        return "OpenRouter"
    if "openai.com" in u:
        return "OpenAI"
    if "localhost" in u or "127.0.0.1" in u:
        return "Local OpenAI-compatible"
    return "Custom OpenAI-compatible"


async def get_backends(request: Request):
    refresh = request.query_params.get("refresh") == "1"
    if refresh or not _model_cache:
        oc_models, agy_models = await asyncio.gather(
            asyncio.to_thread(backends.discover_opencode_models),
            asyncio.to_thread(backends.discover_agy_models),
        )
        _model_cache["opencode"] = {
            "available": bool(backends.find_bin("opencode")),
            "bin": backends.find_bin("opencode") or "",
            "models": oc_models,
        }
        _model_cache["agy"] = {
            "available": bool(backends.find_bin("agy")),
            "bin": backends.find_bin("agy") or "",
            "models": agy_models,
        }
    settings = _load_settings()
    dapi = settings.get("direct_api") or {}
    raw_key = str(dapi.get("api_key") or "").strip()
    key_hint = f"...{raw_key[-4:]}" if len(raw_key) >= 4 else ("set" if raw_key else "none")
    dapi_models: list[dict[str, str]] = []
    if raw_key and dapi.get("base_url"):
        if refresh or "direct_api_models" not in _model_cache:
            _model_cache["direct_api_models"] = await asyncio.to_thread(
                backends.discover_openai_models,
                dapi.get("base_url", ""),
                raw_key,
            )
        dapi_models = _model_cache.get("direct_api_models") or []
    base_url = dapi.get("base_url", "https://api.tokenfactory.nebius.com/v1")
    return JSONResponse({
        "opencode": _model_cache.get("opencode", {"available": False, "bin": "", "models": []}),
        "agy": _model_cache.get("agy", {"available": False, "bin": "", "models": []}),
        "direct_api": {
            "available": bool(raw_key),
            "provider": _provider_label(base_url),
            "base_url": base_url,
            "key_hint": key_hint,
            "model": dapi.get("model", ""),
            "models": dapi_models,
        },
    })


async def get_context(_request: Request):
    return JSONResponse({"ok": True, "context": _context})


async def set_context(request: Request):
    body = await request.json()
    pcb = str(body.get("pcb_path") or "").strip()
    proj = str(body.get("project_dir") or "").strip()
    sch = str(body.get("sch_path") or "").strip()
    if pcb and not proj:
        proj = str(Path(pcb).parent)
    if proj and not sch:
        sch_files = list(Path(proj).glob("*.kicad_sch"))
        if sch_files:
            sch = str(sch_files[0])
    if proj:
        _context["project_dir"] = proj
    if pcb:
        _context["pcb_path"] = pcb
    if sch:
        _context["sch_path"] = sch
    return JSONResponse({"ok": True, "context": _context})


MUTATING_TOOLS = {
    "schematic_edit", "pcb_place", "pcb_route", "pcb_board",
    "move_footprints", "legalize_placement", "auto_place_by_connectivity",
    "optimize_placement_rotations", "match_trace_lengths", "autoroute_board_freerouting",
    "add_pcb_tracks", "add_pcb_vias", "delete_pcb_tracks_and_vias",
    "set_board_outline", "flip_footprints", "manage_pcb_zones", "add_pcb_text",
    "autoroute_nets", "update_symbol_property", "add_schematic_symbol",
    "add_schematic_wires", "add_schematic_labels", "rename_schematic_label",
    "delete_schematic_items", "add_schematic_junctions", "add_schematic_no_connects",
}


async def chat_stream(request: Request):
    global _current_session
    body = await request.json()
    prompt = str(body.get("prompt") or "").strip()
    backend = str(body.get("backend") or "opencode").strip()
    model = str(body.get("model") or "").strip()
    reset = bool(body.get("reset"))

    if not prompt:
        return JSONResponse({"error": "Empty prompt"}, status_code=400)

    if reset or _current_session is None:
        if reset:
            _cli_sessions.pop(backend, None)
            _direct_history.clear()
        _current_session = _new_session_obj(title=prompt, backend=backend, model=model)
    else:
        if _current_session.get("title") == "New session":
            _current_session["title"] = prompt[:80]
        _current_session["backend"] = backend
        _current_session["model"] = model

    sess = _current_session
    sess["events"].append({"type": "user", "text": prompt})
    _save_session(sess)

    run_id = uuid.uuid4().hex[:12]
    pre_cp_id = ""
    if _context.get("project_dir"):
        cp_res = await asyncio.to_thread(kt.create_checkpoint, _context["project_dir"], f"turn_{run_id[:6]}")
        if cp_res.get("ok"):
            pre_cp_id = cp_res["checkpoint"]["id"]

    async def event_gen():
        yield f"data: {json.dumps({'type': 'run_id', 'id': run_id, 'session_id': sess['id']})}\n\n"
        text_acc: list[str] = []
        mutated_tools: list[str] = []

        def _check_extra_events(ev: dict[str, Any]) -> list[dict[str, Any]]:
            extras: list[dict[str, Any]] = []
            et = ev.get("type")
            if et == "tool_call":
                raw_name = str(ev.get("name") or "")
                short = raw_name.split("__")[-1].split(".")[-1]
                if short in MUTATING_TOOLS:
                    mutated_tools.append(short)
            elif et == "tool_result":
                out_str = str(ev.get("output") or "")
                if '"image_name"' in out_str:
                    try:
                        parsed = json.loads(out_str)
                        iname = parsed.get("image_name")
                        if iname:
                            img_ev = {
                                "type": "image",
                                "url": f"/api/renders/{iname}",
                                "caption": f"Rendered {parsed.get('side', 'view')} ({iname})",
                            }
                            sess["events"].append(img_ev)
                            extras.append(img_ev)
                    except Exception:
                        pass
            return extras

        try:
            if backend == "opencode":
                sid = _cli_sessions.get("opencode")
                stream = backends.stream_opencode(prompt, model, _context, sid, _active_procs, run_id)
            elif backend == "agy":
                sid = _cli_sessions.get("agy")
                stream = backends.stream_agy(prompt, model, _context, sid, _active_procs, run_id)
            elif backend == "direct_api":
                settings = _load_settings().get("direct_api") or {}
                if model:
                    settings = {**settings, "model": model}
                _direct_history.append({"role": "user", "content": prompt})
                stream = backends.stream_direct_api(_direct_history, settings, _context)
            else:
                err_ev = {"type": "error", "text": f"Unknown backend: {backend}"}
                sess["events"].append(err_ev)
                yield f"data: {json.dumps(err_ev)}\n\n"
                yield f"data: {json.dumps({'type': 'done'})}\n\n"
                return

            async for ev in stream:
                et = ev.get("type")
                if et == "session" and ev.get("id"):
                    _cli_sessions[backend] = ev["id"]
                elif et == "text":
                    text_acc.append(ev.get("text", ""))
                elif et in ("thinking", "tool_call", "tool_result", "error"):
                    sess["events"].append(ev)

                if et == "done":
                    if mutated_tools:
                        rev_ev = {
                            "type": "review",
                            "checkpoint_id": pre_cp_id,
                            "changes": mutated_tools,
                        }
                        sess["events"].append(rev_ev)
                        yield f"data: {json.dumps(rev_ev, ensure_ascii=False)}\n\n"
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    continue

                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                for ex in _check_extra_events(ev):
                    yield f"data: {json.dumps(ex, ensure_ascii=False)}\n\n"

            if backend == "direct_api" and text_acc:
                _direct_history.append({"role": "assistant", "content": "".join(text_acc)})
        except Exception as e:
            err_ev = {"type": "error", "text": str(e)}
            sess["events"].append(err_ev)
            yield f"data: {json.dumps(err_ev)}\n\n"
            yield f"data: {json.dumps({'type': 'done'})}\n\n"
        finally:
            if text_acc:
                sess["events"].append({"type": "text", "text": "".join(text_acc)})
            _save_session(sess)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


async def stop_run(request: Request):
    body = await request.json()
    run_id = str(body.get("run_id") or "")
    stopped = []
    targets = [run_id] if run_id in _active_procs else list(_active_procs.keys())
    for rid in targets:
        proc = _active_procs.pop(rid, None)
        if proc and proc.returncode is None:
            try:
                proc.kill()
                stopped.append(rid)
            except Exception:
                pass
    return JSONResponse({"ok": True, "stopped": stopped})


async def reset_session(_request: Request):
    global _current_session
    _cli_sessions.clear()
    _direct_history.clear()
    _current_session = None
    return JSONResponse({"ok": True})


async def api_list_sessions(_request: Request):
    return JSONResponse({"ok": True, "sessions": _list_sessions_meta()})


async def api_load_session(request: Request):
    global _current_session
    sid = request.path_params["sid"]
    sess = _load_session_by_id(sid)
    if not sess:
        return JSONResponse({"ok": False, "error": "Session not found"}, status_code=404)
    _current_session = sess
    _cli_sessions.clear()
    _cli_sessions.update(sess.get("cli_sessions") or {})
    _direct_history.clear()
    _direct_history.extend(sess.get("direct_history") or [])
    return JSONResponse({"ok": True, "session": sess})


async def api_delete_session(request: Request):
    global _current_session
    sid = request.path_params["sid"]
    p = _session_path(sid)
    if p.is_file():
        p.unlink()
    if _current_session and _current_session.get("id") == sid:
        _current_session = None
        _cli_sessions.clear()
        _direct_history.clear()
    return JSONResponse({"ok": True})


async def api_erc(_request: Request):
    sch = _context.get("sch_path")
    if not sch:
        return JSONResponse({"ok": False, "error": "No schematic open. Open a KiCad project first."})
    res = await asyncio.to_thread(kt.run_erc, sch)
    return JSONResponse(res)


async def api_drc(_request: Request):
    pcb = _context.get("pcb_path")
    if not pcb:
        return JSONResponse({"ok": False, "error": "No PCB open. Open a .kicad_pcb first."})
    res = await asyncio.to_thread(kt.run_drc, pcb)
    return JSONResponse(res)


async def api_render_quick(request: Request):
    body = await request.json() if request.method == "POST" else {}
    side = str(body.get("side") or "top")
    pcb = _context.get("pcb_path")
    if not pcb:
        return JSONResponse({"ok": False, "error": "No PCB open. Open a .kicad_pcb first."})
    res = await asyncio.to_thread(kt.render_board, pcb, side)
    if res.get("ok"):
        res["url"] = f"/api/renders/{res['image_name']}"
    return JSONResponse(res)


async def api_get_render(request: Request):
    proj = _context.get("project_dir")
    if not proj:
        return JSONResponse({"error": "No project open"}, status_code=404)
    safe_name = Path(request.path_params["fname"]).name
    rpath = Path(proj) / ".kispark" / "renders" / safe_name
    if not rpath.is_file():
        return JSONResponse({"error": "Render not found"}, status_code=404)
    return FileResponse(str(rpath))


async def api_sync_check(_request: Request):
    sch = _context.get("sch_path")
    if not sch:
        return JSONResponse({"ok": False, "error": "No schematic found in project."})
    res = await asyncio.to_thread(kt.find_schematic_pcb_mismatches, sch)
    return JSONResponse(res)


async def api_audit(_request: Request):
    res = await asyncio.to_thread(
        kt.verify_board_quality,
        _context.get("project_dir") or "",
        _context.get("sch_path") or "",
        _context.get("pcb_path") or "",
    )
    return JSONResponse(res)


async def api_auto_place(_request: Request):
    res = await asyncio.to_thread(kt.auto_place_by_connectivity)
    return JSONResponse(res)


async def api_fast_route(_request: Request):
    pcb = _context.get("pcb_path")
    if not pcb:
        return JSONResponse({"ok": False, "error": "No PCB open. Open a .kicad_pcb first."})
    res = await asyncio.to_thread(kt.autoroute_board_freerouting, pcb, 10)
    return JSONResponse(res)


async def api_checkpoints(_request: Request):
    proj = _context.get("project_dir")
    if not proj:
        return JSONResponse({"ok": True, "checkpoints": []})
    return JSONResponse(kt.list_checkpoints(proj))


async def api_create_checkpoint(request: Request):
    proj = _context.get("project_dir")
    if not proj:
        return JSONResponse({"ok": False, "error": "No project open."})
    body = await request.json()
    return JSONResponse(kt.create_checkpoint(proj, str(body.get("label") or "manual")))


async def api_rollback(request: Request):
    proj = _context.get("project_dir")
    if not proj:
        return JSONResponse({"ok": False, "error": "No project open."})
    body = await request.json()
    return JSONResponse(kt.rollback_checkpoint(proj, str(body.get("checkpoint_id") or "")))


async def api_datasheets(_request: Request):
    proj = _context.get("project_dir") or ""
    pdfs = [p["path"] for p in kt.list_datasheets(proj).get("pdfs", [])]
    specs = kt.get_datasheet_specs(proj).get("specs", {}) if proj else {}
    return JSONResponse({"ok": True, "specs": specs, "pdfs": pdfs})


async def api_upload_datasheet(request: Request):
    proj = _context.get("project_dir") or str(DATA_DIR)
    form = await request.form()
    up = form.get("file")
    if not up:
        return JSONResponse({"ok": False, "error": "No file uploaded"}, status_code=400)
    raw = await up.read()
    if len(raw) > 25 * 1024 * 1024:
        return JSONResponse({"ok": False, "error": "PDF exceeds 25 MB limit"}, status_code=413)
    ds_dir = Path(proj) / "datasheets"
    ds_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(getattr(up, "filename", "datasheet.pdf")).name
    dest = ds_dir / safe_name
    dest.write_bytes(raw)
    preview = await asyncio.to_thread(kt.extract_datasheet, str(dest), "", 2000)
    return JSONResponse({"ok": True, "path": str(dest), "name": safe_name, "pages": preview.get("pages", 0)})


async def api_approve_spec(request: Request):
    proj = _context.get("project_dir")
    if not proj:
        return JSONResponse({"ok": False, "error": "No project open."})
    body = await request.json()
    part = str(body.get("part_name") or "")
    approved = bool(body.get("approved", True))
    specs = kt.get_datasheet_specs(proj).get("specs", {})
    if part not in specs:
        return JSONResponse({"ok": False, "error": f"Spec '{part}' not found."})
    return JSONResponse(kt.save_datasheet_spec(proj, part, specs[part], approved=approved))


async def api_settings(request: Request):
    if request.method == "GET":
        s = _load_settings().get("direct_api") or {}
        return JSONResponse({
            "base_url": s.get("base_url", "https://opencode.ai/zen/v1"),
            "model": s.get("model", ""),
            "has_key": bool(s.get("api_key")),
        })
    body = await request.json()
    s = _load_settings()
    dapi = s.get("direct_api") or {}
    if "base_url" in body:
        dapi["base_url"] = str(body["base_url"]).strip()
    if "model" in body:
        dapi["model"] = str(body["model"]).strip()
    if body.get("api_key"):
        dapi["api_key"] = str(body["api_key"]).strip()
    s["direct_api"] = dapi
    _save_settings(s)
    _model_cache.pop("direct_api_models", None)
    return JSONResponse({"ok": True})


routes = [
    Route("/health", health),
    Route("/ui", ui_page),
    Route("/api/backends", get_backends),
    Route("/api/context", get_context, methods=["GET"]),
    Route("/api/context", set_context, methods=["POST"]),
    Route("/api/chat", chat_stream, methods=["POST"]),
    Route("/api/stop", stop_run, methods=["POST"]),
    Route("/api/reset", reset_session, methods=["POST"]),
    Route("/api/sessions", api_list_sessions, methods=["GET"]),
    Route("/api/sessions/{sid}", api_load_session, methods=["GET"]),
    Route("/api/sessions/{sid}", api_delete_session, methods=["DELETE"]),
    Route("/api/erc", api_erc, methods=["POST"]),
    Route("/api/drc", api_drc, methods=["POST"]),
    Route("/api/render", api_render_quick, methods=["POST"]),
    Route("/api/renders/{fname}", api_get_render, methods=["GET"]),
    Route("/api/sync-check", api_sync_check, methods=["POST"]),
    Route("/api/audit", api_audit, methods=["POST"]),
    Route("/api/auto-place", api_auto_place, methods=["POST"]),
    Route("/api/fast-route", api_fast_route, methods=["POST"]),
    Route("/api/checkpoints", api_checkpoints, methods=["GET"]),
    Route("/api/checkpoints", api_create_checkpoint, methods=["POST"]),
    Route("/api/rollback", api_rollback, methods=["POST"]),
    Route("/api/datasheets", api_datasheets, methods=["GET"]),
    Route("/api/datasheets/upload", api_upload_datasheet, methods=["POST"]),
    Route("/api/datasheets/approve", api_approve_spec, methods=["POST"]),
    Route("/api/settings", api_settings, methods=["GET", "POST"]),
]

app = Starlette(routes=routes)
app.add_middleware(LocalhostAuthMiddleware)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
