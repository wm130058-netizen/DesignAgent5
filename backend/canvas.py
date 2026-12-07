"""Interactive layer canvas: natural-language layer editing, live PNG preview, version snapshots, and Photoshop re-export."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .storage import TaskStore


def _load_font(size: int):
    for p in (
        "C:/Windows/Fonts/msyhbd.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ):
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, max(8, int(size)))
            except Exception:
                continue
    return ImageFont.load_default()


def render_canvas_preview(layers: list[dict], width: int, height: int, out_path: Path) -> Path:
    """Composite current canvas layers into a crisp preview PNG."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Image.new("RGBA", (max(64, int(width)), max(64, int(height))), (255, 255, 255, 255))
    draw = ImageDraw.Draw(canvas)

    for layer in layers:
        if layer.get("visible") is False or layer.get("reference"):
            continue
        opacity = max(0, min(100, int(layer.get("opacity", 100))))
        if opacity <= 0:
            continue
        if layer.get("type") == "text":
            text = str(layer.get("text") or "")
            if not text:
                continue
            font = _load_font(int(layer.get("size", 28)))
            color_hex = str(layer.get("color") or "1D1D1F").lstrip("#")
            if len(color_hex) != 6:
                color_hex = "1D1D1F"
            r, g, b = int(color_hex[0:2], 16), int(color_hex[2:4], 16), int(color_hex[4:6], 16)
            alpha = round(255 * opacity / 100)
            tx = int(layer.get("x", 0))
            ty = int(layer.get("y", 40)) - int(layer.get("size", 28))
            draw.text((tx, max(0, ty)), text, font=font, fill=(r, g, b, alpha))
        else:
            src_path = Path(str(layer.get("path") or ""))
            if not src_path.is_file():
                continue
            with Image.open(src_path) as opened:
                im = ImageOps.exif_transpose(opened).convert("RGBA")
            lw = int(layer.get("width") or im.width)
            lh = int(layer.get("height") or im.height)
            if layer.get("editable_kind") == "background" and (lw, lh) != (width, height):
                im = ImageOps.fit(im, (width, height), Image.Resampling.LANCZOS)
            elif (lw, lh) != im.size and lw > 0 and lh > 0:
                im = im.resize((lw, lh), Image.Resampling.LANCZOS)
            if opacity < 100:
                a = im.getchannel("A").point(lambda v: round(v * opacity / 100))
                im.putalpha(a)
            canvas.paste(im, (int(layer.get("x", 0)), int(layer.get("y", 0))), im)

    canvas.convert("RGB").save(out_path, format="PNG")
    return out_path


def parse_nl_command(instruction: str, selected_layer: dict | None = None) -> dict:
    """Parse Chinese/English natural-language edit instruction into structured canvas command."""
    text = (instruction or "").strip()
    target_name = (selected_layer or {}).get("name", "当前图层")

    px_match = re.search(r"(\d+)\s*(?:px|像素)?", text)
    step = int(px_match.group(1)) if px_match else 40
    if any(k in text for k in ("向左", "左移", "往左", "move left")):
        return {"action": "move", "dx": -step, "dy": 0, "summary": f"已将「{target_name}」向左移动 {step}px"}
    if any(k in text for k in ("向右", "右移", "往右", "move right")):
        return {"action": "move", "dx": step, "dy": 0, "summary": f"已将「{target_name}」向右移动 {step}px"}
    if any(k in text for k in ("向上", "上移", "往上", "move up")):
        return {"action": "move", "dx": 0, "dy": -step, "summary": f"已将「{target_name}」向上移动 {step}px"}
    if any(k in text for k in ("向下", "下移", "往下", "move down")):
        return {"action": "move", "dx": 0, "dy": step, "summary": f"已将「{target_name}」向下移动 {step}px"}

    pct_match = re.search(r"(\d+)\s*%", text)
    pct = int(pct_match.group(1)) if pct_match else 15
    if any(k in text for k in ("放大", "变大", "大一点", "大一些", "enlarge", "scale up")):
        factor = round(1.0 + pct / 100.0, 3)
        return {"action": "scale", "factor": factor, "summary": f"已将「{target_name}」放大 {pct}%"}
    if any(k in text for k in ("缩小", "变小", "小一点", "小一些", "shrink", "scale down")):
        factor = round(max(0.15, 1.0 - pct / 100.0), 3)
        return {"action": "scale", "factor": factor, "summary": f"已将「{target_name}」缩小 {pct}%"}

    if any(k in text for k in ("透明", "淡一点", "浅一点", "opacity")):
        val = int(pct_match.group(1)) if pct_match else 75
        val = max(5, min(100, val))
        return {"action": "opacity", "opacity": val, "summary": f"已将「{target_name}」不透明度调整为 {val}%"}

    if any(k in text for k in ("隐藏", "删除", "去掉", "移除", "hide", "delete", "remove")):
        return {"action": "visibility", "visible": False, "summary": f"已隐藏「{target_name}」"}
    if any(k in text for k in ("显示", "恢复显示", "show")):
        return {"action": "visibility", "visible": True, "summary": f"已显示「{target_name}」"}

    quote_match = re.search(r"[「『\"“](.+?)[」』\"”]", text)
    if quote_match and any(k in text for k in ("文案", "文字", "标题", "改为", "改成", "替换")):
        new_text = quote_match.group(1).strip()
        return {"action": "set_text", "text": new_text, "summary": f"已将「{target_name}」文字修改为「{new_text}」"}

    if selected_layer and selected_layer.get("type") == "text":
        after_match = re.search(r"(?:改为|改成|换成|替换为)\s*(.+)$", text)
        if after_match:
            new_text = after_match.group(1).strip().strip("「」『』\"“”")
            if new_text:
                return {"action": "set_text", "text": new_text, "summary": f"已将「{target_name}」文字修改为「{new_text}」"}

    return {"action": "creative_revision", "instruction": text, "summary": f"该需求涉及整体视觉重绘，已为您更新设计修改提示词：{text}"}


def init_canvas_from_draft(store: TaskStore, task_id: str, draft_path: Path, width: int, height: int) -> dict:
    """Initialize canvas preview for a newly imported design draft before full decomposition."""
    tdir = store.task_dir(task_id)
    preview_file = tdir / "production" / f"canvas_preview_{uuid4().hex[:6]}.png"
    layers = [
        {
            "id": "draft_composite",
            "type": "image",
            "group": "设计稿预览",
            "name": "当前设计稿",
            "path": str(draft_path),
            "x": 0,
            "y": 0,
            "width": int(width),
            "height": int(height),
            "opacity": 100,
            "visible": True,
            "editable_kind": "draft",
        }
    ]
    render_canvas_preview(layers, width, height, preview_file)
    preview_rel = preview_file.relative_to(tdir).as_posix()

    def _apply(state: dict) -> dict:
        canvas = state.get("canvas") or {}
        versions = list(canvas.get("versions") or [])
        versions.append({
            "id": f"cv_{len(versions) + 1:03d}",
            "label": "导入设计稿",
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "layers": layers,
            "preview_rel": preview_rel,
        })
        state["canvas"] = {
            "width": int(width),
            "height": int(height),
            "layers": layers,
            "versions": versions[-20:],
            "preview_rel": preview_rel,
        }
        return state

    return store.save(task_id, _apply)


def sync_canvas_layers(store: TaskStore, task_id: str, layers: list[dict], width: int, height: int, *, label: str = "自动拆层结果") -> dict:
    """Sync decomposed production layers into the interactive canvas with version snapshot."""
    tdir = store.task_dir(task_id)
    preview_file = tdir / "production" / f"canvas_preview_{uuid4().hex[:6]}.png"
    render_canvas_preview(layers, width, height, preview_file)
    preview_rel = preview_file.relative_to(tdir).as_posix()

    def _apply(state: dict) -> dict:
        canvas = state.get("canvas") or {}
        versions = list(canvas.get("versions") or [])
        versions.append({
            "id": f"cv_{len(versions) + 1:03d}",
            "label": label,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "layers": json.loads(json.dumps(layers)),
            "preview_rel": preview_rel,
        })
        state["canvas"] = {
            "width": int(width),
            "height": int(height),
            "layers": layers,
            "versions": versions[-20:],
            "preview_rel": preview_rel,
        }
        return state

    return store.save(task_id, _apply)


def apply_canvas_edit(
    store: TaskStore,
    task_id: str,
    *,
    layer_id: str | None = None,
    instruction: str = "",
    direct_patch: dict | None = None,
) -> dict:
    """Apply either a direct drag/property patch or a natural-language instruction to a canvas layer."""
    tdir = store.task_dir(task_id)
    state = store.load(task_id)
    canvas = dict(state.get("canvas") or {})
    layers = [dict(l) for l in (canvas.get("layers") or [])]
    if not layers:
        raise ValueError("当前画布暂无图层，请先导入设计稿")

    target_idx = None
    if layer_id:
        for i, l in enumerate(layers):
            if l.get("id") == layer_id:
                target_idx = i
                break
    if target_idx is None:
        # Pick top-most editable non-reference, non-background layer when omitted
        for i in range(len(layers) - 1, -1, -1):
            if not layers[i].get("reference") and layers[i].get("editable_kind") != "background":
                target_idx = i
                break
        if target_idx is None:
            target_idx = 0

    layer = layers[target_idx]
    summary = f"已更新「{layer.get('name', '图层')}」"

    if direct_patch:
        for k in ("x", "y", "width", "height", "opacity", "visible", "text", "size", "color"):
            if k in direct_patch:
                layer[k] = direct_patch[k]
    elif instruction:
        parsed = parse_nl_command(instruction, layer)
        act = parsed["action"]
        summary = parsed["summary"]
        if act == "creative_revision":
            return {"needs_creative_revision": True, "summary": summary, "instruction": instruction}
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
            if layer.get("type") != "text":
                # Find any editable text layer automatically
                text_idx = next((idx for idx, l in enumerate(layers) if l.get("type") == "text" and l.get("visible", True)), None)
                if text_idx is not None:
                    layer = layers[text_idx]
                    target_idx = text_idx
                    summary = f"已将「{layer.get('name', '文字')}」修改为「{parsed['text']}」"
            layer["text"] = parsed["text"]
            layer["name"] = parsed["text"][:20]

    layers[target_idx] = layer
    preview_file = tdir / "production" / f"canvas_preview_{uuid4().hex[:6]}.png"
    render_canvas_preview(layers, int(canvas.get("width", state["width"])), int(canvas.get("height", state["height"])), preview_file)
    preview_rel = preview_file.relative_to(tdir).as_posix()

    def _apply(cur: dict) -> dict:
        c = dict(cur.get("canvas") or {})
        versions = list(c.get("versions") or [])
        versions.append({
            "id": f"cv_{len(versions) + 1:03d}",
            "label": summary[:36],
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "layers": json.loads(json.dumps(layers)),
            "preview_rel": preview_rel,
        })
        c["layers"] = layers
        c["versions"] = versions[-20:]
        c["preview_rel"] = preview_rel
        cur["canvas"] = c
        return cur

    updated = store.save(task_id, _apply)
    return {"needs_creative_revision": False, "summary": summary, "canvas": updated["canvas"]}


def restore_canvas_version(store: TaskStore, task_id: str, version_id: str) -> dict:
    state = store.load(task_id)
    canvas = dict(state.get("canvas") or {})
    match = next((v for v in (canvas.get("versions") or []) if v["id"] == version_id), None)
    if not match:
        raise ValueError("未找到对应的画布历史版本")
    layers = json.loads(json.dumps(match["layers"]))
    tdir = store.task_dir(task_id)
    preview_file = tdir / "production" / f"canvas_preview_{uuid4().hex[:6]}.png"
    render_canvas_preview(layers, int(canvas.get("width", state["width"])), int(canvas.get("height", state["height"])), preview_file)
    preview_rel = preview_file.relative_to(tdir).as_posix()

    def _apply(cur: dict) -> dict:
        c = dict(cur.get("canvas") or {})
        c["layers"] = layers
        c["preview_rel"] = preview_rel
        cur["canvas"] = c
        return cur

    return store.save(task_id, _apply)["canvas"]
