"""8-stage conversational AI design workflow: intake -> brief analysis -> research -> 3 distinct directions -> ChatGPT bridge -> review & edits -> approval."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import urllib.parse
import urllib.request
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .ai_brain import consult_director
from .canvas import apply_canvas_edit, init_canvas_from_draft
from .config import dpapi_unprotect, load_settings
from .intake import IMAGES
from .storage import TaskStore, file_sha256


def _load_font(size: int, *, bold: bool = False):
    paths = (
        ["C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/simhei.ttf"]
        if bold
        else ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"]
    ) + ["C:/Windows/Fonts/arial.ttf"]
    for p in paths:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _extract_image_palette(path: Path) -> list[str]:
    try:
        with Image.open(path) as im:
            small = ImageOps.exif_transpose(im).convert("RGB").resize((48, 48))
            colors = small.getcolors(48 * 48) or []
            colors.sort(key=lambda x: x[0], reverse=True)
            return [f"#{r:02X}{g:02X}{b:02X}" for _, (r, g, b) in colors[:4]]
    except Exception:
        return []


def _optional_cloud_json(system_prompt: str, user_prompt: str, state: dict) -> dict | None:
    """Call user-configured OpenAI-compatible API ONLY if explicitly enabled and task is NOT confidential."""
    if state.get("confidential") and not state.get("cloud_authorized"):
        return None
    settings = load_settings()
    ca = settings.get("cloud_ai") or {}
    if not ca.get("enabled"):
        return None
    api_key = dpapi_unprotect(ca.get("api_key_dpapi", ""))
    if not api_key:
        return None
    base_url = str(ca.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    model = str(ca.get("model") or "gpt-4o")
    payload = {
        "model": model,
        "temperature": 0.4,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=18) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"]
        return json.loads(content)
    except Exception:
        return None


def _derive_task_title(text: str, attachments: list[dict]) -> str:
    clean = " ".join((text or "").split())
    if clean:
        first = re.split(r"[，。！？\n]", clean)[0].strip()
        if len(first) >= 3:
            return first[:26]
    if attachments:
        stem = Path(attachments[0]["name"]).stem
        return f"{stem[:20]} 设计任务"
    return "新商业设计任务"


def analyze_brief(store: TaskStore, task_id: str, user_text: str) -> dict:
    """Stage 1: Understand customer requirements and ask ONLY genuinely missing questions."""
    state = store.load(task_id)
    atts = state.get("attachments") or []
    doc_texts = [a["extracted_text"] for a in atts if a.get("extracted_text")]
    combined_brief = "\n".join(part for part in [state.get("brief", ""), user_text, *doc_texts] if part).strip()

    design_type = "商业宣传海报"
    if any(k in combined_brief for k in ("五连图", "连图", "套图", "系列图")):
        design_type = "商业系列连图"
    elif any(k in combined_brief for k in ("主图", "电商", "详情页", "淘宝", "拼多多", "京东")):
        design_type = "电商主图"
    elif any(k in combined_brief for k in ("婚礼", "婚庆", "喜帖", "新娘", "新郎")):
        design_type = "婚礼主题视觉"
    elif any(k in combined_brief for k in ("招生", "培训", "开学", "课程", "学校")):
        design_type = "招生宣传单"
    elif any(k in combined_brief for k in ("餐饮", "鸡煲", "火锅", "烤肉", "奶茶", "美食", "菜单", "外卖")):
        design_type = "餐饮推广视觉"

    platform = "多平台通用"
    for p in ("小红书", "抖音", "美团", "大众点评", "朋友圈", "淘宝", "京东", "拼多多", "线下印刷", "门店展架"):
        if p in combined_brief:
            platform = p
            break

    dim_match = re.search(r"(\d{3,4})\s*[xX×*]\s*(\d{3,4})", combined_brief)
    if dim_match:
        width, height = int(dim_match.group(1)), int(dim_match.group(2))
    elif "五连图" in combined_brief or "小红书" in combined_brief or "海报" in design_type or "宣传单" in design_type:
        width, height = 1200, 1600
    elif "主图" in design_type:
        width, height = 1600, 1600
    else:
        width, height = int(state.get("width") or 2400), int(state.get("height") or 1600)

    is_series = any(k in combined_brief for k in ("五连图", "5连图", "系列", "五张", "多张"))
    series_count = 5 if any(k in combined_brief for k in ("五连图", "5连图", "五张")) else (3 if is_series else 1)

    lines = [ln.strip() for ln in combined_brief.splitlines() if ln.strip()]
    quoted_titles = re.findall(r"[「『\"“]([^」』\"”]{2,20})[」』\"”]", combined_brief)
    headline = quoted_titles[0] if quoted_titles else (lines[0][:18] if lines else "商业主视觉")
    subcopy = quoted_titles[1] if len(quoted_titles) > 1 else (lines[1][:36] if len(lines) > 1 else "")

    images = [a for a in atts if a.get("ext") in IMAGES]
    logos = [a for a in images if a.get("role") == "品牌Logo"]
    refs = [a for a in images if a.get("role") == "风格参考"]
    subjects = [a for a in images if a.get("role") in ("客户素材", "设计稿")]

    missing_questions = []
    if not combined_brief:
        missing_questions.append("请简单描述您想做的设计主题和必须放上去的核心文字。")
    if not images:
        missing_questions.append("如果有产品实拍、人物照片或品牌 Logo，可以直接粘贴或拖入窗口（没有也可以直接出方案）。")

    analysis = {
        "design_type": design_type,
        "platform": platform,
        "dimensions": f"{width}×{height}",
        "width": width,
        "height": height,
        "headline": headline,
        "subcopy": subcopy,
        "is_series": is_series,
        "series_count": series_count,
        "image_count": len(images),
        "has_logo": len(logos) > 0,
        "has_reference": len(refs) > 0,
        "has_subject": len(subjects) > 0,
        "must_keep": [
            *(["客户提供的品牌 Logo 原件（严禁变形）"] if logos else []),
            *(["客户提供的产品/人物真实素材（严禁重绘失真）"] if subjects else []),
            "需求中的核心商业文案与活动信息",
        ],
        "editable_parts": ["画面背景氛围与材质", "构图比例与视觉动线", "配色与光影质感", "辅助装饰元素"],
        "missing_questions": missing_questions,
    }

    title = state.get("title")
    if title in ("新设计任务", "未命名任务", ""):
        title = _derive_task_title(user_text, atts)

    store.save(
        task_id,
        lambda s: {
            **s,
            "title": title,
            "brief": combined_brief,
            "width": width,
            "height": height,
            "series_mode": is_series or s.get("series_mode", False),
            "brief_analysis": analysis,
        },
    )
    return analysis


def run_visual_research(store: TaskStore, task_id: str) -> list[dict]:
    """Stage 2: Visual research from uploaded references + commercial layout rules + license tracking."""
    state = store.load(task_id)
    tdir = store.task_dir(task_id)
    analysis = state.get("brief_analysis") or {}
    design_type = analysis.get("design_type", "商业视觉")
    atts = state.get("attachments") or []
    ref_images = [a for a in atts if a.get("role") == "风格参考" and a.get("ext") in IMAGES]

    notes: list[dict] = []
    for ref in ref_images[:2]:
        palette = _extract_image_palette(tdir / ref["rel_path"])
        notes.append({
            "title": f"参考图解析：{ref['name']}",
            "source": "客户上传参考图",
            "palette": palette,
            "license_status": "仅作风格灵感参考",
            "license_risk": "不可直接截取原图商用，需通过原创排版与授权素材重新制作",
            "takeaway": f"提取参考色彩 {', '.join(palette[:3]) or '自然协调色'}，借鉴构图留白与视觉焦点。",
        })

    # Commercial methodology & font licensing guidance
    notes.append({
        "title": f"{design_type} — 商业构图与层级规范",
        "source": "本地商业设计规范库",
        "license_status": "原创方案（可直接商用）",
        "license_risk": "低风险",
        "takeaway": "主体占比控制在 45%–58%，主标题与卖点字号比 ≥ 2.2:1，预留清晰的文案安全区，便于后续 PSD 拆层改字。",
    })
    notes.append({
        "title": "字体与素材商用授权核查",
        "source": "版权合规检查",
        "license_status": "需在交付前核对字体授权",
        "license_risk": "中风险：正式商用交付优先使用思源黑体 / 思源宋体等开源免费商用字体，避免未授权字库风险。",
        "takeaway": "本地重建可编辑文字默认选用合规系统/开源字体；艺术字保留高保真像素层并标注授权提示。",
    })

    store.save(task_id, lambda s: {**s, "research_notes": notes})
    return notes


def _render_direction_board(
    out_path: Path,
    *,
    tag: str,
    title: str,
    headline: str,
    subcopy: str,
    palette: tuple[str, str, str, str],
    layout_mode: str,
    hero_path: Path | None,
) -> None:
    bg_hex, panel_hex, accent_hex, text_hex = palette
    w, h = 720, 480
    img = Image.new("RGB", (w, h), bg_hex)
    draw = ImageDraw.Draw(img)

    if layout_mode == "editorial_minimal":
        draw.rectangle([32, 32, w - 32, h - 32], outline=accent_hex, width=2)
        draw.rounded_rectangle([320, 64, 656, 416], radius=16, fill=panel_hex)
        hero_box = (338, 82, 638, 398)
        text_x, text_y = 58, 108
        max_chars = 8
    elif layout_mode == "narrative_split":
        draw.rectangle([0, 0, 310, h], fill=panel_hex)
        draw.rectangle([310, 0, 318, h], fill=accent_hex)
        hero_box = (352, 60, 684, 420)
        text_x, text_y = 32, 86
        max_chars = 9
    else:
        draw.polygon([(0, 0), (w, 0), (w, 165), (0, 215)], fill=panel_hex)
        draw.rounded_rectangle([40, 366, 280, 428], radius=12, fill=accent_hex)
        hero_box = (336, 128, 676, 444)
        text_x, text_y = 40, 44
        max_chars = 10

    if hero_path and hero_path.is_file():
        try:
            with Image.open(hero_path) as src:
                hero = ImageOps.exif_transpose(src).convert("RGBA")
                bw, bh = hero_box[2] - hero_box[0], hero_box[3] - hero_box[1]
                fitted = ImageOps.contain(hero, (bw, bh), Image.Resampling.LANCZOS)
                px = hero_box[0] + (bw - fitted.width) // 2
                py = hero_box[1] + (bh - fitted.height) // 2
                img.paste(fitted, (px, py), fitted)
        except Exception:
            draw.rounded_rectangle(hero_box, radius=12, outline=accent_hex, width=2)
    else:
        draw.rounded_rectangle(hero_box, radius=12, outline=accent_hex, width=2)
        draw.text((hero_box[0] + 55, (hero_box[1] + hero_box[3]) // 2 - 12), "主视觉与产品区", font=_load_font(22), fill=accent_hex)

    f_tag = _load_font(16, bold=True)
    f_title = _load_font(34, bold=True)
    f_sub = _load_font(19)
    draw.text((text_x, text_y), tag, font=f_tag, fill=accent_hex)
    wrapped = "\n".join(headline[i:i + max_chars] for i in range(0, min(len(headline), max_chars * 2), max_chars))
    draw.text((text_x, text_y + 38), wrapped or title, font=f_title, fill=text_hex)
    if subcopy:
        draw.text((text_x, text_y + 148), subcopy[:16], font=f_sub, fill=text_hex)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")


def generate_three_directions(store: TaskStore, task_id: str) -> list[dict]:
    """Stage 3: Produce 3 genuinely distinct creative directions with preview PNG boards."""
    state = store.load(task_id)
    tdir = store.task_dir(task_id)
    analysis = state.get("brief_analysis") or {}
    atts = state.get("attachments") or []
    images = [tdir / a["rel_path"] for a in atts if a.get("ext") in IMAGES and a.get("role") != "风格参考"]
    if not images:
        images = [tdir / a["rel_path"] for a in atts if a.get("ext") in IMAGES]
    hero = images[0] if images else None

    headline = analysis.get("headline") or state.get("title") or "品牌新品视觉"
    subcopy = analysis.get("subcopy") or "高品质商业视觉 · 聚焦核心卖点"
    design_type = analysis.get("design_type") or "商业海报"

    specs = [
        {
            "id": "dir_editorial",
            "name": "方向一 · 极简高定留白",
            "layout_mode": "editorial_minimal",
            "style": "克制留白 + 精致衬线与无衬线混排 + 柔和影棚布光",
            "composition": "左文右图黄金比例留白构图，顶部预留品牌 Logo 区，主体右侧呼吸感聚焦",
            "positioning": "适合注重品牌高级感、品质感与高端客群",
            "palette": ("#F5F3EE", "#E6E0D4", "#9A7B4F", "#1D1D1F"),
            "palette_desc": "暖象牙白主底 + 亚麻金灰面板 + 哑光香槟金点缀",
            "typography": "大留白标题层级，细线条分割与清晰副标题说明",
        },
        {
            "id": "dir_narrative",
            "name": "方向二 · 沉浸场景叙事",
            "layout_mode": "narrative_split",
            "style": "杂志分栏叙事 + 深色质感氛围 + 环境光影融合",
            "composition": "左侧深色调信息纵栏 + 右侧 60% 场景化主视觉，纵向阅读动线",
            "positioning": "适合讲述产品工艺、品牌故事、门店氛围或婚礼主题",
            "palette": ("#161922", "#222836", "#D9A85B", "#F5F5F7"),
            "palette_desc": "深炭夜色主底 + 沉稳青灰分栏 + 暖金视觉引导线",
            "typography": "左侧对齐竖向信息流，主次分明，阅读节奏清晰",
        },
        {
            "id": "dir_commercial",
            "name": "方向三 · 强冲击商业焦点",
            "layout_mode": "bold_commercial",
            "style": "动态斜切色块 + 高对比促销视觉 + 醒目主标题",
            "composition": "顶部斜切强对比标题带 + 中央放大主体特写 + 左下角利益点聚焦框",
            "positioning": "适合餐饮引流、电商转化、限时活动与高点击率传播",
            "palette": ("#FFFDF9", "#B8292F", "#F2A900", "#FFFFFF"),
            "palette_desc": "干净亮底衬托主体 + 朱红主色块 + 琥珀金转化焦点",
            "typography": "粗壮醒目主标题 + 利益点高对比胶囊标签，第一眼抓人",
        },
    ]

    # Optional cloud enrichment when explicitly enabled by user
    cloud = _optional_cloud_json(
        "你是资深商业视觉总监。请把客户需求总结成 JSON，字段 directions 为长度3的数组，每项包含 name, style, composition, positioning。",
        f"客户需求：{state.get('brief', '')}\n设计类型：{design_type}",
        state,
    )
    if isinstance(cloud, dict) and isinstance(cloud.get("directions"), list) and len(cloud["directions"]) == 3:
        for i, item in enumerate(cloud["directions"]):
            if isinstance(item, dict) and item.get("name"):
                specs[i]["name"] = f"方向{i + 1} · {str(item['name'])[:16]}"
                specs[i]["style"] = str(item.get("style") or specs[i]["style"])
                specs[i]["composition"] = str(item.get("composition") or specs[i]["composition"])
                specs[i]["positioning"] = str(item.get("positioning") or specs[i]["positioning"])

    directions = []
    for sp in specs:
        board_path = tdir / "directions" / f"{sp['id']}.png"
        _render_direction_board(
            board_path,
            tag=sp["name"],
            title=design_type,
            headline=headline,
            subcopy=subcopy,
            palette=sp["palette"],
            layout_mode=sp["layout_mode"],
            hero_path=hero,
        )
        directions.append({
            "id": sp["id"],
            "name": sp["name"],
            "style": sp["style"],
            "composition": sp["composition"],
            "positioning": sp["positioning"],
            "palette": list(sp["palette"]),
            "palette_desc": sp["palette_desc"],
            "typography": sp["typography"],
            "preview_rel": board_path.relative_to(tdir).as_posix(),
        })

    store.save(
        task_id,
        lambda s: {
            **s,
            "directions": directions,
            "stage": "directions_ready",
            "progress_message": "已生成三个创意方向，请选择最符合预期的方案",
        },
    )
    return directions


def build_chatgpt_prompt(state: dict, direction: dict, *, revision_note: str = "") -> str:
    """Create a clear, structured prompt ready to paste into ChatGPT alongside uploaded assets."""
    analysis = state.get("brief_analysis") or {}
    width = int(state.get("width") or 1200)
    height = int(state.get("height") or 1600)
    series_note = (
        f"\n【系列连续性要求】本订单为 {analysis.get('series_count', 5)} 张系列连图，请保持统一配色、字体与品牌调性，单张之间构图自然衔接。"
        if state.get("series_mode")
        else ""
    )
    rev_block = f"\n【本轮修改意见】\n{revision_note}" if revision_note else ""
    return (
        f"请为我创作一张高水准商业设计完整稿（画面比例 {width}:{height}，对应 {width}×{height} px）。\n"
        f"【创意方向】{direction['name']}\n"
        f"【构图与层级】{direction['composition']}\n"
        f"【风格与光影】{direction['style']}\n"
        f"【色彩搭配】{direction['palette_desc']}\n"
        f"【文字与留白】{direction['typography']}；请保持文字清晰锐利、背景与主体分离明确，不要添加无关水印。\n"
        f"【客户核心需求与文案】\n{state.get('brief') or state.get('title')}\n"
        f"【必须严格保留】请以我同时发送给你的客户实拍商品/人物和 Logo 为视觉主体，保持外观与文字准确不变形。"
        f"{series_note}{rev_block}"
    )


def select_direction(store: TaskStore, task_id: str, direction_id: str) -> dict:
    state = store.load(task_id)
    direction = next((d for d in (state.get("directions") or []) if d["id"] == direction_id), None)
    if not direction:
        raise ValueError("未找到所选创意方向")
    prompt = build_chatgpt_prompt(state, direction)
    updated = store.save(
        task_id,
        lambda s: {
            **s,
            "selected_direction_id": direction_id,
            "chatgpt_prompt": prompt,
            "stage": "awaiting_draft",
            "progress_message": "请使用 ChatGPT 生成设计稿后，直接拖入或 Ctrl+V 粘贴到此处",
        },
    )
    store.append_message(
        task_id,
        "assistant",
        f"已确认选用「{direction['name']}」。\n\n请复制下方提示词发给 ChatGPT（同时附上客户商品/人物原图或参考图）。拿到设计图后，直接拖入窗口或按 Ctrl+V 粘贴回来即可进入审核与 PSD 制作。",
        card_type="chatgpt_bridge",
        card_data={"direction": direction, "prompt": prompt},
    )
    return updated


def import_draft(store: TaskStore, task_id: str, image_path: Path, *, source_label: str = "ChatGPT 设计稿") -> dict:
    """Import a full design draft into the task as a tracked version ready for review."""
    tdir = store.task_dir(task_id)
    if not image_path.is_file():
        raise FileNotFoundError("设计稿图片不存在")
    with Image.open(image_path) as im:
        oriented = ImageOps.exif_transpose(im)
        w, h = oriented.size
        if min(w, h) < 64 or max(w, h) > 10000:
            raise ValueError("设计稿像素尺寸需在 64–10000 px 之间")

    state = store.load(task_id)
    draft_id = f"v{len(state.get('drafts') or []) + 1}_{uuid4().hex[:6]}"
    dest_dir = tdir / "drafts" / draft_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"draft{image_path.suffix.lower()}"
    target.write_bytes(image_path.read_bytes())

    # Fast thumbnail
    thumb = dest_dir / "thumb.jpg"
    with Image.open(target) as im:
        t_im = ImageOps.exif_transpose(im).convert("RGB")
        t_im.thumbnail((960, 960), Image.Resampling.LANCZOS)
        t_im.save(thumb, format="JPEG", quality=90)

    record = {
        "id": draft_id,
        "version_label": f"第 {len(state.get('drafts') or []) + 1} 版",
        "name": image_path.name,
        "source_label": source_label,
        "rel_path": target.relative_to(tdir).as_posix(),
        "thumb_rel": thumb.relative_to(tdir).as_posix(),
        "width": w,
        "height": h,
        "sha256": file_sha256(target),
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    store.save(
        task_id,
        lambda s: {
            **s,
            "width": w,
            "height": h,
            "drafts": [*(s.get("drafts") or []), record],
            "active_draft_id": draft_id,
            "stage": "draft_review",
            "progress_message": "已收到完整设计稿，请检查后确认定稿或提出修改意见",
        },
    )
    init_canvas_from_draft(store, task_id, target, w, h)
    store.append_message(
        task_id,
        "assistant",
        f"已导入完整设计稿（{record['version_label']}，{w}×{h} px）。您可以点击打开画布放大检查细节，也可以直接输入修改意见，或点击下方「确认定稿，开始制作 PSD」。",
        card_type="draft_review",
        card_data={"draft": record},
    )
    return record


def approve_draft(store: TaskStore, task_id: str, draft_id: str | None = None) -> dict:
    """Strict user confirmation gate before PSD production begins."""
    state = store.load(task_id)
    target_id = draft_id or state.get("active_draft_id")
    drafts = list(state.get("drafts") or [])
    match = next((d for d in drafts if d["id"] == target_id), None)
    if not match:
        raise ValueError("当前没有待定稿的设计图片，请先导入完整设计稿")
    tdir = store.task_dir(task_id)
    if file_sha256(tdir / match["rel_path"]) != match["sha256"]:
        raise ValueError("设计稿文件校验不一致，请重新导入")

    for d in drafts:
        d["status"] = "approved" if d["id"] == target_id else d.get("status", "pending")

    return store.save(
        task_id,
        lambda s: {
            **s,
            "drafts": drafts,
            "active_draft_id": target_id,
            "approved_draft_id": target_id,
        },
    )


def _render_ai_directions(store: TaskStore, task_id: str, ai_data: dict) -> list[dict]:
    """Render 3 tailored moodboard previews from AI director's custom directions."""
    state = store.load(task_id)
    tdir = store.task_dir(task_id)
    atts = state.get("attachments") or []
    images = [tdir / a["rel_path"] for a in atts if a.get("ext") in IMAGES and a.get("role") != "风格参考"]
    if not images:
        images = [tdir / a["rel_path"] for a in atts if a.get("ext") in IMAGES]
    hero = images[0] if images else None

    headline = str(ai_data.get("headline") or state.get("title") or "商业主视觉")[:20]
    subcopy = str(ai_data.get("subcopy") or "")[:30]
    design_type = str(ai_data.get("design_type") or "商业设计")
    layout_modes = ("editorial_minimal", "narrative_split", "bold_commercial")
    default_palettes = [
        ("#F5F3EE", "#E6E0D4", "#9A7B4F", "#1D1D1F"),
        ("#161922", "#222836", "#D9A85B", "#F5F5F7"),
        ("#FFFDF9", "#0F4C81", "#F2A900", "#FFFFFF"),
    ]

    directions = []
    for idx, item in enumerate((ai_data.get("directions") or [])[:3]):
        hexes = [c for c in (item.get("palette_hex") or []) if isinstance(c, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", c)]
        palette = tuple(hexes[:4]) if len(hexes) == 4 else default_palettes[idx % 3]
        did = f"dir_ai_{idx + 1}"
        board_path = tdir / "directions" / f"{did}.png"
        _render_direction_board(
            board_path,
            tag=str(item.get("name") or f"方向 {idx + 1}"),
            title=design_type,
            headline=headline,
            subcopy=subcopy,
            palette=palette,
            layout_mode=layout_modes[idx % 3],
            hero_path=hero,
        )
        directions.append({
            "id": did,
            "name": str(item.get("name") or f"方向 {idx + 1}"),
            "style": str(item.get("style") or ""),
            "composition": str(item.get("composition") or ""),
            "positioning": str(item.get("positioning") or ""),
            "palette": list(palette),
            "palette_desc": str(item.get("palette_desc") or ""),
            "typography": str(item.get("typography") or ""),
            "preview_rel": board_path.relative_to(tdir).as_posix(),
        })
    return directions


def handle_user_turn(store: TaskStore, task_id: str, text: str, *, new_attachments: list[dict] | None = None, use_ai: bool = True) -> dict:
    """LOVART-style conversational router powered by multimodal Codex/Cloud AI + local PSD engine."""
    clean = (text or "").strip()
    atts = new_attachments or []

    store.append_message(task_id, "user", clean or f"已上传 {len(atts)} 个素材文件", attachments=atts)
    state = store.load(task_id)
    tdir = store.task_dir(task_id)
    stage = state.get("stage", "created")

    # 1. Fast-track: user pastes/uploads draft while awaiting_draft, or explicitly requests direct PSD split
    image_atts = [a for a in atts if a.get("ext") in IMAGES]
    wants_direct_psd = any(k in clean for k in ("直接做", "直接拆", "已有稿", "已有设计稿", "做psd", "做PSD", "转psd", "转PSD", "拆层", "原图拆层"))
    if image_atts and (wants_direct_psd or (stage in ("awaiting_draft", "draft_review") and not clean)):
        if len(image_atts) >= 2 and (state.get("series_mode") or len(image_atts) >= 3 or "五连" in clean or "系列" in clean):
            from .batch import register_series_drafts

            items = register_series_drafts(store, task_id, [tdir / a["rel_path"] for a in image_atts])
            return {"action": "series_imported", "count": len(items)}
        draft = import_draft(store, task_id, tdir / image_atts[-1]["rel_path"], source_label="设计稿导入")
        return {"action": "draft_imported", "draft": draft}

    # User requests direct PSD split on previously uploaded task image
    if wants_direct_psd and not image_atts:
        existing_imgs = [a for a in (state.get("attachments") or []) if a.get("ext") in IMAGES]
        if existing_imgs:
            draft = import_draft(store, task_id, tdir / existing_imgs[-1]["rel_path"], source_label="直接拆层制作")
            return {"action": "draft_imported", "draft": draft}

    # 2. Deterministic canvas layer edit when working on an existing draft/canvas
    if stage in ("draft_review", "completed", "delivered") and clean:
        res = apply_canvas_edit(store, task_id, instruction=clean)
        if not res.get("needs_creative_revision"):
            store.append_message(
                task_id,
                "assistant",
                f"{res['summary']}。已保留修改前历史版本，您可以在画布中继续微调，或重新生成 PSD。",
                card_type="canvas_updated",
                card_data={"preview_rel": res["canvas"].get("preview_rel", ""), "summary": res["summary"]},
            )
            return {"action": "canvas_edited", "summary": res["summary"]}

    # 3. Multimodal AI Design Director (Codex subscription / authorized Cloud Vision)
    if use_ai:
        all_images = [tdir / a["rel_path"] for a in (state.get("attachments") or []) if a.get("ext") in IMAGES]
        doc_texts = [a["extracted_text"] for a in (state.get("attachments") or []) if a.get("extracted_text")]
        combined_brief = "\n".join(p for p in [state.get("brief", ""), clean, *doc_texts] if p).strip()

        ai_res = consult_director(state, clean, all_images)
        if not ai_res.get("ok"):
            err = ai_res.get("error") or "AI 对话引擎暂时未能响应"
            store.append_message(
                task_id,
                "assistant",
                f"暂时未能连接 AI 理解引擎：{err}\n\n您仍可直接打开 ChatGPT 网页版沟通并出图，或把已有成品图直接拆层制作 PSD。",
                card_type="ai_unavailable",
                card_data={
                    "error": err,
                    "has_images": bool(all_images),
                    "retry_text": clean,
                    "confidential_blocked": bool(ai_res.get("confidential_blocked")),
                },
            )
            return {"action": "ai_unavailable", "error": err}

        data = ai_res["data"]
        intent = data.get("intent", "clarify")
        rec_w = max(64, min(10000, int(data.get("recommended_width") or state.get("width") or 1200)))
        rec_h = max(64, min(10000, int(data.get("recommended_height") or state.get("height") or 1600)))
        new_title = str(data.get("task_title") or "").strip()[:32]
        cur_title = state.get("title") or ""
        if cur_title in ("新设计任务", "未命名任务", "") or cur_title in clean:
            if new_title:
                cur_title = new_title

        analysis = {
            "design_type": str(data.get("design_type") or "商业设计"),
            "platform": "多平台通用",
            "dimensions": f"{rec_w}×{rec_h}",
            "width": rec_w,
            "height": rec_h,
            "headline": str(data.get("headline") or cur_title),
            "subcopy": str(data.get("subcopy") or ""),
            "image_count": len(all_images),
            "visual_summary": str(data.get("visual_summary") or ""),
            "missing_questions": list(data.get("questions") or []),
        }

        store.save(
            task_id,
            lambda s: {
                **s,
                "title": cur_title or s.get("title", "新设计任务"),
                "brief": combined_brief,
                "width": rec_w,
                "height": rec_h,
                "series_mode": data.get("layout_mode") == "series" or s.get("series_mode", False),
                "brief_analysis": analysis,
            },
        )

        if intent == "ready_for_psd" and all_images:
            draft = import_draft(store, task_id, all_images[-1], source_label="直接拆层制作")
            return {"action": "draft_imported", "draft": draft}

        ai_meta = {
            "model": ai_res.get("model") or "",
            "reasoning_effort": ai_res.get("reasoning_effort") or "low",
        }
        if intent == "directions" and len(data.get("directions") or []) == 3:
            directions = _render_ai_directions(store, task_id, data)
            store.save(
                task_id,
                lambda s: {
                    **s,
                    "directions": directions,
                    "stage": "directions_ready",
                    "progress_message": "已为您定制三个设计方向，请任选其一继续",
                },
            )
            store.append_message(
                task_id,
                "assistant",
                str(data.get("reply") or "已根据您的需求整理出 3 个不同方向，请任选其一："),
                card_type="analysis_and_directions",
                card_data={"analysis": analysis, "research": [], "directions": directions, "ai_meta": ai_meta},
            )
            return {"action": "directions_ready", "directions": directions}

        chatgpt_prompt = str(data.get("chatgpt_prompt") or "").strip()
        if chatgpt_prompt and intent in ("replicate", "chatgpt_prompt"):
            store.save(
                task_id,
                lambda s: {
                    **s,
                    "chatgpt_prompt": chatgpt_prompt,
                    "stage": "awaiting_draft",
                    "progress_message": "请点击复制并打开 ChatGPT 出图，拿到图后直接 Ctrl+V 粘贴回来",
                },
            )
            store.append_message(
                task_id,
                "assistant",
                str(data.get("reply") or "已为您准备好发给 ChatGPT 的定制提示词："),
                card_type="chatgpt_bridge",
                card_data={
                    "prompt": chatgpt_prompt,
                    "visual_summary": analysis["visual_summary"],
                    "quick_actions": list(data.get("quick_actions") or []),
                    "ai_meta": ai_meta,
                },
            )
            return {"action": "chatgpt_prompt_ready", "prompt": chatgpt_prompt}

        # Natural conversational reply / clarification
        store.set_stage(task_id, "created", "等待您补充细节或确认下一步")
        store.append_message(
            task_id,
            "assistant",
            str(data.get("reply") or "请告诉我更多要求。"),
            card_type="director_reply",
            card_data={
                "visual_summary": analysis["visual_summary"],
                "questions": analysis["missing_questions"],
                "quick_actions": list(data.get("quick_actions") or []),
                "has_images": bool(all_images),
                "layout_mode": data.get("layout_mode", "poster"),
                "ai_meta": ai_meta,
            },
        )
        return {"action": "clarify", "reply": data.get("reply")}

    # Offline deterministic fallback (used only when use_ai=False in isolated unit tests)
    if stage in ("created", "analyzing", "researching") or (not state.get("directions") and stage != "draft_review"):
        store.set_stage(task_id, "analyzing", "正在分析客户需求与素材...")
        analysis = analyze_brief(store, task_id, clean)
        store.set_stage(task_id, "researching", "正在寻找设计参考与核查商用规范...")
        research = run_visual_research(store, task_id)
        directions = generate_three_directions(store, task_id)

        store.append_message(
            task_id,
            "assistant",
            f"已完成需求分析与视觉研究：识别为 **{analysis['design_type']}**（建议尺寸 {analysis['dimensions']}，平台：{analysis['platform']}）。\n\n以下为您准备了 **3 个结构与定位截然不同的创意方向**，请任选其一继续：",
            card_type="analysis_and_directions",
            card_data={"analysis": analysis, "research": research, "directions": directions},
        )
        return {"action": "directions_ready", "directions": directions}

    if stage in ("draft_review", "completed", "delivered"):
        cur = store.load(task_id)
        direction = next(
            (d for d in (cur.get("directions") or []) if d["id"] == cur.get("selected_direction_id")),
            (cur.get("directions") or [{"name": "当前视觉方向", "composition": "保持当前主构图", "style": "优化商业质感", "palette_desc": "保持当前色调", "typography": "保持清晰可读"}])[0],
        )
        rev_prompt = build_chatgpt_prompt(cur, direction, revision_note=clean)
        store.save(task_id, lambda s: {**s, "chatgpt_prompt": rev_prompt, "stage": "awaiting_draft"})
        store.append_message(
            task_id,
            "assistant",
            "这项修改涉及整体画面重绘，已为您整理好发给 ChatGPT 的**修改版提示词**。\n\n请连同上一版设计稿一起发给 ChatGPT，拿到新图后直接粘贴或拖入窗口即可。",
            card_type="chatgpt_bridge",
            card_data={"direction": direction, "prompt": rev_prompt},
        )
        return {"action": "revision_prompt_ready"}

    store.append_message(
        task_id,
        "assistant",
        "已收到您的补充信息。请先选择一个创意方向，或直接拖入/粘贴设计稿开始制作。",
    )
    return {"action": "noted"}
