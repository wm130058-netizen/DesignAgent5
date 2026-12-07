"""Semantic layer decomposition: OCR text (native vs artistic), MobileSAM objects, U2Net fallback, smart background repair."""
from __future__ import annotations

from functools import lru_cache
import io
import os
from pathlib import Path
import re
from time import perf_counter

import cv2
import numpy as np
from PIL import Image, ImageChops, ImageCms, ImageOps

from ..config import write_json_atomic
from .inpaint import smart_inpaint
from .mobilesam import boxed_mask, proposals
from .ocr import detect_text_lines
from .paths import U2NET_HOME_DIR


def load_reference_srgb(path: Path) -> Image.Image:
    with Image.open(path) as source:
        oriented = ImageOps.exif_transpose(source)
        rgba = oriented.convert("RGBA")
        icc = oriented.info.get("icc_profile")
        if icc:
            try:
                rgb = ImageCms.profileToProfile(
                    oriented,
                    ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                    ImageCms.createProfile("sRGB"),
                    outputMode="RGB",
                )
                rgba = Image.merge("RGBA", (*rgb.split(), rgba.getchannel("A")))
            except (OSError, ImageCms.PyCMSError):
                pass
        backdrop = Image.new("RGBA", rgba.size, "white")
        return Image.alpha_composite(backdrop, rgba).convert("RGB")


@lru_cache(maxsize=1)
def _u2net_session():
    os.environ.setdefault("U2NET_HOME", str(U2NET_HOME_DIR))
    os.environ.setdefault("OMP_NUM_THREADS", "4")
    from rembg import new_session

    return new_session("u2netp", providers=["CPUExecutionProvider"])


def _u2net_cutout_alpha(image: Image.Image) -> Image.Image:
    from rembg import remove

    rgba = image.convert("RGBA")
    matte = remove(rgba.convert("RGB"), session=_u2net_session(), only_mask=True).convert("L")
    matte = matte.point(lambda v: min(255, max(0, round((v - 18) * 255 / 222))))
    return ImageChops.multiply(rgba.getchannel("A"), matte)


def _classify_text_regions(image: Image.Image, brief: str, policy: str = "auto"):
    proxy = image.copy()
    proxy.thumbnail((2350, 2350))
    lines, trace = detect_text_lines(proxy, policy=policy)
    sx, sy = image.width / proxy.width, image.height / proxy.height
    height, width = image.height, image.width
    rgb = np.asarray(image)
    canonical = {"".join(ln.split()): ln.strip() for ln in (brief or "").splitlines() if ln.strip()}

    results = []
    for pos, line in enumerate(lines[:75]):
        text = str(line.get("text") or "").strip()
        if len("".join(text.split())) < 2:
            continue
        x0, y0 = round(line["x"] * sx), round(line["y"] * sy)
        w, h = round(line["width"] * sx), round(line["height"] * sy)
        if w < 8 or h < 6 or w * h > 0.25 * width * height:
            continue
        pad = min(10, max(2, round(h * 0.10)))
        left, top = max(0, x0 - pad), max(0, y0 - pad)
        right, bottom = min(width, x0 + w + pad), min(height, y0 + h + pad)
        patch = rgb[top:bottom, left:right]
        if not patch.size:
            continue

        edge = np.concatenate([patch[0], patch[-1], patch[:, 0], patch[:, -1]])
        bg_color = np.median(edge, axis=0)
        distance = np.linalg.norm(patch.astype(np.float32) - bg_color, axis=2)
        threshold = max(19.0, min(90.0, float(np.percentile(distance, 72))))
        nonbg = distance > threshold
        ink = np.median(patch[nonbg], axis=0) if nonbg.any() else (255.0 - bg_color)

        edge_distance = np.linalg.norm(edge.astype(np.float32) - bg_color, axis=1)
        flat_surround = float(np.percentile(edge_distance, 92)) <= 12.0
        glyphs = distance > max(5.0, float(np.percentile(edge_distance, 95)) + 3.0)
        glyph_ratio = float(np.mean(glyphs))
        is_plain_editable = flat_surround and (0.025 < glyph_ratio < 0.62) and (h <= 0.12 * height)

        mask = np.zeros((height, width), dtype=bool)
        if is_plain_editable:
            mask[top:bottom, left:right] = cv2.dilate(glyphs.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
        else:
            mask[top:bottom, left:right] = True

        key = "".join(text.split())
        content = canonical.get(key, re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text))
        hex_color = "".join(f"{max(0, min(255, int(c))):02x}" for c in ink)

        is_bold = glyph_ratio >= 0.21
        font_name = ("MicrosoftYaHei-Bold" if is_bold else "MicrosoftYaHei") if is_plain_editable else "KaiTi"
        kind = "native_text" if is_plain_editable else "art_text"
        native_layer = {
            "type": "text",
            "name": f"{content[:20]}" if is_plain_editable else f"文字参考 · {content[:18]}",
            "text": content,
            "x": x0,
            "y": y0 + h,
            "size": max(10, round(h * 1.04)) if is_plain_editable else max(10, round(h * 1.12)),
            "font": font_name,
            "color": hex_color,
            "text_box": [x0, y0, x0 + w, y0 + h],
            "group": "可编辑文字" if is_plain_editable else "文字备份参考",
            "visible": bool(is_plain_editable),
            "editable_native": bool(is_plain_editable),
        }
        record = {
            "text": content,
            "kind": kind,
            "bbox": [left, top, right, bottom],
            "color": hex_color,
            "editable_native": bool(is_plain_editable),
            "edit_note": "已重建为 Photoshop 原生可编辑文字" if is_plain_editable else "艺术字/复杂背景文字保留原貌，可直接移动/缩放，如需改字建议在原文字区遮盖或重新生图",
        }
        results.append((mask, record, native_layer))
    return results, trace


def _clean_flat_text_boxes(rgb: np.ndarray, text_boxes: list[tuple[int, int, int, int]]) -> np.ndarray:
    """Clean flat-surround native text at full native resolution so downscaled LaMa never smudges text halos."""
    out = rgb.copy()
    h_img, w_img = out.shape[:2]
    for left, top, right, bottom in text_boxes:
        left, top = max(0, int(left)), max(0, int(top))
        right, bottom = min(w_img, int(right)), min(h_img, int(bottom))
        if right <= left + 2 or bottom <= top + 2:
            continue
        # Sample 2px clean ring just outside the text box
        r_l, r_t = max(0, left - 2), max(0, top - 2)
        r_r, r_b = min(w_img, right + 2), min(h_img, bottom + 2)
        ring_samples = []
        if r_t < top:
            ring_samples.append(out[r_t:top, r_l:r_r].reshape(-1, 3))
        if bottom < r_b:
            ring_samples.append(out[bottom:r_b, r_l:r_r].reshape(-1, 3))
        if r_l < left:
            ring_samples.append(out[top:bottom, r_l:left].reshape(-1, 3))
        if right < r_r:
            ring_samples.append(out[top:bottom, right:r_r].reshape(-1, 3))
        if not ring_samples:
            continue
        border_px = np.concatenate(ring_samples, axis=0)
        fill_color = np.median(border_px, axis=0).astype(np.uint8)
        # Smooth row-by-row gradient when top & bottom borders are intact, blended with median
        bh, bw = bottom - top, right - left
        patch = np.broadcast_to(fill_color, (bh, bw, 3)).copy()
        if r_t < top and bottom < r_b:
            top_row = np.median(out[r_t:top, left:right], axis=0)
            bot_row = np.median(out[bottom:r_b, left:right], axis=0)
            t_vec = np.linspace(0.0, 1.0, bh, dtype=np.float32)[:, None, None]
            grad = (1.0 - t_vec) * top_row[None, :, :] + t_vec * bot_row[None, :, :]
            patch = np.clip(np.round(0.65 * grad + 0.35 * patch.astype(np.float32)), 0, 255).astype(np.uint8)
        out[top:bottom, left:right] = patch
    return out


def _classify_object_layer(mask: np.ndarray, width: int, height: int, index: int, brief: str, has_logo_hint: bool) -> tuple[str, str]:
    x, y, w, h = cv2.boundingRect(mask.astype(np.uint8))
    area_ratio = float(np.count_nonzero(mask)) / float(max(1, width * height))
    cx, cy = x + w / 2.0, y + h / 2.0
    is_top_corner = (cy < height * 0.28) and (cx < width * 0.35 or cx > width * 0.65)
    if (has_logo_hint or is_top_corner) and area_ratio < 0.045 and max(w, h) < min(width, height) * 0.32:
        return "品牌 Logo", f"Logo 标识 {index:02d}"
    if area_ratio >= 0.08:
        if any(k in (brief or "") for k in ("人", "婚", "模特", "新娘", "新郎", "老师", "学员")):
            return "主体与商品", f"核心人物主体 {index:02d}"
        return "主体与商品", f"核心商品主体 {index:02d}"
    return "装饰元素", f"独立元素 {index:02d}"


def decompose_image(
    source_image: Path,
    work_dir: Path,
    *,
    brief: str = "",
    clean_plate_path: Path | None = None,
    guides: list[dict] | None = None,
    progress_cb=None,
) -> dict:
    """Decompose an approved full design image into semantically grouped layers + background + diagnostics."""
    def emit(msg: str):
        if progress_cb:
            progress_cb(msg)

    t0 = perf_counter()
    work_dir.mkdir(parents=True, exist_ok=True)
    image = load_reference_srgb(source_image)
    width, height = image.size
    rgb = np.asarray(image)
    ref_path = work_dir / "reference-srgb.png"
    image.save(ref_path)

    emit("正在识别画面的文字与排版结构")
    text_items, ocr_trace = _classify_text_regions(image, brief, policy="auto")

    candidates: list[tuple[np.ndarray, dict]] = [(mask, info) for mask, info, _ in text_items]

    if guides:
        for item in guides:
            if item.get("kind") == "subject" and item.get("box"):
                m = boxed_mask(rgb, tuple(item["box"]))
                if m.any():
                    candidates.append((m, {"kind": "guided_subject", "name": item.get("name", "框选主体")}))

    emit("正在拆分商品、人物与装饰元素")
    try:
        sam_regions = list(proposals(rgb, max_regions=12))
    except Exception:
        sam_regions = []

    for idx, (mask, score) in enumerate(sam_regions, start=1):
        candidates.append((mask, {"kind": "sam_region", "score": round(float(score), 4), "index": idx}))

    # Ensure at least one primary foreground subject exists via U2Net fallback
    if not any(info["kind"] in ("sam_region", "guided_subject") for _, info in candidates):
        emit("正在补充识别前景主体")
        small = image.convert("RGBA")
        small.thumbnail((1400, 1400))
        alpha = np.asarray(_u2net_cutout_alpha(small).resize(image.size))
        subj = alpha > 120
        if 0.005 < float(np.mean(subj)) < 0.72:
            candidates.append((subj, {"kind": "salient_fallback", "index": 1}))

    # Deduplicate overlapping regions cleanly
    occupied = np.zeros((height, width), dtype=bool)
    regions: list[tuple[np.ndarray, dict]] = []
    for mask, info in candidates:
        rem = mask & ~occupied
        if int(np.count_nonzero(rem)) < 24:
            continue
        if info["kind"] == "sam_region" and int(rem.sum()) < int(mask.sum()) * 0.78:
            continue
        occupied |= rem
        regions.append((rem, info))

    emit("正在修复背景底板")
    clean_plate_rgb = np.asarray(load_reference_srgb(clean_plate_path)) if clean_plate_path and clean_plate_path.is_file() else None

    # Clean flat-surround native text at full resolution first; only pass non-native-text regions to LaMa
    native_boxes = [
        tuple(info["bbox"])
        for _, info in regions
        if info["kind"] == "native_text" and info.get("bbox")
    ]
    base_for_inpaint = _clean_flat_text_boxes(rgb, native_boxes) if native_boxes else rgb

    combined_occupied = np.zeros((height, width), dtype=bool)
    for m, info in regions:
        if info["kind"] == "native_text":
            continue
        combined_occupied |= m

    background_rgb, repair_method = smart_inpaint(base_for_inpaint, combined_occupied, clean_plate=clean_plate_rgb)
    if native_boxes and repair_method != "clean_plate":
        # Re-apply spotless native text fills in case nearby object inpainting bled into flat cards
        background_rgb = _clean_flat_text_boxes(background_rgb, native_boxes)
    bg_path = work_dir / "background.png"
    Image.fromarray(background_rgb).save(bg_path)

    layers: list[dict] = [
        {
            "id": "bg_base",
            "type": "image",
            "group": "背景",
            "name": "背景底板",
            "path": str(bg_path),
            "x": 0,
            "y": 0,
            "width": width,
            "height": height,
            "opacity": 100,
            "visible": True,
            "editable_kind": "background",
            "repair_method": repair_method,
        }
    ]

    has_logo_hint = any(k in (brief or "").casefold() for k in ("logo", "商标", "品牌", "店名"))
    obj_counter = 0
    art_counter = 0
    plain_text_layers: list[dict] = []
    backup_text_layers: list[dict] = []
    region_diagnostics: list[dict] = []

    for idx, (mask, info) in enumerate(regions, start=1):
        x, y, w, h = cv2.boundingRect(mask.astype(np.uint8))
        if w <= 1 or h <= 1:
            continue
        kind = info["kind"]
        if kind == "native_text":
            # Plain text glyphs were removed into background; editable native LayerKind.TEXT sits on top!
            region_diagnostics.append({**info, "bounds": [x, y, w, h], "pixels": int(np.count_nonzero(mask))})
            continue

        block = rgb[y:y + h, x:x + w]
        alpha = (mask[y:y + h, x:x + w].astype(np.uint8)) * 255
        layer_path = work_dir / f"layer_{idx:02d}.png"
        Image.fromarray(np.dstack((block, alpha))).save(layer_path)

        if kind == "art_text":
            art_counter += 1
            group = "艺术字（保留原貌）"
            name = f"艺术字 {art_counter:02d} · {info['text'][:16]}"
            editable_kind = "art_text_raster"
        else:
            obj_counter += 1
            group, name = _classify_object_layer(mask, width, height, obj_counter, brief, has_logo_hint)
            editable_kind = "object_raster"

        layers.append({
            "id": f"layer_{idx:02d}",
            "type": "image",
            "group": group,
            "name": name,
            "path": str(layer_path),
            "x": int(x),
            "y": int(y),
            "width": int(w),
            "height": int(h),
            "opacity": 100,
            "visible": True,
            "editable_kind": editable_kind,
            "edit_note": info.get("edit_note", ""),
        })
        region_diagnostics.append({
            **info,
            "layer_name": name,
            "group": group,
            "bounds": [int(x), int(y), int(w), int(h)],
            "pixels": int(np.count_nonzero(mask)),
        })

    for t_idx, (_, t_info, native_spec) in enumerate(text_items, start=1):
        spec = {**native_spec, "id": f"text_{t_idx:02d}"}
        if t_info["kind"] == "native_text":
            plain_text_layers.append(spec)
        else:
            backup_text_layers.append(spec)

    # Order bottom-to-top for Photoshop: background -> objects -> art text -> native editable text -> hidden backups -> locked ref
    layers.extend(plain_text_layers)
    layers.extend(backup_text_layers)
    layers.append({
        "id": "approved_ref",
        "type": "image",
        "group": "确认稿参考",
        "name": "完整确认稿参考（锁定隐藏）",
        "path": str(ref_path),
        "x": 0,
        "y": 0,
        "width": width,
        "height": height,
        "opacity": 100,
        "visible": False,
        "locked": True,
        "reference": True,
        "editable_kind": "reference",
    })

    diagnostics = {
        "width": width,
        "height": height,
        "repair_method": repair_method,
        "ocr": ocr_trace,
        "object_layers": obj_counter,
        "native_text_layers": len(plain_text_layers),
        "art_text_layers": art_counter,
        "duration_seconds": round(perf_counter() - t0, 2),
        "regions": region_diagnostics,
    }
    write_json_atomic(work_dir / "recipe.json", layers)
    write_json_atomic(work_dir / "regions.json", diagnostics)
    return {"layers": layers, "diagnostics": diagnostics, "reference_path": str(ref_path), "background_path": str(bg_path)}
