"""
schemas.py - 架构师智能体的 Pydantic 输入与输出契约
"""
from typing import Optional, List, Dict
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
    path_rewrites: List[Dict[str, str]] = Field(
        default_factory=list,
        description="越界输出/临时路径自动收敛映射列表，每项为 {'from': '/data/out', 'to': './output', 'reason': '...'}"
    )


_PROTECTED_PATH_MARKERS = ("/.venv", "/venv", "/conda/", "/envs/", "/bin/python", "/bin/pytest")
_PROTECTED_LINE_PREFIXES = ("【运行环境】", "【测试输入", "【输入数据", "【输入路径")


def apply_path_rewrites(
    raw_markdown: str,
    path_rewrites: Optional[List[Dict[str, str]]],
) -> tuple[str, List[Dict[str, str]]]:
    """确定性将越界输出/临时绝对路径安全替换为工作区相对路径（保护真实运行环境与测试输入路径不被误改）"""
    if not raw_markdown or not path_rewrites:
        return raw_markdown, []

    valid_rules: List[tuple[str, str, str]] = []
    for item in path_rewrites:
        if not isinstance(item, dict):
            continue
        src = str(item.get("from") or "").strip().strip("`\"'")
        dst = str(item.get("to") or "").strip().strip("`\"'")
        reason = str(item.get("reason") or "工作区外输出/临时路径收敛至隔离目录").strip()
        if not src or not dst or src == dst:
            continue
        if not (src.startswith("/") or src.startswith("~/")) or src == "/":
            continue
        if any(marker in src for marker in _PROTECTED_PATH_MARKERS):
            continue
        # 目标必须是安全的工作区相对路径，禁止绝对路径与路径穿越
        if dst.startswith(("/", "~")) or ".." in dst.replace("\\", "/").split("/"):
            continue
        normalized_dst = dst if dst.startswith("./") else f"./{dst.lstrip('./')}"
        valid_rules.append((src, normalized_dst, reason))

    if not valid_rules:
        return raw_markdown, []

    lines = raw_markdown.splitlines(keepends=True)
    applied_map: Dict[tuple[str, str], str] = {}
    new_lines: List[str] = []
    for line in lines:
        if any(marker in line for marker in _PROTECTED_LINE_PREFIXES):
            new_lines.append(line)
            continue
        updated_line = line
        for src, normalized_dst, reason in valid_rules:
            if src in updated_line:
                updated_line = updated_line.replace(src, normalized_dst)
                applied_map[(src, normalized_dst)] = reason
        new_lines.append(updated_line)

    applied = [{"from": k[0], "to": k[1], "reason": r} for k, r in applied_map.items()]
    return "".join(new_lines), applied
