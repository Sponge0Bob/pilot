"""
issues.py - GitLab Issue 规范化组装、打标与建单服务 (支持 AI 架构师增强方案)
"""
import logging
import re
from typing import List, Optional, Dict, Any
from app.evaluator.schemas import ParsedTaskSpec, TaskEvaluationResult
from app.agents.evaluator.schemas import ArchitectDecision
from .client import GitLabClient

logger = logging.getLogger(__name__)


class GitLabIssueService:
    """GitLab 规范化建单与打标服务"""

    @classmethod
    def find_existing_open_issue(cls, project_id: int, title: str) -> Optional[Dict[str, Any]]:
        """检索目标 GitLab 仓库中是否已存在标题完全一致的开启中 Issue（防止重复推单）"""
        clean_title = (title or "").strip()
        if not clean_title:
            return None
        project = GitLabClient.get_project(project_id)
        return cls._find_matching_open_issue_on_project(project, clean_title)

    @staticmethod
    def _find_matching_open_issue_on_project(project: Any, clean_title: str) -> Optional[Dict[str, Any]]:
        try:
            issues = project.issues.list(state="opened", search=clean_title, per_page=20, get_all=False)
        except Exception as e:
            logger.warning(f"检索 GitLab 同名 Issue 失败（跳过查重继续）: {e}")
            return None

        for issue in issues:
            issue_title = getattr(issue, "title", None)
            if isinstance(issue_title, str) and issue_title.strip() == clean_title:
                return {
                    "id": issue.id,
                    "iid": issue.iid,
                    "title": issue_title,
                    "web_url": getattr(issue, "web_url", ""),
                    "project_id": project.id,
                    "project_name": project.path_with_namespace,
                }
        return None

    @classmethod
    def _create_gitlab_issue(
        cls,
        project: Any,
        title: str,
        description: str,
        labels: List[str],
        include_description: bool = False,
    ) -> Dict[str, Any]:
        """校验同名防重后在 GitLab 创建真实 Issue"""
        clean_title = (title or "").strip()
        existing = cls._find_matching_open_issue_on_project(project, clean_title)
        if existing:
            raise ValueError(
                f"目标 GitLab 仓库已存在同名开启中 Issue #{existing['iid']}（{existing['web_url']}），已拦截重复创建！"
            )

        issue_payload = {
            "title": title,
            "description": description,
            "labels": labels,
        }
        issue = project.issues.create(issue_payload)
        result = {
            "id": issue.id,
            "iid": issue.iid,
            "title": issue.title,
            "web_url": issue.web_url,
            "labels": issue.labels,
            "project_id": project.id,
            "project_name": project.path_with_namespace,
        }
        if include_description:
            result["description"] = description
        return result

    @classmethod
    def close_issue(cls, project_id: int, issue_iid: int) -> bool:
        """在 GitLab 关闭指定 Issue（异常仅告警，不阻断本地任务删除）"""
        try:
            project = GitLabClient.get_project(project_id)
            issue = project.issues.get(issue_iid)
            if getattr(issue, "state", "") != "closed":
                issue.state_event = "close"
                issue.save()
            return True
        except Exception as exc:
            logger.warning(f"关闭 GitLab Issue #{issue_iid} (project={project_id}) 失败: {exc}")
            return False

    @classmethod
    def is_branch_merged(cls, project_id: int, branch_name: str, target_branch: str = "") -> bool:
        """检查远端分支是否已合入目标分支或存在已合并的 MR"""
        clean_branch = (branch_name or "").strip()
        if not clean_branch:
            return False
        try:
            project = GitLabClient.get_project(project_id)
            merged_mrs = project.mergerequests.list(
                state="merged",
                source_branch=clean_branch,
                **({"target_branch": target_branch} if target_branch else {}),
            )
            if merged_mrs:
                return True
            try:
                branch_obj = project.branches.get(clean_branch)
                return bool(getattr(branch_obj, "merged", False))
            except Exception:
                return False
        except Exception as exc:
            logger.warning(f"检查分支 [{clean_branch}] 合并状态失败 (project={project_id}): {exc}")
            return False

    @classmethod
    def delete_remote_branch_if_unmerged(
        cls, project_id: int, branch_name: str, target_branch: str = ""
    ) -> bool:
        """若远端分支存在且未合入，则安全删除（绝不删保护分支或已合入分支）"""
        clean_branch = (branch_name or "").strip()
        if not clean_branch or clean_branch == target_branch or clean_branch in ("main", "master", "dev"):
            return False
        if cls.is_branch_merged(project_id, clean_branch, target_branch=target_branch):
            logger.info(f"远端分支 [{clean_branch}] 已合入，跳过删除")
            return False
        try:
            project = GitLabClient.get_project(project_id)
            branch_obj = project.branches.get(clean_branch)
            branch_obj.delete()
            return True
        except Exception as exc:
            if "404" in str(exc) or "Not Found" in str(exc):
                return False
            logger.warning(f"删除远端分支 [{clean_branch}] (project={project_id}) 失败: {exc}")
            return False

    @staticmethod
    def build_issue_description(
        spec: ParsedTaskSpec,
        eval_result: TaskEvaluationResult,
        creator_username: str = "Developer",
        base_branch: str = "dev"
    ) -> str:
        """组装基础 Issue 描述模版"""
        checklist_md = "\n".join([f"- [ ] {item}" for item in spec.acceptance_criteria])
        if not checklist_md.strip():
            checklist_md = "- [ ] 核心功能修改完成并符合规范\n- [ ] 自动化测试验证通过\n- [ ] 自动发起 Merge Request 关联本 Issue"

        description = f"""# 🤖 ab-pilot 自动立项任务单

> **基准分支**：`{base_branch}`  
> **前置审查**：已通过第一关智能体（安全/数据/方案/自洽性）全项走查

---

## 一、需求背景与目标
{spec.background or "（无具体背景说明）"}

## 二、技术方案与思路
{spec.technical_plan or "（无具体方案说明）"}

## 三、测试运行与验证路径
- **测试数据路径**：`{spec.test_input_path or "不涉及外部测试文件"}`
- **执行命令**：`{spec.test_command or "自动探测单测与静态语法走查"}`
- **预期输出**：`{spec.test_expected_output or "正常退出（Exit Code 0）"}`

## 四、交付验收标准 (Checklist)
<!-- 智能体编码与测试通过后自动更新打勾 -->
{checklist_md}

---
*Generated by ab-pilot Automation Pipeline*
"""
        return description.strip()

    @staticmethod
    def _merge_issue_labels(
        priority: str = "p1",
        selected_labels: Optional[List[str]] = None,
        extra_labels: Optional[List[str]] = None,
    ) -> List[str]:
        """严格以用户勾选的标签为准（去重保序）；未勾选任何标签时兜底 ['todo']"""
        labels: List[str] = []
        for item in (selected_labels or []):
            clean = str(item).strip()
            if clean and clean not in labels:
                labels.append(clean)
        return labels or ["todo"]

    @classmethod
    def prepare_structured_issue_payload(
        cls,
        spec: ParsedTaskSpec,
        eval_result: TaskEvaluationResult,
        selected_labels: Optional[List[str]] = None,
        priority: str = "p1",
        creator_username: str = "Developer",
        base_branch: str = "dev",
    ) -> Dict[str, Any]:
        """构造基础审查模式下的拟建 Issue 载荷（不立即推送 GitLab）"""
        if not eval_result.can_proceed_to_issue:
            raise ValueError(f"准入审查未通过，拒绝创建 Issue: {eval_result.actionable_feedback}")

        labels = cls._merge_issue_labels(priority=priority, selected_labels=selected_labels)
        description = cls.build_issue_description(
            spec=spec,
            eval_result=eval_result,
            creator_username=creator_username,
            base_branch=base_branch,
        )
        return {
            "title": spec.title,
            "description": description,
            "labels": labels,
        }

    @classmethod
    def create_structured_issue(
        cls,
        project_id: int,
        spec: ParsedTaskSpec,
        eval_result: TaskEvaluationResult,
        selected_labels: Optional[List[str]] = None,
        priority: str = "p1",
        creator_username: str = "Developer",
        base_branch: str = "dev",
    ) -> Dict[str, Any]:
        """兼容旧模式的 Issue 创建"""
        payload = cls.prepare_structured_issue_payload(
            spec=spec,
            eval_result=eval_result,
            selected_labels=selected_labels,
            priority=priority,
            creator_username=creator_username,
            base_branch=base_branch,
        )
        project = GitLabClient.get_project(project_id)

        logger.info(f"正在项目 [{project.path_with_namespace}] 创建基础 Issue: {payload['title']}")
        return cls._create_gitlab_issue(
            project=project,
            title=payload["title"],
            description=payload["description"],
            labels=payload["labels"],
            include_description=False,
        )

    @classmethod
    def build_issue_content(
        cls,
        title: str,
        raw_markdown: str,
        creator_username: str = "Developer",
        base_branch: str = "dev",
        decision: Optional[ArchitectDecision] = None,
        runtime_env: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        组装 Issue 正文：100% 完整原封不动保留用户原始 Markdown 排版，文末按需追加架构师走查建议
        """
        from app.agents.evaluator.schemas import apply_path_rewrites
        from app.core.runtime_env import format_runtime_env_label, normalize_runtime_env

        raw_markdown, applied_rewrites = apply_path_rewrites(
            raw_markdown,
            getattr(decision, "path_rewrites", None) if decision else None,
        )

        norm_env = normalize_runtime_env(runtime_env)
        env_part = f" | **运行环境**：{format_runtime_env_label(norm_env)}" if norm_env.get("mode") != "auto" else ""
        rewrite_notice = ""
        if applied_rewrites:
            pairs = "、".join(f"`{r['from']}` → `{r['to']}`" for r in applied_rewrites)
            rewrite_notice = f"> 🔄 **工作区路径自动收敛**：已将越界输出/临时路径自动改写为隔离工作区相对路径（{pairs}），请在确认立项前核对。\n\n"
        header = (
            f"> **基准分支**：`{base_branch}`"
            f"{env_part} | **前置审查**：已通过 (Level {decision.risk_level if decision else 0})\n\n"
            f"{rewrite_notice}---\n\n"
        )
        lines = raw_markdown.strip().splitlines()
        if lines and re.match(r"^#\s+[^#]", lines[0]):
            lines = lines[1:]
            while lines and not lines[0].strip():
                lines.pop(0)
        body = "\n".join(lines).strip()

        appendix = ""
        if decision:
            parts = []
            if decision.impacted_files:
                files_str = ", ".join([f"`{f}`" for f in decision.impacted_files])
                parts.append(f"- **代码精准定位**：{files_str}")
            if decision.architect_notes and decision.architect_notes.strip():
                parts.append(f"- **架构师走查建议**：\n  > 💡 {decision.architect_notes.strip()}")
            if parts:
                appendix = "\n\n---\n\n### 🔍 AI 架构师代码级走查附录\n" + "\n".join(parts)

        footer = "\n\n---\n*Generated by ab-pilot Automation Pipeline*"
        return header + body + appendix + footer

    @classmethod
    def prepare_issue_payload_from_decision(
        cls,
        title: str,
        decision: ArchitectDecision,
        raw_markdown: str = "",
        selected_labels: Optional[List[str]] = None,
        priority: str = "p1",
        creator_username: str = "Developer",
        base_branch: str = "dev",
        runtime_env: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """构造保留用户原始排版的拟建 Issue 载荷（用于前端预览与确认立项）"""
        if not decision.can_proceed_to_issue:
            raise ValueError(f"架构师智能体判定未准入，拒绝建单: {decision.feedback_to_user}")

        labels = cls._merge_issue_labels(
            priority=priority,
            selected_labels=selected_labels,
            extra_labels=decision.suggested_labels,
        )

        # 100% 保持用户原始 Markdown，文末附带 AI 架构师走查建议
        if raw_markdown and raw_markdown.strip():
            description = cls.build_issue_content(
                title=title,
                raw_markdown=raw_markdown,
                creator_username=creator_username,
                base_branch=base_branch,
                decision=decision,
                runtime_env=runtime_env,
            )
        else:
            description = decision.enhanced_issue_markdown or f"# {title}\n\n> 提单人: @{creator_username}\n\n{decision.risk_analysis}"

        return {
            "title": title,
            "description": description,
            "labels": labels,
        }

    @classmethod
    def create_issue_from_decision(
        cls,
        project_id: int,
        title: str,
        decision: ArchitectDecision,
        raw_markdown: str = "",
        selected_labels: Optional[List[str]] = None,
        priority: str = "p1",
        creator_username: str = "Developer",
        base_branch: str = "dev",
        runtime_env: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        基于用户原始 Markdown 与 AI 架构师走查建议在 GitLab 创建正式 Issue (100% 原汁原味)
        """
        payload = cls.prepare_issue_payload_from_decision(
            title=title,
            decision=decision,
            raw_markdown=raw_markdown,
            selected_labels=selected_labels,
            priority=priority,
            creator_username=creator_username,
            base_branch=base_branch,
            runtime_env=runtime_env,
        )
        project = GitLabClient.get_project(project_id)

        logger.info(f"正在项目 [{project.path_with_namespace}] 创建【用户原版保真 + AI走查】Issue: {payload['title']}")
        return cls._create_gitlab_issue(
            project=project,
            title=payload["title"],
            description=payload["description"],
            labels=payload["labels"],
            include_description=True,
        )
