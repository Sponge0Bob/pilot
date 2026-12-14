"""
app.agents.evaluator.tools - 架构师智能体专属工具套件 (全面升级为 FastMCP + 物理探查)
"""
from .fs_tools import check_filesystem_path
from .env_tools import check_runtime_environment, list_host_environments
from .repo_tools import (
    search_repositories,
    get_project_details,
    list_branches,
    list_repository_tree,
    grep_repository,
    get_file_contents,
    get_project_labels,
)

ARCHITECT_TOOLS = [
    check_filesystem_path,
    list_host_environments,
    check_runtime_environment,
    get_project_details,
    list_branches,
    list_repository_tree,
    grep_repository,
    get_file_contents,
    get_project_labels,
]

__all__ = [
    "check_filesystem_path",
    "list_host_environments",
    "check_runtime_environment",
    "search_repositories",
    "get_project_details",
    "list_branches",
    "list_repository_tree",
    "grep_repository",
    "get_file_contents",
    "get_project_labels",
    "ARCHITECT_TOOLS",
]
