"""Multimodal AI Design Director powered by logged-in Codex CLI (subscription) or authorized Cloud Vision API."""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.request

from PIL import Image, ImageOps

from .config import codex_logged_in, codex_path, dpapi_unprotect, load_settings, read_codex_default_model, windows_proxy_env
from .quota import record_ai_usage

SCHEMA_PATH = Path(__file__).with_name("director_schema.json")

SYSTEM_INSTRUCTIONS = """你是 Design Agent 5.0 的资深商业设计总监（类似 LOVART 的创作伙伴）。
本地软件负责接单对话、整理素材、把确认后的完整设计稿拆层并生成可编辑 Photoshop PSD；高质量视觉生图由用户通过 ChatGPT 完成。

工作原则：
1. 必须真正仔细观察用户上传的图片内容，准确说出图中看到的真实标题、文案、流程步骤、价格、电话、主图与排版结构，绝对不要编造图里没有的内容，也不要敷衍套模板。
2. 当用户说“复刻这张图片 / 仿照这张做 / 改成我们的店”等明确复刻需求时：
   - 如果用户还没提供要替换的品牌名、电话、价格或实拍素材，可以先用友好简洁的人话问清关键替换项（intent="clarify"），同时在 quick_actions 里给出“按原版式直接出复刻提示词”、“保留结构只换文案”等快捷按钮；
   - 如果用户说“按原版式直接出复刻提示词 / 保留结构只换文案 / 直接出提示词 / 直接复刻”或已经提供了完整文案，必须直接将 intent 设为 "replicate"，并在 chatgpt_prompt 中给出完整、详尽、可直接发给 ChatGPT 出图的中文生图提示词（不得再次反问）。
   - 如果用户上传的是高密度信息长图（如洗车7步流程、价目表、多格排版），在 reply 中提醒：高密度长图建议让 ChatGPT 生成主视觉插画/头图，或生成无乱码的整体框架后用本地 PSD 改字。
3. 只有在用户需要探索多种风格、或从零开始没有参考图时，才将 intent 设为 "directions" 并输出 3 个真正不同（构图、风格、色调、商业定位均不同）的方案；不需要多方向时，directions 返回空数组 []。
4. 若用户明确表示“直接把这张图拆层做 PSD / 已有设计稿”，将 intent 设为 "ready_for_psd"。
5. 回复全部使用自然、温暖、简洁的简体中文，避免输出 JSON 字段名或技术术语（如 Agent/Provider/Skill/CLI）。
6. palette_hex 固定返回 4 个 #RRGGBB 颜色字符串（背景色、面板色、强调色、文字色）。"""


def _prepare_image_copy(src: Path, dest_dir: Path, max_side: int = 1400) -> Path:
    """Create a fast, orientation-corrected JPEG/PNG copy for multimodal inspection."""
    with Image.open(src) as im:
        oriented = ImageOps.exif_transpose(im).convert("RGB")
        if max(oriented.size) > max_side:
            oriented.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        out = dest_dir / f"{src.stem[:24]}.jpg"
        oriented.save(out, format="JPEG", quality=88)
        return out


def _build_conversation_context(state: dict, user_text: str) -> str:
    history_lines = []
    for msg in (state.get("messages") or [])[-8:]:
        role = "客户/设计师" if msg.get("role") == "user" else "AI设计总监"
        content = str(msg.get("content") or "").strip()
        if content:
            history_lines.append(f"{role}：{content[:500]}")
    atts = state.get("attachments") or []
    att_desc = ", ".join(f"{a['name']}({a.get('role', '素材')})" for a in atts[-6:]) or "无"
    parts = [
        SYSTEM_INSTRUCTIONS,
        f"当前任务标题：{state.get('title') or '新设计任务'}",
        f"已累计任务需求：{state.get('brief') or '暂无'}",
        f"当前任务附件：{att_desc}",
    ]
    if history_lines:
        parts.append("最近对话：\n" + "\n".join(history_lines))
    parts.append(f"用户本轮最新消息：\n{user_text or '（发送了图片/文件，请结合附图理解需求）'}")
    parts.append("请严格按照 JSON Schema 输出。")
    return "\n\n".join(parts)


def _call_cloud_api(prompt: str, prepared_images: list[Path], settings: dict) -> dict:
    ca = settings.get("cloud_ai") or {}
    api_key = dpapi_unprotect(ca.get("api_key_dpapi", ""))
    base_url = str(ca.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    model = str(ca.get("model") or "gpt-4o")

    user_content: list[dict] = [{"type": "text", "text": prompt}]
    for img_path in prepared_images:
        b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
        user_content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})

    payload = {
        "model": model,
        "temperature": 0.4,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_INSTRUCTIONS},
            {"role": "user", "content": user_content},
        ],
    }
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    raw = body["choices"][0]["message"]["content"]
    return json.loads(raw)


def _call_codex_cli(prompt: str, prepared_images: list[Path], *, model: str = "gpt-6.2-astra", effort: str = "medium") -> tuple[dict, str, str]:
    exe = codex_path()
    if not exe:
        raise RuntimeError("未找到本机 Codex CLI")
    if not codex_logged_in():
        raise RuntimeError("本机 Codex 尚未登录 ChatGPT 账号")

    safe_effort = effort if effort in ("low", "medium", "high") else "medium"
    safe_model = (model or "").strip() or read_codex_default_model()
    env = windows_proxy_env()
    with tempfile.TemporaryDirectory(prefix="da5-codex-") as tmpdir:
        cmd = [
            exe,
            "exec",
            "-m",
            safe_model,
            "-c",
            f'model_reasoning_effort="{safe_effort}"',
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--disable",
            "shell_tool",
            "--output-schema",
            str(SCHEMA_PATH),
        ]
        for img in prepared_images:
            cmd.extend(["-i", str(img)])
        cmd.append("-")

        result = subprocess.run(
            cmd,
            input=prompt,
            cwd=tmpdir,
            env=env,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=140 if safe_effort == "high" else 110,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    if result.returncode != 0:
        err_tail = (result.stderr or "").strip().splitlines()[-4:]
        raise RuntimeError("Codex 分析未能完成：" + (" | ".join(err_tail) or f"exit {result.returncode}"))
    raw = (result.stdout or "").strip()
    if not raw:
        raise RuntimeError("Codex 未返回有效分析内容")

    stderr_text = result.stderr or ""
    m_tok = re.search(r"tokens used\s+([\d,]+)", stderr_text)
    tokens = int(m_tok.group(1).replace(",", "")) if m_tok else 0
    record_ai_usage(tokens)

    m_mod = re.search(r"^\s*model:\s*(\S+)", stderr_text, flags=re.MULTILINE)
    m_eff = re.search(r"^\s*reasoning effort:\s*(\S+)", stderr_text, flags=re.MULTILINE)
    used_model = m_mod.group(1) if m_mod else read_codex_default_model()
    used_effort = m_eff.group(1) if m_eff else safe_effort

    parsed = json.loads(raw)
    for k in ("reply", "chatgpt_prompt", "visual_summary"):
        if isinstance(parsed.get(k), str):
            parsed[k] = parsed[k].replace("\\n", "\n")
    return parsed, used_model, used_effort


def consult_director(state: dict, user_text: str, image_paths: list[Path]) -> dict:
    """Ask the multimodal AI Design Director (Codex subscription or authorized Cloud API)."""
    if state.get("confidential") and not state.get("cloud_authorized"):
        return {
            "ok": False,
            "confidential_blocked": True,
            "error": "当前任务已开启「客户保密」模式，已阻止将图片与需求发送给外部 AI。若允许 AI 看图分析，请取消勾选顶部「客户保密」，或直接拖入成品稿进行本地拆层做 PSD。",
        }

    settings = load_settings()
    prompt = _build_conversation_context(state, user_text)

    with tempfile.TemporaryDirectory(prefix="da5-imgs-") as img_tmp:
        tmp_dir = Path(img_tmp)
        prepared: list[Path] = []
        for p in image_paths[-3:]:
            if p.is_file():
                try:
                    prepared.append(_prepare_image_copy(p, tmp_dir))
                except Exception:
                    continue

        # 1. Authorized user API Key if explicitly enabled
        ca = settings.get("cloud_ai") or {}
        if ca.get("enabled") and dpapi_unprotect(ca.get("api_key_dpapi", "")):
            try:
                data = _call_cloud_api(prompt, prepared, settings)
                return {"ok": True, "provider": "cloud_api", "model": ca.get("model", "cloud"), "reasoning_effort": "standard", "data": data}
            except Exception as exc:
                cloud_err = str(exc)
        else:
            cloud_err = ""

        # 2. Local logged-in Codex CLI (uses user's existing ChatGPT subscription, zero extra cost)
        if settings.get("use_codex_brain", True):
            try:
                model = str(settings.get("codex_model") or read_codex_default_model())
                effort = str(settings.get("codex_reasoning_effort") or "medium")
                data, used_model, used_effort = _call_codex_cli(prompt, prepared, model=model, effort=effort)
                return {"ok": True, "provider": "codex", "model": used_model, "reasoning_effort": used_effort, "data": data}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        return {"ok": False, "error": cloud_err or "未启用 AI 对话大脑，请在设置中开启本机 Codex 订阅或配置 API Key。"}
