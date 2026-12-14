# Git Conventions & Branching Strategy

## 1. 【分层授权红线】生产主干 `main` 严禁直提，特性 worktree 验完收口并可合入 `dev`
- **保护分支（`main`）严禁直提**：AI 助手严禁直接在 `main` 分支上执行 `git commit`、`git merge`、`git rebase` 或 `git push`，生产主干合入必须由人类验收确认后进行。
- **集成分支（`dev`）必须先经人类验收确认，且必须单 Commit 压缩后再线性快进合入**：
  - 特性 worktree 改完并跑通全量测试后，**只允许在当前特性分支完成提交**，随后向用户汇报改动与测试结果、等待用户实际验收；
  - **合入前必须 Squash 成 1 个完整 Commit**：若特性分支存在多个提交，合入 `dev` 前必须先压缩（Squash）为 **1 个**总结清楚全部改动的中文 Conventional Commit，**严禁一次性把多个/十几个零碎提交直接带入 `dev`**；
  - **严禁测试刚跑通就擅自直接合入 `dev`**！只有获得用户明确验收确认后，才执行 `git rebase dev` 与 `git merge --ff-only <分支>` 保持线性历史合入本地 `dev`（仍严禁未经许可 `git push`）。
- **隔离特性 worktree（`feat/*`、`fix/*`、`chore/*`）允许完工原子提交**：
  - 在独立 `git worktree` 特性分支上完成全部修改并**跑通全量测试/静态校验**后，允许 AI 在任务收口时一次性提交 **1 个**干净的原子 Commit，避免多线程并行开发产生未提交积压。
- **严禁碎提交（Anti-Micro-Commits）**：
  - 严禁“改一行代码提交一次”、“调一个样式提交一次”、“修一个小 bug 提交一次”。
- **高危操作严格确认**：
  - 涉及 `git reset`、`git clean`、`rm`、`git push` 等任何影响版本历史或销毁数据的操作，必须事先向用户说明意图并获得明确确认。

## 2. 提交信息规范 (Conventional Commits)
- **提交注释一律使用中文**，禁止无意义的纯英文（如 fix, update, modify 等）。
- 格式规范：`<type>(<scope>): <清晰中文描述背景与内容>`
  - `feat`: 新增业务功能或端点
  - `fix`: 修复具体缺陷
  - `refactor`: 既不修复错误也不添加功能的代码重构
  - `style`: 样式优化、格式化（不影响逻辑）
  - `test`: 补充或重构单元测试
  - `chore`: 构建配置、依赖、规则维护

## 3. 分支隔离与基准分支铁律
- **基准分支默认 `dev` 且动工前必须同步**：严禁基于 `main` 切分支；从 `dev` 切出并行开发分支或开始改动前，**必须先同步最新本地 `dev`**（基于最新 `dev` 检出或 `git rebase dev`）。
- **多分支同步与清理**：当 `dev` 更新或某分支合入 `dev` 后，主动检查其余 worktree/特性分支是否落后于 `dev`；对于**工作区干净且无冲突**的分支，列出清单供用户确认后批量执行 `git rebase dev`（严禁擅自改动有未提交修改的脏工作区）。
- **Git Worktree 隔离机制**：
  - 严禁在主仓工作区直接修改代码。
  - 必须由流水线调度器在本地缓存池通过 `git worktree add` 开辟独立隔离目录（如 `.worktrees/task_{id}`）。
  - 分支命名规范：`<issue_iid>-<type>-<slug>`（如 `1-feat-parallel-coder`、`2-fix-login-timeout`）。
  - 任务完工或失败退出后，必须通过 `git worktree remove` 安全销毁隔离区。
