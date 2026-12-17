from django.apps import AppConfig


def _enable_sqlite_wal(sender, connection, **kwargs):
    if getattr(connection, "vendor", "") == "sqlite":
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA busy_timeout=30000;")


class WebConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'app.web'
    verbose_name = '业务与任务管理'

    def ready(self) -> None:
        from django.db.backends.signals import connection_created

        connection_created.connect(_enable_sqlite_wal, dispatch_uid="abpilot_sqlite_wal")
