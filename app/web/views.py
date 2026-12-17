import json
import logging
import threading
import time
from django.shortcuts import render, redirect
from django.http import JsonResponse
from django.contrib import auth, messages
from django.contrib.auth.models import User
from django.contrib.auth.decorators import login_required
from app.core.config import settings
from .models import CodingTask, TaskStatus
from .services import (
    ACTIVE_ADMISSION_TASKS,
    ACTIVE_TASKS_LOCK,
    attach_label_badges,
    merge_round_logs,
    recover_orphaned_evaluating_tasks,
    run_async_admission_pipeline,
)

logger = logging.getLogger(__name__)
_ACTIVE_ADMISSION_TASKS = ACTIVE_ADMISSION_TASKS
_ACTIVE_TASKS_LOCK = ACTIVE_TASKS_LOCK
_merge_round_logs = merge_round_logs
_run_async_admission_pipeline = run_async_admission_pipeline


def login_view(request):
    """用户登录视图"""
    if request.user.is_authenticated:
        return redirect('index')

    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')

        user = auth.authenticate(request, username=username, password=password)
        if user is not None:
            auth.login(request, user)
            next_url = request.GET.get('next')
            return redirect(next_url if next_url else 'index')
        else:
            messages.error(request, "用户名或密码错误，请核对后重试。")

    return render(request, 'web/login.html', {'allow_registration': settings.ALLOW_REGISTRATION})


def register_view(request):
    """用户注册视图（受 ALLOW_REGISTRATION 开关控制，默认关闭以支持单用户模式）"""
    if request.user.is_authenticated:
        return redirect('index')

    if not settings.ALLOW_REGISTRATION:
        messages.error(request, "当前为单用户模式，已关闭自助注册。")
        return render(request, 'web/register.html', {'registration_disabled': True}, status=403)

    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        email = request.POST.get('email', '').strip()
        password = request.POST.get('password', '')
        confirm_password = request.POST.get('confirm_password', '')

        if not username or not password:
            messages.error(request, "用户名和密码不能为空。")
            return render(request, 'web/register.html')

        if password != confirm_password:
            messages.error(request, "两次输入的密码不一致，请重新输入。")
            return render(request, 'web/register.html')

        if len(password) < 6:
            messages.error(request, "密码长度至少需要 6 位。")
            return render(request, 'web/register.html')

        if User.objects.filter(username=username).exists():
            messages.error(request, f"用户名【{username}】已被占用，请换一个。")
            return render(request, 'web/register.html')

        # 创建新用户
        user = User.objects.create_user(username=username, email=email, password=password)
        auth.login(request, user)
        return redirect('index')

    return render(request, 'web/register.html')


def logout_view(request):
    """用户注销视图"""
    auth.logout(request)
    return redirect('login')


@login_required(login_url='login')
def index_view(request):
    """研发工作台主页 (需登录保护)"""
    # 尝试获取 GitLab 可访问的项目列表 (安全容错)
    accessible_projects = []
    try:
        from app.gitlab.client import GitLabClient
        gl = GitLabClient.get_client()
        accessible_projects = gl.projects.list(per_page=settings.GITLAB_PROJECTS_PER_PAGE, get_all=False)
    except Exception as e:
        logger.warning(f"获取 GitLab 项目列表失败: {e}")

    context = {
        'accessible_projects': accessible_projects,
        'default_branch': settings.DEFAULT_BASE_BRANCH,
    }
    return render(request, 'web/index.html', context)


# 内存短期缓存 (60秒 TTL)，防止前端频繁切换时产生网络延迟抖动
_BRANCH_CACHE: dict = {}
_LABEL_CACHE: dict = {}
_ENV_CACHE: dict = {}
_CACHE_TTL: int = settings.WEB_CACHE_TTL_SECONDS


def _ttl_cache_get(cache: dict, key):
    entry = cache.get(key)
    if entry and (time.time() - entry[0] < _CACHE_TTL):
        return entry[1]
    return None


def _ttl_cache_set(cache: dict, key, value) -> None:
    cache[key] = (time.time(), value)


@login_required(login_url='login')
def runtime_environments_api(request):
    """获取当前服务器宿主机可用的 Conda 环境与多语言工具链列表 (带 60s 缓存)"""
    cached = _ttl_cache_get(_ENV_CACHE, "host")
    if cached is not None:
        return JsonResponse(cached)

    try:
        from app.agents.evaluator.tools.env_tools import discover_host_environments
        discovered = discover_host_environments()
        result = {
            'status': 'ok',
            'conda_envs': discovered.get('conda_envs', []),
            'toolchains': discovered.get('toolchains', []),
        }
        _ttl_cache_set(_ENV_CACHE, "host", result)
        return JsonResponse(result)
    except Exception as e:
        logger.warning(f"探测宿主机运行环境失败: {e}")
        return JsonResponse({'status': 'error', 'conda_envs': [], 'toolchains': [], 'message': str(e)})


@login_required(login_url='login')
def project_labels_api(request, project_id):
    """获取指定 GitLab 项目的官方预设标签列表 (带 60s 内存缓存极速响应)"""
    pid = int(project_id)
    cached_labels = _ttl_cache_get(_LABEL_CACHE, pid)
    if cached_labels is not None:
        return JsonResponse({'status': 'ok', 'labels': cached_labels})

    try:
        from app.gitlab.client import GitLabClient
        labels = GitLabClient.list_project_labels(pid)
        _ttl_cache_set(_LABEL_CACHE, pid, labels)
        return JsonResponse({'status': 'ok', 'labels': labels})
    except Exception as e:
        logger.warning(f"获取项目 {project_id} 标签失败: {e}")
        return JsonResponse({'status': 'error', 'labels': [], 'message': str(e)})


@login_required(login_url='login')
def project_branches_api(request, project_id):
    """获取指定 GitLab 项目的真实远端分支列表 (单次请求 + 60s 缓存极速响应)"""
    pid = int(project_id)
    cached = _ttl_cache_get(_BRANCH_CACHE, pid)
    if cached is not None:
        return JsonResponse(cached)

    try:
        from app.gitlab.client import GitLabClient
        project = GitLabClient.get_project(pid)
        branches = [
            {
                "name": b.name,
                "merged": b.merged,
                "protected": b.protected,
                "default": getattr(b, "default", False),
            }
            for b in project.branches.list(all=True)
        ]
        default_branch = getattr(project, "default_branch", "") or (branches[0]["name"] if branches else settings.DEFAULT_BASE_BRANCH)
        result = {
            'status': 'ok',
            'branches': branches,
            'default_branch': default_branch
        }
        _ttl_cache_set(_BRANCH_CACHE, pid, result)
        return JsonResponse(result)
    except Exception as e:
        logger.warning(f"获取项目 {project_id} 分支失败: {e}")
        return JsonResponse({
            'status': 'error',
            'branches': [],
            'default_branch': settings.DEFAULT_BASE_BRANCH,
            'message': str(e)
        })


def _get_accessible_tasks_queryset(user=None):
    """获取当前用户可见的任务查询集（单用户模式：已登录用户可查看与管理全部任务）"""
    return CodingTask.objects.select_related('user').all()


def _get_tasks_queryset():
    """获取任务查询集（兼容旧调用名，等价于 _get_accessible_tasks_queryset）"""
    return _get_accessible_tasks_queryset()


def _apply_task_filters(queryset, request):
    """按 GET 参数 project_id / status 过滤任务查询集。

    返回 (queryset, error_message)：参数非法时 queryset 原样返回，error_message 为明确错误说明；
    未传或传空值时不做任何过滤，行为与原接口完全一致。
    """
    raw_project_id = request.GET.get("project_id", "").strip()
    if raw_project_id:
        parts = [p.strip() for p in raw_project_id.split(",") if p.strip()]
        try:
            project_ids = [int(p) for p in parts]
        except (ValueError, TypeError):
            return queryset, f"无效的 project_id 参数: {raw_project_id}"
        if len(project_ids) == 1:
            queryset = queryset.filter(project_id=project_ids[0])
        elif project_ids:
            queryset = queryset.filter(project_id__in=project_ids)

    raw_status = request.GET.get("status", "").strip()
    if raw_status:
        valid_statuses = {value for value, _label in TaskStatus.choices}
        if raw_status not in valid_statuses:
            return queryset, f"无效的 status 参数: {raw_status}"
        queryset = queryset.filter(status=raw_status)

    return queryset, None


def _get_accessible_task_or_error(user, task_id, *, error_msg: str = '任务不存在或无权操作'):
    """获取任务，不存在时返回 404 JsonResponse"""
    try:
        return _get_tasks_queryset().get(id=task_id), None
    except CodingTask.DoesNotExist:
        return None, JsonResponse({'status': 'error', 'message': error_msg}, status=404)


def _parse_json_body(request) -> dict:
    """安全解析 JSON 请求体，失败或为空时回退为空字典"""
    try:
        return json.loads(request.body.decode('utf-8')) if request.body else {}
    except Exception:
        return {}


def _recover_orphaned_evaluating_tasks(tasks_iterable) -> None:
    recover_orphaned_evaluating_tasks(tasks_iterable, dispatch_admission_task)


@login_required(login_url='login')
def tasks_view(request):
    """「我的任务」记录看板视图（支持按 project_id / status 筛选）"""
    base_queryset = _get_accessible_tasks_queryset(request.user)
    visible_tasks, _filter_error = _apply_task_filters(base_queryset, request)
    visible_tasks = list(visible_tasks.order_by('-created_at', '-updated_at'))
    _recover_orphaned_evaluating_tasks(visible_tasks)
    attach_label_badges(visible_tasks, _LABEL_CACHE)
    from app.pipeline.orchestrator import get_dispatcher
    get_dispatcher().recover_stale_tasks()

    # 提取去重后的 (project_id, project_name) 选项列表，供前端筛选下拉框渲染
    # （基于未筛选的全量可见任务提取，保证切换筛选条件时下拉选项不丢失）
    seen_projects = {}
    for t in base_queryset.order_by('-created_at', '-updated_at'):
        if t.project_id not in seen_projects:
            seen_projects[t.project_id] = t.project_name
    project_options = sorted(
        (({"id": pid, "name": name} for pid, name in seen_projects.items())),
        key=lambda item: item["name"],
    )

    selected_project_id = request.GET.get("project_id", "").strip()
    selected_status = request.GET.get("status", "").strip()
    filter_status_choices = [
        (TaskStatus.CONFIRMING.value, "待确认立项"),
        (TaskStatus.QUEUED.value, "已建单排队"),
        (TaskStatus.RUNNING.value, "编码中"),
        (TaskStatus.SUCCESS.value, "已发起 MR"),
        (TaskStatus.REJECTED.value, "评估驳回"),
        (TaskStatus.FAILED.value, "任务失败"),
    ]
    selected_project_ids = [p.strip() for p in selected_project_id.split(",") if p.strip()]
    opt_name_map = {str(opt["id"]): opt["name"] for opt in project_options}
    matched_names = [opt_name_map[pid] for pid in selected_project_ids if pid in opt_name_map]
    if len(matched_names) == 1:
        selected_project_label = matched_names[0]
    elif len(matched_names) > 1:
        selected_project_label = f"已选 {len(matched_names)} 个仓库"
    else:
        selected_project_label = "全部仓库"
    selected_status_label = dict(filter_status_choices).get(
        selected_status,
        dict(TaskStatus.choices).get(selected_status, "全部状态"),
    )
    context = {
        'tasks': visible_tasks,
        'total_count': len(visible_tasks),
        'success_count': sum(1 for t in visible_tasks if t.status == TaskStatus.SUCCESS),
        'active_menu': 'tasks',
        'project_options': project_options,
        'selected_project_id': selected_project_id,
        'selected_project_ids': selected_project_ids,
        'selected_project_label': selected_project_label,
        'selected_status': selected_status,
        'selected_status_label': selected_status_label,
        'status_choices': TaskStatus.choices,
        'filter_status_choices': filter_status_choices,
    }
    return render(request, 'web/tasks.html', context)


def dispatch_admission_task(task_id: str, async_exec: bool = True):
    """分发准入流水线任务 (支持异步线程与同步单测模式)"""
    if async_exec:
        with _ACTIVE_TASKS_LOCK:
            _ACTIVE_ADMISSION_TASKS.add(str(task_id))
        thread = threading.Thread(target=_run_async_admission_pipeline, args=(task_id,), daemon=True)
        thread.start()
        return thread
    _run_async_admission_pipeline(task_id)
    return None


@login_required(login_url='login')
def submit_task_api(request):
    """提交研发任务：后端核验 4 大章节 -> 立即入库返回 -> 驱动流水线 -> 前端瞬跳看板"""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': '仅支持 POST 请求'}, status=405)

    try:
        data = json.loads(request.body.decode('utf-8'))
    except Exception:
        data = request.POST

    title = data.get('title', '').strip()
    project_id = data.get('project_id')
    base_branch = (data.get('branch') or settings.DEFAULT_BASE_BRANCH).strip()
    task_markdown = data.get('task_markdown', '').strip()
    sync_mode = bool(data.get('sync', False))
    raw_labels = data.get('labels', [])
    raw_runtime_env = data.get('runtime_env')

    from app.core.runtime_env import normalize_runtime_env
    if isinstance(raw_runtime_env, str) and raw_runtime_env.strip().startswith('{'):
        try:
            raw_runtime_env = json.loads(raw_runtime_env)
        except Exception:
            pass
    runtime_env = normalize_runtime_env(raw_runtime_env)
    if runtime_env.get("mode") in ("conda", "path", "tool", "docker") and not runtime_env.get("value"):
        return JsonResponse({'status': 'error', 'message': '已选择指定运行环境，请填写或选择具体环境名称/路径'}, status=400)

    if isinstance(raw_labels, str):
        try:
            labels = json.loads(raw_labels) if raw_labels.startswith('[') else [l.strip() for l in raw_labels.split(',') if l.strip()]
        except Exception:
            labels = [l.strip() for l in raw_labels.split(',') if l.strip()]
    else:
        labels = list(raw_labels)

    if not title:
        return JsonResponse({'status': 'error', 'message': '需求标题不能为空'}, status=400)

    if not project_id:
        return JsonResponse({'status': 'error', 'message': '必须指定目标 GitLab 仓库'}, status=400)

    try:
        project_id_int = int(project_id)
    except (ValueError, TypeError):
        return JsonResponse({'status': 'error', 'message': f'无效的 GitLab 项目 ID: {project_id}'}, status=400)

    # 1. 后端 4 大必备章节强核验 (Markdown Only 铁律)
    mandatory_keywords = ['需求背景与目标', '技术方案与思路', '测试运行与验证路径', '验收标准']
    missing_kw = [kw for kw in mandatory_keywords if kw not in task_markdown]
    if missing_kw:
        return JsonResponse({
            'status': 'error',
            'message': f"任务书缺失必要章节：【{'】、【'.join(missing_kw)}】，拒绝提交。"
        }, status=400)

    # 2. 解析关联的上一轮任务（支持从 REJECTED / FAILED / CONFIRMING 发起修改重提）
    parent_task_id = data.get('parent_task_id')
    parent_task = None
    if parent_task_id:
        try:
            parent_task = _get_tasks_queryset().get(id=parent_task_id)
        except Exception:
            parent_task = None

    # 2.1 防重复提交校验：同仓库+同分支+完全同标题 若已在流转或已完成立项/交付，禁止重复推单
    dup_qs = CodingTask.objects.filter(
        project_id=project_id_int,
        base_branch=base_branch,
        title=title,
        status__in=[
            TaskStatus.EVALUATING,
            TaskStatus.PENDING,
            TaskStatus.CONFIRMING,
            TaskStatus.QUEUED,
            TaskStatus.RUNNING,
            TaskStatus.TESTING,
            TaskStatus.SUCCESS,
        ]
    )
    if parent_task and parent_task.status in (TaskStatus.REJECTED, TaskStatus.FAILED, TaskStatus.CONFIRMING):
        dup_qs = dup_qs.exclude(id=parent_task.id)
    dup_task = dup_qs.first()
    if dup_task and dup_task.status == TaskStatus.EVALUATING:
        _recover_orphaned_evaluating_tasks([dup_task])
        if dup_task.status != TaskStatus.EVALUATING:
            dup_task = None
    if dup_task:
        return JsonResponse({
            'status': 'error',
            'message': f"已存在同名需求任务，当前状态：{dup_task.get_status_display()}，请前往「我的任务」查看"
        }, status=400)

    # 2.2 GitLab 远端同名 Issue 防重校验：仓库中已有同名开启中 Issue 时禁止重复推送
    try:
        from app.gitlab.issues import GitLabIssueService
        existing_issue = GitLabIssueService.find_existing_open_issue(project_id_int, title)
        if existing_issue:
            return JsonResponse({
                'status': 'error',
                'message': f"目标 GitLab 仓库已存在同名开启中 Issue #{existing_issue['iid']}，已阻止重复推单！"
            }, status=400)
    except Exception as e:
        logger.debug(f"远端同名 Issue 预检查跳过: {e}")

    # 3. 需求标题一致性匹配：按 (用户, 目标仓库, 基准分支, 需求标题) 智能锁定上一单
    if not parent_task:
        parent_task = CodingTask.objects.filter(
            user=request.user,
            project_id=project_id_int,
            base_branch=base_branch,
            title=title,
            status__in=[TaskStatus.REJECTED, TaskStatus.FAILED]
        ).order_by('-created_at').first()

    # 4. 再次传入同名需求：判定为该需求的第 N 次修正复审，原地更新推进轮次并刷新提单时间使其置顶
    if parent_task:
        from django.utils import timezone
        old_error = parent_task.error_message
        old_eval = parent_task.evaluation_result or {}
        parent_task.title = title
        parent_task.base_branch = base_branch
        parent_task.task_markdown = task_markdown
        parent_task.labels = labels
        parent_task.runtime_env = runtime_env
        parent_task.revision_round += 1
        parent_task.status = TaskStatus.EVALUATING
        parent_task.gitlab_issue_iid = None
        parent_task.gitlab_issue_url = ""
        parent_task.error_message = ""
        parent_task.created_at = timezone.now()
        parent_task.evaluation_result = {
            'previous_rejection': old_error,
            'previous_decision': old_eval.get('decision')
        }
        parent_task.save(update_fields=[
            'title', 'base_branch', 'task_markdown', 'labels', 'runtime_env', 'revision_round',
            'status', 'gitlab_issue_iid', 'gitlab_issue_url', 'error_message',
            'evaluation_result', 'created_at', 'updated_at'
        ])
        dispatch_admission_task(str(parent_task.id), async_exec=not sync_mode)
        if sync_mode:
            parent_task.refresh_from_db()
        return JsonResponse({
            'status': 'ok',
            'task_id': str(parent_task.id),
            'title': parent_task.title,
            'project_name': parent_task.project_name,
            'redirect_url': '/tasks/',
            'message': f"检测到需求标题一致，已作为【第 {parent_task.revision_round} 次提交】发起复审！",
        })

    # 获取项目名 (容错降级)
    project_name = f"Project #{project_id_int}"
    try:
        from app.gitlab.client import GitLabClient
        project = GitLabClient.get_project(project_id_int)
        project_name = project.path_with_namespace
    except Exception:
        pass

    # 5. 全新独立需求入库生成 CodingTask，初始状态为 EVALUATING (评估中)
    task = CodingTask.objects.create(
        user=request.user,
        title=title,
        project_id=project_id_int,
        project_name=project_name,
        base_branch=base_branch,
        labels=labels,
        runtime_env=runtime_env,
        task_markdown=task_markdown,
        status=TaskStatus.EVALUATING,
        revision_round=1,
    )

    # 6. 驱动准入流水线 (支持测试环境 sync_mode 或生产环境默认异步)
    dispatch_admission_task(str(task.id), async_exec=not sync_mode)

    # 重新加载任务（若在同步模式下已完成建单）
    if sync_mode:
        task.refresh_from_db()

    # 4. 响应前端
    res_data = {
        'status': 'ok',
        'task_id': str(task.id),
        'title': task.title,
        'project_name': project_name,
        'redirect_url': '/tasks/',
        'message': '研发任务已提交入库！正为您跳转到任务看板监控实时流转...',
    }
    if task.gitlab_issue_iid:
        res_data['issue_iid'] = task.gitlab_issue_iid
        res_data['issue_url'] = task.gitlab_issue_url

    return JsonResponse(res_data)


@login_required(login_url='login')
def poll_tasks_api(request):
    """批量轮询任务的实时 CI/CD 流转状态（支持按 project_id / status 筛选）"""
    base_queryset = _get_accessible_tasks_queryset(request.user)
    filtered_queryset, filter_error = _apply_task_filters(base_queryset, request)
    if filter_error:
        return JsonResponse({'status': 'error', 'message': filter_error}, status=400)
    visible_tasks = list(filtered_queryset.order_by('-created_at', '-updated_at')[:settings.TASKS_POLL_LIMIT])
    _recover_orphaned_evaluating_tasks(visible_tasks)
    tasks_data = []
    for t in visible_tasks:
        tasks_data.append({
            "id": str(t.id),
            "title": t.title,
            "owner": t.user.username,
            "revision_round": t.revision_round,
            "status": t.status,
            "status_display": t.get_status_display(),
            "gitlab_issue_iid": t.gitlab_issue_iid,
            "gitlab_issue_url": t.gitlab_issue_url,
            "gitlab_mr_iid": t.gitlab_mr_iid,
            "gitlab_mr_url": t.gitlab_mr_url,
            "error_message": t.error_message,
            "cancel_requested": t.cancel_requested,
            "token_usage": t.token_usage or {},
            "has_coder_preview": bool(isinstance(t.coder_preview, dict) and (t.coder_preview.get("diff_patch") or t.coder_preview.get("review_report"))),
            "is_draft_mr": bool(isinstance(t.coder_preview, dict) and t.coder_preview.get("is_draft_mr")),
            "stages": t.get_pipeline_stages(),
            "updated_at": t.updated_at.strftime("%Y-%m-%d %H:%M:%S"),
        })
    return JsonResponse({'status': 'ok', 'tasks': tasks_data})


@login_required(login_url='login')
def task_detail_api(request, task_id):
    """获取单个任务的详细信息（含 AI 调试追踪日志）"""
    task, err_resp = _get_accessible_task_or_error(request.user, task_id, error_msg='任务不存在或无权查看')
    if err_resp:
        return err_resp

    raw_preview = task.coder_preview if isinstance(task.coder_preview, dict) else {}
    include_diff = request.GET.get('include_diff') == '1'
    light_preview = (
        raw_preview
        if include_diff
        else {k: v for k, v in raw_preview.items() if k not in ('diff_patch', 'test_output')}
    )

    task_payload = {
        'id': str(task.id),
        'title': task.title,
        'owner': task.user.username,
        'revision_round': task.revision_round,
        'project_id': task.project_id,
        'project_name': task.project_name,
        'base_branch': task.base_branch,
        'labels': task.labels,
        'runtime_env': task.runtime_env,
        'task_markdown': task.task_markdown,
        'status': task.status,
        'status_display': task.get_status_display(),
        'gitlab_issue_iid': task.gitlab_issue_iid,
        'gitlab_issue_url': task.gitlab_issue_url,
        'gitlab_mr_iid': task.gitlab_mr_iid,
        'gitlab_mr_url': task.gitlab_mr_url,
        'error_message': task.error_message,
        'cancel_requested': task.cancel_requested,
        'token_usage': task.token_usage or {},
        'coder_preview': light_preview,
        'evaluation_result': task.evaluation_result,
        'stages': task.get_pipeline_stages(),
        'created_at': task.created_at.strftime("%Y-%m-%d %H:%M:%S"),
        'execution_logs': task.execution_logs,
        'retry_count': task.retry_count,
    }
    from app.web.flow_parser import build_task_execution_flow, summarize_live_progress
    task_payload['execution_flow'] = build_task_execution_flow(task)
    task_payload['live_progress'] = summarize_live_progress(task)

    return JsonResponse({
        'status': 'ok',
        'task': task_payload,
    })


@login_required(login_url='login')
def summarize_task_progress_api(request, task_id):
    """为运行中任务生成轻量 AI 中文进度播报（默认 5 分钟节流，手动触发 30 秒防抖）"""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': '仅支持 POST 请求'}, status=405)

    task, err_resp = _get_accessible_task_or_error(request.user, task_id, error_msg='任务不存在或无权查看')
    if err_resp:
        return err_resp

    force = False
    try:
        body = json.loads(request.body or '{}')
        force = bool(body.get('force'))
    except Exception:
        force = False

    from app.web.progress_observer import generate_ai_progress_summary
    from app.web.flow_parser import summarize_live_progress

    result = generate_ai_progress_summary(task, force=force)
    return JsonResponse({
        'status': 'ok',
        'summary': result.get('summary', ''),
        'updated_at': result.get('updated_at', ''),
        'cached': bool(result.get('cached', False)),
        'live_progress': summarize_live_progress(task),
    })


@login_required(login_url='login')
def confirm_task_issue_api(request, task_id):
    """人工预览确认后，正式在 GitLab 创建 Issue 并将任务推进至已建单排队 (QUEUED)"""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': '仅支持 POST 请求'}, status=405)

    task, err_resp = _get_accessible_task_or_error(request.user, task_id)
    if err_resp:
        return err_resp

    if task.status != TaskStatus.CONFIRMING:
        return JsonResponse({
            'status': 'error',
            'message': f"当前任务状态为「{task.get_status_display()}」，仅待确认立项任务可执行建单"
        }, status=400)

    eval_res = dict(task.evaluation_result or {})
    decision_dict = eval_res.get("decision")
    issue_preview = eval_res.get("issue_preview") or {}

    try:
        from app.gitlab.issues import GitLabIssueService
        from app.gitlab.client import GitLabClient

        if decision_dict:
            from app.agents.evaluator.schemas import ArchitectDecision
            decision = ArchitectDecision(**decision_dict)
            issue_info = GitLabIssueService.create_issue_from_decision(
                project_id=task.project_id,
                title=task.title,
                decision=decision,
                raw_markdown=task.task_markdown,
                selected_labels=task.labels,
                priority=settings.DEFAULT_ISSUE_PRIORITY,
                creator_username=task.user.username,
                base_branch=task.base_branch,
                runtime_env=task.runtime_env,
            )
        elif issue_preview.get("description"):
            project = GitLabClient.get_project(task.project_id)
            issue_info = GitLabIssueService._create_gitlab_issue(
                project=project,
                title=task.title,
                description=issue_preview["description"],
                labels=issue_preview.get("labels") if issue_preview.get("labels") is not None else list(task.labels or []),
                include_description=True,
            )
        else:
            return JsonResponse({'status': 'error', 'message': '缺少拟建 Issue 预览内容，请重新发起评估'}, status=400)
    except Exception as e:
        logger.warning(f"Task {task_id} 人工确认创建 GitLab Issue 失败: {e}")
        return JsonResponse({'status': 'error', 'message': str(e)}, status=400)

    raw_iid = issue_info.get("iid")
    try:
        parsed_iid = int(raw_iid) if raw_iid is not None else None
    except (ValueError, TypeError):
        parsed_iid = None

    eval_res["issue"] = issue_info
    eval_res["requires_confirmation"] = False
    task.status = TaskStatus.QUEUED
    task.gitlab_issue_iid = parsed_iid
    task.gitlab_issue_url = issue_info.get("web_url", "")
    task.evaluation_result = eval_res
    task.error_message = ""
    confirm_log = f"[STAGE 4: ISSUE CREATED] #{parsed_iid} -> {task.gitlab_issue_url} (用户 @{request.user.username} 确认立项)"
    task.execution_logs = f"{task.execution_logs.rstrip()}\n{confirm_log}" if task.execution_logs else confirm_log
    task.save(update_fields=[
        'status', 'gitlab_issue_iid', 'gitlab_issue_url',
        'evaluation_result', 'error_message', 'execution_logs', 'updated_at'
    ])
    logger.info(f"Task {task_id} 人工确认立项成功，已创建 Issue #{parsed_iid}")

    return JsonResponse({
        'status': 'ok',
        'message': f"已在 GitLab 成功创建 Issue #{parsed_iid}，任务已进入排队队列",
        'task': {
            'id': str(task.id),
            'status': task.status,
            'status_display': task.get_status_display(),
            'gitlab_issue_iid': task.gitlab_issue_iid,
            'gitlab_issue_url': task.gitlab_issue_url,
            'stages': task.get_pipeline_stages(),
        }
    })


@login_required(login_url='login')
def delete_task_api(request, task_id):
    """删除单条任务记录"""
    if request.method not in ('POST', 'DELETE'):
        return JsonResponse({'status': 'error', 'message': '仅支持 POST 或 DELETE 请求'}, status=405)

    try:
        task = CodingTask.objects.get(id=task_id)
        data = _parse_json_body(request)
        is_success = task.status == TaskStatus.SUCCESS
        should_cleanup = bool(data.get('cleanup_remote', False)) if is_success else True
        if should_cleanup and (task.gitlab_issue_iid or task.target_branch):
            from app.gitlab.issues import GitLabIssueService
            is_merged = bool(
                task.target_branch
                and GitLabIssueService.is_branch_merged(task.project_id, task.target_branch, task.base_branch)
            )
            if not is_merged:
                if task.gitlab_issue_iid:
                    GitLabIssueService.close_issue(task.project_id, task.gitlab_issue_iid)
                if task.target_branch:
                    GitLabIssueService.delete_remote_branch_if_unmerged(
                        task.project_id, task.target_branch, task.base_branch
                    )
        task.delete()
        return JsonResponse({'status': 'success', 'message': '任务已成功删除'})
    except CodingTask.DoesNotExist:
        return JsonResponse({'status': 'error', 'message': '任务不存在'}, status=404)


@login_required(login_url='login')
def start_task_api(request, task_id):
    """触发第二关自主编码与测试流水线 (仅限 QUEUED 或 NEEDS_HUMAN 状态)"""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': '仅支持 POST 请求'}, status=405)

    task, err_resp = _get_accessible_task_or_error(request.user, task_id)
    if err_resp:
        return err_resp

    if task.status not in (TaskStatus.QUEUED, TaskStatus.NEEDS_HUMAN):
        return JsonResponse({'status': 'error', 'message': f'当前状态 [{task.get_status_display()}] 不允许启动编码'}, status=400)

    data = _parse_json_body(request)

    sync_mode = bool(data.get('sync_mode', False))
    if not sync_mode:
        task.status = TaskStatus.RUNNING
        task.cancel_requested = False
        task.error_message = ""
        task.save(update_fields=['status', 'cancel_requested', 'error_message', 'updated_at'])
    from app.pipeline.orchestrator import get_dispatcher
    get_dispatcher().submit_task(str(task.id), async_exec=not sync_mode)
    return JsonResponse({
        'status': 'ok',
        'task_id': str(task.id),
        'message': '已启动 AI 自主编码流水线',
    })


@login_required(login_url='login')
def cancel_task_api(request, task_id):
    """向运行中的编码任务发送中止信号"""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': '仅支持 POST 请求'}, status=405)

    task, err_resp = _get_accessible_task_or_error(request.user, task_id)
    if err_resp:
        return err_resp

    from app.pipeline.orchestrator import get_dispatcher
    get_dispatcher().request_cancel(str(task.id))
    return JsonResponse({
        'status': 'ok',
        'task_id': str(task.id),
        'message': '已发送中止信号，等待当前步骤安全退出',
    })


@login_required(login_url='login')
def retry_task_api(request, task_id):
    """保留原 Issue 与任务记录，注入人工补充说明后直接从 Stage 2 重跑"""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': '仅支持 POST 请求'}, status=405)

    task, err_resp = _get_accessible_task_or_error(request.user, task_id)
    if err_resp:
        return err_resp

    if task.status not in (TaskStatus.NEEDS_HUMAN, TaskStatus.FAILED, TaskStatus.SUCCESS):
        return JsonResponse({'status': 'error', 'message': f'当前状态 [{task.get_status_display()}] 无需重试'}, status=400)

    if task.status == TaskStatus.SUCCESS and task.target_branch:
        from app.gitlab.issues import GitLabIssueService
        if GitLabIssueService.is_branch_merged(task.project_id, task.target_branch, task.base_branch):
            return JsonResponse(
                {'status': 'error', 'message': f'分支 [{task.target_branch}] 已合入 {task.base_branch}，请新建任务而非覆盖重跑'},
                status=400,
            )
        GitLabIssueService.delete_remote_branch_if_unmerged(
            task.project_id, task.target_branch, task.base_branch
        )

    data = _parse_json_body(request)

    guidance = str(data.get('guidance') or '').strip()
    sync_mode = bool(data.get('sync_mode', False))

    was_success = task.status == TaskStatus.SUCCESS
    task.retry_count += 1
    if not sync_mode:
        task.status = TaskStatus.RUNNING
    task.cancel_requested = False
    task.error_message = ""
    task.gitlab_mr_iid = None
    task.gitlab_mr_url = ""
    if was_success:
        task.target_branch = ""
        task.coder_preview = {}
    retry_label = "重新编码" if was_success else "重试编码"
    sep_line = f"=== 第 {task.retry_count} 次{retry_label} ==="
    task.execution_logs = ((task.execution_logs or "") + f"\n{sep_line}").strip()
    if guidance:
        task.execution_logs = f"{task.execution_logs}\n[人工补充说明 #{task.retry_count}] {guidance}"
    update_fields = [
        'retry_count', 'cancel_requested', 'error_message',
        'gitlab_mr_iid', 'gitlab_mr_url', 'execution_logs', 'updated_at',
    ]
    if was_success:
        update_fields.extend(['target_branch', 'coder_preview'])
    if not sync_mode:
        update_fields.append('status')
    task.save(update_fields=update_fields)

    from app.pipeline.orchestrator import get_dispatcher
    get_dispatcher().submit_task(str(task.id), human_guidance=guidance, async_exec=not sync_mode)
    return JsonResponse({
        'status': 'ok',
        'task_id': str(task.id),
        'retry_count': task.retry_count,
        'message': '已注入补充说明并重新启动 Stage 2 编码',
    })


@login_required(login_url='login')
def create_task_mr_api(request, task_id):
    """人工在看板查看 Diff & Review 后，一键发起（或更新）GitLab 待审 MR（不自动合并）"""
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': '仅支持 POST 请求'}, status=405)

    task, err_resp = _get_accessible_task_or_error(request.user, task_id)
    if err_resp:
        return err_resp

    preview = task.coder_preview if isinstance(task.coder_preview, dict) else {}
    source_branch = (task.target_branch or preview.get('target_branch') or '').strip()
    if not source_branch:
        return JsonResponse({'status': 'error', 'message': '缺少已推送的特征分支，无法创建 MR'}, status=400)

    from app.gitlab.merge_requests import GitLabMergeRequestService
    try:
        mr_info = GitLabMergeRequestService.create_or_update_merge_request(
            project_id=task.project_id,
            source_branch=source_branch,
            target_branch=task.base_branch,
            title=task.title,
            issue_iid=task.gitlab_issue_iid,
            is_draft=bool(preview.get('is_draft_mr', False)),
            reviewer_username=task.user.username,
            summary=str(preview.get('summary') or ''),
            review_report=str(preview.get('review_report') or ''),
            changed_files=list(preview.get('changed_files') or []),
        )
    except Exception as exc:
        logger.warning(f"Task {task_id} 一键创建 GitLab MR 失败: {exc}")
        return JsonResponse({'status': 'error', 'message': f'创建 GitLab MR 失败: {exc}'}, status=400)

    task.gitlab_mr_iid = mr_info.get('iid')
    task.gitlab_mr_url = mr_info.get('web_url') or ''
    task.save(update_fields=['gitlab_mr_iid', 'gitlab_mr_url', 'updated_at'])
    return JsonResponse({
        'status': 'ok',
        'mr_iid': task.gitlab_mr_iid,
        'mr_url': task.gitlab_mr_url,
        'message': f"已{'更新' if mr_info.get('updated') else '创建'} MR !{task.gitlab_mr_iid}",
    })
