"""
repo_tools.py - 基于 FastMCP 的免克隆纯内存仓库探索与精读工具
优点:
1. 彻底淘汰本地 subprocess git clone，零磁盘占用，零 IO 损耗
2. 通过 GitLab REST API 纯内存毫秒级读取任意分支文件
3. 原生遵循 FastMCP 工业级协议规范
"""
from langchain_core.tools import StructuredTool

from app.gitlab.mcp_server import (
    search_repositories as _search_repos_fn,
    get_project_details as _get_project_details_fn,
    list_branches as _list_branches_fn,
    list_repository_tree as _list_repo_tree_fn,
    grep_repository as _grep_repo_fn,
    get_file_contents as _get_file_contents_fn,
    get_project_labels as _get_project_labels_fn,
)

# 封装为标准 LangChain StructuredTool 供 Agent 直接调用
search_repositories = StructuredTool.from_function(
    func=_search_repos_fn,
    name="search_repositories",
    description="在 GitLab 中全局搜索仓库/项目，获取项目 ID 与元数据。"
)

get_project_details = StructuredTool.from_function(
    func=_get_project_details_fn,
    name="get_project_details",
    description="获取指定 GitLab 项目的完整详情、默认分支与访问状态。"
)

list_branches = StructuredTool.from_function(
    func=_list_branches_fn,
    name="list_branches",
    description="获取目标 GitLab 项目的所有远端分支列表（核验基准分支是否存在）。"
)

list_repository_tree = StructuredTool.from_function(
    func=_list_repo_tree_fn,
    name="list_repository_tree",
    description="免 clone 遍历目标仓库在指定分支下的目录树与文件列表（支持 path 子目录、recursive 递归、limit 条数及 keyword 关键词检索）。"
)

grep_repository = StructuredTool.from_function(
    func=_grep_repo_fn,
    name="grep_repository",
    description="免 clone 在目标仓库指定分支中执行 grep 全文检索（同时搜索匹配的文件路径与代码内容片段及行号，定位脚本、类名、函数或报错关键词极快）。"
)

get_file_contents = StructuredTool.from_function(
    func=_get_file_contents_fn,
    name="get_file_contents",
    description="免 clone 纯内存读取目标仓库在指定分支上的源码文件内容（如 Makefile, pyproject.toml 或特定代码）。"
)

get_project_labels = StructuredTool.from_function(
    func=_get_project_labels_fn,
    name="get_project_labels",
    description="获取目标 GitLab 项目的官方预设标签及颜色配置。"
)

__all__ = [
    "search_repositories",
    "get_project_details",
    "list_branches",
    "list_repository_tree",
    "grep_repository",
    "get_file_contents",
    "get_project_labels",
]
