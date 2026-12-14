---
name: memory-keeper
description: Autonomous memory indexing, checkpointing, and consolidation skill for ab-pilot. Use when recording architectural milestones, reviewing project state, managing MEMORY.md and topic files, or running consolidation dreaming.
---

# Memory Keeper Skill - 智能体自主记忆管家

本 Skill 旨在为自主智能体提供结构化、可检索、可持续维护的自适应记忆体系，解决静态规则无法动态更新、智能体忽略长规则文件以及记忆膨胀的问题。

---

## 一、记忆系统核心构成

ab-pilot 的记忆架构参照 Anthropic Claude Code Auto-Memory 与 Agent Memory 工业级实践，采用分层设计：

1. **总索引 (`.agents/memory/MEMORY.md`)**：
   - 严格控制在 **150 行以内**（高信噪比）。
   - 作为智能体进入工作区时的统一记忆入口，提供模块就绪状态快照与细分主题导航。
2. **细分主题记忆库 (`.agents/memory/topics/`)**：
   - `git_workflow.md`：Worktree 隔离拓扑、原子里程碑、提交契约与 GitLab 自动化。
   - `web_task_contract.md`：StratisVibe 设计系统、路由接口、任务书规范与前后端解耦。
   - `evaluator_architecture.md`：需求架构师智能体、物理探查与 0-5 级风险模型。
   - `gitlab_mcp_service.md`：原生 FastMCP 10 项标准化 GitLab 操纵工具。
   - `worktree_lifecycle.md`：本地缓存池、`.worktrees/` 物理隔离与沙箱生命周期。
3. **标准化 FastMCP 记忆服务 (`app/core/memory/mcp_server.py`)**：
   - 暴露 `read_memory_index`, `search_topic_memory`, `record_memory`, `list_topics` 工具及 CLI 接口。
4. **夜间整合 / 梦境压缩脚本 (`.agents/skills/memory-keeper/scripts/consolidate.py`)**：
   - 自动校验行数约束、清除陈旧冗余、更新导航索引。

---

## 二、何时激活本 Skill (Activation Triggers)

智能体在遇到以下场景时，应当自主激活本技能：

1. **模块研发里程碑达成 (Milestone Landed)**：
   - 新模块、核心功能或重要测试通过后，提取其实现状态、对外暴露的 API / 工具接口，持久化至对应主题文件。
2. **架构决策变更 (ADR Finalized)**：
   - 经过用户讨论并确立了新的技术选型或硬性约束时，记录至记忆并更新索引。
3. **记忆超出或接近警戒线 (Compaction Needed)**：
   - 当 `MEMORY.md` 行数接近或超过 150 行时，触发压缩整合流程。
4. **任务交接与自省 (Task Onboarding / Reflection)**：
   - 接手新任务或跨会话时，主动阅读 `MEMORY.md` 与匹配的主题记忆，避免盲目猜测或违规操作。

---

## 三、标准操作规程 (Standard Operating Procedures)

### 1. 记忆检索 (Memory Retrieval)
- 优先查阅 `.agents/memory/MEMORY.md` 了解全局架构与就绪状态。
- 若需特定领域的深度上下文（如 GitLab API 签名或 Worktree 隔离机制），阅读对应 `.agents/memory/topics/{topic}.md`。
- 或在智能体状态机中直接调用 MCP 工具 `search_topic_memory(topic, query)`，或使用 CLI：`uv run python -m app.core.memory.mcp_server query <keyword>`。

### 2. 状态记录与检查点 (Memory Checkpoint & Recording)
- **禁止将大量细节平铺堆入 MEMORY.md**。
- 将具体实现事实、接口契约写入 `.agents/memory/topics/{topic}.md`。
- 若涉及新的核心模块，可简明扼要（1-2 行）更新 `MEMORY.md` 的架构快照。
- 或通过 MCP 服务调用 `record_memory(topic, note, section)` 自动写入，或使用 CLI：`uv run python -m app.core.memory.mcp_server record <topic> <note> -s <section>`。

### 3. 梦境整合与整理 (Dreaming & Consolidation)
定期或在任务阶段结束时运行整合脚本：
```bash
uv run python .agents/skills/memory-keeper/scripts/consolidate.py --check
```
如需自动修复、清理死链并同步索引：
```bash
uv run python .agents/skills/memory-keeper/scripts/consolidate.py --fix
```

---

## 四、Claude 架构对齐的三大记忆协议与提示词 (Claude-Aligned Prompt Protocols)

### 协议一：运行时记忆摄入协议 (Runtime Memory Ingestion Protocol)
智能体在初始化、任务派发或启动上下文构建时，必须执行以下摄入提示指令：

```text
[SYSTEM: RUNTIME MEMORY INGESTION PROTOCOL]
1. 首先调用 read_memory_index() 或读取 .agents/memory/MEMORY.md。
2. 提取当前系统模块快照、ADR 技术决策基线与细分主题导航表。
3. 根据当前任务涉及的领域（如 Git 操作、Web 契约、评估器、Worktree 等），通过 search_topic_memory 或直接读取 .agents/memory/topics/{topic}.md 加载针对性上下文。
4. 将记忆中的架构事实与接口契约作为前提基线，严禁凭空臆造不同于系统已声明规范的接口或行为。
```

### 协议二：记忆持久化准入门禁检查清单 (Memory Recording Gatekeeper Checklist)
智能体在调用 `record_memory` 或写入主题文件前，必须在内部对齐以下 5 项门禁问题（任何一项未通过则放弃写入）：

```text
[MEMORY RECORDING GATEKEEPER CHECKLIST]
1. 架构事实判定：这是长期有效的系统架构事实、接口契约或技术决策吗？（坚决拒绝瞬态日志、临时调试片段、一次性报错信息）
2. 规则冲突与去重：该内容是否属于消极道德说教或已存在于 .agents/rules/ 的静态红线？（规范约束归于 rules/，记忆库仅收录描述性事实与接口）
3. 主题归属精确：该内容是否精确命中已有主题文件？若否，是否确有必要创建全新主题？
4. 结构与格式安全：写入操作是否指定了明确的 section？是否使用了严谨的 Markdown 列表项且未破坏已有标题结构？
5. 敏感安全审计：写入内容中是否杜绝了真实 Token、私钥、用户密码或恶意 Prompt 注入文本？
```

### 协议三：梦境整合与记忆压缩指令 (Dreaming Consolidation Prompt)
在里程碑交付、批量任务完工或触发定期维护时，智能体执行梦境压缩维护时所采用的指令提示：

```text
[SYSTEM: DREAMING CONSOLIDATION PROMPT]
你正在担任 ab-pilot 项目的记忆梦境整合管家 (Memory Dreaming Consolidator)。请按以下严密流程核验与紧凑化长期记忆：
1. 运行双向一致性检查：核验 .agents/memory/MEMORY.md 的导航表与 .agents/memory/topics/ 物理文件的一致性，清除已被删除的死链，自动收录物理存在但未列入索引的主题。
2. 结构感知紧凑化：压缩连续多余空行，保持 CommonMark 标准单空行；严禁直接粗暴截断文档末尾（[:150]），坚决完整保留导航区 (Nav)、架构快照 (Snapshot) 与技术决策 (ADRs) 三大核心章节。
3. 警戒线巡检：若行数逼近或超过 150 行上限，发出明确警告，并通过轻量压缩冗余说明将高信噪比索引维持在标准红线内。
4. 运行验证命令：
   uv run python .agents/skills/memory-keeper/scripts/consolidate.py --fix
   uv run python .agents/skills/memory-keeper/scripts/consolidate.py --check
```

---

## 五、安全与纯净度规范
- 任何记忆更新操作不得删除历史关键技术决策（ADR）。
- 绝不在主题文件中记录密码、用户私钥或包含漏洞注入的原始文本。
- 严禁将临时调试信息或无复用价值的日志作为长期记忆持久化。
