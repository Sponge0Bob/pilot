# ab-pilot (AutoBot Pilot)

> 面向研发团队的自主 AI 编程流水线平台：网页提需求 ➔ GitLab 建立 Issue ➔ 独立 Worktree 隔离 ➔ LangGraph 智能体自主编码 ➔ 自动化测试自反思 ➔ 自动推送并创建 Merge Request。

---

## 一、模拟真人研发的核心 8 步流程

系统完整复刻一个规范的研发工程师从接需求到交付 MR 的全生命周期：

```mermaid
graph TD
    S1["1. 网页提需求 (选仓库/分支/描述)"] --> S2["2. 自动建 GitLab Issue (Bot 身份建单打标)"]
    S2 --> S3["3. 秒级开辟独立分支 (主仓缓存 + git worktree 隔离)"]
    S3 --> S4["4. 认知大脑检索代码 (list_dir / search_code)"]
    S4 --> S5["5. 精准阅读与定位 (read_file)"]
    S5 --> S6["6. 编码与修改实现 (write_file + replace_in_file)"]
    S6 --> S7{"7. 双层校验策略 (单元测试 / 语法编译走查)"}

    S7 -->|"测试失败 (未超限)：携带报错堆栈自愈重试"| S5
    S7 -->|"测试通过"| S8["8. 自动 push 分支并创建 GitLab MR"]
    S7 -->|"无单测但语法通过"| S8_Draft["8. 自动 push 分支并创建 Draft MR (需人工复核)"]
    S7 -->|"超过最大重试次数"| S8_Fail["标记失败，回写 Issue 通知人工介入"]

    S8 --> Cleanup["清理临时 Worktree 目录，释放磁盘"]
    S8_Draft --> Cleanup
    S8_Fail --> Cleanup
```

---

## 二、系统核心技术决策基线（已对齐）

1. **AI 智能体核心（大脑）**
   - **核心框架**：`LangGraph` 状态图（管理 State、Tools、自反思循环）。
   - **兜底方案**：架构解耦，预留 `opencode run` 适配接口。
   - **大模型基座**：支持任意兼容 OpenAI 协议的云端或私有化大模型（如 OpenAI、DeepSeek、Qwen、vLLM、Ollama 等），通过 `.env` 统一配置端点与模型名。
   - **文件修改工具集**：全量覆盖写 `write_file` + 局部精准替换 `replace_in_file`。

2. **代码底座与物理隔离**
   - **缓存池策略**：本地维护目标仓库中心主仓缓存，新任务毫秒级 `git fetch` 增量同步。
   - **工作区隔离**：每次任务创建独立的 `git worktree` 临时目录，完工即刻销毁，零并发冲突、零磁盘污染。

3. **GitLab 集成**
   - **鉴权身份**：采用统一的专职机器人账号（Bot Token），全权负责 Issue 创建、进度评论与 MR 发起。
   - **闭环关联**：MR 自动关联 `Closes #IssueID`，并自动分配提单人为 Reviewer。

4. **校验与自愈策略**
   - **双层校验**：优先执行目标工程自身的单元测试（`pytest` / `npm test`）。
   - **安全兜底**：若无单元测试，自动降级为语法编译（`py_compile` / `lint`）走查，并将 MR 标记为 `Draft`。
   - **自反思上限**：最多允许 3 次错误反馈重修循环，防止死循环消耗算力。

5. **任务调度与高并发架构**
   - **控制台核心**：采用标准内嵌式 Django 架构（根目录 `manage.py` + `config/` 配置中心 + `app/web/` 业务管理）。
   - **并发演进**：采用解耦调度器（Dispatcher），前期单机轻量数据库队列（并发信号量 2~3），架构无缝兼容未来扩展至 `Redis + Celery` 分布式集群。

---

## 三、当前工程目录结构

```text
ab-pilot/
├── manage.py                   # Django CLI 总入口
├── config/                     # Django 全局配置中心 (settings, urls, asgi)
├── .env                        # 本地环境变量 (私密配置，由 .env.example 复制创建，禁止提交)
├── .env.example                # 环境变量模板
├── pyproject.toml              # uv 项目定义与依赖清单
├── uv.lock                     # 依赖版本精确锁定
├── README.md                   # 平台技术方案与权威蓝图 (本文件)
│
├── app/                        # 核心业务源码
│   ├── web/                    # Django 业务 App (数据模型、Admin后台、提单视图)
│   ├── core/                   # 全局配置解析与底层通用库
│   ├── agents/                 # 智能体目录 (主攻 LangGraph Coder)
│   │   └── coder/              # 编码 Agent (State, Tools, Graph)
│   ├── worktree/               # Git Worktree 隔离生命周期管理
│   ├── gitlab/                 # GitLab API 交互封装
│   └── pipeline/               # 任务串联编排器 (Dispatcher)
│
└── tests/                      # 单元与集成测试用例
```

---

## 四、开发与运行指令

```bash
# 1. 准备本地环境变量并填写配置
cp .env.example .env

# 2. 还原虚拟环境
uv sync

# 3. 数据库迁移与创建管理员账号（默认单用户受控模式，需先创建初始账号）
uv run python manage.py migrate
uv run python manage.py createsuperuser

# 4. 启动服务
uv run python manage.py runserver 0.0.0.0:8000
```
访问 `http://localhost:8000/` 登录研发工作台（或访问 `http://localhost:8000/admin` 进入 Django 管理后台）。
