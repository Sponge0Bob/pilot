"""
client.py - GitLab REST API 机器人专职客户端封装
"""
import logging
from typing import Optional
import gitlab
from gitlab.v4.objects import Project
from app.core.config import settings

logger = logging.getLogger(__name__)


class GitLabClient:
    """GitLab 机器人客户端单例管理器"""

    _instance: Optional[gitlab.Gitlab] = None

    @classmethod
    def reset(cls) -> None:
        """重置客户端单例（主要用于单元测试与凭证热更新）"""
        cls._instance = None

    @classmethod
    def get_client(cls) -> gitlab.Gitlab:
        if cls._instance is None:
            cls._instance = gitlab.Gitlab(
                url=settings.GITLAB_URL,
                private_token=settings.GITLAB_PRIVATE_TOKEN,
                ssl_verify=settings.GITLAB_SSL_VERIFY,
                timeout=settings.GITLAB_TIMEOUT,
            )
        return cls._instance

    @classmethod
    def get_project(cls, project_id: int) -> Project:
        """获取目标项目对象"""
        gl = cls.get_client()
        return gl.projects.get(project_id)

    @classmethod
    def list_project_labels(cls, project_id: int) -> list[dict]:
        """获取目标项目预设标签列表"""
        project = cls.get_project(project_id)
        labels = project.labels.list(all=True)
        return [
            {
                "id": getattr(l, "id", None),
                "name": l.name,
                "color": l.color,
                "description": getattr(l, "description", None),
            }
            for l in labels
        ]
