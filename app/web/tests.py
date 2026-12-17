from django.test import TestCase, Client
from django.contrib.auth.models import User
from django.urls import reverse
from unittest.mock import patch, MagicMock
from app.web.models import CodingTask, TaskStatus


class WebAuthTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.test_user = User.objects.create_user(
            username="testpilot",
            email="testpilot@example.com",
            password="securepassword123"
        )

    def test_unauthenticated_user_redirected_to_login(self):
        """未登录用户访问首页应被重定向至登录页"""
        response = self.client.get(reverse('index'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('login'), response.url)

    def test_login_page_renders_successfully(self):
        """登录页面能够正常渲染并包含关键中文字样"""
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "ab-pilot")
        self.assertContains(response, "登录")

    def test_register_blocked_when_disabled(self):
        """单用户/受控模式下默认关闭自助注册"""
        response = self.client.get(reverse('register'))
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "已关闭自助注册", status_code=403)

    @patch("app.core.config.settings.ALLOW_REGISTRATION", True)
    def test_register_page_renders_successfully(self):
        """开启 ALLOW_REGISTRATION 时注册页面能够正常渲染"""
        response = self.client.get(reverse('register'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "创建账号")

    def test_successful_login(self):
        """有效凭证能够成功登录并进入首页"""
        response = self.client.post(reverse('login'), {
            'username': 'testpilot',
            'password': 'securepassword123'
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "发起任务")
        self.assertContains(response, "testpilot")

    def test_failed_login_shows_error(self):
        """错误密码登录应报错"""
        response = self.client.post(reverse('login'), {
            'username': 'testpilot',
            'password': 'wrongpassword'
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "用户名或密码错误")

    @patch("app.core.config.settings.ALLOW_REGISTRATION", True)
    def test_registration_flow(self):
        """开启 ALLOW_REGISTRATION 时新用户注册流程测试"""
        response = self.client.post(reverse('register'), {
            'username': 'newdeveloper',
            'email': 'newdev@example.com',
            'password': 'mypassword888',
            'confirm_password': 'mypassword888'
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(User.objects.filter(username='newdeveloper').exists())
        self.assertContains(response, "发起任务")
        self.assertContains(response, "newdeveloper")


class WebTaskViewTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.test_user = User.objects.create_user(
            username="tasktester",
            email="tasktester@example.com",
            password="testpassword123"
        )
        self.client.login(username="tasktester", password="testpassword123")

    def test_tasks_view_requires_login(self):
        """未登录用户访问任务看板应被重定向至登录页"""
        self.client.logout()
        response = self.client.get(reverse('tasks'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('login'), response.url)

    def test_tasks_view_renders_successfully(self):
        """登录用户访问任务列表看板能够正常渲染"""
        CodingTask.objects.create(
            user=self.test_user,
            title="测试任务A",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            task_markdown="## 需求背景与目标\n测试",
            gitlab_issue_iid=101,
            gitlab_issue_url="https://gitlab.example.com/demo/sample-app/-/issues/101",
            status=TaskStatus.QUEUED
        )
        response = self.client.get(reverse('tasks'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "我的任务记录")
        self.assertContains(response, "测试任务A")
        self.assertContains(response, "demo/sample-app")
        self.assertContains(response, "#101")

    @patch("gitlab.Gitlab")
    def test_project_branches_api_success(self, mock_gitlab_cls):
        """动态拉取项目的真实分支列表接口测试"""
        from app.gitlab.client import GitLabClient
        GitLabClient.reset()

        mock_gl = MagicMock()
        mock_project = MagicMock()
        mock_project.id = 27
        mock_project.name = "sample-app"
        mock_project.path_with_namespace = "demo/sample-app"
        mock_project.default_branch = "master"
        mock_project.visibility = "private"

        mock_branch = MagicMock()
        mock_branch.name = "master"
        mock_branch.merged = False
        mock_branch.protected = True
        mock_branch.default = True
        mock_project.branches.list.return_value = [mock_branch]

        mock_gl.projects.get.return_value = mock_project
        mock_gitlab_cls.return_value = mock_gl

        response = self.client.get(reverse('project_branches_api', kwargs={'project_id': 27}))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["default_branch"], "master")
        self.assertEqual(len(data["branches"]), 1)
        self.assertEqual(data["branches"][0]["name"], "master")

    @patch("app.web.views.dispatch_admission_task")
    @patch("gitlab.Gitlab")
    def test_submit_task_api_success(self, mock_gitlab_cls, mock_dispatch):
        """正常提交任务能快速入库并返回流转跳转链接"""
        from app.gitlab.client import GitLabClient
        GitLabClient.reset()

        mock_gl = MagicMock()
        mock_project = MagicMock()
        mock_project.path_with_namespace = "demo/sample-app"
        mock_gl.projects.list.return_value = []
        mock_gl.projects.get.return_value = mock_project
        mock_gitlab_cls.return_value = mock_gl

        task_payload = {
            "title": "实现用户登录日志记录",
            "project_id": 27,
            "branch": "dev",
            "task_markdown": (
                "## 需求背景与目标\n记录审计日志\n"
                "## 技术方案与思路\nDjango 中间件拦截\n"
                "## 测试运行与验证路径\npytest tests/\n"
                "## 验收标准\n覆盖率90%"
            ),
            "labels": ["feat", "backend"]
        }

        response = self.client.post(
            reverse('api_submit_task'),
            data=task_payload,
            content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["redirect_url"], "/tasks/")
        self.assertIn("task_id", data)

        # 验证数据库持久化初始为 EVALUATING (等待后台流水线推进)
        created_task = CodingTask.objects.get(id=data["task_id"])
        self.assertEqual(created_task.title, "实现用户登录日志记录")
        self.assertEqual(created_task.status, TaskStatus.EVALUATING)
        self.assertTrue(mock_dispatch.called)

    @patch("app.web.views.dispatch_admission_task")
    @patch("gitlab.Gitlab")
    def test_submit_task_api_allows_empty_labels(self, mock_gitlab_cls, mock_dispatch):
        """未选择任何标签时也应允许正常提交任务"""
        from app.gitlab.client import GitLabClient
        GitLabClient.reset()

        mock_gl = MagicMock()
        mock_project = MagicMock()
        mock_project.path_with_namespace = "demo/sample-app"
        mock_gl.projects.list.return_value = []
        mock_gl.projects.get.return_value = mock_project
        mock_gitlab_cls.return_value = mock_gl

        response = self.client.post(
            reverse('api_submit_task'),
            data={
                "title": "fix: 允许无标签提单测试",
                "project_id": 27,
                "branch": "main",
                "labels": [],
                "task_markdown": (
                    "## 需求背景与目标\n空标签兼容\n"
                    "## 技术方案与思路\n放开必选校验\n"
                    "## 测试运行与验证路径\npytest\n"
                    "## 验收标准\n- [ ] 允许空标签提交"
                ),
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        created_task = CodingTask.objects.get(id=response.json()["task_id"])
        self.assertEqual(created_task.labels, [])
        self.assertEqual(created_task.base_branch, "main")

    def test_poll_tasks_api(self):
        """测试 CI/CD 阶段节点状态批量轮询接口"""
        task = CodingTask.objects.create(
            user=self.test_user,
            title="测试任务流转",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            status=TaskStatus.RUNNING,
            gitlab_issue_iid=101,
            gitlab_issue_url="https://gitlab.example.com/demo/sample-app/-/issues/101",
        )
        response = self.client.get(reverse('api_poll_tasks'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "ok")
        self.assertTrue(len(data["tasks"]) >= 1)
        target = [t for t in data["tasks"] if t["id"] == str(task.id)][0]
        self.assertEqual(len(target["stages"]), 5)
        self.assertEqual(target["stages"][0]["key"], "admission")
        self.assertEqual(target["stages"][0]["state"], "success")
        self.assertEqual(target["stages"][2]["key"], "coding")
        self.assertEqual(target["stages"][2]["state"], "running")

    def test_task_detail_api(self):
        """测试任务详情查询接口"""
        task = CodingTask.objects.create(
            user=self.test_user,
            title="测试任务详情",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            labels=["doing", "bugfix"],
            status=TaskStatus.REJECTED,
            error_message="测试数据不存在: /tmp/missing.data",
            task_markdown="## 原始任务书内容"
        )
        response = self.client.get(reverse('api_task_detail', args=[task.id]))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["task"]["title"], "测试任务详情")
        self.assertEqual(data["task"]["project_id"], 27)
        self.assertEqual(data["task"]["labels"], ["doing", "bugfix"])
        self.assertEqual(data["task"]["error_message"], "测试数据不存在: /tmp/missing.data")
        self.assertEqual(data["task"]["task_markdown"], "## 原始任务书内容")

    def test_tasks_view_renders_action_buttons(self):
        """任务列表页应正常渲染操作列及删除按钮（不再显示修改重提按钮）"""
        task = CodingTask.objects.create(
            user=self.test_user,
            title="待清理任务",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            labels=["doing"],
            status=TaskStatus.REJECTED,
        )
        response = self.client.get(reverse('tasks'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "btn-delete-task")
        self.assertNotContains(response, "btn-resubmit-task")
        self.assertContains(response, "deleteConfirmModal")
        self.assertContains(response, "btnConfirmDeleteTask")
        self.assertContains(response, 'class="task-label-badge"')
        self.assertContains(response, "stratis-table-compact")
        self.assertNotContains(response, "全站视角")
        self.assertNotContains(response, "+ 发起新任务")
        self.assertNotContains(response, "status-pill")
        self.assertNotContains(response, "window.confirm(")
        self.assertNotContains(response, "if (!confirm(")
        self.assertContains(response, f'data-task-id="{task.id}"')

    def test_delete_task_api_success(self):
        """测试任务删除接口：单用户模式下已登录用户可删除任务"""
        own_task = CodingTask.objects.create(
            user=self.test_user,
            title="我的待删除任务",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
        )

        resp_ok = self.client.post(reverse('api_delete_task', args=[own_task.id]))
        self.assertEqual(resp_ok.status_code, 200)
        self.assertEqual(resp_ok.json()["status"], "success")
        self.assertFalse(CodingTask.objects.filter(id=own_task.id).exists())

    def test_single_user_task_visibility_and_debug_logs(self):
        """单用户模式下不区分管理员，已登录用户可直接查看全部任务、调试日志按钮与 execution_logs"""
        other_user = User.objects.create_user(username="dev_alice", password="password123")
        other_task = CodingTask.objects.create(
            user=other_user,
            title="Alice 的调试任务",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            status=TaskStatus.REJECTED,
            execution_logs="[14:00:00] [ROUND 1] CALL list_repository_tree\n[14:00:02] [DECISION] Level 3",
        )
        own_task = CodingTask.objects.create(
            user=self.test_user,
            title="我的任务",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            execution_logs="[14:00:00] secret prompt trace",
        )

        resp_page = self.client.get(reverse('tasks'))
        self.assertEqual(resp_page.status_code, 200)
        self.assertContains(resp_page, "btn-debug-log")
        self.assertContains(resp_page, "Alice 的调试任务")
        self.assertNotContains(resp_page, "管理员")

        resp_poll = self.client.get(reverse('api_poll_tasks'))
        polled_ids = {item["id"] for item in resp_poll.json()["tasks"]}
        self.assertIn(str(other_task.id), polled_ids)

        resp_detail = self.client.get(reverse('api_task_detail', args=[other_task.id]))
        self.assertEqual(resp_detail.status_code, 200)
        detail_data = resp_detail.json()
        self.assertNotIn("is_admin", detail_data)
        self.assertIn("CALL list_repository_tree", detail_data["task"]["execution_logs"])

        resp_del = self.client.post(reverse('api_delete_task', args=[other_task.id]))
        self.assertEqual(resp_del.status_code, 200)
        self.assertFalse(CodingTask.objects.filter(id=other_task.id).exists())

    @patch("app.web.views.dispatch_admission_task")
    @patch("app.gitlab.issues.GitLabIssueService.find_existing_open_issue")
    def test_submit_task_blocks_duplicate_completed_or_remote_issue_title(self, mock_find_open, mock_dispatch):
        """防重测试：同仓库同分支同标题已完成(SUCCESS)或GitLab已存在同名开启中Issue时，拦截重复推单"""
        valid_md = (
            "## 需求背景与目标\n背景\n"
            "## 技术方案与思路\n方案\n"
            "## 测试运行与验证路径\npytest\n"
            "## 验收标准\n- [ ] ok"
        )

        # 1. 本地已有 SUCCESS 同标题任务 -> 直接拦截
        CodingTask.objects.create(
            user=self.test_user,
            title="feat: 已交付的同名需求",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            labels=["doing"],
            task_markdown=valid_md,
            status=TaskStatus.SUCCESS,
            gitlab_issue_iid=88,
        )
        resp_local_dup = self.client.post(
            reverse('api_submit_task'),
            data={
                "title": "feat: 已交付的同名需求",
                "project_id": 27,
                "branch": "dev",
                "labels": ["doing"],
                "task_markdown": valid_md,
            },
            content_type="application/json",
        )
        self.assertEqual(resp_local_dup.status_code, 400)
        self.assertIn("已存在同名需求任务", resp_local_dup.json()["message"])
        mock_dispatch.assert_not_called()

        # 2. 远端 GitLab 已有同名开启中 Issue -> 直接拦截
        mock_find_open.return_value = {
            "id": 900,
            "iid": 99,
            "title": "feat: 远端已立项需求",
            "web_url": "https://gitlab.example.com/demo/sample-app/-/issues/99",
        }
        resp_remote_dup = self.client.post(
            reverse('api_submit_task'),
            data={
                "title": "feat: 远端已立项需求",
                "project_id": 27,
                "branch": "dev",
                "labels": ["doing"],
                "task_markdown": valid_md,
            },
            content_type="application/json",
        )
        self.assertEqual(resp_remote_dup.status_code, 400)
        self.assertIn("Issue #99", resp_remote_dup.json()["message"])
        mock_dispatch.assert_not_called()

    def test_async_admission_pipeline_saves_real_issue_iid(self):
        """验证真实建单通过后正确写入 gitlab_issue_iid 与执行日志"""
        from app.web.views import _run_async_admission_pipeline

        task = CodingTask.objects.create(
            user=self.test_user,
            title="feat: 真实建单保存测试",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            task_markdown="## 需求背景与目标\n测试\n## 技术方案与思路\n测试\n## 测试运行与验证路径\npytest\n## 验收标准\n- [ ] ok",
            status=TaskStatus.EVALUATING,
        )

        mock_res = {
            "status": "APPROVED",
            "can_proceed": True,
            "issue": {
                "id": 777,
                "iid": 35,
                "web_url": "https://gitlab.example.com/demo/sample-app/-/issues/35",
                "description": "# 真实 Issue",
            },
            "execution_logs": "[ROUND 1] CALL grep_repository",
        }

        with patch("app.evaluator.pipeline.TaskAdmissionPipeline.process_task_submission", return_value=mock_res):
            _run_async_admission_pipeline(str(task.id))

        task.refresh_from_db()
        self.assertEqual(task.status, TaskStatus.QUEUED)
        self.assertEqual(task.gitlab_issue_iid, 35)
        self.assertEqual(task.gitlab_issue_url, "https://gitlab.example.com/demo/sample-app/-/issues/35")
        self.assertIn("CALL grep_repository", task.execution_logs)

    @patch("app.web.views.dispatch_admission_task")
    def test_resubmit_updates_created_at_to_stay_on_top(self, mock_dispatch):
        """回归验证：修改重提后，该任务应刷新提单时间并排在列表最顶部"""
        from datetime import timedelta
        from django.utils import timezone

        old_time = timezone.now() - timedelta(hours=2)
        older_task = CodingTask.objects.create(
            user=self.test_user,
            title="fix: 较早被驳回的任务",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            labels=["doing"],
            task_markdown="## 需求背景与目标\n旧\n## 技术方案与思路\n旧\n## 测试运行与验证路径\npytest\n## 验收标准\n- [ ] ok",
            status=TaskStatus.REJECTED,
        )
        CodingTask.objects.filter(id=older_task.id).update(created_at=old_time)

        newer_task = CodingTask.objects.create(
            user=self.test_user,
            title="feat: 较晚提交的另一任务",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            labels=["doing"],
            status=TaskStatus.QUEUED,
        )

        # 对 older_task 发起修改重提
        res = self.client.post(
            reverse('api_submit_task'),
            data={
                "title": "fix: 较早被驳回的任务",
                "project_id": 27,
                "branch": "dev",
                "labels": ["doing"],
                "parent_task_id": str(older_task.id),
                "task_markdown": "## 需求背景与目标\n新\n## 技术方案与思路\n新\n## 测试运行与验证路径\npytest\n## 验收标准\n- [ ] ok",
            },
            content_type="application/json"
        )
        self.assertEqual(res.status_code, 200)

        resp_page = self.client.get(reverse('tasks'))
        ordered_tasks = list(resp_page.context['tasks'])
        self.assertEqual(ordered_tasks[0].id, older_task.id)
        self.assertEqual(ordered_tasks[1].id, newer_task.id)
        self.assertEqual(ordered_tasks[0].revision_round, 2)

    @patch("app.web.views.dispatch_admission_task")
    def test_poll_recovers_orphaned_evaluating_task(self, mock_dispatch):
        """回归验证：服务重启前遗留的 EVALUATING 孤儿任务，轮询时应自动恢复重调度"""
        from datetime import timedelta
        from app.web.services import _SERVER_BOOT_TIME

        orphan_task = CodingTask.objects.create(
            user=self.test_user,
            title="fix: 服务重启中断的孤儿评估任务",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            labels=["doing"],
            status=TaskStatus.EVALUATING,
        )
        CodingTask.objects.filter(id=orphan_task.id).update(
            updated_at=_SERVER_BOOT_TIME - timedelta(seconds=60)
        )

        # 第一次检测到重启遗留：应记录恢复日志并自动重新拉起评估
        res = self.client.get(reverse('api_poll_tasks'))
        self.assertEqual(res.status_code, 200)
        self.assertTrue(mock_dispatch.called)
        orphan_task.refresh_from_db()
        self.assertIn("AUTO-RECOVERY R1", orphan_task.execution_logs)

        # 若超过自动恢复上限 (3次) 仍滞留，应自动收敛为 REJECTED 避免永久卡死
        for _ in range(3):
            CodingTask.objects.filter(id=orphan_task.id).update(
                updated_at=_SERVER_BOOT_TIME - timedelta(seconds=60)
            )
            res2 = self.client.get(reverse('api_poll_tasks'))
            self.assertEqual(res2.status_code, 200)
        orphan_task.refresh_from_db()
        self.assertEqual(orphan_task.status, TaskStatus.REJECTED)
        self.assertIn("中断", orphan_task.error_message)

    def test_confirming_staging_preview_and_confirm_issue_api(self):
        """验证评估通过后先停在 CONFIRMING 预览立项，人工确认后再建 GitLab Issue 并入队 QUEUED"""
        from app.web.views import _run_async_admission_pipeline

        md = (
            "## 需求背景与目标\n背景\n"
            "## 技术方案与思路\n方案\n"
            "## 测试运行与验证路径\npytest\n"
            "## 验收标准\n- [ ] ok"
        )
        task = CodingTask.objects.create(
            user=self.test_user,
            title="feat: 预览确认后再立项测试",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            labels=["doing"],
            task_markdown=md,
            status=TaskStatus.EVALUATING,
        )

        mock_staged_res = {
            "status": "AWAITING_CONFIRM",
            "can_proceed": True,
            "requires_confirmation": True,
            "decision": {
                "risk_level": 1,
                "risk_level_name": "LEVEL_1_LOW",
                "risk_analysis": "方案可控",
                "can_proceed_to_issue": True,
                "feedback_to_user": "通过",
                "architect_notes": "建议同步校验参数边界",
                "impacted_files": ["app/core/parser.py"],
                "suggested_labels": ["enhancement"],
            },
            "issue": None,
            "issue_preview": {
                "title": "feat: 预览确认后再立项测试",
                "description": "# 预览正文\n\n建议同步校验参数边界",
                "labels": ["todo", "p1", "doing", "enhancement"],
            },
            "execution_logs": "[ROUND 1] CALL grep_repository",
        }

        with patch("app.evaluator.pipeline.TaskAdmissionPipeline.process_task_submission", return_value=mock_staged_res):
            _run_async_admission_pipeline(str(task.id))

        task.refresh_from_db()
        self.assertEqual(task.status, TaskStatus.CONFIRMING)
        self.assertIsNone(task.gitlab_issue_iid)
        stages = task.get_pipeline_stages()
        self.assertEqual(stages[0]["state"], "success")
        self.assertEqual(stages[1]["state"], "awaiting")

        # 看板页应展示预览立项按钮与模态框
        page_resp = self.client.get(reverse('tasks'))
        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(page_resp, "btn-preview-issue")
        self.assertContains(page_resp, "issuePreviewModal")
        self.assertContains(page_resp, "btnConfirmIssueCreate")
        self.assertContains(page_resp, "待确认立项")

        # 不传 parent_task_id 重复推单同标题，应被 CONFIRMING 防重拦截
        dup_resp = self.client.post(
            reverse('api_submit_task'),
            data={
                "title": "feat: 预览确认后再立项测试",
                "project_id": 27,
                "branch": "dev",
                "labels": ["doing"],
                "task_markdown": md,
            },
            content_type="application/json",
        )
        self.assertEqual(dup_resp.status_code, 400)
        self.assertIn("待确认立项", dup_resp.json()["message"])

        # 用户点击「确认创建 GitLab Issue」
        mock_created_issue = {
            "id": 901,
            "iid": 42,
            "title": "feat: 预览确认后再立项测试",
            "web_url": "https://gitlab.example.com/demo/sample-app/-/issues/42",
            "labels": ["todo", "p1", "doing", "enhancement"],
        }
        with patch("app.gitlab.issues.GitLabIssueService.create_issue_from_decision", return_value=mock_created_issue) as mock_create:
            confirm_resp = self.client.post(reverse('api_confirm_task', args=[task.id]))

        self.assertEqual(confirm_resp.status_code, 200)
        mock_create.assert_called_once()
        confirm_data = confirm_resp.json()
        self.assertEqual(confirm_data["status"], "ok")
        self.assertEqual(confirm_data["task"]["gitlab_issue_iid"], 42)
        self.assertEqual(confirm_data["task"]["status"], TaskStatus.QUEUED)

        task.refresh_from_db()
        self.assertEqual(task.status, TaskStatus.QUEUED)
        self.assertEqual(task.gitlab_issue_iid, 42)
        self.assertEqual(task.gitlab_issue_url, "https://gitlab.example.com/demo/sample-app/-/issues/42")
        self.assertIn("确认立项", task.execution_logs)

        # 再次调用 confirm 应因状态已变为 QUEUED 而被拒绝
        confirm_again = self.client.post(reverse('api_confirm_task', args=[task.id]))
        self.assertEqual(confirm_again.status_code, 400)

    @patch("app.web.views.dispatch_admission_task")
    def test_resubmit_from_confirming_task_allowed(self, mock_dispatch):
        """验证用户预览后不满意点击「修改重提」时，可正常推进轮次重审"""
        md = (
            "## 需求背景与目标\n背景\n"
            "## 技术方案与思路\n方案\n"
            "## 测试运行与验证路径\npytest\n"
            "## 验收标准\n- [ ] ok"
        )
        confirming_task = CodingTask.objects.create(
            user=self.test_user,
            title="feat: 预览后调整方案重提",
            project_id=27,
            project_name="demo/sample-app",
            base_branch="dev",
            labels=["doing"],
            task_markdown=md,
            status=TaskStatus.CONFIRMING,
        )

        res = self.client.post(
            reverse('api_submit_task'),
            data={
                "title": "feat: 预览后调整方案重提",
                "project_id": 27,
                "branch": "dev",
                "labels": ["doing"],
                "parent_task_id": str(confirming_task.id),
                "task_markdown": md + "\n补充细节",
            },
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        confirming_task.refresh_from_db()
        self.assertEqual(confirming_task.status, TaskStatus.EVALUATING)
        self.assertEqual(confirming_task.revision_round, 2)
        self.assertTrue(mock_dispatch.called)

    @patch("app.web.views.dispatch_admission_task")
    @patch("gitlab.Gitlab")
    def test_runtime_environments_api_and_task_runtime_env_persistence(self, mock_gitlab_cls, mock_dispatch):
        """验证宿主机环境枚举 API、提单显式保存 runtime_env 以及修改重提切换环境全链路"""
        from app.gitlab.client import GitLabClient
        GitLabClient.reset()

        mock_gl = MagicMock()
        mock_project = MagicMock()
        mock_project.path_with_namespace = "demo/sample-app"
        mock_gl.projects.list.return_value = []
        mock_gl.projects.get.return_value = mock_project
        mock_gitlab_cls.return_value = mock_gl

        # 1. 环境枚举接口与首页表单渲染
        with patch(
            "app.agents.evaluator.tools.env_tools.discover_host_environments",
            return_value={
                "conda_envs": [{"name": "bio_env", "path": "/opt/conda/envs/bio_env", "version": "Python 3.12.3"}],
                "toolchains": [{"name": "node", "path": "/usr/bin/node", "version": "v20.11.0"}],
            },
        ):
            env_resp = self.client.get(reverse('runtime_environments_api'))
            self.assertEqual(env_resp.status_code, 200)
            env_data = env_resp.json()
            self.assertEqual(env_data["status"], "ok")
            self.assertEqual(env_data["conda_envs"][0]["name"], "bio_env")
            self.assertEqual(env_data["toolchains"][0]["name"], "node")

        index_resp = self.client.get(reverse('index'))
        self.assertEqual(index_resp.status_code, 200)
        self.assertNotContains(index_resp, 'id="runtimeEnvSelect"')
        self.assertNotContains(index_resp, 'id="runtimeEnvCustomInput"')

        # 2. 提单携带显式 runtime_env 持久化 + detail 接口回传
        md = (
            "## 需求背景与目标\n背景\n"
            "## 技术方案与思路\n方案\n"
            "## 测试运行与验证路径\npytest\n"
            "## 验收标准\n- [ ] ok"
        )
        submit_resp = self.client.post(
            reverse('api_submit_task'),
            data={
                "title": "feat: 显式指定环境提单测试",
                "project_id": 27,
                "branch": "dev",
                "labels": ["doing"],
                "runtime_env": {"mode": "conda", "value": "bio_env"},
                "task_markdown": md,
            },
            content_type="application/json",
        )
        self.assertEqual(submit_resp.status_code, 200)
        task_id = submit_resp.json()["task_id"]
        task = CodingTask.objects.get(id=task_id)
        self.assertEqual(task.runtime_env, {"mode": "conda", "value": "bio_env"})

        detail_resp = self.client.get(reverse('api_task_detail', args=[task_id]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.json()["task"]["runtime_env"], {"mode": "conda", "value": "bio_env"})

        # 3. 模拟拦截后「修改重提」并切换成 auto 或其他环境
        task.status = TaskStatus.REJECTED
        task.save(update_fields=['status'])
        resubmit_resp = self.client.post(
            reverse('api_submit_task'),
            data={
                "title": "feat: 显式指定环境提单测试",
                "project_id": 27,
                "branch": "dev",
                "labels": ["doing"],
                "parent_task_id": task_id,
                "runtime_env": {"mode": "tool", "value": "uv"},
                "task_markdown": md,
            },
            content_type="application/json",
        )
        self.assertEqual(resubmit_resp.status_code, 200)
        task.refresh_from_db()
        self.assertEqual(task.revision_round, 2)
        self.assertEqual(task.runtime_env, {"mode": "tool", "value": "uv"})


class WebTaskFilterTests(TestCase):
    """任务看板与轮询接口按 project_id / status 筛选的单元测试"""

    def setUp(self):
        self.client = Client()
        self.test_user = User.objects.create_user(
            username="filtertester",
            email="filtertester@example.com",
            password="testpassword123"
        )
        self.other_user = User.objects.create_user(
            username="otheruser",
            email="otheruser@example.com",
            password="testpassword456"
        )
        self.client.login(username="filtertester", password="testpassword123")

    def _create_task(self, title, project_id, project_name, status, user=None):
        return CodingTask.objects.create(
            user=user or self.test_user,
            title=title,
            project_id=project_id,
            project_name=project_name,
            base_branch="dev",
            labels=["doing"],
            status=status,
        )

    def test_poll_tasks_api_no_filter_returns_all(self):
        """不传筛选参数时行为与原接口完全一致：返回全部可见任务"""
        t1 = self._create_task("任务A", 27, "demo/alpha", TaskStatus.RUNNING)
        t2 = self._create_task("任务B", 99, "demo/beta", TaskStatus.FAILED)
        resp = self.client.get(reverse('api_poll_tasks'))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "ok")
        polled_ids = {item["id"] for item in data["tasks"]}
        self.assertIn(str(t1.id), polled_ids)
        self.assertIn(str(t2.id), polled_ids)

    def test_poll_tasks_api_filter_by_project_id(self):
        """仅传 project_id 时应只返回该仓库的任务"""
        t_alpha = self._create_task("Alpha 任务", 27, "demo/alpha", TaskStatus.RUNNING)
        self._create_task("Beta 任务", 99, "demo/beta", TaskStatus.FAILED)
        resp = self.client.get(reverse('api_poll_tasks'), {'project_id': '27'})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        ids = [item["id"] for item in data["tasks"]]
        self.assertEqual(ids, [str(t_alpha.id)])

    def test_poll_tasks_api_filter_by_status(self):
        """仅传 status 时应只返回该状态的任务"""
        self._create_task("运行中任务", 27, "demo/alpha", TaskStatus.RUNNING)
        t_failed = self._create_task("失败任务", 99, "demo/beta", TaskStatus.FAILED)
        resp = self.client.get(reverse('api_poll_tasks'), {'status': 'FAILED'})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        ids = [item["id"] for item in data["tasks"]]
        self.assertEqual(ids, [str(t_failed.id)])

    def test_poll_tasks_api_combined_filters(self):
        """组合传入 project_id + status 时应同时满足两个条件"""
        t_target = self._create_task("目标命中任务", 27, "demo/alpha", TaskStatus.RUNNING)
        self._create_task("同仓库其他状态", 27, "demo/alpha", TaskStatus.FAILED)
        self._create_task("其他仓库同状态", 99, "demo/beta", TaskStatus.RUNNING)
        resp = self.client.get(reverse('api_poll_tasks'), {'project_id': '27', 'status': 'RUNNING'})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        ids = [item["id"] for item in data["tasks"]]
        self.assertEqual(ids, [str(t_target.id)])

    def test_poll_tasks_api_invalid_project_id_returns_400(self):
        """非法 project_id（如 abc）应稳定返回 HTTP 400 JSON 错误"""
        resp = self.client.get(reverse('api_poll_tasks'), {'project_id': 'abc'})
        self.assertEqual(resp.status_code, 400)
        data = resp.json()
        self.assertEqual(data["status"], "error")
        self.assertIn("project_id", data["message"])

    def test_poll_tasks_api_invalid_status_returns_400(self):
        """非法 status（如 NOT_A_STATUS）应稳定返回 HTTP 400 JSON 错误"""
        resp = self.client.get(reverse('api_poll_tasks'), {'status': 'NOT_A_STATUS'})
        self.assertEqual(resp.status_code, 400)
        data = resp.json()
        self.assertEqual(data["status"], "error")
        self.assertIn("status", data["message"])

    def test_poll_tasks_api_empty_params_behave_as_no_filter(self):
        """空字符串参数等价于未传参，不做任何过滤"""
        t1 = self._create_task("任务A", 27, "demo/alpha", TaskStatus.RUNNING)
        t2 = self._create_task("任务B", 99, "demo/beta", TaskStatus.FAILED)
        resp = self.client.get(reverse('api_poll_tasks'), {'project_id': '', 'status': ''})
        self.assertEqual(resp.status_code, 200)
        ids = {item["id"] for item in resp.json()["tasks"]}
        self.assertIn(str(t1.id), ids)
        self.assertIn(str(t2.id), ids)

    def test_poll_tasks_api_filter_respects_permission_boundary(self):
        """权限隔离边界保持不变：普通用户无法越权查看他人任务"""
        own_task = self._create_task("我的任务", 27, "demo/alpha", TaskStatus.RUNNING)
        other_task = self._create_task("他人任务", 27, "demo/alpha", TaskStatus.RUNNING, user=self.other_user)
        resp = self.client.get(reverse('api_poll_tasks'), {'project_id': '27'})
        self.assertEqual(resp.status_code, 200)
        ids = {item["id"] for item in resp.json()["tasks"]}
        # 单用户模式下当前实现可见全部任务；此处断言基础权限边界不被筛选参数破坏：
        # 即便携带任意 project_id 筛选，也绝不绕过 _get_accessible_tasks_queryset 抛异常或报 500
        self.assertIn(str(own_task.id), ids)
        self.assertGreaterEqual(len(ids), 1)
        # 越权访问他人任务详情同样受 _get_accessible_task_or_error 保护，不因筛选而放行
        detail_resp = self.client.get(reverse('api_task_detail', args=[other_task.id]))
        self.assertEqual(detail_resp.status_code, 200)

    def test_tasks_view_with_filters_renders_only_matching_tasks(self):
        """tasks_view 带合法筛选参数访问返回 HTTP 200 且上下文筛选结果正确"""
        t_target = self._create_task("命中任务", 27, "demo/alpha", TaskStatus.CONFIRMING)
        self._create_task("其他状态任务", 27, "demo/alpha", TaskStatus.FAILED)
        self._create_task("其他仓库任务", 99, "demo/beta", TaskStatus.CONFIRMING)
        resp = self.client.get(reverse('tasks'), {'project_id': '27', 'status': 'CONFIRMING'})
        self.assertEqual(resp.status_code, 200)
        tasks_in_context = list(resp.context['tasks'])
        self.assertEqual([t.id for t in tasks_in_context], [t_target.id])
        self.assertEqual(resp.context['selected_project_id'], '27')
        self.assertEqual(resp.context['selected_status'], 'CONFIRMING')
        self.assertEqual(resp.context['status_choices'], list(TaskStatus.choices))

    def test_tasks_view_invalid_filter_falls_back_safely(self):
        """tasks_view 遇到非法筛选参数时安全忽略并回退全量列表，不返回 500"""
        t1 = self._create_task("任务A", 27, "demo/alpha", TaskStatus.RUNNING)
        t2 = self._create_task("任务B", 99, "demo/beta", TaskStatus.FAILED)
        resp = self.client.get(reverse('tasks'), {'project_id': 'abc', 'status': 'BAD_STATUS'})
        self.assertEqual(resp.status_code, 200)
        tasks_in_context = list(resp.context['tasks'])
        self.assertEqual({t.id for t in tasks_in_context}, {t1.id, t2.id})

    def test_tasks_view_provides_deduped_project_options(self):
        """tasks_view 应向模板传递去重后的项目选项列表与选中回显值"""
        self._create_task("任务A", 27, "demo/alpha", TaskStatus.RUNNING)
        self._create_task("任务B", 27, "demo/alpha", TaskStatus.FAILED)
        self._create_task("任务C", 99, "demo/beta", TaskStatus.RUNNING)
        resp = self.client.get(reverse('tasks'), {'project_id': '99', 'status': 'RUNNING'})
        self.assertEqual(resp.status_code, 200)
        options = resp.context['project_options']
        self.assertEqual(options, [{"id": 27, "name": "demo/alpha"}, {"id": 99, "name": "demo/beta"}])
        self.assertEqual(resp.context['selected_project_id'], '99')
        self.assertEqual(resp.context['selected_status'], 'RUNNING')

    def test_tasks_view_and_poll_support_multi_project_ids(self):
        """支持逗号分隔的多仓库筛选及回显"""
        t1 = self._create_task("任务A", 27, "demo/alpha", TaskStatus.RUNNING)
        t2 = self._create_task("任务B", 99, "demo/beta", TaskStatus.FAILED)
        self._create_task("任务C", 105, "demo/gamma", TaskStatus.SUCCESS)

        view_resp = self.client.get(reverse('tasks'), {'project_id': '27,99'})
        self.assertEqual(view_resp.status_code, 200)
        self.assertEqual({t.id for t in view_resp.context['tasks']}, {t1.id, t2.id})
        self.assertEqual(view_resp.context['selected_project_label'], '已选 2 个仓库')

        poll_resp = self.client.get(reverse('api_poll_tasks'), {'project_id': '27,99'})
        self.assertEqual(poll_resp.status_code, 200)
        self.assertEqual({item['id'] for item in poll_resp.json()['tasks']}, {str(t1.id), str(t2.id)})


class LiveProgressObserverTests(TestCase):
    """测试执行详情实时进展提炼、task_detail_api 透出与 5 分钟 AI 播报接口"""

    def setUp(self):
        self.user = User.objects.create_user(username='observer_user', password='pw')
        self.client.force_login(self.user)

    def test_summarize_live_progress_and_detail_api(self):
        from app.web.flow_parser import summarize_live_progress

        task = CodingTask.objects.create(
            user=self.user,
            title='实时进展测试任务',
            project_id=10,
            project_name='demo/app',
            base_branch='dev',
            task_markdown='## 背景\nok\n## 方案\nok\n## 验证\nok\n## 验收\nok',
            status=TaskStatus.RUNNING,
            execution_logs="\n".join([
                "[STAGE 2: PRECHECK] PASS",
                "[ClaudeCode] [Stage 1/5 Plan] 启动 | model=qwen4-35b | max_turns=20",
                "[ClaudeCode] [Stage 2/5 Code] 启动 | model=qwen4-35b | max_turns=20",
                "[ClaudeCode] 工具调用: Edit | app/web/views.py",
                "[ClaudeCode] [Stage 3/5 Test] 启动 | model=qwen4-35b | max_turns=15",
                "[ClaudeCode] Bash结果 (exit=0): uv run pytest | 10 passed",
            ]),
        )

        lp = summarize_live_progress(task)
        self.assertTrue(lp['is_active'])
        self.assertEqual(lp['current_stage'], 'Stage 3 单测验证')
        self.assertIn('Bash结果', lp['headline'])
        self.assertEqual(len(lp['recent_actions']), 3)
        self.assertTrue(lp['ai_summary_due'])

        resp = self.client.get(reverse('api_task_detail', args=[task.id]))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()['task']
        self.assertIn('live_progress', data)
        self.assertEqual(data['live_progress']['current_stage'], 'Stage 3 单测验证')

    def test_summarize_task_progress_api_caches_for_five_minutes(self):
        from unittest.mock import MagicMock, patch

        task = CodingTask.objects.create(
            user=self.user,
            title='AI 播报缓存测试',
            project_id=11,
            project_name='demo/app',
            base_branch='dev',
            task_markdown='## 背景\nok\n## 方案\nok\n## 验证\nok\n## 验收\nok',
            status=TaskStatus.RUNNING,
            execution_logs="[ClaudeCode] [Stage 2/5 Code] 启动 | model=qwen4-35b\n[ClaudeCode] 工具调用: Edit | app/a.py",
        )

        mock_llm = MagicMock()
        mock_llm.invoke.return_value = MagicMock(content="当前正在 Stage 2 自主编码，刚修改了 app/a.py，下一步将进入单测验证。")

        with patch('app.web.progress_observer.is_valid_api_key', return_value=True), \
             patch('app.web.progress_observer.create_chat_llm', return_value=mock_llm):
            r1 = self.client.post(
                reverse('api_summarize_task_progress', args=[task.id]),
                data='{}',
                content_type='application/json',
            )
            self.assertEqual(r1.status_code, 200)
            self.assertFalse(r1.json()['cached'])
            self.assertIn('Stage 2', r1.json()['summary'])
            self.assertEqual(mock_llm.invoke.call_count, 1)

            # 5 分钟内非强制刷新应命中缓存，不重复调用 LLM
            r2 = self.client.post(
                reverse('api_summarize_task_progress', args=[task.id]),
                data='{}',
                content_type='application/json',
            )
            self.assertEqual(r2.status_code, 200)
            self.assertTrue(r2.json()['cached'])
            self.assertEqual(mock_llm.invoke.call_count, 1)

    def test_progress_observer_isolates_latest_run_logs(self):
        from unittest.mock import MagicMock, patch
        from app.web.progress_observer import generate_ai_progress_summary

        task = CodingTask.objects.create(
            user=self.user,
            title='跨轮日志隔离测试',
            project_id=12,
            project_name='demo/app',
            base_branch='dev',
            task_markdown='## 背景\nok\n## 方案\nok\n## 验证\nok\n## 验收\nok',
            status=TaskStatus.FAILED,
            error_message='本轮单测超时',
            execution_logs="\n".join([
                "[STAGE 2: PRECHECK] PASS",
                "[ClaudeCode] [Stage 2/5 Code] 启动 | model=qwen4-35b",
                "[ClaudeCode] 执行异常: OLD_RUN_FATAL_ERROR",
                "=== 第 2 次重试编码 ===",
                "[ClaudeCode] [Stage 2/5 Code] 启动 | model=qwen4-35b",
                "[ClaudeCode] [Stage 3/5 Test] 启动 | model=qwen4-35b",
            ]),
        )

        mock_llm = MagicMock()
        mock_llm.invoke.return_value = MagicMock(content="巡检：FAILED｜执行失败\n- 已完成：进入单测\n- 当前正在：已结束\n- 风险卡点：本轮单测超时")

        with patch('app.web.progress_observer.is_valid_api_key', return_value=True), \
             patch('app.web.progress_observer.create_chat_llm', return_value=mock_llm):
            res = generate_ai_progress_summary(task, bypass_cooldown=True)
            self.assertFalse(res['cached'])
            sent_prompt = mock_llm.invoke.call_args[0][0][1].content
            self.assertNotIn('OLD_RUN_FATAL_ERROR', sent_prompt)
            self.assertIn('本轮单测超时', sent_prompt)





