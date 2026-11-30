"""
Reset operational data to 0 for Principal and Faculty dashboard testing.

    python manage.py reset_testing_data

Clears students, faculty profiles, attendance, fees/invoices/payments, exams/marks,
applications, placements, leaves/payroll, notifications, and audit logs, and unassigns
faculty from subjects and timetable slots. Preserves login accounts, departments,
courses, batches, subjects, fee structures, scholarships, and website content.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import AuditLog, Notification
from cms import models as m

OPERATIONAL_MODELS = (
    m.PlacementApplication,
    m.PlacementDrive,
    m.JobPosting,
    m.PlacementProfile,
    m.Company,
    m.Revaluation,
    m.Mark,
    m.ExamSchedule,
    m.Exam,
    m.Refund,
    m.Payment,
    m.Invoice,
    m.AttendanceRecord,
    m.AttendanceSession,
    m.FacultyAttendance,
    m.Payroll,
    m.PerformanceReview,
    m.LeaveRequest,
    m.FacultyProfile,
    m.ApplicationDocument,
    m.Application,
    m.Student,
    AuditLog,
    Notification,
)


class Command(BaseCommand):
    help = "Reset operational data to 0 for clean Principal and Faculty dashboard testing."

    @transaction.atomic
    def handle(self, *args, **options):
        for model in OPERATIONAL_MODELS:
            model.objects.all().delete()
        m.Subject.objects.update(faculty=None)
        m.TimetableSlot.objects.update(faculty=None)
        self.stdout.write(
            self.style.SUCCESS(
                "Testing data reset to 0 (accounts, masters, fee structures, and website content preserved)."
            )
        )
