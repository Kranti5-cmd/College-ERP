from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import Role
from accounts.utils import audit, notify
from cms.helpers import pick_student
from cms.permissions import FULL, can, module_required

from .. import forms as f
from .. import models as m
from ..services import active_allocation_for, ensure_hostel_scope, hostels_for_user, wardens_for_hostel


@module_required("hostel_leave", FULL, "view", "warden", "gate")
def leave_list(request):
    scoped = hostels_for_user(request.user)
    qs = m.HostelLeaveRequest.objects.filter(hostel__in=scoped).select_related("student__user", "hostel", "reviewed_by")
    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    hostel_id = request.GET.get("hostel", "")
    if q:
        qs = qs.filter(Q(request_no__icontains=q) | Q(student__roll_no__icontains=q) | Q(student__user__first_name__icontains=q))
    if status:
        qs = qs.filter(status=status)
    if hostel_id:
        qs = qs.filter(hostel_id=hostel_id)

    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    outpasses = m.HostelOutpass.objects.filter(hostel__in=scoped).select_related("student__user", "hostel")[:20]
    return render(request, "portal/hostel/leave_list.html", {
        "page": page,
        "outpasses": outpasses,
        "q": q,
        "status": status,
        "hostel_id": hostel_id,
        "statuses": m.HostelLeaveRequest.Status.choices,
        "hostels": scoped,
        "can_decide": can(request.user, "hostel_leave", FULL, "warden"),
    })


@module_required("hostel_leave", FULL, "warden")
@require_POST
def leave_decide(request, pk, decision):
    leave = get_object_or_404(
        m.HostelLeaveRequest.objects.select_related("student__user", "student__parent", "hostel"),
        pk=pk,
    )
    ensure_hostel_scope(request.user, leave.hostel)
    if leave.status != m.HostelLeaveRequest.Status.PENDING:
        messages.warning(request, "This leave request has already been processed.")
        return redirect("hostel:leave_list")

    remarks = request.POST.get("remarks", "").strip()
    if decision == "approve":
        leave.status = m.HostelLeaveRequest.Status.APPROVED
        leave.reviewed_by = request.user
        leave.reviewed_at = timezone.now()
        leave.warden_remarks = remarks
        leave.save()
        # Automatically issue an approved gate outpass
        m.HostelOutpass.objects.get_or_create(
            leave_request=leave,
            defaults={
                "student": leave.student,
                "hostel": leave.hostel,
                "pass_type": m.HostelOutpass.PassType.LEAVE,
                "destination": leave.destination,
                "reason": leave.reason,
                "expected_exit_at": leave.from_date,
                "expected_return_at": leave.to_date,
                "status": m.HostelOutpass.Status.APPROVED,
                "approved_by": request.user,
            },
        )
        audit(request, "hostel.leave_approve", leave, remarks)
        notify(
            [leave.student.user, leave.student.parent],
            "Hostel Leave Approved",
            f"Leave {leave.request_no} ({leave.from_date:%d %b %H:%M} to {leave.to_date:%d %b %H:%M}) approved. Gate outpass generated.",
            reverse("hostel:my_leaves"),
            "success",
            email=True,
        )
        messages.success(request, f"Leave {leave.request_no} approved and gate outpass issued.")
    elif decision == "reject":
        leave.status = m.HostelLeaveRequest.Status.REJECTED
        leave.reviewed_by = request.user
        leave.reviewed_at = timezone.now()
        leave.warden_remarks = remarks
        leave.save()
        audit(request, "hostel.leave_reject", leave, remarks)
        notify(
            [leave.student.user, leave.student.parent],
            "Hostel Leave Rejected",
            f"Leave {leave.request_no} was declined. {remarks}",
            reverse("hostel:my_leaves"),
            "danger",
            email=True,
        )
        messages.info(request, f"Leave {leave.request_no} rejected.")
    return redirect("hostel:leave_list")


@module_required("hostel_leave", FULL, "warden")
@require_POST
def outpass_decide(request, pk, decision):
    op = get_object_or_404(m.HostelOutpass.objects.select_related("student__user", "student__parent", "hostel"), pk=pk)
    ensure_hostel_scope(request.user, op.hostel)
    if op.status != m.HostelOutpass.Status.PENDING:
        messages.warning(request, "Outpass already processed.")
        return redirect("hostel:leave_list")
    if decision == "approve":
        op.status = m.HostelOutpass.Status.APPROVED
        op.approved_by = request.user
        op.save(update_fields=["status", "approved_by", "updated_at"])
        audit(request, "hostel.outpass_approve", op)
        notify([op.student.user, op.student.parent], "Outpass Approved", f"Gate outpass {op.pass_no} approved.", reverse("hostel:my_leaves"), "success")
        messages.success(request, f"Outpass {op.pass_no} approved.")
    elif decision == "reject":
        op.status = m.HostelOutpass.Status.REJECTED
        op.approved_by = request.user
        op.save(update_fields=["status", "approved_by", "updated_at"])
        audit(request, "hostel.outpass_reject", op)
        notify([op.student.user, op.student.parent], "Outpass Rejected", f"Outpass {op.pass_no} declined.", reverse("hostel:my_leaves"), "danger")
        messages.info(request, f"Outpass {op.pass_no} rejected.")
    return redirect("hostel:leave_list")


@module_required("hostel_leave", FULL, "warden", "gate")
def gate_desk(request):
    scoped = hostels_for_user(request.user)
    now = timezone.now()
    # Auto-flag overdue exited outpasses beyond grace period
    for op in m.HostelOutpass.objects.filter(hostel__in=scoped, status=m.HostelOutpass.Status.EXITED).select_related("hostel"):
        grace = timezone.timedelta(minutes=op.hostel.late_return_grace_minutes)
        if now > op.expected_return_at + grace:
            op.status = m.HostelOutpass.Status.OVERDUE
            op.save(update_fields=["status", "updated_at"])

    q = request.GET.get("q", "").strip()
    qs = m.HostelOutpass.objects.filter(hostel__in=scoped).select_related("student__user", "hostel", "leave_request")
    if q:
        qs = qs.filter(Q(pass_no__icontains=q) | Q(student__roll_no__icontains=q) | Q(student__user__first_name__icontains=q))

    ready_exit = qs.filter(status=m.HostelOutpass.Status.APPROVED)
    currently_out = qs.filter(status__in=[m.HostelOutpass.Status.EXITED, m.HostelOutpass.Status.OVERDUE])
    recent_returned = qs.filter(status=m.HostelOutpass.Status.RETURNED)[:15]
    return render(request, "portal/hostel/gate_desk.html", {
        "q": q,
        "ready_exit": ready_exit,
        "currently_out": currently_out,
        "recent_returned": recent_returned,
    })


@module_required("hostel_leave", FULL, "warden", "gate")
@require_POST
def gate_verify(request, pk, action):
    op = get_object_or_404(
        m.HostelOutpass.objects.select_related("student__user", "student__parent", "hostel", "leave_request"),
        pk=pk,
    )
    ensure_hostel_scope(request.user, op.hostel)
    now = timezone.now()
    remarks = request.POST.get("remarks", "").strip()

    if action == "exit":
        if op.status != m.HostelOutpass.Status.APPROVED:
            messages.error(request, "Only approved outpasses can be verified for exit.")
            return redirect("hostel:gate_desk")
        op.status = m.HostelOutpass.Status.EXITED
        op.actual_exit_at = now
        op.exit_verified_by = request.user
        if remarks:
            op.security_remarks = remarks
        op.save()
        if op.leave_request:
            op.leave_request.status = m.HostelLeaveRequest.Status.OUT
            op.leave_request.save(update_fields=["status", "updated_at"])
        audit(request, "hostel.gate_exit", op, f"{op.student.roll_no} exited at {now:%Y-%m-%d %H:%M}")
        notify(
            [op.student.parent],
            "Hostel Gate Exit Recorded",
            f"{op.student.user.display_name} left hostel ({op.pass_no}) at {timezone.localtime(now):%d %b %H:%M} for {op.destination}.",
            reverse("hostel:my_leaves"),
            "info",
        )
        messages.success(request, f"Gate exit verified for {op.student.roll_no} ({op.pass_no}).")

    elif action == "return":
        if op.status not in (m.HostelOutpass.Status.EXITED, m.HostelOutpass.Status.OVERDUE):
            messages.error(request, "Student must be marked exited before return verification.")
            return redirect("hostel:gate_desk")
        grace = timezone.timedelta(minutes=op.hostel.late_return_grace_minutes)
        is_late = now > (op.expected_return_at + grace)
        late_mins = max(0, int((now - op.expected_return_at).total_seconds() // 60)) if now > op.expected_return_at else 0
        op.status = m.HostelOutpass.Status.RETURNED
        op.actual_return_at = now
        op.return_verified_by = request.user
        op.is_late_return = is_late
        op.late_minutes = late_mins
        if remarks:
            op.security_remarks = f"{op.security_remarks} | {remarks}".strip(" |")
        op.save()
        if op.leave_request:
            op.leave_request.status = (
                m.HostelLeaveRequest.Status.LATE_RETURN if is_late else m.HostelLeaveRequest.Status.RETURNED
            )
            op.leave_request.save(update_fields=["status", "updated_at"])

        audit(request, "hostel.gate_return", op, f"late={is_late} ({late_mins} min)")
        if is_late:
            notify(
                [op.student.parent, op.student.user] + wardens_for_hostel(op.hostel),
                "Late Return Alert",
                f"{op.student.user.display_name} ({op.student.roll_no}) returned {late_mins} min late on {op.pass_no}.",
                reverse("hostel:leave_list"),
                "danger",
                email=True,
            )
            messages.warning(request, f"Return verified — marked LATE by {late_mins} minutes. Alert sent.")
        else:
            notify(
                [op.student.parent],
                "Hostel Return Recorded",
                f"{op.student.user.display_name} returned to {op.hostel.name} at {timezone.localtime(now):%d %b %H:%M}.",
                reverse("hostel:my_leaves"),
                "success",
            )
            messages.success(request, f"Gate return verified for {op.student.roll_no}.")

    return redirect("hostel:gate_desk")


@module_required("hostel_leave", "own", "ward")
def my_leaves(request):
    student, wards = pick_student(request)
    alloc = active_allocation_for(student)
    is_student = request.user.role == Role.STUDENT

    leave_form = f.HostelLeaveRequestForm(
        request.POST if request.POST.get("submit_leave") else None,
        request.FILES if request.POST.get("submit_leave") else None,
    )
    outpass_form = f.HostelOutpassForm(request.POST if request.POST.get("submit_outpass") else None)

    if request.method == "POST" and is_student:
        if not alloc:
            messages.error(request, "You must have an active hostel allocation to apply for hostel leave or outpass.")
            return redirect("hostel:my_leaves")
        if "submit_leave" in request.POST and leave_form.is_valid():
            lr = leave_form.save(commit=False)
            lr.student = student
            lr.allocation = alloc
            lr.hostel = alloc.hostel
            lr.save()
            audit(request, "hostel.leave_apply", lr)
            notify(
                wardens_for_hostel(alloc.hostel),
                "New Hostel Leave Request",
                f"{student.user.display_name} ({student.roll_no}) applied for {lr.get_leave_type_display()}.",
                reverse("hostel:leave_list"),
                "info",
            )
            messages.success(request, f"Leave request {lr.request_no} submitted for warden review.")
            return redirect("hostel:my_leaves")
        if "submit_outpass" in request.POST and outpass_form.is_valid():
            op = outpass_form.save(commit=False)
            op.student = student
            op.hostel = alloc.hostel
            op.save()
            audit(request, "hostel.outpass_apply", op)
            notify(
                wardens_for_hostel(alloc.hostel),
                "New Outpass Request",
                f"{student.user.display_name} ({student.roll_no}) requested {op.get_pass_type_display()}.",
                reverse("hostel:leave_list"),
                "info",
            )
            messages.success(request, f"Outpass request {op.pass_no} submitted.")
            return redirect("hostel:my_leaves")

    leaves = student.hostel_leave_requests.select_related("hostel", "outpass") if student else []
    outpasses = student.hostel_outpasses.select_related("hostel") if student else []
    return render(request, "portal/hostel/my_leaves.html", {
        "student": student,
        "wards": wards,
        "alloc": alloc,
        "is_student": is_student,
        "leave_form": leave_form,
        "outpass_form": outpass_form,
        "leaves": leaves,
        "outpasses": outpasses,
    })
