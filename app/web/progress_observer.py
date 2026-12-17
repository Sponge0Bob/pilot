"""
progress_observer.py - 运行中任务 AI 实时进度播报器（5 分钟节流 + 轻量非思考调用）
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from django.utils import timezone
from langchain_core.messages import HumanMessage, SystemMessage

from app.core.config import settings
from app.core.llm import create_chat_llm, is_valid_api_key
from app.web.flow_parser import _split_stage2_runs, _split_stage_lines, summarize_live_progress

logger = logging.getLogger(__name__)

AI_SUMMARY_INTERVAL_SECONDS = 300
AI_SUMMARY_MANUAL_COOLDOWN_SECONDS = 30
_MAX_LOG_LINES = 50
_MAX_LOG_CHARS = 3000

_OBSERVER_SYSTEM_PROMPT = (
    "你是研发流水线后台巡检员。请严格根据提供的任务状态和最近日志，按以下固定四行格式输出简洁中文巡检汇报"
    "（不要使用 Markdown 标题或加粗，严禁编造日志中未出现的文件名、命令或数字）：\n"
    "巡检：<状态>｜<当前阶段>\n"
    "- 已完成：<1句话概括已完成的实质动作或结果>\n"
    "- 当前正在：<1句话概括目前正在执行的操作>\n"
    "- 风险卡点：<无，或具体阻塞/报错原因>"
)


def _parse_iso_dt(raw: Any) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if timezone.is_naive(dt):
            dt = timezone.make_aware(dt, timezone.get_current_timezone())
        return dt
    except ValueError:
        return None


def generate_ai_progress_summary(
    task: Any,
    *,
    force: bool = False,
    bypass_cooldown: bool = False,
) -> dict[str, Any]:
    """
    为运行中或刚结束的任务生成 4 行结构化 AI 中文进度播报，并缓存到 coder_preview。
    默认 5 分钟（300 秒）内命中缓存直接返回，终态收口可传 bypass_cooldown=True 强制刷新。
    """
    preview = dict(task.coder_preview) if isinstance(task.coder_preview, dict) else {}
    cached_summary = str(preview.get("ai_progress_summary") or "").strip()
    cached_at_raw = str(preview.get("ai_progress_updated_at") or "").strip()
    cached_dt = _parse_iso_dt(cached_at_raw)

    now = timezone.now()
    cooldown = 0 if bypass_cooldown else (AI_SUMMARY_MANUAL_COOLDOWN_SECONDS if force else AI_SUMMARY_INTERVAL_SECONDS)
    if cached_summary and cached_dt is not None and cooldown > 0:
        age_sec = max(0.0, (now - cached_dt).total_seconds())
        if age_sec < cooldown:
            return {
                "summary": cached_summary,
                "updated_at": cached_at_raw,
                "cached": True,
            }

    live = summarize_live_progress(task)
    raw_logs = (getattr(task, "execution_logs", "") or "").strip()
    if not raw_logs:
        fallback = live.get("headline") or "任务已提交，等待调度执行。"
        return {"summary": fallback, "updated_at": "", "cached": True}

    if not is_valid_api_key(settings.LLM_API_KEY):
        fallback = live.get("headline") or "模型未配置，展示规则提炼进度。"
        return {"summary": fallback, "updated_at": "", "cached": True}

    # 仅截取当前最新一轮 Run 的日志，避免重试后把上一轮报错混入本轮巡检
    s1_lines, s2_lines = _split_stage_lines(raw_logs)
    if s2_lines:
        s2_runs = _split_stage2_runs(s2_lines)
        scoped_lines = s2_runs[-1] if s2_runs else s2_lines
    else:
        scoped_lines = s1_lines

    # 彻底过滤掉人类看不懂的 Read/Grep/Edit 等原始工具调用，只保留阶段、Bash实测、Reviewer结论与AI输出
    high_signal_lines = [
        ln for ln in scoped_lines
        if ln.strip() and "工具调用:" not in ln and "[Agent->" not in ln and "[Tool<-" not in ln
    ][-_MAX_LOG_LINES:]
    tail_text = "\n".join(high_signal_lines)[-_MAX_LOG_CHARS:] if high_signal_lines else "（当前正在检索或修改代码，暂无阶段结论或测试输出）"
    err_msg = str(getattr(task, "error_message", "") or "").strip()
    err_hint = f"\n终态/异常信息：{err_msg[:300]}" if err_msg else ""
    user_prompt = (
        f"任务标题：{getattr(task, 'title', '')}\n"
        f"当前状态：{getattr(task, 'status', '')} | 当前阶段：{live.get('current_stage', '')}{err_hint}\n"
        f"本轮最近日志：\n{tail_text}"
    )

    try:
        llm = create_chat_llm(
            streaming=False,
            max_tokens=800,
            timeout=25,
            temperature=0.2,
            max_retries=0,
            thinking_mode=False,
        )
        resp = llm.invoke([
            SystemMessage(content=_OBSERVER_SYSTEM_PROMPT),
            HumanMessage(content=user_prompt),
        ])
        text = str(getattr(resp, "content", "") or "").strip()
        if not text:
            raise ValueError("empty observer response")
    except Exception as exc:
        logger.warning("AI 进度播报生成失败 (task=%s): %s", getattr(task, "id", ""), exc)
        return {
            "summary": cached_summary or live.get("headline") or "暂无法生成 AI 播报，请查看下方日志。",
            "updated_at": cached_at_raw,
            "cached": True,
            "fallback": True,
        }

    updated_at_iso = now.isoformat()
    preview["ai_progress_summary"] = text
    preview["ai_progress_updated_at"] = updated_at_iso
    task.coder_preview = preview
    if hasattr(task, "save"):
        task.save(update_fields=["coder_preview"])

    return {
        "summary": text,
        "updated_at": updated_at_iso,
        "cached": False,
    }
