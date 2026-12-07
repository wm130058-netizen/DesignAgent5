"""Task persistence, isolation, auto-save, search, and crash recovery."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import threading
from uuid import uuid4

from .config import DELIVERIES_DIR, TASKS_DIR, ensure_dirs, redact_secrets, write_json_atomic

STAGE_LABELS = {
    "created": "等待需求输入",
    "analyzing": "正在分析客户需求",
    "researching": "正在寻找设计参考",
    "directions_ready": "请选择创意方向",
    "awaiting_draft": "正在等待设计稿",
    "draft_review": "等待定稿确认",
    "producing": "正在制作 PSD",
    "completed": "制作完成",
    "delivered": "已确认交付",
    "interrupted": "已中断 · 可恢复继续",
    "failed": "制作遇到问题 · 可重试",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def safe_folder_name(title: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (title or "").strip())
    clean = clean.rstrip(" .")
    return (clean[:48].rstrip(" .")) or "未命名任务"


def delivery_dir_for(store: "TaskStore", task_id: str, title: str, *, deliveries_root: Path | None = None) -> Path | None:
    """Resolve human-readable D:\\DesignAgent5\\交付成品\\<任务名> folder (skipping isolated temp test stores unless explicit)."""
    if deliveries_root is None:
        if store.root != TASKS_DIR.resolve():
            return None
        deliveries_root = DELIVERIES_DIR
    deliveries_root.mkdir(parents=True, exist_ok=True)
    base_name = safe_folder_name(title)
    candidate = deliveries_root / base_name
    marker = candidate / ".task_id"
    if candidate.exists() and marker.is_file() and marker.read_text(encoding="utf-8", errors="ignore").strip() != task_id:
        candidate = deliveries_root / f"{base_name}_{task_id[-6:]}"
    return candidate


def publish_delivery_files(store: "TaskStore", task_id: str, *, deliveries_root: Path | None = None) -> dict | None:
    """Copy produced PSD/PNG/JPG/QA files into D:\\DesignAgent5\\交付成品\\<任务名>\\ for easy user access."""
    state = store.load(task_id)
    deliv = dict(state.get("deliverables") or {})
    if not deliv:
        return None
    dest = delivery_dir_for(store, task_id, state.get("title", ""), deliveries_root=deliveries_root)
    if dest is None:
        return None

    tdir = store.task_dir(task_id)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / ".task_id").write_text(task_id, encoding="utf-8")
    base = safe_folder_name(state.get("title", ""))

    if deliv.get("series"):
        items = state.get("series_items") or []
        for idx, it in enumerate(items, start=1):
            it_deliv = it.get("deliverables") or {}
            p_name = safe_folder_name(it.get("title") or f"第{idx}张")
            for key, suffix in (("psd_rel", ".psd"), ("png_rel", ".png"), ("jpg_rel", ".jpg")):
                rel = it_deliv.get(key)
                if rel and (tdir / rel).is_file():
                    shutil.copy2(tdir / rel, dest / f"{idx:02d}_{p_name}{suffix}")
    else:
        mapping = (
            ("psd_rel", f"{base}.psd"),
            ("png_rel", f"{base}.png"),
            ("jpg_rel", f"{base}.jpg"),
            ("zip_rel", f"{base}_交付包.zip"),
            ("compare_rel", "质检对比图.jpg"),
            ("move_preview_rel", "图层移动测试图.jpg"),
        )
        for key, fname in mapping:
            rel = deliv.get(key)
            if rel and (tdir / rel).is_file():
                shutil.copy2(tdir / rel, dest / fname)
        if (dest / f"{base}.psd").is_file():
            deliv["public_psd"] = str(dest / f"{base}.psd")

    deliv["public_dir"] = str(dest)
    store.save(task_id, lambda s: {**s, "deliverables": deliv})
    return deliv


class TaskStore:
    """Thread-safe isolated per-task persistence manager."""

    def __init__(self, root: Path | None = None):
        if root is None:
            ensure_dirs()
        self.root = (root or TASKS_DIR).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._locks_guard = threading.Lock()
        self._task_locks: dict[str, threading.RLock] = {}

    def _lock_for(self, task_id: str) -> threading.RLock:
        with self._locks_guard:
            lock = self._task_locks.get(task_id)
            if lock is None:
                lock = threading.RLock()
                self._task_locks[task_id] = lock
            return lock

    def task_dir(self, task_id: str) -> Path:
        safe_id = "".join(c for c in task_id if c.isalnum() or c in ("-", "_"))
        if not safe_id or safe_id != task_id:
            raise ValueError("无效的任务编号")
        return self.root / safe_id

    def manifest_path(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "task.json"

    def create_task(self, title: str = "新设计任务", *, confidential: bool = False) -> dict:
        task_id = f"task_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}"
        tdir = self.task_dir(task_id)
        for sub in ("assets", "assets/_thumbs", "directions", "drafts", "series", "production", "history"):
            (tdir / sub).mkdir(parents=True, exist_ok=True)
        ts = now_iso()
        state = {
            "id": task_id,
            "title": (title or "新设计任务").strip()[:60],
            "revision": 0,
            "created_at": ts,
            "updated_at": ts,
            "stage": "created",
            "stage_label": STAGE_LABELS["created"],
            "progress_message": "",
            "brief": "",
            "width": 2400,
            "height": 1600,
            "dpi": 300,
            "confidential": bool(confidential),
            "cloud_authorized": False,
            "attachments": [],
            "brief_analysis": None,
            "research_notes": [],
            "directions": [],
            "selected_direction_id": None,
            "chatgpt_prompt": "",
            "drafts": [],
            "active_draft_id": None,
            "approved_draft_id": None,
            "series_mode": False,
            "series_items": [],
            "canvas": {
                "width": 2400,
                "height": 1600,
                "layers": [],
                "versions": [],
                "preview_rel": "",
            },
            "messages": [],
            "logs": [],
            "deliverables": None,
            "delivery_confirmed": False,
        }
        write_json_atomic(self.manifest_path(task_id), state)
        return state

    def exists(self, task_id: str) -> bool:
        try:
            return self.manifest_path(task_id).is_file()
        except ValueError:
            return False

    def load(self, task_id: str) -> dict:
        with self._lock_for(task_id):
            path = self.manifest_path(task_id)
            if not path.is_file():
                raise FileNotFoundError(f"任务不存在: {task_id}")
            return json.loads(path.read_text(encoding="utf-8-sig"))

    def save(self, task_id: str, updater) -> dict:
        """Load, apply dict or callable updater, snapshot history, and atomically persist."""
        with self._lock_for(task_id):
            current = self.load(task_id)
            updated = updater(json.loads(json.dumps(current))) if callable(updater) else dict(updater)
            updated["id"] = task_id
            updated["updated_at"] = now_iso()
            stage = updated.get("stage", "created")
            updated["stage_label"] = STAGE_LABELS.get(stage, updated.get("stage_label") or stage)
            prev_rev = int(current.get("revision", 0))
            updated["revision"] = prev_rev + 1
            # Keep compact rolling snapshots for crash safety
            hist_dir = self.task_dir(task_id) / "history"
            hist_dir.mkdir(exist_ok=True)
            if prev_rev % 3 == 0:
                write_json_atomic(hist_dir / f"rev_{prev_rev:06d}.json", current)
            write_json_atomic(self.manifest_path(task_id), updated)
            return updated

    def append_message(self, task_id: str, role: str, content: str, *, card_type: str = "", card_data: dict | None = None, attachments: list[dict] | None = None) -> dict:
        msg = {
            "id": uuid4().hex[:12],
            "role": role,
            "content": content,
            "card_type": card_type,
            "card_data": card_data or {},
            "attachments": attachments or [],
            "created_at": now_iso(),
        }

        def _apply(state: dict) -> dict:
            msgs = list(state.get("messages") or [])
            msgs.append(msg)
            state["messages"] = msgs
            return state

        return self.save(task_id, _apply)

    def append_log(self, task_id: str, level: str, message: str) -> dict:
        entry = {
            "at": now_iso(),
            "level": level,
            "message": redact_secrets(message),
        }

        def _apply(state: dict) -> dict:
            logs = list(state.get("logs") or [])
            logs.append(entry)
            state["logs"] = logs[-200:]
            return state

        return self.save(task_id, _apply)

    def set_stage(self, task_id: str, stage: str, progress_message: str = "") -> dict:
        def _apply(state: dict) -> dict:
            state["stage"] = stage
            state["stage_label"] = STAGE_LABELS.get(stage, stage)
            state["progress_message"] = progress_message
            return state

        return self.save(task_id, _apply)

    def list_tasks(self, query: str = "") -> list[dict]:
        q = (query or "").strip().casefold()
        items = []
        if not self.root.is_dir():
            return items
        for child in self.root.iterdir():
            manifest = child / "task.json"
            if not manifest.is_file():
                continue
            try:
                data = json.loads(manifest.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            if q:
                hay = "\n".join([
                    str(data.get("title", "")),
                    str(data.get("brief", "")),
                    " ".join(a.get("name", "") for a in (data.get("attachments") or [])),
                    " ".join(m.get("content", "") for m in (data.get("messages") or [])[-12:]),
                ]).casefold()
                if q not in hay:
                    continue
            items.append({
                "id": data["id"],
                "title": data.get("title", "未命名任务"),
                "stage": data.get("stage", "created"),
                "stage_label": data.get("stage_label", ""),
                "progress_message": data.get("progress_message", ""),
                "updated_at": data.get("updated_at", ""),
                "created_at": data.get("created_at", ""),
                "series_mode": bool(data.get("series_mode")),
                "series_count": len(data.get("series_items") or []),
                "has_deliverables": bool(data.get("deliverables")),
                "delivery_confirmed": bool(data.get("delivery_confirmed")),
                "attachment_count": len(data.get("attachments") or []),
            })
        items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        return items

    def delete_task(self, task_id: str) -> None:
        with self._lock_for(task_id):
            tdir = self.task_dir(task_id)
            if tdir.is_dir():
                shutil.rmtree(tdir, ignore_errors=False)

    def rename_task(self, task_id: str, new_title: str) -> dict:
        clean = (new_title or "").strip()[:60]
        if not clean:
            raise ValueError("任务名称不能为空")
        prev = self.load(task_id)
        old_pub = Path((prev.get("deliverables") or {}).get("public_dir") or "")
        updated = self.save(task_id, lambda s: {**s, "title": clean})
        if old_pub and old_pub.is_dir() and self.root == TASKS_DIR.resolve():
            new_pub = delivery_dir_for(self, task_id, clean)
            if new_pub and new_pub != old_pub and not new_pub.exists():
                try:
                    old_pub.rename(new_pub)
                    publish_delivery_files(self, task_id)
                    updated = self.load(task_id)
                except OSError:
                    pass
        return updated

    def recover_interrupted_tasks(self) -> list[str]:
        """Mark any tasks left mid-production from an unexpected shutdown as safely resumable."""
        recovered = []
        for summary in self.list_tasks():
            tid = summary["id"]
            data = self.load(tid)
            changed = False
            if data.get("stage") in ("producing", "analyzing", "researching"):
                data["stage"] = "interrupted"
                data["stage_label"] = STAGE_LABELS["interrupted"]
                data["progress_message"] = "检测到上次运行中断，已保留进度和已完成素材，可点击继续完成。"
                changed = True
            for item in data.get("series_items") or []:
                if item.get("status") == "producing":
                    item["status"] = "interrupted"
                    changed = True
            if changed:
                self.save(tid, data)
                recovered.append(tid)
        return recovered
