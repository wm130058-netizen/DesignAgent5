"""Read-only Codex CLI quota/rate-limit reader and local usage tracker."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import time

from .config import DATA_DIR, list_codex_models, load_settings, read_codex_default_model, write_json_atomic

USAGE_LOG_PATH = DATA_DIR / "codex_usage.json"


def _format_reset_label(resets_at: float | int | None, *, is_weekly: bool = False) -> str:
    if not resets_at:
        return ""
    now = time.time()
    if now >= float(resets_at):
        return "已重置"
    dt = datetime.fromtimestamp(float(resets_at))
    return dt.strftime("%m-%d %H:%M") if is_weekly else dt.strftime("%H:%M")


def _extract_window(block: dict | None, *, is_weekly: bool = False) -> dict | None:
    if not isinstance(block, dict) or "used_percent" not in block:
        return None
    used = max(0.0, min(100.0, float(block.get("used_percent") or 0.0)))
    if block.get("resets_at") and time.time() >= float(block["resets_at"]):
        used = 0.0
    return {
        "used_percent": round(used, 1),
        "remaining_percent": round(max(0.0, 100.0 - used), 1),
        "window_minutes": int(block.get("window_minutes") or (10080 if is_weekly else 300)),
        "resets_at": block.get("resets_at"),
        "reset_label": _format_reset_label(block.get("resets_at"), is_weekly=is_weekly),
    }


def _load_local_usage() -> dict:
    today = datetime.now().strftime("%Y-%m-%d")
    if USAGE_LOG_PATH.is_file():
        try:
            data = json.loads(USAGE_LOG_PATH.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict) and data.get("date") == today:
                return data
        except Exception:
            pass
    return {"date": today, "calls_today": 0, "tokens_today": 0, "last_call_at": ""}


def record_ai_usage(tokens: int = 0) -> dict:
    data = _load_local_usage()
    data["calls_today"] = int(data.get("calls_today", 0)) + 1
    data["tokens_today"] = int(data.get("tokens_today", 0)) + max(0, int(tokens))
    data["last_call_at"] = datetime.now().strftime("%H:%M:%S")
    try:
        write_json_atomic(USAGE_LOG_PATH, data)
    except Exception:
        pass
    return data


def read_codex_quota() -> dict:
    """Read latest Codex primary (5h) & secondary (7d) quota telemetry from local Codex session logs."""
    sessions_dir = Path.home() / ".codex" / "sessions"
    latest_rate_limits = None
    latest_ts = ""

    if sessions_dir.is_dir():
        try:
            files = sorted(sessions_dir.rglob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)[:12]
        except Exception:
            files = []
        for f in files:
            try:
                lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
            except Exception:
                continue
            for line in reversed(lines[-120:]):
                if "rate_limits" not in line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                rl = (obj.get("payload") or {}).get("rate_limits")
                if isinstance(rl, dict) and (rl.get("primary") or rl.get("secondary")):
                    latest_rate_limits = rl
                    latest_ts = str(obj.get("timestamp") or "")
                    break
            if latest_rate_limits:
                break

    primary = _extract_window((latest_rate_limits or {}).get("primary"), is_weekly=False)
    secondary = _extract_window((latest_rate_limits or {}).get("secondary"), is_weekly=True)
    local_usage = _load_local_usage()
    settings = load_settings()
    active_model = str(settings.get("codex_model") or read_codex_default_model())

    return {
        "available": bool(primary or secondary),
        "primary": primary,
        "secondary": secondary,
        "updated_at": latest_ts,
        "local_usage": local_usage,
        "active_model": active_model,
        "available_models": list_codex_models(),
        "reasoning_effort": settings.get("codex_reasoning_effort", "medium"),
        "psd_cost_note": "制作 PSD 全程本地运行，0 额度消耗",
    }
