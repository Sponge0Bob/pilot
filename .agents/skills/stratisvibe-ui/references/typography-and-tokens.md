# StratisVibe 视觉 Tokens、字体排版与动效全量规范

本文档汇总 `ab-pilot` 现网 `app/web/static/web/css/stratisvibe.css` 及 StratisVibe 设计系统的全部底层视觉变量。

---

## 1. CSS 变量系统 (`:root`)

```css
:root {
  /* 品牌与强调色 */
  --primary-color: #0f172a;   /* Deep Slate / Indigo */
  --primary-hover: #1e293b;
  --accent-color: #06b6d4;    /* Neon Cyan */
  --accent-light: #ecfeff;

  /* 表面与文字 */
  --bg-light: #f8fafc;        /* Slate Light */
  --bg-white: #ffffff;
  --text-dark: #0f172a;
  --text-muted: #475569;
  --text-light: #94a3b8;

  /* 边框 */
  --border-color: #e2e8f0;
  --border-strong: #cbd5e1;

  /* 语义状态色 (Workbench 扩展) */
  --emerald: #10b981;
  --emerald-light: #ecfdf5;   /* 深字配 #065f46 */
  --rose: #ef4444;
  --rose-light: #fef2f2;      /* 深字配 #991b1b / 边框 #fecaca */
  --indigo: #4f46e5;
  --indigo-light: #e0e7ff;    /* 深字配 #3730a3 / 边框 #c7d2fe */

  /* 字体栈 */
  --font-sans: 'Outfit', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif;
  --font-display: 'Space Grotesk', 'Outfit', -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', sans-serif;
  --font-mono: 'JetBrains Mono', 'Fira Code', SFMono-Regular, Menlo, Monaco, Consolas, 'PingFang SC', 'Microsoft YaHei', monospace;

  /* 过渡曲线 */
  --transition-fast: all 0.25s cubic-bezier(0.4, 0, 0.2, 1);
  --transition-smooth: all 0.5s cubic-bezier(0.4, 0, 0.2, 1);
}
```

### 字体加载说明
- 内网部署严禁引入外部 CDN 字体链接（如 `fonts.googleapis.com`），统一依赖系统字体回退栈（`-apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', sans-serif` / 等宽系统栈）。

---

## 2. 字体与排版层级表 (Typography Scale)

| 元素 / 类名 | 字体变量 | 字号 | 字重 | 字距 / 行高 / 大小写 | 说明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `body` | `--font-sans` | `14px` | `400` | `line-height: 1.6` | `-webkit-font-smoothing: antialiased` |
| `.pilot-bg-title` | `--font-display` | `72px` (工作台) / `80px` (官网) | `900` | `uppercase`, `letter-spacing: 4px` | 水印颜色 `rgba(6,182,212,0.05)` 或 `0.03`，`pointer-events: none` |
| `.hero-heading` | `--font-display` | `52px` (`36px` @ `<=576px`) | `800` | `line-height: 1.15` | 强调词包 `<span>` 用 `--accent-color` |
| `.process-num` | `--font-display` | `48px` | `800` | — | 四步流程大数字 (`01`–`04`)，颜色 `--accent-color` |
| `.price-num-box` | `--font-display` | `42px` | `800` | — | 后缀 `/ mo` 为 `14px` `--text-muted` |
| `.pilot-title` / `.blog-detail-title` | `--font-display` | `30px`–`32px` | `800` | `line-height: 1.3` | 页面主标题 |
| `.nav-logo` | `--font-display` | `26px` (`28px` 登录页) | `700` | `letter-spacing: -1px` | 后缀 `<span>` 用 `--accent-color` |
| `.stratis-card-title` / 区块标题 | `--font-display` | `20px`–`24px` | `800` | — | 方块/卡片头部主标题 |
| `.nav-links a` | `--font-sans` | `14px` | `600` | — | 底部 `2px` `--accent-color` 动态展开线 |
| `.btn-main`, `.outline-btn` | `--font-sans` | `13px` (`12px` `.btn-sm`) | `700` | `uppercase`, `letter-spacing: 0.5px` | 胶囊按钮专属排版 |
| `.form-label`, `.form-group-item label` | `--font-sans` | `12px` | `700` | `uppercase`, `letter-spacing: 1px` | 表单字段标题 |
| `.stratis-table th` | `--font-sans` | `11px` | `800` | `uppercase`, `letter-spacing: 1px` | 表头统一大写弱化 |
| `.top-notice-bar` | `--font-sans` | `11px` | `500` | `letter-spacing: 1px` | 深色顶栏通告 |
| `.debug-console-pre` / `code` | `--font-mono` | `12px` | `400` | `line-height: 1.65` | 等宽日志与代码块 |

---

## 3. 圆角、阴影与层级规范

### 3.1 圆角阶梯
- `20px`：视觉展示大图容器（`.hero-banner-right`、`.course-card-wrap`）
- `16px`：所有标准方块与弹窗（`.stratis-card`、`.stratis-modal-box`、`.service-card`、`.why-card`、`.pricing-card`、`.timeline-section`、`.mission-img`、`.about-row-img`、`.service-detail-img`）
- `12px`：次级内容框与博客配图（`.sidebar-card`、`.contact-form-card`、`.blog-item img`、`.blog-main-img`）
- `10px`：代码块容器（`.markdown-preview pre`）
- `8px`：输入控件、FAQ 项与抽屉（`.form-input`、`.form-select`、`.form-textarea`、`.faq-item`、`.rejection-drawer`、`.debug-console-pre`）
- `6px`：行内紧凑按钮与分页按钮（`.btn-action-*`、`.page-btn`、`.rejection-body`）
- `99px`：全部胶囊按钮、标签 Chip、状态徽章、步骤号、流水线轨道、滑动开关
- `50%`：圆形图标底座与时间轴圆点（`.why-check-icon`、`36px`；`.spec-dot`、`24px`；`.info-card-icon`、`48px`；`.pipeline-step-dot`、`7px`；`.timeline-item::after`、`12px`）

### 3.2 阴影体系
- **常规卡片静默阴影**：`0 4px 20px rgba(0, 0, 0, 0.02)`（图片块 `0 10px 30px rgba(0, 0, 0, 0.03)`）
- **卡片 Hover 青色柔光阴影**：
  - `.stratis-card:hover`: `0 15px 35px rgba(6, 182, 212, 0.06)`
  - `.service-card:hover` / `.pricing-card.popular`: `0 20px 40px rgba(6, 182, 212, 0.05)`
  - `.why-card:hover`: `0 15px 30px rgba(6, 182, 212, 0.05)`
- **输入框 Focus 青色光环**：`0 0 0 3px rgba(6, 182, 212, 0.15)`
- **登录卡片 / 模态弹窗浮层阴影**：`0 20px 45px rgba(15, 23, 42, 0.08)`（Auth）/ `0 20px 45px rgba(15, 23, 42, 0.2)`（Modal）

### 3.3 Z-Index 层级
- `1000`：`.stratis-modal-backdrop`（模态框遮罩）
- `101`：`.top-notice-bar`
- `100`：`.header`（吸顶导航）
- `10`：`.hero-banner-left`
- `2`：`.pilot-title`, `.pilot-subtitle`（压过 `.pilot-bg-title` 水印）
- `1`：`.timeline-item::after`

---

## 4. 关键帧动画与交互动效

```css
@keyframes fadeInUp {
  from { opacity: 0; transform: translateY(30px); }
  to { opacity: 1; transform: translateY(0); }
}

@keyframes fadeInRight {
  from { opacity: 0; transform: translateX(40px); }
  to { opacity: 1; transform: translateX(0); }
}

@keyframes pulseDot {
  0%, 100% { transform: scale(0.9); opacity: 0.7; }
  50% { transform: scale(1.3); opacity: 1; box-shadow: 0 0 8px rgba(79, 70, 229, 0.4); }
}
```
- **按钮上浮**：`.btn-main:hover`, `.outline-btn:hover` → `transform: translateY(-2px)`
- **展示卡片上浮**：`.service-card:hover`, `.pricing-card:hover` → `transform: translateY(-5px)`
- **错落布局恢复**：`.why-card:nth-child(even)` 在桌面端 `transform: translateY(20px)`，`<= 992px` 归零
- **图片缓慢放大**：`.hero-banner-right:hover img` → `transform: scale(1.08)` 配合 `transition: transform 6s ease`
- **列表项轻移**：`.blog-item:hover` → `transform: translateX(5px)`

---

## 5. 图标库与响应式断点

- **图标库**：原版模板使用 Lucide Icons：
  ```html
  <script src="https://unpkg.com/lucide@latest"></script>
  <i data-lucide="check"></i>
  <script>lucide.createIcons();</script>
  ```
- **响应式断点**：
  - `@media (max-width: 992px)`：多栏网格（Hero、Mission、Course、Services 3列、Pricing 3列、Why 2列、Blog+Sidebar、Contact、Footer 4列）收拢为单列或 2 列（`.process-grid` 变 2 列，`.footer-top` 变 2 列）。
  - `@media (max-width: 768px)`：`.form-row` 变 `1fr`，`.nav-links` 隐藏，`.about-grid-row` / `.service-detail-row` / `.blog-item` 变单列，`.timeline-container::after` 移至 `left: 20px`。
  - `@media (max-width: 576px)`：`.process-grid` 变 `1fr`，`.hero-heading` 缩至 `36px`。
