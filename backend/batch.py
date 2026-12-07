"""Multi-image & 5-panel series production inside a single isolated task."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import shutil
from uuid import uuid4

from PIL import Image, ImageOps

from .engine.photoshop import export_to_photoshop
from .engine.qa import run_commercial_qa
from .engine.separator import decompose_image
from .storage import TaskStore, file_sha256


def register_series_drafts(store: TaskStore, task_id: str, image_paths: list[Path], *, titles: list[str] | None = None) -> list[dict]:
    """Register multiple full design images (e.g. 5-panel food set) inside one task with isolated subdirs."""
    tdir = store.task_dir(task_id)
    state = store.load(task_id)
    existing = list(state.get("series_items") or [])
    start_idx = len(existing) + 1
    new_items: list[dict] = []

    for offset, src in enumerate(image_paths):
        if not src.is_file():
            continue
        idx = start_idx + offset
        panel_id = f"panel_{idx:02d}_{uuid4().hex[:6]}"
        pdir = tdir / "series" / panel_id
        pdir.mkdir(parents=True, exist_ok=True)
        draft_target = pdir / f"original{src.suffix.lower()}"
        shutil.copy2(src, draft_target)

        with Image.open(draft_target) as im:
            oriented = ImageOps.exif_transpose(im)
            w, h = oriented.size
            thumb = oriented.convert("RGB")
            thumb.thumbnail((720, 720), Image.Resampling.LANCZOS)
            thumb_path = pdir / "thumb.jpg"
            thumb.save(thumb_path, format="JPEG", quality=88)

        title = (titles[offset] if titles and offset < len(titles) else "") or f"第 {idx} 张 · {src.stem[:18]}"
        new_items.append({
            "id": panel_id,
            "index": idx,
            "title": title,
            "width": w,
            "height": h,
            "draft_rel": draft_target.relative_to(tdir).as_posix(),
            "thumb_rel": thumb_path.relative_to(tdir).as_posix(),
            "sha256": file_sha256(draft_target),
            "approved": False,
            "status": "pending_approval",
            "layers": [],
            "deliverables": None,
            "qa": None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })

    if not new_items:
        raise ValueError("未检测到有效的系列图片")

    all_items = existing + new_items
    store.save(
        task_id,
        lambda s: {
            **s,
            "series_mode": True,
            "series_items": all_items,
            "stage": "draft_review",
            "progress_message": f"已导入 {len(all_items)} 张系列图，确认定稿后将逐张生成独立 PSD",
        },
    )
    store.append_message(
        task_id,
        "assistant",
        f"已将 **{len(new_items)} 张系列设计稿** 加入同一订单任务（共 {len(all_items)} 张）。每张图片会保持独立图层与独立交付文件，修改单张不会影响其余图片。\n\n请确认满意后点击「全部定稿并批量制作 PSD」。",
        card_type="series_review",
        card_data={"items": all_items},
    )
    return new_items


def approve_series_items(store: TaskStore, task_id: str, panel_ids: list[str] | None = None) -> list[dict]:
    state = store.load(task_id)
    items = list(state.get("series_items") or [])
    if not items:
        raise ValueError("当前任务中没有系列图")
    target_set = set(panel_ids) if panel_ids else {it["id"] for it in items}
    for it in items:
        if it["id"] in target_set:
            it["approved"] = True
            if it["status"] in ("pending_approval", "failed", "interrupted"):
                it["status"] = "approved"
    store.save(task_id, lambda s: {**s, "series_items": items})
    return items


def produce_single_panel(store: TaskStore, task_id: str, panel_id: str, *, force_rebuild: bool = False, progress_cb=None) -> dict:
    """Run real decomposition + Photoshop PSD + QA for one series panel without touching others."""
    tdir = store.task_dir(task_id)
    state = store.load(task_id)
    items = list(state.get("series_items") or [])
    idx = next((i for i, it in enumerate(items) if it["id"] == panel_id), None)
    if idx is None:
        raise ValueError(f"未找到系列图：{panel_id}")

    panel = dict(items[idx])
    if not panel.get("approved"):
        raise ValueError(f"「{panel['title']}」尚未确认定稿")

    # Skip if already produced cleanly and not forced
    existing_deliv = panel.get("deliverables") or {}
    if not force_rebuild and existing_deliv.get("psd_rel") and (tdir / existing_deliv["psd_rel"]).is_file() and (tdir / existing_deliv.get("png_rel", "")).is_file():
        return panel

    pdir = tdir / "series" / panel_id
    sep_dir = pdir / "split"
    out_dir = pdir / "output"
    draft_path = tdir / panel["draft_rel"]

    def _emit(msg: str):
        if progress_cb:
            progress_cb(f"[{panel['index']}/{len(items)}] {panel['title']}：{msg}")

    panel["status"] = "producing"
    items[idx] = panel
    store.save(task_id, lambda s: {**s, "series_items": items})

    # If panel already has edited layers and force_rebuild=True, reuse them; else decompose
    if force_rebuild and panel.get("layers"):
        layers = panel["layers"]
        diagnostics = panel.get("diagnostics") or {}
        ref_path = sep_dir / "reference-srgb.png"
        if not ref_path.is_file():
            ref_path = draft_path
    else:
        sep = decompose_image(draft_path, sep_dir, brief=f"{state.get('brief', '')}\n{panel['title']}", progress_cb=_emit)
        layers = sep["layers"]
        diagnostics = sep["diagnostics"]
        ref_path = Path(sep["reference_path"])

    export_res = export_to_photoshop(
        layers=layers,
        width=int(panel["width"]),
        height=int(panel["height"]),
        dpi=int(state.get("dpi") or 300),
        output_dir=out_dir,
        progress_cb=_emit,
    )
    qa = run_commercial_qa(
        reference_path=ref_path,
        reopened_path=Path(export_res["reopened_path"]),
        psd_path=Path(export_res["psd_path"]),
        layers=layers,
        diagnostics=diagnostics,
        output_dir=out_dir,
    )

    deliverables = {
        "psd_rel": Path(export_res["psd_path"]).relative_to(tdir).as_posix(),
        "png_rel": Path(export_res["png_path"]).relative_to(tdir).as_posix(),
        "jpg_rel": Path(export_res["jpg_path"]).relative_to(tdir).as_posix(),
        "zip_rel": Path(export_res["zip_path"]).relative_to(tdir).as_posix(),
        "compare_rel": Path(qa["visual_compare_path"]).relative_to(tdir).as_posix(),
        "move_preview_rel": Path(qa["move_preview_path"]).relative_to(tdir).as_posix(),
        "folder_rel": out_dir.relative_to(tdir).as_posix(),
    }

    # Update ONLY this panel inside state
    def _apply_panel(cur: dict) -> dict:
        cur_items = list(cur.get("series_items") or [])
        for k, it in enumerate(cur_items):
            if it["id"] == panel_id:
                cur_items[k] = {
                    **it,
                    "status": "completed",
                    "layers": layers,
                    "diagnostics": diagnostics,
                    "deliverables": deliverables,
                    "qa": qa,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
                break
        cur["series_items"] = cur_items
        return cur

    updated = store.save(task_id, _apply_panel)
    return next(it for it in updated["series_items"] if it["id"] == panel_id)


def edit_series_panel_layer(store: TaskStore, task_id: str, panel_id: str, instruction: str) -> dict:
    """Modify a single panel's layers without affecting any other panel in the series."""
    from .canvas import parse_nl_command

    state = store.load(task_id)
    items = list(state.get("series_items") or [])
    idx = next((i for i, it in enumerate(items) if it["id"] == panel_id), None)
    if idx is None:
        raise ValueError("未找到指定系列图片")
    panel = dict(items[idx])
    layers = [dict(l) for l in (panel.get("layers") or [])]
    if not layers:
        raise ValueError("该图尚未完成拆层，请先生成 PSD 后再编辑图层")

    # Pick primary foreground or text layer
    target_idx = next((i for i in range(len(layers) - 1, -1, -1) if not layers[i].get("reference") and layers[i].get("editable_kind") != "background"), 0)
    layer = layers[target_idx]
    parsed = parse_nl_command(instruction, layer)
    act = parsed["action"]
    if act == "move":
        layer["x"] = int(layer.get("x", 0)) + parsed["dx"]
        layer["y"] = int(layer.get("y", 0)) + parsed["dy"]
    elif act == "scale":
        f = parsed["factor"]
        if layer.get("type") == "text":
            layer["size"] = max(10, round(int(layer.get("size", 28)) * f))
        else:
            layer["width"] = max(16, round(int(layer.get("width", 200)) * f))
            layer["height"] = max(16, round(int(layer.get("height", 200)) * f))
    elif act == "opacity":
        layer["opacity"] = parsed["opacity"]
    elif act == "visibility":
        layer["visible"] = parsed["visible"]
    elif act == "set_text":
        t_idx = next((i for i, l in enumerate(layers) if l.get("type") == "text" and l.get("visible", True)), target_idx)
        layer = layers[t_idx]
        target_idx = t_idx
        layer["text"] = parsed["text"]
    else:
        raise ValueError("该指令需要重新绘制画面，不支持仅改单层")

    layers[target_idx] = layer
    panel["layers"] = layers
    panel["updated_at"] = datetime.now(timezone.utc).isoformat()
    items[idx] = panel
    store.save(task_id, lambda s: {**s, "series_items": items})
    return produce_single_panel(store, task_id, panel_id, force_rebuild=True)
