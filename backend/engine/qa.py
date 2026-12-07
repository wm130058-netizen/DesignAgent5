"""Real commercial PSD quality assurance: editability audit, layer-move seam test, honest limitations."""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

from ..config import write_json_atomic


def _qa_font(size: int = 14):
    for p in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/arial.ttf"):
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default()


def run_commercial_qa(
    *,
    reference_path: Path,
    reopened_path: Path,
    psd_path: Path,
    layers: list[dict],
    diagnostics: dict,
    output_dir: Path,
) -> dict:
    """Verify visual fidelity, real layer independence, move-layer background quality, and editable text."""
    from psd_tools import PSDImage

    output_dir.mkdir(parents=True, exist_ok=True)
    with Image.open(reference_path) as ref_im, Image.open(reopened_path) as psd_im:
        ref_rgb = ref_im.convert("RGB")
        psd_rgb = psd_im.convert("RGB")
        if ref_rgb.size != psd_rgb.size:
            raise ValueError("PSD 重开渲染尺寸与确认稿不一致")

        delta = ImageChops.difference(ref_rgb, psd_rgb)
        arr = np.asarray(delta, dtype=np.float32)
        mean_abs_diff = float(arr.mean())
        similarity_pct = round(max(0.0, 100.0 * (1.0 - mean_abs_diff / 255.0)), 2)

        # Save side-by-side visual comparison
        views = [ImageOps.contain(im, (900, 820)) for im in (ref_rgb, psd_rgb, delta)]
        comp = Image.new("RGB", (sum(v.width for v in views), 34 + max(v.height for v in views)), "#1C1C1E")
        draw = ImageDraw.Draw(comp)
        x = 0
        for label, v in zip(("Confirmed Original", "Photoshop PSD Reopened", "Pixel Difference"), views):
            draw.text((x + 12, 9), label, fill="#FFFFFF")
            comp.paste(v, (x, 34))
            x += v.width
        compare_path = output_dir / "visual-compare.jpg"
        comp.save(compare_path, quality=92)

    # Inspect actual PSD layers via psd-tools (never trust recipe blindly)
    psd = PSDImage.open(psd_path)
    psd_leaves = [l for l in psd.descendants() if not l.is_group()]
    visible_raster_objs = [l for l in layers if l.get("type") == "image" and l.get("visible", True) and l.get("editable_kind") != "background"]
    native_text_layers = [l for l in layers if l.get("type") == "text" and l.get("visible", True)]
    art_text_layers = [l for l in layers if l.get("editable_kind") == "art_text_raster"]

    # Layer movement simulation: composite shifted foreground (+36px, +24px) onto repaired background
    bg_layer = next((l for l in layers if l.get("editable_kind") == "background"), None)
    seam_score = 100.0
    move_preview_path = output_dir / "move-test-preview.jpg"
    if bg_layer:
        with Image.open(bg_layer["path"]) as bg_im:
            bg_canvas = bg_im.convert("RGBA")
            moved_canvas = bg_canvas.copy()
            bg_arr = np.asarray(bg_canvas.convert("RGB"), dtype=np.float32)
            seam_deltas = []
            for obj in visible_raster_objs[:6]:
                with Image.open(obj["path"]) as obj_im:
                    rgba = obj_im.convert("RGBA")
                    ox, oy = int(obj.get("x", 0)), int(obj.get("y", 0))
                    moved_canvas.paste(rgba, (ox + 36, oy + 24), rgba)
                    # Measure smoothness across exposed original mask edge
                    alpha_np = np.asarray(rgba.getchannel("A")) > 30
                    if alpha_np.any():
                        full_mask = np.zeros(bg_arr.shape[:2], dtype=np.uint8)
                        h_o, w_o = alpha_np.shape
                        y1, x1 = min(bg_arr.shape[0], oy + h_o), min(bg_arr.shape[1], ox + w_o)
                        full_mask[max(0, oy):y1, max(0, ox):x1] = alpha_np[: max(0, y1 - max(0, oy)), : max(0, x1 - max(0, ox))].astype(np.uint8)
                        inner = cv2.dilate(full_mask, np.ones((5, 5), np.uint8)) > 0
                        outer = (cv2.dilate(full_mask, np.ones((15, 15), np.uint8)) > 0) & ~inner
                        if inner.any() and outer.any():
                            seam_deltas.append(float(np.linalg.norm(bg_arr[inner].mean(axis=0) - bg_arr[outer].mean(axis=0))))
            if seam_deltas:
                avg_seam = float(np.mean(seam_deltas))
                seam_score = round(max(40.0, 100.0 - avg_seam * 0.7), 1)
            moved_canvas.convert("RGB").save(move_preview_path, quality=92)

    # Region sheet
    cell_w, cell_h = 240, 200
    vis_imgs = [l for l in layers if l.get("type") == "image" and l.get("visible", True)]
    sheet = Image.new("RGB", (4 * cell_w, max(1, (len(vis_imgs) + 3) // 4) * cell_h), "#2C2C2E")
    sdraw = ImageDraw.Draw(sheet)
    sfont = _qa_font(13)
    for i, l in enumerate(vis_imgs):
        cx, cy = (i % 4) * cell_w, (i // 4) * cell_h
        with Image.open(l["path"]) as src:
            thumb = ImageOps.contain(src.convert("RGBA"), (cell_w - 14, cell_h - 32))
            sheet.paste(thumb, (cx + 7, cy + 26), thumb)
        sdraw.text((cx + 8, cy + 6), f"{i + 1:02d} {l['name'][:14]}", font=sfont, fill="#FFFFFF")
    sheet_path = output_dir / "region-inspection.jpg"
    sheet.save(sheet_path, quality=90)

    # Local defect audit: check background cleanliness under native text + local tile / text-box fidelity
    defects: list[dict] = []
    defect_boxes: list[tuple[int, int, int, int, str]] = []
    worst_local_mae = 0.0

    with Image.open(reference_path) as ref_im2, Image.open(reopened_path) as psd_im2:
        ref_arr = np.asarray(ref_im2.convert("RGB"), dtype=np.float32)
        psd_arr = np.asarray(psd_im2.convert("RGB"), dtype=np.float32)

    bg_arr_full = None
    if bg_layer and Path(bg_layer["path"]).is_file():
        with Image.open(bg_layer["path"]) as bg_im2:
            bg_arr_full = np.asarray(bg_im2.convert("RGB"), dtype=np.float32)

    h_img, w_img = ref_arr.shape[:2]
    for reg in diagnostics.get("regions") or []:
        bbox = reg.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        x0, y0, x1, y1 = [int(v) for v in bbox]
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(w_img, x1), min(h_img, y1)
        if x1 <= x0 + 2 or y1 <= y0 + 2:
            continue
        label = str(reg.get("text") or reg.get("layer_name") or "文字区域")[:18]

        # 1) Check if background behind native text still has dark/blurry glyph residue
        if reg.get("kind") == "native_text" and bg_arr_full is not None:
            r_l, r_t = max(0, x0 - 2), max(0, y0 - 2)
            r_r, r_b = min(w_img, x1 + 2), min(h_img, y1 + 2)
            ring = []
            if r_t < y0:
                ring.append(bg_arr_full[r_t:y0, r_l:r_r].reshape(-1, 3))
            if y1 < r_b:
                ring.append(bg_arr_full[y1:r_b, r_l:r_r].reshape(-1, 3))
            if ring:
                border_med = np.median(np.concatenate(ring, axis=0), axis=0)
                inner_delta = np.linalg.norm(bg_arr_full[y0:y1, x0:x1] - border_med, axis=2)
                p95_res = float(np.percentile(inner_delta, 95))
                if p95_res > 20.0:
                    msg = f"文字「{label}」下方底板修补仍有残影/模糊（边缘色差 {p95_res:.1f}）"
                    defects.append({"kind": "text_bg_residue", "label": label, "score": round(p95_res, 1), "message": msg})
                    defect_boxes.append((x0, y0, x1, y1, msg))

        # 2) Check severe local visual mismatch (e.g. missing/wrongly placed/clipped text)
        local_diff = np.abs(ref_arr[y0:y1, x0:x1] - psd_arr[y0:y1, x0:x1])
        local_mae = float(local_diff.mean())
        worst_local_mae = max(worst_local_mae, local_mae)
        if local_mae > 75.0:
            msg = f"区域「{label}」重开后与原稿差异显著（局部误差 {local_mae:.1f}），建议在 Photoshop 中核对字体/位置"
            defects.append({"kind": "local_mismatch", "label": label, "score": round(local_mae, 1), "message": msg})
            defect_boxes.append((x0, y0, x1, y1, msg))

    defect_map_path = output_dir / "qa-defects.jpg"
    if defect_boxes:
        with Image.open(reopened_path) as base_d:
            d_img = base_d.convert("RGB")
            ddraw = ImageDraw.Draw(d_img)
            for bx0, by0, bx1, by1, _ in defect_boxes:
                ddraw.rectangle([max(0, bx0 - 2), max(0, by0 - 2), min(w_img - 1, bx1 + 2), min(h_img - 1, by1 + 2)], outline="#FF3B30", width=3)
            d_img.save(defect_map_path, quality=90)

    warnings: list[str] = []
    if len(visible_raster_objs) == 0:
        warnings.append("未分离出独立的前景对象图层，移动前景元素能力受限。")
    if len(native_text_layers) == 0:
        warnings.append("画面文字多为复杂背景或艺术字样式，已保留高保真像素图层，暂未生成直接可见的原生文字层（可在隐藏的「文字备份参考」组中核对）。")
    if art_text_layers:
        warnings.append(f"其中 {len(art_text_layers)} 处艺术字保留了原貌像素层，支持移动/缩放，如需修改文字内容建议更换文字或重新生图。")
    if seam_score < 78.0:
        warnings.append("部分主体移开后背景纹理过渡存在轻微痕迹，如客户需要大范围挪动主体建议在 Photoshop 中局部修补。")
    if similarity_pct < 92.0:
        warnings.append(f"重建原生文字字体与原图艺术排版存在细节差异（整体像素相似度 {similarity_pct}%），已保留隐藏参考原稿供对照。")
    for d_item in defects[:6]:
        warnings.append(d_item["message"])

    status = "passed" if not warnings else "passed_with_notes"
    if len(psd_leaves) <= 1 or len(defects) >= 3:
        status = "needs_review"
    if len(psd_leaves) <= 1:
        warnings.insert(0, "PSD 仅含单一图层，未达到独立可编辑标准。")

    report = {
        "status": status,
        "similarity_pct": similarity_pct,
        "worst_local_mae": round(worst_local_mae, 2),
        "seam_score": seam_score,
        "total_psd_layers": len(psd_leaves),
        "background_layers": 1 if bg_layer else 0,
        "object_layers": len(visible_raster_objs),
        "native_editable_texts": [l["text"] for l in native_text_layers],
        "art_text_layers": [l["name"] for l in art_text_layers],
        "repair_method": diagnostics.get("repair_method", "inpaint"),
        "defects": defects,
        "warnings": warnings,
        "summary": "PSD 已通过图层独立性与局部清晰度自动检查，可直接在 Photoshop 中移动主体与修改原生文字。"
        if not warnings
        else ("自动质检发现局部残影或文字差异，建议先检查下方标注区域后再交付。" if status == "needs_review" else "PSD 已生成并可在 Photoshop 中打开编辑，请留意下方说明的局部编辑限制。"),
        "visual_compare_path": str(compare_path),
        "move_preview_path": str(move_preview_path),
        "region_sheet_path": str(sheet_path),
        "defect_map_path": str(defect_map_path) if defect_boxes else "",
    }
    write_json_atomic(output_dir / "qa_report.json", report)
    return report
