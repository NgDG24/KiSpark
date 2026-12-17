"""KiCad Forge — Docked AI Engineering Plugin for KiCad 10 (OpenCode / Antigravity / Direct API)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pcbnew
import wx
import wx.aui
import wx.html2

PORT = int(os.environ.get("KICAD_FORGE_PORT", "8775"))
SERVER_URL = f"http://127.0.0.1:{PORT}"
DATA_DIR = Path.home() / ".kicad-forge"
CONFIG_PATH = DATA_DIR / "config.json"
TOKEN_PATH = DATA_DIR / ".session_token"
LOG_PATH = DATA_DIR / "server.log"
PANE_NAME = "kicad_forge_dock"

_dock_panel = None


def _load_config() -> dict:
    if CONFIG_PATH.is_file():
        try:
            # utf-8-sig handles both standard UTF-8 and BOM-prefixed files on Windows
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        except Exception:
            pass
    return {}


def _read_token() -> str:
    if TOKEN_PATH.is_file():
        try:
            return TOKEN_PATH.read_text(encoding="utf-8").strip()
        except Exception:
            pass
    return ""


def _health_ok() -> bool:
    try:
        with urllib.request.urlopen(f"{SERVER_URL}/health", timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def _ensure_server() -> tuple[bool, str]:
    if _health_ok():
        return True, ""

    cfg = _load_config()
    install_dir = Path(cfg.get("install_dir") or "")
    py_exe = Path(cfg.get("python") or "")
    server_py = install_dir / "server.py"

    if not server_py.is_file():
        return False, f"server.py not found at '{server_py}'. Run install.ps1 in your kicad-forge folder."
    if not py_exe.is_file():
        return False, f"Python venv not found at '{py_exe}'. Run install.ps1 in your kicad-forge folder."

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log_fh = open(LOG_PATH, "a", encoding="utf-8")
    log_fh.write(f"\n--- KiCad Forge start ({time.strftime('%Y-%m-%d %H:%M:%S')}) ---\n")
    log_fh.flush()

    kwargs = {
        "cwd": str(install_dir),
        "stdin": subprocess.DEVNULL,
        "stdout": log_fh,
        "stderr": log_fh,
    }
    if sys.platform.startswith("win"):
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    try:
        subprocess.Popen([str(py_exe), str(server_py)], **kwargs)
    except Exception as e:
        return False, f"Failed to launch server.py: {e}"

    for _ in range(30):
        time.sleep(0.25)
        if _health_ok():
            return True, ""
    return False, f"Backend did not respond on {SERVER_URL} within 7.5s. Check {LOG_PATH}."


def _sync_board_context() -> None:
    try:
        board = pcbnew.GetBoard()
        pcb_path = board.GetFileName() if board else ""
        if not pcb_path:
            return
        tok = _read_token()
        payload = json.dumps({"pcb_path": pcb_path}).encode("utf-8")
        req = urllib.request.Request(
            f"{SERVER_URL}/api/context",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "X-KiCad-Forge-Token": tok,
            },
            method="POST",
        )
        urllib.request.urlopen(req, timeout=2.0).read()
    except Exception:
        pass


def _find_pcb_frame():
    for w in wx.GetTopLevelWindows():
        if isinstance(w, wx.Frame) and ("PCB Editor" in w.GetTitle() or "pcbnew" in w.GetTitle().lower()):
            return w
    return wx.GetActiveWindow()


class KiCadForgePanel(wx.Panel):
    def __init__(self, parent, url: str):
        super().__init__(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)
        self.webview = wx.html2.WebView.New(self)
        self.webview.LoadURL(url)
        sizer.Add(self.webview, 1, wx.EXPAND)
        self.SetSizer(sizer)


class KiCadForgePlugin(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = "KiCad Forge"
        self.category = "AI Assistant"
        self.description = "Datasheet-driven Schematic & PCB AI copilot (OpenCode / Antigravity / Direct API)"
        self.show_toolbar_button = True

    def Run(self):
        global _dock_panel
        ok, err = _ensure_server()
        if not ok:
            wx.MessageBox(err, "KiCad Forge — Backend Error", wx.OK | wx.ICON_ERROR)
            return

        _sync_board_context()
        tok = _read_token()
        url = f"{SERVER_URL}/ui?token={tok}"

        frame = _find_pcb_frame()
        mgr = wx.aui.AuiManager.GetManager(frame) if frame else None

        if mgr is not None:
            existing = mgr.GetPane(PANE_NAME)
            if existing.IsOk():
                existing.Show(not existing.IsShown())
                if existing.IsShown() and _dock_panel is not None:
                    _dock_panel.webview.LoadURL(url)
                mgr.Update()
                return

            _dock_panel = KiCadForgePanel(frame, url)
            info = (
                wx.aui.AuiPaneInfo()
                .Name(PANE_NAME)
                .Caption("KiCad Forge")
                .Right()
                .BestSize(430, 720)
                .MinSize(320, 400)
                .CloseButton(True)
                .MaximizeButton(True)
                .Resizable(True)
            )
            mgr.AddPane(_dock_panel, info)
            mgr.Update()
        else:
            win = wx.Frame(frame, title="KiCad Forge", size=(460, 760))
            KiCadForgePanel(win, url)
            win.Show()


KiCadForgePlugin().register()
