"""Smart background repair: clean plate -> smooth surface -> LaMa ONNX -> OpenCV NS proxy."""
from __future__ import annotations

from functools import lru_cache
import hashlib
from pathlib import Path

import cv2
import numpy as np

from .paths import LAMA_ONNX_PATH, LAMA_SHA256


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


@lru_cache(maxsize=1)
def lama_session(path_str: str):
    import onnxruntime as ort

    p = Path(path_str)
    if not p.is_file():
        raise FileNotFoundError(f"未找到 LaMa 模型: {p}")
    if _sha256(p) != LAMA_SHA256:
        raise ValueError("LaMa ONNX 模型哈希校验不一致")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 4
    return ort.InferenceSession(str(p), opts, providers=["CPUExecutionProvider"])


def masked_result(rgb: np.ndarray, candidate: np.ndarray, mask: np.ndarray) -> np.ndarray:
    output = rgb.copy()
    output[mask] = candidate[mask]
    return output


def smooth_surface(rgb: np.ndarray, occupied: np.ndarray) -> np.ndarray:
    """Fit a quadratic surface if unoccupied background is smooth/uniform."""
    h, w = occupied.shape
    stride = max(1, max(h, w) // 240)
    ys, xs = np.mgrid[0:h:stride, 0:w:stride]
    safe = ~cv2.dilate(occupied.astype(np.uint8), np.ones((17, 17), np.uint8))[::stride, ::stride].astype(bool)
    samples = rgb[::stride, ::stride][safe]
    if len(samples) < 40:
        raise ValueError("可采样的背景区域不足")
    bucket = np.round(samples.astype(np.float32) / 12.0).astype(np.uint8)
    unique, counts = np.unique(bucket, axis=0, return_counts=True)
    base = unique[np.argmax(counts)].astype(np.float32) * 12.0
    good = np.linalg.norm(samples.astype(np.float32) - base, axis=1) < 24.0
    if np.count_nonzero(good) < max(40, len(samples) * 0.48):
        raise ValueError("背景纹理较丰富，不使用平滑拟合")
    x, y = xs[safe][good] / w, ys[safe][good] / h
    a = np.column_stack((np.ones(len(x)), x, y, x * x, y * y, x * y))
    coefficients = np.linalg.lstsq(a, samples[good], rcond=None)[0]
    result = rgb.copy()
    for y0 in range(0, h, 256):
        rows = occupied[y0:y0 + 256]
        yy, xx = np.nonzero(rows)
        if not len(yy):
            continue
        xv, yv = xx / w, (y0 + yy) / h
        values = np.column_stack((np.ones(len(xv)), xv, yv, xv * xv, yv * yv, xv * yv)) @ coefficients
        result[y0 + yy, xx] = np.clip(np.round(values), 0, 255).astype(np.uint8)
    return result


def lama_repair(rgb: np.ndarray, mask: np.ndarray) -> np.ndarray:
    if not mask.any() or mask.all():
        raise ValueError("LaMa 需要有效遮挡区与可见背景上下文")
    session = lama_session(str(LAMA_ONNX_PATH.resolve()))
    image_input, mask_input = session.get_inputs()
    height, width = mask.shape
    scale = min(1.0, 768.0 / max(height, width))
    static_h, static_w = image_input.shape[-2:]
    static = isinstance(static_h, int) and isinstance(static_w, int)
    if static:
        scale = min(1.0, static_h / height, static_w / width)
    sw, sh = max(8, round(width * scale)), max(8, round(height * scale))
    source = cv2.resize(rgb, (sw, sh), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    coverage = cv2.resize(mask.astype(np.float32), (sw, sh), interpolation=cv2.INTER_AREA)
    hole = cv2.dilate((coverage > 0).astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13)))
    source[hole != 0] = 0
    pad_y, pad_x = (static_h - sh, static_w - sw) if static else ((-sh) % 8, (-sw) % 8)
    source = np.pad(source, ((0, pad_y), (0, pad_x), (0, 0)), mode="reflect")
    hole = np.pad(hole, ((0, pad_y), (0, pad_x)), mode="reflect")
    output = session.run(
        None,
        {
            image_input.name: source.transpose(2, 0, 1)[None],
            mask_input.name: hole[None, None].astype(np.float32),
        },
    )[0]
    generated = np.asarray(output[0]).transpose(1, 2, 0)[:sh, :sw]
    if generated.max() <= 1.5:
        generated = generated * 255.0
    generated = cv2.resize(generated.clip(0, 255).astype(np.uint8), (width, height), interpolation=cv2.INTER_CUBIC)
    return masked_result(rgb, generated, mask)


def inpaint_proxy(rgb: np.ndarray, occupied: np.ndarray) -> np.ndarray:
    h, w = occupied.shape
    shrink = min(1.0, 1050.0 / max(h, w))
    size = max(1, round(shrink * w)), max(1, round(shrink * h))
    known = (~occupied).astype(np.float32)
    coverage = cv2.resize(known, size, interpolation=cv2.INTER_AREA)
    samples = cv2.resize(rgb.astype(np.float32) * known[..., None], size, interpolation=cv2.INTER_AREA)
    reliable = coverage >= 1.0 - 1e-5
    if not reliable.any():
        return np.broadcast_to(np.median(rgb[~occupied], axis=0).astype(np.uint8), rgb.shape).copy()
    work = np.rint(samples / np.maximum(coverage[..., None], 1e-6)).astype(np.uint8)
    repaired = cv2.inpaint(work, (~reliable).astype(np.uint8), 5, cv2.INPAINT_NS)
    if size != (w, h):
        repaired = cv2.resize(repaired, (w, h), interpolation=cv2.INTER_LINEAR)
    return masked_result(rgb, repaired, occupied)


def smart_inpaint(rgb: np.ndarray, occupied: np.ndarray, *, clean_plate: np.ndarray | None = None) -> tuple[np.ndarray, str]:
    """Automatically choose the cleanest available background repair strategy."""
    if not occupied.any() or occupied.all():
        return rgb.copy(), "none"
    if clean_plate is not None and clean_plate.shape == rgb.shape:
        delta = np.max(np.abs(rgb[~occupied].astype(np.int16) - clean_plate[~occupied]), axis=1)
        if np.mean(delta <= 8) >= 0.55:
            return masked_result(rgb, clean_plate, occupied), "clean_plate"
    if LAMA_ONNX_PATH.is_file():
        try:
            return lama_repair(rgb, occupied), "lama"
        except Exception:
            pass
    try:
        return smooth_surface(rgb, occupied), "smooth"
    except Exception:
        pass
    return inpaint_proxy(rgb, occupied), "opencv_inpaint"
