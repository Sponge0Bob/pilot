/**
 * tasks-page.js - 任务看板页面轮询、预览、驳回诊断与删除交互
 */
  document.addEventListener('DOMContentLoaded', function() {
    const getCsrfToken = () => (window.AbPilotCommon ? window.AbPilotCommon.getCsrfToken() : "");

    function renderPipelineTrack(stages) {
      let stagesHtml = '<div class="pipeline-track" title="CI/CD 流转进度">';
      stages.forEach((stg, idx) => {
        stagesHtml += `
          <div class="pipeline-step ${stg.state}" title="${stg.name}: ${stg.desc}">
            <span class="pipeline-step-dot"></span>
            <span>${stg.name}</span>
          </div>`;
        if (idx < stages.length - 1) {
          stagesHtml += '<span class="pipeline-divider">➔</span>';
        }
      });
      stagesHtml += '</div>';
      return stagesHtml;
    }

    function updateTaskIssueCell(tr, task) {
      if (!tr) return;
      const issueTd = tr.querySelector('td:nth-child(4)');
      if (!issueTd) return;
      if (task.gitlab_issue_url && task.gitlab_issue_iid) {
        issueTd.innerHTML = `
          <a href="${task.gitlab_issue_url}" target="_blank" rel="noopener noreferrer" style="color: var(--primary-color); font-family: var(--font-sans); font-size: 13px; font-weight: 700; text-decoration: underline; display: inline-flex; align-items: center; gap: 4px;">
            <span>Issue #${task.gitlab_issue_iid}</span>
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path>
              <polyline points="15 3 21 3 21 9"></polyline>
              <line x1="10" y1="14" x2="21" y2="3"></line>
            </svg>
          </a>`;
      } else if (task.status === 'CONFIRMING') {
        issueTd.innerHTML = `
          <button type="button" class="btn-preview-issue issue-confirm-tag" data-task-id="${task.id}" title="预览拟建 Issue 内容并确认立项">
            <span>● 待确认立项</span>
          </button>`;
      } else {
        issueTd.innerHTML = '<span style="color: var(--text-light); font-family: var(--font-sans); font-size: 12px;">未关联</span>';
      }
    }

    function syncTaskActionButtons(tr, task) {
      const actionWrap = tr ? tr.querySelector('td:last-child > div') : null;
      if (!actionWrap) return;
      const delBtn = actionWrap.querySelector('.btn-delete-task');

      const existingStartBtn = actionWrap.querySelector('.btn-start-task');
      if (task.status === 'QUEUED') {
        if (!existingStartBtn) {
          const startBtn = document.createElement('button');
          startBtn.type = 'button';
          startBtn.className = 'btn-start-task btn-main btn-sm';
          startBtn.setAttribute('data-task-id', task.id);
          startBtn.title = '创建隔离分支并启动 AI 编码';
          startBtn.style.cssText = 'padding: 5px 12px; font-size: 12px;';
          startBtn.textContent = '开始编码';
          actionWrap.insertBefore(startBtn, delBtn);
        }
      } else if (existingStartBtn) {
        existingStartBtn.remove();
      }

      const existingCancelBtn = actionWrap.querySelector('.btn-cancel-task');
      if (task.status === 'RUNNING' || task.status === 'TESTING') {
        if (!existingCancelBtn) {
          const cancelBtn = document.createElement('button');
          cancelBtn.type = 'button';
          cancelBtn.className = 'btn-cancel-task btn-action-danger';
          cancelBtn.setAttribute('data-task-id', task.id);
          cancelBtn.textContent = task.cancel_requested ? '中止中...' : '中止';
          cancelBtn.disabled = Boolean(task.cancel_requested);
          actionWrap.insertBefore(cancelBtn, delBtn);
        } else {
          existingCancelBtn.textContent = task.cancel_requested ? '中止中...' : '中止';
          existingCancelBtn.disabled = Boolean(task.cancel_requested);
        }
      } else if (existingCancelBtn) {
        existingCancelBtn.remove();
      }

      if (delBtn) {
        delBtn.setAttribute('data-task-status', task.status);
      }

      const existingMrLink = actionWrap.querySelector('.btn-mr-link');
      const safeMrUrl = (task.gitlab_mr_url && /^https?:\/\//i.test(task.gitlab_mr_url)) ? task.gitlab_mr_url : '';
      if (safeMrUrl) {
        if (!existingMrLink) {
          const mrLink = document.createElement('a');
          mrLink.href = safeMrUrl;
          mrLink.target = '_blank';
          mrLink.rel = 'noopener noreferrer';
          mrLink.className = 'btn-action-subtle btn-mr-link';
          mrLink.title = '打开 GitLab Merge Request';
          mrLink.style.cssText = 'color: #0e7490; border-color: #a5f3fc; background: var(--accent-light); font-weight: 700; text-decoration: none;';
          mrLink.textContent = `MR !${task.gitlab_mr_iid || ''} ↗`;
          actionWrap.insertBefore(mrLink, actionWrap.firstChild);
        } else {
          existingMrLink.href = safeMrUrl;
          existingMrLink.textContent = `MR !${task.gitlab_mr_iid || ''} ↗`;
        }
      } else if (existingMrLink) {
        existingMrLink.remove();
      }

      const existingRetryBtn = actionWrap.querySelector('.btn-retry-task');
      if (task.status === 'FAILED' || task.status === 'NEEDS_HUMAN' || task.status === 'SUCCESS') {
        const retryLabel = task.status === 'SUCCESS' ? '重新编码' : '重试编码';
        if (!existingRetryBtn) {
          const retryBtn = document.createElement('button');
          retryBtn.type = 'button';
          retryBtn.className = 'btn-retry-task btn-action-subtle';
          retryBtn.setAttribute('data-task-id', task.id);
          retryBtn.title = '保留原 Issue 并重新启动 Stage 2 编码';
          retryBtn.textContent = retryLabel;
          actionWrap.insertBefore(retryBtn, delBtn);
        } else {
          existingRetryBtn.textContent = retryLabel;
        }
      } else if (existingRetryBtn) {
        existingRetryBtn.remove();
      }
    }

    const STORAGE_KEY_PROJECT = 'abpilot_tasks_selected_project_id';
    const filterForm = document.getElementById('taskFilterForm');
    if (filterForm) {
      const urlParams = new URLSearchParams(window.location.search);
      const projectInput = filterForm.querySelector('input[name="project_id"]');

      function getValidOptionSet() {
        return new Set(
          Array.from(filterForm.querySelectorAll('.task-dropdown-item'))
            .map(el => el.getAttribute('data-value') || '')
            .filter(Boolean)
        );
      }

      if (urlParams.has('project_id')) {
        const curPid = (urlParams.get('project_id') || '').trim();
        try {
          if (curPid) {
            localStorage.setItem(STORAGE_KEY_PROJECT, curPid);
          } else {
            localStorage.removeItem(STORAGE_KEY_PROJECT);
          }
        } catch (_e) {}
      } else {
        try {
          const savedRaw = (localStorage.getItem(STORAGE_KEY_PROJECT) || '').trim();
          if (savedRaw) {
            const validSet = getValidOptionSet();
            const validIds = savedRaw.split(',').map(s => s.trim()).filter(id => validSet.has(id));
            if (validIds.length > 0) {
              urlParams.set('project_id', validIds.join(','));
              window.location.replace(`${window.location.pathname}?${urlParams.toString()}`);
              return;
            }
            localStorage.removeItem(STORAGE_KEY_PROJECT);
          }
        } catch (_e) {}
      }

      const dropdowns = filterForm.querySelectorAll('.task-dropdown');
      const initialVal = projectInput ? projectInput.value : '';

      function applyAndSubmit(val) {
        if (projectInput) {
          projectInput.value = val;
        }
        try {
          if (val) {
            localStorage.setItem(STORAGE_KEY_PROJECT, val);
          } else {
            localStorage.removeItem(STORAGE_KEY_PROJECT);
          }
        } catch (_e) {}
        filterForm.submit();
      }

      dropdowns.forEach(dd => {
        const trigger = dd.querySelector('.task-dropdown-trigger');
        const allItem = dd.querySelector('.task-dropdown-item[data-value=""]');
        const repoItems = Array.from(dd.querySelectorAll('.task-dropdown-item')).filter(
          el => (el.getAttribute('data-value') || '') !== ''
        );
        const applyBtn = dd.querySelector('.task-dropdown-apply');

        function syncSelectionState() {
          const selected = repoItems
            .filter(el => el.classList.contains('is-selected'))
            .map(el => el.getAttribute('data-value'));
          if (allItem) {
            allItem.classList.toggle('is-selected', selected.length === 0);
          }
          if (projectInput) {
            projectInput.value = selected.join(',');
          }
          return selected;
        }

        if (trigger) {
          trigger.addEventListener('click', (e) => {
            e.stopPropagation();
            const isOpen = dd.classList.contains('open');
            dropdowns.forEach(other => other.classList.remove('open'));
            if (!isOpen) dd.classList.add('open');
          });
        }

        const menu = dd.querySelector('.task-dropdown-menu');
        if (menu) {
          menu.addEventListener('click', (e) => e.stopPropagation());
        }

        if (allItem) {
          allItem.addEventListener('click', () => applyAndSubmit(''));
        }

        repoItems.forEach(item => {
          item.addEventListener('click', () => {
            item.classList.toggle('is-selected');
            syncSelectionState();
          });
        });

        if (applyBtn) {
          applyBtn.addEventListener('click', () => {
            const selected = syncSelectionState();
            applyAndSubmit(selected.join(','));
          });
        }
      });

      function closeAndApplyIfChanged() {
        let hadOpen = false;
        dropdowns.forEach(dd => {
          if (dd.classList.contains('open')) {
            hadOpen = true;
            dd.classList.remove('open');
          }
        });
        if (hadOpen && projectInput && projectInput.value !== initialVal) {
          applyAndSubmit(projectInput.value);
        }
      }

      document.addEventListener('click', closeAndApplyIfChanged);
      document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
          closeAndApplyIfChanged();
        }
      });
    }

    // 1. 展开/收起拦截诊断 + 预览立项 + 删除任务
    document.addEventListener('click', function(e) {
      const toggleBtn = e.target.closest('.btn-toggle-diag');
      if (toggleBtn) {
        const taskId = toggleBtn.getAttribute('data-task-id');
        const drawer = document.getElementById('diag-drawer-' + taskId);
        if (drawer) {
          const isAct = drawer.classList.contains('active');
          drawer.classList.toggle('active');
          toggleBtn.textContent = isAct ? '原因 ▼' : '收起 ▲';
        }
        return;
      }

      const previewBtn = e.target.closest('.btn-preview-issue');
      if (previewBtn) {
        const taskId = previewBtn.getAttribute('data-task-id');
        openIssuePreviewModal(taskId);
        return;
      }

      // 2. 删除单条任务记录（确认模态框）
      const deleteBtn = e.target.closest('.btn-delete-task');
      if (deleteBtn) {
        const taskId = deleteBtn.getAttribute('data-task-id');
        const taskTitle = deleteBtn.getAttribute('data-task-title') || '该任务';
        openDeleteConfirmModal(taskId, taskTitle, deleteBtn);
        return;
      }

      // 4. 查看 AI 全链路调试日志
      const debugBtn = e.target.closest('.btn-debug-log');
      if (debugBtn) {
        const taskId = debugBtn.getAttribute('data-task-id');
        openDebugModalForTask(taskId);
      }
    });

    let activeDebugTaskId = null;
    let debugPollTimer = null;
    let summarizingTaskId = null;
    let lastRenderedLogs = null;

    function stopDebugPolling() {
      if (debugPollTimer) {
        clearInterval(debugPollTimer);
        debugPollTimer = null;
      }
    }

    function closeDebugModal() {
      stopDebugPolling();
      activeDebugTaskId = null;
      lastRenderedLogs = null;
      const modal = document.getElementById('debugLogModal');
      if (modal) modal.classList.remove('active');
    }

    function formatHeartbeat(lp) {
      if (!lp) return '';
      if (!lp.is_active) return '已结束';
      if (lp.is_stalled) {
        const mins = Math.floor((lp.seconds_since_update || 0) / 60);
        return `已 ${mins} 分钟无新日志`;
      }
      const aiAge = lp.ai_summary_age_seconds;
      if (aiAge !== null && aiAge !== undefined) {
        if (aiAge < 60) return '巡检: 刚刚';
        return `巡检: ${Math.floor(aiAge / 60)} 分钟前`;
      }
      const sec = lp.seconds_since_update;
      if (sec === null || sec === undefined) return '运行中';
      if (sec < 5) return '日志: 刚刚更新';
      if (sec < 60) return `日志: ${sec} 秒前更新`;
      return `日志: ${Math.floor(sec / 60)} 分钟前更新`;
    }

    function renderLiveProgress(lp) {
      const wrap = document.getElementById('debugLiveProgress');
      if (!wrap) return;
      if (!lp) {
        wrap.style.display = 'none';
        return;
      }
      wrap.style.display = 'flex';
      const stageEl = document.getElementById('debugLiveStage');
      const hbEl = document.getElementById('debugLiveHeartbeat');
      const sumEl = document.getElementById('debugLiveSummary');
      const actEl = document.getElementById('debugLiveActions');

      if (stageEl) stageEl.textContent = lp.current_stage || '';
      if (hbEl) {
        hbEl.textContent = formatHeartbeat(lp);
        hbEl.classList.toggle('is-stalled', Boolean(lp.is_stalled));
      }
      if (sumEl) {
        sumEl.textContent = lp.ai_summary || lp.headline || '';
      }
      if (actEl) {
        const actions = lp.ai_summary ? [] : (Array.isArray(lp.recent_actions) ? lp.recent_actions : []);
        actEl.innerHTML = actions.map((a) => `<li>${escapeHtml(a)}</li>`).join('');
        actEl.style.display = actions.length > 0 ? 'flex' : 'none';
      }
    }

    function triggerAiSummary(taskId) {
      if (!taskId || summarizingTaskId === taskId) return;
      summarizingTaskId = taskId;
      fetch(`/api/tasks/${taskId}/summarize/`, {
        method: 'POST',
        headers: {
          'X-CSRFToken': getCsrfToken(),
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ force: false }),
      })
        .then((res) => res.json())
        .then((data) => {
          if (data.status === 'ok' && activeDebugTaskId === taskId && data.live_progress) {
            renderLiveProgress(data.live_progress);
          }
        })
        .catch(() => {})
        .finally(() => {
          if (summarizingTaskId === taskId) summarizingTaskId = null;
        });
    }

    function applyDebugTaskData(t, openModal) {
      const modal = document.getElementById('debugLogModal');
      if (!modal) return;
      document.getElementById('debugLogTitle').textContent = t.title;
      document.getElementById('debugLogMeta').innerHTML = `
        <span>任务ID: <b>${escapeHtml(t.id)}</b></span>
        <span>状态: <b>${escapeHtml(t.status_display)}</b></span>`;

      renderLiveProgress(t.live_progress);

      // 仅首次打开弹窗时渲染流程图与日志区；后台轮询只刷新顶部「当前进展」，不打断下方阅读、滚动与选中的 Run
      if (openModal) {
        const rawLogs = (t.execution_logs && t.execution_logs.trim()) ? t.execution_logs : '';
        lastRenderedLogs = rawLogs;
        const tracePre = document.getElementById('debugTraceContent');
        tracePre.textContent = rawLogs || '（该任务暂无记录到执行追踪日志，可能是旧版历史任务或测试入库数据）';
        const structuredEl = document.getElementById('debugTraceStructured');
        if (window.renderStructuredDebugLogs && structuredEl) {
          const activeFilter = document.querySelector('.debug-filter-btn.active')?.getAttribute('data-filter') || 'all';
          window.renderStructuredDebugLogs(rawLogs, structuredEl, activeFilter);
        }

        document.getElementById('debugEvalJson').textContent =
          JSON.stringify(t.evaluation_result || {}, null, 2);

        if (window.renderDebugBoardExtras) {
          window.renderDebugBoardExtras(t);
        }

        modal.classList.add('active');
      }

      const lp = t.live_progress || {};
      if (lp.ai_summary_due) {
        triggerAiSummary(String(t.id));
      }
      if (lp.is_active && modal.classList.contains('active')) {
        if (!debugPollTimer) {
          debugPollTimer = setInterval(() => {
            if (!activeDebugTaskId || !modal.classList.contains('active')) {
              stopDebugPolling();
              return;
            }
            fetch(`/api/tasks/${activeDebugTaskId}/detail/`)
              .then((r) => r.json())
              .then((d) => {
                if (d.status === 'ok' && d.task && activeDebugTaskId === String(d.task.id)) {
                  applyDebugTaskData(d.task, false);
                }
              })
              .catch(() => {});
          }, 3000);
        }
      } else {
        stopDebugPolling();
      }
    }

    function openDebugModalForTask(taskId) {
      stopDebugPolling();
      activeDebugTaskId = String(taskId);
      lastRenderedLogs = null;
      const modal = document.getElementById('debugLogModal');
      if (modal) {
        document.getElementById('debugLogTitle').textContent = '加载中...';
        document.getElementById('debugLogMeta').innerHTML = '';
        const structuredEl = document.getElementById('debugTraceStructured');
        if (structuredEl) structuredEl.innerHTML = '<div class="debug-empty-note">正在加载日志...</div>';
        modal.classList.add('active');
      }
      fetch(`/api/tasks/${taskId}/detail/`)
        .then((res) => res.json())
        .then((data) => {
          if (data.status === 'ok' && data.task && activeDebugTaskId === String(taskId)) {
            applyDebugTaskData(data.task, true);
          } else if (data.status !== 'ok' && activeDebugTaskId === String(taskId)) {
            document.getElementById('debugLogTitle').textContent = '加载失败';
            const structuredEl = document.getElementById('debugTraceStructured');
            if (structuredEl) {
              structuredEl.innerHTML = `<div class="debug-empty-note" style="color: var(--rose);">${escapeHtml(data.message || '无法获取任务调试详情')}</div>`;
            }
          }
        })
        .catch(() => {
          if (activeDebugTaskId !== String(taskId)) return;
          document.getElementById('debugLogTitle').textContent = '加载失败';
          const structuredEl = document.getElementById('debugTraceStructured');
          if (structuredEl) {
            structuredEl.innerHTML = '<div class="debug-empty-note" style="color: var(--rose);">网络异常，获取调试日志失败，请稍后重试</div>';
          }
        });
    }

    // 删除任务确认模态框控制
    const deleteModal = document.getElementById('deleteConfirmModal');
    const deleteTitleEl = document.getElementById('deleteModalTaskTitle');
    const deleteErrorEl = document.getElementById('deleteModalError');
    const confirmDeleteBtn = document.getElementById('btnConfirmDeleteTask');
    const cancelDeleteBtn = document.getElementById('btnCancelDeleteTask');
    const deleteCleanupOption = document.getElementById('deleteCleanupOption');
    const deleteCleanupCheckbox = document.getElementById('deleteCleanupCheckbox');
    let pendingDeleteTask = null;
    let isDeletingTask = false;

    function openDeleteConfirmModal(taskId, taskTitle, triggerBtn) {
      if (!deleteModal) return;
      const taskStatus = triggerBtn ? (triggerBtn.getAttribute('data-task-status') || '') : '';
      pendingDeleteTask = { taskId, triggerBtn, taskStatus };
      isDeletingTask = false;
      deleteTitleEl.textContent = taskTitle;
      deleteErrorEl.textContent = '';
      deleteErrorEl.classList.remove('active');
      if (deleteCleanupOption && deleteCleanupCheckbox) {
        if (taskStatus === 'SUCCESS') {
          deleteCleanupOption.style.display = 'flex';
          deleteCleanupCheckbox.checked = true;
        } else {
          deleteCleanupOption.style.display = 'none';
        }
      }
      confirmDeleteBtn.disabled = false;
      confirmDeleteBtn.textContent = '确认删除';
      cancelDeleteBtn.disabled = false;
      deleteModal.classList.add('active');
    }

    function closeDeleteConfirmModal() {
      if (!deleteModal || isDeletingTask) return;
      deleteModal.classList.remove('active');
      pendingDeleteTask = null;
    }

    if (cancelDeleteBtn) {
      cancelDeleteBtn.addEventListener('click', closeDeleteConfirmModal);
    }
    if (deleteModal) {
      deleteModal.addEventListener('click', (e) => {
        if (e.target === deleteModal) closeDeleteConfirmModal();
      });
    }
    // Issue 预览与确认立项模态框控制
    const previewModal = document.getElementById('issuePreviewModal');
    const previewTitleEl = document.getElementById('previewIssueTitle');
    const previewMetaEl = document.getElementById('previewIssueMeta');
    const previewArchitectBox = document.getElementById('previewIssueArchitect');
    const previewMarkdownEl = document.getElementById('previewIssueMarkdown');
    const previewErrorEl = document.getElementById('previewIssueError');
    const previewHintEl = document.getElementById('previewIssueHint');
    const closePreviewBtn = document.getElementById('btnCloseIssuePreview');
    const cancelPreviewBtn = document.getElementById('btnCancelIssuePreview');
    const confirmPreviewBtn = document.getElementById('btnConfirmIssueCreate');
    let pendingConfirmTaskId = null;
    let isConfirmingIssue = false;

    const escapeHtml = (text) => (window.AbPilotCommon ? window.AbPilotCommon.escapeHtml(text) : String(text || ""));

    function closeIssuePreviewModal() {
      if (!previewModal || isConfirmingIssue) return;
      previewModal.classList.remove('active');
      pendingConfirmTaskId = null;
    }

    function openIssuePreviewModal(taskId) {
      if (!previewModal) return;
      pendingConfirmTaskId = taskId;
      isConfirmingIssue = false;
      previewErrorEl.textContent = '';
      previewErrorEl.classList.remove('active');
      previewTitleEl.textContent = '正在加载拟建 Issue 预览...';
      previewMetaEl.innerHTML = '';
      previewArchitectBox.style.display = 'none';
      previewArchitectBox.innerHTML = '';
      previewMarkdownEl.innerHTML = '<div style="color: var(--text-muted); font-size: 13px;">加载中...</div>';
      confirmPreviewBtn.style.display = 'none';
      if (previewHintEl) previewHintEl.style.display = 'none';
      confirmPreviewBtn.disabled = false;
      confirmPreviewBtn.textContent = '确认立项';
      previewModal.classList.add('active');

      fetch(`/api/tasks/${taskId}/detail/`)
        .then(res => res.json())
        .then(data => {
          if (data.status !== 'ok' || !data.task) {
            previewErrorEl.textContent = data.message || '加载任务详情失败';
            previewErrorEl.classList.add('active');
            return;
          }
          const t = data.task;
          const evalRes = t.evaluation_result || {};
          const preview = evalRes.issue_preview || {};
          const decision = evalRes.decision || {};

          previewTitleEl.textContent = preview.title || t.title;
          const labels = Array.isArray(preview.labels) && preview.labels.length > 0 ? preview.labels : (t.labels || []);
          const labelsHtml = labels.map(l => `<span class="task-label-badge" style="background: var(--bg-white); color: var(--primary-color); border-color: var(--border-strong);">${escapeHtml(l)}</span>`).join('');
          previewMetaEl.innerHTML = `
            <span>仓库: <b>${escapeHtml(t.project_name)}</b></span>
            <span>分支: <b>${escapeHtml(t.base_branch)}</b></span>
            <span>状态: <b>${escapeHtml(t.status_display)}</b></span>
            ${labelsHtml ? `<span style="display:inline-flex; gap:4px; flex-wrap:wrap;">${labelsHtml}</span>` : ''}`;

          const files = Array.isArray(decision.impacted_files) ? decision.impacted_files : [];
          const notes = (decision.architect_notes || '').trim();
          if (files.length > 0 || notes) {
            let archHtml = '<div style="font-size: 12px; font-weight: 700; color: var(--primary-color); margin-bottom: 6px;">架构师走查摘要</div>';
            if (files.length > 0) {
              archHtml += `<div style="display:flex; flex-wrap:wrap; gap:6px; margin-bottom:${notes ? '8px' : '0'};">` +
                files.map(f => `<span class="issue-preview-file-chip">${escapeHtml(f)}</span>`).join('') +
                '</div>';
            }
            if (notes) {
              archHtml += `<div style="font-size: 12px; color: var(--text-muted); line-height: 1.55;">${escapeHtml(notes)}</div>`;
            }
            previewArchitectBox.innerHTML = archHtml;
            previewArchitectBox.style.display = 'block';
          }

          const mdText = preview.description || t.task_markdown || '';
          if (typeof marked !== 'undefined') {
            previewMarkdownEl.innerHTML = marked.parse(mdText);
          } else {
            previewMarkdownEl.innerHTML = `<pre>${escapeHtml(mdText)}</pre>`;
          }

          if (t.status === 'CONFIRMING') {
            confirmPreviewBtn.style.display = 'inline-flex';
            if (previewHintEl) previewHintEl.style.display = 'inline';
          }
        })
        .catch(err => {
          console.error('加载 Issue 预览失败:', err);
          previewErrorEl.textContent = '网络异常，无法加载 Issue 预览。';
          previewErrorEl.classList.add('active');
        });
    }

    if (closePreviewBtn) closePreviewBtn.addEventListener('click', closeIssuePreviewModal);
    if (cancelPreviewBtn) cancelPreviewBtn.addEventListener('click', closeIssuePreviewModal);
    if (previewModal) {
      previewModal.addEventListener('click', (e) => {
        if (e.target === previewModal) closeIssuePreviewModal();
      });
    }
    if (confirmPreviewBtn) {
      confirmPreviewBtn.addEventListener('click', () => {
        if (!pendingConfirmTaskId || isConfirmingIssue) return;
        const taskId = pendingConfirmTaskId;
        isConfirmingIssue = true;
        confirmPreviewBtn.disabled = true;
        cancelPreviewBtn.disabled = true;
        confirmPreviewBtn.textContent = '正在创建 Issue...';
        previewErrorEl.classList.remove('active');

        fetch(`/api/tasks/${taskId}/confirm/`, {
          method: 'POST',
          headers: {
            'X-CSRFToken': getCsrfToken(),
            'Content-Type': 'application/json'
          }
        })
          .then(res => res.json().then(data => ({ ok: res.ok, data })))
          .then(({ ok, data }) => {
            if (ok && data.status === 'ok' && data.task) {
              const updated = data.task;
              const flowContainer = document.getElementById('task-flow-' + taskId);
              if (flowContainer) {
                flowContainer.innerHTML = renderPipelineTrack(updated.stages || []);
                const tr = flowContainer.closest('tr');
                updateTaskIssueCell(tr, updated);
                syncTaskActionButtons(tr, updated);
              }
              isConfirmingIssue = false;
              confirmPreviewBtn.disabled = false;
              cancelPreviewBtn.disabled = false;
              confirmPreviewBtn.textContent = '确认立项';
              closeIssuePreviewModal();
            } else {
              previewErrorEl.textContent = data.message || '创建 GitLab Issue 失败，请稍后重试。';
              previewErrorEl.classList.add('active');
              isConfirmingIssue = false;
              confirmPreviewBtn.disabled = false;
              cancelPreviewBtn.disabled = false;
              confirmPreviewBtn.textContent = '确认立项';
            }
          })
          .catch(err => {
            console.error('确认创建 Issue 失败:', err);
            previewErrorEl.textContent = '网络异常，创建 GitLab Issue 失败。';
            previewErrorEl.classList.add('active');
            isConfirmingIssue = false;
            confirmPreviewBtn.disabled = false;
            cancelPreviewBtn.disabled = false;
            confirmPreviewBtn.textContent = '确认立项';
          });
      });
    }

    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      if (deleteModal && deleteModal.classList.contains('active')) {
        closeDeleteConfirmModal();
      } else if (previewModal && previewModal.classList.contains('active')) {
        closeIssuePreviewModal();
      } else {
        const debugModal = document.getElementById('debugLogModal');
        if (debugModal && debugModal.classList.contains('active')) {
          closeDebugModal();
        }
      }
    });

    if (confirmDeleteBtn) {
      confirmDeleteBtn.addEventListener('click', () => {
        if (!pendingDeleteTask || isDeletingTask) return;
        const { taskId, triggerBtn, taskStatus } = pendingDeleteTask;
        const cleanupRemote = taskStatus === 'SUCCESS'
          ? Boolean(deleteCleanupCheckbox && deleteCleanupCheckbox.checked)
          : true;

        isDeletingTask = true;
        confirmDeleteBtn.disabled = true;
        cancelDeleteBtn.disabled = true;
        confirmDeleteBtn.textContent = '删除中...';
        deleteErrorEl.classList.remove('active');

        fetch(`/api/tasks/${taskId}/delete/`, {
          method: 'POST',
          headers: {
            'X-CSRFToken': getCsrfToken(),
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({ cleanup_remote: cleanupRemote })
        })
          .then(res => res.json().then(data => ({ ok: res.ok, data })))
          .then(({ ok, data }) => {
            if (ok && (data.status === 'success' || data.status === 'ok')) {
              const row = document.getElementById('task-row-' + taskId) || (triggerBtn ? triggerBtn.closest('tr') : null);
              if (row) row.remove();
              const tbody = document.getElementById('tasksTableBody');
              const remaining = tbody ? tbody.querySelectorAll('tr[id^="task-row-"]').length : 0;
              const countEl = document.getElementById('tasksTotalNumber');
              if (countEl) countEl.textContent = remaining;
              isDeletingTask = false;
              closeDeleteConfirmModal();
              if (remaining === 0) {
                window.location.reload();
              }
            } else {
              deleteErrorEl.textContent = data.message || '删除任务失败，请稍后重试。';
              deleteErrorEl.classList.add('active');
              isDeletingTask = false;
              confirmDeleteBtn.disabled = false;
              cancelDeleteBtn.disabled = false;
              confirmDeleteBtn.textContent = '确认删除';
            }
          })
          .catch(err => {
            console.error('删除任务失败:', err);
            deleteErrorEl.textContent = '网络异常，删除任务失败，请检查网络连接。';
            deleteErrorEl.classList.add('active');
            isDeletingTask = false;
            confirmDeleteBtn.disabled = false;
            cancelDeleteBtn.disabled = false;
            confirmDeleteBtn.textContent = '确认删除';
          });
      });
    }

    // 3. 动态轮询处于运行中的流水线任务 (3 秒轮询)
    function pollActiveTasks() {
      const activeRows = document.querySelectorAll('.pipeline-step.running');
      if (activeRows.length === 0) return; // 无活跃任务则不发起轮询

      // 透传当前页面筛选参数（project_id / status），避免轮询覆盖用户筛选结果
      fetch('/api/tasks/poll/' + window.location.search)
        .then(res => res.json())
        .then(data => {
          if (data.status === 'ok' && data.tasks) {
            let hasRunning = false;
            data.tasks.forEach(task => {
              const flowContainer = document.getElementById('task-flow-' + task.id);
              if (!flowContainer) return;

              // 检查该任务是否仍在流转
              if (task.status === 'EVALUATING' || task.status === 'RUNNING' || task.status === 'TESTING' || task.status === 'PENDING') {
                hasRunning = true;
              }

              // 更新节点条
              const stagesHtml = renderPipelineTrack(task.stages);

              let diagBtnHtml = '';
              if ((task.status === 'REJECTED' || task.status === 'FAILED') && task.error_message) {
                diagBtnHtml = `
                  <button type="button" class="btn-toggle-diag" data-task-id="${task.id}" style="font-size: 11px; color: var(--rose); font-family: var(--font-sans); font-weight: 700; text-decoration: underline; background: none; border: none; cursor: pointer; white-space: nowrap;">
                    原因 ▼
                  </button>`;
              }

              flowContainer.innerHTML = stagesHtml + diagBtnHtml;

              // 如果已驳回，动态就绪抽屉内容，确保点击「查看拦截原因」立即滑出
              if ((task.status === 'REJECTED' || task.status === 'FAILED') && task.error_message) {
                let drawer = document.getElementById('diag-drawer-' + task.id);
                if (!drawer) {
                  drawer = document.createElement('div');
                  drawer.id = 'diag-drawer-' + task.id;
                  drawer.className = 'rejection-drawer';
                  flowContainer.parentElement.appendChild(drawer);
                }
                drawer.innerHTML = `
                  <div class="rejection-title">
                    <span>准入拦截诊断报告</span>
                  </div>
                  <div class="rejection-body">${task.error_message}</div>`;
              }

              // 动态同步 GitLab Issue 列与操作列按钮（支持 CONFIRMING 预览立项 / REJECTED 重提）
              const tr = flowContainer.closest('tr');
              updateTaskIssueCell(tr, task);
              syncTaskActionButtons(tr, task);
            });

            if (hasRunning) {
              setTimeout(pollActiveTasks, 3000);
            }
          }
        })
        .catch(err => console.error('轮询流转状态失败:', err));
    }

    // 模态框关闭
    const debugModalEl = document.getElementById('debugLogModal');
    if (debugModalEl) {
      debugModalEl.addEventListener('click', (e) => {
        if (e.target === debugModalEl) closeDebugModal();
      });
    }
    const debugCloseBtn = document.getElementById('btnCloseDebugLog');
    if (debugCloseBtn) {
      debugCloseBtn.addEventListener('click', closeDebugModal);
    }
    const debugFooterCloseBtn = document.getElementById('btnFooterCloseDebugLog');
    if (debugFooterCloseBtn) {
      debugFooterCloseBtn.addEventListener('click', closeDebugModal);
    }

    // 同步 GitLab 官方标签颜色
    const getContrastText = (hexColor) => (window.AbPilotCommon ? window.AbPilotCommon.getContrastText(hexColor) : "#ffffff");

    function hydrateTaskLabelColors() {
      const badges = Array.from(document.querySelectorAll('.task-label-badge[data-project-id]'));
      if (badges.length === 0) return;
      const projectIds = [...new Set(badges.map(b => b.getAttribute('data-project-id')).filter(Boolean))];
      projectIds.forEach(pid => {
        fetch(`/api/projects/${pid}/labels/`)
          .then(res => res.json())
          .then(data => {
            if (data.status !== 'ok' || !Array.isArray(data.labels)) return;
            const colorMap = {};
            data.labels.forEach(l => {
              if (l.name && l.color) colorMap[l.name] = l.color;
            });
            badges
              .filter(b => b.getAttribute('data-project-id') === pid)
              .forEach(b => {
                const name = b.getAttribute('data-label-name');
                const hex = colorMap[name];
                if (hex) {
                  b.style.backgroundColor = hex;
                  b.style.borderColor = hex;
                  b.style.color = getContrastText(hex);
                }
              });
          })
          .catch(() => {});
      });
    }

    hydrateTaskLabelColors();

    // 启动初始轮询
    setTimeout(pollActiveTasks, 2500);
  });
