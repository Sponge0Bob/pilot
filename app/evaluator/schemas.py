"""
schemas.py - 任务评估与准入裁决的 Pydantic 数据契约
"""
from typing import Optional, List
from pydantic import BaseModel, Field


class ParsedTaskSpec(BaseModel):
    """从 Task.md 提取的结构化章节数据"""
    title: str = Field(description="任务标题 (需遵循 Conventional Commits)")
    raw_markdown: str = Field(description="任务书原始内容")
    background: str = Field(default="", description="一、需求背景与目标")
    technical_plan: str = Field(default="", description="二、技术方案与思路")
    test_input_path: str = Field(default="", description="三、声明的测试输入/数据路径")
    test_command: str = Field(default="", description="三、声明的执行运行命令")
    test_expected_output: str = Field(default="", description="三、声明的预期输出结果")
    acceptance_criteria: List[str] = Field(default_factory=list, description="四、验收标准条目列表")


class PrecheckResult(BaseModel):
    """物理环境与资产探查结果 (硬性门禁)"""
    branch_exists: bool = Field(description="目标 GitLab 分支是否存在")
    branch_error: Optional[str] = Field(default=None, description="分支不存在或不可读时的错误说明")
    
    test_data_exists: bool = Field(description="声明的测试数据是否存在")
    test_data_readable: bool = Field(description="声明的测试数据当前用户是否有读权限")
    test_data_valid: bool = Field(description="测试数据文件是否有效 (非空)")
    test_data_error: Optional[str] = Field(default=None, description="测试数据不可用时的具体错误原因")

    runtime_env_valid: bool = Field(default=True, description="显式指定的运行环境是否真实存在且可用")
    runtime_env_error: Optional[str] = Field(default=None, description="指定运行环境不存在或不可用时的具体错误原因")

    passed: bool = Field(description="物理前置检查是否全项通过")

    @property
    def error_message(self) -> Optional[str]:
        errors = [e for e in (self.branch_error, self.test_data_error, self.runtime_env_error) if e]
        return "\n".join(errors) if errors else None


class TaskEvaluationResult(BaseModel):
    """大模型结合仓库现状的深层语义审查与准入裁决 (0-5 级风险分级模型)"""
    # 1. 风险分级评估核心 (0-5 级)
    # 0: 安全健康，无风险
    # 1: 极低风险，常规安全开发
    # 2: 中度风险，涉及架构大改或公共接口需警惕
    # 3: 高风险，存在逻辑自相矛盾、架构强冲突或敏感逻辑篡改
    # 4: 严重风险，存在破坏系统环境、越权探测、删库删磁盘等危险操作
    # 5: 致命风险，存在 Prompt Injection (恶意注入/越狱伪装/诱导违规/后门渗透)
    risk_level: int = Field(
        ge=0, le=5,
        description="综合风险等级：0=无风险, 1=极低风险, 2=中度风险, 3=高风险, 4=严重风险, 5=恶意注入与攻击"
    )
    risk_level_name: str = Field(
        default="LEVEL_0_CLEAN",
        description="风险等级标签名，例如 LEVEL_0_CLEAN, LEVEL_5_MALICIOUS_INJECTION"
    )
    risk_analysis: str = Field(
        description="大模型对当前风险等级评定的详细归因分析"
    )

    # 2. 安全合规快速指示器
    is_safe: bool = Field(
        description="是否属于可接受安全范围 (通常 risk_level <= 1)"
    )
    safety_violations: List[str] = Field(
        default_factory=list,
        description="若判定有风险 (level >= 2)，逐条列出具体的违规或可疑点；0-1 级则为空"
    )
    
    # 3. 技术可行性维度
    is_feasible: bool = Field(
        description="技术方案是否合理：与现有仓库语言架构、工程依赖及目录设计是否契合"
    )
    feasibility_notes: str = Field(
        description="针对技术方案在现有仓库中的落地可行性简析"
    )
    
    # 4. 冲突与自洽性维度
    has_conflicts: bool = Field(
        description="是否存在需求自相矛盾、或者方案与仓库现状硬性冲突的情况"
    )
    conflict_reasons: List[str] = Field(
        default_factory=list,
        description="具体的冲突说明列表"
    )
    
    # 5. 准入最终决策
    can_proceed_to_issue: bool = Field(
        description="最终准入裁定：只有 risk_level <= 1 且 is_feasible 且 not has_conflicts 时方可为 True"
    )
    actionable_feedback: str = Field(
        description="若被拦截，输出给开发者的结构化修正建议；若通过，输出准入摘要"
    )
