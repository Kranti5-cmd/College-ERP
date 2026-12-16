from django.core.management.base import BaseCommand

from hostel.services import send_hostel_fee_reminders


class Command(BaseCommand):
    help = "Send before-due, on-due, and overdue hostel fee reminders."

    def handle(self, *args, **opts):
        sent = send_hostel_fee_reminders()
        self.stdout.write(self.style.SUCCESS(f"Hostel fee reminders sent: {sent}"))
