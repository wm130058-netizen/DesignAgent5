"""Resource-aware background production queue with single-Photoshop lock, SSE broadcasting, and resume safety."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import threading
import traceback

from .batch import approve_series_items, produce_single_panel
from .canvas import sync_canvas_layers
from .engine.photoshop import export_to_photoshop
from .engine.qa import run_commercial_qa
from .engine.separator import decompose_image
from .storage import TaskStore, publish_delivery_files


class EventBus:
    """Thread-safe SSE event broadcaster."""

    def __init__(self):
        self._subscribers: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def publish(self, event: str, data: dict) -> None:
        loop = self._loop
        if not loop or loop.is_closed():
            return
        with self._lock:
            targets = list(self._subscribers)
        for q in targets:
            def _put(queue=q, payload={"event": event, "data": data}):
                if queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                queue.put_nowait(payload)

            loop.call_soon_threadsafe(_put)


class ProductionQueue:
    """Executes single and batch PSD production safely in background threads."""

    def __init__(self, store: TaskStore, bus: EventBus):
        self.store = store
        self.bus = bus
        self._photoshop_sem = threading.Semaphore(1)
        self._active_tasks: set[str] = set()
        self._guard = threading.Lock()

    def is_running(self, task_id: str) -> bool:
        with self._guard:
            return task_id in self._active_tasks

    def enqueue_production(self, task_id: str, *, force_rebuild: bool = False) -> bool:
        with self._guard:
            if task_id in self._active_tasks:
                return False
            self._active_tasks.add(task_id)

        t = threading.Thread(
            target=self._run_worker,
            args=(task_id, force_rebuild),
            daemon=True,
            name=f"da5-prod-{task_id[:12]}",
        )
        t.start()
        return True

    def _emit_progress(self, task_id: str, message: str) -> None:
        self.store.set_stage(task_id, "producing", message)
        self.store.append_log(task_id, "INFO", message)
        self.bus.publish("task_progress", {"task_id": task_id, "stage": "producing", "message": message})

    def _run_worker(self, task_id: str, force_rebuild: bool) -> None:
        try:
            state = self.store.load(task_id)
            if state.get("series_mode") and state.get("series_items"):
                self._produce_series(task_id, force_rebuild=force_rebuild)
            else:
                self._produce_single(task_id, force_rebuild=force_rebuild)
        except Exception as exc:
            err_msg = f"制作过程中出现问题：{exc}"
            self.store.append_log(task_id, "ERROR", traceback.format_exc())
            self.store.set_stage(task_id, "failed", err_msg)
            self.store.append_message(
                task_id,
                "assistant",
                f"PSD 制作未能完成：{exc}\n\n您的设计稿和素材已完整保存，排查后可直接点击重试。",
                card_type="production_error",
                card_data={"error": str(exc)},
            )
            self.bus.publish("task_updated", {"task_id": task_id, "stage": "failed", "error": str(exc)})
        finally:
            with self._guard:
                self._active_tasks.discard(task_id)

    def _produce_single(self, task_id: str, *, force_rebuild: bool) -> None:
        tdir = self.store.task_dir(task_id)
        state = self.store.load(task_id)
        approved_id = state.get("approved_draft_id")
        draft = next((d for d in (state.get("drafts") or []) if d["id"] == approved_id), None)
        if not draft:
            raise ValueError("请先在对话中确认定稿后再开始制作 PSD")

        # Do not duplicate finished deliverables if already completed and valid
        existing = state.get("deliverables") or {}
        if not force_rebuild and existing.get("psd_rel") and (tdir / existing["psd_rel"]).is_file() and (tdir / existing.get("png_rel", "")).is_file():
            self.store.set_stage(task_id, "completed", "制作完成（已复用最新交付文件）")
            self.bus.publish("task_updated", {"task_id": task_id, "stage": "completed"})
            return

        draft_path = tdir / draft["rel_path"]
        sep_dir = tdir / "production" / f"split_{approved_id}"
        out_dir = tdir / "production" / f"export_{approved_id}_{datetime.now().strftime('%H%M%S')}"

        self._emit_progress(task_id, "正在分析已定稿画面与文字结构")

        # If force_rebuild and canvas already has separated layers, export canvas layers directly
        canvas_layers = (state.get("canvas") or {}).get("layers") or []
        has_separated_layers = any(l.get("editable_kind") in ("background", "object_raster", "art_text_raster") for l in canvas_layers)
        if force_rebuild and has_separated_layers:
            layers = canvas_layers
            diagnostics = (existing.get("diagnostics") if isinstance(existing, dict) else {}) or {}
            ref_path = sep_dir / "reference-srgb.png"
            if not ref_path.is_file():
                ref_path = draft_path
        else:
            sep = decompose_image(
                draft_path,
                sep_dir,
                brief=state.get("brief", ""),
                progress_cb=lambda msg: self._emit_progress(task_id, msg),
            )
            layers = sep["layers"]
            diagnostics = sep["diagnostics"]
            ref_path = Path(sep["reference_path"])
            sync_canvas_layers(self.store, task_id, layers, int(draft["width"]), int(draft["height"]), label="自动拆层结果")

        with self._photoshop_sem:
            self._emit_progress(task_id, "正在调用 Photoshop 生成可编辑 PSD")
            export_res = export_to_photoshop(
                layers=layers,
                width=int(draft["width"]),
                height=int(draft["height"]),
                dpi=int(state.get("dpi") or 300),
                output_dir=out_dir,
                progress_cb=lambda msg: self._emit_progress(task_id, msg),
            )

        self._emit_progress(task_id, "正在检查图层可编辑性与交付质量")
        qa = run_commercial_qa(
            reference_path=ref_path,
            reopened_path=Path(export_res["reopened_path"]),
            psd_path=Path(export_res["psd_path"]),
            layers=layers,
            diagnostics=diagnostics,
            output_dir=out_dir,
        )

        deliverables = {
            "psd_rel": Path(export_res["psd_path"]).relative_to(tdir).as_posix(),
            "png_rel": Path(export_res["png_path"]).relative_to(tdir).as_posix(),
            "jpg_rel": Path(export_res["jpg_path"]).relative_to(tdir).as_posix(),
            "zip_rel": Path(export_res["zip_path"]).relative_to(tdir).as_posix(),
            "compare_rel": Path(qa["visual_compare_path"]).relative_to(tdir).as_posix(),
            "move_preview_rel": Path(qa["move_preview_path"]).relative_to(tdir).as_posix(),
            "region_sheet_rel": Path(qa["region_sheet_path"]).relative_to(tdir).as_posix(),
            "defect_map_rel": Path(qa["defect_map_path"]).relative_to(tdir).as_posix() if qa.get("defect_map_path") else "",
            "folder_rel": out_dir.relative_to(tdir).as_posix(),
            "qa": qa,
            "diagnostics": diagnostics,
            "produced_at": datetime.now(timezone.utc).isoformat(),
        }

        self.store.save(
            task_id,
            lambda s: {
                **s,
                "deliverables": deliverables,
                "stage": "completed",
                "progress_message": "制作完成，请验收交付文件",
            },
        )
        published = publish_delivery_files(self.store, task_id)
        if published:
            deliverables = published
        self.store.append_message(
            task_id,
            "assistant",
            f"PSD 制作完成！共生成 **{qa['total_psd_layers']} 个图层**（含 {qa['object_layers']} 个独立主体/装饰层、{len(qa['native_editable_texts'])} 个可编辑原生文字层）。\n\n{qa['summary']}",
            card_type="delivery",
            card_data={"deliverables": deliverables, "qa": qa},
        )
        self.bus.publish("task_updated", {"task_id": task_id, "stage": "completed"})

    def _produce_series(self, task_id: str, *, force_rebuild: bool) -> None:
        approve_series_items(self.store, task_id)
        state = self.store.load(task_id)
        items = state.get("series_items") or []
        total = len(items)
        self._emit_progress(task_id, f"开始批量制作 {total} 张独立系列 PSD")

        for item in items:
            with self._photoshop_sem:
                produce_single_panel(
                    self.store,
                    task_id,
                    item["id"],
                    force_rebuild=force_rebuild,
                    progress_cb=lambda msg: self._emit_progress(task_id, msg),
                )

        updated = self.store.load(task_id)
        final_items = updated.get("series_items") or []
        deliverables = {
            "series": True,
            "count": len(final_items),
            "folder_rel": "series",
            "items": [
                {
                    "id": it["id"],
                    "title": it["title"],
                    "psd_rel": (it.get("deliverables") or {}).get("psd_rel", ""),
                    "png_rel": (it.get("deliverables") or {}).get("png_rel", ""),
                    "qa_status": (it.get("qa") or {}).get("status", ""),
                }
                for it in final_items
            ],
            "produced_at": datetime.now(timezone.utc).isoformat(),
        }
        self.store.save(
            task_id,
            lambda s: {
                **s,
                "deliverables": deliverables,
                "stage": "completed",
                "progress_message": f"已完成全部 {len(final_items)} 张系列图 PSD 制作",
            },
        )
        publish_delivery_files(self.store, task_id)
        self.store.append_message(
            task_id,
            "assistant",
            f"系列批量制作完成！已为本订单输出 **{len(final_items)} 份独立可编辑 PSD 与高清 PNG**，各张文件互不覆盖，可分别打开检查或单独修改。",
            card_type="series_delivery",
            card_data={"items": final_items},
        )
        self.bus.publish("task_updated", {"task_id": task_id, "stage": "completed"})
