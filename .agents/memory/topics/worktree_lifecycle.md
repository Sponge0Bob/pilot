# Worktree 物理隔离与生命周期决策记忆 (worktree_lifecycle)

## 1. 核心架构与隔离哲学
- **主仓保护与缓存池机制**：
  - 本地主仓（bare 缓存池）仅负责增量 `git fetch` 同步远程提交，毫秒级响应，杜绝并发克隆开销。
  - 严禁在主仓工作区直接进行代码修改，避免多任务并发状态污染。
- **独立 Worktree 物理隔离**：
  - 每一个 CodingTask 自动开辟独立的目录：`.worktrees/tasks/task_{task_id}/`（Bare 缓存池置于 `.worktrees/repos/project_{id}.git`）。
  - 基于基准分支（默认 `dev`）通过 `git worktree add -b <issue_iid>-<type>-<slug>` 创建隔离工作区。

## 2. 安全边界与沙箱访问控制
- **路径穿越防御**：智能体代码读写工具（`write_file`, `replace_in_file`）必须做物理边界鉴权，禁止包含 `../`，绝对限定在当前任务绑定的 worktree 根路径内。
- **工作区路径锁定与显式声明陷阱 (Runtime Working Directory Pitfall)**：
  - 智能体宿主环境（如 AGY）的当前工作目录在启动时固定为主仓根目录，无法物理感知底层 `git worktree` 的创建。
  - 踩坑经验：若未在任务前置指令中明确声明隔离路径，智能体将默认回落到主仓 `dev` 分支修改代码。
  - 规避契约：若要在隔离区工作，调用命令或文件读写时必须强制显式使用 `.worktrees/<name>/` 绝对前缀，或由用户在会话起始显式声明。
- **物理销毁保护与干净清理规范**：
  - 严禁静默销毁工作区外的任何文件或主仓历史。
  - 任务正常完工提单或人工取消后，执行标准四步清理回路，杜绝幽灵元数据残留：
    1. `git worktree remove --force .worktrees/task_{task_id}`
    2. `git worktree prune`
    3. `git branch -d <branch_name>`
    4. `git worktree list` 核验仅存主工作区。

## 3. 当前实现状态与联动链路
- **已落地模块**：`app/worktree/manager.py`（Bare 缓存池增量同步、Worktree 创建/提交/推送与安全清理）与 `app/worktree/security.py`（沙箱路径边界防御与密钥脱敏）。
- **协同链路**：由 `app/pipeline/orchestrator.py` 在任务启动时创建隔离工作区，交付 `app/agents/coder/` 编写与测试，完工推送后安全移除隔离目录。
