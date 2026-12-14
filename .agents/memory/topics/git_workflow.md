# Git 工作流与版本控制架构记忆 (git_workflow)

## 1. 物理拓扑与 Worktree 隔离机制 (Isolation Topology)
- **主仓缓存池定位**：本地主仓作为只读 Bare/Mirror 增量缓存池，仅执行 `git fetch` 同步远程变更，避免并发克隆与主分支污染。
- **物理隔离工作树**：每个 `CodingTask` 绑定独立路径 `.worktrees/tasks/task_{task_id}/`，通过 `git worktree add -b <issue_iid>-<type>-<slug>` 创建隔离工作区。
- **分支检出基线**：以 `dev` 分支为基准检出开发分支，任务分支命名契约：`<issue_iid>-<type>-<slug>`（如 `12-feat-parallel-coder`、`15-fix-login-timeout`）。

## 2. 提交契约格式 (Commit Convention Format)
- **Conventional Commits 结构**：`<type>(<scope>): <中文概要描述>`
- 核心类型映射：`feat`（功能）、`fix`（缺陷）、`refactor`（重构）、`style`（样式）、`test`（测试）、`chore`（配置）。

## 3. GitLab 机器人凭证与 MR 自动化流转 (GitLab Bot & MR Automation)
- **鉴权中心**：系统通过 `config/settings.py` / `app/core/config.py` 注入统一机器人凭据 `GITLAB_PRIVATE_TOKEN`，无需普通用户上交私有 Token。
- **Issue 状态联动**：MR 创建时自动注入 `Closes #IssueID`，合入后自动关闭关联 GitLab Issue。
- **评审流转分配**：机器人账号作为 Committer 发起 MR，自动指定提单用户为唯一的 Reviewer。

## 4. 经验性边界情况与异常恢复 (Empirical Edge Cases & Recovery)
- **游离 HEAD 防范**：Worktree 初始化强制指定 `-b` 新分支，防止处于 Detached HEAD 状态导致提交丢失。
- **缓存池锁恢复**：主仓增量 fetch 遇到 `.git/index.lock` 冲突时，捕获异常并等待重试。
- **脏工作树幂等清理**：任务取消或完工归档时，执行 `git worktree remove --force` 并触发 `git worktree prune` 清理孤立元数据。
