"""Execute Photoshop 2026 JSX export to produce real layered PSD, PNG, JPG, and delivery ZIP."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import time
import zipfile

from PIL import Image, ImageChops, ImageOps
import psutil

from .paths import PHOTOSHOP_JSX_PATH, photoshop_path


def _prepare_image_layer(layer: dict, target: Path, canvas_size: tuple[int, int]) -> dict:
    src = Path(layer["path"])
    if not src.is_file():
        raise FileNotFoundError(f"图层素材不存在：{src}")
    with Image.open(src) as opened:
        im = ImageOps.exif_transpose(opened).convert("RGBA")
    if layer.get("editable_kind") == "background" and im.size != canvas_size:
        im = ImageOps.fit(im, canvas_size, Image.Resampling.LANCZOS)
    elif layer.get("width") and layer.get("height") and (int(layer["width"]), int(layer["height"])) != im.size:
        im = im.resize((max(1, int(layer["width"])), max(1, int(layer["height"]))), Image.Resampling.LANCZOS)
    bounds = im.getchannel("A").getbbox()
    if not bounds:
        im.save(target)
        return {**layer, "file": target.as_posix()}
    cropped = im.crop(bounds)
    cropped.save(target)
    return {
        **layer,
        "file": target.as_posix(),
        "x": int(layer.get("x", 0)) + int(bounds[0]),
        "y": int(layer.get("y", 0)) + int(bounds[1]),
    }


def export_to_photoshop(
    *,
    layers: list[dict],
    width: int,
    height: int,
    dpi: int,
    output_dir: Path,
    progress_cb=None,
) -> dict:
    ps_exe = photoshop_path()
    if not ps_exe:
        raise RuntimeError("未找到本机 Photoshop，请确认已安装或设置 DESIGN_AGENT_PHOTOSHOP")

    output_dir.mkdir(parents=True, exist_ok=True)
    stage_dir = output_dir / "work"
    stage_dir.mkdir(exist_ok=True)

    if progress_cb:
        progress_cb("正在准备图层文件")
    prepared: list[dict] = []
    for idx, layer in enumerate(layers):
        if layer.get("type") == "text":
            prepared.append(dict(layer))
        else:
            prepared.append(_prepare_image_layer(layer, stage_dir / f"layer_{idx:03d}.png", (width, height)))

    if not any(l.get("visible", True) for l in prepared):
        raise ValueError("至少需要一个可见图层才能生成 PSD")

    job = {
        "width": int(width),
        "height": int(height),
        "dpi": int(dpi),
        "layers": prepared,
        "folder": output_dir.as_posix(),
    }
    template = PHOTOSHOP_JSX_PATH.read_text(encoding="utf-8-sig")
    jsx_path = stage_dir / "export.jsx"
    jsx_path.write_text("#target photoshop\nvar job = " + json.dumps(job, ensure_ascii=True) + ";\n" + template, encoding="utf-8")

    if progress_cb:
        progress_cb("正在调用 Photoshop 生成 PSD 与验证图层")

    cmd = [ps_exe, "-r", str(jsx_path)]
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    process = subprocess.Popen(cmd, cwd=Path(ps_exe).parent, startupinfo=startup)

    status_file = output_dir / "photoshop.txt"
    deadline = time.monotonic() + max(180, 90 + 7 * len(prepared))
    recovered_launch = False
    retry_at = time.monotonic() + 12

    while not status_file.exists() or not status_file.read_bytes().rstrip().endswith(b"END"):
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Photoshop 导出超时（退出码 {process.poll()}）")
        ps_running = any((p.info.get("name") or "").lower() == "photoshop.exe" for p in psutil.process_iter(("name",)))
        if not recovered_launch and time.monotonic() > retry_at and not ps_running and process.poll() is not None:
            os.startfile(cmd[0], "open", subprocess.list2cmdline(cmd[1:]), str(Path(cmd[0]).parent), 0)
            recovered_launch = True
        time.sleep(0.5)

    if process.poll() is None:
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass

    report = status_file.read_text(encoding="utf-8-sig")
    if not report.startswith("OK"):
        raise RuntimeError(f"Photoshop 导出失败：{report.strip()}")

    psd_file = output_dir / "design.psd"
    png_file = output_dir / "design.png"
    jpg_file = output_dir / "design.jpg"
    reopened_file = output_dir / "reopened.png"
    with psd_file.open("rb") as f:
        if f.read(4) != b"8BPS":
            raise RuntimeError("生成的 PSD 文件头校验失败")

    with Image.open(png_file) as p_im, Image.open(reopened_file) as r_im:
        if p_im.size != (width, height) or r_im.size != (width, height):
            raise RuntimeError("导出 PNG 尺寸与画布不一致")
        roundtrip_exact = ImageChops.difference(p_im.convert("RGB"), r_im.convert("RGB")).getbbox() is None

    zip_path = output_dir / "delivery.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as zf:
        for fname in ("design.psd", "design.png", "design.jpg", "photoshop.txt"):
            fpath = output_dir / fname
            if fpath.is_file():
                zf.write(fpath, fname)

    return {
        "psd_path": str(psd_file),
        "png_path": str(png_file),
        "jpg_path": str(jpg_file),
        "reopened_path": str(reopened_file),
        "zip_path": str(zip_path),
        "photoshop_report": report.strip(),
        "roundtrip_exact": roundtrip_exact,
    }
