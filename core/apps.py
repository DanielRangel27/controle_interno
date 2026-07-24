from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self) -> None:
        from . import process_backup_signals
        from .services.supabase_auto_sync import start_auto_sync

        process_backup_signals.connect_process_backup_signals()
        start_auto_sync()
