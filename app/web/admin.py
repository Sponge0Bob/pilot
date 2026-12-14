from django.contrib import admin
from .models import CodingTask


@admin.register(CodingTask)
class CodingTaskAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "project_name", "base_branch", "status", "gitlab_issue_iid", "created_at")
    list_filter = ("status", "project_name", "base_branch")
    search_fields = ("title", "user__username", "gitlab_issue_iid")
    readonly_fields = ("id", "created_at", "updated_at")
