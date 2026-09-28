from django.apps import AppConfig


class AdminPanelConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.adminpanel"
    label = "adminpanel"
    verbose_name = "پنل مدیریت"

    def ready(self) -> None:
        """Register the inline approval buttons (``[✅ تایید] [❌ رد]``)."""
        from . import callbacks  # noqa: F401
