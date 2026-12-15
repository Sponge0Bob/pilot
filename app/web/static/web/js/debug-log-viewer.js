/**
 * debug-log-viewer.js - 白盒调试日志结构化渲染与筛选控制器
 */
(function () {
  function escapeHtml(str) {
    if (window.AbPilotCommon) return window.AbPilotCommon.escapeHtml(str);
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function classifyLine(line) {
    const t = line.trim();
    if (
      /沙箱安全拦截:|Traceback \(most recent call last\):|\[(?:ERROR|RECOVERY|MISSING|ENV_MISMATCH|WORKTREE_RISK|ENV GATE BLOCKED|STAGE 2: BLOCKED)\]|【物理探查结果:\s*不存在】|\[TestRunner\]\s*(?:测试失败|运行环境\/版本受阻)/.test(t) ||
      /^\[\d{2}:\d{2}:\d{2}\]\s*(?:\[ROUND\s+\d+\]\s*)?(?:拦截|失败|异常|超时)/.test(t) ||
      /^(?:NameError|OperationalError|ValueError|TypeError|RuntimeError|KeyError|AttributeError|ImportError|SyntaxError|TimeoutError|AssertionError|Error|FAILED):/.test(t)
    ) {
      return 'error';
    }
    if (/\[STAGE\s+\d|\[GATE\s+1\s+AUDIT\]|\[GATE\s+1\s+路径与环境核验清单\]|\[OK\]|\[DECISION\]|\[STAGE\s+2\s+TOKEN\s+USAGE\]|\[TOKEN\s+USAGE\]|\[FINALIZE\]|\[Planner\]|\[Reviewer\]|\[Reflector\]|\[TestRunner\]/i.test(t)) {
      return 'stage';
    }
    if (/\[Agent->Tool\]|\[Tool<-|->\s*CALL\s|<-\s*RESULT\s|\[(?:HOST_PATH|REPO_FILE|RUNTIME_ENV|HOST_ENV_DISCOVERY|PATH_REWRITE)\]/i.test(t)) {
      return 'tool';
    }
    if (/\[Agent思考\]/i.test(t)) {
      return 'thought';
    }
    return 'normal';
  }

  function formatRoundTitle(raw) {
    const t = String(raw || '').trim();
    if (t.startsWith('[AGENT INIT]')) {
      const m = t.match(/模型=([^\s|]+)/);
      return m ? `架构师评估 · ${m[1]}` : '架构师评估';
    }
    return t;
  }

  function splitRounds(rawText) {
    const lines = String(rawText || '').split('\n');
    const rounds = [];
    let current = { title: '执行日志', lines: [] };

    const headerRe = /(?:^|\s)(===\s*第\s*\d+\s*次(?:重试编码|重新编码)\s*===|第\s*\d+\s*轮[^\n]*|\[AGENT INIT\][^\n]*|\[ContextLoader\][^\n]*|\[RECOVERY\][^\n]*|\[Coder\]\s*第\s*\d+\/\d+\s*轮[^\n]*)/;
    for (const line of lines) {
      const m = line.match(headerRe);
      if (m && current.lines.length > 0) {
        rounds.push(current);
        current = { title: formatRoundTitle(m[1]), lines: [line] };
      } else {
        if (m && current.lines.length === 0) {
          current.title = formatRoundTitle(m[1]);
        }
        current.lines.push(line);
      }
    }
    if (current.lines.length > 0) {
      rounds.push(current);
    }
    return rounds;
  }

  window.renderStructuredDebugLogs = function (rawText, containerEl, filterMode) {
    if (!containerEl) return;
    const text = String(rawText || '').trim();
    if (!text) {
      containerEl.innerHTML =
        '<div class="debug-empty-note">（该任务暂无记录到执行追踪日志，可能是旧版历史任务或测试入库数据）</div>';
      return;
    }

    const mode = filterMode || 'all';
    const rounds = splitRounds(text);
    const htmlParts = [];

    rounds.forEach((round, idx) => {
      const filtered = round.lines.filter((line) => {
        if (!line.trim()) return mode === 'all';
        const kind = classifyLine(line);
        if (mode === 'stage') return kind === 'stage' || kind === 'error';
        if (mode === 'error') return kind === 'error';
        return true;
      });
      if (mode !== 'all' && filtered.length === 0) return;

      const isLatest = idx === rounds.length - 1;
      const errCount = round.lines.filter((l) => classifyLine(l) === 'error').length;
      const errBadge =
        errCount > 0 ? `<span class="debug-round-err">${errCount} 处异常</span>` : '';

      const linesHtml = filtered
        .map((line) => {
          const kind = classifyLine(line);
          return `<div class="debug-log-line debug-line-${kind}">${escapeHtml(line)}</div>`;
        })
        .join('');

      htmlParts.push(`
        <details class="debug-round-card" ${isLatest ? 'open' : ''}>
          <summary class="debug-round-summary">
            <span class="debug-round-title">#${idx + 1} ${escapeHtml(round.title)}</span>
            <span class="debug-round-meta">${filtered.length} 行 ${errBadge}</span>
          </summary>
          <div class="debug-round-body">${linesHtml || '<div class="debug-empty-note">无匹配日志</div>'}</div>
        </details>
      `);
    });

    containerEl.innerHTML =
      htmlParts.join('') || '<div class="debug-empty-note">当前筛选条件下无匹配日志</div>';
  };

  window.renderExecutionFlowGraph = function (flowData, graphEl, detailEl) {
    if (!graphEl) return;
    if (detailEl) {
      detailEl.style.display = 'none';
      detailEl.innerHTML = '';
    }
    if (!flowData || (!flowData.stage1 && !flowData.stage2)) {
      graphEl.innerHTML = '<div class="debug-empty-note">暂无流程图数据</div>';
      return;
    }

    const allNodes = [];
    const nodeMap = {};
    const stateLabel = {
      done: '通过',
      running: '执行中',
      warn: '回退/重试',
      failed: '失败/拦截',
      pending: '未执行',
    };

    const stage1Runs =
      Array.isArray(flowData.stage1_runs) && flowData.stage1_runs.length > 0
        ? flowData.stage1_runs
        : [{ run_index: 1, label: 'Run 1', nodes: flowData.stage1 || [] }];
    const stage2Runs =
      Array.isArray(flowData.stage2_runs) && flowData.stage2_runs.length > 0
        ? flowData.stage2_runs
        : [{ run_index: 1, label: 'Run 1', nodes: flowData.stage2 || [] }];
    const activeRunIdx = {
      stage1: stage1Runs.length - 1,
      stage2: stage2Runs.length - 1,
    };

    function buildRow(stageKey, title, runs, isStage2) {
      const curIdx = activeRunIdx[stageKey] || 0;
      const nodes = (runs[curIdx] && runs[curIdx].nodes) || [];
      const itemsHtml = nodes
        .map((node, i) => {
          allNodes.push(node);
          nodeMap[node.id] = node;
          const st = node.state || 'pending';
          const cntHtml =
            node.count && node.count > 1
              ? `<span class="flow-count-badge">×${node.count}</span>`
              : '';
          const arrow = i < nodes.length - 1 ? '<span class="flow-arrow">→</span>' : '';
          return (
            `<button type="button" class="flow-node flow-state-${st}" data-flow-node="${escapeHtml(node.id)}" title="${escapeHtml(node.summary || '')}">` +
            `<div class="flow-node-head"><span class="flow-dot"></span><span class="flow-node-title">${escapeHtml(node.title)}</span>${cntHtml}</div>` +
            `<div class="flow-node-sum">${escapeHtml(node.summary || '')}</div>` +
            `</button>${arrow}`
          );
        })
        .join('');

      let tabsHtml = '';
      if (runs.length > 1) {
        tabsHtml =
          '<div class="flow-run-tabs">' +
          runs
            .map(
              (r, idx) =>
                `<button type="button" class="flow-run-tab ${idx === curIdx ? 'active' : ''}" data-stage="${stageKey}" data-run-idx="${idx}">${escapeHtml(r.label || `Run ${idx + 1}`)}</button>`
            )
            .join('') +
          '</div>';
      }

      let loopHint = '';
      if (isStage2 && nodeMap.reflector && (nodeMap.reflector.count || 0) > 0) {
        loopHint = `<div class="flow-loop-note">↺ 已自动重试 ${nodeMap.reflector.count} 次</div>`;
      }
      return (
        `<div class="flow-stage-block">` +
        `<div class="flow-stage-head"><div class="flow-stage-label">${escapeHtml(title)}</div>${tabsHtml}</div>` +
        `<div class="flow-nodes-row">${itemsHtml}</div>` +
        `${loopHint}</div>`
      );
    }

    function renderAll() {
      allNodes.length = 0;
      Object.keys(nodeMap).forEach((k) => delete nodeMap[k]);
      if (detailEl) {
        detailEl.style.display = 'none';
        detailEl.innerHTML = '';
      }
      graphEl.innerHTML =
        buildRow('stage1', 'Stage 1', stage1Runs, false) +
        buildRow('stage2', 'Stage 2', stage2Runs, true);
    }

    function showNodeDetail(nodeId) {
      const node = nodeMap[nodeId];
      if (!node || !detailEl) return;
      graphEl.querySelectorAll('.flow-node').forEach((el) => {
        el.classList.toggle('active', el.getAttribute('data-flow-node') === nodeId);
      });
      const st = node.state || 'pending';
      const logsText = (node.logs || []).join('\n') || '暂无日志';
      detailEl.innerHTML =
        `<div class="flow-detail-head">` +
        `<span><b>${escapeHtml(node.title)}</b> · ${escapeHtml(stateLabel[st] || st)}</span>` +
        `<span style="display: inline-flex; align-items: center; gap: 10px;">` +
        `<span style="color: var(--text-muted); font-size: 11px;">${escapeHtml(node.summary || '')}</span>` +
        `<button type="button" class="btn-close-flow-detail" style="background:none;border:none;color:var(--text-light);cursor:pointer;font-size:13px;padding:0 2px;">✕</button>` +
        `</span>` +
        `</div>` +
        `<pre class="debug-console-pre" style="max-height: 180px;">${escapeHtml(logsText)}</pre>`;
      detailEl.style.display = 'block';
      const closeBtn = detailEl.querySelector('.btn-close-flow-detail');
      if (closeBtn) {
        closeBtn.onclick = function () {
          detailEl.style.display = 'none';
          graphEl.querySelectorAll('.flow-node').forEach((el) => el.classList.remove('active'));
        };
      }
    }

    graphEl.onclick = function (ev) {
      const tab = ev.target.closest('.flow-run-tab');
      if (tab) {
        const stageKey = tab.getAttribute('data-stage') || 'stage2';
        const idx = parseInt(tab.getAttribute('data-run-idx'), 10);
        const targetRuns = stageKey === 'stage1' ? stage1Runs : stage2Runs;
        if (!Number.isNaN(idx) && idx >= 0 && idx < targetRuns.length) {
          activeRunIdx[stageKey] = idx;
          renderAll();
        }
        return;
      }
      const btn = ev.target.closest('.flow-node');
      if (!btn) return;
      const nodeId = btn.getAttribute('data-flow-node');
      if (btn.classList.contains('active') && detailEl && detailEl.style.display !== 'none') {
        detailEl.style.display = 'none';
        btn.classList.remove('active');
        return;
      }
      showNodeDetail(nodeId);
    };

    renderAll();
  };
})();
