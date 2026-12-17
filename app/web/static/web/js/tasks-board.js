/**
 * tasks-board.js - 第二关自主编码看板交互控制器
 * 负责启动编码、优雅中止、一键重试编码以及 git diff & Review 预览弹窗。
 */
document.addEventListener('DOMContentLoaded', function () {
  function getCsrfToken() {
    return window.AbPilotCommon ? window.AbPilotCommon.getCsrfToken() : '';
  }

  document.addEventListener('click', function (e) {
    // 1. 启动第二关 AI 编码
    const startBtn = e.target.closest('.btn-start-task');
    if (startBtn) {
      const taskId = startBtn.getAttribute('data-task-id');
      startBtn.disabled = true;
      startBtn.textContent = '启动中...';
      fetch(`/api/tasks/${taskId}/start/`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': getCsrfToken(),
        },
        body: JSON.stringify({}),
      })
        .then((res) => res.json())
        .then((data) => {
          if (data.status === 'ok') {
            window.location.reload();
          } else {
            alert(data.message || '启动失败');
            startBtn.disabled = false;
            startBtn.textContent = '开始编码';
          }
        })
        .catch(() => {
          alert('网络异常，启动请求失败，请稍后重试');
          startBtn.disabled = false;
          startBtn.textContent = '开始编码';
        });
      return;
    }

    // 2. 优雅中止运行中的编码任务
    const cancelBtn = e.target.closest('.btn-cancel-task');
    if (cancelBtn) {
      const taskId = cancelBtn.getAttribute('data-task-id');
      cancelBtn.disabled = true;
      cancelBtn.textContent = '中止中...';
      fetch(`/api/tasks/${taskId}/cancel/`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': getCsrfToken(),
        },
        body: JSON.stringify({}),
      })
        .then((res) => res.json())
        .then((data) => {
          if (data.status === 'ok') {
            cancelBtn.textContent = '已发送中止';
          } else {
            alert(data.message || '中止请求失败');
            cancelBtn.disabled = false;
            cancelBtn.textContent = '中止';
          }
        })
        .catch(() => {
          alert('网络异常，中止请求失败，请稍后重试');
          cancelBtn.disabled = false;
          cancelBtn.textContent = '中止';
        });
      return;
    }

    // 3. 一键重试 Stage 2 编码（零对话直发，保留原 Issue）
    const retryBtn = e.target.closest('.btn-retry-task');
    if (retryBtn) {
      const taskId = retryBtn.getAttribute('data-task-id');
      const origLabel = retryBtn.textContent.trim() || '重试编码';
      retryBtn.disabled = true;
      retryBtn.textContent = '重试中...';
      fetch(`/api/tasks/${taskId}/retry/`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': getCsrfToken(),
        },
        body: JSON.stringify({}),
      })
        .then((res) => res.json())
        .then((data) => {
          if (data.status === 'ok') {
            window.location.reload();
          } else {
            alert(data.message || '重试失败');
            retryBtn.disabled = false;
            retryBtn.textContent = origLabel;
          }
        })
        .catch(() => {
          alert('网络异常，重试请求失败，请稍后重试');
          retryBtn.disabled = false;
          retryBtn.textContent = origLabel;
        });
      return;
    }

    // 4. 调试日志筛选标签切换
    const filterBtn = e.target.closest('.debug-filter-btn');
    if (filterBtn) {
      document.querySelectorAll('.debug-filter-btn').forEach((b) => b.classList.remove('active'));
      filterBtn.classList.add('active');
      const rawText = document.getElementById('debugTraceContent')?.textContent || '';
      const structuredEl = document.getElementById('debugTraceStructured');
      if (window.renderStructuredDebugLogs && structuredEl) {
        window.renderStructuredDebugLogs(rawText, structuredEl, filterBtn.getAttribute('data-filter') || 'all');
      }
      return;
    }
  });

  let lastDebugTask = null;

  function renderMetricsGrid(t, selectedRun) {
    const tokens = t.token_usage || {};
    const preview = t.coder_preview || {};
    const metrics = preview.eval_metrics || null;
    const mergeCheck = preview.merge_check || null;
    const runStats = (selectedRun && selectedRun.stats) || null;

    const gridEl = document.getElementById('debugEvalMetricsGrid');
    const totalTok = Number(tokens.total_tokens || 0);
    const promptTok = Number(tokens.prompt_tokens || 0);
    const cachedTok = Number(tokens.cached_tokens || 0);
    const cachePct = promptTok > 0 ? Math.round((cachedTok / promptTok) * 100) : 0;

    if (gridEl) {
      const cards = [];
      if (runStats) {
        const tokNum = Number(runStats.tokens || 0);
        const tokVal = tokNum > 0
          ? tokNum.toLocaleString()
          : (runStats.is_running ? '统计中' : '0');
        cards.push({
          label: `${selectedRun.label || '本轮'} Tokens`,
          val: tokVal,
          ok: true,
        });
      } else if (totalTok > 0) {
        cards.push({
          label: '总 Tokens',
          val: totalTok.toLocaleString(),
          ok: true,
        });
      }
      if (totalTok > 0) {
        cards.push({
          label: 'Prefix Cache 命中',
          val: `${cachedTok.toLocaleString()} (${cachePct}%)`,
          ok: cachedTok > 0,
        });
      }
      if (metrics && metrics.explored_before_edit !== undefined) {
        cards.push({
          label: '先读后改',
          val: metrics.explored_before_edit ? '是' : '否',
          ok: Boolean(metrics.explored_before_edit),
        });
        cards.push({
          label: '重复读文件',
          val: `${metrics.duplicate_read_count ?? 0} 次`,
          ok: (metrics.duplicate_read_count ?? 0) === 0,
        });
        cards.push({
          label: '改后重测',
          val: metrics.verified_after_last_edit ? '已重测' : '未重测',
          ok: Boolean(metrics.verified_after_last_edit),
        });
        cards.push({
          label: '工具报错',
          val: `${metrics.tool_error_count ?? 0} / ${metrics.tool_calls_total ?? 0}`,
          ok: (metrics.tool_error_count ?? 0) === 0,
        });
      }
      if (metrics && metrics.claude_session_id) {
        const rawSid = String(metrics.claude_session_id).slice(0, 8);
        const safeSid = window.AbPilotCommon ? window.AbPilotCommon.escapeHtml(rawSid) : rawSid;
        cards.push({
          label: '执行引擎',
          val: 'Claude Code',
          ok: true,
        });
        cards.push({
          label: 'Session',
          val: safeSid,
          ok: true,
        });
      }
      if (mergeCheck) {
        cards.push({
          label: '合并审查',
          val: mergeCheck.merge_ready ? '通过' : '拦截',
          ok: Boolean(mergeCheck.merge_ready),
        });
      }
      if (runStats) {
        const turnNum = runStats.turns ?? 0;
        cards.push({
          label: '对话次数',
          val: runStats.is_running && turnNum === 0
            ? '运行中'
            : `${turnNum} 次`,
          ok: true,
        });
      } else if (metrics || (preview.loop_count ?? 0) > 0) {
        cards.push({
          label: '对话次数',
          val: `${preview.loop_count ?? 0} 次`,
          ok: true,
        });
      }
      if (cards.length > 0) {
        gridEl.innerHTML = cards
          .map(
            (c) =>
              `<div class="eval-metric-card ${c.ok ? 'eval-metric-ok' : 'eval-metric-warn'}">` +
              `<div class="eval-metric-label">${c.label}</div>` +
              `<div class="eval-metric-val">${c.val}</div>` +
              `</div>`
          )
          .join('');
        gridEl.style.display = 'grid';
      } else {
        gridEl.style.display = 'none';
        gridEl.innerHTML = '';
      }
    }
  }

  window.onFlowRunSelected = function (selectedRun) {
    if (!lastDebugTask) return;
    renderMetricsGrid(lastDebugTask, selectedRun);
    if (selectedRun && typeof selectedRun.raw_logs === 'string' && selectedRun.raw_logs.trim()) {
      const tracePre = document.getElementById('debugTraceContent');
      const structuredEl = document.getElementById('debugTraceStructured');
      if (tracePre) tracePre.textContent = selectedRun.raw_logs;
      if (window.renderStructuredDebugLogs && structuredEl) {
        const activeFilter = document.querySelector('.debug-filter-btn.active')?.getAttribute('data-filter') || 'all';
        window.renderStructuredDebugLogs(selectedRun.raw_logs, structuredEl, activeFilter);
      }
    }
  };

  window.renderDebugBoardExtras = function (t) {
    if (!t) return;
    lastDebugTask = t;
    const flowEl = document.getElementById('debugFlowGraph');
    const flowDetailEl = document.getElementById('debugFlowDetail');
    if (window.renderExecutionFlowGraph && flowEl) {
      window.renderExecutionFlowGraph(t.execution_flow, flowEl, flowDetailEl);
    }
    const tokens = t.token_usage || {};
    const preview = t.coder_preview || {};
    const metrics = preview.eval_metrics || null;
    const mergeCheck = preview.merge_check || null;
    const totalTok = Number(tokens.total_tokens || 0);
    const s2Runs = (t.execution_flow && Array.isArray(t.execution_flow.stage2_runs)) ? t.execution_flow.stage2_runs : [];
    const latestRun = s2Runs.length > 0 ? s2Runs[s2Runs.length - 1] : null;
    renderMetricsGrid(t, latestRun);

            const diagSection = document.getElementById('debugEngineDiagSection');
            const hasStage2Data = Boolean(
              metrics ||
              mergeCheck ||
              (preview.loop_count ?? 0) > 0 ||
              totalTok > 0 ||
              (t.retry_count || 0) > 0
            );
            if (diagSection) {
              diagSection.style.display = hasStage2Data ? 'block' : 'none';
            }

            const diagPanel = document.getElementById('debugEngineDiag');
            if (diagPanel) {
              diagPanel.textContent = JSON.stringify(
                {
                  retry_count: t.retry_count || 0,
                  token_usage: tokens,
                  loop_count: preview.loop_count ?? 0,
                  is_draft_mr: preview.is_draft_mr ?? false,
                  eval_metrics: metrics || {},
                  merge_check: mergeCheck || {},
                  changed_files: preview.changed_files || [],
                  escalation_reason: preview.escalation_reason || '',
                },
                null,
                2
              );
            }
  };
});
