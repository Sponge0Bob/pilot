# Web 端任务契约与 UI 架构记忆 (web_task_contract)

## 1. StratisVibe 设计系统与资产架构 (Design System & Asset Layout)
- **视觉设计基线**：全站遵循 `StratisVibe` 现代极简亮色设计系统（`app/web/static/web/css/stratisvibe.css`）。
- **静态资产收敛**：
  - CSS 统一样式中心：`app/web/static/web/css/stratisvibe.css`
  - 图标资源：`app/web/static/web/favicon.svg`
  - 核心组件类：`.btn-main`（主按钮）、`.outline-btn`（次级按钮）、`.pilot-title-section`（章节标题）

## 2. 路由结构与接口契约 (Web Routes & API Contracts)
- **视图层路由**：
  - `GET /`：发起任务工作台（`app/web/templates/web/index.html`）
  - `GET /tasks/`：我的任务看板与状态列表（`app/web/templates/web/tasks.html`）
- **数据交互接口**：
  - `POST /api/tasks/submit/`：异步提交任务并进入准入评估（`PENDING` → `EVALUATING` → `CONFIRMING`/`REJECTED`）。
  - `GET /api/tasks/poll/`：轻量轮询当前用户可见任务列表与 5 阶段流转状态。
  - `GET /api/projects/<project_id>/labels/` 与 `GET /api/projects/<project_id>/branches/`：按仓库动态拉取标签池（含色值）与分支列表（优先 `dev`）。
  - `POST /api/tasks/<task_id>/confirm/`、`start/`、`cancel/`、`retry/`、`create-mr/`、`delete/`：驱动确认建单、开始/重试编码、优雅取消、发起 MR 与删单同步关 Issue。

## 3. 需求任务书结构化契约 (Markdown Document Schema)
- **文本格式**：纯 Markdown（`.md`），结构化门禁阻断富文本与非标准文本。
- **4 大必备核心章节**：
  1. `需求背景与目标`
  2. `技术方案与思路`
  3. `测试运行与验证路径`
  4. `验收标准`
- **核验实现**：前端 `task-form.js` 与后端 `app/evaluator/schemas.py` 实施正则双重核验。

## 4. 前端关注点分离与经验性边界处理 (Frontend Separation & Edge Cases)
- **关注点分离 (Anti-Spaghetti)**：HTML 纯骨架、CSS 集中维护、JS 独立负责交互逻辑。
- **动态防呆与静默交互**：无任务书导入时提交按钮呈中性禁用态，避免大面积警告框干扰。
- **标签降级容灾**：当内网 GitLab 暂时无法连接或仓库无标签时，标签选择区展示占位符，不阻断核心提单流程。
- **异步安全**：`task-form.js` 统一拦截 POST 请求并注入 `X-CSRFToken` 头部。
