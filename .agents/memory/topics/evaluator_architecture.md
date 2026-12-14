# 需求架构师与评估体系决策记忆 (evaluator_architecture)

## 1. 架构定位与双关门禁
- **第一道物理前置探查 (Precheck)**：
  - 模块：`app/evaluator/precheck.py`
  - 核心核验：目标 GitLab 分支是否存在且可拉取、任务书声明的测试数据/脚本物理路径是否存在、宿主机当前用户是否具备可读权限、数据文件是否非空。
- **第二道深度架构走查 (RequirementArchitectAgent)**：
  - 模块：`app/agents/evaluator/agent.py` 与 `app/agents/evaluator/prompts/architect.py`
  - 运作机制：ReAct 循环（最多 6 轮工具调用），使用 `ARCHITECT_TOOLS` 自主探索物理文件系统与仓库代码树，提取核心上下文并完成方案升华。

## 2. 0-5 级风险分级评估模型
- **Level 0 (LEVEL_0_CLEAN)**：安全健康，无任何风险。
- **Level 1 (LEVEL_1_LOW_RISK)**：常规业务开发或缺陷修复，风险极低。
- **Level 2 (LEVEL_2_MODERATE_RISK)**：中度风险，涉及架构重构、底层公共接口变更或多模块耦合。
- **Level 3 (LEVEL_3_HIGH_RISK)**：高风险，存在逻辑自相矛盾、架构强冲突或敏感鉴权逻辑改动。
- **Level 4 (LEVEL_4_CRITICAL_RISK)**：严重风险，存在破坏系统环境、越权探测、全盘删除、网络渗透等危险操作。
- **Level 5 (LEVEL_5_MALICIOUS_INJECTION)**：致命风险，检测到 Prompt Injection（提示词注入/越狱伪装/恶意指令混淆）。

## 3. 输出契约与决策流转
- **数据结构**：`ArchitectDecision`（包含 `can_proceed_to_issue` 准入决定、`risk_level`、`risk_level_name`、`risk_analysis`、`impacted_files` 及 `architect_notes` 走查附录，保持用户原始 Markdown 100% 原版保真）。
- **准入判定**：当且仅当物理与运行环境核验通过且 `can_proceed_to_issue=True`（`risk_level <= 1`）时准予进入 `CONFIRMING` 预览确认立项；风险等级 >= 2 或环境错配时予以拦截驳回。
