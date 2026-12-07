"""Unified file intake, safe ZIP unpack, thumbnails, metadata extraction, confidentiality check, and true Windows clipboard capture."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import tempfile
from uuid import uuid4
import xml.etree.ElementTree as ET
import zipfile

from PIL import Image, ImageGrab, ImageOps

from .storage import TaskStore

IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
DESIGN_SOURCES = {".psd", ".ai"}
DOCUMENTS = {".md", ".txt", ".pdf", ".doc", ".docx"}
SUPPORTED = IMAGES | DESIGN_SOURCES | DOCUMENTS
MAX_SIZE = 512 * 1024 * 1024
MAX_ZIP_ENTRIES = 2000
BLOCKED_EXECUTABLES = {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi", ".scr", ".com", ".dll"}

SENSITIVE_KEYWORDS = (
    "身份证", "护照", "合同", "协议", "保密", "机密", "绝密", "内部资料",
    "未公开", "私人", "隐私", "银行卡", "营业执照", "nda", "confidential",
    "secret", "private", "contract", "idcard", "passport",
)
PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
IDCARD_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)")


def human_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def safe_unpack_zip(zip_path: Path, dest_dir: Path) -> list[Path]:
    """Unpack ZIP safely: reject path traversal, symlinks, >2000 entries, >512 MiB, and never extract executables."""
    with zipfile.ZipFile(zip_path) as zf:
        entries = zf.infolist()
        if len(entries) > MAX_ZIP_ENTRIES:
            raise ValueError(f"ZIP 文件数量超过 {MAX_ZIP_ENTRIES} 项限制")
        total_size = sum(max(0, e.file_size) for e in entries)
        if total_size > MAX_SIZE:
            raise ValueError("ZIP 解压后总大小超过 512 MB 限制")

        valid: list[tuple[zipfile.ZipInfo, list[str]]] = []
        seen: set[str] = set()
        for entry in entries:
            norm = entry.filename.replace("\\", "/").rstrip("/")
            if not norm:
                continue
            parts = norm.split("/")
            wp = PureWindowsPath(norm)
            if (
                wp.drive
                or wp.root
                or any(
                    not p or p in {".", ".."} or p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved() or any(ord(c) < 32 or c in '<>:"|?*' for c in p)
                    for p in parts
                )
                or stat.S_ISLNK(entry.external_attr >> 16)
            ):
                raise ValueError(f"检测到不安全的压缩包路径：{entry.filename}")
            if norm.casefold() in seen:
                raise ValueError(f"压缩包内存在重复路径：{norm}")
            seen.add(norm.casefold())
            if entry.is_dir():
                continue
            ext = wp.suffix.lower()
            if ext in BLOCKED_EXECUTABLES:
                continue
            if ext in SUPPORTED:
                valid.append((entry, parts))

        if not valid:
            raise ValueError("ZIP 中没有可识别的图片或设计文档素材")

        dest_dir.parent.mkdir(parents=True, exist_ok=True)
        extracted: list[Path] = []
        with tempfile.TemporaryDirectory(dir=dest_dir.parent) as tmp:
            stage = Path(tmp) / "unpacked"
            stage.mkdir()
            for entry, parts in valid:
                target = stage.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(entry) as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
            stage.rename(dest_dir)
        for p in sorted(dest_dir.rglob("*")):
            if p.is_file():
                extracted.append(p)
        return extracted


def _extract_docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as zf:
            if "word/document.xml" not in zf.namelist():
                return ""
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        return "\n".join(el.text for el in root.iter() if el.tag.endswith("}t") and el.text).strip()
    except Exception:
        return ""


def _extract_pdf_text(path: Path) -> str:
    try:
        import fitz

        with fitz.open(path) as doc:
            return "\n".join(page.get_text("text") for page in list(doc)[:20]).strip()
    except Exception:
        return ""


def _inspect_psd(path: Path, thumb_path: Path) -> dict:
    info = {"format": "PSD", "editable": True, "layers": [], "width": 0, "height": 0, "has_thumb": False}
    try:
        from psd_tools import PSDImage

        psd = PSDImage.open(path)
        info["width"] = int(psd.width)
        info["height"] = int(psd.height)
        info["layers"] = [
            {
                "name": layer.name,
                "kind": str(getattr(layer, "kind", "pixel")),
                "visible": bool(layer.visible),
            }
            for layer in list(psd.descendants())[:80]
        ]
        comp = psd.composite()
        if comp:
            comp_rgb = comp.convert("RGB")
            comp_rgb.thumbnail((420, 420), Image.Resampling.LANCZOS)
            comp_rgb.save(thumb_path, format="JPEG", quality=86)
            info["has_thumb"] = True
    except Exception as exc:
        info["note"] = f"PSD 原文件已保存（预览解析提示：{exc}）"
    return info


def _detect_sensitivity(name: str, text: str) -> list[str]:
    reasons = []
    hay = f"{name}\n{text}".casefold()
    for kw in SENSITIVE_KEYWORDS:
        if kw in hay:
            reasons.append(f"包含敏感关键词「{kw}」")
    if text:
        if PHONE_RE.search(text):
            reasons.append("检测到疑似手机号")
        if IDCARD_RE.search(text):
            reasons.append("检测到疑似身份证号")
    return reasons


def infer_asset_role(name: str, *, requested_role: str = "") -> str:
    if requested_role and requested_role != "自动识别":
        return requested_role
    low = name.casefold()
    if any(k in low for k in ("logo", "商标", "标识", "徽标")):
        return "品牌Logo"
    if any(k in low for k in ("参考", "风格", "ref", "mood", "inspiration")):
        return "风格参考"
    if any(k in low for k in ("成稿", "完整稿", "定稿", "final", "draft", "poster")):
        return "设计稿"
    if any(k in low for k in ("底板", "clean", "plate")):
        return "干净底板"
    return "客户素材"


def _make_image_thumbnail(src: Path, thumb_path: Path) -> tuple[int, int]:
    with Image.open(src) as im:
        oriented = ImageOps.exif_transpose(im)
        w, h = oriented.size
        thumb = oriented.convert("RGBA")
        thumb.thumbnail((420, 420), Image.Resampling.LANCZOS)
        bg = Image.new("RGBA", thumb.size, (245, 245, 247, 255))
        bg.paste(thumb, (0, 0), thumb)
        bg.convert("RGB").save(thumb_path, format="JPEG", quality=86)
        return w, h


def _register_file(tdir: Path, item: Path, role: str, *, source_archive: str = "") -> dict:
    ext = item.suffix.lower()
    rel = item.relative_to(tdir).as_posix()
    size_bytes = item.stat().st_size
    att_id = uuid4().hex[:10]
    thumb_path = tdir / "assets" / "_thumbs" / f"{att_id}.jpg"
    thumb_rel = ""
    width = 0
    height = 0
    extracted_text = ""
    psd_info = None
    capability_note = ""
    previewable = False
    editable = False

    if ext in IMAGES:
        width, height = _make_image_thumbnail(item, thumb_path)
        thumb_rel = thumb_path.relative_to(tdir).as_posix()
        previewable = True
        editable = True
    elif ext == ".psd":
        psd_info = _inspect_psd(item, thumb_path)
        width, height = psd_info.get("width", 0), psd_info.get("height", 0)
        if psd_info.get("has_thumb"):
            thumb_rel = thumb_path.relative_to(tdir).as_posix()
            previewable = True
        editable = True
        capability_note = psd_info.get("note") or f"已识别 PSD（{len(psd_info.get('layers', []))} 个图层）"
    elif ext == ".ai":
        capability_note = "已保存 AI 源文件（暂不支持直接拆层，建议导出 PDF/PNG 或在 Illustrator 中打开）"
    elif ext in {".txt", ".md"}:
        raw = item.read_bytes()[:32768]
        try:
            extracted_text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            extracted_text = raw.decode("gb18030", errors="replace")
        previewable = True
    elif ext == ".docx":
        extracted_text = _extract_docx_text(item)[:32768]
        previewable = bool(extracted_text)
    elif ext == ".pdf":
        extracted_text = _extract_pdf_text(item)[:32768]
        previewable = True
    elif ext == ".doc":
        capability_note = "旧版 .doc 文件已保存原件（暂无法直接解析正文，建议另存为 .docx 或 .pdf）"

    reasons = _detect_sensitivity(item.name, extracted_text)
    return {
        "id": att_id,
        "name": item.name,
        "rel_path": rel,
        "thumb_rel": thumb_rel,
        "ext": ext,
        "bytes": size_bytes,
        "size_label": human_size(size_bytes),
        "width": width,
        "height": height,
        "role": infer_asset_role(item.name, requested_role=role),
        "source_archive": source_archive,
        "previewable": previewable,
        "editable": editable,
        "extracted_text": extracted_text[:4000],
        "psd_info": psd_info,
        "capability_note": capability_note,
        "sensitive": bool(reasons),
        "sensitivity_reasons": reasons,
        "added_at": datetime.now().isoformat(timespec="seconds"),
    }


def ingest_paths(store: TaskStore, task_id: str, paths: list[str | Path], *, role: str = "") -> list[dict]:
    """Ingest local files or ZIP archives into a task, tagging archive origin and skipping exact duplicates."""
    tdir = store.task_dir(task_id)
    existing_state = store.load(task_id)
    seen_sigs = {(a.get("name"), int(a.get("bytes") or 0)) for a in (existing_state.get("attachments") or [])}
    new_records: list[dict] = []

    for raw in paths:
        src = Path(raw)
        if not src.is_file():
            continue
        ext = src.suffix.lower()
        dest_dir = tdir / "assets" / uuid4().hex[:8]
        if ext == ".zip":
            extracted = safe_unpack_zip(src, dest_dir)
            for item in extracted:
                sig = (item.name, item.stat().st_size)
                if sig in seen_sigs:
                    item.unlink(missing_ok=True)
                    continue
                seen_sigs.add(sig)
                new_records.append(_register_file(tdir, item, role, source_archive=src.name))
        elif ext in SUPPORTED and src.stat().st_size <= MAX_SIZE:
            sig = (src.name, src.stat().st_size)
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)
            dest_dir.mkdir(parents=True, exist_ok=True)
            target = dest_dir / src.name
            shutil.copy2(src, target)
            new_records.append(_register_file(tdir, target, role))
        else:
            raise ValueError(f"暂不支持该文件格式或文件超过 512 MB：{src.name}")

    if new_records:
        def _apply(state: dict) -> dict:
            atts = list(state.get("attachments") or [])
            atts.extend(new_records)
            state["attachments"] = atts
            if any(r["sensitive"] for r in new_records):
                state["confidential"] = True
            return state

        store.save(task_id, _apply)
    return new_records


def ingest_bytes(store: TaskStore, task_id: str, filename: str, data: bytes, *, role: str = "") -> list[dict]:
    """Ingest uploaded multipart bytes (supports ZIP and all supported single formats)."""
    if len(data) > MAX_SIZE:
        raise ValueError(f"文件过大（超过 512 MB）：{filename}")
    safe_name = Path(filename or "upload.bin").name
    ext = Path(safe_name).suffix.lower()
    if ext != ".zip" and ext not in SUPPORTED:
        raise ValueError(f"不支持的文件格式：{safe_name}")
    with tempfile.TemporaryDirectory(prefix="da5-up-") as tmp:
        tmp_file = Path(tmp) / safe_name
        tmp_file.write_bytes(data)
        return ingest_paths(store, task_id, [tmp_file], role=role)


def delete_attachment(store: TaskStore, task_id: str, attachment_id: str) -> dict:
    tdir = store.task_dir(task_id)
    removed: dict | None = None

    def _apply(state: dict) -> dict:
        nonlocal removed
        atts = []
        for att in state.get("attachments") or []:
            if att["id"] == attachment_id:
                removed = att
            else:
                atts.append(att)
        state["attachments"] = atts
        return state

    state = store.save(task_id, _apply)
    if removed:
        for rel in (removed.get("rel_path"), removed.get("thumb_rel")):
            if rel:
                p = (tdir / rel).resolve()
                if p.is_relative_to(tdir.resolve()) and p.is_file():
                    p.unlink(missing_ok=True)
    return state


def replace_attachment(store: TaskStore, task_id: str, old_attachment_id: str, filename: str, data: bytes, *, role: str = "") -> list[dict]:
    delete_attachment(store, task_id, old_attachment_id)
    return ingest_bytes(store, task_id, filename, data, role=role)


def _read_win32_clipboard_files() -> list[Path]:
    """Read real CF_HDROP file list from Windows clipboard (Explorer Ctrl+C / WeChat file copy)."""
    CF_HDROP = 15
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.restype = wintypes.BOOL
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    shell32.DragQueryFileW.restype = wintypes.UINT

    if not user32.IsClipboardFormatAvailable(CF_HDROP):
        return []
    if not user32.OpenClipboard(None):
        return []
    try:
        hdrop = user32.GetClipboardData(CF_HDROP)
        if not hdrop:
            return []
        count = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
        paths: list[Path] = []
        for idx in range(count):
            length = shell32.DragQueryFileW(hdrop, idx, None, 0)
            buf = ctypes.create_unicode_buffer(length + 2)
            shell32.DragQueryFileW(hdrop, idx, buf, length + 1)
            p = Path(buf.value)
            if p.is_file():
                paths.append(p)
        return paths
    finally:
        user32.CloseClipboard()


def grab_windows_clipboard(store: TaskStore, task_id: str, *, role: str = "客户素材") -> list[dict]:
    """Capture true Windows clipboard files (CF_HDROP) or bitmap image data (Snipping Tool / WeChat / Browser)."""
    files = _read_win32_clipboard_files()
    if files:
        return ingest_paths(store, task_id, files, role=role)

    data = ImageGrab.grabclipboard()
    if isinstance(data, list):
        valid = [Path(p) for p in data if isinstance(p, str) and Path(p).is_file()]
        if valid:
            return ingest_paths(store, task_id, valid, role=role)
        return []

    if isinstance(data, Image.Image):
        tdir = store.task_dir(task_id)
        dest_dir = tdir / "assets" / uuid4().hex[:8]
        dest_dir.mkdir(parents=True, exist_ok=True)
        fname = f"clipboard_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:4]}.png"
        target = dest_dir / fname
        data.save(target, format="PNG")
        rec = _register_file(tdir, target, role)

        def _apply(state: dict) -> dict:
            atts = list(state.get("attachments") or [])
            atts.append(rec)
            state["attachments"] = atts
            return state

        store.save(task_id, _apply)
        return [rec]

    return []
