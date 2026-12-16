"""
pipeline.py - 第一关准入评估与智能建单全链路串联编排器
"""
import logging
from typing import Dict, Any, Optional, List
from pathlib import Path

from .precheck import TaskPrecheckService
from .reviewer import TaskReviewerAgent

logger = logging.getLogger(__name__)


class TaskAdmissionPipeline:
    """第一关：任务书准入评估与智能建单管道 (支持 AI 架构师增强与 FastMCP 内存探查)"""

    def __init__(self, use_architect_agent: bool = False, engine: Optional[str] = None):
        from app.gitlab.issues import GitLabIssueService
        self.precheck_service = TaskPrecheckService
        self.issue_service = GitLabIssueService
        self.use_architect_agent = use_architect_agent
        if use_architect_agent:
            from app.agents.evaluator import get_architect_agent
            self.architect_agent = get_architect_agent(engine=engine)
            self.reviewer_agent = None
        else:
            self.architect_agent = None
            self.reviewer_agent = TaskReviewerAgent()

    def _token_usage_of(self, agent: Optional[Any]) -> Dict[str, int]:
        """统一提取智能体实例上累计的 Token 用量快照，供 REJECTED / AWAITING_CONFIRM / APPROVED / ERROR 各分支复用。"""
        return dict(getattr(agent, "last_token_usage", {}) or {})

    def process_task_submission(
        self,
        project_id: int,
        base_branch: str,
        title: str,
        raw_markdown: str,
        selected_labels: Optional[List[str]] = None,
        priority: str = "p1",
        creator_username: str = "Developer",
        repo_dir: Optional[Path] = None,
        parent_task_context: Optional[str] = None,
        auto_create_issue: bool = True,
        runtime_env: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        端到端执行第一关准入审查：
        1. 解析 Task.md 结构
        2. 物理硬性探查 (GitLab 分支真实性 + 测试数据可达性 + 显式运行环境存在性，零 LLM 消耗)
        3. 架构师智能体深度探查与 0-5 级安全风控 (基于 FastMCP 内存探索与代码精读)
        4. 综合裁决：通过则自动在 GitLab 创建高水准 Issue；否则拦截并返回诊断报告
        """
        from app.core.runtime_env import format_runtime_env_label, normalize_runtime_env

        norm_env = normalize_runtime_env(runtime_env)
        env_label = format_runtime_env_label(norm_env)
        logger.info(f"开始执行任务书准入评估: 项目ID={project_id}, 分支={base_branch}, 运行环境={env_label}, 标题={title}")
        trace_lines: List[str] = [
            f"[PIPELINE] 开始第一关准入评估 | 项目ID={project_id} | 分支={base_branch} | 运行环境={env_label} | 标题={title}"
        ]

        # 1. 结构化解析
        spec = self.precheck_service.parse_task_markdown(raw_md=raw_markdown, title=title)
        trace_lines.append(f"[STAGE 1: PARSE] input={spec.test_input_path or '-'}")
        if spec.test_command:
            trace_lines.append(f"[STAGE 1: PARSE] cmd={spec.test_command}")

        # 2. 物理探查 (零 LLM 消耗，毫秒级快速失败机制)
        precheck = self.precheck_service.execute_precheck(
            project_id=project_id,
            base_branch=base_branch,
            spec=spec,
            repo_base_dir=repo_dir,
            runtime_env=norm_env,
        )
        data_ok = precheck.test_data_exists and precheck.test_data_readable and precheck.test_data_valid
        trace_lines.extend([
            f"[STAGE 2: PRECHECK] {'PASS' if precheck.passed else 'BLOCKED'}",
            f"  - [{'OK' if precheck.branch_exists else 'MISSING'}] branch: {base_branch}",
            f"  - [{'OK' if data_ok else 'MISSING'}] input: {spec.test_input_path or '-'}",
            f"  - [{'OK' if precheck.runtime_env_valid else 'ENV_MISMATCH'}] env: {env_label}",
        ])

        if not precheck.passed:
            logger.warning(f"任务书物理探查未通过，快速拦截建单: {precheck.error_message}")
            trace_lines.append(f"[STAGE 2: BLOCKED] {precheck.error_message}")
            return {
                "status": "REJECTED",
                "can_proceed": False,
                "precheck": precheck.model_dump(),
                "evaluation": None,
                "decision": None,
                "issue": None,
                "execution_logs": "\n".join(trace_lines),
                "message": precheck.error_message or "物理前置检查未通过",
            }

        # 3. 架构师智能体探查与方案升华 (或回退至基础评估)
        if self.use_architect_agent and self.architect_agent:
            decision = self.architect_agent.analyze_and_architect(
                project_id=project_id,
                base_branch=base_branch,
                title=title,
                raw_markdown=raw_markdown,
                parent_task_context=parent_task_context,
                runtime_env=norm_env,
            )
            agent_logs = getattr(self.architect_agent, "last_execution_logs", [])
            if agent_logs:
                trace_lines.extend(agent_logs)

            if not decision.can_proceed_to_issue:
                logger.warning(f"需求架构师判定未准入 (Risk Level {decision.risk_level}): {decision.feedback_to_user}")
                trace_lines.append(f"[STAGE 3: REJECTED] {decision.feedback_to_user}")
                return {
                    "status": "REJECTED",
                    "can_proceed": False,
                    "precheck": precheck.model_dump(),
                    "evaluation": None,
                    "decision": decision.model_dump(),
                    "issue": None,
                    "token_usage": self._token_usage_of(self.architect_agent),
                    "execution_logs": "\n".join(trace_lines),
                    "message": decision.feedback_to_user,
                }

            if not auto_create_issue:
                issue_preview = self.issue_service.prepare_issue_payload_from_decision(
                    title=title,
                    decision=decision,
                    raw_markdown=raw_markdown,
                    selected_labels=selected_labels,
                    priority=priority,
                    creator_username=creator_username,
                    base_branch=base_branch,
                    runtime_env=norm_env,
                )
                logger.info(f"准入通过，已暂存拟建 GitLab Issue 预览等待确认立项: {title}")
                trace_lines.append("[STAGE 4: AWAITING CONFIRM] 已生成拟建 Issue 预览，等待人工确认立项")
                return {
                    "status": "AWAITING_CONFIRM",
                    "can_proceed": True,
                    "requires_confirmation": True,
                    "precheck": precheck.model_dump(),
                    "evaluation": None,
                    "decision": decision.model_dump(),
                    "issue": None,
                    "issue_preview": issue_preview,
                    "token_usage": self._token_usage_of(self.architect_agent),
                    "execution_logs": "\n".join(trace_lines),
                    "message": "需求任务已通过 AI 架构师审查！请在看板预览 Issue 并确认立项。",
                }

            # 准入通过：在 GitLab 创建 Issue (100% 保持用户原始 Markdown，文末附带 AI 走查建议)
            try:
                issue_info = self.issue_service.create_issue_from_decision(
                    project_id=project_id,
                    title=title,
                    decision=decision,
                    raw_markdown=raw_markdown,
                    selected_labels=selected_labels,
                    priority=priority,
                    creator_username=creator_username,
                    base_branch=base_branch,
                    runtime_env=norm_env,
                )
                logger.info(f"准入通过，AI 架构师增强版 GitLab Issue 创建成功: {issue_info['web_url']}")
                trace_lines.append(f"[STAGE 4: ISSUE CREATED] #{issue_info['iid']} -> {issue_info['web_url']}")
                return {
                    "status": "APPROVED",
                    "can_proceed": True,
                    "requires_confirmation": False,
                    "precheck": precheck.model_dump(),
                    "evaluation": None,
                    "decision": decision.model_dump(),
                    "issue": issue_info,
                    "token_usage": self._token_usage_of(self.architect_agent),
                    "execution_logs": "\n".join(trace_lines),
                    "message": f"需求任务已通过 AI 架构师审查！已在 GitLab 建立任务单 #{issue_info['iid']}",
                }
            except Exception as e:
                logger.error(f"GitLab Issue 创建过程发生异常: {e}", exc_info=True)
                trace_lines.append(f"[STAGE 4: ERROR] GitLab Issue 创建失败: {str(e)}")
                return {
                    "status": "ERROR",
                    "can_proceed": False,
                    "precheck": precheck.model_dump(),
                    "evaluation": None,
                    "decision": decision.model_dump(),
                    "issue": None,
                    "token_usage": self._token_usage_of(self.architect_agent),
                    "execution_logs": "\n".join(trace_lines),
                    "message": f"审查已通过，但在 GitLab 创建 Issue 失败: {str(e)}",
                }

        # 降级/回退逻辑：使用基础 TaskReviewerAgent
        eval_result = self.reviewer_agent.evaluate_task(
            spec=spec,
            precheck=precheck,
            repo_dir=repo_dir
        )
        trace_lines.append(
            f"[STAGE 3: REVIEWER FALLBACK] risk_level={eval_result.risk_level}, can_proceed={eval_result.can_proceed_to_issue}"
        )

        if not eval_result.can_proceed_to_issue:
            logger.warning(f"任务书准入审查未通过，拦截建单。反馈: {eval_result.actionable_feedback}")
            return {
                "status": "REJECTED",
                "can_proceed": False,
                "precheck": precheck.model_dump(),
                "evaluation": eval_result.model_dump(),
                "decision": None,
                "issue": None,
                "execution_logs": "\n".join(trace_lines),
                "message": eval_result.actionable_feedback,
            }

        if not auto_create_issue:
            issue_preview = self.issue_service.prepare_structured_issue_payload(
                spec=spec,
                eval_result=eval_result,
                selected_labels=selected_labels,
                priority=priority,
                creator_username=creator_username,
                base_branch=base_branch,
            )
            trace_lines.append("[STAGE 4: AWAITING CONFIRM] 已生成拟建 Issue 预览，等待人工确认立项")
            return {
                "status": "AWAITING_CONFIRM",
                "can_proceed": True,
                "requires_confirmation": True,
                "precheck": precheck.model_dump(),
                "evaluation": eval_result.model_dump(),
                "decision": None,
                "issue": None,
                "issue_preview": issue_preview,
                "execution_logs": "\n".join(trace_lines),
                "message": "任务书审查通过！请在看板预览 Issue 并确认立项。",
            }

        try:
            issue_info = self.issue_service.create_structured_issue(
                project_id=project_id,
                spec=spec,
                eval_result=eval_result,
                selected_labels=selected_labels,
                priority=priority,
                creator_username=creator_username,
                base_branch=base_branch,
            )
            logger.info(f"准入通过，GitLab Issue 创建成功: {issue_info['web_url']}")
            trace_lines.append(f"[STAGE 4: ISSUE CREATED] #{issue_info['iid']} -> {issue_info['web_url']}")
            return {
                "status": "APPROVED",
                "can_proceed": True,
                "requires_confirmation": False,
                "precheck": precheck.model_dump(),
                "evaluation": eval_result.model_dump(),
                "decision": None,
                "issue": issue_info,
                "execution_logs": "\n".join(trace_lines),
                "message": f"任务书审查通过！已成功在 GitLab 建立任务单 #{issue_info['iid']}",
            }
        except Exception as e:
            logger.error(f"GitLab Issue 创建过程发生异常: {e}", exc_info=True)
            trace_lines.append(f"[STAGE 4: ERROR] GitLab Issue 创建失败: {str(e)}")
            return {
                "status": "ERROR",
                "can_proceed": False,
                "precheck": precheck.model_dump(),
                "evaluation": eval_result.model_dump(),
                "decision": None,
                "issue": None,
                "execution_logs": "\n".join(trace_lines),
                "message": f"准入审查已通过，但在 GitLab 创建 Issue 失败: {str(e)}",
            }
