from datetime import datetime

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import Role
from accounts.utils import audit, notify
from cms.helpers import pick_student
from cms.permissions import FULL, can, module_required

from .. import models as m
from ..services import active_allocation_for, ensure_hostel_scope, hostels_for_user, wardens_for_hostel


@module_required("hostel_attendance", FULL, "view", "warden")
def attendance_take(request):
    scoped = hostels_for_user(request.user)
    hostel_id = request.GET.get("hostel") or request.POST.get("hostel")
    hostel = scoped.filter(pk=hostel_id).first() if hostel_id else scoped.first()

    date_str = request.GET.get("date") or request.POST.get("date") or timezone.localdate().isoformat()
    try:
        att_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        att_date = timezone.localdate()

    session_type = request.GET.get("session") or request.POST.get("session") or m.HostelAttendance.SessionType.NIGHT
    if session_type not in dict(m.HostelAttendance.SessionType.choices):
        session_type = m.HostelAttendance.SessionType.NIGHT

    can_edit = can(request.user, "hostel_attendance", FULL, "warden")

    allocs = []
    if hostel:
        allocs = list(
            m.HostelAllocation.objects.filter(hostel=hostel, status__in=["allocated", "checked_in"])
            .select_related("student__user", "student__parent", "room", "bed")
            .order_by("room__room_number", "student__roll_no")
        )

    existing = {}
    if hostel:
        for rec in m.HostelAttendance.objects.filter(hostel=hostel, date=att_date, session_type=session_type):
            existing[rec.student_id] = rec

    on_leave_ids = set()
    if hostel:
        on_leave_ids = set(
            m.HostelLeaveRequest.objects.filter(
                hostel=hostel,
                status__in=["approved", "out"],
                from_date__date__lte=att_date,
                to_date__date__gte=att_date,
            ).values_list("student_id", flat=True)
        )

    if request.method == "POST" and can_edit and hostel:
        ensure_hostel_scope(request.user, hostel)
        method = request.POST.get("method", "manual")
        if method not in dict(m.HostelAttendance.Method.choices):
            method = "manual"
        verify_now = bool(request.POST.get("verify_now"))
        unexplained_absences = []
        late_students = []

        for alloc in allocs:
            stu = alloc.student
            st_val = request.POST.get(f"st_{stu.pk}", "present")
            if st_val not in dict(m.HostelAttendance.Status.choices):
                st_val = "present"
            late_reason = request.POST.get(f"reason_{stu.pk}", "").strip()
            chk_time_str = request.POST.get(f"time_{stu.pk}", "").strip()
            chk_time = None
            if chk_time_str:
                try:
                    chk_time = datetime.strptime(chk_time_str, "%H:%M").time()
                except ValueError:
                    chk_time = None

            is_late = st_val == m.HostelAttendance.Status.LATE
            defaults = {
                "allocation": alloc,
                "hostel": hostel,
                "status": st_val,
                "method": method,
                "check_in_time": chk_time,
                "is_late_entry": is_late,
                "late_reason": late_reason,
                "marked_by": request.user,
            }
            if verify_now:
                defaults.update({
                    "verified_by_warden": True,
                    "verified_by": request.user,
                    "verified_at": timezone.now(),
                })
            m.HostelAttendance.objects.update_or_create(
                student=stu, date=att_date, session_type=session_type, defaults=defaults
            )
            if st_val == m.HostelAttendance.Status.ABSENT and stu.pk not in on_leave_ids:
                unexplained_absences.append(stu)
            elif is_late:
                late_students.append(stu)

        wardens = wardens_for_hostel(hostel)
        if unexplained_absences and wardens:
            names = ", ".join(s.roll_no for s in unexplained_absences[:10])
            notify(
                wardens,
                f"Unexplained Hostel Absence ({hostel.code})",
                f"{len(unexplained_absences)} student(s) absent without approved leave on {att_date:%d %b %Y} ({session_type}): {names}.",
                reverse("hostel:attendance_take") + f"?hostel={hostel.pk}&date={att_date.isoformat()}&session={session_type}",
                "danger",
                email=True,
            )
        for stu in late_students:
            notify(
                [stu.parent] + wardens,
                "Hostel Late Entry Alert",
                f"{stu.user.display_name} ({stu.roll_no}) recorded as Late Entry on {att_date:%d %b %Y} ({session_type}).",
                reverse("hostel:my_attendance"),
                "warning",
                email=True,
            )

        audit(request, "hostel.attendance_mark", hostel, f"{att_date} {session_type} ({len(allocs)} students)")
        messages.success(request, f"Hostel attendance saved for {len(allocs)} resident(s).")
        return redirect(f"{reverse('hostel:attendance_take')}?hostel={hostel.pk}&date={att_date.isoformat()}&session={session_type}")

    rows = []
    for a in allocs:
        rec = existing.get(a.student_id)
        default_status = rec.status if rec else ("leave" if a.student_id in on_leave_ids else "present")
        rows.append({"alloc": a, "rec": rec, "status": default_status, "on_leave": a.student_id in on_leave_ids})

    return render(request, "portal/hostel/attendance_take.html", {
        "hostels": scoped,
        "hostel": hostel,
        "att_date": att_date,
        "session_type": session_type,
        "sessions": m.HostelAttendance.SessionType.choices,
        "methods": m.HostelAttendance.Method.choices,
        "rows": rows,
        "can_edit": can_edit,
    })


@module_required("hostel_attendance", FULL, "warden")
@require_POST
def attendance_verify(request):
    hostel_id = request.POST.get("hostel")
    att_date = request.POST.get("date")
    session_type = request.POST.get("session")
    hostel = get_object_or_404(hostels_for_user(request.user), pk=hostel_id)
    updated = m.HostelAttendance.objects.filter(
        hostel=hostel, date=att_date, session_type=session_type
    ).update(verified_by_warden=True, verified_by=request.user, verified_at=timezone.now())
    audit(request, "hostel.attendance_verify", hostel, f"{att_date} {session_type} ({updated} rows)")
    messages.success(request, f"Verified {updated} attendance record(s).")
    return redirect(f"{reverse('hostel:attendance_take')}?hostel={hostel.pk}&date={att_date}&session={session_type}")


@module_required("hostel_attendance", FULL, "view", "warden")
def attendance_report(request):
    scoped = hostels_for_user(request.user)
    hostel_id = request.GET.get("hostel", "")
    month_str = request.GET.get("month") or timezone.localdate().strftime("%Y-%m")
    try:
        year, month = map(int, month_str.split("-"))
    except ValueError:
        today = timezone.localdate()
        year, month = today.year, today.month
        month_str = f"{year:04d}-{month:02d}"

    qs = m.HostelAttendance.objects.filter(hostel__in=scoped, date__year=year, date__month=month)
    if hostel_id:
        qs = qs.filter(hostel_id=hostel_id)

    summary = list(
        qs.values("student_id", "student__roll_no", "student__user__first_name", "student__user__last_name", "hostel__code")
        .annotate(
            total=Count("id"),
            present=Count("id", filter=Q(status="present")),
            late=Count("id", filter=Q(status="late")),
            leave=Count("id", filter=Q(status="leave")),
            absent=Count("id", filter=Q(status="absent")),
        )
        .order_by("hostel__code", "student__roll_no")
    )
    for row in summary:
        row["pct"] = round((row["present"] + row["late"]) * 100 / row["total"], 1) if row["total"] else 0

    recent = qs.select_related("student__user", "hostel", "verified_by")[:40]
    return render(request, "portal/hostel/attendance_report.html", {
        "hostels": scoped,
        "hostel_id": hostel_id,
        "month_str": month_str,
        "summary": summary,
        "recent": recent,
    })


@module_required("hostel_attendance", "own", "ward")
def my_attendance(request):
    student, wards = pick_student(request)
    qs = m.HostelAttendance.objects.filter(student=student).select_related("hostel", "verified_by") if student else m.HostelAttendance.objects.none()
    total = qs.count()
    present = qs.filter(status__in=["present", "late"]).count()
    pct = round(present * 100 / total, 1) if total else None
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(request, "portal/hostel/my_attendance.html", {
        "student": student,
        "wards": wards,
        "alloc": active_allocation_for(student),
        "page": page,
        "total": total,
        "present": present,
        "absent": qs.filter(status="absent").count(),
        "late": qs.filter(status="late").count(),
        "pct": pct,
    })
