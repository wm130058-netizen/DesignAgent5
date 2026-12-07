"""Test 3 & Test 6: Full 8-stage AI workflow, canvas NL edits, DPAPI secret redaction, and crash/restart recovery."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, r"D:\DesignAgent5")

from PIL import Image, ImageDraw
from backend.canvas import apply_canvas_edit, restore_canvas_version
from backend.config import dpapi_protect, dpapi_unprotect, redact_secrets
from backend.intake import ingest_paths
from backend.storage import TaskStore
from backend.workflow import approve_draft, handle_user_turn, import_draft, select_direction


class WorkflowAndRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="da5-t-wf-")
        self.store = TaskStore(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_workflow_and_canvas_versions(self):
        task = self.store.create_task("新中式茶饮海报")
        tid = task["id"]

        hero = Path(self.tmp.name) / "tea_cup.png"
        im = Image.new("RGB", (600, 600), (240, 232, 220))
        ImageDraw.Draw(im).ellipse([160, 160, 440, 440], fill=(150, 90, 50))
        im.save(hero)
        atts = ingest_paths(self.store, tid, [hero])

        # Stage 1-3: Brief -> Analysis -> Research -> 3 distinct directions
        res = handle_user_turn(self.store, tid, "制作小红书茶饮新品海报 1200x1600，主标题「青岚乌龙」，突出原叶现泡", new_attachments=atts, use_ai=False)
        self.assertEqual(res["action"], "directions_ready")
        dirs = res["directions"]
        self.assertEqual(len(dirs), 3)
        self.assertEqual(len({d["id"] for d in dirs}), 3)
        tdir = self.store.task_dir(tid)
        for d in dirs:
            self.assertTrue((tdir / d["preview_rel"]).is_file())

        # Stage 4: Select direction -> ChatGPT prompt -> Import draft v1
        select_direction(self.store, tid, dirs[1]["id"])
        s1 = self.store.load(tid)
        self.assertEqual(s1["stage"], "awaiting_draft")
        self.assertIn("青岚乌龙", s1["chatgpt_prompt"])

        draft_v1 = Path(self.tmp.name) / "chatgpt_v1.png"
        Image.new("RGB", (900, 1200), (24, 30, 42)).save(draft_v1)
        d1 = import_draft(self.store, tid, draft_v1)
        self.assertEqual(d1["version_label"], "第 1 版")

        # Stage 5: NL creative revision -> new prompt -> draft v2 -> structural canvas edit & version restore
        rev = handle_user_turn(self.store, tid, "把背景改得更高级一点，加一点温暖逆光", use_ai=False)
        self.assertEqual(rev["action"], "revision_prompt_ready")

        draft_v2 = Path(self.tmp.name) / "chatgpt_v2.png"
        Image.new("RGB", (900, 1200), (36, 40, 52)).save(draft_v2)
        d2 = import_draft(self.store, tid, draft_v2)
        self.assertEqual(d2["version_label"], "第 2 版")

        edit_res = apply_canvas_edit(self.store, tid, instruction="向左移动 30 像素")
        self.assertFalse(edit_res["needs_creative_revision"])
        versions = self.store.load(tid)["canvas"]["versions"]
        self.assertGreaterEqual(len(versions), 2)
        restored = restore_canvas_version(self.store, tid, versions[0]["id"])
        self.assertEqual(restored["layers"][0]["x"], 0)

        # Stage 6: Explicit approval required
        approved = approve_draft(self.store, tid, d2["id"])
        self.assertEqual(approved["approved_draft_id"], d2["id"])

    def test_restart_recovery_and_secret_protection(self):
        # DPAPI & redaction check
        secret = "sk-test-1234567890abcdef"
        cipher = dpapi_protect(secret)
        self.assertNotIn(secret, cipher)
        self.assertEqual(dpapi_unprotect(cipher), secret)
        self.assertNotIn(secret, redact_secrets(f"Authorization: {secret}"))

        # Simulate interrupted mid-production task + completed isolated task
        t1 = self.store.create_task("中断恢复测试")
        t2 = self.store.create_task("独立已完成任务")
        self.store.set_stage(t1["id"], "producing", "正在调用 Photoshop...")
        self.store.set_stage(t2["id"], "completed", "制作完成")

        # Re-instantiate TaskStore simulating app restart
        restarted_store = TaskStore(Path(self.tmp.name))
        recovered = restarted_store.recover_interrupted_tasks()
        self.assertIn(t1["id"], recovered)
        self.assertEqual(restarted_store.load(t1["id"])["stage"], "interrupted")
        self.assertEqual(restarted_store.load(t2["id"])["stage"], "completed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
