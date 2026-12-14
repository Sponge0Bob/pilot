# GitLab 原生 FastMCP 服务决策记忆 (gitlab_mcp_service)

## 1. 架构定位与选型
- **实现模块**：`app/gitlab/mcp_server.py`
- **选型原则**：
  - 基于 Python 原生 `mcp.server.fastmcp.FastMCP`。
  - 零 Node.js 运行时依赖，完全收敛在 `uv` 虚拟环境中。
  - 通过 `python-gitlab` 原生封装对接企业内网自建 GitLab 服务（`12.0.12 CE`），私密 Token (`GITLAB_PRIVATE_TOKEN`) 统一由后端管理。

## 2. 11 大标准化 MCP 工具清单
1. `search_repositories(query, per_page)`: 按关键词检索内网 GitLab 项目。
2. `get_project_details(project_id)`: 获取指定项目的完整元数据与配置。
3. `list_branches(project_id)`: 列举项目所有远程分支状态与保护属性。
4. `list_repository_tree(project_id, path, ref, recursive, keyword)`: 遍历或按关键词检索仓库指定分支的文件与目录树。
5. `grep_repository(project_id, query, ref, ...)`: 按文件名或代码内容全文检索仓库。
6. `get_file_contents(project_id, file_path, ref)`: 免克隆读取仓库特定版本下的文件内容。
7. `get_project_labels(project_id)`: 动态拉取项目可用标签池与色值。
8. `create_issue(project_id, title, description, labels)`: 自动创建新 Issue。
9. `list_issues(project_id, state, search)`: 查询项目的 Issue 清单与状态。
10. `create_branch(project_id, branch_name, ref)`: 基于指定基线创建远程特性分支。
11. `create_merge_request(...)`: 编码完成后发起自动 MR。

## 3. 消费与调用方式
- 可直接通过 FastMCP Stdio 协议对接到外部客户端。
- 可通过 `langchain-mcp-adapters` 直接转换为 LangChain / LangGraph 兼容工具，供自主智能体调度。
