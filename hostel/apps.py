from django.apps import AppConfig


class HostelConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "hostel"
    verbose_name = "Hostel Management"

    def ready(self):
        from django.db.models.signals import post_save
        from cms.models import Payment
        from .models import sync_hostel_payment_from_cms

        post_save.connect(sync_hostel_payment_from_cms, sender=Payment, dispatch_uid="hostel_sync_payment")
