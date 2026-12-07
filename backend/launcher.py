"""Desktop app launcher: starts local server and opens frameless Edge/Chrome App window."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

from aiohttp import web

from .config import DATA_DIR, ensure_dirs
from .server import create_app


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _find_browser_exe() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for p in candidates:
        if Path(p).is_file():
            return p
    return None


def _is_alive(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "/api/settings", timeout=1.2) as r:
            return r.status == 200
    except Exception:
        return False


def main(argv: list[str] | None = None) -> None:
    args = argv or sys.argv[1:]
    headless = "--headless" in args
    port = None
    for a in args:
        if a.startswith("--port="):
            port = int(a.split("=", 1)[1])

    ensure_dirs()
    lock_file = DATA_DIR / "runtime.json"

    # Reuse existing running server if double-clicked again
    if not headless and port is None and lock_file.is_file():
        try:
            info = json.loads(lock_file.read_text(encoding="utf-8"))
            url = info.get("url", "")
            if url and _is_alive(url):
                exe = _find_browser_exe()
                if exe:
                    profile = DATA_DIR / "edge-profile"
                    subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1380,880"])
                else:
                    webbrowser.open(url)
                return
        except Exception:
            pass

    port = port or _pick_free_port()
    url = f"http://127.0.0.1:{port}"
    lock_file.write_text(json.dumps({"url": url, "port": port}), encoding="utf-8")

    app = create_app()

    def _launch_window():
        for _ in range(30):
            if _is_alive(url):
                break
            time.sleep(0.15)
        exe = _find_browser_exe()
        if exe:
            profile = DATA_DIR / "edge-profile"
            profile.mkdir(parents=True, exist_ok=True)
            proc = subprocess.Popen(
                [exe, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1380,880"],
            )
            proc.wait()
            # Keep background server running if any production is still active; otherwise clean exit
            queue = app["queue"]
            if not queue._active_tasks:
                os._exit(0)
        else:
            webbrowser.open(url)

    if not headless:
        threading.Thread(target=_launch_window, daemon=True).start()

    web.run_app(app, host="127.0.0.1", port=port, print=lambda *a: None)


if __name__ == "__main__":
    main()
