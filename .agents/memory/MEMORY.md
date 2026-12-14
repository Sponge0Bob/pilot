# ab-pilot 智能体核心架构记忆索引 (MEMORY.md)

> 本文件是 ab-pilot 动态架构状态与长期记忆总索引（严格保持 <= 150 行）。
> 区别于 `.agents/rules/` 的静态消极红线约束，本文件及其关联主题记忆记录真实已落地的模块能力、架构决策（ADR）与当前演进状态。

---

## 1. 细分主题记忆导航 (Topic Pointers)

| 记忆主题文件 | 核心内容与关注点 | 关键约束与落地状态 |
| :--- | :--- | :--- |
| [git_workflow.md](topics/git_workflow.md) | Worktree 隔离拓扑、原子里程碑、GitLab 自动化 | dev 分支基线，规范化提交契约，机器人 MR 联动 |
| [web_task_contract.md](topics/web_task_contract.md) | StratisVibe 设计系统、路由接口、任务书规范 | 4 大必备章节双重校验，前后端解耦与静态中心 |
| [evaluator_architecture.md](topics/evaluator_architecture.md) | 物理前置探查 (Precheck) 与 0-5 级风险架构师审查 | `RequirementArchitectAgent` 多轮工具探查已就绪 |
| [gitlab_mcp_service.md](topics/gitlab_mcp_service.md) | 内网 GitLab 原生 FastMCP 10 大标准工具清单 | 基于 Python 原生 FastMCP，零 Node.js 运行时依赖 |
| [worktree_lifecycle.md](topics/worktree_lifecycle.md) | 主仓缓存池 + `.worktrees/task_{id}` 物理隔离 | 毫秒级增量同步，沙箱防路径穿越，生命周期安全清理 |

---

## 2. 系统当前已落地模块架构快照 (Architecture Snapshot)

- **全局配置与运行时**：
  - `config/settings.py` + `app/core/config.py`：Pydantic Settings 统一管理环境变量与外部端点。
  - LLM 端点：通过 `.env` 配置任意 OpenAI 兼容端点（支持云端 API 及本地 vLLM / Ollama 等私有化部署）。
  - Python 环境：`uv` 虚拟环境全托管（Python 3.12）。
- **Web 业务台与任务状态机**：
  - `app/web/`：Django 6.1 原生驱动，落地 StratisVibe 现代极简亮色主题与 `Pilot` 统一标识。
  - `app/web/models.py`：`CodingTask` 具备 `PENDING`/`EVALUATING`/`CONFIRMING`/`QUEUED`/`RUNNING`/`TESTING`/`SUCCESS`/`FAILED`/`REJECTED` 状态流转；集成 `get_pipeline_stages` 提供 5 阶段等宽流水线映射。
  - `app/web/views.py` 与模板：支持拟建 Issue 预览确认立项、一键启动/重试编码、优雅取消与删单同步关闭 GitLab Issue，看板同步 GitLab 标签色彩。
- **第一关准入与环境门禁**：
  - `app/evaluator/`：`precheck.py`（分支、宿主机测试路径及运行环境硬性探查）、`pipeline.py`（同名需求双层防重与全真建单）。
  - `app/agents/evaluator/`：`RequirementArchitectAgent` 结合 FastMCP 与环境发现工具执行 0-5 级安全审计、JSON 容错解析及原版 Markdown 保真附录。
- **第二关 Worktree 与自主编码引擎**：
  - `app/worktree/`：`manager.py`（bare 缓存池与 `task_{id}` 隔离生命周期）、`security.py`（路径边界与密钥脱敏）。
  - `app/agents/coder/`：基于 LangGraph + DeepAgents Harness 实现自主编码、单测自反思与 `find_hollow_tests_in_diff` 空心测试拦截。
  - `app/pipeline/orchestrator.py`：串联 Worktree -> CoderRunner -> `verify_merge_readiness` -> 推分支与状态回写。
- **GitLab 全真交付服务**：
  - `app/gitlab/`：`issues.py`、`merge_requests.py`（已移除 `GITLAB_DRY_RUN`，全真建单与发起 MR；内网 GitLab 版本为 `12.0.12 CE`）、`mcp_server.py`（仓库/分支/检索/Issue/MR 标准化工具）。
- **记忆增强与守卫系统 (Memory & Safety)**：
  - `.agents/memory/`：本索引文件及 topics 细化主题记忆。
  - `.agents/skills/memory-keeper/`：智能体记忆检查、更新与夜间整合（Dreaming）技能。
  - `app/core/memory/mcp_server.py`：FastMCP 记忆标准化查询与持久化服务。
  - `.agents/hooks.json`：前置工具拦截钩子，确定性阻断未授权提交与危险删除。

---

## 3. 核心技术决策基线 (ADRs)

1. **红线控制权原则**：代码提交必须等待人类用户验收并在网页或终端明确授权；严禁自作主张 commit / push。
2. **零噪音交互原则**：UI 控件标题拒绝括号说明，中性禁用替代红字说教，极简单行页脚。
3. **架构纯净与资产安全**：严禁私自物理删除（`rm -rf`）；新页面严禁凭空捏造 CSS，必须承接 StratisVibe。
4. **Markdown 强契约**：需求任务书仅支持纯 Markdown，缺失 4 大核心章节直接拒绝准入。
