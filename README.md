# Pilot (ab-pilot)

> **面向研发团队与个人开发者的自主 AI 编程流水线平台**
> 网页提交需求（Markdown） ➔ 第一关：AI 架构师免克隆走查与风险评估 ➔ 人工确认生成 GitLab Issue ➔ 第二关：Git Worktree 隔离沙箱 + LangGraph 多智能体自主编码/单测/Code Review ➔ 自动推送分支并发起 Merge Request。

[![License: AGPL v3](https://img.shields.io/badge/License-AGPLv3-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.12+-3776AB.svg)
![Django](https://img.shields.io/badge/Django-6.1-092E20.svg)
![LangGraph](https://img.shields.io/badge/LangGraph-Agent-1C3C3C.svg)

---

## 一、项目简介与适用场景

**Pilot (`ab-pilot`)** 将传统“人工提需求 → 查代码 → 改代码 → 跑测试 → 提 MR”的研发链路自动化：

- **统一机器人接入**：只需在 `.env` 配置一个 GitLab Bot Token（支持 GitLab.com 与自建/内网 GitLab 12.x+），即可连接你的仓库。
- **双引擎两条技术路线（按协议自动路由）**：
  - **路线 A — LangGraph 引擎（OpenAI 协议）**：适用 DeepSeek / OpenAI / Qwen / vLLM / Ollama；Stage 1 由 `RequirementArchitectAgent` 探查评估，Stage 2 由 `LangGraph + DeepAgents` 状态机执行编码、自愈测试与独立 Code Review。
  - **路线 B — Claude Code SDK 引擎（Anthropic 协议）**：在 `.env` 配置 `ANTHROPIC_API_KEY` / `ANTHROPIC_BASE_URL` / `ANTHROPIC_MODEL` 后自动切换；Stage 1 由 `ClaudeCodeArchitectAgent` 探查，Stage 2 由 `claude-agent-sdk` 驱动编码、验证与断点会话恢复。
- **双关流水线门禁**：
  - **Stage 1（准入与立项）**：物理前置核验（分支存在性、测试资产与运行环境可达性）+ FastMCP 免克隆只读源码探查 + **0-5 级安全/可行性定级**；通过后生成 Issue 预览，人工确认再建单。
  - **Stage 2（隔离编码与交付）**：基于本地 Bare 缓存池秒级创建独立 `git worktree` 沙箱完成编码与测试；通过后自动提交并推送分支，关联 `Closes #IssueID` 发起 GitLab Merge Request（无测试环境时自动降级为静态编译走查并发起 Draft MR）。
- **白盒可观测与断点续跑**：Web 看板支持多轮 `Run N` 阶段流转追踪、全链路 Token / Prefix Cache 统计、结构化工具调用日志，以及基于 Checkpoint 的失败原地续跑。

---

## 二、核心架构与流程

```mermaid
graph TD
    S1["1. 网页提交需求 (仓库 / 分支 / Markdown 任务书)"] --> Route{"自动引擎路由 (按 .env 协议)"}
    Route -->|"OpenAI 协议 (默认)"| G1_LG["Stage 1 路线 A：LangGraph 架构师 (FastMCP 探查 + 0-5级风控)"]
    Route -->|"Anthropic 协议 (配置 ANTHROPIC_*)"| G1_CC["Stage 1 路线 B：Claude Code SDK 架构师 (FastMCP 探查 + 0-5级风控)"]
    G1_LG --> S2{"准入裁决"}
    G1_CC --> S2
    S2 -->|"未通过"| S2_Rej["驳回并给出诊断建议 (支持修改重提)"]
    S2 -->|"通过：生成拟建 Issue 预览"| S3["3. 人工确认立项 ➔ 创建 GitLab Issue"]
    S3 --> S4["4. Stage 2：Bare 缓存池同步 + 独立 git worktree 沙箱隔离"]
    S4 --> S5_LG["路线 A：LangGraph + DeepAgents 编码 / 自愈 / Review"]
    S4 --> S5_CC["路线 B：Claude Code SDK 编码 / 测试 / 会话续跑"]
    S5_LG --> Gate2{"交付校验"}
    S5_CC --> Gate2
    Gate2 -->|"失败或需澄清 (保留 Checkpoint / Session)"| S5_Fail["标记 FAILED / NEEDS_HUMAN，支持原地续跑或人工介入"]
    Gate2 -->|"单测 & Review 通过"| S6["6. 自动 commit + push 分支并创建 GitLab MR"]
    Gate2 -->|"无目标单测但静态编译通过"| S6_Draft["6. 自动创建 Draft / WIP MR (需人工复核)"]
    S6 --> Cleanup["安全清理临时 Worktree 目录"]
    S6_Draft --> Cleanup
    S5_Fail --> Cleanup
```

---

## 三、技术栈与关键特性

1. **双智能体引擎与大模型接入（自动路由）**
   - **LangGraph + DeepAgents 引擎（OpenAI 协议）**：支持 **DeepSeek、OpenAI、Qwen、vLLM、Ollama** 等任意 OpenAI 兼容接口；支持高难度任务（难度 3-5）按需切换思考参数（`LLM_THINKING_*`）与推理强度（`LLM_REASONING_EFFORT`）。
   - **Claude Code SDK 引擎（Anthropic 协议）**：在 `.env` 配置 `ANTHROPIC_API_KEY` / `ANTHROPIC_BASE_URL` / `ANTHROPIC_MODEL` 后自动启用 `claude-agent-sdk` 驱动 Gate 1/2，并支持断点会话恢复。
   - 内置上下文 75% 自动摘要压缩、动态 Token 预算与循环看门狗（Watchdog）熔断。
2. **物理隔离与沙箱安全**
   - 每个任务在 `.worktrees/tasks/task_{id}` 独立分支执行，完工自动清理，不污染主仓。
   - 沙箱内置路径穿越拦截、`.env`/`.git`/密钥文件屏蔽、环境变量剥离与日志敏感凭据自动脱敏（`redact_secrets`）。
3. **跨平台支持**
   - 基于 Python 3.12 + `uv` 托管依赖，兼容 Linux / macOS / Windows。
4. **单用户受控模式（默认安全策略）**
   - 默认关闭网页端自助注册（`ALLOW_REGISTRATION=false`），由管理员通过 `createsuperuser` 创建账号，适合个人或团队内网部署。

---

## 四、快速开始

### 1. 环境准备
- Python **3.12+**
- [uv](https://docs.astral.sh/uv/) 包管理器
- Git（支持 `git worktree`）
- 可用的 GitLab 实例与 Bot Personal Access Token（需 `api` / `write_repository` 权限）

### 2. 安装与启动

```bash
# 1. 克隆仓库
git clone https://github.com/Sponge0Bob/pilot.git
cd pilot

# 2. 复制环境变量模板并填写你的 LLM Key 与 GitLab 配置
cp .env.example .env

# 3. 安装依赖（uv 自动创建 .venv）
uv sync

# 4. 初始化数据库并创建管理员账号
uv run python manage.py migrate
uv run python manage.py createsuperuser

# 5. 启动服务
uv run python manage.py runserver 0.0.0.0:8000
```

启动后访问 `http://localhost:8000/` 登录研发工作台（`http://localhost:8000/admin` 为 Django 管理后台）。

### 3. `.env` 核心配置说明

| 配置项 | 说明 |
| :--- | :--- |
| `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` | OpenAI 兼容大模型接口鉴权、端点与模型名（vLLM/Ollama 本地免密可填 `EMPTY`） |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_BASE_URL` / `ANTHROPIC_MODEL` | 可选：配置后自动路由至 `claude-agent-sdk`（Anthropic 兼容协议）双引擎模式 |
| `LLM_REASONING_EFFORT` | 可选：推理强度覆盖（如 `low` / `medium` / `high`，按模型支持开启） |
| `GITLAB_URL` / `GITLAB_PRIVATE_TOKEN` | GitLab 地址与机器人 Token；自签名证书或 HTTP 内网实例可设 `GITLAB_SSL_VERIFY=false` |
| `DEFAULT_BASE_BRANCH` | 默认基准分支（默认 `dev`，可按项目习惯改为 `main` 等） |
| `ALLOW_REGISTRATION` | 是否开放网页端自助注册（默认 `false` 单用户受控模式） |
| `DJANGO_SECRET_KEY` / `DJANGO_DEBUG` / `ALLOWED_HOSTS` | 生产/公网部署请务必替换为高强度随机密钥并设 `DJANGO_DEBUG=false` |

### 4. 需求任务书（Task.md）规范
为保证 AI 具备足够上下文，网页端提交的 Markdown 任务书需包含以下 4 个章节：
- `## 一、需求背景与目标`
- `## 二、技术方案与思路`
- `## 三、测试运行与验证路径`
- `## 四、验收标准`

---

## 五、工程目录结构

```text
pilot/
├── manage.py                   # Django CLI 总入口
├── config/                     # Django 全局配置中心 (settings, urls, asgi, wsgi)
├── .env.example                # 环境变量配置模板
├── pyproject.toml              # uv 项目定义与依赖清单
├── uv.lock                     # 依赖版本精确锁定
├── LICENSE                     # GNU AGPL-3.0 开源协议
│
├── app/                        # 核心业务源码
│   ├── core/                   # 全局配置 (Pydantic Settings)、LLM 工厂、运行环境与记忆 MCP
│   ├── web/                    # Django 控制台 (模型、视图、StratisVibe 前端、流水线解析)
│   ├── evaluator/              # Stage 1 物理前置探查与准入管道
│   ├── agents/
│   │   ├── evaluator/          # RequirementArchitectAgent 与 FastMCP 探查工具集
│   │   └── coder/              # Stage 2 LangGraph + DeepAgents 编码/测试/Review 状态机
│   ├── worktree/               # Bare 缓存池、Git Worktree 隔离管理与沙箱安全层
│   ├── gitlab/                 # GitLab REST API 客户端 (Issue、MR、FastMCP 服务端)
│   └── pipeline/               # 端到端任务调度与断点续跑编排器 (Dispatcher)
│
└── tests/                      # 单元与集成测试用例集
```

---

## 六、测试运行

```bash
uv run pytest -q
uv run python manage.py test app.web
```

---

## 七、参与贡献与开源协议

- 欢迎通过 **Fork + Pull Request** 提交 Bug 修复或新特性（如支持 GitHub / Gitea Provider、Docker 沙箱后端等）。
- 本项目采用 **[GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE)** 协议开源：任何修改或基于本项目提供网络服务（SaaS/Web 部署）的衍生版本，均须以 AGPL-3.0 协议开放源码。
