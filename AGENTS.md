# AGENTS.md - ab-pilot 项目智能体协同与上下文引导总则

> **致所有接手本工程的 AI 助手（Antigravity, Cursor, Claude Code 等）**：
> 本文件是本项目最高优先级的架构上下文与技术决策记录（ADR）。在执行任何任务前，你**必须首先阅读并严格遵循**本文件中的既定架构与业务准则，**切勿随意推翻已有设计或引入未经讨论的框架**。

---

## 一、项目核心使命与定位

**ab-pilot (AutoBot Pilot)** 是面向企业内网研发团队的**自主 AI 编程流水线平台**。
用户在网页端提交研发/Bugfix需求，平台自动在内网 GitLab 建立 Issue，拉取代码至本地通过 `git worktree` 开辟隔离分支，驱动基于 **LangGraph** 的自研代码智能体自主检索、阅读与修改代码，经由双层校验（单元测试/静态走查）自反思通过后，自动推送分支并由机器人账号发起 Merge Request (MR)。

---

## 二、不可推翻的核心技术决策基线 (Architectural Decisions)

| 决策领域 | 选定方案与规范 | 约束与禁止项 |
| :--- | :--- | :--- |
| **Git 提交准则 (分层授权红线)** | **生产 `main` 严禁直提，特性 worktree 验完压缩成 1 个 Commit 并经人工验收后合入 `dev`**<br>1. **保护分支（`main`）**：严禁 AI 直接在其上执行 `commit`、`merge`、`rebase` 或 `push`，必须由人类验收后统一合入。<br>2. **隔离特性 worktree（`feat/*` / `fix/*` / `chore/*`）**：跑通全量测试/静态校验后，合入 `dev` 前必须先将分支上的多笔提交 **Squash 为 1 个**干净的中文 Conventional Commit（严禁一次性把十几个零碎提交合入 `dev`），**必须等人类实际验收并明确授权后**才可 `rebase + --ff-only` 合入 `dev` 集成分支。<br>**Commit 注释一律使用中文 Conventional Commits**。 | **【绝对红线】严禁在 `main` 上私自提交或 `git push`！严禁测试一过就未经人类验收擅自合入 `dev`！严禁把多笔零碎提交直接带入 `dev`！**<br>严禁“改一行提一次、修一个 bug 提一次”的碎提交恶习！严禁使用无意义英文（如 fix, update）！ |
| **UI 模板与视觉基线** | **设计系统驱动原则 (严格以现有样式中心为准)**<br>当前全站严格基于 **`StratisVibe` 设计系统（`app/web/static/web/css/stratisvibe.css` 与 `.agents/skills/stratisvibe-ui/`）** 进行页面构建与样式承接。<br>后续若需改版或扩展新页面，**必须直接参考既有样式与模板文件**，继承其配色、间距、字体与组件骨架。 | **严禁脱离设计基线凭空臆造、东拼西凑散乱 CSS**！严禁未参考规范就强行引入未经讨论的主题风格；临时原型用完即删。 |
| **包管理** | **`uv`** (Python 3.12 虚拟环境置于 `.venv/`) | 严禁使用系统 pip 直接全局安装包 |
| **后端架构** | **Django 6.1 + Django Ninja**<br>入口：根目录 `manage.py`<br>配置中心：`config/settings.py`<br>业务管理：`app/web/` | 保持配置在 `config/`，业务在 `app/`，不得在根目录平铺散乱配置 |
| **智能体核心** | **LangGraph** (主力开发，状态图 + 条件反思循环)<br>预留 `opencode run` 外部 CLI 适配接口作为兜底 | 严禁引入 LangChain 废弃的历史老版本抽象 |
| **大模型端点** | **OpenAI 兼容接口（云端 API 或私有化部署）**<br>支持 DeepSeek / OpenAI / Qwen / vLLM / Ollama 等 | 必须走兼容 OpenAI 格式的接口调用，统一通过 `.env` 注入 `LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY` |
| **代码修改工具** | 双工具互补：<br>1. `write_file(path, content)`（全量写入）<br>2. `replace_in_file(path, old_str, new_str)`（局部替换） | 必须严格限定在当前任务绑定的 worktree 路径内操作，严禁路径穿越 (`../`)，严禁越权访问宿主机或用户其他项目 |
| **高危与删除操作约束 (安全底线)** | **【严禁私自销毁】必须由人明确确认**<br>涉及 `rm`、`git clean`、`drop` 等任何物理删除操作，以及 `git reset`、`git push` 等操作，**严禁 AI 静默执行**！<br>遇到疑似无用或废弃的旧模板、历史文件时，**AI 必须先列出清单向用户请示**（告知路径、内容与删除影响），经用户明确批准后方可清理，严防误删重要代码与历史备份。 | **【绝对红线】严禁私自“随手物理销毁”任何文件与目录！**<br>严禁未向用户核对便静默执行 `rm -rf`！严禁误删用户存放的重要资产、配置或备用模板！ |
| **Git 隔离机制** | **本地主仓缓存池 + `git worktree`**<br>毫秒级 `git fetch` 增量同步，独立 worktree 目录（如 `.worktrees/task_{id}`），完工即刻安全销毁。<br>**铁律：默认必须基于 `dev` 分支拉取代码，严禁默认从生产 `main` 切分支** | 严禁在主仓工作区直接 checkout 分支进行修改，防止并发污染 |
| **资产纯净度与归档准则** | **先请示后清理原则**：临时解压原型与中间过渡文件用完后，整理清单向用户汇报确认后清理。原始包在 `downloads/` 妥善留存备用。 | 严禁将无关的几十兆测试图片或 Demo 代码打包塞入正式 Git 提交；严禁未经确认删除可能是用户手工编写的资产文件。 |
| **GitLab 规范** | **统一机器人专属账号 (Bot Token)**<br>Issue 打标跟踪状态，MR 关联 `Closes #IssueID`，并自动分配提单人为 Reviewer | 严禁要求普通用户在提单时上交个人私有 Token |
| **测试与自愈** | **双层校验策略**：<br>1. 优先执行工程自带测试 (pytest/npm test)<br>2. 若无单测，自动降级为静态编译走查，并生成 `Draft MR`<br>3. 报错自动回传状态机反思，上限 3 次重试 | 严禁把测试失败或有语法错误的代码直接提正式 MR |
| **模块解耦与工程规范** | **严格关注点分离 (Anti-Spaghetti 铁律)**：<br>1. 前端：HTML 为语义骨架；CSS 按主题（`stratisvibe.css`）抽离；JS 按职责解耦（`task-form.js`）。<br>2. 后端：智能体必须细分子模块，严禁万行单文件平铺。 | 严禁在模板中混写长 JS 与内联样式，严禁在单个文件内堆叠所有状态、提示词与路由。 |

---

## 三、标准模块目录职能划分

任何新增代码必须严格落入对应目录，不得跨界污染：

```text
ab-pilot/
├── manage.py                   # Django CLI 入口
├── config/                     # Django 全局配置中心 (settings, urls, asgi)
├── .env                        # 本地环境变量 (API Key, GitLab Token, 禁止提交)
├── .env.example                # 环境变量配置模板
├── pyproject.toml              # uv 项目定义与依赖清单
├── README.md                   # 平台产品级使用说明与架构流程
├── AGENTS.md                   # AI 智能体上下文与最高决策指引 (本文件)
│
├── .agents/                    # 智能体通用规则与自适应记忆体系
│   ├── memory/                 # 长期架构记忆 (Anthropic Auto-Memory 架构)
│   │   ├── MEMORY.md           # 架构记忆总索引 (官方记忆入口，<=150行)
│   │   └── topics/             # 细分领域长期主题记忆 (git, ui, evaluator, mcp, worktree)
│   ├── skills/                 # 智能体专属能力扩展库
│   │   └── memory-keeper/      # 记忆自省、增量索引与梦境压缩技能 (SKILL.md, consolidate.py)
│   ├── hooks.json              # 确定性安全红线前置拦截钩子 (阻断未授权commit与删除)
│   └── rules/                  # 单一职责细分硬规则库
│       ├── git-conventions.md  # Git 提交授权红线与分支规范 (未经许可严禁提交)
│       ├── ui-zero-noise.md    # StratisVibe 极简亮色与零噪音视觉规范
│       ├── markdown-only.md    # 4 大必备章节强核验与 Markdown Only 铁律
│       └── anti-spaghetti.md   # 关注点分离与模块解耦规范
│
├── app/                        # 核心业务根目录
│   ├── web/                    # Django 业务 App (Task 模型、Admin 看板、提单视图)
│   │   ├── static/web/         # 极简纯净静态资产 (stratisvibe.css, favicon.svg, task-form.js, tasks-board.js)
│   │   ├── templates/web/      # 语义骨架 (index.html, tasks.html, login.html, register.html)
│   │   └── models.py           # CodingTask 任务持久化与状态机
│   ├── core/                   # 全局配置加载 (Pydantic Settings) 与公用基础工具
│   │   └── memory/             # 基于 FastMCP 的项目记忆服务 (mcp_server.py)
│   ├── agents/                 # 智能体套件 (evaluator + coder)
│   │   └── coder/              # 核心编程 Agent 套件 (必须按职责细分子文件)
│   │       ├── state.py        # 纯净 TypedDict 状态机
│   │       ├── schemas.py      # CoderResult / CoderStatus 等契约模型
│   │       ├── prompts.py      # 系统提示词与规范对齐模版
│   │       ├── runner.py       # DeepAgents + LangGraph 执行入口
│   │       ├── sandbox_backend.py # 隔离沙箱读写、替换与命令执行后端
│   │       ├── context/        # 上下文压缩、Token 管理与技能加载
│   │       ├── nodes/          # context_loader/planner/coder_node/test_runner/reflector/reviewer
│   │       └── graph.py        # 状态机路由与自省回路
│   ├── worktree/               # Git Worktree 物理隔离生命周期管理器
│   │   ├── manager.py          # Bare 缓存池同步、Worktree 创建与安全清理
│   │   └── security.py         # 绝对路径边界检查与密钥脱敏
│   ├── gitlab/                 # 内网 GitLab REST API 客户端封装 (Issue, MR, Labels, MCP)
│   └── pipeline/               # 任务串联编排器 (orchestrator.py)
│
└── tests/                      # 单元与集成测试用例集
```

---

## 四、当前项目建设进展与下一步行动指南

接手的 AI 助手请明确当前进度，避免重复劳动：

- [x] **基础设施搭建**：`uv` 环境初始化完成，Django 6.1 与 LangGraph 最新依赖已就绪。
- [x] **架构解耦与配置绑定**：`config/settings.py` 已与 `app/core/config.py` 和 `.env` 绑定。
- [x] **大模型连通性**：OpenAI 兼容大模型客户端接入与配置化注入验证通过。
- [x] **数据库初始化与任务模型**：`CodingTask` 模型已迁移落地（`web.0001_initial`）。
- [x] **研发工作台与 UI 升级**：已全量落地 **StratisVibe 现代极简亮色主题**，上线「⚡ 发起任务」与「📋 我的任务」双视图，配备专属 Favicon，接入真实 GitLab Issue 自动建单流转。
- [x] **Git 提交精简**：零碎 Commit 已全部 Squash 整理为干净的原子里程碑，已建立 `dev` 集成分支并完成阶段合入 `main`。
- [x] **第一关准入与环境门禁**：`RequirementArchitectAgent` 接入 FastMCP 免克隆探查、宿主机/Worktree 环境硬门禁、同名防重与 `CONFIRMING` 待确认立项。
- [x] **第二关隔离编码与自愈引擎**：`app/worktree/`（缓存池与安全边界）、`app/agents/coder/`（LangGraph + DeepAgents 自主编码/单测/防空心测试）及 `app/pipeline/orchestrator.py` 已落地，支持看板一键启动/重试编码与删单同步关 Issue。
- [ ] **下一步任务（第三阶段：MR 交付闭环与体验深化）**：
  1. 完善 `app/gitlab/merge_requests.py` 对内网 GitLab `12.x` 的 `WIP:` 草稿 MR 兼容并跑通全真 MR 交付闭环；
  2. 优化任务看板按项目/状态筛选与轮询体验；
  3. （可选增强）独立 MR 级 Code Review 评论回写与 Webhook 联动。

---

## 五、细分领域规则与经验记忆库 (Modular Rules)

所有从实际开发与用户反馈中沉淀的硬性约束已存储于 `.agents/rules/` 目录下（智能体启动自动分发加载）：

- [git-conventions.md](.agents/rules/git-conventions.md)：**【分层授权红线】生产主干 `main` 严禁直提！** 特性 worktree 验完收口原子提交、可合入 `dev`、禁碎提交与分支规范
- [ui-zero-noise.md](.agents/rules/ui-zero-noise.md)：StratisVibe 极简亮色基线、零噪音交互、无废话说明与极简 Footer 规范
- [markdown-only.md](.agents/rules/markdown-only.md)：需求任务书纯 Markdown 强校验与 4 大必备章节核验规范
- [anti-spaghetti.md](.agents/rules/anti-spaghetti.md)：前后端与 Agent 状态机关注点分离、零冗余资产清理与模块解耦规范

---

## 六、智能体架构记忆与自适应状态中枢 (Agent Memory System)

为避免纯静态规则无法更新、智能体忽略长规则文件以及记忆无限膨胀的问题，本项目落地了参考 **Anthropic Claude Code Auto-Memory** 的分层记忆体系：

1. **官方记忆总入口：[.agents/memory/MEMORY.md](.agents/memory/MEMORY.md)**：
   - **进入工作区铁律**：所有新接手的 AI 助手在进入工程后，**必须首先读取 `MEMORY.md`**，快速建立当前已完成模块、API 签名与架构决策（ADR）认知。
   - 保持高信噪比，**严格限定在 150 行以内**。
2. **主题记忆库 ([.agents/memory/topics/](.agents/memory/topics/))**：
   - 存储各子领域经过沉淀的详细架构事实，涵盖 `git_workflow.md`、`web_task_contract.md`、`evaluator_architecture.md`、`gitlab_mcp_service.md`、`worktree_lifecycle.md`。
3. **确定性安全拦截钩子 ([.agents/hooks.json](.agents/hooks.json))**：
   - 通过前置工具调用审计，确定性硬阻断私自 `git commit`、`git push` 以及危险的物理删除 `rm -rf`。
4. **FastMCP 记忆查询与维护服务 (`app/core/memory/mcp_server.py`)**：
   - 提供 `read_memory_index`、`search_topic_memory`、`record_memory`、`list_topics` 等标准化 MCP 工具。
5. **记忆管家技能与梦境整理 ([.agents/skills/memory-keeper/](.agents/skills/memory-keeper/))**：
   - 智能体通过 `SKILL.md` 指引，在里程碑完成时归纳记忆，并通过 `consolidate.py` 定期整合去重并压制行数。
