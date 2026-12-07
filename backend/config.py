"""Application paths, external read-only engine paths, settings, and secret protection."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from time import sleep
import winreg

APP_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = APP_ROOT / "data"
TASKS_DIR = DATA_DIR / "tasks"
LOGS_DIR = DATA_DIR / "logs"
SETTINGS_PATH = DATA_DIR / "settings.json"
ASSETS_DIR = APP_ROOT / "assets"
FRONTEND_DIR = APP_ROOT / "frontend"
DELIVERIES_DIR = APP_ROOT / "交付成品"

# Optional model & engine paths: check env vars first, then <APP_ROOT>/models, then local machine paths if present
def _resolve_path(env_key: str, *candidates: Path) -> Path:
    env_val = os.environ.get(env_key, "").strip()
    if env_val:
        return Path(env_val)
    for cand in candidates:
        if cand.exists():
            return cand
    return candidates[0]


LOCAL_MODELS_DIR = APP_ROOT / "models"
LEGACY_V3_ROOT = _resolve_path("DESIGN_AGENT_LEGACY_V3", LOCAL_MODELS_DIR, Path(r"D:\111\design agent"))
LEGACY_LAB_ROOT = _resolve_path("DESIGN_AGENT_LEGACY_LAB", LOCAL_MODELS_DIR, Path(r"D:\DesignAgentLab33"))

MOBILESAM_DIR = _resolve_path(
    "DESIGN_AGENT_MOBILESAM_DIR",
    LOCAL_MODELS_DIR / "mobilesam",
    LEGACY_V3_ROOT / "models" / "mobilesam",
)
U2NET_HOME_DIR = _resolve_path(
    "DESIGN_AGENT_U2NET_DIR",
    LOCAL_MODELS_DIR,
    LEGACY_V3_ROOT / "models",
)
LAMA_ONNX_PATH = _resolve_path(
    "DESIGN_AGENT_LAMA_MODEL",
    LOCAL_MODELS_DIR / "lama_fp32.onnx",
    LEGACY_LAB_ROOT / "lama_fp32.onnx",
)
LAMA_SHA256 = "1faef5301d78db7dda502fe59966957ec4b79dd64e16f03ed96913c7a4eb68d6"
PADDLE_PYTHON = _resolve_path(
    "DESIGN_AGENT_PADDLE_PYTHON",
    APP_ROOT / "ocr-venv" / "Scripts" / "python.exe",
    LEGACY_LAB_ROOT / "ocr-venv" / "Scripts" / "python.exe",
)
PADDLE_CACHE = _resolve_path(
    "DESIGN_AGENT_PADDLE_CACHE",
    LOCAL_MODELS_DIR / "paddle-cache",
    LEGACY_LAB_ROOT / "paddle-cache",
)
PADDLE_PROBE = _resolve_path(
    "DESIGN_AGENT_PADDLE_PROBE",
    APP_ROOT / "backend" / "engine" / "paddle_probe.py",
    LEGACY_V3_ROOT / "examples" / "v33_paddle_probe.py",
)
QWEN_MODELS_DIR = _resolve_path(
    "DESIGN_AGENT_QWEN_DIR",
    LOCAL_MODELS_DIR / "v12-qwen",
    LEGACY_V3_ROOT / "models" / "v12-qwen",
)

SECRET_PATTERNS = (
    re.compile(r"(sk-[A-Za-z0-9_\-]{12,})"),
    re.compile(r"(AIza[0-9A-Za-z\-_]{20,})"),
    re.compile(r"(?i)(api[_-]?key|token|secret|authorization)\s*[:=]\s*['\"]?([A-Za-z0-9_\-\.]{10,})['\"]?"),
)

DEFAULT_SETTINGS = {
    "cloud_ai": {
        "enabled": False,
        "provider_name": "OpenAI Compatible",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o",
        "api_key_dpapi": "",
        "authorized_at": "",
        "allow_images_by_default": False,
    },
    "use_codex_brain": True,
    "codex_model": "gpt-6.2-astra",
    "codex_reasoning_effort": "medium",
    "experimental_qwen": False,
    "show_advanced_logs": False,
    "default_dpi": 300,
    "max_parallel_tasks": 2,
}


def ensure_dirs() -> None:
    for d in (DATA_DIR, TASKS_DIR, LOGS_DIR, ASSETS_DIR, DELIVERIES_DIR):
        d.mkdir(parents=True, exist_ok=True)


def write_json_atomic(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        json.dump(value, out, ensure_ascii=False, indent=2)
    try:
        for delay in (0.02, 0.05, 0.1, 0.2, 0.4):
            try:
                tmp.replace(path)
                return
            except OSError as exc:
                if getattr(exc, "winerror", None) not in {5, 32, 33}:
                    raise
                sleep(delay)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def redact_secrets(text: str) -> str:
    """Strip any API keys/tokens before persisting logs or QA reports."""
    out = str(text or "")
    for pat in SECRET_PATTERNS:
        out = pat.sub("[REDACTED_SECRET]", out)
    return out


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def dpapi_protect(plaintext: str) -> str:
    """Encrypt an API key using Windows DPAPI (CurrentUser scope)."""
    if not plaintext:
        return ""
    raw = plaintext.encode("utf-8")
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
        in_blob = _DATA_BLOB(len(raw), buf)
        out_blob = _DATA_BLOB()
        if not crypt32.CryptProtectData(ctypes.byref(in_blob), "DesignAgent5", None, None, None, 0, ctypes.byref(out_blob)):
            raise OSError("CryptProtectData failed")
        try:
            encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return "obf:" + base64.b64encode(raw).decode("ascii")


def dpapi_unprotect(cipher: str) -> str:
    """Decrypt a DPAPI-protected API key."""
    if not cipher:
        return ""
    if cipher.startswith("obf:"):
        return base64.b64decode(cipher[4:].encode("ascii")).decode("utf-8", errors="ignore")
    if cipher.startswith("dpapi:"):
        raw = base64.b64decode(cipher[6:].encode("ascii"))
        try:
            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32
            buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
            in_blob = _DATA_BLOB(len(raw), buf)
            out_blob = _DATA_BLOB()
            if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)):
                return ""
            try:
                plain = ctypes.string_at(out_blob.pbData, out_blob.cbData)
                return plain.decode("utf-8", errors="ignore")
            finally:
                kernel32.LocalFree(out_blob.pbData)
        except Exception:
            return ""
    return ""


def load_settings() -> dict:
    ensure_dirs()
    if not SETTINGS_PATH.is_file():
        return json.loads(json.dumps(DEFAULT_SETTINGS))
    try:
        loaded = json.loads(SETTINGS_PATH.read_text(encoding="utf-8-sig"))
    except Exception:
        return json.loads(json.dumps(DEFAULT_SETTINGS))
    merged = json.loads(json.dumps(DEFAULT_SETTINGS))
    if isinstance(loaded, dict):
        for k, v in loaded.items():
            if k == "cloud_ai" and isinstance(v, dict):
                merged["cloud_ai"].update(v)
            else:
                merged[k] = v
    return merged


def save_settings(patch: dict) -> dict:
    current = load_settings()
    if "cloud_ai" in patch and isinstance(patch["cloud_ai"], dict):
        ca = dict(current["cloud_ai"])
        incoming = patch["cloud_ai"]
        for k in ("enabled", "provider_name", "base_url", "model", "authorized_at", "allow_images_by_default"):
            if k in incoming:
                ca[k] = incoming[k]
        if incoming.get("clear_api_key"):
            ca["api_key_dpapi"] = ""
        elif incoming.get("api_key"):
            ca["api_key_dpapi"] = dpapi_protect(str(incoming["api_key"]).strip())
        current["cloud_ai"] = ca
    for k in ("use_codex_brain", "codex_model", "codex_reasoning_effort", "experimental_qwen", "show_advanced_logs", "default_dpi", "max_parallel_tasks"):
        if k in patch:
            if k == "codex_reasoning_effort" and patch[k] not in ("low", "medium", "high"):
                continue
            if k == "codex_model":
                val = str(patch[k] or "").strip()
                if not val:
                    continue
                current[k] = val
                continue
            current[k] = patch[k]
    write_json_atomic(SETTINGS_PATH, current)
    return public_settings(current)


def public_settings(settings: dict | None = None) -> dict:
    s = settings or load_settings()
    out = json.loads(json.dumps(s))
    key = dpapi_unprotect(out["cloud_ai"].pop("api_key_dpapi", ""))
    out["cloud_ai"]["has_api_key"] = bool(key)
    out["cloud_ai"]["api_key_masked"] = (key[:4] + "****" + key[-4:]) if len(key) >= 10 else ("已配置" if key else "")
    out["environment"] = detect_environment()
    return out


def photoshop_path() -> str | None:
    candidates = [
        os.environ.get("DESIGN_AGENT_PHOTOSHOP"),
        *map(str, Path(os.environ.get("ProgramFiles", r"C:\Program Files")).glob("Adobe/Adobe Photoshop */Photoshop.exe")),
        *map(str, Path(r"D:\Apps\PS").glob("Adobe Photoshop */Photoshop.exe")),
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return str(c)
    return None


def codex_path() -> str | None:
    configured = os.environ.get("DESIGN_AGENT_CODEX")
    installed = shutil.which("codex.exe") or shutil.which("codex")
    bundled = Path.home() / ".codex" / ".sandbox-bin" / "codex.exe"
    for c in (configured, installed, str(bundled)):
        if c and Path(c).is_file():
            return str(c)
    return None


def codex_logged_in() -> bool:
    return (Path.home() / ".codex" / "auth.json").is_file()


def read_codex_default_model() -> str:
    cfg = Path.home() / ".codex" / "config.toml"
    if cfg.is_file():
        try:
            text = cfg.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r'^\s*model\s*=\s*"([^"]+)"', text, flags=re.MULTILINE)
            if m:
                return m.group(1).strip()
        except Exception:
            pass
    return "gpt-6.2-astra"


def list_codex_models() -> list[dict]:
    """Return curated Codex models available for art direction & visual review."""
    curated = [
        {"slug": "gpt-6.2-astra", "label": "GPT-6.2-Astra · 视觉总监旗舰"},
        {"slug": "gpt-6.1-terra", "label": "GPT-6.1-Terra · 看图审稿专精"},
        {"slug": "gpt-6.2-sol", "label": "GPT-6.2-Sol · 均衡高效"},
        {"slug": "gpt-6-luna", "label": "GPT-6-Luna · 省额度轻量"},
    ]
    cache = Path.home() / ".codex" / "models_cache.json"
    if cache.is_file():
        try:
            data = json.loads(cache.read_text(encoding="utf-8", errors="ignore"))
            available = {m.get("slug") for m in data.get("models", []) if m.get("slug")}
            filtered = [m for m in curated if m["slug"] in available]
            if filtered:
                return filtered
        except Exception:
            pass
    return curated


def windows_proxy_env() -> dict[str, str]:
    """Read active Windows Internet proxy settings so Codex CLI connects reliably."""
    env = dict(os.environ)
    if env.get("HTTPS_PROXY") or env.get("https_proxy"):
        return env
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
            if int(enabled) == 1 and server:
                proxy_url = str(server).strip()
                if "=" in proxy_url:
                    # e.g. http=127.0.0.1:10808;https=127.0.0.1:10808
                    parts = dict(item.split("=", 1) for item in proxy_url.split(";") if "=" in item)
                    proxy_url = parts.get("https") or parts.get("http") or next(iter(parts.values()), "")
                if proxy_url and not proxy_url.startswith(("http://", "https://", "socks")):
                    proxy_url = "http://" + proxy_url
                if proxy_url:
                    env["HTTP_PROXY"] = proxy_url
                    env["HTTPS_PROXY"] = proxy_url
                    env["ALL_PROXY"] = proxy_url
    except OSError:
        pass
    return env


def detect_environment() -> dict:
    ps = photoshop_path()
    cx = codex_path()
    return {
        "photoshop_ready": bool(ps),
        "photoshop_path": ps or "",
        "codex_ready": bool(cx and codex_logged_in()),
        "codex_path": cx or "",
        "codex_model": read_codex_default_model(),
        "mobilesam_ready": (MOBILESAM_DIR / "mobile_sam_image_encoder.onnx").is_file()
        and (MOBILESAM_DIR / "sam_mask_decoder_multi.onnx").is_file(),
        "lama_ready": LAMA_ONNX_PATH.is_file(),
        "ppocr_ready": PADDLE_PYTHON.is_file() and PADDLE_PROBE.is_file(),
        "u2net_ready": (U2NET_HOME_DIR / "models" / "u2netp" / "u2netp.onnx").is_file(),
    }
