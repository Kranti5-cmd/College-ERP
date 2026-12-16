from datetime import datetime

from django.core.management.base import BaseCommand

from hostel.services import generate_monthly_invoices


class Command(BaseCommand):
    help = "Generate monthly hostel fee invoices for active hostel residents."

    def add_arguments(self, parser):
        parser.add_argument("--month", help="Optional YYYY-MM billing month")

    def handle(self, *args, **opts):
        target = None
        if opts.get("month"):
            target = datetime.strptime(opts["month"] + "-01", "%Y-%m-%d").date()
        created, skipped = generate_monthly_invoices(target_month=target)
        self.stdout.write(self.style.SUCCESS(f"Monthly hostel billing: {created} created, {skipped} skipped."))
