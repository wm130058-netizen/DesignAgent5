"""Local MobileSAM ONNX Runtime region proposal & boxed segmentation (read-only weights)."""
from __future__ import annotations

from functools import lru_cache
import hashlib
from pathlib import Path
import threading

import cv2
import numpy as np

from .paths import MOBILESAM_DIR

WEIGHTS = {
    "mobile_sam_image_encoder.onnx": "580f5fb648ea1062c0aabc26217aed56921985f03f0cbbd852bba81d760cc749",
    "sam_mask_decoder_multi.onnx": "8976b90a87ba50a6a72217a5ff994f7d25ce16f2229fcc1ed259e1294c622ffe",
}

_lock = threading.Lock()
_frame_key: tuple[int, tuple[int, ...]] | None = None
_frame_embedding = None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


@lru_cache(maxsize=1)
def sessions():
    import onnxruntime

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 4
    options.inter_op_num_threads = 1
    loaded = []
    for name, expected in WEIGHTS.items():
        path = MOBILESAM_DIR / name
        if not path.is_file():
            raise FileNotFoundError(f"缺少 MobileSAM 权重文件：{path}")
        if _sha256(path) != expected:
            raise ValueError(f"MobileSAM 权重哈希校验失败：{name}")
        loaded.append(onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"]))
    return loaded


def _embedding(encoder, rgb: np.ndarray, resized: np.ndarray):
    global _frame_key, _frame_embedding
    key = (id(rgb), rgb.shape)
    with _lock:
        if key != _frame_key or _frame_embedding is None:
            _frame_embedding = encoder.run(None, {"input_image": resized.astype(np.float32)})[0]
            _frame_key = key
        return _frame_embedding


def proposals(rgb: np.ndarray, *, max_regions: int = 12):
    """Yield (boolean_mask, score) region proposals sorted by quality."""
    encoder, decoder = sessions()
    height, width = rgb.shape[:2]
    scale = 1024.0 / max(width, height)
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    resized = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA)
    embedding = _embedding(encoder, rgb, resized)
    inputs = {
        "image_embeddings": embedding,
        "point_labels": np.array([[1, -1]], dtype=np.float32),
        "mask_input": np.zeros((1, 1, 256, 256), dtype=np.float32),
        "has_mask_input": np.zeros(1, dtype=np.float32),
        "orig_im_size": np.array([h, w], dtype=np.float32),
    }
    candidates = []
    for y in np.linspace(0.07, 0.93, 7):
        for x in np.linspace(0.07, 0.93, 8):
            inputs["point_coords"] = np.array([[[x * w, y * h], [0, 0]]], dtype=np.float32)
            masks, scores = decoder.run(["masks", "iou_predictions"], inputs)
            for logits, score in zip(masks[0, 1:], scores[0, 1:]):
                if score < 0.76:
                    continue
                mask = logits > 0
                area = int(np.count_nonzero(mask))
                if not 0.003 * h * w <= area <= 0.48 * h * w:
                    continue
                stability = np.count_nonzero(logits > 1) / max(1, np.count_nonzero(logits > -1))
                if stability >= 0.80:
                    candidates.append((float(score) + float(stability) + min(0.16, 3.0 * area / (h * w)), area, mask))
    selected = []
    covered = np.zeros((h, w), dtype=bool)
    for score, area, mask in sorted(candidates, key=lambda v: v[0], reverse=True):
        overlap = int(np.count_nonzero(mask & covered))
        if overlap > 0.23 * area or np.count_nonzero(mask | covered) > 0.65 * h * w:
            continue
        selected.append((float(score), mask))
        covered |= mask
        if len(selected) >= max_regions:
            break
    for score, mask in selected:
        full = cv2.resize(mask.astype(np.uint8), (width, height), interpolation=cv2.INTER_NEAREST) > 0
        yield full, score


def boxed_mask(rgb: np.ndarray, bounds: tuple[int, int, int, int]) -> np.ndarray:
    encoder, decoder = sessions()
    height, width = rgb.shape[:2]
    x0, y0, x1, y1 = bounds
    scale = 1024.0 / max(width, height)
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    image = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA)
    embedding = _embedding(encoder, rgb, image)
    inputs = {
        "image_embeddings": embedding,
        "point_coords": np.array([[[x0 * w / width, y0 * h / height], [x1 * w / width, y1 * h / height]]], dtype=np.float32),
        "point_labels": np.array([[2, 3]], dtype=np.float32),
        "mask_input": np.zeros((1, 1, 256, 256), dtype=np.float32),
        "has_mask_input": np.zeros(1, dtype=np.float32),
        "orig_im_size": np.array([h, w], dtype=np.float32),
    }
    masks, scores = decoder.run(["masks", "iou_predictions"], inputs)
    box = np.zeros((h, w), dtype=bool)
    box[round(y0 * h / height):round(y1 * h / height), round(x0 * w / width):round(x1 * w / width)] = True
    candidates = []
    for logits, score in zip(masks[0], scores[0]):
        shape = logits > 0
        area = int(shape.sum())
        if area:
            overlap = int(np.count_nonzero(shape & box))
            rank = float(score) + 0.35 * overlap / max(1, int(box.sum())) - max(0.0, 1.0 - overlap / area) * 2.0
            candidates.append((rank, shape))
    if not candidates:
        return np.zeros((height, width), dtype=bool)
    shape = max(candidates, key=lambda item: item[0])[1] & box
    return cv2.resize(shape.astype(np.uint8), (width, height), interpolation=cv2.INTER_NEAREST) > 0
