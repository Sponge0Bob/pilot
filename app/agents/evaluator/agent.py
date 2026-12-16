"""
agent.py - 需求架构师智能体核心 (Agent + Tools 自主探索与决策回路)
"""
import json
import logging
import re
import time
from datetime import datetime
from typing import Dict, Any, Optional, List
from langchain_core.messages import SystemMessage, HumanMessage, ToolMessage

from app.core.config import settings
from app.core.llm import create_chat_llm
from .tools import ARCHITECT_TOOLS
from .prompts import ARCHITECT_SYSTEM_PROMPT
from .schemas import ArchitectDecision

logger = logging.getLogger(__name__)


def _trace_ts() -> str:
    return datetime.now().strftime("%H:%M:%S")


def build_architect_user_content(
    *,
    project_id: int,
    base_branch: str,
    title: str,
    raw_markdown: str,
    env_label: str,
    explicit_target_env: Optional[str],
    parent_task_context: Optional[str] = None,
) -> str:
    """构造 Gate 1 需求架构师的用户提示词（供 LangGraph 与 Claude Code 双引擎共用）"""
    user_content = (
        f"【目标项目参数】:\n"
        f"- GitLab 项目 ID: {project_id}\n"
        f"- 基准分支 (Base Branch): {base_branch}\n"
        f"- 运行环境配置: {env_label}"
        + (
            f"（调用 check_runtime_environment 时传入 target_env=\"{explicit_target_env}\"）\n"
            if explicit_target_env
            else "（未在表单指定，请先调用 list_host_environments 并结合任务书与仓库清单定位真实环境后传入 target_env 核验，若无法匹配则必须拦截）\n"
        )
        + f"- 任务标题 (Title): {title}\n\n"
        f"【用户提交的原始任务书 (Task.md)】:\n"
        f"{raw_markdown}\n\n"
    )
    if parent_task_context:
        user_content += (
            f"【多轮修正上下文 (上一轮审查与驳回历史)】:\n"
            f"{parent_task_context}\n\n"
            f"【本轮审查军规】：本任务是开发者针对上一轮驳回意见做出的修正版本。请重点评估用户本次修改是否已经排除了上一轮指出的核心卡点！若关键缺陷已纠偏且方案可行，请积极给予准入通过 (can_proceed_to_issue = true)！\n\n"
        )
    user_content += (
        f"请自主调用工具探查真实物理测试数据、仓库代码，并结合用户描述与工程技术栈调用 `check_runtime_environment` 核验宿主机编译/运行环境（及 Git Worktree 可迁移性），然后给出 0-5 级风险定级与重构方案。\n"
        f"⚠️ 工具调用铁律：调用任何 GitLab 工具时，必须严格传入 `project_id={project_id}` 和 `ref=\"{base_branch}\"`，严禁使用 `project_id=1` 等猜测值！"
    )
    return user_content


def record_tool_audit(
    tool_name: str,
    tool_args: Any,
    result_str: str,
    confirmed_repo_paths: set[str],
    gate1_audit_items: List[str],
    latest_env_blockers: List[str],
    inferred_target_env: Optional[str],
) -> tuple[List[str], Optional[str]]:
    """记录仓库文件核实、宿主机路径与运行环境校验结果，返回更新后的阻断项与推断环境。"""
    if tool_name == "list_repository_tree":
        for repo_p in re.findall(r"""["']path["']:\s*["']([^"']+)["']""", result_str):
            confirmed_repo_paths.add(repo_p.lstrip("./"))
    elif tool_name == "get_file_contents" and isinstance(tool_args, dict):
        fp = str(tool_args.get("file_path") or "").strip().lstrip("./")
        if not result_str.startswith(("获取文件内容失败", "工具执行异常", "Error")):
            if fp:
                confirmed_repo_paths.add(fp)
                gate1_audit_items.append(f"[REPO_FILE] `{fp}` -> [OK] 远端分支内已核实存在")
        elif fp:
            gate1_audit_items.append(f"[REPO_FILE] `{fp}` -> [MISSING] {result_str.splitlines()[0][:120]}")
    elif tool_name == "check_filesystem_path" and isinstance(tool_args, dict):
        ps = str(tool_args.get("path_str") or "").strip()
        first_line = result_str.splitlines()[0].strip() if result_str.strip() else ""
        gate1_audit_items.append(f"[HOST_PATH] `{ps}` -> {first_line[:160]}")
    elif tool_name == "list_host_environments":
        proj_d = str(tool_args.get("project_dir") or "").strip() if isinstance(tool_args, dict) else ""
        note = f" (project_dir=`{proj_d}`)" if proj_d else ""
        gate1_audit_items.append(f"[HOST_ENV_DISCOVERY]{note} -> 已扫描宿主机 Conda/工具链与本地环境")
    elif tool_name == "check_runtime_environment":
        latest_env_blockers = [
            line.strip()
            for line in result_str.splitlines()
            if line.strip().startswith(("- [MISSING]", "- [ENV_MISMATCH]", "- [WORKTREE_RISK]"))
        ]
        if isinstance(tool_args, dict) and tool_args.get("target_env") and not latest_env_blockers:
            inferred_target_env = str(tool_args["target_env"]).strip()
        for line in result_str.splitlines():
            stripped = line.strip()
            if stripped.startswith("- ["):
                gate1_audit_items.append(f"[RUNTIME_ENV] {stripped[2:]}")
    return latest_env_blockers, inferred_target_env


def apply_gate1_guardrails(
    decision: ArchitectDecision,
    raw_markdown: str,
    confirmed_repo_paths: set[str],
    latest_env_blockers: List[str],
    gate1_audit_items: List[str],
    trace: List[str],
) -> ArchitectDecision:
    """执行 Gate 1 确定性环境/Worktree 硬门禁与路径收敛审计"""
    from .tools.env_tools import _find_runtime_env_mutations
    from app.agents.evaluator.schemas import apply_path_rewrites

    markdown_env_blockers: List[str] = []
    for snippet in re.findall(r"`([^`\n]+)`", raw_markdown):
        for mut in _find_runtime_env_mutations(snippet):
            markdown_env_blockers.append(
                f"- [ENV_MISMATCH] 任务书包含现场新建/安装系统或 Conda 环境指令（`{mut}`），禁止盲跑，请提前配好环境并在提单时切换选用有效环境。"
            )

    active_env_blockers = RequirementArchitectAgent._filter_unresolved_env_blockers(
        latest_env_blockers + markdown_env_blockers,
        confirmed_repo_paths,
    )
    if decision.can_proceed_to_issue and active_env_blockers:
        blocker_text = "\n".join(active_env_blockers)
        trace.append(f"[{_trace_ts()}] [ENV GATE BLOCKED] 检测到未消除的环境或 Worktree 风险，强制驳回:\n{blocker_text}")
        decision.risk_level = max(decision.risk_level, 3)
        if decision.risk_level == 3:
            decision.risk_level_name = "LEVEL_3_HIGH"
        decision.can_proceed_to_issue = False
        decision.feedback_to_user = (
            "宿主机运行环境、指定环境依赖或 Git Worktree 可迁移性核查未通过，已阻断立项（请更换合适环境或调整测试命令后重提）：\n"
            f"{blocker_text}"
        )
        decision.risk_analysis = (
            f"{decision.risk_analysis}\n\n[环境硬门禁拦截] 以下环境或 Worktree 风险未解决：\n{blocker_text}"
        ).strip()

    _, applied_rewrites = apply_path_rewrites(raw_markdown, getattr(decision, "path_rewrites", None))
    for rw in applied_rewrites:
        gate1_audit_items.append(f"[PATH_REWRITE] `{rw['from']}` -> `{rw['to']}` ({rw['reason']})")

    if gate1_audit_items:
        dedup_audit = list(dict.fromkeys(gate1_audit_items))
        trace.append(f"[{_trace_ts()}] [GATE 1 AUDIT]\n" + "\n".join(f"  - {item}" for item in dedup_audit))
    return decision


_ARCHITECT_DECISION_KEYS = (
    "risk_level",
    "risk_level_name",
    "risk_analysis",
    "is_safe",
    "safety_violations",
    "is_feasible",
    "feasibility_notes",
    "has_conflicts",
    "conflict_reasons",
    "can_proceed_to_issue",
    "feedback_to_user",
    "architect_notes",
    "enhanced_issue_markdown",
    "impacted_files",
    "suggested_labels",
)

_NEXT_KEY_AFTER_COMMA_RE = re.compile(
    r'^"(?:' + "|".join(_ARCHITECT_DECISION_KEYS) + r')"\s*:'
)


class RequirementArchitectAgent:
    """第一关需求架构师智能体：自主调用 Tools 探查物理环境与仓库代码，并产出高水准 Issue 方案"""

    def __init__(self, max_tool_iterations: int = 30):
        self.max_tool_iterations = max_tool_iterations
        self.last_execution_logs: List[str] = []
        self.last_token_usage: Dict[str, int] = {
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        self.raw_llm = create_chat_llm(
            temperature=None if settings.LLM_THINKING_TEMPERATURE is not None else 0.0,
            thinking_mode=True,
        )
        self.tools_map = {t.name: t for t in ARCHITECT_TOOLS}
        # 将工具绑定到大模型
        self.llm_with_tools = self.raw_llm.bind_tools(ARCHITECT_TOOLS)

    def _log_trace(self, trace: List[str], message: str) -> None:
        trace.append(f"[{_trace_ts()}] {message}")

    def analyze_and_architect(
        self,
        project_id: int,
        base_branch: str,
        title: str,
        raw_markdown: str,
        parent_task_context: Optional[str] = None,
        runtime_env: Optional[Dict[str, Any]] = None,
    ) -> ArchitectDecision:
        """
        驱动智能体展开自主探索与方案重构：
        1. 探查物理文件系统与运行环境（测试数据、编译/解释器与 Worktree 兼容性）
        2. 同步目标 GitLab 仓库并探索目录结构与关键代码
        3. 0-5 级安全与风险审计
        4. 升华重构《AI 架构师版 Issue 实施方案》并输出结构化决策
        """
        from .tools.env_tools import (
            _find_runtime_env_mutations,
            format_runtime_env_label,
            normalize_runtime_env,
        )

        norm_env = normalize_runtime_env(runtime_env)
        env_label = format_runtime_env_label(norm_env)
        explicit_target_env = (
            f"{norm_env['mode']}:{norm_env['value']}"
            if norm_env.get("mode") != "auto" and norm_env.get("value")
            else None
        )

        from app.agents.coder.context.token_manager import TokenTracker

        token_tracker = TokenTracker()
        self.last_token_usage = token_tracker.to_dict()
        trace: List[str] = []
        self.last_execution_logs = trace
        self._log_trace(
            trace,
            f"[AGENT INIT] 模型={settings.LLM_MODEL} | 项目ID={project_id} | 分支={base_branch} | 运行环境={env_label} | 标题={title} | 多轮上下文={bool(parent_task_context)}"
        )
        logger.info(f"需求架构师智能体启动: 项目ID={project_id}, 基准分支={base_branch}, 环境={env_label}, 标题={title}, 多轮上下文={bool(parent_task_context)}")

        if parent_task_context:
            self._log_trace(trace, f"[CONTEXT] 注入多轮修正上下文:\n{parent_task_context.strip()}")
        user_content = build_architect_user_content(
            project_id=project_id,
            base_branch=base_branch,
            title=title,
            raw_markdown=raw_markdown,
            env_label=env_label,
            explicit_target_env=explicit_target_env,
            parent_task_context=parent_task_context,
        )

        messages = [
            SystemMessage(content=ARCHITECT_SYSTEM_PROMPT),
            HumanMessage(content=user_content),
        ]

        # 启动 Agentic Tools 自主调用多轮循环
        iteration = 0
        total_tool_calls = 0
        final_text = ""
        latest_env_blockers: List[str] = []
        confirmed_repo_paths: set[str] = set()
        tool_call_counts: Dict[str, int] = {}
        gate1_audit_items: List[str] = []
        inferred_target_env: Optional[str] = None
        break_for_repeat = False

        while iteration < self.max_tool_iterations:
            iteration += 1
            self._log_trace(trace, f"[ROUND {iteration}] 开始推理 (上下文消息数={len(messages)})...")
            logger.info(f"智能体执行第 {iteration} 轮推理思考...")

            t0 = time.monotonic()
            try:
                ai_message = self.llm_with_tools.invoke(messages)
            except Exception as e:
                elapsed = time.monotonic() - t0
                self._log_trace(trace, f"[ROUND {iteration}] 大模型调用异常 ({elapsed:.2f}s): {e}")
                logger.error(f"智能体大模型调用异常: {e}", exc_info=True)
                return self._fallback_error_decision(f"大模型连接异常: {str(e)}")

            llm_elapsed = time.monotonic() - t0
            token_tracker.record_usage(ai_message)
            self.last_token_usage = token_tracker.to_dict()
            self._log_trace(trace, f"[ROUND {iteration}] 大模型响应耗时: {llm_elapsed:.2f}s")
            messages.append(ai_message)

            # 检查是否有工具调用请求 (支持标准 tool_calls 及 vLLM content 序列化工具调用)
            tool_calls = list(ai_message.tool_calls or [])
            if not tool_calls and ai_message.content:
                content_str = ai_message.content.strip()
                if (content_str.startswith("[") or content_str.startswith("{")) and '"name"' in content_str:
                    try:
                        parsed = json.loads(content_str)
                        call_list = parsed if isinstance(parsed, list) else [parsed]
                        for idx, item in enumerate(call_list):
                            if isinstance(item, dict) and "name" in item and ("arguments" in item or "args" in item):
                                tool_calls.append({
                                    "name": item["name"],
                                    "args": item.get("arguments") or item.get("args") or {},
                                    "id": f"call_manual_{iteration}_{idx}"
                                })
                        if tool_calls:
                            self._log_trace(trace, f"[ROUND {iteration}] 兼容解析 vLLM 文本工具调用: {len(tool_calls)} 个")
                    except Exception as parse_e:
                        logger.debug(f"尝试解析 content 中伪工具调用失败: {parse_e}")

            if tool_calls:
                if ai_message.content and ai_message.content.strip():
                    self._log_trace(trace, f"[ROUND {iteration}] 模型中间思考:\n{ai_message.content.strip()[:600]}")
                self._log_trace(trace, f"[ROUND {iteration}] 发起工具调用 ({len(tool_calls)} 个): {[c['name'] for c in tool_calls]}")
                logger.info(f"第 {iteration} 轮智能体发起工具调用: {[c['name'] for c in tool_calls]}")
                for tool_call in tool_calls:
                    tool_name = tool_call["name"]
                    tool_args = dict(tool_call["args"] or {}) if isinstance(tool_call["args"], dict) else tool_call["args"]
                    call_id = tool_call.get("id") or f"call_{iteration}_{tool_name}"
                    sig = f"{tool_name}:{json.dumps(tool_args, sort_keys=True, ensure_ascii=False, default=str)}"
                    tool_call_counts[sig] = tool_call_counts.get(sig, 0) + 1
                    if tool_call_counts[sig] >= 3:
                        self._log_trace(trace, f"[ROUND {iteration}] 检测到重复调用相同工具与参数 ({tool_name})，提前结束探索并强制收敛裁决")
                        break_for_repeat = True
                        break
                    effective_env = explicit_target_env or inferred_target_env
                    if (
                        tool_name == "check_runtime_environment"
                        and effective_env
                        and isinstance(tool_args, dict)
                        and not tool_args.get("target_env")
                    ):
                        tool_args["target_env"] = effective_env
                    args_str = json.dumps(tool_args, ensure_ascii=False)
                    self._log_trace(trace, f"  -> CALL {tool_name}({args_str})")

                    tool_t0 = time.monotonic()
                    if tool_name in self.tools_map:
                        target_tool = self.tools_map[tool_name]
                        total_tool_calls += 1
                        try:
                            tool_result = target_tool.invoke(tool_args)
                            logger.info(f"工具 [{tool_name}] 执行完毕，返回长度: {len(str(tool_result))}")
                        except Exception as tool_err:
                            logger.error(f"工具 [{tool_name}] 执行报错: {tool_err}")
                            tool_result = f"工具执行异常: {str(tool_err)}"
                    else:
                        tool_result = f"未知工具: {tool_name}"

                    tool_elapsed = time.monotonic() - tool_t0
                    result_str = str(tool_result)

                    # 记录已通过仓库工具核实的入库路径、路径/环境核验清单及最近一次宿主机环境校验硬阻断项
                    latest_env_blockers, inferred_target_env = record_tool_audit(
                        tool_name,
                        tool_args,
                        result_str,
                        confirmed_repo_paths,
                        gate1_audit_items,
                        latest_env_blockers,
                        inferred_target_env,
                    )

                    if len(result_str) > 16000:
                        result_str = result_str[:16000] + f"\n... [工具返回超长已安全截断，原长 {len(result_str)} 字符，请改用 grep_repository 或分段读取]"
                    preview = result_str if len(result_str) <= 1200 else (result_str[:1200] + f"\n... [已截断，总长度 {len(result_str)} 字符]")
                    self._log_trace(trace, f"  <- RESULT {tool_name} ({tool_elapsed:.2f}s, {len(result_str)} chars):\n{preview}")
                    messages.append(ToolMessage(content=result_str, tool_call_id=call_id))
                if break_for_repeat:
                    break
            else:
                # 严禁 0 次工具调用直接交卷造假
                if total_tool_calls == 0:
                    if iteration < self.max_tool_iterations:
                        self._log_trace(trace, f"[ROUND {iteration}] 拦截零工具调用直接输出，强制打回要求调用工具查证")
                        logger.warning(f"第 {iteration} 轮拦截零工具调用直接输出，强制打回要求先调用工具查证。")
                        messages.append(
                            HumanMessage(
                                content=(
                                    "【门禁拦截纠偏】你尚未调用任何工具进行真实仓库或宿主机环境查证，"
                                    "严禁凭空编造检查结论或直接输出最终 JSON。请立即调用 `list_repository_tree` / "
                                    "`get_file_contents` 核实仓库文件，并调用 `list_host_environments` 与 "
                                    "`check_runtime_environment` 核验宿主机运行环境后再给出裁决。"
                                )
                            )
                        )
                        continue
                    self._log_trace(trace, f"[ROUND {iteration}] 耗尽轮次且累计工具调用为 0，拒绝采信未验证结论。")
                    return self._fallback_error_decision("智能体未执行任何工具查证，拒绝采信未验证结论，请重试。")

                # 无工具调用，大模型给出了最终研判报告
                final_text = (ai_message.content or "").strip()
                self._log_trace(trace, f"[ROUND {iteration}] 智能体结束探索，模型原始返回:\n{final_text}")
                logger.info("智能体探索完成，已给出最终研判方案。")
                break

        if not final_text:
            self._log_trace(trace, f"[ROUND {iteration}] 达到探索轮次上限 ({self.max_tool_iterations})，禁用工具强制收敛最终 JSON 裁决...")
            try:
                finalize_msg = HumanMessage(
                    content="工具探索轮次已达上限，请停止调用任何工具，禁止输出思考过程，立即基于目前已探查到的信息严格输出纯 ArchitectDecision JSON 裁决。"
                )
                forced_resp = self.raw_llm.invoke([*messages, finalize_msg])
                token_tracker.record_usage(forced_resp)
                self.last_token_usage = token_tracker.to_dict()
                final_text = (getattr(forced_resp, "content", "") or "").strip()
                if not final_text and isinstance(getattr(forced_resp, "additional_kwargs", None), dict):
                    final_text = (forced_resp.additional_kwargs.get("reasoning_content") or "").strip()
                if final_text:
                    self._log_trace(trace, f"[ROUND {iteration} FORCED] 强制收敛输出:\n{final_text}")
            except Exception as exc:
                self._log_trace(trace, f"[ERROR] 末轮强制收敛失败: {exc}")

        if not final_text:
            self._log_trace(trace, "[ERROR] 工具探索超出最大迭代次数，触发兜底驳回。")
            return self._fallback_error_decision("智能体工具探索超出最大迭代次数 (Max Iterations Exceeded)。")

        decision = self._parse_architect_output(final_text)
        # 若本地解析仍然失败（例如极端畸形 JSON 或模型输出了 Markdown 审计报告），发起一次轻量 LLM 格式纠偏兜底
        if decision.risk_analysis.startswith("智能体执行管道发生异常:") and final_text:
            repaired_decision = self._repair_json_via_llm(final_text, trace)
            if repaired_decision is not None:
                decision = repaired_decision

        decision = apply_gate1_guardrails(
            decision,
            raw_markdown,
            confirmed_repo_paths,
            latest_env_blockers,
            gate1_audit_items,
            trace,
        )

        self.last_token_usage = token_tracker.to_dict()
        self._log_trace(
            trace,
            f"[TOKEN USAGE] prompt={self.last_token_usage['prompt_tokens']} | cached={self.last_token_usage['cached_tokens']} | completion={self.last_token_usage['completion_tokens']} | total={self.last_token_usage['total_tokens']}"
        )
        self._log_trace(
            trace,
            f"[DECISION] 风险定级=Level {decision.risk_level} ({decision.risk_level_name}) | 准入={decision.can_proceed_to_issue} | 影响文件={decision.impacted_files}"
        )
        return decision

    @staticmethod
    def _extract_balanced_json_objects(text: str) -> List[str]:
        """提取文本中所有括号平衡的顶层 JSON 对象片段（兼容字符串内含花括号或代码块）"""
        results = []
        depth = 0
        start_idx = -1
        in_string = False
        escape = False
        for i, ch in enumerate(text):
            if escape:
                escape = False
                continue
            if ch == "\\" and in_string:
                escape = True
                continue
            if ch == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == "{":
                if depth == 0:
                    start_idx = i
                depth += 1
            elif ch == "}":
                if depth > 0:
                    depth -= 1
                    if depth == 0 and start_idx != -1:
                        results.append(text[start_idx : i + 1])
                        start_idx = -1
        return results

    @staticmethod
    def _filter_unresolved_env_blockers(blockers: List[str], confirmed_repo_paths: set[str]) -> List[str]:
        """过滤掉已被仓库文件工具证实纳入 Git 版本控制的相对路径误报并去重"""
        unresolved: List[str] = []
        seen = set()
        for line in blockers:
            if "[WORKTREE_RISK]" in line:
                m = re.search(r"相对(?:可执行/产物)?路径\s*\[([^\]]+)\]", line)
                if m:
                    flagged = m.group(1).strip().lstrip("./")
                    if flagged in confirmed_repo_paths:
                        continue
            if line not in seen:
                seen.add(line)
                unresolved.append(line)
        return unresolved

    @staticmethod
    def _escape_unescaped_inner_quotes(text: str) -> str:
        """
        修复 LLM 在 JSON 字符串值内部直接书写未转义双引号（如 request.GET.get("id", "")）导致的语法错误。
        通过括号栈与已知字段名 lookahead 精准区分真正的字符串结束引号与内容内部引号。
        """
        out: List[str] = []
        stack: List[str] = []
        in_string = False
        i = 0
        n = len(text)

        while i < n:
            ch = text[i]
            if not in_string:
                out.append(ch)
                if ch == "{":
                    stack.append("{")
                elif ch == "[":
                    stack.append("[")
                elif ch in ("}", "]") and stack:
                    stack.pop()
                elif ch == '"':
                    in_string = True
                i += 1
                continue

            # in_string == True
            if ch == "\\":
                if i + 1 < n:
                    out.append(ch)
                    out.append(text[i + 1])
                    i += 2
                else:
                    out.append("\\\\")
                    i += 1
                continue

            if ch == "\n":
                out.append("\\n")
                i += 1
                continue
            if ch == "\r":
                i += 1
                continue

            if ch == '"':
                rest = text[i + 1:].lstrip()
                is_closing = False
                if not rest or rest[0] in (":", "}", "]"):
                    is_closing = True
                elif rest[0] == ",":
                    after_comma = rest[1:].lstrip()
                    container = stack[-1] if stack else "{"
                    if container == "[":
                        if not after_comma or after_comma[0] in ('"', "]"):
                            is_closing = True
                    else:
                        if not after_comma or after_comma[0] == "}" or _NEXT_KEY_AFTER_COMMA_RE.match(after_comma):
                            is_closing = True

                if is_closing:
                    out.append('"')
                    in_string = False
                else:
                    out.append('\\"')
                i += 1
                continue

            out.append(ch)
            i += 1

        repaired = "".join(out)
        return re.sub(r",\s*([}\]])", r"\1", repaired)

    def _repair_json_via_llm(self, raw_text: str, trace: List[str]) -> Optional[ArchitectDecision]:
        """当本地确定性修复仍无法解析时，发起一次单轮格式纠偏调用"""
        try:
            self._log_trace(trace, "[JSON REPAIR] 本地解析失败，触发单轮 LLM JSON 格式纠偏")
            repair_msg = self.raw_llm.invoke([
                SystemMessage(
                    content=(
                        "你是严格的 JSON 结构化转换与修复器。输入可能是畸形 JSON，也可能是 Markdown 格式的审计报告。\n"
                        "请严格提取其中原有判断结论并输出 100% 合法的纯 JSON 对象，必须包含以下字段：\n"
                        '{"risk_level": 整数0-5, "risk_level_name": "LEVEL_...", "risk_analysis": "...", '
                        '"can_proceed_to_issue": true或false, "feedback_to_user": "...", '
                        '"architect_notes": "...", "impacted_files": ["..."], "suggested_labels": ["..."]}\n'
                        "字符串内部如引用代码请改用单引号或反引号，严禁输出任何多余文字或 ```json 代码块。"
                    )
                ),
                HumanMessage(content=raw_text),
            ])
            repaired_text = (repair_msg.content or "").strip()
            candidate = self._parse_architect_output(repaired_text)
            if not candidate.risk_analysis.startswith("智能体执行管道发生异常:"):
                return candidate
        except Exception as e:
            self._log_trace(trace, f"[JSON REPAIR] 格式纠偏调用异常: {e}")
        return None

    @staticmethod
    def _parse_architect_output(raw_text: str) -> ArchitectDecision:
        """清洗并反序列化大模型最终输出的 JSON 决策"""
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```[a-zA-Z]*\n?", "", cleaned)
            cleaned = re.sub(r"\n?```$", "", cleaned)
            cleaned = cleaned.strip()

        # 1. 提取平衡 JSON 块，并补充首尾大括号切片以兜底内部未转义引号干扰花括号扫描的情况
        parsed_data = None
        candidates = RequirementArchitectAgent._extract_balanced_json_objects(cleaned)
        if cleaned.startswith("{") and cleaned not in candidates:
            candidates.insert(0, cleaned)
        first_brace = cleaned.find("{")
        last_brace = cleaned.rfind("}")
        if first_brace != -1 and last_brace > first_brace:
            span = cleaned[first_brace : last_brace + 1]
            if span not in candidates:
                candidates.append(span)

        last_err = None
        for cand in candidates:
            if '"risk_level"' not in cand:
                continue
            variants = (cand, RequirementArchitectAgent._escape_unescaped_inner_quotes(cand))
            for variant in variants:
                for strict_flag in (True, False):
                    try:
                        cand_data = json.loads(variant, strict=strict_flag)
                        if isinstance(cand_data, dict) and "risk_level" in cand_data:
                            parsed_data = cand_data
                            break
                    except Exception as exc:
                        last_err = exc
                if parsed_data:
                    break
            if parsed_data:
                break

        if not parsed_data:
            logger.warning(f"智能体输出解析失败 (err={last_err}): {raw_text[:200]}...")
            return RequirementArchitectAgent._fallback_error_decision(f"输出结果中未包含有效的 risk_level 决策数据: {raw_text[:120]}")

        try:
            decision = ArchitectDecision.model_validate(parsed_data)

            # 硬性门禁收敛：Level 2 及以上坚决不准入
            if decision.risk_level >= 2:
                decision.can_proceed_to_issue = False

            return decision
        except Exception as e:
            logger.warning(f"智能体决策模型校验失败: {e}")
            return RequirementArchitectAgent._fallback_error_decision(f"决策数据校验异常: {str(e)}")

    @staticmethod
    def _fallback_error_decision(error_msg: str) -> ArchitectDecision:
        return ArchitectDecision(
            risk_level=4,
            risk_level_name="LEVEL_4_CRITICAL",
            risk_analysis=f"智能体执行管道发生异常: {error_msg}",
            can_proceed_to_issue=False,
            feedback_to_user=f"[系统异常] 架构师智能体在探查或分析过程中遇到问题: {error_msg}，请稍后重试。",
            enhanced_issue_markdown=None,
            impacted_files=[],
            suggested_labels=["todo", "blocked"]
        )
