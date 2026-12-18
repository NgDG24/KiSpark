"""Self-test suite for KiSpark (tools, MCP, backends, HTTP server, plugin syntax)."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

import backends
import kicad_tools as kt
import mcp_server


def test_checkpoints_and_datasheets():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        sch = p / "demo.kicad_sch"
        sch.write_text(
            '(kicad_sch (title_block (title "LTC4366") (rev "REV 1")) '
            '(text "1. Power\\n- Solar 20V" (at 50.0 70.0 0)) '
            '(text_box "Box note" (at 10.0 20.0 0)) '
            '(symbol (lib_id "Device:R") (property "Reference" "R1") (property "Value" "10k") (property "Footprint" "Resistor_SMD:R_0603")))',
            encoding="utf-8",
        )
        # Summary
        summ = kt.get_schematic_summary(str(sch))
        assert summ["ok"] and summ["symbol_count"] == 1
        assert summ["symbols"][0]["ref"] == "R1"
        assert summ["symbols"][0]["value"] == "10k"
        assert len(summ["notes"]) == 2 and "Solar 20V" in summ["notes"][0]["text"]
        assert summ["title_block"]["title"] == "LTC4366"

        # Update property + auto-checkpoint + rollback
        upd = kt.update_symbol_property(str(sch), "R1", "Value", "4.7k")
        assert upd["ok"], upd
        assert kt.get_schematic_summary(str(sch))["symbols"][0]["value"] == "4.7k"

        cps = kt.list_checkpoints(td)
        assert cps["ok"] and len(cps["checkpoints"]) >= 1
        cid = cps["checkpoints"][0]["id"]
        rb = kt.rollback_checkpoint(td, cid)
        assert rb["ok"], rb
        assert kt.get_schematic_summary(str(sch))["symbols"][0]["value"] == "10k"

        # Datasheet specs + audit
        sv = kt.save_datasheet_spec(td, "R1", {"voltage_rails": ["3.3V"], "decoupling_caps": ["100nF"]}, approved=True)
        assert sv["ok"] and sv["approved"]
        aud = kt.audit_against_datasheets(td, str(sch))
        assert aud["ok"] and aud["checked_parts"] == 1 and aud["findings"][0]["present_in_schematic"]


def test_http_endpoints():
    base = "http://127.0.0.1:8775"
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).parent / "server.py")],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        for _ in range(30):
            time.sleep(0.25)
            try:
                if requests.get(f"{base}/health", timeout=1).status_code == 200:
                    break
            except Exception:
                pass
        else:
            raise RuntimeError("server.py did not start on :8775")

        tok = (Path.home() / ".kispark" / ".session_token").read_text(encoding="utf-8").strip()
        assert requests.get(f"{base}/api/context", timeout=3).status_code == 401

        headers = {"X-KiSpark-Token": tok}
        r = requests.get(f"{base}/api/backends", headers=headers, timeout=30)
        assert r.status_code == 200
        data = r.json()
        print("Detected OpenCode models:", len(data["opencode"]["models"]), "available:", data["opencode"]["available"])
        print("Detected Antigravity models:", len(data["agy"]["models"]), "available:", data["agy"]["available"])
        assert data["opencode"]["available"], "OpenCode CLI should be detected"
        assert len(data["opencode"]["models"]) > 0, "OpenCode models should be discovered"
        assert data["agy"]["available"], "Antigravity CLI should be detected"
        assert len(data["agy"]["models"]) > 0, "Antigravity models should be discovered"

        ui = requests.get(f"{base}/ui?token={tok}", timeout=5)
        assert ui.status_code == 200 and "KiSpark" in ui.text

        # Live 1-turn SSE smoke test with OpenCode CLI
        oc_ids = [m["id"] for m in data["opencode"]["models"]]
        model_id = "opencode/mimo-v2.6-flash-free" if "opencode/mimo-v2.6-flash-free" in oc_ids else oc_ids[0]
        print("Testing live OpenCode SSE chat with model:", model_id)
        resp = requests.post(
            f"{base}/api/chat",
            headers=headers,
            json={"prompt": "Reply with exactly: FORGE_OK", "backend": "opencode", "model": model_id, "reset": True},
            stream=True,
            timeout=60,
        )
        assert resp.status_code == 200
        chunks = []
        for raw in resp.iter_lines(decode_unicode=True):
            if raw and raw.startswith("data:"):
                ev = json.loads(raw[5:].strip())
                if ev.get("type") == "text":
                    chunks.append(ev["text"])
                elif ev.get("type") == "error":
                    raise AssertionError(f"OpenCode SSE error: {ev['text']}")
        reply = "".join(chunks).strip()
        print("OpenCode live reply:", repr(reply[:120]))
        assert len(reply) > 0, "OpenCode returned empty reply"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()


def test_plugin_syntax():
    src = (Path(__file__).parent / "plugin" / "kispark_plugin.py").read_text(encoding="utf-8")
    ast.parse(src)


if __name__ == "__main__":
    test_checkpoints_and_datasheets()
    test_http_endpoints()
    test_plugin_syntax()
    print("ALL KICAD FORGE TESTS PASSED!")
