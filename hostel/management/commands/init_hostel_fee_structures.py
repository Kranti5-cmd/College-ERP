from django.core.management.base import BaseCommand

from hostel.services import ensure_configurable_fee_structures


class Command(BaseCommand):
    help = "Create configurable hostel fee structures (Single, 2, 3, 4 Sharing) with 0.00 amounts if missing."

    def add_arguments(self, parser):
        parser.add_argument("--academic-year", default=None, help="Academic year, e.g. 2026-2027.")

    def handle(self, *args, **options):
        created = ensure_configurable_fee_structures(academic_year=options.get("academic_year"))
        self.stdout.write(
            self.style.SUCCESS(f"Configurable hostel fee structures ready ({created} created).")
        )
