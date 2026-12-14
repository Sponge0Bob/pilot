# Anti-Spaghetti Code & Clean Assets Architecture

## 1. 严格关注点分离 (Separation of Concerns)
- **前端分离**：
  - HTML：只作为纯净 DOM 语义骨架，严禁堆砌内联脚本或大段 CSS。
  - CSS：按设计系统单独维护在 `app/web/static/web/css/stratisvibe.css`，采用标准化 CSS 变量。
  - JS：按职能拆分为独立模块（如 `task-form.js` 负责提单与核验、`tasks-board.js` 负责看板轮询与交互）。
- **后端分离**：
  - 严禁在单个大文件中平铺成千上万行代码。
  - 智能体（`app/agents/coder/`）必须严谨拆分子模块：`state.py`, `schemas.py`, `prompts.py`, `runner.py`, `sandbox_backend.py`, `context/`, `nodes/`, `graph.py`。
  - Worktree 隔离生命周期必须拆分为 `manager.py`, `security.py` 等专用模块。

## 2. 资产纯净度与安全清理准则 (Asset Lifecycle & Safety)
- **严禁私自物理销毁（安全底线）**：
  - 遇到疑似冗余、不再使用的历史文件或目录，**AI 严禁自作主张静默 `rm -rf`**，必须先检查内容，向用户明确说明“此目录包含什么、当前是否未被引用”，经用户明确授权后方可清理。
- **模板与原型用完归档**：
  - 选型时解压的几十兆临时素材在选型结束后，由用户确认后安全移出，严禁把无用的静态原型塞入生产 Git 提交。
  - 用户原始下载的压缩包统一保存在 `downloads/`（配置在 `.gitignore`），作为资产备份底料，绝对不擅自删除。
