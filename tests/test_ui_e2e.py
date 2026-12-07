"""Playwright E2E UI test: HiDPI verification, ZIP grouping + duplicate skip, workflow cards, Dark Canvas confirm/cancel bar, and settings modal."""
from __future__ import annotations

import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from unittest.mock import patch
import zipfile

APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_ROOT))

from aiohttp import web
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

from backend.server import create_app
from backend.storage import TaskStore


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _find_browser() -> str | None:
    for p in (
        os.environ.get("PLAYWRIGHT_BROWSER_PATH"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ):
        if p and Path(p).is_file():
            return str(p)
    return None


def _make_sample_poster(path: Path, accent: tuple[int, int, int] = (28, 78, 168)) -> None:
    w, h = 900, 1200
    im = Image.new("RGB", (w, h), (244, 247, 252))
    draw = ImageDraw.Draw(im)
    draw.rectangle([0, 0, w, 320], fill=accent)
    draw.rounded_rectangle([64, 260, w - 64, 1080], radius=34, fill=(255, 255, 255), outline=(218, 226, 238), width=3)
    draw.rounded_rectangle([110, 320, 420, 610], radius=22, fill=(232, 240, 254))
    draw.ellipse([175, 375, 355, 555], fill=accent)
    draw.rounded_rectangle([460, 340, 785, 395], radius=12, fill=accent)
    draw.rounded_rectangle([460, 420, 740, 460], radius=10, fill=(203, 213, 225))
    draw.rounded_rectangle([460, 480, 700, 520], radius=10, fill=(226, 232, 240))
    draw.rounded_rectangle([110, 660, 790, 820], radius=20, fill=(248, 250, 252), outline=(226, 232, 240), width=2)
    draw.rounded_rectangle([110, 860, 790, 1020], radius=20, fill=(254, 243, 199))
    draw.text((130, 110), "DESIGN STUDIO 5.0 CAMPAIGN", fill=(255, 255, 255))
    draw.text((480, 358), "COMMERCIAL HERO POSTER", fill=(255, 255, 255))
    draw.text((145, 725), "MODULAR EDITABLE LAYERS", fill=(30, 41, 59))
    draw.text((145, 925), "LIMITED OFFER 50% OFF", fill=(146, 64, 14))
    im.save(path)


def run_e2e():
    tmp_root = tempfile.TemporaryDirectory(prefix="da5-e2e-")
    tmp_dir = Path(tmp_root.name)
    shot_dir = Path(os.environ.get("DA5_SCREENSHOT_DIR", str(tmp_dir / "shots")))
    shot_dir.mkdir(parents=True, exist_ok=True)

    port = free_port()
    app = create_app(store=TaskStore(tmp_dir / "tasks"))
    runner = web.AppRunner(app)

    def _serve():
        import asyncio
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(runner.setup())
        site = web.TCPSite(runner, "127.0.0.1", port)
        loop.run_until_complete(site.start())
        loop.run_forever()

    th = threading.Thread(target=_serve, daemon=True)
    th.start()
    time.sleep(0.8)

    hero_img = tmp_dir / "poster_hero.png"
    badge_img = tmp_dir / "product_badge.png"
    zip_pack = tmp_dir / "brand_assets.zip"
    _make_sample_poster(hero_img, accent=(29, 78, 216))
    _make_sample_poster(badge_img, accent=(79, 70, 229))
    with zipfile.ZipFile(zip_pack, "w") as zf:
        zf.write(hero_img, "hero_banner.png")
        zf.write(badge_img, "secondary_card.png")

    url = f"http://127.0.0.1:{port}"
    browser_exe = _find_browser()

    # Keep UI E2E fast and deterministic offline unless DA5_LIVE_AI=1
    live_ai = os.environ.get("DA5_LIVE_AI") == "1"
    mock_director_payload = {
        "ok": True,
        "model": "gpt-6.2-astra",
        "reasoning_effort": "medium",
        "data": {
            "intent": "directions",
            "reply": "已识别您的品牌素材包并分析商业定位，为您定制了 3 套截然不同的构图与色调方案，请任选其一生成 ChatGPT 出图提示词：",
            "visual_summary": "包含蓝色主视觉海报与 Indigo 产品角标素材，主体清晰、层次分明，适合现代商业推广构图。",
            "task_title": "星耀盛典品牌海报",
            "design_type": "商业宣传海报",
            "recommended_width": 1200,
            "recommended_height": 1600,
            "headline": "星耀盛典",
            "subcopy": "2026 限时商业视觉企划 · 原生分层",
            "layout_mode": "poster",
            "questions": [],
            "quick_actions": ["生成 ChatGPT 生图提示词"],
            "chatgpt_prompt": "",
            "directions": [
                {
                    "name": "方向一 · 极简高定留白",
                    "style": "Editorial Minimal",
                    "composition": "上方品牌标识与大面积呼吸留白，下方实拍主体居中聚焦",
                    "positioning": "适合高端品牌质感与首发宣发",
                    "palette_hex": ["#F8FAFC", "#E2E8F0", "#1D4ED8", "#0F172A"],
                    "palette_desc": "冷白高定与深海钴蓝",
                    "typography": "无衬线粗标题配精致副标",
                },
                {
                    "name": "方向二 · 沉浸深色叙事",
                    "style": "Dark Studio Narrative",
                    "composition": "深色霓虹质感基底配合中心主视觉光效与金标文案栏",
                    "positioning": "适合夜场发布、科技发布会与焦点引流",
                    "palette_hex": ["#0F172A", "#1E293B", "#38BDF8", "#F8FAFC"],
                    "palette_desc": "深空石板灰与冰蓝高光",
                    "typography": "强对比现代几何无衬线",
                },
                {
                    "name": "方向三 · 强冲击商业促销",
                    "style": "Bold Commercial Hero",
                    "composition": "斜切撞色顶部视觉带 + 高亮利益点角标矩阵",
                    "positioning": "适合电商大促、社群转化与高点击传播",
                    "palette_hex": ["#FFFDF9", "#1E40AF", "#F59E0B", "#FFFFFF"],
                    "palette_desc": "克莱因蓝撞色琥珀金",
                    "typography": "厚重稳健商业黑体",
                },
            ],
        },
    }
    patch_ctx = (
        patch("backend.workflow.consult_director", return_value=mock_director_payload)
        if not live_ai
        else patch("backend.workflow.os.name", new=os.name)
    )

    with patch_ctx, sync_playwright() as p:
        launch_kw = {"headless": True}
        if browser_exe:
            launch_kw["executable_path"] = browser_exe
        browser = p.chromium.launch(**launch_kw)
        context = browser.new_context(viewport={"width": 1400, "height": 890}, device_scale_factor=1.5)
        page = context.new_page()
        console_errors = []
        page.on("pageerror", lambda err: console_errors.append(str(err)))
        page.on("response", lambda resp: console_errors.append(f"HTTP {resp.status} {resp.url}") if resp.status >= 400 else None)
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

        # 1. Home Welcome Screen
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_selector("#btnSend", timeout=10000)
        page.wait_for_timeout(400)
        assert page.locator("text=今天想制作什么？").is_visible()
        page.screenshot(path=str(shot_dir / "01-home.png"))

        # 2. ZIP grouped attachment card + duplicate skip
        page.set_input_files("#fileInput", str(zip_pack))
        page.wait_for_selector(".att-zip-card", timeout=8000)
        assert page.locator(".att-zip-card").count() == 1
        page.set_input_files("#fileInput", str(zip_pack))
        page.wait_for_selector("#toast:not(.hidden)", timeout=5000)
        assert page.locator(".att-zip-card").count() == 1, "Duplicate ZIP must be skipped"
        page.evaluate("document.getElementById('toast')?.classList.add('hidden')")

        # 3. Single-task new-task button & conversational 3-directions workflow
        page.fill("#composerInput", "制作高端品牌活动推广海报 1200x1600，主标题「星耀盛典」，突出立体质感并输出可编辑 PSD")
        page.click("#btnSend")
        page.wait_for_selector(".dir-card, .prompt-box, .visual-summary-box", timeout=30000)
        page.evaluate("document.getElementById('toast')?.classList.add('hidden')")
        page.wait_for_timeout(350)
        page.screenshot(path=str(shot_dir / "02-workflow.png"))

        # If 3 directions appeared, pick first one -> opens ChatGPT Prompt Bridge
        if page.locator(".btn-choose-dir").count() > 0:
            page.locator(".btn-choose-dir").first.click()
            page.wait_for_selector(".prompt-box", timeout=10000)

        # 4. Import draft & open Dark Studio Canvas + Confirm/Cancel bar
        page.set_input_files("#fileInput", str(hero_img))
        page.wait_for_selector(".att-chip", timeout=8000)
        page.click("#btnSend")
        page.wait_for_selector(".btn-approve-produce", timeout=15000)

        page.click("#btnOpenCanvas")
        page.wait_for_selector("#canvasDrawer:not(.hidden)", timeout=8000)
        page.wait_for_timeout(400)

        # Toggle layer eye -> must show pending confirmation bar BEFORE committing
        page.evaluate("document.getElementById('toast')?.classList.add('hidden')")
        page.locator(".layer-eye").first.click()
        page.wait_for_selector("#canvasConfirmBar:not(.hidden)", timeout=5000)
        page.wait_for_timeout(200)
        page.screenshot(path=str(shot_dir / "03-canvas-dark.png"))

        page.click("#btnConfirmCanvasEdits")
        page.wait_for_selector("#canvasConfirmBar", state="hidden", timeout=5000)
        page.click("#btnCloseCanvas")

        # 5. Settings modal
        page.evaluate("document.getElementById('toast')?.classList.add('hidden')")
        page.click("#btnSettings")
        page.wait_for_selector("#settingsModal:not(.hidden)", timeout=5000)
        page.wait_for_timeout(300)
        page.screenshot(path=str(shot_dir / "04-settings.png"))

        assert not console_errors, f"Console/page errors detected: {console_errors}"
        browser.close()

    tmp_root.cleanup()
    print(f"UI_E2E_OK | screenshots saved to: {shot_dir}")


if __name__ == "__main__":
    run_e2e()
