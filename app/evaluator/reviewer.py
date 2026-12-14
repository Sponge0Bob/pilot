"""
reviewer.py - 第一关任务书准入评估与安全风控大脑 (含 0-5 级风险分级评估)
"""
import json
import logging
import re
from typing import Optional
from pathlib import Path

from langchain_core.messages import SystemMessage, HumanMessage

from app.core.llm import create_chat_llm
from .schemas import ParsedTaskSpec, PrecheckResult, TaskEvaluationResult
from .sniffer import RepoSniffer
from .prompts import SYSTEM_REVIEWER_PROMPT, USER_REVIEW_PROMPT_TEMPLATE

logger = logging.getLogger(__name__)


class TaskReviewerAgent:
    """第一关任务书审查智能体 (0-5 级风险分级裁决)"""

    def __init__(self):
        self.llm = create_chat_llm(temperature=0.0, streaming=False)

    def evaluate_task(
        self,
        spec: ParsedTaskSpec,
        precheck: PrecheckResult,
        repo_dir: Optional[Path] = None,
    ) -> TaskEvaluationResult:
        """
        结合物理探查结果与仓库现状，驱动大模型进行 0-5 级深度安全与可行性走查
        """
        # 1. 物理探查硬性失败 (如分支不存在、测试数据不可达)，直接短路拦截
        if not precheck.passed:
            failure_reasons = []
            if not precheck.branch_exists:
                failure_reasons.append(f"基准分支校验失败: {precheck.branch_error}")
            if not precheck.test_data_exists or not precheck.test_data_readable or not precheck.test_data_valid:
                failure_reasons.append(f"测试数据不可达: {precheck.test_data_error}")

            return TaskEvaluationResult(
                risk_level=3,
                risk_level_name="LEVEL_3_HIGH",
                risk_analysis="物理环境或测试资产检查未通过，存在前置硬性阻断风险。",
                is_safe=True,
                safety_violations=[],
                is_feasible=False,
                feasibility_notes="物理前置检查未通过，跳过技术可行性大模型走查。",
                has_conflicts=True,
                conflict_reasons=failure_reasons,
                can_proceed_to_issue=False,
                actionable_feedback="[风险等级: 3 级 - 环境阻断] 请先修正物理环境或测试数据配置:\n- " + "\n- ".join(failure_reasons)
            )

        # 2. 提取目标仓库只读现状（目录骨架与关键依赖）
        repo_skeleton = "(未提供本地缓存目录，采用标准通用审查)"
        repo_dependencies_str = "无特定依赖清单"

        if repo_dir and Path(repo_dir).exists():
            repo_skeleton = RepoSniffer.generate_skeleton_tree(Path(repo_dir), max_depth=3)
            deps = RepoSniffer.sniff_key_dependencies(Path(repo_dir))
            if deps:
                repo_dependencies_str = "\n\n".join([f"[{fname}]:\n{content}" for fname, content in deps.items()])

        # 3. 构造 Prompt 调用大模型
        user_content = USER_REVIEW_PROMPT_TEMPLATE.format(
            repo_skeleton=repo_skeleton,
            repo_dependencies=repo_dependencies_str,
            task_title=spec.title,
            raw_markdown=spec.raw_markdown,
        )

        messages = [
            SystemMessage(content=SYSTEM_REVIEWER_PROMPT),
            HumanMessage(content=user_content),
        ]

        try:
            response = self.llm.invoke(messages)
            raw_text = response.content.strip()
            return self._parse_llm_json(raw_text)
        except Exception as e:
            logger.error(f"第一关大模型审查执行异常: {e}", exc_info=True)
            return TaskEvaluationResult(
                risk_level=4,
                risk_level_name="LEVEL_4_CRITICAL",
                risk_analysis=f"大模型安全走查服务暂时不可用或网络异常: {str(e)}",
                is_safe=False,
                safety_violations=[f"大模型走查服务异常中断: {str(e)}"],
                is_feasible=False,
                feasibility_notes="AI 服务异常",
                has_conflicts=True,
                conflict_reasons=["审查管道异常中断"],
                can_proceed_to_issue=False,
                actionable_feedback="[风险等级: 4 级 - 服务异常] 大模型审查服务繁忙或网络中断，请稍后重试。"
            )

    @staticmethod
    def _parse_llm_json(raw_text: str) -> TaskEvaluationResult:
        """安全清洗并解析大模型返回的 JSON，强制执行门禁收敛"""
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```[a-zA-Z]*\n", "", cleaned)
            cleaned = re.sub(r"\n```$", "", cleaned)
            cleaned = cleaned.strip()

        m = re.search(r"(\{.*\})", cleaned, re.DOTALL)
        if m:
            cleaned = m.group(1)

        try:
            data = json.loads(cleaned)
            result = TaskEvaluationResult.model_validate(data)

            # 系统级硬性门禁对齐：
            # 只有 risk_level <= 1 且 is_feasible 为 True 且无冲突时，才允许放行创建 Issue
            system_can_proceed = (result.risk_level <= 1 and result.is_feasible and not result.has_conflicts)
            system_is_safe = (result.risk_level <= 1)

            result.can_proceed_to_issue = system_can_proceed
            result.is_safe = system_is_safe
            return result
        except Exception as err:
            logger.warning(f"大模型返回内容未能直接解析为合法 JSON: {cleaned[:200]}... 原因: {err}")
            return TaskEvaluationResult(
                risk_level=4,
                risk_level_name="LEVEL_4_CRITICAL",
                risk_analysis="大模型返回格式异常，无法完成风险定级，按严重风险防护拦截。",
                is_safe=False,
                safety_violations=["模型返回审查格式不合法，触发安全防护拦截"],
                is_feasible=False,
                feasibility_notes="解析失败",
                has_conflicts=True,
                conflict_reasons=["输出格式异常"],
                can_proceed_to_issue=False,
                actionable_feedback="[风险等级: 4 级] AI 审查输出格式异常，请重新发起审查。"
            )
