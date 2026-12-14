"""
mcp_server.py - 基于 Python 原生 FastMCP 的 GitLab 专属 MCP 服务端
特性:
1. 100% 原生支持 GitLab.com 与自建 GitLab 实例 (PRIVATE-TOKEN 鉴权)
2. 零 Node.js 依赖，全量收敛于 uv 虚拟环境
3. 提供涵盖 Issue、MR、代码树、分支、文件读取与标签的 10 大标准化 MCP 工具
"""
import logging
import re
from typing import List, Optional, Dict, Any
from mcp.server.fastmcp import FastMCP
from app.core.config import settings
from .client import GitLabClient

logger = logging.getLogger(__name__)

# 创建 FastMCP 实例
mcp = FastMCP(
    "GitLab-Internal-MCP",
    dependencies=["python-gitlab>=8.6.0", "pydantic>=2.14.0"]
)


@mcp.tool()
def search_repositories(query: str, per_page: int = 10) -> List[Dict[str, Any]]:
    """
    在 GitLab 中搜索项目/仓库。
    参数:
        query: 仓库关键词 (如 web-app, data-pipeline 等)
        per_page: 返回数量限制，默认 10
    """
    gl = GitLabClient.get_client()
    projects = gl.projects.list(search=query, per_page=per_page)
    return [
        {
            "id": p.id,
            "name": p.name,
            "path_with_namespace": p.path_with_namespace,
            "description": p.description,
            "default_branch": p.default_branch,
            "web_url": p.web_url,
        }
        for p in projects
    ]


@mcp.tool()
def get_project_details(project_id: int) -> Dict[str, Any]:
    """
    获取指定 GitLab 项目的完整元数据、默认分支与访问统计。
    参数:
        project_id: GitLab 项目数字 ID (如 27)
    """
    project = GitLabClient.get_project(project_id)
    return {
        "id": project.id,
        "name": project.name,
        "path_with_namespace": project.path_with_namespace,
        "default_branch": project.default_branch,
        "web_url": project.web_url,
        "open_issues_count": getattr(project, "open_issues_count", 0),
        "visibility": project.visibility,
    }


@mcp.tool()
def list_branches(project_id: int) -> List[Dict[str, Any]]:
    """
    获取目标 GitLab 项目的所有远端分支列表。
    参数:
        project_id: GitLab 项目数字 ID
    """
    project = GitLabClient.get_project(project_id)
    branches = project.branches.list(all=True)
    return [
        {
            "name": b.name,
            "merged": b.merged,
            "protected": b.protected,
            "default": b.default,
        }
        for b in branches
    ]


@mcp.tool()
def list_repository_tree(
    project_id: int,
    path: str = "",
    ref: str = settings.DEFAULT_BASE_BRANCH,
    recursive: bool = False,
    limit: int = 300,
    keyword: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    遍历目标仓库在指定分支或提交下的文件与目录树（优先展示浅层根目录条目）。
    参数:
        project_id: GitLab 项目数字 ID
        path: 子目录路径（留空表示项目根目录）
        ref: 分支名、Tag 或 Commit SHA (如 master 或 dev)
        recursive: 是否递归遍历子目录，默认 False
        limit: 最多返回条目数，默认 300
        keyword: 可选文件名/路径关键词过滤（不区分大小写）
    """
    project = GitLabClient.get_project(project_id)
    items = project.repository_tree(path=path, ref=ref, recursive=recursive, all=True)

    if keyword:
        kw_lower = keyword.strip().lower()
        items = [it for it in items if kw_lower in it.get("path", "").lower()]

    # 按路径层级浅->深排序，确保根目录核心文件与脚本不会被深层依赖目录淹没
    items_sorted = sorted(
        items,
        key=lambda it: (it.get("path", "").count("/"), it.get("type") != "tree", it.get("path", "").lower()),
    )

    result = [
        {
            "name": item["name"],
            "type": item["type"],  # 'tree' 为目录, 'blob' 为文件
            "path": item["path"],
        }
        for item in items_sorted[:limit]
    ]

    if len(items_sorted) > limit:
        result.append({
            "name": "TRUNCATED",
            "type": "notice",
            "path": f"[列表已截断：共 {len(items_sorted)} 项，仅展示前 {limit} 项；如需确认特定文件是否存在，请传入 keyword 或直接调用 get_file_contents]",
        })

    return result


@mcp.tool()
def grep_repository(
    project_id: int,
    query: str,
    ref: str = settings.DEFAULT_BASE_BRANCH,
    max_results: int = 20,
) -> Dict[str, Any]:
    """
    免克隆在 GitLab 指定分支中执行全文 grep 检索（同时检索匹配的文件路径与代码内容片段）。
    参数:
        project_id: GitLab 项目数字 ID
        query: 检索关键词、函数名、类名、报错字符串或文件名（如 BarcodeTranslator, trust-example-test.sh）
        ref: 分支名或 Commit SHA (如 dev 或 master)
        max_results: 每类最多返回条数，默认 20
    """
    if not query or not query.strip():
        return {"query": query, "ref": ref, "matching_files": [], "code_matches": []}

    q = query.strip()
    q_lower = q.lower()
    project = GitLabClient.get_project(project_id)

    # 1. 文件路径级检索 (快速定位文件名/脚本名，支持子串或正则)
    matching_files: List[str] = []
    try:
        pattern = re.compile(q, re.IGNORECASE)
    except re.error:
        pattern = None

    try:
        tree_items = project.repository_tree(ref=ref, recursive=True, all=True)
        matched_paths = []
        for it in tree_items:
            p_str = it.get("path", "")
            if q_lower in p_str.lower() or (pattern is not None and pattern.search(p_str)):
                matched_paths.append(p_str)
        matched_paths.sort(key=lambda p_str: (p_str.count("/"), p_str.lower()))
        matching_files = matched_paths[:max_results]
    except Exception as e:
        logger.warning(f"grep_repository 目录树检索失败: {e}")

    # 2. 代码全文级检索 (GitLab Blobs Grep，支持指定分支)
    code_matches: List[Dict[str, Any]] = []
    try:
        blobs = project.search("blobs", q, ref=ref, per_page=max_results, get_all=False)
        for b in blobs[:max_results]:
            snippet = (b.get("data") or "").strip()
            if len(snippet) > 400:
                snippet = snippet[:400] + "\n... [truncated]"
            code_matches.append({
                "path": b.get("filename") or b.get("path") or b.get("basename"),
                "startline": b.get("startline"),
                "snippet": snippet,
            })
    except Exception as e:
        logger.warning(f"grep_repository 代码内容检索失败: {e}")

    return {
        "query": q,
        "ref": ref,
        "matching_files": matching_files,
        "code_matches": code_matches,
    }


@mcp.tool()
def get_file_contents(
    project_id: int,
    file_path: str,
    ref: str = settings.DEFAULT_BASE_BRANCH,
    start_line: int = 1,
    max_lines: int = 350,
) -> str:
    """
    直接通过 GitLab REST API 读取指定分支上的源文件文本内容（支持分段行号读取与大文件安全截断）。
    参数:
        project_id: GitLab 项目数字 ID
        file_path: 仓库内的文件相对路径 (如 Makefile, src/main.py)
        ref: 分支名或 Commit (如 master, dev)
        start_line: 起始行号（从 1 开始，默认 1）
        max_lines: 单次最多返回行数（默认 350 行，防止超大源码文件撑爆上下文）
    """
    project = GitLabClient.get_project(project_id)
    try:
        f = project.files.get(file_path=file_path, ref=ref)
        # python-gitlab 自动将 base64 解码为 bytes
        content_bytes = f.decode()
        text = content_bytes.decode("utf-8", errors="replace")
        lines = text.splitlines()
        total_lines = len(lines)
        start_idx = max(0, start_line - 1)
        if start_idx >= total_lines:
            return f"[EOF] 文件 {file_path} 共 {total_lines} 行，start_line={start_line} 已超出文件末尾，请勿继续向后翻页。"
        end_idx = min(total_lines, start_idx + max(1, max_lines))
        sliced = "\n".join(lines[start_idx:end_idx])

        max_chars = 16000
        truncated_chars = False
        if len(sliced) > max_chars:
            sliced = sliced[:max_chars]
            truncated_chars = True

        if end_idx < total_lines or truncated_chars:
            sliced += (
                f"\n\n... [文件较大已智能截断：当前展示第 {start_idx + 1}-{end_idx} 行 / 共 {total_lines} 行，"
                f"如需查看后续内容请指定 start_line={end_idx + 1} 或优先使用 grep_repository 精确定位]"
            )
        return sliced
    except Exception as e:
        return f"读取文件失败 [{file_path}]@ref={ref}: {str(e)}"


@mcp.tool()
def get_project_labels(project_id: int) -> List[Dict[str, Any]]:
    """
    获取目标 GitLab 项目预设的全部官方标签及色值。
    参数:
        project_id: GitLab 项目数字 ID
    """
    return GitLabClient.list_project_labels(project_id)


@mcp.tool()
def create_issue(project_id: int, title: str, description: str, labels: Optional[List[str]] = None) -> Dict[str, Any]:
    """
    在指定 GitLab 项目中创建 Issue。
    参数:
        project_id: GitLab 项目数字 ID
        title: Issue 标题
        description: Issue 描述内容 (Markdown 格式)
        labels: 关联的标签列表 (可选)
    """
    project = GitLabClient.get_project(project_id)
    payload = {
        "title": title,
        "description": description,
    }
    if labels:
        payload["labels"] = labels

    issue = project.issues.create(payload)
    return {
        "id": issue.id,
        "iid": issue.iid,
        "title": issue.title,
        "web_url": issue.web_url,
        "state": issue.state,
        "labels": issue.labels,
    }


@mcp.tool()
def list_issues(project_id: int, state: str = "opened", search: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    查询 GitLab 项目中的 Issue 列表。
    参数:
        project_id: GitLab 项目数字 ID
        state: 状态过滤，'opened' 或 'closed'，默认 'opened'
        search: 关键词搜索 (可选)
    """
    project = GitLabClient.get_project(project_id)
    kwargs = {"state": state, "per_page": 10}
    if search:
        kwargs["search"] = search

    issues = project.issues.list(**kwargs)
    result = []
    for i in issues:
        author_val = getattr(i, "author", None)
        if isinstance(author_val, dict):
            author_name = author_val.get("username")
        elif author_val is not None:
            author_name = getattr(author_val, "username", str(author_val))
        else:
            author_name = None

        result.append({
            "iid": i.iid,
            "title": i.title,
            "state": i.state,
            "author": author_name,
            "labels": i.labels,
            "web_url": i.web_url,
        })
    return result


@mcp.tool()
def create_branch(project_id: int, branch_name: str, ref: str = settings.DEFAULT_BASE_BRANCH) -> Dict[str, Any]:
    """
    基于指定的基准分支开辟新分支。
    参数:
        project_id: GitLab 项目数字 ID
        branch_name: 新分支名称 (如 bot/task-101-feat)
        ref: 基准分支名称 (如 dev 或 master)
    """
    project = GitLabClient.get_project(project_id)
    branch = project.branches.create({"branch": branch_name, "ref": ref})
    commit_val = getattr(branch, "commit", None)
    if isinstance(commit_val, dict):
        commit_id = commit_val.get("id")
    elif commit_val is not None:
        commit_id = getattr(commit_val, "id", None)
    else:
        commit_id = None

    return {
        "name": branch.name,
        "commit_id": commit_id,
        "web_url": getattr(branch, "web_url", None),
    }


@mcp.tool()
def create_merge_request(
    project_id: int,
    source_branch: str,
    target_branch: str,
    title: str,
    description: str,
    remove_source_branch: bool = True
) -> Dict[str, Any]:
    """
    在 GitLab 中发起 Merge Request (MR)。
    参数:
        project_id: GitLab 项目数字 ID
        source_branch: 源分支 (开发的特性分支)
        target_branch: 目标合入分支 (如 dev)
        title: MR 标题
        description: MR 详细描述 (支持 Closes #ID 闭环关联)
        remove_source_branch: 合并后是否自动删除源分支，默认 True
    """
    project = GitLabClient.get_project(project_id)
    mr = project.mergerequests.create({
        "source_branch": source_branch,
        "target_branch": target_branch,
        "title": title,
        "description": description,
        "remove_source_branch": remove_source_branch,
    })
    return {
        "id": mr.id,
        "iid": mr.iid,
        "title": mr.title,
        "web_url": mr.web_url,
        "state": mr.state,
        "source_branch": mr.source_branch,
        "target_branch": mr.target_branch,
    }


if __name__ == "__main__":
    # 以 stdio 标准输入输出模式启动 MCP 服务
    mcp.run(transport="stdio")
