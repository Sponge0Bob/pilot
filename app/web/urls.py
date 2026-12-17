from django.urls import path
from . import views

urlpatterns = [
    path('', views.index_view, name='index'),
    path('tasks/', views.tasks_view, name='tasks'),
    path('login/', views.login_view, name='login'),
    path('register/', views.register_view, name='register'),
    path('logout/', views.logout_view, name='logout'),
    path('api/projects/<int:project_id>/labels/', views.project_labels_api, name='project_labels_api'),
    path('api/projects/<int:project_id>/branches/', views.project_branches_api, name='project_branches_api'),
    path('api/runtime/environments/', views.runtime_environments_api, name='runtime_environments_api'),
    path('api/tasks/submit/', views.submit_task_api, name='api_submit_task'),
    path('api/tasks/poll/', views.poll_tasks_api, name='api_poll_tasks'),
    path('api/tasks/<uuid:task_id>/detail/', views.task_detail_api, name='api_task_detail'),
    path('api/tasks/<uuid:task_id>/summarize/', views.summarize_task_progress_api, name='api_summarize_task_progress'),
    path('api/tasks/<uuid:task_id>/confirm/', views.confirm_task_issue_api, name='api_confirm_task'),
    path('api/tasks/<uuid:task_id>/start/', views.start_task_api, name='api_start_task'),
    path('api/tasks/<uuid:task_id>/cancel/', views.cancel_task_api, name='api_cancel_task'),
    path('api/tasks/<uuid:task_id>/retry/', views.retry_task_api, name='api_retry_task'),
    path('api/tasks/<uuid:task_id>/create-mr/', views.create_task_mr_api, name='api_create_task_mr'),
    path('api/tasks/<uuid:task_id>/delete/', views.delete_task_api, name='api_delete_task'),
]
