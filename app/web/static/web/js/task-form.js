/**
 * task-form.js - 研发任务书提单与流水线流转核心模块 (ab-pilot 设计系统)
 * 职责：
 * 1. 4 大必备章节纯 Markdown 强核验与 Conventional Commits 规范校验
 * 2. 离线实时 Markdown 渲染
 * 3. 联动 GitLab 动态加载项目预设官方标签 (Project Labels)
 * 4. 调用后台 API 自动在 GitLab 创建 Issue 并弹窗引导流转
 */

(function() {
    // 4 大必备章节关键词（纯字符串包含核验，Markdown Only 铁律）
    const mandatoryKeywords = [
        '需求背景与目标',
        '技术方案与思路',
        '测试运行与验证路径',
        '验收标准'
    ];

    // 标准任务书模版内容（供下载：自带一级标题小彩蛋，导入时自动提取至上方标题框）
    const standardTemplate = `# 需求任务书：[feat] 简要描述本次需求目标 (例如：为数据解析模块增加格式校验)

## 一、需求背景与目标
- 【业务背景】：说明为什么要改动此逻辑或遇到了什么缺陷
- 【改造目标】：明确期望达成的业务指标或交付效果

## 二、技术方案与思路
- 【语言与核心依赖】：例如使用 Python 3.12，Django 6.1 等
- 【架构与实现设计】：说明修改方案，注意边界与向后兼容性

## 三、测试运行与验证路径
- 【测试输入/数据路径】：例如 tests/fixtures/sample.json 或 data/input.txt
- 【执行运行命令】：例如 pytest tests/
- 【预期输出结果】：说明通过判据与输出校验

## 四、验收标准
<!-- 同步作为 GitLab Issue 验收勾选项 -->
- [ ] 代码通过工程自带自动化测试，无语法/运行时异常
- [ ] 按照验证路径执行后输出符合预期
- [ ] 自动由机器人账号发起 Merge Request 关联本 Issue`;

    // DOM 元素引用
    const repoSelect = document.getElementById('repoSelect');
    const branchSelect = document.getElementById('branchSelect') || document.querySelector('select[name="branch"]');
    const btnDownload = document.getElementById('btnDownloadTemplate');
    const btnUpload = document.getElementById('btnUploadMd');
    const fileInput = document.getElementById('mdFileInput');
    const textarea = document.getElementById('planTextarea');
    const titleInput = document.getElementById('taskTitleInput') || document.querySelector('input[name="title"]');
    const titleValidationHint = document.getElementById('titleValidationHint');
    const previewContent = document.getElementById('planPreview');
    const valBadge = document.getElementById('valBadge');
    const planBlockNotice = document.getElementById('submitHint');
    const btnSubmit = document.getElementById('btnSubmitTask');
    const selectedLabelsInput = document.getElementById('selectedLabels');
    const projectLabelsContainer = document.getElementById('projectLabelsContainer');

    if (!textarea || !btnSubmit) return;

    const FORM_PREFS_KEY = 'abpilot_form_prefs';
    function readFormPrefs() {
        try {
            return JSON.parse(localStorage.getItem(FORM_PREFS_KEY) || '{}') || {};
        } catch (_e) {
            return {};
        }
    }
    function writeFormPrefs(updater) {
        try {
            const prefs = readFormPrefs();
            updater(prefs);
            localStorage.setItem(FORM_PREFS_KEY, JSON.stringify(prefs));
        } catch (_e) {}
    }

    // 获取 CSRF Token（复用 common.js）
    function getCsrfToken() {
        return window.AbPilotCommon ? window.AbPilotCommon.getCsrfToken() : '';
    }

    // 1. 标签交互（严禁用户手打自定义标签，只允许选择 GitLab 项目预设标签）
    let currentParentTaskId = null;
    let pendingResubmitLabels = null;
    let pendingResubmitBranch = null;

    // 提前恢复由看板「修改重提」带回的任务状态（仓库、分支、标签、标题、正文）
    try {
        const cachedRaw = sessionStorage.getItem('abpilot_resubmit_task');
        if (cachedRaw) {
            const cachedTask = JSON.parse(cachedRaw);
            sessionStorage.removeItem('abpilot_resubmit_task');
            currentParentTaskId = cachedTask.id || null;
            if (cachedTask.project_id && repoSelect) {
                const targetPid = String(cachedTask.project_id);
                if (Array.from(repoSelect.options).some(opt => opt.value === targetPid)) {
                    repoSelect.value = targetPid;
                }
            }
            if (cachedTask.base_branch) {
                pendingResubmitBranch = cachedTask.base_branch;
            }
            if (Array.isArray(cachedTask.labels) && cachedTask.labels.length > 0) {
                pendingResubmitLabels = cachedTask.labels.map(String);
            }
            if (cachedTask.title && titleInput) {
                titleInput.value = cachedTask.title;
            }
            if (cachedTask.task_markdown && textarea) {
                textarea.value = cachedTask.task_markdown;
            }
        }
    } catch (e) {
        console.warn('恢复暂存任务书失败:', e);
    }

    // 若无重提覆盖，从 localStorage 恢复上次选中的仓库、分支与标签
    if (!currentParentTaskId) {
        const prefs = readFormPrefs();
        if (prefs.projectId && repoSelect) {
            const savedPid = String(prefs.projectId);
            if (Array.from(repoSelect.options).some(opt => opt.value === savedPid)) {
                repoSelect.value = savedPid;
            }
        }
        const activePid = repoSelect ? repoSelect.value : '';
        if (activePid && prefs.branches && prefs.branches[activePid] && !pendingResubmitBranch) {
            pendingResubmitBranch = prefs.branches[activePid];
        }
        if (activePid && prefs.labels && Array.isArray(prefs.labels[activePid]) && !pendingResubmitLabels) {
            pendingResubmitLabels = prefs.labels[activePid].map(String);
        }
    }

    function applyChipVisual(chip, isActive) {
        const labelName = chip.getAttribute('data-label');
        const customColor = chip.getAttribute('data-color') || '#06b6d4';
        chip.classList.toggle('active', isActive);

        if (isActive) {
            chip.style.background = customColor;
            chip.style.color = '#ffffff';
            chip.style.borderColor = customColor;
            chip.style.boxShadow = `0 0 12px ${customColor}88`;
            chip.textContent = '✓ ' + labelName;
        } else {
            chip.style.background = 'rgba(255, 255, 255, 0.04)';
            chip.style.color = customColor;
            chip.style.borderColor = 'var(--border-subtle)';
            chip.style.boxShadow = 'none';
            chip.textContent = '+ ' + labelName;
        }
    }

    function syncSelectedLabels() {
        if (!selectedLabelsInput) return;
        const activeChips = document.querySelectorAll('.label-chip.active');
        const labels = Array.from(activeChips).map(c => c.getAttribute('data-label'));
        selectedLabelsInput.value = JSON.stringify(labels);
        const pid = repoSelect ? repoSelect.value : '';
        if (pid) {
            writeFormPrefs(prefs => {
                prefs.labels = prefs.labels || {};
                prefs.labels[pid] = labels;
            });
        }
        runStrictValidation();
    }

    // 全局委托监听 label-chip 点击切换
    document.addEventListener('click', (e) => {
        const chip = e.target.closest('.label-chip');
        if (!chip) return;
        applyChipVisual(chip, !chip.classList.contains('active'));
        syncSelectedLabels();
    });

    // 本地内存缓存，消除切换仓库时的网络等待与白屏
    const branchCache = {};
    const labelCache = {};

    function renderLabels(labels) {
        if (!projectLabelsContainer) return;
        const restoreSet = pendingResubmitLabels ? new Set(pendingResubmitLabels) : null;
        if (labels && labels.length > 0) {
            projectLabelsContainer.innerHTML = '';
            labels.forEach(l => {
                const chip = document.createElement('span');
                chip.className = 'label-chip';
                chip.setAttribute('data-label', l.name);
                const color = l.color || '#06b6d4';
                chip.setAttribute('data-color', color);
                chip.title = l.description ? `${l.name} - ${l.description}` : l.name;
                chip.style.cssText = `cursor: pointer; font-size: 0.75rem; font-family: var(--font-sans); padding: 0.25rem 0.65rem; border-radius: var(--radius-full); font-weight: 600; transition: all var(--transition-fast); border: 1px solid var(--border-subtle);`;
                const shouldActivate = Boolean(restoreSet && restoreSet.has(l.name));
                applyChipVisual(chip, shouldActivate);
                projectLabelsContainer.appendChild(chip);
            });
            pendingResubmitLabels = null;
        } else {
            projectLabelsContainer.innerHTML = `<span style="font-size: 0.75rem; font-family: var(--font-sans); color: var(--text-muted);">（当前 GitLab 仓库暂未配置额外标签）</span>`;
        }
        syncSelectedLabels();
    }

    // 2. 根据所选 GitLab 仓库动态获取官方预设标签 (带客户端缓存极速秒开)
    async function loadProjectLabels(projectId) {
        if (!projectLabelsContainer || !projectId) return;

        if (labelCache[projectId]) {
            renderLabels(labelCache[projectId]);
            return;
        }

        try {
            const res = await fetch(`/api/projects/${projectId}/labels/`);
            const data = await res.json();
            if (data.status === 'ok' && data.labels) {
                labelCache[projectId] = data.labels;
                renderLabels(data.labels);
            }
        } catch (err) {
            projectLabelsContainer.innerHTML = `<span style="font-size: 0.75rem; font-family: var(--font-sans); color: var(--rose);">拉取 GitLab 标签失败</span>`;
        }
    }

    function _isDevBranchName(name) {
        const lower = (name || '').trim().toLowerCase();
        return lower === 'dev' || lower.startsWith('dev/') || lower.startsWith('dev-') || lower.startsWith('dev_');
    }

    function renderBranches(branches, defaultBranch) {
        if (!branchSelect) return;
        branchSelect.innerHTML = '';

        // GitFlow 铁律：严禁从生产分支 main / master 切开发分支，直接过滤隐藏
        const devFiltered = branches.filter(
            b => !['main', 'master'].includes((b.name || '').trim().toLowerCase())
        );
        const pool = devFiltered.length > 0 ? devFiltered : branches;

        // 核心排序与首选原则：严格优先 dev / dev* 分支，其次其余分支按字母排
        const sorted = [...pool].sort((a, b) => {
            const aExactDev = (a.name || '').toLowerCase() === 'dev';
            const bExactDev = (b.name || '').toLowerCase() === 'dev';
            if (aExactDev !== bExactDev) return aExactDev ? -1 : 1;
            const aDev = _isDevBranchName(a.name);
            const bDev = _isDevBranchName(b.name);
            if (aDev !== bDev) return aDev ? -1 : 1;
            return a.name.localeCompare(b.name);
        });

        const preferredDevObj = sorted.find(b => (b.name || '').toLowerCase() === 'dev')
            || sorted.find(b => _isDevBranchName(b.name));
        // 若由看板回流带回了原分支且存在于远端，优先选中原分支；否则优先 dev 分支
        const resubmitObj = pendingResubmitBranch ? sorted.find(b => b.name === pendingResubmitBranch) : null;
        const targetSelected = resubmitObj
            ? resubmitObj.name
            : (preferredDevObj ? preferredDevObj.name : sorted[0].name);
        pendingResubmitBranch = null;

        sorted.forEach(b => {
            const opt = document.createElement('option');
            opt.value = b.name;
            opt.textContent = b.name;
            if (b.name === targetSelected) {
                opt.selected = true;
            }
            branchSelect.appendChild(opt);
        });
    }

    // 2.1 根据所选 GitLab 仓库动态获取真实分支列表 (即时瞬开 + 后台无感平滑对齐)
    async function loadProjectBranches(projectId) {
        if (!branchSelect || !projectId) return;

        // 1. 若命中客户端缓存，0 毫秒立即渲染
        if (branchCache[projectId]) {
            const cached = branchCache[projectId];
            renderBranches(cached.branches, cached.default_branch);
            return;
        }

        // 2. 否则先用 dev 作为默认开发基线占位，绝不显示 main/master 或 loading 阻断视觉
        const selectedOpt = repoSelect ? repoSelect.options[repoSelect.selectedIndex] : null;
        const rawDefault = (selectedOpt && selectedOpt.dataset.defaultBranch) ? selectedOpt.dataset.defaultBranch : '';
        const fallbackDefault = _isDevBranchName(rawDefault) ? rawDefault : 'dev';
        if (!branchSelect.value) {
            branchSelect.innerHTML = `<option value="${fallbackDefault}" selected>${fallbackDefault}</option>`;
        }

        // 3. 后台异步静默拉取远端真实全量分支
        try {
            const res = await fetch(`/api/projects/${projectId}/branches/`);
            const data = await res.json();
            if (data.status === 'ok' && data.branches && data.branches.length > 0) {
                branchCache[projectId] = data;
                renderBranches(data.branches, data.default_branch || fallbackDefault);
            }
        } catch (err) {
            // 网络异常时保持 fallbackDefault 可用
            if (!branchSelect.value) {
                branchSelect.innerHTML = `<option value="${fallbackDefault}" selected>${fallbackDefault}</option>`;
            }
        }
    }

    if (branchSelect) {
        branchSelect.addEventListener('change', () => {
            const pid = repoSelect ? repoSelect.value : '';
            if (pid && branchSelect.value) {
                writeFormPrefs(prefs => {
                    prefs.branches = prefs.branches || {};
                    prefs.branches[pid] = branchSelect.value;
                });
            }
        });
    }

    if (repoSelect) {
        repoSelect.addEventListener('change', () => {
            const pid = repoSelect.value;
            const prefs = readFormPrefs();
            if (pid) {
                writeFormPrefs(p => { p.projectId = pid; });
                if (prefs.branches && prefs.branches[pid]) {
                    pendingResubmitBranch = prefs.branches[pid];
                }
                if (prefs.labels && Array.isArray(prefs.labels[pid])) {
                    pendingResubmitLabels = prefs.labels[pid].map(String);
                }
            }
            loadProjectLabels(pid);
            loadProjectBranches(pid);
        });
        if (repoSelect.value) {
            loadProjectLabels(repoSelect.value);
            loadProjectBranches(repoSelect.value);
        }
    }

    // 3. 核心核验函数
    function runStrictValidation() {
        const title = titleInput ? titleInput.value.trim() : '';
        const text = textarea.value.trim();

        // 校验标题规范（Conventional Commits，支持中英文冒号）
        const titlePattern = /^(feat|fix|refactor|perf|docs|test|chore)(\([^)]+\))?[:：]\s*.{2,}/i;
        const hasTitle = title.length > 0;
        const isTitleValid = titlePattern.test(title);

        if (titleValidationHint) {
            if (!hasTitle) {
                titleValidationHint.textContent = '';
                titleValidationHint.style.display = 'none';
            } else if (!isTitleValid) {
                titleValidationHint.textContent = '需以 feat: 或 fix: 等开头';
                titleValidationHint.style.display = 'inline';
                titleValidationHint.style.color = 'var(--rose)';
            } else {
                titleValidationHint.textContent = '✓ 标题格式规范';
                titleValidationHint.style.display = 'inline';
                titleValidationHint.style.color = 'var(--emerald)';
            }
        }

        // 渲染 Markdown
        if (typeof marked !== 'undefined') {
            if (!text) {
                previewContent.innerHTML = `<div style="color: var(--text-muted); text-align: center; margin-top: 100px; font-family: var(--font-sans); font-size: 0.8125rem;">输入或导入 Markdown 文档后在此实时渲染</div>`;
            } else {
                previewContent.innerHTML = marked.parse(text);
            }
        }

        // 空白/未上传状态：保持清爽静默，绝不弹出废话指引
        if (!text) {
            mandatoryKeywords.forEach(kw => {
                const pill = document.querySelector(`.kw-pill[data-kw="${kw}"]`);
                if (pill) {
                    pill.className = 'kw-pill';
                    pill.innerHTML = `⚪ ${kw}`;
                }
            });

            btnSubmit.disabled = true;
            btnSubmit.textContent = '等待导入任务书';

            if (valBadge) {
                valBadge.className = 'status-pill queued';
                valBadge.textContent = '● 待导入任务书';
            }

            if (planBlockNotice) {
                planBlockNotice.textContent = '';
                planBlockNotice.style.display = 'none';
            }
            return;
        }

        // 存在内容时，检查 4 个关键词
        const missingList = [];
        mandatoryKeywords.forEach(kw => {
            const pill = document.querySelector(`.kw-pill[data-kw="${kw}"]`);
            const exists = text.includes(kw);
            if (exists) {
                if (pill) {
                    pill.className = 'kw-pill valid';
                    pill.innerHTML = `✓ ${kw}`;
                }
            } else {
                missingList.push(kw);
                if (pill) {
                    pill.className = 'kw-pill invalid';
                    pill.innerHTML = `✕ ${kw}`;
                }
            }
        });

        // 判断是否允许提交 (已选择可用项目 + 标题规范 + 任务书4大章节完整 + 长度达标)
        const hasProject = !repoSelect || Boolean(repoSelect.value);
        const hasAllKeywords = missingList.length === 0;
        const canSubmit = hasProject && hasAllKeywords && isTitleValid && text.length > 30;

        // 任务书模块独立徽标：严格只对章节本身负责，绝不因标题或标签未选而误报“章节未通过”
        if (valBadge) {
            if (hasAllKeywords) {
                valBadge.className = 'status-pill success';
                valBadge.textContent = '● 章节核验通过 (4/4)';
            } else {
                valBadge.className = 'status-pill failed';
                valBadge.textContent = `● 缺失 ${missingList.length} 个必要章节`;
            }
        }

        if (canSubmit) {
            btnSubmit.disabled = false;
            btnSubmit.textContent = '提交任务';

            if (planBlockNotice) {
                planBlockNotice.textContent = '';
                planBlockNotice.style.display = 'none';
            }
        } else {
            btnSubmit.disabled = true;

            if (!hasProject) {
                btnSubmit.textContent = '请先配置可用 GitLab 仓库';
            } else if (!hasTitle) {
                btnSubmit.textContent = '请先填写需求标题';
            } else if (!isTitleValid) {
                btnSubmit.textContent = '标题需以 feat: / fix: 开头';
            } else if (missingList.length > 0) {
                btnSubmit.textContent = `缺失 ${missingList.length} 个必要章节`;
            } else {
                btnSubmit.textContent = '任务书内容过短';
            }

            // 消除重复说教：若仅是未填标题，按钮自身已有明确指引，左侧静默不重复弹出红字
            if (planBlockNotice) {
                if (missingList.length > 0) {
                    planBlockNotice.style.display = 'inline';
                    planBlockNotice.style.color = 'var(--rose)';
                    planBlockNotice.textContent = `缺失章节：【${missingList.join('】、【')}】`;
                } else if (hasTitle && !isTitleValid) {
                    planBlockNotice.style.display = 'none'; // 标题输入框下方已有 titleValidationHint，不再重复显示
                } else {
                    planBlockNotice.style.display = 'none';
                    planBlockNotice.textContent = '';
                }
            }
        }
    }

    // 辅助函数：尝试从 Markdown 首行提取 # 一级标题自动填入上方输入框
    function tryExtractTitleFromMarkdown(content) {
        if (!titleInput || titleInput.value.trim() || !content) return;
        const firstLine = content.split('\n')[0].trim();
        const titleMatch = firstLine.match(/^#\s*(?:需求任务书[：:])?\s*(.+)$/);
        if (titleMatch && titleMatch[1]) {
            let cleanTitle = titleMatch[1].trim();
            // 忽略模板占位说明文字
            if (!cleanTitle.includes('简要描述本次研发需求')) {
                cleanTitle = cleanTitle.replace(/^\[(feat|fix|refactor|perf|docs|test|chore)(\([^)]+\))?\]\s*/i, '$1$2: ');
                if (!/^(feat|fix|refactor|perf|docs|test|chore)(\([^)]+\))?[:：]/i.test(cleanTitle)) {
                    cleanTitle = `feat: ${cleanTitle}`;
                }
                titleInput.value = cleanTitle;
            }
        }
    }

    // 4. 事件绑定
    textarea.addEventListener('input', () => {
        tryExtractTitleFromMarkdown(textarea.value);
        runStrictValidation();
    });
    textarea.addEventListener('paste', () => {
        setTimeout(() => {
            tryExtractTitleFromMarkdown(textarea.value);
            runStrictValidation();
        }, 50);
    });
    if (titleInput) {
        titleInput.addEventListener('input', runStrictValidation);
    }

    // 下载模版
    if (btnDownload) {
        btnDownload.addEventListener('click', () => {
            const blob = new Blob([standardTemplate], { type: 'text/markdown;charset=utf-8' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = 'ab_pilot_task_template.md';
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(url);
        });
    }

    function loadMarkdownFile(file) {
        if (!file) return;
        const filename = file.name.toLowerCase();
        if (!filename.endsWith('.md') && !filename.endsWith('.markdown')) {
            alert('只支持导入 .md 格式的 Markdown 任务书！');
            return;
        }
        const reader = new FileReader();
        reader.onload = (event) => {
            const content = event.target.result;
            textarea.value = content;
            tryExtractTitleFromMarkdown(content);
            runStrictValidation();
        };
        reader.readAsText(file, 'utf-8');
    }

    // 导入本地 .md（按钮选择 + 拖拽到编辑区）
    if (btnUpload && fileInput) {
        btnUpload.addEventListener('click', () => fileInput.click());
        fileInput.addEventListener('change', (e) => {
            const file = e.target.files[0];
            loadMarkdownFile(file);
            fileInput.value = '';
        });
    }

    textarea.addEventListener('dragover', (e) => {
        e.preventDefault();
        textarea.style.borderColor = 'var(--accent-color)';
    });
    textarea.addEventListener('dragleave', () => {
        textarea.style.borderColor = '';
    });
    textarea.addEventListener('drop', (e) => {
        e.preventDefault();
        textarea.style.borderColor = '';
        const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
        loadMarkdownFile(file);
    });

    // 5. 真实异步提交至后台 API 并立即跳转任务看板
    const taskForm = document.getElementById('taskForm');
    if (taskForm) {
        taskForm.addEventListener('submit', (e) => e.preventDefault());
    }

    btnSubmit.addEventListener('click', async (e) => {
        e.preventDefault();
        if (btnSubmit.disabled) return;

        const title = titleInput ? titleInput.value.trim() : '';
        const projectId = repoSelect ? repoSelect.value : '';
        const branchSelect = document.querySelector('select[name="branch"]');
        const branch = branchSelect ? branchSelect.value : (repoSelect?.selectedOptions?.[0]?.dataset?.defaultBranch || 'main');
        const text = textarea ? textarea.value.trim() : '';

        let labels = [];
        if (selectedLabelsInput && selectedLabelsInput.value) {
            try {
                labels = JSON.parse(selectedLabelsInput.value);
            } catch (e) {
                labels = selectedLabelsInput.value.split(',').filter(Boolean);
            }
        }

        const originalBtnText = btnSubmit.textContent;
        btnSubmit.disabled = true;
        btnSubmit.textContent = '提交入库中...';
        btnSubmit.style.opacity = '0.7';

        try {
            const resp = await fetch('/api/tasks/submit/', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken() || ''
                },
                body: JSON.stringify({
                    title: title,
                    project_id: projectId,
                    branch: branch,
                    labels: labels,
                    runtime_env: { mode: 'auto', value: '' },
                    task_markdown: text,
                    parent_task_id: currentParentTaskId
                })
            });

            const result = await resp.json();

            if (result.status === 'ok') {
                // 直接跳转至任务流转看板，不再停留展示跳转提示小字
                window.location.href = result.redirect_url || '/tasks/';
            } else {
                if (planBlockNotice) {
                    planBlockNotice.style.display = 'inline';
                    planBlockNotice.style.color = 'var(--rose)';
                    planBlockNotice.textContent = result.message || '提交失败，请稍后重试';
                }
                btnSubmit.disabled = false;
                btnSubmit.textContent = originalBtnText;
                btnSubmit.style.opacity = '1';
            }
        } catch (err) {
            if (planBlockNotice) {
                planBlockNotice.style.display = 'inline';
                planBlockNotice.style.color = 'var(--rose)';
                planBlockNotice.textContent = `🚫 网络异常：${err.message}`;
            }
            btnSubmit.disabled = false;
            btnSubmit.textContent = originalBtnText;
            btnSubmit.style.opacity = '1';
        }
    });

    // 初始运行一次中性校验
    runStrictValidation();
})();
