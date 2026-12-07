"""Test 4 & Test 5: Real Photoshop 2026 PSD production on single poster + 5-panel series."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_ROOT))

from PIL import Image, ImageDraw
from psd_tools import PSDImage
from backend.batch import edit_series_panel_layer, register_series_drafts
from backend.config import photoshop_path
from backend.production_queue import EventBus, ProductionQueue
from backend.storage import TaskStore
from backend.workflow import approve_draft, import_draft


def _make_commercial_poster(path: Path, title: str, bg: tuple[int, int, int]) -> None:
    im = Image.new("RGB", (900, 1200), bg)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([80, 100, 820, 1100], radius=32, fill=(255, 255, 255))
    d.rounded_rectangle([140, 180, 760, 620], radius=24, fill=bg)
    d.text((160, 690), title, fill=(20, 24, 36))
    d.text((160, 770), "SPECIAL OFFER 2026", fill=(180, 60, 40))
    im.save(path)


@unittest.skipUnless(photoshop_path(), "Adobe Photoshop is required for real PSD export tests")
class RealPhotoshopProductionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="da5-ps-test-")
        self.tmp_dir = Path(self.tmp.name)
        self.store = TaskStore(self.tmp_dir / "tasks")
        self.bus = EventBus()
        self.queue = ProductionQueue(self.store, self.bus)

        fixtures_dir = os.environ.get("DA5_FIXTURES_DIR", "").strip()
        if fixtures_dir and (Path(fixtures_dir) / "wedding.png").is_file():
            self.wedding_orig = Path(fixtures_dir) / "wedding.png"
        else:
            self.wedding_orig = self.tmp_dir / "wedding_poster.png"
            _make_commercial_poster(self.wedding_orig, "WEDDING WELCOME", (165, 36, 48))

        self.food_origs = []
        for idx in range(1, 6):
            p = Path(fixtures_dir) / f"food_{idx}.png" if fixtures_dir else (self.tmp_dir / f"food_{idx}.png")
            if not p.is_file():
                p = self.tmp_dir / f"food_{idx}.png"
                _make_commercial_poster(p, f"SIGNATURE DISH #{idx}", (190 - idx * 15, 70 + idx * 12, 42))
            self.food_origs.append(p)

    def tearDown(self):
        self.tmp.cleanup()

    def _wait_task(self, tid: str, timeout: int = 420) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            data = self.store.load(tid)
            if data["stage"] in ("completed", "failed"):
                return data
            time.sleep(1.0)
        raise TimeoutError(f"Task {tid} timed out")

    def test_1_real_wedding_order_psd(self):
        task = self.store.create_task("验收测试·新中式主题海报")
        tid = task["id"]
        self.store.save(tid, lambda s: {**s, "brief": "主题迎宾海报\n良辰吉日\n诚邀莅临"})
        draft = import_draft(self.store, tid, self.wedding_orig, source_label="测试设计稿")
        approve_draft(self.store, tid, draft["id"])
        self.queue.enqueue_production(tid)
        result = self._wait_task(tid, timeout=300)
        self.assertEqual(result["stage"], "completed", msg=str(result.get("progress_message")))

        tdir = self.store.task_dir(tid)
        deliv = result["deliverables"]
        psd_path = tdir / deliv["psd_rel"]
        png_path = tdir / deliv["png_rel"]
        self.assertTrue(psd_path.is_file())
        self.assertTrue(png_path.is_file())
        self.assertTrue((tdir / deliv["compare_rel"]).is_file())
        self.assertTrue((tdir / deliv["move_preview_rel"]).is_file())

        psd = PSDImage.open(psd_path)
        leaves = [l for l in psd.descendants() if not l.is_group()]
        self.assertGreaterEqual(len(leaves), 2, "PSD must have multiple real layers")
        print(f"SINGLE_PSD_OK: {psd_path.name} | layers={len(leaves)} | sim={deliv['qa']['similarity_pct']}%")

    def test_2_real_five_panel_food_series(self):
        task = self.store.create_task("验收测试·餐饮五连图")
        tid = task["id"]
        self.store.save(tid, lambda s: {**s, "brief": "招牌砂锅鸡煲五连图系列推广"})
        items = register_series_drafts(
            self.store,
            tid,
            self.food_origs,
            titles=["图1·招牌主打", "图2·现煲工艺", "图3·新鲜食材", "图4·门店氛围", "图5·团购福利"],
        )
        self.assertEqual(len(items), 5)
        self.queue.enqueue_production(tid)
        result = self._wait_task(tid, timeout=900)
        self.assertEqual(result["stage"], "completed", msg=str(result.get("progress_message")))

        tdir = self.store.task_dir(tid)
        series_items = result["series_items"]
        self.assertEqual(len(series_items), 5)
        psds = set()
        for it in series_items:
            p = tdir / it["deliverables"]["psd_rel"]
            g = tdir / it["deliverables"]["png_rel"]
            self.assertTrue(p.is_file())
            self.assertTrue(g.is_file())
            psds.add(str(p))
            psd = PSDImage.open(p)
            self.assertGreaterEqual(len([l for l in psd.descendants() if not l.is_group()]), 2)
        self.assertEqual(len(psds), 5, "All 5 PSDs must be independent files")

        # Edit ONLY panel 3 independently and verify panel 1 remains untouched
        p1_before = series_items[0]["deliverables"]["psd_rel"]
        p3_updated = edit_series_panel_layer(self.store, tid, series_items[2]["id"], "向左移动 25 像素")
        after_items = self.store.load(tid)["series_items"]
        self.assertEqual(after_items[0]["deliverables"]["psd_rel"], p1_before)
        self.assertTrue((tdir / p3_updated["deliverables"]["psd_rel"]).is_file())
        print(f"FIVE_PANEL_SERIES_OK: 5 independent PSDs + PNGs verified")


if __name__ == "__main__":
    unittest.main(verbosity=2)
