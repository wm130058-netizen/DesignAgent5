# Design Agent 5.0

> **商业级 AI 视觉导演 + 本地高保真可编辑 PSD 生产引擎**
> 一边用对话梳理客户需求、智能看图、输出视觉策划与生图提示词；一边在本机一键将定稿设计图拆解为 **原生可改字 `LayerKind.TEXT` + 独立分组图层 `PSD`**，全程本地运行、零额外额度消耗。

---

## 界面预览

| 欢迎主页 · 极简工作台 | 对话策划与视觉方向卡片 |
| :---: | :---: |
| ![Home Workspace](docs/screenshots/01-home.png) | ![Workflow & Directions](docs/screenshots/02-workflow.png) |

| Pro Dark Studio 画布 · 确认后保存与图层对比 | 设置与本机引擎状态 |
| :---: | :---: |
| ![Dark Canvas Studio](docs/screenshots/03-canvas-dark.png) | ![Settings & Engine Status](docs/screenshots/04-settings.png) |

---

## 核心特性

### 1. AI 商业设计总监工作流
- **多格式素材直入**：支持多图、ZIP 素材包自动安全解包分组（防止路径穿越，重复文件自动去重）、PDF/DOCX/TXT 文案解析，以及真实 **Windows Win32 剪贴板读取**（微信截图 / QQ / 浏览器右键复制图片 / 资源管理器 `Ctrl+V`）。
- **多模型 + 思考强度自由切换**：无缝复用本机已登录的 **Codex CLI** 订阅（支持模型与 `低 / 中 / 高` 三档思考强度调节），也可配置兼容 OpenAI 接口的自有 API（Windows DPAPI 本地加密保存密钥）。
- **实时额度监控条**：左下角实时读取本机 Codex 5 小时与 7 天额度使用进度，直观提示“制作 PSD 全程本地运行 · 0 额度消耗”。
- **ChatGPT 视觉生图桥接**：梳理好需求或三选一构图方向后，一键复制结构化高保真提示词并打开 ChatGPT 出图，出图后直接 `Ctrl+V` 贴回窗口即可进入拆层。

### 2. Pro Dark Studio 交互画布
- **暗色设计画布视口**：聚焦商业作品本身，支持滚轮无极缩放、画布拖拽、图层显隐切换与分层管理。
- **拖拽 / 调整确认机制**：在画布中拖动文字或切换图层时先预览并弹出 **确认修改 / 取消还原** 横条，避免误触直接覆盖原稿。
- **修改前后对比 & 版本回滚**：内置分屏对比滑块与自然语言改图指令，随时恢复任意历史画布快照并重新导出 PSD。

### 3. 本地高保真 PSD 生产与自动质检
- **真·可编辑 Photoshop 交付件**：通过局部文字框平整背景修复 + LaMa ONNX / OpenCV 修补 + MobileSAM 主体分割 + ExtendScript 自动化，直接在本地 Adobe Photoshop 导出含 `LayerSets` 分组与 **原生可改字 `LayerKind.TEXT` 图层** 的 `.psd`。
- **局部缺陷自检（QA）**：自动检测文字周边涂抹与重绘严重偏差，输出相似度报告与问题标注图 `qa-defects.jpg`。
- **按任务名称归档**：交付成品自动保存至项目根目录 `交付成品/<任务名称>/`，不再迷失于时间戳文件夹。

---

## 目录结构

```text
DesignAgent5/
├── backend/
│   ├── ai_brain.py           # Codex CLI 多模态设计总监 + OpenAI 兼容接口
│   ├── batch.py              # 单张 & 五连图批量生产与单张独立修改
│   ├── canvas.py             # 图层状态合成、自然语言改图与版本快照
│   ├── config.py             # 路径解析、DPAPI 密钥保护与环境检测
│   ├── intake.py             # 多格式文件导入、ZIP 安全解包与 Win32 剪贴板读取
│   ├── launcher.py           # 本机 aiohttp 服务与 Edge/Chrome App 模式启动器
│   ├── production_queue.py   # 异步单通道 Photoshop 队列与 SSE 事件总线
│   ├── quota.py              # Codex 会话额度读取与本地使用记录
│   ├── server.py             # REST + SSE API 服务
│   ├── storage.py            # 原子化任务存储、搜索与交付成品归档
│   ├── workflow.py           # 商业设计对话流与 3 方向策划生成
│   └── engine/               # MobileSAM / OCR / LaMa 修补 / Photoshop JSX / QA 自检
├── frontend/
│   ├── index.html            # 桌面端工作台界面
│   ├── styles.css            # Studio Craft 浅色工作台 + 暗色画布样式系统
│   ├── app.js                # 对话流、上传进度、ZIP 分组与模型切换逻辑
│   └── canvas.js             # 画布缩放、图层拖拽暂存确认与分屏对比
├── tests/                    # 剪贴板/工作流/UI E2E/Photoshop 导出测试
├── docs/screenshots/         # README 展示截图
├── Launch.cmd / Launch.vbs   # Windows 一键启动脚本
└── requirements.txt
```

---

## 快速开始（Windows）

### 1. 环境准备
- Python **3.10+**
- Microsoft Edge 或 Google Chrome（用于桌面独立窗口模式）
- *(可选，制作本地可编辑 PSD 需要)* **Adobe Photoshop**（2024 / 2025 / 2026）
- *(可选，启用免费设计总监看图对话需要)* 本机已登录 **Codex CLI**，或在软件右上角/左下角「设置与授权」中填入自有 API 密钥。

### 2. 安装依赖与启动

```powershell
git clone https://github.com/wm130058-netizen/DesignAgent5.git
cd DesignAgent5
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

双击 `Launch.vbs`（无黑框窗口启动）或运行：

```powershell
.\Launch.cmd
```

### 3. 可选环境变量配置（高级引擎路径）

如需指定本地 Photoshop、MobileSAM、LaMa ONNX 或 PP-OCR 路径，可通过环境变量覆盖（未设置时自动尝试默认与 `./models/` 目录）：

| 环境变量 | 说明 |
| :--- | :--- |
| `DESIGN_AGENT_PHOTOSHOP` | `Photoshop.exe` 完整路径 |
| `DESIGN_AGENT_CODEX` | `codex.exe` 完整路径 |
| `DESIGN_AGENT_LAMA_MODEL` | `lama_fp32.onnx` 模型路径 |
| `DESIGN_AGENT_MOBILESAM_DIR` | MobileSAM ONNX 模型目录 |
| `DESIGN_AGENT_PADDLE_PYTHON` | OCR Python 解释器路径 |

---

## 运行测试

```powershell
# 1. 素材导入、ZIP 安全解包与 Win32 剪贴板测试
python tests/test_intake_and_clipboard.py

# 2. 对话流、画布版本快照与密钥脱敏测试
python tests/test_workflow_and_recovery.py

# 3. 前端 UI E2E 测试（需要 playwright）
python tests/test_ui_e2e.py
```

---

## 隐私与安全说明
- **客户保密模式**：开启任务的「客户保密」开关后，严禁自动上传任何客户素材到云端 API。
- **本地加密**：API 密钥通过 Windows DPAPI (`CryptProtectData`) 本地加密保存，绝不写入日志或交付文件夹。
- **仓库隔离**：`.gitignore` 默认排除 `data/`、`交付成品/`、`models/` 与 `.env`，确保历史任务与客户原图不会被意外提交到 GitHub。

## License
[MIT](LICENSE)
