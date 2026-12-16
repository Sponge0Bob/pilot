from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class CoderStatus(str, Enum):
    SUCCESS = "SUCCESS"          # 代码已改且通过测试验证 + 独立 Code Review
    NEEDS_HUMAN = "NEEDS_HUMAN"  # 难度过高 / 信息不足 / 硬阻塞，挂起等待人工
    FAILED = "FAILED"            # 人工中止 / 超预算 / 停滞熔断 / 系统异常


@dataclass
class CoderResult:
    status: CoderStatus
    diff_patch: str = ""
    changed_files: list[str] = field(default_factory=list)
    is_draft_mr: bool = False        # True 表示缺目标运行环境，仅完成静态编译与 Review
    summary: str = ""
    review_report: str = ""          # ReviewerAgent 的独立走查意见
    test_output: str = ""            # TestRunner 沙箱实际测试输出
    escalation_reason: str = ""      # NEEDS_HUMAN 时的结构化诊断
    compacted_memory: str = ""       # 跨轮/跨重试工作记忆摘要
    verified_tools_memory: list[str] = field(default_factory=list)  # 已验证可用环境与工具链账本
    loop_count: int = 0
    token_usage: dict[str, int] = field(default_factory=lambda: {
        "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0, "total_tokens": 0
    })
    eval_metrics: dict[str, Any] = field(default_factory=dict)
    logs: list[str] = field(default_factory=list)
