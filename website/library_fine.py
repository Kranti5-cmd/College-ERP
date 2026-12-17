"""Public 'Pay Library Fine' page: pay a library late fine from the college website without logging in.

The payer proves who they are with their reg. no. (roll no. / employee ID) and the mobile number registered
with the college. Only then are their fines shown, and only fines of that verified member can be paid.
"""
import time

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from django.urls import reverse

from accounts.utils import audit, notify
from cms import models as m
from cms.views.library import start_online_fine_payment, verify_fine_gateway
from django.conf import settings

User = get_user_model()
SESSION_KEY = "library_fine_member"
SESSION_TTL = 20 * 60           # a verification is good for 20 minutes
MAX_TRIES, TRY_WINDOW = 8, 15 * 60


def _digits(value):
    return "".join(ch for ch in str(value or "") if ch.isdigit())[-10:]


def _client_ip(request):
    return (request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip() or request.META.get("REMOTE_ADDR", "")) or "unknown"


def _find_member(reg_no):
    reg = reg_no.strip().upper()
    student = m.Student.objects.select_related("user").filter(roll_no__iexact=reg).first()
    if student:
        return student.user, student.roll_no
    profile = m.FacultyProfile.objects.select_related("user").filter(employee_id__iexact=reg).first()
    if profile:
        return profile.user, profile.employee_id
    return None, reg


def _verified_member(request):
    data = request.session.get(SESSION_KEY)
    if not data or time.time() - data.get("at", 0) > SESSION_TTL:
        request.session.pop(SESSION_KEY, None)
        return None
    return User.objects.filter(pk=data["member"], is_active=True).first()


class FineLookupForm(forms.Form):
    reg_no = forms.CharField(label="Reg. No. / Employee ID", max_length=30,
                             widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. 24BTCS0001", "autocomplete": "off"}))
    mobile = forms.CharField(label="Registered mobile number", max_length=20,
                             widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "10-digit mobile number", "inputmode": "numeric"}))


def library_fine(request):
    member = _verified_member(request)
    if request.method == "POST":
        key = f"libfine-tries:{_client_ip(request)}"
        tries = cache.get(key, 0)
        form = FineLookupForm(request.POST)
        if tries >= MAX_TRIES:
            form.is_valid()
            form.add_error(None, "Too many attempts. Please try again after 15 minutes, or pay at the library counter.")
        elif form.is_valid():
            user, reg = _find_member(form.cleaned_data["reg_no"])
            if user and user.is_active and len(_digits(user.phone)) == 10 and _digits(user.phone) == _digits(form.cleaned_data["mobile"]):
                cache.delete(key)
                request.session[SESSION_KEY] = {"member": user.pk, "reg_no": reg, "at": time.time()}
                return redirect("website:library_fine")
            cache.set(key, tries + 1, TRY_WINDOW)
            form.add_error(None, "Reg. No. and mobile number do not match our records. Use the mobile number registered with the college.")
        return render(request, "website/library_fine.html", {"form": form})
    if not member:
        return render(request, "website/library_fine.html", {"form": FineLookupForm()})

    issues = m.BookIssue.objects.filter(member=member).select_related("book")
    unpaid = [i for i in issues.filter(returned_on__isnull=False, fine__gt=0, fine_paid=False)]
    overdue = [i for i in issues.overdue()]
    receipts = m.LibraryFinePayment.objects.filter(member=member, status="success").select_related("issue__book")[:10]
    return render(request, "website/library_fine.html", {
        "member": member, "reg_no": request.session[SESSION_KEY]["reg_no"], "unpaid": unpaid, "overdue": overdue,
        "receipts": receipts, "total": sum(i.fine for i in unpaid), "fine_rate": m.LIBRARY_FINE_PER_DAY,
    })


@require_POST
def library_fine_logout(request):
    request.session.pop(SESSION_KEY, None)
    return redirect("website:library_fine")


@require_POST
def library_fine_pay(request, pk):
    member = _verified_member(request)
    if not member:
        messages.error(request, "Your session expired. Please enter your Reg. No. and mobile number again.")
        return redirect("website:library_fine")
    issue = get_object_or_404(m.BookIssue.objects.select_related("book"), pk=pk, member=member,
                              returned_on__isnull=False, fine__gt=0, fine_paid=False)
    pay, live = start_online_fine_payment(issue)
    return render(request, "website/library_fine_gateway.html", {"pay": pay, "issue": issue, "member": member, "live": live,
                                                                  "key": settings.RAZORPAY_KEY_ID, "amount_paise": int(pay.amount * 100)})


@require_POST
@transaction.atomic
def library_fine_callback(request, pk):
    member = _verified_member(request)
    if not member:
        messages.error(request, "Your session expired. If money was deducted, the library will confirm it — contact the library counter.")
        return redirect("website:library_fine")
    pay = get_object_or_404(m.LibraryFinePayment.objects.select_for_update().select_related("issue__book"), pk=pk, member=member)
    if pay.status == "success":
        return redirect("website:library_fine_receipt", pay.pk)
    ok, txn = verify_fine_gateway(request, pay)
    if not ok or pay.issue.fine_paid:
        pay.status = "failed"
        pay.save(update_fields=["status", "updated_at"])
        messages.error(request, "Payment failed or was cancelled. No money was deducted. You can try again.")
        return redirect("website:library_fine")
    pay.mark_success(txn)
    audit(request, "library.fine_paid_website", pay, f"₹{pay.amount} {txn}")
    notify(pay.member, "Library fine paid", f"₹{pay.amount} for '{pay.issue.book.title}' paid on the website. Receipt {pay.receipt_no}.",
           reverse("cms:library_fine_receipt", args=[pay.pk]), "success")
    messages.success(request, f"Payment successful. Receipt {pay.receipt_no} generated.")
    return redirect("website:library_fine_receipt", pay.pk)


def library_fine_receipt(request, pk):
    member = _verified_member(request)
    if not member:
        return redirect("website:library_fine")
    pay = get_object_or_404(m.LibraryFinePayment.objects.select_related("issue__book", "member"), pk=pk, member=member, status="success")
    return render(request, "website/library_fine_receipt.html", {"p": pay, "issue": pay.issue})
