/* Design Agent 5.0 Minimalist Conversational Desktop Frontend */
(() => {
  const $ = (id) => document.getElementById(id);

  let currentTaskId = null;
  let currentTask = null;
  let pendingAttachmentIds = [];
  let replaceTargetAttId = null;
  let searchTimer = null;
  let isSending = false;
  let isUploading = false;
  let expandedArchives = new Set();

  function toast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  function esc(s) {
    return String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  async function api(url, opts = {}) {
    const resp = await fetch(url, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `请求失败 (${resp.status})`);
    return data;
  }

  const EFFORT_LABELS = { low: "低（省额度）", medium: "中（均衡）", high: "高（深度）", standard: "标准" };

  async function loadQuota() {
    try {
      const q = await api("/api/quota");
      const eff = q.reasoning_effort || "medium";
      const mod = q.active_model || "gpt-6.2-astra";
      if ($("modelSelect") && Array.isArray(q.available_models) && q.available_models.length) {
        $("modelSelect").innerHTML = q.available_models
          .map((m) => `<option value="${esc(m.slug)}">${esc(m.label)}</option>`)
          .join("");
        $("modelSelect").value = mod;
      }
      if ($("effortSelect")) $("effortSelect").value = eff;
      if ($("quotaModelInfo")) {
        $("quotaModelInfo").textContent = `模型：${mod} · 思考：${EFFORT_LABELS[eff] || eff}`;
      }
      const wrap = $("quotaBars");
      if (!q.available) {
        wrap.innerHTML = `<div class="quota-empty">暂无 Codex 会话记录，发起一次对话后自动显示</div>`;
        return;
      }
      const rows = [];
      if (q.primary) {
        const pct = Math.min(100, Math.max(0, Number(q.primary.used_percent || 0)));
        const cls = pct >= 85 ? "danger" : pct >= 65 ? "warn" : "";
        rows.push(`
          <div>
            <div class="quota-row-top"><span>5小时额度 · 已用 ${pct}%</span><span>${esc(q.primary.reset_label || "")}</span></div>
            <div class="quota-track"><div class="quota-fill ${cls}" style="width:${pct}%"></div></div>
          </div>
        `);
      }
      if (q.secondary) {
        const pct = Math.min(100, Math.max(0, Number(q.secondary.used_percent || 0)));
        const cls = pct >= 85 ? "danger" : pct >= 65 ? "warn" : "";
        rows.push(`
          <div>
            <div class="quota-row-top"><span>7天总额度 · 已用 ${pct}%</span><span>${esc(q.secondary.reset_label || "")}</span></div>
            <div class="quota-track"><div class="quota-fill ${cls}" style="width:${pct}%"></div></div>
          </div>
        `);
      }
      wrap.innerHTML = rows.join("");
    } catch {
      $("quotaBars").innerHTML = `<div class="quota-empty">额度信息暂不可用</div>`;
    }
  }

  // --- Task List & Navigation ---
  async function loadTasks(query = "") {
    const data = await api(`/api/tasks?q=${encodeURIComponent(query)}`);
    const list = $("taskList");
    list.innerHTML = "";
    if (!data.tasks.length) {
      list.innerHTML = `<div class="task-list-empty">暂无历史任务</div>`;
      return;
    }
    const delSvg = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`;
    for (const t of data.tasks) {
      const item = document.createElement("div");
      const dotCls = t.stage === "completed" || t.stage === "delivered" ? "done" : t.stage === "producing" || t.stage === "analyzing" ? "active" : "";
      item.className = `task-item ${t.id === currentTaskId ? "active" : ""}`;
      item.innerHTML = `
        <span class="task-status-dot ${dotCls}"></span>
        <div class="task-item-meta">
          <div class="task-item-title">${esc(t.title)}</div>
          <div class="task-item-sub">${esc(t.stage_label)}</div>
        </div>
        <button class="task-item-del" title="删除任务" type="button">${delSvg}</button>
      `;
      item.onclick = () => selectTask(t.id);
      item.querySelector(".task-item-del").onclick = async (e) => {
        e.stopPropagation();
        await api(`/api/tasks/${t.id}`, { method: "DELETE" });
        if (currentTaskId === t.id) {
          currentTaskId = null;
          currentTask = null;
          renderView();
        }
        loadTasks($("taskSearch").value);
      };
      list.appendChild(item);
    }
  }

  async function createNewTask() {
    if (isSending) return;
    pendingAttachmentIds = [];
    currentTaskId = null;
    currentTask = null;
    renderView();
    loadTasks($("taskSearch").value);
    $("composerInput").focus();
  }

  async function ensureActiveTask() {
    if (currentTaskId && currentTask) return currentTaskId;
    const task = await api("/api/tasks", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) });
    currentTaskId = task.id;
    currentTask = task;
    loadTasks($("taskSearch").value);
    return task.id;
  }

  async function selectTask(taskId) {
    currentTaskId = taskId;
    pendingAttachmentIds = [];
    currentTask = await api(`/api/tasks/${taskId}`);
    renderView();
    loadTasks($("taskSearch").value);
  }

  // --- Attachment Management (with ZIP grouping + upload progress) ---
  function buildSingleChip(att) {
    const chip = document.createElement("div");
    chip.className = `att-chip ${att.sensitive ? "sensitive" : ""}`;
    const thumbHtml = att.thumb_rel
      ? `<img class="att-thumb" src="/api/tasks/${currentTaskId}/files/${att.thumb_rel}" alt="" />`
      : `<div class="att-thumb">${esc(att.ext.replace(".", "").toUpperCase() || "FILE")}</div>`;
    const refreshSvg = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/></svg>`;
    const closeSvg = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`;
    chip.innerHTML = `
      ${thumbHtml}
      <div class="att-info">
        <div class="att-name" title="${esc(att.name)}">${esc(att.name)}</div>
        <div class="att-sub">${esc(att.size_label)} · ${esc(att.role)}${att.sensitive ? " · 保密提醒" : ""}</div>
      </div>
      <div class="att-actions">
        <button class="att-btn btn-reup" title="重新上传替换" type="button">${refreshSvg}</button>
        <button class="att-btn btn-del-att" title="删除附件" type="button">${closeSvg}</button>
      </div>
    `;
    chip.querySelector(".btn-del-att").onclick = async () => {
      const res = await api(`/api/tasks/${currentTaskId}/attachments/${att.id}`, { method: "DELETE" });
      pendingAttachmentIds = pendingAttachmentIds.filter((id) => id !== att.id);
      currentTask = res.task;
      renderAttachmentStrip();
    };
    chip.querySelector(".btn-reup").onclick = () => {
      replaceTargetAttId = att.id;
      $("replaceFileInput").click();
    };
    return chip;
  }

  function renderAttachmentStrip() {
    const strip = $("attachmentStrip");
    const atts = (currentTask?.attachments || []).filter((a) => pendingAttachmentIds.includes(a.id));
    if (!atts.length) {
      strip.classList.add("hidden");
      strip.innerHTML = "";
      return;
    }
    strip.classList.remove("hidden");
    strip.innerHTML = "";

    const singles = [];
    const archives = new Map();
    for (const att of atts) {
      if (att.source_archive) {
        if (!archives.has(att.source_archive)) archives.set(att.source_archive, []);
        archives.get(att.source_archive).push(att);
      } else {
        singles.push(att);
      }
    }

    for (const [zipName, children] of archives.entries()) {
      const box = document.createElement("div");
      box.className = "att-zip-card";
      const totalBytes = children.reduce((sum, c) => sum + Number(c.bytes || 0), 0);
      const sizeStr = totalBytes < 1024 * 1024 ? `${(totalBytes / 1024).toFixed(1)} KB` : `${(totalBytes / (1024 * 1024)).toFixed(1)} MB`;
      const isOpen = expandedArchives.has(zipName);
      const zipSvg = `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 8v13H3V8"/><path d="M1 3h22v5H1z"/><path d="M10 12h4"/></svg>`;
      const closeZipSvg = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`;
      box.innerHTML = `
        <div class="att-zip-head">
          <div class="att-thumb" style="background:rgba(0,113,227,0.14);color:#0071e3;">${zipSvg}</div>
          <div class="att-info">
            <div class="att-name" title="${esc(zipName)}">${esc(zipName)}（已自动解包 ${children.length} 个素材）</div>
            <div class="att-sub">共 ${sizeStr} · 如需整体使用直接发送即可</div>
          </div>
          <div class="att-actions">
            <button class="btn-tool btn-toggle-zip" type="button" style="padding:3px 9px;font-size:11px;">${isOpen ? "收起明细" : "查看明细"}</button>
            <button class="att-btn btn-del-zip" title="删除整个压缩包素材" type="button">${closeZipSvg}</button>
          </div>
        </div>
        <div class="att-zip-children ${isOpen ? "" : "hidden"}"></div>
      `;
      const childWrap = box.querySelector(".att-zip-children");
      if (isOpen) {
        for (const c of children) childWrap.appendChild(buildSingleChip(c));
      }
      box.querySelector(".btn-toggle-zip").onclick = () => {
        if (expandedArchives.has(zipName)) expandedArchives.delete(zipName);
        else expandedArchives.add(zipName);
        renderAttachmentStrip();
      };
      box.querySelector(".btn-del-zip").onclick = async () => {
        for (const c of children) {
          const res = await api(`/api/tasks/${currentTaskId}/attachments/${c.id}`, { method: "DELETE" });
          pendingAttachmentIds = pendingAttachmentIds.filter((id) => id !== c.id);
          currentTask = res.task;
        }
        renderAttachmentStrip();
      };
      strip.appendChild(box);
    }

    for (const att of singles) {
      strip.appendChild(buildSingleChip(att));
    }
  }

  function showUploadProgress(pct, label) {
    $("uploadProgressWrap").classList.remove("hidden");
    $("uploadProgressText").textContent = label;
    $("uploadProgressPct").textContent = `${Math.round(pct)}%`;
    $("uploadProgressFill").style.width = `${Math.min(100, Math.max(0, pct))}%`;
  }

  function hideUploadProgress() {
    $("uploadProgressWrap").classList.add("hidden");
    $("uploadProgressFill").style.width = "0%";
  }

  async function uploadFileList(fileList) {
    if (!fileList || !fileList.length || isUploading) return;
    isUploading = true;
    $("btnAttach").disabled = true;
    try {
      const tid = await ensureActiveTask();
      const filesArr = [...fileList];
      const namesPreview = filesArr.length === 1 ? filesArr[0].name : `${filesArr.length} 个文件`;
      showUploadProgress(5, `正在上传 ${namesPreview}...`);

      const form = new FormData();
      for (const f of filesArr) form.append("files", f);

      const res = await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", `/api/tasks/${tid}/upload`);
        xhr.upload.onprogress = (ev) => {
          if (ev.lengthComputable && ev.total > 0) {
            const pct = Math.min(99, (ev.loaded / ev.total) * 100);
            showUploadProgress(pct, pct >= 99 ? `正在解压并校验 ${namesPreview}...` : `正在上传 ${namesPreview}...`);
          }
        };
        xhr.onload = () => {
          try {
            const data = JSON.parse(xhr.responseText || "{}");
            if (xhr.status >= 200 && xhr.status < 300) resolve(data);
            else reject(new Error(data.error || `上传失败 (${xhr.status})`));
          } catch {
            reject(new Error("上传响应解析失败"));
          }
        };
        xhr.onerror = () => reject(new Error("上传连接中断，请重试"));
        xhr.send(form);
      });

      showUploadProgress(100, "导入完成");
      currentTask = res.task;
      const added = res.uploaded || [];
      for (const item of added) pendingAttachmentIds.push(item.id);
      renderView();
      if (added.length === 0) {
        toast("文件已存在于当前任务中，已自动跳过重复导入");
      } else {
        toast(`已成功导入 ${added.length} 个文件`);
      }
    } finally {
      isUploading = false;
      $("btnAttach").disabled = false;
      setTimeout(hideUploadProgress, 700);
    }
  }

  async function triggerClipboardRead() {
    const tid = await ensureActiveTask();
    const res = await api(`/api/tasks/${tid}/clipboard`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) });
    if (res.captured && res.captured.length) {
      currentTask = res.task;
      for (const item of res.captured) pendingAttachmentIds.push(item.id);
      renderView();
      toast(`已从剪贴板导入 ${res.captured.length} 项内容`);
      return true;
    }
    return false;
  }

  // --- Rendering Conversation & Cards ---
  function renderView() {
    const task = currentTask;
    const hasMessages = Boolean(task && task.messages && task.messages.length);

    $("taskHeader").classList.toggle("hidden", !task);
    $("homeHero").classList.toggle("hidden", hasMessages);
    $("chatStream").classList.toggle("hidden", !hasMessages);
    $("composerWrap").classList.toggle("home-mode", !hasMessages);

    if (!task) {
      $("progressBanner").classList.add("hidden");
      renderAttachmentStrip();
      return;
    }

    $("taskTitleInput").value = task.title || "";
    const pill = $("taskStagePill");
    pill.textContent = task.stage_label || "";
    pill.className = "stage-pill " + (task.stage === "completed" || task.stage === "delivered" ? "done" : task.stage === "producing" ? "active" : "");
    $("confidentialCheck").checked = Boolean(task.confidential);

    const canOpenCanvas = Boolean(task.canvas?.layers?.length || task.drafts?.length);
    $("btnOpenCanvas").classList.toggle("hidden", !canOpenCanvas);

    const showProg = task.stage === "producing" || task.stage === "analyzing" || task.stage === "researching" || task.is_producing;
    $("progressBanner").classList.toggle("hidden", !showProg);
    if (showProg) $("progressText").textContent = task.progress_message || task.stage_label || "正在处理...";

    renderAttachmentStrip();
    if (hasMessages) renderMessages(task);
    window.DesignCanvas.updateTask(task);
  }

  function renderMessages(task) {
    const stream = $("chatStream");
    stream.innerHTML = "";
    for (const msg of task.messages || []) {
      const row = document.createElement("div");
      row.className = `msg-row ${msg.role}`;
      const bubble = document.createElement("div");
      bubble.className = "msg-bubble";
      bubble.innerHTML = esc(msg.content).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
      row.appendChild(bubble);

      if (msg.attachments && msg.attachments.length) {
        const attsWrap = document.createElement("div");
        attsWrap.className = "msg-atts";
        for (const a of msg.attachments) {
          if (a.thumb_rel) {
            const img = document.createElement("img");
            img.className = "msg-att-thumb";
            img.src = `/api/tasks/${task.id}/files/${a.thumb_rel}`;
            img.title = `${a.name} (${a.size_label})`;
            attsWrap.appendChild(img);
          } else {
            const pill = document.createElement("span");
            pill.className = "qa-badge";
            pill.textContent = `${a.name} (${a.size_label})`;
            attsWrap.appendChild(pill);
          }
        }
        row.appendChild(attsWrap);
      }

      if (msg.card_type) {
        const card = buildCard(task, msg.card_type, msg.card_data || {});
        if (card) row.appendChild(card);
      }
      const aiMeta = msg.card_data?.ai_meta;
      if (msg.role === "assistant" && aiMeta?.model) {
        const metaEl = document.createElement("div");
        metaEl.className = "msg-meta";
        metaEl.textContent = `${aiMeta.model} · 思考强度：${EFFORT_LABELS[aiMeta.reasoning_effort] || aiMeta.reasoning_effort || "低"}`;
        row.appendChild(metaEl);
      }
      stream.appendChild(row);
    }

    // Interrupted task recovery banner
    if (task.stage === "interrupted") {
      const rec = document.createElement("div");
      rec.className = "card-box";
      rec.innerHTML = `
        <div><strong>检测到未完成的制作进度</strong></div>
        <div style="color:var(--muted);font-size:12px;margin-top:4px;">已完整恢复您的对话、素材与已完成图层，点击即可继续完成（不会重复生成已完成的文件）。</div>
        <div class="card-actions"><button class="btn-primary btn-resume" type="button">继续制作 PSD</button></div>
      `;
      rec.querySelector(".btn-resume").onclick = async () => {
        const res = await api(`/api/tasks/${task.id}/resume`, { method: "POST" });
        currentTask = res.task;
        renderView();
      };
      stream.appendChild(rec);
    }

    stream.scrollTop = stream.scrollHeight;
  }

  function buildCard(task, type, data) {
    const box = document.createElement("div");
    box.className = "card-box";

    if (type === "analysis_and_directions") {
      const a = data.analysis || {};
      const dirs = data.directions || [];
      const research = data.research || [];
      box.innerHTML = `
        <div class="analysis-grid">
          <div class="kv-chip"><div class="kv-label">设计类型</div><div class="kv-val">${esc(a.design_type)}</div></div>
          <div class="kv-chip"><div class="kv-label">画布尺寸</div><div class="kv-val">${esc(a.dimensions)} px</div></div>
          <div class="kv-chip"><div class="kv-label">目标平台</div><div class="kv-val">${esc(a.platform)}</div></div>
          <div class="kv-chip"><div class="kv-label">已收到素材</div><div class="kv-val">${a.image_count || 0} 张图片</div></div>
        </div>
        ${(a.missing_questions || []).length ? `<div class="qa-warn">可补充信息：${esc(a.missing_questions.join(" "))}</div>` : ""}
        ${research.length ? `<div style="font-size:12px;color:var(--muted);margin-top:8px;">视觉研究与版权提示：${esc(research[research.length - 1].takeaway)}</div>` : ""}
        <div class="directions-grid">
          ${dirs.map((d) => `
            <div class="dir-card ${task.selected_direction_id === d.id ? "selected" : ""}">
              <img src="/api/tasks/${task.id}/files/${d.preview_rel}" alt="${esc(d.name)}" />
              <div class="dir-card-body">
                <div class="dir-name">${esc(d.name)}</div>
                <div class="dir-desc">${esc(d.composition)}<br/>适用：${esc(d.positioning)}</div>
                <button class="btn-primary btn-choose-dir" data-dir="${esc(d.id)}" type="button">${task.selected_direction_id === d.id ? "已选择此方向" : "选择此方向"}</button>
              </div>
            </div>
          `).join("")}
        </div>
      `;
      box.querySelectorAll(".btn-choose-dir").forEach((btn) => {
        btn.onclick = async () => {
          const res = await api(`/api/tasks/${task.id}/direction`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ direction_id: btn.dataset.dir }),
          });
          currentTask = res.task;
          renderView();
        };
      });
      return box;
    }

    if (type === "chatgpt_bridge") {
      box.innerHTML = `
        <div style="font-weight:600;">发给 ChatGPT 的视觉生图提示词</div>
        ${data.visual_summary ? `<div class="visual-summary-box"><strong>图片识别要点：</strong>${esc(data.visual_summary)}</div>` : ""}
        <div class="prompt-box">${esc(data.prompt)}</div>
        <div style="font-size:12px;color:var(--muted);">出图后右键<strong>复制图片</strong>，回到这里按 <strong>Ctrl+V</strong> 即可自动准备制作 PSD。</div>
        <div class="card-actions">
          <button class="btn-primary btn-copy-open-gpt" type="button">复制提示词并打开 ChatGPT</button>
          <button class="btn-secondary btn-copy-prompt" type="button">仅复制提示词</button>
          <button class="btn-secondary btn-import-draft-file" type="button">导入已保存的设计图</button>
        </div>
      `;
      box.querySelector(".btn-copy-open-gpt").onclick = async () => {
        await navigator.clipboard.writeText(data.prompt || "");
        await api("/api/open-chatgpt", { method: "POST" });
        toast("已复制提示词并打开 ChatGPT，出图后直接 Ctrl+V 粘贴回来即可");
      };
      box.querySelector(".btn-copy-prompt").onclick = async () => {
        await navigator.clipboard.writeText(data.prompt || "");
        toast("已复制提示词，请粘贴到 ChatGPT 生成设计图后直接拖入或 Ctrl+V 粘贴回来");
      };
      box.querySelector(".btn-import-draft-file").onclick = () => $("fileInput").click();
      return box;
    }

    if (type === "director_reply") {
      const actions = data.quick_actions || [];
      box.innerHTML = `
        ${data.visual_summary ? `<div class="visual-summary-box"><strong>画面理解：</strong>${esc(data.visual_summary)}</div>` : ""}
        ${(data.questions || []).length ? `<div style="font-size:13px;margin-bottom:6px;">${data.questions.map((q) => `• ${esc(q)}`).join("<br/>")}</div>` : ""}
        <div class="quick-actions-row">
          ${actions.map((act) => `<button class="chip-btn btn-quick-act" data-text="${esc(act)}" type="button">${esc(act)}</button>`).join("")}
          ${data.has_images ? `<button class="btn-secondary btn-direct-psd" type="button">直接把原图拆层做 PSD</button>` : ""}
        </div>
      `;
      box.querySelectorAll(".btn-quick-act").forEach((btn) => {
        btn.onclick = () => sendMessageText(btn.dataset.text || "");
      });
      const directBtn = box.querySelector(".btn-direct-psd");
      if (directBtn) {
        directBtn.onclick = async () => {
          const res = await api(`/api/tasks/${task.id}/import-latest-draft`, { method: "POST" });
          currentTask = res.task;
          renderView();
        };
      }
      return box;
    }

    if (type === "ai_unavailable") {
      box.innerHTML = `
        <div class="qa-warn">${esc(data.error || "连接异常")}</div>
        <div class="card-actions">
          <button class="btn-primary btn-retry-ai" type="button">重试 AI 看图分析</button>
          <button class="btn-secondary btn-open-gpt-fallback" type="button">直接打开 ChatGPT 网页版</button>
          ${data.has_images ? `<button class="btn-secondary btn-direct-psd" type="button">直接把原图拆层做 PSD</button>` : ""}
        </div>
      `;
      box.querySelector(".btn-retry-ai").onclick = () => sendMessageText(data.retry_text || "请继续分析我的需求");
      box.querySelector(".btn-open-gpt-fallback").onclick = () => api("/api/open-chatgpt", { method: "POST" });
      const directBtn = box.querySelector(".btn-direct-psd");
      if (directBtn) {
        directBtn.onclick = async () => {
          const res = await api(`/api/tasks/${task.id}/import-latest-draft`, { method: "POST" });
          currentTask = res.task;
          renderView();
        };
      }
      return box;
    }

    if (type === "draft_review") {
      const d = data.draft || {};
      box.innerHTML = `
        <img class="draft-preview-img" src="/api/tasks/${task.id}/files/${d.thumb_rel || d.rel_path}" alt="设计稿" />
        <div class="qa-badges">
          <span class="qa-badge">${esc(d.version_label)}</span>
          <span class="qa-badge">${d.width} × ${d.height} px</span>
          <span class="qa-badge">${esc(d.source_label)}</span>
        </div>
        <div class="card-actions">
          <button class="btn-primary btn-approve-produce" type="button">确认定稿，开始制作 PSD</button>
          <button class="btn-secondary btn-open-canvas-card" type="button">打开画布检查细节</button>
        </div>
      `;
      box.querySelector(".btn-approve-produce").onclick = async () => {
        const res = await api(`/api/tasks/${task.id}/produce`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ draft_id: d.id }),
        });
        currentTask = res.task;
        renderView();
      };
      box.querySelector(".btn-open-canvas-card").onclick = () => window.DesignCanvas.open(currentTask);
      return box;
    }

    if (type === "series_review") {
      const items = task.series_items || data.items || [];
      box.innerHTML = `
        <div style="font-weight:600;">系列多图预览（共 ${items.length} 张独立设计稿）</div>
        <div class="series-grid">
          ${items.map((it) => `
            <div class="series-card">
              <img src="/api/tasks/${task.id}/files/${it.thumb_rel}" alt="${esc(it.title)}" />
              <div class="series-card-title">${esc(it.title)}</div>
              <div style="font-size:11px;color:var(--muted);">${it.width}×${it.height}</div>
            </div>
          `).join("")}
        </div>
        <div class="card-actions">
          <button class="btn-primary btn-approve-series" type="button">全部定稿，开始批量制作 PSD</button>
        </div>
      `;
      box.querySelector(".btn-approve-series").onclick = async () => {
        const res = await api(`/api/tasks/${task.id}/produce`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) });
        currentTask = res.task;
        renderView();
      };
      return box;
    }

    if (type === "canvas_updated") {
      box.innerHTML = `
        <img class="draft-preview-img" src="/api/tasks/${task.id}/files/${data.preview_rel}?t=${Date.now()}" alt="更新预览" />
        <div class="card-actions">
          <button class="btn-secondary btn-open-canvas-card" type="button">打开画布继续调整</button>
          <button class="btn-primary btn-reexport" type="button">按当前画布生成 PSD</button>
        </div>
      `;
      box.querySelector(".btn-open-canvas-card").onclick = () => window.DesignCanvas.open(currentTask);
      box.querySelector(".btn-reexport").onclick = async () => {
        const res = await api(`/api/tasks/${task.id}/produce`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ force_rebuild: true }) });
        currentTask = res.task;
        renderView();
      };
      return box;
    }

    if (type === "delivery") {
      const deliv = data.deliverables || task.deliverables || {};
      const qa = data.qa || deliv.qa || {};
      box.innerHTML = `
        <img class="draft-preview-img" src="/api/tasks/${task.id}/files/${deliv.png_rel}?t=${Date.now()}" alt="最终预览" />
        <div class="qa-badges">
          <span class="qa-badge">总图层：${qa.total_psd_layers || 0}</span>
          <span class="qa-badge">独立主体/装饰：${qa.object_layers || 0}</span>
          <span class="qa-badge">可改字原生文字：${(qa.native_editable_texts || []).length}</span>
          <span class="qa-badge">画面相似度：${qa.similarity_pct || 0}%</span>
        </div>
        ${deliv.public_dir ? `<div style="font-size:12px;color:var(--muted);margin-bottom:6px;">保存位置：<code>${esc(deliv.public_dir)}</code></div>` : ""}
        ${(qa.warnings || []).map((w) => `<div class="qa-warn">⚠ ${esc(w)}</div>`).join("")}
        <div class="card-actions">
          <button class="btn-primary btn-open-psd" type="button">在 Photoshop 中打开 PSD</button>
          <button class="btn-secondary btn-open-folder" type="button">打开交付文件夹</button>
          <button class="btn-secondary btn-open-canvas-card" type="button">在画布中查看图层</button>
          ${deliv.defect_map_rel ? `<button class="btn-secondary btn-open-defects" type="button">查看质检标注图</button>` : ""}
          <button class="btn-secondary btn-confirm-deliv" type="button">${task.delivery_confirmed ? "✓ 已确认交付" : "确认交付"}</button>
        </div>
      `;
      box.querySelector(".btn-open-psd").onclick = () => api("/api/open-path", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ task_id: task.id, rel_path: deliv.public_psd || deliv.psd_rel, mode: "photoshop" }) });
      box.querySelector(".btn-open-folder").onclick = () => api("/api/open-path", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ task_id: task.id, rel_path: deliv.public_dir || deliv.folder_rel, mode: "folder" }) });
      box.querySelector(".btn-open-canvas-card").onclick = () => window.DesignCanvas.open(currentTask);
      const defBtn = box.querySelector(".btn-open-defects");
      if (defBtn) defBtn.onclick = () => api("/api/open-path", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ task_id: task.id, rel_path: deliv.defect_map_rel, mode: "default" }) });
      box.querySelector(".btn-confirm-deliv").onclick = async () => {
        currentTask = await api(`/api/tasks/${task.id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ delivery_confirmed: true }) });
        renderView();
        loadTasks($("taskSearch").value);
        toast("已标记本订单交付完成");
      };
      return box;
    }

    if (type === "series_delivery") {
      const items = task.series_items || data.items || [];
      const pubDir = task.deliverables?.public_dir || "";
      box.innerHTML = `
        <div style="font-weight:600;">系列批量交付文件（共 ${items.length} 份独立 PSD 与 PNG）</div>
        ${pubDir ? `<div style="font-size:12px;color:var(--muted);margin:6px 0;">保存位置：<code>${esc(pubDir)}</code></div>` : ""}
        <div class="series-grid">
          ${items.map((it) => `
            <div class="series-card">
              <img src="/api/tasks/${task.id}/files/${it.deliverables?.png_rel || it.thumb_rel}" alt="${esc(it.title)}" />
              <div class="series-card-title">${esc(it.title)}</div>
              <div style="font-size:11px;color:var(--green);">✓ PSD + PNG 已就绪</div>
              <button class="btn-tool btn-open-panel-psd" data-psd="${esc(it.deliverables?.psd_rel || "")}" type="button">打开 PSD</button>
            </div>
          `).join("")}
        </div>
        <div class="card-actions">
          <button class="btn-primary btn-open-series-folder" type="button">打开全部交付文件夹</button>
          <button class="btn-secondary btn-confirm-deliv" type="button">${task.delivery_confirmed ? "✓ 已确认交付" : "确认全部交付"}</button>
        </div>
      `;
      box.querySelectorAll(".btn-open-panel-psd").forEach((btn) => {
        btn.onclick = () => api("/api/open-path", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ task_id: task.id, rel_path: btn.dataset.psd, mode: "photoshop" }) });
      });
      box.querySelector(".btn-open-series-folder").onclick = () => api("/api/open-path", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ task_id: task.id, rel_path: pubDir || "series", mode: "folder" }) });
      box.querySelector(".btn-confirm-deliv").onclick = async () => {
        currentTask = await api(`/api/tasks/${task.id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ delivery_confirmed: true }) });
        renderView();
        loadTasks($("taskSearch").value);
        toast("已确认全部系列稿交付完成");
      };
      return box;
    }

    if (type === "production_error") {
      box.innerHTML = `
        <div class="qa-warn">${esc(data.error || "制作中断")}</div>
        <div class="card-actions"><button class="btn-primary btn-retry" type="button">重试制作 PSD</button></div>
      `;
      box.querySelector(".btn-retry").onclick = async () => {
        const res = await api(`/api/tasks/${task.id}/resume`, { method: "POST" });
        currentTask = res.task;
        renderView();
      };
      return box;
    }
    return null;
  }

  // --- Send Message (with strict single-flight lock + instant optimistic thinking UI) ---
  async function sendMessageText(text, attIds = []) {
    if (isSending) return;
    isSending = true;
    const tid = await ensureActiveTask();
    $("btnSend").disabled = true;
    document.querySelectorAll(".btn-quick-act, .btn-choose-dir").forEach((b) => { b.disabled = true; });
    $("progressBanner").classList.remove("hidden");
    $("progressText").textContent = "AI 设计总监正在看图分析您的需求，请稍候...";

    // Show immediate optimistic user message + thinking indicator so user never double-clicks
    $("homeHero").classList.add("hidden");
    $("chatStream").classList.remove("hidden");
    $("composerWrap").classList.remove("home-mode");
    const stream = $("chatStream");
    if (text) {
      const uRow = document.createElement("div");
      uRow.className = "msg-row user";
      uRow.innerHTML = `<div class="msg-bubble">${esc(text)}</div>`;
      stream.appendChild(uRow);
    }
    const thinkRow = document.createElement("div");
    thinkRow.className = "msg-row assistant";
    thinkRow.innerHTML = `<div class="msg-thinking"><div class="spinner"></div><span>正在思考并整理方案，请稍候（无需重复点击）...</span></div>`;
    stream.appendChild(thinkRow);
    stream.scrollTop = stream.scrollHeight;

    try {
      const res = await api(`/api/tasks/${tid}/message`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, attachment_ids: attIds }),
      });
      currentTask = res.task;
      renderView();
      loadTasks($("taskSearch").value);
      loadQuota();
    } catch (err) {
      toast(err.message);
      renderView();
    } finally {
      isSending = false;
      $("btnSend").disabled = false;
      document.querySelectorAll(".btn-quick-act, .btn-choose-dir").forEach((b) => { b.disabled = false; });
    }
  }

  async function handleSend() {
    const input = $("composerInput");
    const text = input.value.trim();
    if (!text && !pendingAttachmentIds.length) return;
    const attIds = [...pendingAttachmentIds];
    input.value = "";
    input.style.height = "auto";
    pendingAttachmentIds = [];
    renderAttachmentStrip();
    await sendMessageText(text, attIds);
  }

  // --- Settings Modal ---
  async function openSettings() {
    const s = await api("/api/settings");
    $("setUseCodex").checked = s.use_codex_brain !== false;
    $("setCloudEnabled").checked = Boolean(s.cloud_ai?.enabled);
    $("setCloudUrl").value = s.cloud_ai?.base_url || "";
    $("setCloudModel").value = s.cloud_ai?.model || "";
    $("setCloudKey").value = "";
    $("keyStatusText").textContent = s.cloud_ai?.has_api_key ? `当前已加密保存密钥：${s.cloud_ai.api_key_masked}` : "当前未配置云端 API 密钥（保持零费用模式）";
    $("setShowLogs").checked = Boolean(s.show_advanced_logs);

    const env = s.environment || {};
    $("envStatusGrid").innerHTML = [
      ["Codex 多模态对话", env.codex_ready ? "已登录就绪" : "未检测到登录", env.codex_ready],
      ["Photoshop 2026", env.photoshop_ready ? "已就绪" : "未找到", env.photoshop_ready],
      ["MobileSAM 拆层", env.mobilesam_ready ? "已就绪" : "未就绪", env.mobilesam_ready],
      ["LaMa 背景修复", env.lama_ready ? "已就绪" : "回退标准修补", env.lama_ready],
      ["PP-OCRv5 识别", env.ppocr_ready ? "已就绪" : "使用系统 OCR", env.ppocr_ready],
    ]
      .map(([k, v, ok]) => `<div class="env-item"><strong>${k}</strong><div class="env-status-line"><span class="env-dot ${ok ? "" : "fallback"}"></span><span>${v}</span></div></div>`)
      .join("");

    const logsBox = $("techLogsBox");
    logsBox.classList.toggle("hidden", !s.show_advanced_logs);
    if (s.show_advanced_logs && currentTask?.logs?.length) {
      logsBox.textContent = currentTask.logs.map((l) => `[${l.at}] ${l.level}: ${l.message}`).join("\n");
    } else {
      logsBox.textContent = "暂无执行日志";
    }
    $("settingsModal").classList.remove("hidden");
  }

  async function saveSettingsModal() {
    const payload = {
      use_codex_brain: $("setUseCodex").checked,
      cloud_ai: {
        enabled: $("setCloudEnabled").checked,
        base_url: $("setCloudUrl").value.trim(),
        model: $("setCloudModel").value.trim(),
      },
      show_advanced_logs: $("setShowLogs").checked,
    };
    const keyVal = $("setCloudKey").value.trim();
    if (keyVal) payload.cloud_ai.api_key = keyVal;
    await api("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    $("settingsModal").classList.add("hidden");
    toast("设置已保存");
  }

  // --- Global Events: Drag & Drop, Real Ctrl+V Clipboard, SSE ---
  function wireEvents() {
    $("btnNewTask").onclick = createNewTask;
    $("taskSearch").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => loadTasks($("taskSearch").value), 180);
    });
    $("btnSettings").onclick = openSettings;
    $("btnRefreshQuota").onclick = loadQuota;
    $("btnCloseSettings").onclick = () => $("settingsModal").classList.add("hidden");
    $("btnSaveSettings").onclick = saveSettingsModal;
    $("btnOpenCanvas").onclick = () => currentTask && window.DesignCanvas.open(currentTask);
    $("btnOpenChatGpt").onclick = () => api("/api/open-chatgpt", { method: "POST" });
    $("modelSelect").addEventListener("change", async () => {
      const codex_model = $("modelSelect").value;
      await api("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ codex_model }),
      });
      toast(`已切换 AI 设计总监模型为：${codex_model}`);
      loadQuota();
    });
    $("effortSelect").addEventListener("change", async () => {
      const eff = $("effortSelect").value;
      await api("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ codex_reasoning_effort: eff }),
      });
      toast(`已切换 AI 思考强度为：${EFFORT_LABELS[eff] || eff}`);
      loadQuota();
    });

    $("taskTitleInput").addEventListener("change", async () => {
      if (!currentTaskId) return;
      currentTask = await api(`/api/tasks/${currentTaskId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: $("taskTitleInput").value }),
      });
      loadTasks($("taskSearch").value);
    });

    $("confidentialCheck").addEventListener("change", async () => {
      if (!currentTaskId) return;
      currentTask = await api(`/api/tasks/${currentTaskId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confidential: $("confidentialCheck").checked }),
      });
      toast($("confidentialCheck").checked ? "已开启客户保密模式：禁止自动上传云端" : "已关闭客户保密限制");
    });

    document.querySelectorAll(".chip-btn").forEach((btn) => {
      btn.onclick = () => {
        $("composerInput").value = btn.dataset.prompt || "";
        $("composerInput").focus();
      };
    });

    $("btnAttach").onclick = () => $("fileInput").click();
    $("fileInput").onchange = async (e) => {
      await uploadFileList(e.target.files);
      e.target.value = "";
    };
    $("replaceFileInput").onchange = async (e) => {
      const f = e.target.files?.[0];
      if (f && replaceTargetAttId && currentTaskId) {
        const form = new FormData();
        form.append("file", f);
        const res = await api(`/api/tasks/${currentTaskId}/attachments/${replaceTargetAttId}/replace`, { method: "POST", body: form });
        pendingAttachmentIds = pendingAttachmentIds.filter((id) => id !== replaceTargetAttId);
        for (const item of res.uploaded || []) pendingAttachmentIds.push(item.id);
        currentTask = res.task;
        renderAttachmentStrip();
        toast(`已替换为 ${f.name}`);
      }
      replaceTargetAttId = null;
      e.target.value = "";
    };

    $("btnPasteClipboard").onclick = async () => {
      try {
        const ok = await triggerClipboardRead();
        if (!ok) toast("剪贴板中暂未检测到图片或文件");
      } catch (err) {
        toast(err.message);
      }
    };

    $("btnSend").onclick = handleSend;
    $("composerInput").addEventListener("input", function () {
      this.style.height = "auto";
      this.style.height = Math.min(160, this.scrollHeight) + "px";
    });
    $("composerInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        handleSend();
      }
    });

    // True Ctrl+V paste handler: handles browser files/images AND falls back to native Win32 clipboard for Explorer/WeChat/Snipping Tool
    window.addEventListener("paste", async (e) => {
      if (document.activeElement === $("taskSearch") || document.activeElement === $("taskTitleInput")) return;
      const items = e.clipboardData?.items ? [...e.clipboardData.items] : [];
      const files = [];
      for (const it of items) {
        if (it.kind === "file") {
          const f = it.getAsFile();
          if (f) files.push(f);
        }
      }
      if (files.length) {
        e.preventDefault();
        await uploadFileList(files);
        if (currentTask?.stage === "awaiting_draft" && !$("composerInput").value.trim()) {
          await handleSend();
        }
        return;
      }
      // If clipboard has no text (e.g., Windows Explorer file copy or native screenshot), ask backend Win32 reader
      const text = e.clipboardData?.getData("text/plain") || "";
      if (!text) {
        e.preventDefault();
        try {
          const ok = await triggerClipboardRead();
          if (ok && currentTask?.stage === "awaiting_draft" && !$("composerInput").value.trim()) {
            await handleSend();
          }
        } catch (err) {
          toast(err.message);
        }
      }
    });

    // Full-window Drag & Drop
    let dragCounter = 0;
    window.addEventListener("dragenter", (e) => {
      e.preventDefault();
      dragCounter++;
      $("dropOverlay").classList.remove("hidden");
    });
    window.addEventListener("dragleave", (e) => {
      e.preventDefault();
      dragCounter = Math.max(0, dragCounter - 1);
      if (dragCounter === 0) $("dropOverlay").classList.add("hidden");
    });
    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("drop", async (e) => {
      e.preventDefault();
      dragCounter = 0;
      $("dropOverlay").classList.add("hidden");
      if (e.dataTransfer?.files?.length) {
        try {
          await uploadFileList(e.dataTransfer.files);
          if (currentTask?.stage === "awaiting_draft" && !$("composerInput").value.trim()) {
            await handleSend();
          }
        } catch (err) {
          toast(err.message);
        }
      }
    });

    // SSE live updates
    const sse = new EventSource("/api/events");
    sse.addEventListener("task_progress", (ev) => {
      const payload = JSON.parse(ev.data);
      if (payload.task_id === currentTaskId && currentTask) {
        currentTask.stage = payload.stage;
        currentTask.progress_message = payload.message;
        $("progressBanner").classList.remove("hidden");
        $("progressText").textContent = payload.message;
        $("taskStagePill").textContent = payload.message;
      }
    });
    sse.addEventListener("task_updated", async (ev) => {
      const payload = JSON.parse(ev.data);
      loadTasks($("taskSearch").value);
      if (payload.task_id === currentTaskId) {
        currentTask = await api(`/api/tasks/${currentTaskId}`);
        renderView();
      }
    });
  }

  window.addEventListener("DOMContentLoaded", async () => {
    window.DesignCanvas.init({
      onRefreshTask: (t) => {
        currentTask = t;
        renderView();
      },
      toast,
    });
    wireEvents();
    await loadTasks();
    loadQuota();
    renderView();
  });
})();
