"""Local aiohttp HTTP + SSE server for Design Agent 5.0."""
from __future__ import annotations

import asyncio
import json
import mimetypes
import os
from pathlib import Path
import subprocess
import webbrowser

from aiohttp import web

from .batch import approve_series_items, edit_series_panel_layer
from .canvas import apply_canvas_edit, restore_canvas_version
from .config import DELIVERIES_DIR, FRONTEND_DIR, ensure_dirs, load_settings, photoshop_path, public_settings, save_settings
from .intake import delete_attachment, grab_windows_clipboard, ingest_bytes, replace_attachment
from .production_queue import EventBus, ProductionQueue
from .quota import read_codex_quota
from .storage import TaskStore, publish_delivery_files
from .workflow import approve_draft, handle_user_turn, import_draft, select_direction


def create_app(store: TaskStore | None = None) -> web.Application:
    ensure_dirs()
    task_store = store or TaskStore()
    recovered = task_store.recover_interrupted_tasks()
    for _summary in task_store.list_tasks():
        if _summary.get("has_deliverables"):
            try:
                _st = task_store.load(_summary["id"])
                if not (_st.get("deliverables") or {}).get("public_dir"):
                    publish_delivery_files(task_store, _summary["id"])
            except Exception:
                pass
    bus = EventBus()
    queue = ProductionQueue(task_store, bus)

    app = web.Application(client_max_size=512 * 1024 * 1024)
    app["store"] = task_store
    app["bus"] = bus
    app["queue"] = queue
    app["recovered_tasks"] = recovered
    active_chats: set[str] = set()

    async def on_startup(_app):
        bus.bind_loop(asyncio.get_running_loop())

    app.on_startup.append(on_startup)

    # --- Static Frontend ---
    async def index(_request):
        return web.FileResponse(FRONTEND_DIR / "index.html")

    async def static_file(request):
        rel = request.match_info["path"]
        target = (FRONTEND_DIR / rel).resolve()
        if not target.is_relative_to(FRONTEND_DIR.resolve()) or not target.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(target)

    # --- Settings ---
    async def get_settings(_request):
        return web.json_response(public_settings(load_settings()))

    async def get_quota(_request):
        return web.json_response(read_codex_quota())

    async def update_settings(request):
        payload = await request.json()
        return web.json_response(public_settings_wrap(payload))

    def public_settings_wrap(payload: dict) -> dict:
        return save_settings(payload)

    # --- Tasks ---
    async def list_tasks(request):
        q = request.query.get("q", "")
        return web.json_response({"tasks": task_store.list_tasks(q)})

    async def create_task(request):
        body = {}
        if request.can_read_body:
            try:
                body = await request.json()
            except Exception:
                body = {}
        task = task_store.create_task(
            title=body.get("title") or "新设计任务",
            confidential=bool(body.get("confidential", False)),
        )
        bus.publish("task_created", {"task_id": task["id"]})
        return web.json_response(task)

    async def get_task(request):
        tid = request.match_info["id"]
        try:
            data = task_store.load(tid)
        except FileNotFoundError:
            raise web.HTTPNotFound(text="任务不存在")
        data["is_producing"] = queue.is_running(tid)
        return web.json_response(data)

    async def patch_task(request):
        tid = request.match_info["id"]
        body = await request.json()
        if "title" in body:
            task_store.rename_task(tid, body["title"])
        if "confidential" in body:
            task_store.save(tid, lambda s: {**s, "confidential": bool(body["confidential"])})
        if "cloud_authorized" in body:
            task_store.save(tid, lambda s: {**s, "cloud_authorized": bool(body["cloud_authorized"])})
        if "delivery_confirmed" in body:
            confirmed = bool(body["delivery_confirmed"])
            task_store.save(
                tid,
                lambda s: {
                    **s,
                    "delivery_confirmed": confirmed,
                    "stage": "delivered" if confirmed else s.get("stage", "completed"),
                },
            )
        bus.publish("task_updated", {"task_id": tid})
        return web.json_response(task_store.load(tid))

    async def remove_task(request):
        tid = request.match_info["id"]
        if queue.is_running(tid):
            return web.json_response({"error": "任务正在制作 PSD，请稍候完成后再删除"}, status=409)
        task_store.delete_task(tid)
        bus.publish("task_deleted", {"task_id": tid})
        return web.json_response({"ok": True})

    # --- Task Asset Files Serving ---
    async def serve_task_file(request):
        tid = request.match_info["id"]
        rel = request.match_info["path"]
        tdir = task_store.task_dir(tid).resolve()
        target = (tdir / rel).resolve()
        if not target.is_relative_to(tdir) or not target.is_file():
            raise web.HTTPNotFound()
        ctype, _ = mimetypes.guess_type(str(target))
        return web.FileResponse(target, headers={"Content-Type": ctype or "application/octet-stream"})

    # --- Upload / Clipboard / Attachment Delete & Replace ---
    async def upload_files(request):
        tid = request.match_info["id"]
        reader = await request.multipart()
        role = ""
        uploaded: list[dict] = []
        while part := await reader.next():
            if part.name == "role":
                role = (await part.text()).strip()
            elif part.name in ("file", "files"):
                fname = part.filename or "upload.bin"
                data = await part.read(decode=False)
                recs = ingest_bytes(task_store, tid, fname, data, role=role)
                uploaded.extend(recs)
        bus.publish("task_updated", {"task_id": tid})
        return web.json_response({"uploaded": uploaded, "task": task_store.load(tid)})

    async def paste_clipboard(request):
        tid = request.match_info["id"]
        role = "客户素材"
        if request.can_read_body:
            try:
                body = await request.json()
                role = body.get("role") or role
            except Exception:
                pass
        captured = await asyncio.to_thread(grab_windows_clipboard, task_store, tid, role=role)
        bus.publish("task_updated", {"task_id": tid})
        return web.json_response({"captured": captured, "task": task_store.load(tid)})

    async def remove_attachment(request):
        tid = request.match_info["id"]
        att_id = request.match_info["att_id"]
        state = delete_attachment(task_store, tid, att_id)
        bus.publish("task_updated", {"task_id": tid})
        return web.json_response({"task": state})

    async def reupload_attachment(request):
        tid = request.match_info["id"]
        att_id = request.match_info["att_id"]
        reader = await request.multipart()
        uploaded: list[dict] = []
        while part := await reader.next():
            if part.name in ("file", "files"):
                fname = part.filename or "replacement.bin"
                data = await part.read(decode=False)
                uploaded = replace_attachment(task_store, tid, att_id, fname, data)
                break
        bus.publish("task_updated", {"task_id": tid})
        return web.json_response({"uploaded": uploaded, "task": task_store.load(tid)})

    # --- Conversational Workflow ---
    async def send_message(request):
        tid = request.match_info["id"]
        if tid in active_chats:
            return web.json_response({"error": "上一条消息正在回复中，请稍候片刻"}, status=429)
        active_chats.add(tid)
        try:
            body = await request.json()
            text = body.get("text", "")
            att_ids = set(body.get("attachment_ids") or [])
            state = task_store.load(tid)
            new_atts = [a for a in (state.get("attachments") or []) if a["id"] in att_ids] if att_ids else []
            res = await asyncio.to_thread(handle_user_turn, task_store, tid, text, new_attachments=new_atts)
            bus.publish("task_updated", {"task_id": tid})
            return web.json_response({"result": res, "task": task_store.load(tid)})
        finally:
            active_chats.discard(tid)

    async def choose_direction(request):
        tid = request.match_info["id"]
        body = await request.json()
        state = select_direction(task_store, tid, body["direction_id"])
        bus.publish("task_updated", {"task_id": tid})
        return web.json_response({"task": state})

    async def import_draft_route(request):
        tid = request.match_info["id"]
        body = await request.json()
        att_id = body.get("attachment_id")
        state = task_store.load(tid)
        att = next((a for a in (state.get("attachments") or []) if a["id"] == att_id), None)
        if not att:
            return web.json_response({"error": "未找到所选图片附件"}, status=400)
        tdir = task_store.task_dir(tid)
        draft = import_draft(task_store, tid, tdir / att["rel_path"], source_label=body.get("source_label") or "设计稿导入")
        bus.publish("task_updated", {"task_id": tid})
        return web.json_response({"draft": draft, "task": task_store.load(tid)})

    async def approve_and_produce(request):
        tid = request.match_info["id"]
        body = {}
        if request.can_read_body:
            try:
                body = await request.json()
            except Exception:
                body = {}
        state = task_store.load(tid)
        if state.get("series_mode") and state.get("series_items"):
            approve_series_items(task_store, tid, body.get("panel_ids"))
        else:
            approve_draft(task_store, tid, body.get("draft_id"))
        started = queue.enqueue_production(tid, force_rebuild=bool(body.get("force_rebuild", False)))
        return web.json_response({"started": started, "task": task_store.load(tid)})

    async def resume_production(request):
        tid = request.match_info["id"]
        started = queue.enqueue_production(tid, force_rebuild=False)
        return web.json_response({"started": started, "task": task_store.load(tid)})

    # --- Interactive Canvas ---
    async def canvas_edit(request):
        tid = request.match_info["id"]
        body = await request.json()
        res = apply_canvas_edit(
            task_store,
            tid,
            layer_id=body.get("layer_id"),
            instruction=body.get("instruction", ""),
            direct_patch=body.get("patch"),
        )
        bus.publish("task_updated", {"task_id": tid})
        return web.json_response({"result": res, "task": task_store.load(tid)})

    async def canvas_restore(request):
        tid = request.match_info["id"]
        body = await request.json()
        canvas = restore_canvas_version(task_store, tid, body["version_id"])
        bus.publish("task_updated", {"task_id": tid})
        return web.json_response({"canvas": canvas, "task": task_store.load(tid)})

    async def edit_series_panel(request):
        tid = request.match_info["id"]
        panel_id = request.match_info["panel_id"]
        body = await request.json()
        panel = await asyncio.to_thread(edit_series_panel_layer, task_store, tid, panel_id, body["instruction"])
        bus.publish("task_updated", {"task_id": tid})
        return web.json_response({"panel": panel, "task": task_store.load(tid)})

    async def open_chatgpt(_request):
        webbrowser.open("https://chatgpt.com/")
        return web.json_response({"ok": True})

    async def import_latest_draft(request):
        tid = request.match_info["id"]
        state = task_store.load(tid)
        tdir = task_store.task_dir(tid)
        from .intake import IMAGES

        imgs = [a for a in (state.get("attachments") or []) if a.get("ext") in IMAGES]
        if not imgs:
            return web.json_response({"error": "当前任务尚未上传图片"}, status=400)
        draft = import_draft(task_store, tid, tdir / imgs[-1]["rel_path"], source_label="直接拆层制作")
        bus.publish("task_updated", {"task_id": tid})
        return web.json_response({"draft": draft, "task": task_store.load(tid)})

    # --- Open File / Folder in OS (Photoshop / Explorer) ---
    async def open_path(request):
        body = await request.json()
        tid = body["task_id"]
        rel = body["rel_path"]
        mode = body.get("mode", "default")
        tdir = task_store.task_dir(tid).resolve()
        deliv_root = DELIVERIES_DIR.resolve()
        raw_path = Path(rel)
        target = raw_path.resolve() if raw_path.is_absolute() else (tdir / rel).resolve()
        allowed = target.is_relative_to(tdir) or target.is_relative_to(deliv_root)
        if not allowed or not target.exists():
            return web.json_response({"error": "文件或目录不存在"}, status=404)
        if mode == "folder":
            folder = target if target.is_dir() else target.parent
            os.startfile(str(folder))
        elif mode == "photoshop" and target.suffix.lower() == ".psd":
            ps = photoshop_path()
            if ps:
                subprocess.Popen([ps, str(target)], cwd=Path(ps).parent)
            else:
                os.startfile(str(target))
        else:
            os.startfile(str(target))
        return web.json_response({"ok": True})

    # --- SSE Live Events ---
    async def sse_events(request):
        resp = web.StreamResponse(
            status=200,
            reason="OK",
            headers={
                "Content-Type": "text/event-stream",
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            },
        )
        await resp.prepare(request)
        q = bus.subscribe()
        try:
            await resp.write(f"event: ready\ndata: {json.dumps({'recovered': app['recovered_tasks']})}\n\n".encode("utf-8"))
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=20.0)
                    payload = f"event: {msg['event']}\ndata: {json.dumps(msg['data'], ensure_ascii=False)}\n\n"
                    await resp.write(payload.encode("utf-8"))
                except asyncio.TimeoutError:
                    await resp.write(b": heartbeat\n\n")
        except (asyncio.CancelledError, ConnectionResetError):
            pass
        finally:
            bus.unsubscribe(q)
        return resp

    # Error middleware returning friendly JSON
    @web.middleware
    async def json_error_mw(request, handler):
        try:
            return await handler(request)
        except web.HTTPException:
            raise
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    app.middlewares.append(json_error_mw)
    app.router.add_get("/", index)
    app.router.add_get("/api/events", sse_events)
    app.router.add_get("/api/settings", get_settings)
    app.router.add_get("/api/quota", get_quota)
    app.router.add_post("/api/settings", update_settings)
    app.router.add_get("/api/tasks", list_tasks)
    app.router.add_post("/api/tasks", create_task)
    app.router.add_get("/api/tasks/{id}", get_task)
    app.router.add_patch("/api/tasks/{id}", patch_task)
    app.router.add_delete("/api/tasks/{id}", remove_task)
    app.router.add_get("/api/tasks/{id}/files/{path:.*}", serve_task_file)
    app.router.add_post("/api/tasks/{id}/upload", upload_files)
    app.router.add_post("/api/tasks/{id}/clipboard", paste_clipboard)
    app.router.add_delete("/api/tasks/{id}/attachments/{att_id}", remove_attachment)
    app.router.add_post("/api/tasks/{id}/attachments/{att_id}/replace", reupload_attachment)
    app.router.add_post("/api/tasks/{id}/message", send_message)
    app.router.add_post("/api/tasks/{id}/direction", choose_direction)
    app.router.add_post("/api/tasks/{id}/draft", import_draft_route)
    app.router.add_post("/api/tasks/{id}/produce", approve_and_produce)
    app.router.add_post("/api/tasks/{id}/resume", resume_production)
    app.router.add_post("/api/tasks/{id}/canvas/edit", canvas_edit)
    app.router.add_post("/api/tasks/{id}/canvas/restore", canvas_restore)
    app.router.add_post("/api/tasks/{id}/series/{panel_id}/edit", edit_series_panel)
    app.router.add_post("/api/tasks/{id}/import-latest-draft", import_latest_draft)
    app.router.add_post("/api/open-chatgpt", open_chatgpt)
    app.router.add_post("/api/open-path", open_path)
    app.router.add_get("/{path:.*}", static_file)
    return app
