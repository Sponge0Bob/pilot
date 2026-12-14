# StratisVibe 全量组件与方块蓝图 (Components Reference)

本文档覆盖 **ab-pilot 研发工作台** 与 **StratisVibe 设计系统扩展展示页面** 的 UI 方块、控件、交互脚本与排版结构。

---

## 第一部分：工作台核心外壳与基础方块

### 1. 页面标准外壳（Header + Container + Minimal Footer）

```html
<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>页面标题 - ab-pilot</title>
  <link rel="icon" type="image/svg+xml" href="{% static 'web/favicon.svg' %}">
  <link rel="stylesheet" href="{% static 'web/css/stratisvibe.css' %}">
</head>
<body>
  <header class="header">
    <div class="header-container">
      <a href="{% url 'index' %}" class="nav-logo">Stratis<span>Pilot</span></a>
      <nav>
        <ul class="nav-links">
          <li><a href="{% url 'index' %}" class="active">发起任务</a></li>
          <li><a href="{% url 'tasks' %}">我的任务</a></li>
        </ul>
      </nav>
      <div class="nav-right-actions">
        <a href="{% url 'logout' %}" class="outline-btn btn-sm">退出</a>
      </div>
    </div>
  </header>

  <main class="app-container">
    <div class="pilot-title-section">
      <div class="pilot-bg-title">PIPELINE</div>
      <h1 class="pilot-title">页面主标题</h1>
      <p class="pilot-subtitle">简洁的一句话功能说明。</p>
    </div>

    <!-- .stratis-card 方块区域 -->
  </main>

  <footer class="footer-wrap">
    <div class="footer-bottom-bar">
      <span>&copy; 2026 ab-pilot (AutoBot Pilot)</span>
    </div>
  </footer>
</body>
</html>
```
- **标题区变体**：工作台使用左对齐（`stratisvibe.css` 默认 `text-align: left`）；官网展示页使用居中对齐（`styles.css` 默认 `text-align: center`，常带 `style="background-color: var(--bg-light); padding: 40px 0;"`）。

### 2. 标准功能方块（`.stratis-card`）与认证窄卡片

```html
<div class="stratis-card">
  <div class="stratis-card-header">
    <div class="stratis-card-title">
      <span class="step-num">01</span>
      <span>模块标题</span>
    </div>
    <span style="font-size: 12px; color: var(--text-light); text-transform: uppercase;">
      Sub Label
    </span>
  </div>

  <div class="form-row">
    <div class="form-group" style="margin-bottom: 0;">
      <label class="form-label">字段一</label>
      <select class="form-select"><option>选项</option></select>
    </div>
    <div class="form-group" style="margin-bottom: 0;">
      <label class="form-label">字段二</label>
      <input type="text" class="form-input" placeholder="输入内容">
    </div>
  </div>
</div>
```

- **登录/注册窄卡片**：`body` 设为全屏居中（`min-height: 100vh; display: flex; align-items: center; justify-content: center; background-color: var(--bg-white); padding: 24px;`），外层 `max-width: 440px; width: 100%;` 内嵌 `.stratis-card`（`padding: 40px 36px; box-shadow: 0 20px 45px rgba(15, 23, 42, 0.08);`）。

---

## 第二部分：工作台交互控件（按钮 / 表单 / 胶囊 / 表格 / 流水线 / 弹窗）

### 3. 按钮、胶囊、状态徽章与滑动开关

```html
<!-- 主按钮（霓虹青实心，hover 反转描边）与次级描边按钮 -->
<button type="submit" class="btn-main">确认提交</button>
<a href="#" class="btn-main btn-sm">+ 新建</a>
<button type="button" class="outline-btn">取消</button>
<a href="#" class="outline-btn btn-sm">退出</a>

<!-- 表格行内紧凑操作按钮 -->
<button type="button" class="btn-action-subtle">查看</button>
<button type="button" class="btn-action-debug">调试日志</button>
<button type="button" class="btn-action-danger">删除</button>

<!-- 多选标签 Chip / 章节核验胶囊 / 状态徽章 / 管理员标识 -->
<button type="button" class="label-chip">bug</button>
<button type="button" class="label-chip active">feature</button>
<span class="kw-pill">待检测</span>
<span class="kw-pill valid">已通过</span>
<span class="kw-pill invalid">缺失项</span>
<span class="status-pill queued">排队中</span>
<span class="status-pill running">执行中</span>
<span class="status-pill success">已完成</span>
<span class="status-pill failed">失败</span>
<span class="admin-scope-badge">🛡️ 管理员</span>

<!-- 顶部滑动开关 -->
<label class="sim-switch">
  <span>模拟</span>
  <input type="checkbox" id="toggleSwitch">
  <span class="sim-switch-slider"></span>
</label>
```

### 4. 数据表格、CI/CD 流水线节点条、诊断抽屉与 Markdown 预览

```html
<div class="stratis-card" style="padding: 0; overflow: hidden;">
  <div style="padding: 20px 28px; border-bottom: 1px solid var(--border-color); display: flex; justify-content: space-between; align-items: center;">
    <div style="font-family: var(--font-display); font-weight: 800; color: var(--primary-color); font-size: 17px; display: flex; align-items: center; gap: 10px;">
      <span style="color: var(--accent-color);">●</span>
      <span>任务队列流水表</span>
    </div>
  </div>
  <div style="overflow-x: auto;">
    <table class="stratis-table">
      <thead>
        <tr>
          <th>标题</th>
          <th>流水线进度</th>
          <th style="text-align: right;">操作</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td>示例任务</td>
          <td>
            <div class="pipeline-track">
              <span class="pipeline-step success"><i class="pipeline-step-dot"></i>入库</span>
              <span class="pipeline-divider">›</span>
              <span class="pipeline-step running"><i class="pipeline-step-dot"></i>编码</span>
              <span class="pipeline-divider">›</span>
              <span class="pipeline-step pending"><i class="pipeline-step-dot"></i>校验</span>
            </div>
            <div class="rejection-drawer active">
              <div class="rejection-title">诊断摘要</div>
              <div class="rejection-body">错误或驳回原因文本</div>
            </div>
          </td>
          <td style="text-align: right;"><button class="btn-action-subtle">详情</button></td>
        </tr>
      </tbody>
    </table>
  </div>
</div>
```
- **Markdown 渲染容器**：使用 `.markdown-preview` 包裹 `marked.parse(...)` 输出；行内代码自动带浅灰底与 `1px` 边框，代码块 `<pre>` 自动使用深色 `#0f172a` 背景配 `--font-mono`，引用块 `blockquote` 带 `4px` 左侧 `--accent-color` 竖条。
- **调试终端输出**：使用 `<pre class="debug-console-pre">`（`#0f172a` 底、`#e2e8f0` 字、`#1e293b` 边框、`12px` 等宽字体）。

### 5. 模态弹窗（`.stratis-modal-backdrop`）

```html
<div class="stratis-modal-backdrop" id="demoModal">
  <div class="stratis-modal-box">
    <h3 style="font-family: var(--font-display); font-size: 20px; font-weight: 800; color: var(--primary-color); margin-bottom: 12px;">
      弹窗标题
    </h3>
    <p style="color: var(--text-muted); font-size: 14px; margin-bottom: 24px;">弹窗正文。</p>
    <div style="display: flex; justify-content: flex-end; gap: 12px;">
      <button type="button" class="outline-btn btn-sm">关闭</button>
      <button type="button" class="btn-main btn-sm">确认</button>
    </div>
  </div>
</div>
```
- 通过切换 `.active` 类显隐；背景自带 `rgba(15, 23, 42, 0.5)` + `backdrop-filter: blur(4px)`。

---

## 第三部分：StratisVibe 展示型扩展方块规范

> 以下组件适用于官网首页、产品介绍、定价页、资讯博客、团队历程与联系预约等扩展展示页，视觉变量详见 [typography-and-tokens.md](./typography-and-tokens.md)。

### 6. 顶部通告栏 + 双栏深色 Hero 横幅（`index.html`）

- **顶部通告栏 `.top-notice-bar`**：`#0f172a` 深底白字 `11px`，`padding: 10px 15px`，`justify-content: space-around; flex-wrap: wrap`。
- **Hero 横幅 `.hero-banner-section`**：`min-height: 520px`，`background-color: var(--primary-color)`，`1.2fr 1fr` 网格（`gap: 50px`）：
  - 左侧 `.hero-banner-left`（`animation: fadeInUp 1s ease-out`）：`52px` `--font-display` 粗标题（核心词包 `<span>` 高亮为 `--accent-color`）+ `.hero-desc`（`15px` `--text-light`）+ `.hero-btn-group`（`.btn-main` 青色按钮 + `.btn-outline` 白色描边按钮）。
  - 右侧 `.hero-banner-right`（`animation: fadeInRight 1.2s ease-out`）：`height: 440px; border-radius: 20px; overflow: hidden`，hover 时内部图片 `scale(1.08)`（`6s ease`）。

### 7. 三列服务方块与错落双列优势方块（`index.html`）

- **三列服务方块（`.services-section` / `.services-grid`）**：
  - 区块底色 `--bg-light`，`grid-template-columns: repeat(3, 1fr); gap: 30px`。
  - `.service-card`：白底 `1px` 边框，`padding: 35px; border-radius: 16px`，顶部 `.service-icon`（`32px` `--accent-color` Lucide 图标）+ `18px` `--font-display` 标题 + `13px` 说明 + 底部 `.outline-btn`。hover 上浮 `-5px` 并切换 `--accent-color` 边框。
- **错落双列优势方块（`.why-section` / `.why-grid`）**：
  - `grid-template-columns: repeat(2, 1fr); gap: 30px`。
  - `.why-card`：`border-radius: 16px; padding: 35px; display: flex; gap: 20px;`，偶数项 `.why-card:nth-child(even)` 向下错位 `translateY(20px)`（`<=992px` 归零）。
  - 左侧 `.why-check-icon`：`36px` 圆形，`--accent-light` 底色 + `--accent-color` 图标。

### 8. 深色四步流程方块 & 图文交替展示行（`index.html`, `services.html`）

- **深色四步流程（`.process-section` / `.process-grid`）**：
  - `--primary-color` 深底白字，`grid-template-columns: repeat(4, 1fr); gap: 30px`。
  - 每步 `.process-step` 居中展示：`48px` `--font-display` 青色大编号 `.process-num`（`01`–`04`）+ `16px` 标题 + `12px` `--text-light` 说明。
- **特色大图双栏方块（`.course-card-wrap`）**：
  - `1.2fr 1fr` 网格、`--bg-light` 底、`border-radius: 20px`、`1px` 边框、左图右文。
- **图文交替详情行（`.service-detail-row`）**：
  - 奇数行 `1fr 1.2fr`、偶数行 `1.2fr 1fr`，带 `.spec-points-list` 与 `24px` 青底圆点 `.spec-dot`。

### 9. 定价切换开关、三列定价卡与特性对比矩阵（`index.html`, `pricing.html`）

```html
<div class="pricing-switcher" id="billingSwitcher">
  <span class="switch-label active" onclick="switchBilling('monthly')">Monthly Billing</span>
  <div class="switch-btn-wrap" onclick="toggleBillingSwitch()"><span class="switch-circle"></span></div>
  <span class="switch-label" onclick="switchBilling('yearly')">Annual Billing (Save 20%)</span>
</div>
```
- **定价卡片 `.pricing-grid`**：`repeat(3, 1fr); gap: 30px`。`.pricing-card` 为 `16px` 圆角、`40px` 内边距、居中对齐；主推项加 `.popular` 类，自动在右上角通过 `::before` 渲染 `'MOST POPULAR'` 青色胶囊徽章。
- **动态切换**：价格数字放 `<span class="price-val" data-monthly="1999" data-yearly="1599">1999</span>`，通过切换 `.pricing-switcher.yearly` 联动滑块左移（`left: 3px` → `33px`）与价格更新。
- **对比矩阵 `.matrix-table`**：外包 `.matrix-table-wrapper`（`overflow-x: auto`），`--bg-light` 表头配 `.check-icon`（`--accent-color`）和 `.cross-icon`（`--text-light`）。

### 10. 手风琴 FAQ 与 竖向交替时间轴（`index.html`, `contact.html`, `about.html`）

- **手风琴 FAQ**：`.faq-accordion`（`max-width: 800px`）内嵌 `.faq-item`（`border-radius: 8px`），标题栏 `.faq-q`（`--bg-light` 底），内容区 `.faq-a` 默认 `max-height: 0`，激活 `.faq-item.active` 后展开 `max-height: 150px` 并使 `.faq-arrow` 旋转 `180deg`。
- **竖向里程碑时间轴（`.timeline-section`）**：`--bg-light` 圆角容器（`16px`、`padding: 50px 40px`），`.timeline-container::after` 绘制居中 `2px` 竖线，`.left-timeline`（右对齐）与 `.right-timeline`（左偏 `50%`）交替排列并带 `12px` 青色圆点节点。

### 11. 资讯列表、分页、侧边栏小方块 & 联系预约页（`blog.html`, `blog-detail.html`, `contact.html`）

- **博客双栏布局 `.blog-layout`**：`1fr 320px; gap: 50px`。
  - 左侧 `.blog-item`（`320px 1fr` 左图右文，hover 右移 `5px`）+ `.pagination-wrap` / `.page-btn`（`40x40px` 方块分页按钮）。
  - 右侧 `.sidebar-widgets` 包含 `.sidebar-card`（`--bg-light`, `12px` 圆角, `padding: 25px`），内嵌 `.recent-post-link` 列表与 `4px` 圆角标签徽章。
- **联系页 `.contact-layout`**：`1.2fr 1fr; gap: 50px`，左侧 `.contact-form-card`（`--bg-light`, `12px` 圆角, `padding: 40px`），右侧 `.info-card-item`（带 `48x48px` `--bg-light` 圆形图标底座 `.info-card-icon`）。

### 12. 官网 4 栏深色 Footer（`index.html`）

- `.footer-wrap` 设为 `background-color: var(--primary-color); color: #fff; padding: 80px 0 30px;`。
- `.footer-top` 采用 `grid-template-columns: 1.5fr 1fr 1fr 1.5fr; gap: 40px;`，依次为品牌简介+联系方式、两列导航链接（`h4` 用 `--accent-color`）、以及 `.newsletter-input-box`（胶囊输入框 + 青色订阅按钮）。
- 内页简洁版工作台/内页仅保留单行 `.footer-bottom-bar`（内页如 `about.html`、`services.html`）。
