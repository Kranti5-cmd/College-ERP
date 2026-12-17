"""Demo data for the Library module: librarian account, books and issue history."""
import random
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import Role
from cms import models as m

BOOKS = [
    ("Introduction to Algorithms", "Cormen, Leiserson, Rivest", "MIT Press", "CSE", "textbook"),
    ("Operating System Concepts", "Silberschatz, Galvin", "Wiley", "CSE", "textbook"),
    ("Database System Concepts", "Korth, Silberschatz", "McGraw Hill", "CSE", "textbook"),
    ("Computer Networks", "Andrew S. Tanenbaum", "Pearson", "CSE", "textbook"),
    ("Let Us C", "Yashavant Kanetkar", "BPB", "CSE", "textbook"),
    ("Head First Java", "Kathy Sierra", "O'Reilly", "CSE", "reference"),
    ("Clean Code", "Robert C. Martin", "Pearson", "CSE", "reference"),
    ("Artificial Intelligence: A Modern Approach", "Russell, Norvig", "Pearson", "CSE", "reference"),
    ("Engineering Mechanics", "S. S. Bhavikatti", "New Age", "ME", "textbook"),
    ("Thermodynamics", "P. K. Nag", "McGraw Hill", "ME", "textbook"),
    ("Strength of Materials", "R. K. Rajput", "S. Chand", "ME", "textbook"),
    ("Theory of Machines", "S. S. Rattan", "McGraw Hill", "ME", "textbook"),
    ("Basic Electrical Engineering", "V. K. Mehta", "S. Chand", None, "textbook"),
    ("Higher Engineering Mathematics", "B. S. Grewal", "Khanna", None, "textbook"),
    ("Engineering Physics", "H. K. Malik", "McGraw Hill", None, "textbook"),
    ("Principles of Management", "P. C. Tripathi", "McGraw Hill", None, "textbook"),
    ("Quantitative Aptitude", "R. S. Aggarwal", "S. Chand", None, "competitive"),
    ("A Modern Approach to Verbal Reasoning", "R. S. Aggarwal", "S. Chand", None, "competitive"),
    ("GATE CSE Guide", "Made Easy Team", "Made Easy", "CSE", "competitive"),
    ("IEEE Transactions on Computers (2026)", "IEEE", "IEEE", "CSE", "journal"),
    ("Digit Magazine", "9.9 Media", "9.9 Media", None, "magazine"),
    ("Wings of Fire", "A. P. J. Abdul Kalam", "Universities Press", None, "fiction"),
    ("The Alchemist", "Paulo Coelho", "HarperCollins", None, "fiction"),
    ("Atomic Habits", "James Clear", "Penguin", None, "fiction"),
]


class Command(BaseCommand):
    help = "Create a librarian account, sample books and issue history for the Library dashboard."

    def handle(self, *args, **opts):
        random.seed(7)
        User = get_user_model()
        lib, created = User.objects.get_or_create(username="librarian", defaults={
            "first_name": "Lakshmi", "last_name": "Rao", "role": Role.LIBRARIAN, "email": "librarian@example.com"})
        if created:
            lib.set_password("Gift@2026")
            lib.save()
        depts = {d.code: d for d in m.Department.objects.all()}
        books = []
        for i, (t, a, p, d, c) in enumerate(BOOKS, 1):
            b, created_book = m.Book.objects.get_or_create(accession_no=f"LIB{i:04d}", defaults={
                "title": t, "author": a, "publisher": p, "category": c, "department": depts.get(d),
                "total_copies": random.randint(2, 6), "section": d or {"competitive": "Competitive", "journal": "Periodicals", "magazine": "Periodicals", "fiction": "General Reading"}.get(c, "General"),
                "rack": f"R{(i % 8) + 1}", "row": str((i % 5) + 1),
                "price": Decimal(random.randint(250, 1200)), "year": random.randint(2012, 2025)})
            if not created_book and not b.row:  # books seeded before shelf locations existed
                b.section = b.section or (d or "General")
                b.rack, b.row = f"R{(i % 8) + 1}", str((i % 5) + 1)
                b.save(update_fields=["section", "rack", "row", "updated_at"])
            books.append(b)
        if m.BookIssue.objects.exists():
            self._receipts(lib)
            self.stdout.write("Library issues already exist — skipped history.")
            return
        members = list(User.objects.filter(role__in=[Role.STUDENT, Role.FACULTY], student__isnull=False)[:40]) + \
            list(User.objects.filter(role=Role.FACULTY)[:6])
        if not members:
            self.stdout.write("No students/faculty — run seed_demo first.")
            return
        today = timezone.localdate()
        for _ in range(110):
            b, u = random.choice(books), random.choice(members)
            issued = today - timedelta(days=random.randint(0, 170))
            issue = m.BookIssue(book=b, member=u, issued_on=issued, due_on=issued + timedelta(days=14), issued_by=lib)
            if issued < today - timedelta(days=25) or random.random() < 0.55:
                ret = issued + timedelta(days=random.randint(3, 22))
                if ret <= today:
                    issue.returned_on = ret
                    issue.fine = m.LIBRARY_FINE_PER_DAY * max((ret - issue.due_on).days, 0)
                    issue.fine_paid = issue.fine == 0 or random.random() < 0.7
            if issue.returned_on is None and (b.available_copies < 1 or m.BookIssue.objects.active().filter(member=u).count() >= 3):
                continue
            issue.save()
        self._receipts(lib)
        self.stdout.write(self.style.SUCCESS(f"Library ready: {m.Book.objects.count()} titles, {m.BookIssue.objects.count()} issues. Login: librarian / Gift@2026"))

    def _receipts(self, lib):
        """Give every fine already marked paid a receipt, so the Late Fines page has history."""
        for issue in m.BookIssue.objects.filter(fine__gt=0, fine_paid=True, fine_payments__isnull=True):
            pay = m.LibraryFinePayment.objects.create(issue=issue, member=issue.member, reg_no=issue.reg_no, amount=issue.fine,
                                                      method=random.choice(["cash", "cash", "upi"]), collected_by=lib)
            pay.paid_at = timezone.now()
            pay.mark_success("" if pay.method == "cash" else f"UPI{random.randint(10**9, 10**10)}")
            paid_on = issue.returned_on + timedelta(days=random.randint(0, 3))
            pay.paid_at = timezone.make_aware(datetime.combine(min(paid_on, timezone.localdate()), time(random.randint(9, 16), random.choice([0, 15, 30, 45]))))
            pay.save(update_fields=["paid_at"])
