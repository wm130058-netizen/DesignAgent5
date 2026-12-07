"""Shared path helpers for local engine."""
from pathlib import Path
from ..config import (
    LAMA_ONNX_PATH,
    LAMA_SHA256,
    MOBILESAM_DIR,
    PADDLE_CACHE,
    PADDLE_PROBE,
    PADDLE_PYTHON,
    U2NET_HOME_DIR,
    photoshop_path,
)

ENGINE_DIR = Path(__file__).resolve().parent
OCR_PS1_PATH = ENGINE_DIR / "ocr.ps1"
PHOTOSHOP_JSX_PATH = ENGINE_DIR / "photoshop.jsx"

__all__ = [
    "ENGINE_DIR",
    "LAMA_ONNX_PATH",
    "LAMA_SHA256",
    "MOBILESAM_DIR",
    "OCR_PS1_PATH",
    "PADDLE_CACHE",
    "PADDLE_PROBE",
    "PADDLE_PYTHON",
    "PHOTOSHOP_JSX_PATH",
    "U2NET_HOME_DIR",
    "photoshop_path",
]
