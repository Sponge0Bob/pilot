import re
from pathlib import Path
from typing import Any, Optional
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def parse_token_amount(value: Any) -> int:
    """支持 1M / 10M / 128K / 100W 等简写与纯数字解析为整型 Token 数"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    raw = str(value or "").strip().replace(",", "").replace("_", "")
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([kmwg]?)", raw, re.IGNORECASE)
    if not m:
        raise ValueError(f"无效的 Token 数量配置: {value}")
    num = float(m.group(1))
    unit = m.group(2).lower()
    multiplier = {"": 1, "k": 1_000, "w": 10_000, "m": 1_000_000, "g": 1_000_000_000}[unit]
    return int(num * multiplier)

class Settings(BaseSettings):
    # LLM Settings
    LLM_API_KEY: str = "placeholder_key"
    LLM_BASE_URL: str = "https://api.deepseek.com/v1"
    LLM_MODEL: str = "deepseek-chat"
    LLM_TEMPERATURE: float = 0.2
    LLM_MAX_TOKENS: int = 8192
    LLM_TIMEOUT: int = 600
    LLM_STREAMING: bool = True
    LLM_FREQUENCY_PENALTY: Optional[float] = None
    LLM_REASONING_EFFORT: Optional[str] = None
    LLM_MAX_RETRIES: int = 1
    LLM_ENABLE_THINKING: Optional[bool] = None
    LLM_EXTRA_BODY: dict[str, Any] = Field(default_factory=dict)
    LLM_THINKING_TEMPERATURE: Optional[float] = None
    LLM_THINKING_ENABLE: Optional[bool] = None
    LLM_THINKING_EXTRA_BODY: dict[str, Any] = Field(default_factory=dict)
    LLM_CONTEXT_WINDOW: int = 128000
    MAX_TASK_TOKENS: int = 0  # 0 表示不限制单任务 Token 上限
    ANTHROPIC_BASE_URL: str = ""
    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_MODEL: str = ""
    CLAUDE_CODE_MAX_TURNS: int = 0  # 0 表示不限制单阶段轮次，仅受人工取消控制
    CLAUDE_CODE_EVALUATOR_MAX_TURNS: int = 30
    CLAUDE_CODE_TIMEOUT_SECONDS: int = 0  # 0 表示不设总超时，仅受人工取消控制

    @field_validator("LLM_MAX_TOKENS", "LLM_CONTEXT_WINDOW", "MAX_TASK_TOKENS", mode="before")
    @classmethod
    def _validate_token_amounts(cls, v: Any) -> int:
        return parse_token_amount(v)

    # GitLab Settings
    GITLAB_URL: str = "https://gitlab.example.com"
    GITLAB_PRIVATE_TOKEN: str = "placeholder_token"
    GITLAB_SSL_VERIFY: bool = True
    GITLAB_REMOVE_SOURCE_BRANCH: bool = True
    GITLAB_TIMEOUT: int = 10
    GITLAB_PROJECTS_PER_PAGE: int = 50
    DEFAULT_ISSUE_PRIORITY: str = "p1"

    # Worktree & Execution Settings
    WORKTREE_BASE_DIR: str = ".worktrees"
    DEFAULT_BASE_BRANCH: str = "dev"
    MAX_CONCURRENT_TASKS: int = 3
    TEST_TIMEOUT_SECONDS: int = 1200
    ORPHAN_EVAL_TIMEOUT_SECONDS: int = 300
    WEB_CACHE_TTL_SECONDS: int = 60
    TASKS_POLL_LIMIT: int = 50
    GIT_BOT_AUTHOR_NAME: str = "abpilot-bot"
    GIT_BOT_AUTHOR_EMAIL: str = "bot@example.com"

    # Django & Auth Settings
    DJANGO_SECRET_KEY: str = "change-me-insecure-default-key"
    DJANGO_DEBUG: bool = True
    ALLOWED_HOSTS: str = "localhost,127.0.0.1"
    ALLOW_REGISTRATION: bool = False

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

settings = Settings()
