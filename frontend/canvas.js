/* Interactive Canvas Drawer: zoom, pan, layer selection/drag, split compare, NL edits, version restore */
window.DesignCanvas = (() => {
  const els = {
    drawer: () => document.getElementById("canvasDrawer"),
    viewport: () => document.getElementById("canvasViewport"),
    stage: () => document.getElementById("canvasStage"),
    baseImg: () => document.getElementById("canvasBaseImg"),
    overlays: () => document.getElementById("canvasOverlayBoxes"),
    layerList: () => document.getElementById("layerList"),
    zoomLabel: () => document.getElementById("zoomLabel"),
    versionSelect: () => document.getElementById("canvasVersionSelect"),
    btnRestore: () => document.getElementById("btnRestoreVersion"),
    compareLayer: () => document.getElementById("compareLayer"),
    compareOrigImg: () => document.getElementById("compareOriginalImg"),
    compareSlider: () => document.getElementById("compareSlider"),
    nlInput: () => document.getElementById("canvasNlInput"),
    confirmBar: () => document.getElementById("canvasConfirmBar"),
    confirmText: () => document.getElementById("canvasConfirmText"),
  };

  let state = {
    task: null,
    selectedLayerId: null,
    zoom: 1,
    panX: 0,
    panY: 0,
    compareOn: false,
    comparePct: 50,
    pendingPatches: {},
    onRefreshTask: null,
    toast: null,
  };

  function hasPendingEdits() {
    return Object.keys(state.pendingPatches).length > 0;
  }

  function updateConfirmBar() {
    const bar = els.confirmBar();
    if (!bar) return;
    const keys = Object.keys(state.pendingPatches);
    bar.classList.toggle("hidden", keys.length === 0);
    if (keys.length > 0) {
      const names = keys.map((k) => state.pendingPatches[k].label).slice(0, 3).join("、");
      els.confirmText().textContent = `已预览调整 ${keys.length} 项（${names}），确认后才会正式保存`;
    }
  }

  function effectiveLayer(l) {
    const pending = state.pendingPatches[l.id];
    return pending ? { ...l, ...pending.patch } : l;
  }

  function applyTransform() {
    const stage = els.stage();
    if (!stage) return;
    stage.style.transform = `translate(${state.panX}px, ${state.panY}px) scale(${state.zoom})`;
    els.zoomLabel().textContent = `${Math.round(state.zoom * 100)}%`;
  }

  function fitToScreen() {
    const task = state.task;
    const vp = els.viewport();
    if (!task || !vp) return;
    const cw = task.canvas?.width || task.width || 1200;
    const ch = task.canvas?.height || task.height || 1600;
    const vw = Math.max(300, vp.clientWidth - 48);
    const vh = Math.max(300, vp.clientHeight - 48);
    const scale = Math.min(1, vw / cw, vh / ch);
    const stage = els.stage();
    stage.style.width = `${cw}px`;
    stage.style.height = `${ch}px`;
    state.zoom = Math.max(0.12, scale);
    state.panX = 0;
    state.panY = 0;
    applyTransform();
  }

  function renderLayers() {
    const task = state.task;
    const canvas = task?.canvas || {};
    const layers = canvas.layers || [];
    const list = els.layerList();
    const overlays = els.overlays();
    list.innerHTML = "";
    overlays.innerHTML = "";

    const ordered = [...layers].reverse();
    for (const rawLayer of ordered) {
      const l = effectiveLayer(rawLayer);
      if (l.reference) continue;
      const row = document.createElement("div");
      const isPending = Boolean(state.pendingPatches[l.id]);
      row.className = `layer-row ${l.id === state.selectedLayerId ? "selected" : ""} ${isPending ? "pending" : ""}`;
      const kindTag =
        l.type === "text"
          ? "原生文字 · 可改字"
          : l.editable_kind === "art_text_raster"
            ? "艺术字 · 可移动"
            : l.editable_kind === "background"
              ? "背景底板"
              : "独立图层 · 可移动";
      const eyeOpenSvg = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>`;
      const eyeOffSvg = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/><path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/><line x1="1" y1="1" x2="23" y2="23"/></svg>`;
      row.innerHTML = `
        <button class="layer-eye" title="显示/隐藏">${l.visible === false ? eyeOffSvg : eyeOpenSvg}</button>
        <div class="layer-row-info">
          <div class="layer-row-name">${escapeHtml(l.name || "图层")}${isPending ? " · 待确认" : ""}</div>
          <div class="layer-row-sub">${escapeHtml(l.group || "")} · ${kindTag}</div>
        </div>
      `;
      row.querySelector(".layer-eye").onclick = (ev) => {
        ev.stopPropagation();
        stageLayerPatch(l.id, l.name || "图层", { visible: l.visible === false });
      };
      row.onclick = () => {
        state.selectedLayerId = l.id;
        renderLayers();
      };
      list.appendChild(row);

      if (l.visible !== false && l.editable_kind !== "background") {
        const box = document.createElement("div");
        box.className = `layer-hitbox ${l.id === state.selectedLayerId ? "selected" : ""}`;
        const bw = l.width || (l.type === "text" ? Math.max(120, (l.text || "").length * (l.size || 24)) : 180);
        const bh = l.height || (l.type === "text" ? Math.round((l.size || 24) * 1.4) : 140);
        const bx = l.x || 0;
        const by = l.type === "text" ? Math.max(0, (l.y || 40) - (l.size || 24)) : (l.y || 0);
        box.style.left = `${bx}px`;
        box.style.top = `${by}px`;
        box.style.width = `${bw}px`;
        box.style.height = `${bh}px`;

        box.onmousedown = (ev) => {
          ev.stopPropagation();
          state.selectedLayerId = l.id;
          renderLayers();
          const startX = ev.clientX;
          const startY = ev.clientY;
          const origX = l.x || 0;
          const origY = l.y || 0;
          const onMove = (mv) => {
            const dx = Math.round((mv.clientX - startX) / state.zoom);
            const dy = Math.round((mv.clientY - startY) / state.zoom);
            box.style.left = `${origX + dx}px`;
            box.style.top = `${(l.type === "text" ? Math.max(0, origY - (l.size || 24)) : origY) + dy}px`;
          };
          const onUp = (up) => {
            window.removeEventListener("mousemove", onMove);
            window.removeEventListener("mouseup", onUp);
            const dx = Math.round((up.clientX - startX) / state.zoom);
            const dy = Math.round((up.clientY - startY) / state.zoom);
            if (Math.abs(dx) > 2 || Math.abs(dy) > 2) {
              stageLayerPatch(l.id, l.name || "图层", { x: origX + dx, y: origY + dy });
            }
          };
          window.addEventListener("mousemove", onMove);
          window.addEventListener("mouseup", onUp);
        };
        overlays.appendChild(box);
      }
    }
    updateConfirmBar();
  }

  function renderVersions() {
    const sel = els.versionSelect();
    const versions = state.task?.canvas?.versions || [];
    sel.innerHTML = "";
    [...versions].reverse().forEach((v, idx) => {
      const opt = document.createElement("option");
      opt.value = v.id;
      opt.textContent = `${v.id} · ${v.label}`;
      if (idx === 0) opt.selected = true;
      sel.appendChild(opt);
    });
    els.btnRestore().classList.toggle("hidden", versions.length <= 1);
  }

  function renderCompare() {
    const cl = els.compareLayer();
    if (!state.compareOn) {
      cl.classList.add("hidden");
      return;
    }
    const drafts = state.task?.drafts || [];
    const active = drafts.find((d) => d.id === state.task?.approved_draft_id) || drafts[drafts.length - 1];
    if (!active) {
      cl.classList.add("hidden");
      return;
    }
    els.compareOrigImg().src = `/api/tasks/${state.task.id}/files/${active.rel_path}?t=${Date.now()}`;
    cl.classList.remove("hidden");
    cl.style.clipPath = `inset(0 ${100 - state.comparePct}% 0 0)`;
    els.compareSlider().style.left = `${state.comparePct}%`;
  }

  function stageLayerPatch(layerId, layerName, patch) {
    const prev = state.pendingPatches[layerId]?.patch || {};
    state.pendingPatches[layerId] = {
      label: layerName.slice(0, 14),
      patch: { ...prev, ...patch },
    };
    renderLayers();
  }

  async function commitPendingEdits() {
    const entries = Object.entries(state.pendingPatches);
    if (!entries.length || !state.task) return;
    for (const [layerId, item] of entries) {
      await patchLayer(layerId, item.patch);
    }
    state.pendingPatches = {};
    updateConfirmBar();
    state.toast?.(`已确认并保存 ${entries.length} 项画布修改`);
  }

  function cancelPendingEdits() {
    state.pendingPatches = {};
    renderLayers();
    state.toast?.("已取消并还原到未修改位置");
  }

  async function patchLayer(layerId, patch) {
    const resp = await fetch(`/api/tasks/${state.task.id}/canvas/edit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ layer_id: layerId, patch }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "画布修改失败");
    state.task = data.task;
    refreshView(false);
    if (state.onRefreshTask) state.onRefreshTask(data.task);
  }

  async function applyNlEdit() {
    const input = els.nlInput();
    const text = input.value.trim();
    if (!text || !state.task) return;
    const resp = await fetch(`/api/tasks/${state.task.id}/canvas/edit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ layer_id: state.selectedLayerId, instruction: text }),
    });
    const data = await resp.json();
    if (!resp.ok) {
      state.toast?.(data.error || "修改失败");
      return;
    }
    input.value = "";
    state.task = data.task;
    state.toast?.(data.result?.summary || "已更新画布");
    refreshView(false);
    if (state.onRefreshTask) state.onRefreshTask(data.task);
  }

  function refreshView(refit = true) {
    const task = state.task;
    if (!task) return;
    const previewRel = task.canvas?.preview_rel || task.deliverables?.png_rel || task.drafts?.[task.drafts.length - 1]?.rel_path;
    if (previewRel) {
      els.baseImg().src = `/api/tasks/${task.id}/files/${previewRel}?t=${Date.now()}`;
    }
    renderLayers();
    renderVersions();
    renderCompare();
    if (refit) fitToScreen();
  }

  function escapeHtml(s) {
    return String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function init({ onRefreshTask, toast }) {
    state.onRefreshTask = onRefreshTask;
    state.toast = toast;

    document.getElementById("btnCloseCanvas").onclick = () => {
      if (hasPendingEdits()) {
        cancelPendingEdits();
      }
      els.drawer().classList.add("hidden");
    };
    document.getElementById("btnConfirmCanvasEdits").onclick = commitPendingEdits;
    document.getElementById("btnCancelCanvasEdits").onclick = cancelPendingEdits;
    document.getElementById("btnZoomIn").onclick = () => { state.zoom = Math.min(4, state.zoom * 1.2); applyTransform(); };
    document.getElementById("btnZoomOut").onclick = () => { state.zoom = Math.max(0.1, state.zoom / 1.2); applyTransform(); };
    document.getElementById("btnZoomFit").onclick = fitToScreen;
    document.getElementById("btnToggleCompare").onclick = () => {
      state.compareOn = !state.compareOn;
      renderCompare();
    };
    document.getElementById("btnCanvasNlApply").onclick = applyNlEdit;
    els.nlInput().addEventListener("keydown", (e) => {
      if (e.key === "Enter") applyNlEdit();
    });

    document.getElementById("btnRestoreVersion").onclick = async () => {
      const vid = els.versionSelect().value;
      if (!vid || !state.task) return;
      const resp = await fetch(`/api/tasks/${state.task.id}/canvas/restore`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version_id: vid }),
      });
      const data = await resp.json();
      if (resp.ok) {
        state.task = data.task;
        state.toast?.(`已恢复至版本 ${vid}`);
        refreshView(false);
        state.onRefreshTask?.(data.task);
      }
    };

    document.getElementById("btnRebuildPsd").onclick = async () => {
      if (!state.task) return;
      const resp = await fetch(`/api/tasks/${state.task.id}/produce`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ force_rebuild: true }),
      });
      const data = await resp.json();
      if (resp.ok) {
        els.drawer().classList.add("hidden");
        state.toast?.("已开始按当前画布重新生成 PSD...");
        state.onRefreshTask?.(data.task);
      } else {
        state.toast?.(data.error || "无法生成 PSD");
      }
    };

    const vp = els.viewport();
    vp.addEventListener("wheel", (e) => {
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.1 : 0.9;
      state.zoom = Math.max(0.1, Math.min(4, state.zoom * factor));
      applyTransform();
    }, { passive: false });

    vp.addEventListener("mousedown", (e) => {
      if (e.target !== vp && e.target !== els.baseImg()) return;
      const sx = e.clientX - state.panX;
      const sy = e.clientY - state.panY;
      const onMove = (mv) => {
        state.panX = mv.clientX - sx;
        state.panY = mv.clientY - sy;
        applyTransform();
      };
      const onUp = () => {
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });

    els.compareSlider().addEventListener("mousedown", (e) => {
      e.stopPropagation();
      const rect = els.stage().getBoundingClientRect();
      const onMove = (mv) => {
        state.comparePct = Math.max(2, Math.min(98, ((mv.clientX - rect.left) / rect.width) * 100));
        renderCompare();
      };
      const onUp = () => {
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });
  }

  function open(task) {
    state.task = task;
    state.selectedLayerId = null;
    state.pendingPatches = {};
    els.drawer().classList.remove("hidden");
    refreshView(true);
  }

  function updateTask(task) {
    state.task = task;
    if (!els.drawer().classList.contains("hidden")) {
      refreshView(false);
    }
  }

  return { init, open, updateTask };
})();
