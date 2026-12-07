"""Windows OCR + optional PP-OCRv5 auto-routing."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile

from PIL import Image

from .paths import OCR_PS1_PATH, PADDLE_CACHE, PADDLE_PROBE, PADDLE_PYTHON

MODELS = ("PP-OCRv5_mobile_rec", "PP-OCRv5_mobile_det")


def recognize_windows_ocr(image: Image.Image) -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="da5-ocr-") as tmp:
        path = Path(tmp) / "ocr.png"
        image.convert("RGB").save(path)
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(OCR_PS1_PATH),
                "-ImagePath",
                str(path),
            ],
            encoding="utf-8",
            capture_output=True,
            timeout=35,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"Windows OCR exit {result.returncode}")
    payload = json.loads(result.stdout or "{}")
    return list(payload.get("lines") or [])


def detect_text_lines(image: Image.Image, policy: str = "auto") -> tuple[list[dict], dict]:
    """Run Windows OCR and automatically escalate to PP-OCRv5 if dense text or requested."""
    try:
        windows = recognize_windows_ocr(image)
    except Exception as exc:
        windows = []
        win_err = str(exc)
    else:
        win_err = ""

    trace = {"policy": policy, "used": "windows-ocr", "windows_lines": len(windows)}
    if win_err:
        trace["windows_error"] = win_err

    if policy == "windows" or (policy == "auto" and len(windows) >= 2 and len(windows) < 35 and not win_err):
        return windows, trace

    if any(not (PADDLE_CACHE / "official_models" / m / "inference.pdiparams").is_file() for m in MODELS) or not PADDLE_PYTHON.is_file() or not PADDLE_PROBE.is_file():
        trace["fallback"] = "PP-OCRv5 环境或权重未就绪，使用 Windows OCR"
        return windows, trace

    env = {
        **os.environ,
        "PADDLE_PDX_CACHE_HOME": str(PADDLE_CACHE),
        "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": "True",
    }
    try:
        with tempfile.TemporaryDirectory(prefix="da5-ppocr-") as tmp:
            folder = Path(tmp)
            patch = folder / "approved-copy.png"
            image.convert("RGB").save(patch)
            completed = subprocess.run(
                [str(PADDLE_PYTHON), str(PADDLE_PROBE), tmp, str(patch)],
                env=env,
                capture_output=True,
                timeout=225,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if completed.returncode:
                raise RuntimeError(f"PP-OCRv5 退出码 {completed.returncode}")
            evidence = json.loads((folder / "approved-copy-paddle.json").read_text(encoding="utf-8"))
        w, h = evidence["size"]
        sx, sy = image.width / w, image.height / h
        rows = [
            {
                "text": item["text"],
                "x": item["x"] * sx,
                "y": item["y"] * sy,
                "width": item["width"] * sx,
                "height": item["height"] * sy,
            }
            for item in evidence.get("lines", [])
            if item.get("confidence", 0) >= 0.78
        ]
        if not rows:
            raise ValueError("PP-OCRv5 未检出高置信度文本")
        trace.update(used="pp-ocrv5-mobile", recorded_lines=len(rows), inference_seconds=evidence.get("seconds"))
        return rows, trace
    except Exception as exc:
        trace["fallback"] = str(exc)
        return windows, trace
