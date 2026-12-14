"""
app.gitlab - GitLab 专职机器人服务封装
"""
from .client import GitLabClient
from .issues import GitLabIssueService

__all__ = ["GitLabClient", "GitLabIssueService"]
