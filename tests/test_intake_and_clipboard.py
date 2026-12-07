"""Test 2: Real Windows Win32 Clipboard (Bitmap + CF_HDROP), ZIP security, multi-format intake, delete & re-upload."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import io
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, r"D:\DesignAgent5")

from PIL import Image
from backend.intake import delete_attachment, grab_windows_clipboard, ingest_bytes, ingest_paths, replace_attachment
from backend.storage import TaskStore


def _set_clipboard_dib(img: Image.Image) -> None:
    """Put a real CF_DIB bitmap onto the Windows clipboard (simulating Snipping Tool / WeChat / Browser copy)."""
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="BMP")
    dib_bytes = buf.getvalue()[14:]  # strip 14-byte BITMAPFILEHEADER

    GMEM_MOVEABLE = 0x0002
    CF_DIB = 8
    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]

    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib_bytes))
    ptr = kernel32.GlobalLock(hmem)
    ctypes.memmove(ptr, dib_bytes, len(dib_bytes))
    kernel32.GlobalUnlock(hmem)

    if not user32.OpenClipboard(None):
        raise RuntimeError("无法打开 Windows 剪贴板")
    try:
        user32.EmptyClipboard()
        user32.SetClipboardData(CF_DIB, hmem)
    finally:
        user32.CloseClipboard()


def _set_clipboard_hdrop(paths: list[Path]) -> None:
    """Put real CF_HDROP file list onto Windows clipboard (simulating Explorer Ctrl+C)."""
    # DROPFILES struct: pFiles(I), pt.x(i), pt.y(i), fNC(i), fWide(i) = 20 bytes
    header = struct.pack("Iiiii", 20, 0, 0, 0, 1)
    file_block = ("\0".join(str(p) for p in paths) + "\0\0").encode("utf-16le")
    payload = header + file_block

    GMEM_MOVEABLE = 0x0002
    CF_HDROP = 15
    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]

    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(payload))
    ptr = kernel32.GlobalLock(hmem)
    ctypes.memmove(ptr, payload, len(payload))
    kernel32.GlobalUnlock(hmem)

    if not user32.OpenClipboard(None):
        raise RuntimeError("无法打开 Windows 剪贴板")
    try:
        user32.EmptyClipboard()
        user32.SetClipboardData(CF_HDROP, hmem)
    finally:
        user32.CloseClipboard()


class IntakeAndClipboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="da5-t-intake-")
        self.store = TaskStore(Path(self.tmp.name))
        self.task = self.store.create_task("剪贴板与文件测试")
        self.tid = self.task["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_win32_clipboard_image_and_hdrop(self):
        # 1) Bitmap image clipboard
        img = Image.new("RGB", (240, 180), (220, 80, 60))
        _set_clipboard_dib(img)
        captured_img = grab_windows_clipboard(self.store, self.tid)
        self.assertEqual(len(captured_img), 1)
        self.assertEqual((captured_img[0]["width"], captured_img[0]["height"]), (240, 180))

        # 2) Explorer CF_HDROP multi-file clipboard
        f1 = Path(self.tmp.name) / "product_a.png"
        f2 = Path(self.tmp.name) / "brief.txt"
        Image.new("RGB", (120, 120), (30, 140, 220)).save(f1)
        f2.write_text("客户需求：招牌鸡煲海报 1200x1600", encoding="utf-8")
        _set_clipboard_hdrop([f1, f2])
        captured_files = grab_windows_clipboard(self.store, self.tid)
        self.assertEqual(len(captured_files), 2)
        names = {c["name"] for c in captured_files}
        self.assertEqual(names, {"product_a.png", "brief.txt"})

    def test_zip_security_and_attachment_lifecycle(self):
        # Evil ZIP with path traversal must fail
        evil_zip = Path(self.tmp.name) / "evil.zip"
        with zipfile.ZipFile(evil_zip, "w") as zf:
            zf.writestr("../escape.txt", "bad")
        with self.assertRaises(ValueError):
            ingest_paths(self.store, self.tid, [evil_zip])

        # Safe ZIP with exe inside skips exe and extracts valid PNG + TXT (with sensitive phone trigger)
        good_zip = Path(self.tmp.name) / "good.zip"
        png_bytes = io.BytesIO()
        Image.new("RGB", (100, 100), (90, 90, 200)).save(png_bytes, format="PNG")
        with zipfile.ZipFile(good_zip, "w") as zf:
            zf.writestr("assets/hero.png", png_bytes.getvalue())
            zf.writestr("assets/virus.exe", b"MZ...")
            zf.writestr("assets/info.txt", "联系人手机 13800138000 保密资料")

        recs = ingest_paths(self.store, self.tid, [good_zip])
        names = {r["name"] for r in recs}
        self.assertEqual(names, {"hero.png", "info.txt"})
        self.assertTrue(self.store.load(self.tid)["confidential"])

        # Delete and re-upload replacement
        hero_id = next(r["id"] for r in recs if r["name"] == "hero.png")
        new_png = io.BytesIO()
        Image.new("RGB", (300, 200), (10, 20, 30)).save(new_png, format="PNG")
        rep = replace_attachment(self.store, self.tid, hero_id, "hero_v2.png", new_png.getvalue())
        self.assertEqual(rep[0]["name"], "hero_v2.png")
        self.assertEqual((rep[0]["width"], rep[0]["height"]), (300, 200))

        state_after_del = delete_attachment(self.store, self.tid, rep[0]["id"])
        self.assertFalse(any(a["id"] == rep[0]["id"] for a in state_after_del["attachments"]))

        # Unsupported extension rejected
        with self.assertRaises(ValueError):
            ingest_bytes(self.store, self.tid, "script.bat", b"echo hi")


if __name__ == "__main__":
    unittest.main(verbosity=2)
