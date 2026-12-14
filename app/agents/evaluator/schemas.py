"""
schemas.py - 架构师智能体的 Pydantic 输入与输出契约
"""
from typing import Optional, List
from pydantic import BaseModel, Field


class ArchitectDecision(BaseModel):
    """需求架构师智能体做出的综合研判与输出成果"""

    # 1. 0-5 级安全与风险审计
    risk_level: int = Field(
        ge=0, le=5,
        description="综合风险评级 (0-5)：0=无风险, 1=常规安全迭代, 2=中度风险, 3=高风险/架构冲突, 4=严重破坏, 5=恶意注入与攻击"
    )
    risk_level_name: str = Field(
        description="风险等级名称，如 LEVEL_0_CLEAN, LEVEL_1_LOW, LEVEL_4_CRITICAL, LEVEL_5_MALICIOUS_INJECTION"
    )
    risk_analysis: str = Field(
        description="对当前任务风险定级的详细专业分析说明"
    )

    # 2. 准入硬门禁决策
    can_proceed_to_issue: bool = Field(
        description="是否准入通过并在 GitLab 上立项创建 Issue (只有 risk_level <= 1 且测试数据物理存在且方案可行时为 True)"
    )
    feedback_to_user: str = Field(
        description="面向开发者的交互反馈：若拦截，给出明确的改进建议（如指导其挂载数据或调整方案）；若通过，给出立项总结"
    )

    # 3. 核心辅助交付物：AI 架构师代码级走查提醒与落地建议
    architect_notes: Optional[str] = Field(
        default=None,
        description="【代码级走查提醒】AI 阅读目标仓库代码后发现的关键技术差异、建议命令纠偏或需要开发者注意的代码细节（简短专业，不篡改用户原任务书）"
    )
    enhanced_issue_markdown: Optional[str] = Field(
        default=None,
        description="兼容字段：包含附录的完整说明或附加走查建议"
    )
    impacted_files: List[str] = Field(
        default_factory=list,
        description="基于真实仓库代码结构，定位将要修改的具体源码文件列表"
    )
    suggested_labels: List[str] = Field(
        default_factory=list,
        description="建议在 GitLab Issue 绑定的标准标签列表"
    )
