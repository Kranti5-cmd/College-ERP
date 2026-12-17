"""3.8 Library — catalogue, issue / return / renew, fines and the library dashboard."""
import base64
import hashlib
import hmac
import json
import urllib.request
from datetime import timedelta
from decimal import Decimal

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import Role
from accounts.utils import audit, notify

from .. import models as m
from ..permissions import FULL, can, module_required

User = get_user_model()
MEMBER_ROLES = [Role.STUDENT, Role.FACULTY, Role.HOD]


def _members():
    return User.objects.filter(role__in=MEMBER_ROLES, is_active=True).select_related("student", "faculty_profile")


def _member_directory():
    """Reg. no. → member details, used by the issue form for lookup and the live preview."""
    directory = {}
    for u in _members():
        student = getattr(u, "student", None) if hasattr(u, "student") else None
        dept = ""
        if student:
            dept = f"{student.course} · {student.batch}" if getattr(student, "batch", None) else str(student.course)
        elif hasattr(u, "faculty_profile"):
            dept = str(u.faculty_profile.department)
        directory[m.member_reg_no(u).upper()] = {"id": u.pk, "name": u.display_name, "role": u.get_role_display(), "dept": dept}
    return directory


class IssueForm(forms.Form):
    reg_no = forms.CharField(label="Reg. no. / Employee ID", max_length=30, widget=forms.TextInput(attrs={
        "class": "form-control", "list": "regList", "autocomplete": "off", "placeholder": "Type reg. no., e.g. CSE2026xxxx", "autofocus": True}))
    book = forms.ModelChoiceField(queryset=m.Book.objects.none(), widget=forms.Select(attrs={"class": "form-select"}))
    issued_on = forms.DateField(widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}))
    due_on = forms.DateField(widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}))
    remarks = forms.CharField(required=False, max_length=200, widget=forms.TextInput(attrs={"class": "form-control"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["book"].queryset = m.Book.objects.all()
        self.fields["book"].label_from_instance = lambda b: f"{b.accession_no} · {b.title} — {b.author} [{b.location}] ({b.available_copies} available)"
        self.directory = _member_directory()
        today = timezone.localdate()
        self.fields["issued_on"].initial = today
        self.fields["due_on"].initial = today + timedelta(days=m.LIBRARY_LOAN_DAYS)

    def clean_reg_no(self):
        reg = self.cleaned_data["reg_no"].strip().upper()
        entry = self.directory.get(reg)
        if not entry:
            raise forms.ValidationError("No active student or faculty member has this reg. no.")
        self.cleaned_data["member"] = User.objects.get(pk=entry["id"])
        return reg

    def clean(self):
        data = super().clean()
        book, member = data.get("book"), data.get("member")
        if book and book.available_copies < 1:
            self.add_error("book", "No copies of this book are available right now.")
        if member:
            limit = m.LIBRARY_MAX_BOOKS["student" if member.role == Role.STUDENT else "faculty"]
            held = m.BookIssue.objects.active().filter(member=member).count()
            if held >= limit:
                self.add_error("member", f"{member.display_name} already holds {held} book(s) — the limit is {limit}.")
            if m.BookIssue.objects.overdue().filter(member=member).exists():
                self.add_error("member", "This member has an overdue book. Collect it before issuing another.")
            if book and m.BookIssue.objects.active().filter(member=member, book=book).exists():
                self.add_error("book", "This member already has a copy of this book.")
        if data.get("issued_on") and data.get("due_on") and data["due_on"] <= data["issued_on"]:
            self.add_error("due_on", "Due date must be after the issue date.")
        return data


@module_required("library", FULL, "view")
def library_dashboard(request):
    today = timezone.localdate()
    books = m.Book.objects.all()
    issues = m.BookIssue.objects.all()
    active = issues.active()
    overdue = issues.overdue()

    total_copies = books.aggregate(n=Sum("total_copies"))["n"] or 0
    issued_now = active.count()
    fines_collected = issues.filter(fine_paid=True).aggregate(s=Sum("fine"))["s"] or Decimal("0")
    fines_pending_returned = issues.filter(returned_on__isnull=False, fine_paid=False).aggregate(s=Sum("fine"))["s"] or Decimal("0")
    fines_running = sum((i.current_fine for i in overdue), Decimal("0"))

    # charts ---------------------------------------------------------------
    start = (today.replace(day=1) - timedelta(days=150)).replace(day=1)
    months, issued_series, returned_series = [], [], []
    issued_by_month = {r["mo"].strftime("%Y-%m"): r["n"] for r in issues.filter(issued_on__gte=start)
                       .annotate(mo=TruncMonth("issued_on")).values("mo").annotate(n=Count("id"))}
    returned_by_month = {r["mo"].strftime("%Y-%m"): r["n"] for r in issues.filter(returned_on__gte=start)
                         .annotate(mo=TruncMonth("returned_on")).values("mo").annotate(n=Count("id"))}
    cursor = start
    while cursor <= today:
        key = cursor.strftime("%Y-%m")
        months.append(cursor.strftime("%b %Y"))
        issued_series.append(issued_by_month.get(key, 0))
        returned_series.append(returned_by_month.get(key, 0))
        cursor = (cursor + timedelta(days=32)).replace(day=1)

    cat_names = dict(m.Book.Category.choices)
    by_category = list(books.values("category").annotate(n=Sum("total_copies")).order_by("-n"))
    by_dept = list(active.values("book__department__code").annotate(n=Count("id")).order_by("-n"))
    by_role = list(active.values("member__role").annotate(n=Count("id")).order_by("-n"))
    role_names = dict(Role.choices)
    top_books = list(books.annotate(n=Count("issues")).filter(n__gt=0).order_by("-n", "title")[:8])

    chart = {
        "trend": {"labels": months, "issued": issued_series, "returned": returned_series},
        "category": {"labels": [cat_names.get(r["category"], r["category"]) for r in by_category], "data": [r["n"] for r in by_category]},
        "dept": {"labels": [r["book__department__code"] or "General" for r in by_dept], "data": [r["n"] for r in by_dept]},
        "role": {"labels": [role_names.get(r["member__role"], r["member__role"]) for r in by_role], "data": [r["n"] for r in by_role]},
    }

    find = request.GET.get("find", "").strip()
    found = []
    if find:
        found = books.filter(Q(title__icontains=find) | Q(author__icontains=find) | Q(accession_no__icontains=find)
                             | Q(isbn__icontains=find))[:20]

    ctx = {
        "find": find,
        "found": found,
        "today": today,
        "titles": books.count(),
        "total_copies": total_copies,
        "issued_now": issued_now,
        "available": max(total_copies - issued_now, 0),
        "utilisation": round(issued_now * 100 / total_copies) if total_copies else 0,
        "overdue_count": overdue.count(),
        "due_today": active.filter(due_on=today).select_related("book", "member"),
        "members_active": active.values("member").distinct().count(),
        "fines_collected": fines_collected,
        "fines_pending": fines_pending_returned + fines_running,
        "overdue_list": overdue.select_related("book", "member").order_by("due_on")[:10],
        "recent": issues.select_related("book", "member")[:8],
        "top_books": top_books,
        "low_stock": [b for b in books.order_by("title") if b.available_copies == 0][:8],
        "chart": json.dumps(chart),
        "can_manage": request.user.is_superuser or request.user.role in (Role.SUPERADMIN, Role.LIBRARIAN),
    }
    return render(request, "portal/library/dashboard.html", ctx)


@module_required("library", FULL)
def issue_book(request):
    initial = {}
    if request.GET.get("book"):
        initial["book"] = request.GET["book"]
    form = IssueForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        issue = m.BookIssue.objects.create(book=d["book"], member=d["member"], reg_no=d["reg_no"], issued_on=d["issued_on"],
                                           due_on=d["due_on"], remarks=d["remarks"], issued_by=request.user)
        audit(request, "library.issue", issue)
        notify(d["member"], "Library book issued", f"'{d['book'].title}' is issued to you. Please return it by {d['due_on']:%d %b %Y}.",
               "/portal/library/mine/")
        messages.success(request, f"'{d['book'].title}' issued to {d['member'].display_name} ({d['reg_no']}) — due {d['due_on']:%d %b %Y}. "
                                  f"Shelf: {d['book'].location}.")
        return redirect("cms:library_issues")
    books_info = {b.pk: {"title": b.title, "author": b.author, "location": b.location, "available": b.available_copies,
                         "total": b.total_copies} for b in m.Book.objects.all()}
    active = {}
    for i in m.BookIssue.objects.active().values("reg_no"):
        active[i["reg_no"].upper()] = active.get(i["reg_no"].upper(), 0) + 1
    return render(request, "portal/library/issue.html", {
        "form": form, "loan_days": m.LIBRARY_LOAN_DAYS, "fine": m.LIBRARY_FINE_PER_DAY, "limits": m.LIBRARY_MAX_BOOKS,
        "directory": form.directory, "lookup": json.dumps({"members": form.directory, "books": books_info, "holding": active}),
    })


@module_required("library", FULL, "view")
def issues(request):
    today = timezone.localdate()
    qs = m.BookIssue.objects.select_related("book", "member", "member__student")
    status = request.GET.get("status", "")
    term = request.GET.get("q", "").strip()
    if status == "issued":
        qs = qs.active().filter(due_on__gte=today)
    elif status == "overdue":
        qs = qs.overdue()
    elif status == "returned":
        qs = qs.filter(returned_on__isnull=False)
    elif status == "fine":
        qs = qs.filter(returned_on__isnull=False, fine_paid=False, fine__gt=0)
    if term:
        qs = qs.filter(Q(book__title__icontains=term) | Q(book__accession_no__icontains=term) | Q(reg_no__icontains=term)
                       | Q(member__username__icontains=term)
                       | Q(member__first_name__icontains=term) | Q(member__last_name__icontains=term)
                       | Q(member__student__roll_no__icontains=term))
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    can_edit = request.user.is_superuser or request.user.role in (Role.SUPERADMIN, Role.LIBRARIAN)
    return render(request, "portal/library/issues.html", {"page": page, "status": status, "q": term, "can_edit": can_edit,
                                                          "fine_rate": m.LIBRARY_FINE_PER_DAY})


@require_POST
@module_required("library", FULL)
def return_book(request, pk):
    issue = get_object_or_404(m.BookIssue, pk=pk, returned_on__isnull=True)
    issue.mark_returned()
    audit(request, "library.return", issue, f"fine ₹{issue.fine}")
    if issue.fine:
        notify(issue.member, "Library late fine due",
               f"'{issue.book.title}' was returned {issue.days_overdue} day(s) late. Fine ₹{issue.fine} — pay at the library counter "
               f"or online (My Library, or 'Pay Library Fine' on the college website).", reverse("cms:my_library"), "warning")
        messages.warning(request, f"'{issue.book.title}' returned {issue.days_overdue} day(s) late — fine ₹{issue.fine}. Collect it now or later from Late Fines.")
        return redirect("cms:library_collect_fine", issue.pk)
    else:
        messages.success(request, f"'{issue.book.title}' returned on time.")
    return redirect(request.POST.get("next") or "cms:library_issues")


@require_POST
@module_required("library", FULL)
def renew_book(request, pk):
    issue = get_object_or_404(m.BookIssue, pk=pk, returned_on__isnull=True)
    if issue.is_overdue:
        messages.error(request, "Overdue books can't be renewed — return the book and collect the fine first.")
    else:
        issue.due_on = issue.due_on + timedelta(days=m.LIBRARY_LOAN_DAYS)
        issue.save(update_fields=["due_on", "updated_at"])
        audit(request, "library.renew", issue)
        messages.success(request, f"Renewed — new due date {issue.due_on:%d %b %Y}.")
    return redirect(request.POST.get("next") or "cms:library_issues")


@module_required("library", FULL)
def fine_paid(request, pk):
    """Old 'Fine paid' button — fines are now collected with a receipt."""
    return redirect("cms:library_collect_fine", pk)


# --------------------------------------------------------------------------- late fines
class CollectFineForm(forms.Form):
    method = forms.ChoiceField(choices=[c for c in m.LibraryFinePayment.METHODS if c[0] != "online"],
                               widget=forms.Select(attrs={"class": "form-select"}))
    reference = forms.CharField(label="Reference / UTR no.", required=False, max_length=80,
                                widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "UPI / card ref. — leave blank for cash"}))
    remarks = forms.CharField(required=False, max_length=200, widget=forms.TextInput(attrs={"class": "form-control"}))

    def clean(self):
        data = super().clean()
        if data.get("method") in ("upi", "card") and not data.get("reference"):
            self.add_error("reference", "Enter the UPI / card reference number.")
        if data.get("method") == "waived" and not data.get("remarks"):
            self.add_error("remarks", "Give a reason for waiving the fine.")
        return data


def _unpaid_fines():
    return m.BookIssue.objects.filter(returned_on__isnull=False, fine__gt=0, fine_paid=False)


@module_required("library", FULL, "view")
def fines(request):
    term = request.GET.get("q", "").strip()
    pending = _unpaid_fines().select_related("book", "member").order_by("returned_on")
    running = m.BookIssue.objects.overdue().select_related("book", "member").order_by("due_on")
    paid = m.LibraryFinePayment.objects.filter(status="success").select_related("issue__book", "member", "collected_by")
    if term:
        flt = Q(reg_no__icontains=term) | Q(member__first_name__icontains=term) | Q(member__last_name__icontains=term)
        pending, running = pending.filter(flt | Q(book__title__icontains=term)), running.filter(flt | Q(book__title__icontains=term))
        paid = paid.filter(flt | Q(receipt_no__icontains=term) | Q(issue__book__title__icontains=term))
    collected = paid.exclude(method="waived")
    today = timezone.localdate()
    ctx = {
        "q": term, "pending": pending, "running": running, "paid": paid[:15], "paid_count": paid.count(),
        "pending_total": pending.aggregate(s=Sum("fine"))["s"] or Decimal("0"),
        "running_total": sum((i.current_fine for i in running), Decimal("0")),
        "collected_total": collected.aggregate(s=Sum("amount"))["s"] or Decimal("0"),
        "collected_today": collected.filter(paid_at__date=today).aggregate(s=Sum("amount"))["s"] or Decimal("0"),
        "waived_total": paid.filter(method="waived").aggregate(s=Sum("amount"))["s"] or Decimal("0"),
        "by_method": [dict(r, label=dict(m.LibraryFinePayment.METHODS).get(r["method"], r["method"]))
                      for r in collected.values("method").annotate(n=Count("id"), s=Sum("amount")).order_by("-s")],
        "fine_rate": m.LIBRARY_FINE_PER_DAY,
        "can_edit": request.user.is_superuser or request.user.role in (Role.SUPERADMIN, Role.LIBRARIAN),
    }
    return render(request, "portal/library/fines.html", ctx)


@module_required("library", FULL)
def collect_fine(request, pk):
    issue = get_object_or_404(m.BookIssue.objects.select_related("book", "member"), pk=pk)
    if not issue.is_returned:
        messages.error(request, "Return the book first — the fine is fixed on the return date.")
        return redirect("cms:library_issues")
    if issue.fine_paid or not issue.fine:
        messages.info(request, "There is no unpaid fine on this book.")
        return redirect("cms:library_fines")
    form = CollectFineForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        with transaction.atomic():
            pay = m.LibraryFinePayment.objects.create(issue=issue, member=issue.member, reg_no=issue.reg_no, amount=issue.fine,
                                                      method=d["method"], remarks=d["remarks"], collected_by=request.user)
            pay.mark_success(d["reference"])
        audit(request, "library.fine_collected" if pay.method != "waived" else "library.fine_waived", pay, f"₹{pay.amount} {pay.method}")
        notify(issue.member, "Library fine " + ("waived" if pay.method == "waived" else "paid"),
               f"₹{pay.amount} for '{issue.book.title}'. Receipt {pay.receipt_no}.", reverse("cms:library_fine_receipt", args=[pay.pk]), "success")
        messages.success(request, f"Fine of ₹{pay.amount} {'waived' if pay.method == 'waived' else 'collected'} — receipt {pay.receipt_no}.")
        return redirect("cms:library_fine_receipt", pay.pk)
    others = _unpaid_fines().filter(member=issue.member).exclude(pk=issue.pk).select_related("book")
    return render(request, "portal/library/collect_fine.html", {"issue": issue, "form": form, "others": others,
                                                                "fine_rate": m.LIBRARY_FINE_PER_DAY})


def _own_unpaid_issue(user, pk):
    return get_object_or_404(_unpaid_fines().select_related("book"), pk=pk, member=user)


def _razorpay_order(pay):
    auth = base64.b64encode(f"{settings.RAZORPAY_KEY_ID}:{settings.RAZORPAY_KEY_SECRET}".encode()).decode()
    body = json.dumps({"amount": int(pay.amount * 100), "currency": "INR", "receipt": f"libfine_{pay.pk}"}).encode()
    req = urllib.request.Request("https://api.razorpay.com/v1/orders", data=body, method="POST",
                                 headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


@module_required("library", "own")
def pay_fine(request, pk):
    issue = _own_unpaid_issue(request.user, pk)
    if request.method != "POST":
        return render(request, "portal/library/pay_fine.html", {"issue": issue})
    pay, live = start_online_fine_payment(issue)
    return render(request, "portal/library/fine_gateway.html", {"pay": pay, "issue": issue, "live": live, "key": settings.RAZORPAY_KEY_ID,
                                                                "amount_paise": int(pay.amount * 100)})


def start_online_fine_payment(issue):
    """Create an online fine payment and its gateway order (Razorpay when configured, else test mode)."""
    pay = m.LibraryFinePayment.objects.create(issue=issue, member=issue.member, reg_no=issue.reg_no, amount=issue.fine, method="online")
    live = bool(settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET)
    pay.gateway_order_id = _razorpay_order(pay)["id"] if live else f"DEMO-LIBF-{pay.pk}-{int(timezone.now().timestamp())}"
    pay.save(update_fields=["gateway_order_id"])
    return pay, live


def verify_fine_gateway(request, pay):
    """Check the gateway's answer for an online fine payment. Returns (ok, transaction id)."""
    if settings.RAZORPAY_KEY_SECRET:
        order_id, pay_id = request.POST.get("razorpay_order_id", ""), request.POST.get("razorpay_payment_id", "")
        expected = hmac.new(settings.RAZORPAY_KEY_SECRET.encode(), f"{order_id}|{pay_id}".encode(), hashlib.sha256).hexdigest()
        return order_id == pay.gateway_order_id and hmac.compare_digest(expected, request.POST.get("razorpay_signature", "")), pay_id
    ok = request.POST.get("result") == "success" and request.POST.get("order") == pay.gateway_order_id
    return ok, f"DEMOTXN{pay.pk:06d}{int(timezone.now().timestamp()) % 100000}"


@login_required
@require_POST
@transaction.atomic
def fine_callback(request, pk):
    pay = get_object_or_404(m.LibraryFinePayment.objects.select_for_update().select_related("issue__book"), pk=pk, member=request.user)
    if pay.status == "success":
        return redirect("cms:library_fine_receipt", pay.pk)
    ok, txn = verify_fine_gateway(request, pay)
    if not ok or pay.issue.fine_paid:
        pay.status = "failed"
        pay.save(update_fields=["status", "updated_at"])
        messages.error(request, "Payment failed or was cancelled. No money was deducted. You can try again.")
        return redirect("cms:my_library")
    pay.mark_success(txn)
    audit(request, "library.fine_paid_online", pay, f"₹{pay.amount} {txn}")
    notify(pay.member, "Library fine paid", f"₹{pay.amount} for '{pay.issue.book.title}'. Receipt {pay.receipt_no}.",
           reverse("cms:library_fine_receipt", args=[pay.pk]), "success")
    messages.success(request, f"Fine paid. Receipt {pay.receipt_no} generated.")
    return redirect("cms:library_fine_receipt", pay.pk)


@login_required
def fine_receipt(request, pk):
    pay = get_object_or_404(m.LibraryFinePayment.objects.select_related("issue__book", "member", "collected_by"), pk=pk, status="success")
    if pay.member_id != request.user.pk and not can(request.user, "library", FULL, "view"):
        return redirect("cms:my_library")
    return render(request, "portal/library/fine_receipt.html", {"p": pay, "issue": pay.issue})


@module_required("library", "own")
def my_library(request):
    mine = m.BookIssue.objects.filter(member=request.user).select_related("book")
    current = [i for i in mine if not i.is_returned]
    history = [i for i in mine if i.is_returned]
    limit = m.LIBRARY_MAX_BOOKS["student" if request.user.role == Role.STUDENT else "faculty"]
    ctx = {
        "unpaid": [i for i in history if i.fine and not i.fine_paid],
        "receipts": m.LibraryFinePayment.objects.filter(member=request.user, status="success").select_related("issue__book")[:20],
        "current": current, "history": history[:30], "limit": limit,
        "overdue": sum(1 for i in current if i.is_overdue),
        "fine_due": sum((i.current_fine for i in mine if not i.fine_paid), Decimal("0")),
        "total_read": len(history), "fine_rate": m.LIBRARY_FINE_PER_DAY,
    }
    return render(request, "portal/library/mine.html", ctx)
