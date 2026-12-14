import uuid
from django.db import models
from django.contrib.auth.models import User


class TaskStatus(models.TextChoices):
    PENDING = "PENDING", "待评估"
    EVALUATING = "EVALUATING", "AI评估中"
    REJECTED = "REJECTED", "评估驳回"
    CONFIRMING = "CONFIRMING", "待确认立项"
    QUEUED = "QUEUED", "已建单排队"
    RUNNING = "RUNNING", "AI编码中"
    TESTING = "TESTING", "自愈走查中"
    NEEDS_HUMAN = "NEEDS_HUMAN", "待人工介入"
    SUCCESS = "SUCCESS", "已发起MR"
    FAILED = "FAILED", "任务失败"


class CodingTask(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="tasks", verbose_name="提单人")
    title = models.CharField(max_length=200, verbose_name="需求标题")
    project_id = models.IntegerField(verbose_name="GitLab项目ID")
    project_name = models.CharField(max_length=150, verbose_name="项目名称")
    base_branch = models.CharField(max_length=100, default="dev", verbose_name="基准分支")
    labels = models.JSONField(default=list, blank=True, verbose_name="标签列表")
    runtime_env = models.JSONField(default=dict, blank=True, verbose_name="运行环境配置")
    task_markdown = models.TextField(verbose_name="需求任务书(Task.md)")

    # 状态流转与 AI 评估
    status = models.CharField(
        max_length=30,
        choices=TaskStatus.choices,
        default=TaskStatus.QUEUED,
        verbose_name="任务状态"
    )
    evaluation_result = models.JSONField(default=dict, blank=True, verbose_name="AI评估详情")

    # GitLab 联动产物
    gitlab_issue_iid = models.IntegerField(null=True, blank=True, verbose_name="GitLab Issue 编号")
    gitlab_issue_url = models.URLField(max_length=500, blank=True, default="", verbose_name="GitLab Issue 链接")
    gitlab_mr_iid = models.IntegerField(null=True, blank=True, verbose_name="GitLab MR 编号")
    gitlab_mr_url = models.URLField(max_length=500, blank=True, default="", verbose_name="GitLab MR 链接")
    target_branch = models.CharField(max_length=150, blank=True, default="", verbose_name="任务工作分支")

    # 运行监控与日志
    parent_task = models.ForeignKey(
        'self',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="revisions",
        verbose_name="上一轮关联任务"
    )
    revision_round = models.IntegerField(default=1, verbose_name="修正轮次")
    retry_count = models.IntegerField(default=0, verbose_name="重试次数")
    cancel_requested = models.BooleanField(default=False, verbose_name="是否请求中止")
    token_usage = models.JSONField(default=dict, blank=True, verbose_name="Token消耗统计")
    coder_preview = models.JSONField(default=dict, blank=True, verbose_name="编码预览与走查产物")
    error_message = models.TextField(blank=True, default="", verbose_name="错误或驳回原因")
    execution_logs = models.TextField(blank=True, default="", verbose_name="执行日志")

    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "ab_coding_task"
        ordering = ["-created_at"]
        verbose_name = "研发任务"
        verbose_name_plural = "研发任务列表"

    def get_pipeline_stages(self):
        """计算当前任务在 5 大核心主阶段的 CI/CD 节点流转状态"""
        stages = [
            {"key": "admission", "name": "审查", "state": "pending", "desc": "物理探查与架构师代码审查"},
            {"key": "issue", "name": "立项", "state": "pending", "desc": "GitLab 自动立项与打标"},
            {"key": "coding", "name": "编码", "state": "pending", "desc": "AI 自主编码与重构"},
            {"key": "testing", "name": "验证", "state": "pending", "desc": "自反思单测与静态走查"},
            {"key": "mr", "name": "交付", "state": "pending", "desc": "机器人发起 Merge Request"},
        ]

        if self.status == TaskStatus.EVALUATING:
            stages[0]["state"] = "running"
        elif self.status == TaskStatus.REJECTED:
            stages[0]["state"] = "failed"
            stages[0]["desc"] = self.error_message or "前置检查或方案冲突拦截"
        elif self.status == TaskStatus.CONFIRMING:
            stages[0]["state"] = "success"
            stages[0]["desc"] = "架构师代码走查通过"
            stages[1]["state"] = "awaiting"
            stages[1]["desc"] = "待确认立项，确认后进入排队"
        elif self.status == TaskStatus.QUEUED:
            stages[0]["state"] = "success"
            stages[1]["state"] = "success"
            if self.gitlab_issue_iid:
                stages[1]["desc"] = f"已建立 Issue #{self.gitlab_issue_iid}，等待开始编码"
            else:
                stages[1]["desc"] = "已建单排队，等待开始编码"
        elif self.status == TaskStatus.RUNNING:
            stages[0]["state"] = "success"
            stages[1]["state"] = "success"
            stages[2]["state"] = "running"
        elif self.status == TaskStatus.TESTING:
            stages[0]["state"] = "success"
            stages[1]["state"] = "success"
            stages[2]["state"] = "success"
            stages[3]["state"] = "running"
            stages[3]["desc"] = "自反思单测与静态走查中"
        elif self.status == TaskStatus.NEEDS_HUMAN:
            stages[0]["state"] = "success"
            stages[1]["state"] = "success"
            stages[2]["state"] = "success"
            stages[3]["state"] = "failed"
            stages[3]["desc"] = self.error_message or "需要人工补充信息或介入"
        elif self.status == TaskStatus.SUCCESS:
            for s in stages:
                s["state"] = "success"
            if self.gitlab_mr_iid:
                stages[4]["desc"] = f"已发起 MR !{self.gitlab_mr_iid}"
            elif isinstance(self.coder_preview, dict) and self.coder_preview.get("diff_patch"):
                stages[4]["desc"] = "本地编码与走查预览就绪"
        elif self.status == TaskStatus.FAILED:
            stages[0]["state"] = "success"
            stages[1]["state"] = "success" if self.gitlab_issue_iid else "failed"
            stages[2]["state"] = "success" if self.target_branch else "failed"
            stages[3]["state"] = "failed" if self.target_branch else "pending"
            stages[3]["desc"] = self.error_message or "测试未通过或执行失败"

        return stages

    def __str__(self):
        return f"[{self.get_status_display()}] {self.title}"


class PlatformSetting(models.Model):
    """平台运行时持久化配置"""
    key = models.CharField(max_length=100, primary_key=True, verbose_name="配置键")
    value = models.CharField(max_length=500, verbose_name="配置值")
    updated_by = models.CharField(max_length=150, blank=True, default="", verbose_name="最后修改人")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "ab_platform_setting"
        verbose_name = "平台运行时配置"
        verbose_name_plural = "平台运行时配置列表"

    def __str__(self):
        return f"{self.key}={self.value}"
