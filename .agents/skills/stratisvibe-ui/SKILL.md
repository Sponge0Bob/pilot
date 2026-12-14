---
name: stratisvibe-ui
description: >-
  Comprehensive StratisVibe UI design system skill for building or editing web
  pages, templates, stylesheets, and interactive components. Use this skill
  whenever the AI creates or modifies HTML templates, CSS, typography, cards/blocks,
  buttons, forms, tables, modals, badges, or layouts so every element strictly
  matches the StratisVibe visual baseline and zero-noise engineering standards.
---

# StratisVibe UI 设计系统全量开发指南

在任何网页开发任务中（无论是扩展 `ab-pilot` 研发工作台，还是基于原版模板构建新页面、着陆页、表单、看板、弹窗或组件方块），**必须严格遵循本技能提取的 StratisVibe 设计规范与原生骨架**。

## 技能资产目录（按需查阅）

- **全量视觉 Tokens、字体排版与动效规范**：[typography-and-tokens.md](./references/typography-and-tokens.md)
- **全量组件与方块蓝图（工作台 + 展示型组件全覆盖）**：[components.md](./references/components.md)
- **ab-pilot 现网工作台样式中心**：[stratisvibe.css](../../../app/web/static/web/css/stratisvibe.css)

---

## 1. 场景判定与开发工作流

`ab-pilot` 全站属于 **内部研发工作台 / SaaS 控制台**，统一遵循以下骨架与规范：

1. 必须引入 `{% static 'web/css/stratisvibe.css' %}`（以及 `favicon.svg`），禁止新建冲突 CSS。
2. 采用「吸顶磨砂白顶栏 `.header` → `.app-container` → 左对齐 `.pilot-title-section` → `.stratis-card` 功能方块 → 单行浅色页脚」。
3. 严格执行**零噪音铁律**：控件标题不加括号废话、空状态保持静默禁用、底部不堆砌多栏宣传导航。
4. **工程通用要求**：
   - HTML 只作语义 DOM 骨架，禁止堆砌大段内联 `<style>` / `<script>`；JS 逻辑拆分为独立模块（如 `app/web/static/web/js/`）。
   - 优先复用既定类名与 `:root` CSS 变量，禁止随意自造新色值、新字体或非标圆角。
   - 修改静态 CSS/JS 后，同步升级模板中的 `?v=...` 缓存版本号。

---

## 2. 视觉核心摘要（完整数值见 [typography-and-tokens.md](./references/typography-and-tokens.md)）

- **色彩基调**：极简企业亮色系（白底 `#ffffff` + 浅灰画布 `#f8fafc` + 深靛蓝主色 `#0f172a` + 霓虹青强调 `#06b6d4` + 1px 边框 `#e2e8f0`），搭配语义色 Emerald (`#10b981`)、Rose (`#ef4444`)、Indigo (`#4f46e5`)。
- **三大字体族**：
  - `--font-sans`：`Outfit` + 中文系统字体栈（全局正文 `14px` / `1.6` 行高）
  - `--font-display`：`Space Grotesk`（Logo、页面标题、方块标题、数字步骤、背景大水印）
  - `--font-mono`：`JetBrains Mono`（任务 ID、行内代码、亮色日志卡片与代码块）
- **方块与圆角层级**：
  - 大容器/图片展示块（`.hero-banner-right`、`.course-card-wrap`）：`20px`
  - 标准卡片/功能方块/弹窗（`.stratis-card`、`.service-card`、`.why-card`、`.pricing-card`、`.stratis-modal-box`）：`16px`（内边距 `35px`–`40px`，`1px` 浅边框，hover 切 `--accent-color` 并带青色柔光阴影）
  - 侧边栏/文章配图/表单容器（`.sidebar-card`、`.contact-form-card`、`.blog-main-img`）：`12px`
  - 输入框/代码框/抽屉（`.form-input`、`.faq-item`、`.rejection-drawer`）：`8px`（紧凑按钮 `6px`）
  - 按钮/胶囊/开关轨道（`.btn-main`、`.outline-btn`、`.label-chip`、`.kw-pill`、`.status-pill`、`.pipeline-track`、`.step-num`）：`99px`

---

## 3. 交付自检清单

- [ ] 页面是否正确复用 `stratisvibe.css` / 原版 `styles.css` 体系，无孤立散乱样式？
- [ ] 所有文字字号、字重、大写标签（`uppercase` + `letter-spacing`）与字体变量是否与规范一致？
- [ ] 所有卡片方块、按钮、输入框圆角与 hover 动效是否保持统一？
- [ ] 工作台页面是否做到无括号说明、无空态说教框、单行浅色页脚？
- [ ] 移动端断点（`<= 992px` / `<= 768px` / `<= 576px`）与宽表格横向滚动是否正常？
- [ ] 若改动 Django 模板或视图，是否已运行测试验证（如 `uv run python manage.py test app.web`）确保页面正常渲染？
