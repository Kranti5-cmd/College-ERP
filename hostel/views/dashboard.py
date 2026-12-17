import json
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.shortcuts import render
from django.utils import timezone

from accounts.models import Role
from cms.helpers import pick_student
from cms.models import Payment
from cms.permissions import FULL, can, module_required

from .. import models as m
from ..services import active_allocation_for, hostels_for_user


@module_required("hostel", FULL, "view", "warden")
def dashboard(request):
    today = timezone.localdate()
    mode = request.GET.get("mode", "genuine")
    is_demo = mode == "demo"
    scoped_hostels = hostels_for_user(request.user).filter(is_demo=is_demo)
    hostels = scoped_hostels.filter(is_active=True)

    rooms = m.HostelRoom.objects.filter(hostel__in=scoped_hostels)
    beds = m.HostelBed.objects.filter(room__hostel__in=scoped_hostels)
    allocs = m.HostelAllocation.objects.filter(
        hostel__in=scoped_hostels, status__in=["allocated", "checked_in"], is_demo=is_demo
    ).select_related("student__user", "hostel", "room", "bed")

    total_beds = beds.count()
    occupied_beds = beds.filter(is_occupied=True).count()
    available_beds = beds.filter(is_occupied=False, status="available").count()

    boys_students = allocs.filter(hostel__hostel_type=m.Hostel.HostelType.BOYS).count()
    girls_students = allocs.filter(hostel__hostel_type=m.Hostel.HostelType.GIRLS).count()

    hostel_fees = m.HostelFee.objects.filter(
        Q(allocation__hostel__in=scoped_hostels) | Q(allocation__isnull=True),
        is_demo=is_demo,
    ).select_related("invoice")
    pending_fees = sum((f.balance for f in hostel_fees), Decimal("0"))

    today_att = m.HostelAttendance.objects.filter(hostel__in=scoped_hostels, date=today)
    today_att_total = today_att.count()
    today_att_present = today_att.filter(status__in=["present", "late"]).count()
    today_att_pct = round(today_att_present * 100 / today_att_total, 1) if today_att_total else None

    pending_leaves = m.HostelLeaveRequest.objects.filter(hostel__in=scoped_hostels, status="pending").count()
    pending_complaints = m.HostelComplaint.objects.filter(
        hostel__in=scoped_hostels, status__in=["submitted", "under_review", "assigned", "in_progress"]
    ).count()
    active_visitors = m.HostelVisitor.objects.filter(hostel__in=scoped_hostels, approval_status="checked_in").count()

    # Charts (from actual database records)
    occ_labels = []
    occ_used = []
    occ_avail = []
    for h in hostels:
        occ_labels.append(h.code)
        occ_used.append(h.occupied_beds)
        occ_avail.append(h.available_beds)

    fee_inv_ids = hostel_fees.exclude(invoice_id__isnull=True).values_list("invoice_id", flat=True)
    monthly_fee = list(
        Payment.objects.filter(invoice_id__in=fee_inv_ids, status="success", paid_at__isnull=False)
        .annotate(mo=TruncMonth("paid_at"))
        .values("mo")
        .annotate(total=Sum("amount"))
        .order_by("mo")
    )

    att_stats = {s: 0 for s, _ in m.HostelAttendance.Status.choices}
    for row in m.HostelAttendance.objects.filter(hostel__in=scoped_hostels).values("status").annotate(n=Count("id")):
        att_stats[row["status"]] = row["n"]

    comp_stats = list(
        m.HostelComplaint.objects.filter(hostel__in=scoped_hostels)
        .values("category")
        .annotate(n=Count("id"))
        .order_by("-n")[:8]
    )
    cat_map = dict(m.HostelComplaint.Category.choices)

    recent_admissions = allocs.order_by("-created_at")[:6]
    recent_visitors = m.HostelVisitor.objects.filter(hostel__in=scoped_hostels).select_related("student__user", "hostel")[:6]
    emergency_alerts = m.HostelNotice.objects.filter(
        Q(hostel__in=scoped_hostels) | Q(hostel__isnull=True),
        is_published=True,
        is_emergency=True,
    )[:5]
    announcements = m.HostelNotice.objects.filter(
        Q(hostel__in=scoped_hostels) | Q(hostel__isnull=True),
        is_published=True,
        is_emergency=False,
    )[:6]

    charts = json.dumps({
        "occupancy": {"labels": occ_labels, "occupied": occ_used, "available": occ_avail},
        "feeMonthly": {
            "labels": [r["mo"].strftime("%b %y") for r in monthly_fee],
            "data": [float(r["total"]) for r in monthly_fee],
        },
        "attendance": {
            "labels": [str(lbl) for _, lbl in m.HostelAttendance.Status.choices],
            "data": list(att_stats.values()),
        },
        "complaints": {
            "labels": [cat_map.get(r["category"], r["category"]) for r in comp_stats],
            "data": [r["n"] for r in comp_stats],
        },
    })

    return render(request, "portal/hostel/dashboard.html", {
        "mode": "demo" if is_demo else "genuine",
        "is_demo": is_demo,
        "demo_alloc_count": m.HostelAllocation.objects.filter(is_demo=True, status__in=["allocated", "checked_in"]).count(),
        "genuine_alloc_count": m.HostelAllocation.objects.filter(is_demo=False, status__in=["allocated", "checked_in"]).count(),
        "total_hostels": hostels.count(),
        "total_rooms": rooms.count(),
        "total_beds": total_beds,
        "occupied_beds": occupied_beds,
        "available_beds": available_beds,
        "total_students": allocs.count(),
        "boys_students": boys_students,
        "girls_students": girls_students,
        "pending_fees": pending_fees,
        "today_att_pct": today_att_pct,
        "today_att_total": today_att_total,
        "pending_leaves": pending_leaves,
        "pending_complaints": pending_complaints,
        "active_visitors": active_visitors,
        "recent_admissions": recent_admissions,
        "recent_visitors": recent_visitors,
        "emergency_alerts": emergency_alerts,
        "announcements": announcements,
        "charts": charts,
        "can_manage": can(request.user, "hostel", FULL, "warden"),
    })


@module_required("hostel", "own", "ward")
def my_hostel(request):
    student, wards = pick_student(request)
    alloc = active_allocation_for(student)
    applications = student.hostel_applications.select_related("preferred_hostel") if student else []
    today = timezone.localdate()

    today_menu = None
    mess = None
    if alloc:
        mess = m.HostelMess.objects.filter(Q(hostel=alloc.hostel) | Q(hostel__isnull=True), is_active=True).first()
        if mess:
            today_menu = (
                m.HostelMessMenu.objects.filter(mess=mess, is_weekly_template=False, menu_date=today).first()
                or m.HostelMessMenu.objects.filter(mess=mess, is_weekly_template=True, day_of_week=today.weekday()).first()
            )

    att_qs = m.HostelAttendance.objects.filter(student=student) if student else m.HostelAttendance.objects.none()
    att_total = att_qs.count()
    att_present = att_qs.filter(status__in=["present", "late"]).count()
    att_pct = round(att_present * 100 / att_total, 1) if att_total else None

    fees = list(m.HostelFee.objects.filter(student=student).select_related("invoice")) if student else []
    fee_due = sum((f.balance for f in fees), Decimal("0"))

    notices = m.HostelNotice.objects.filter(is_published=True)
    if alloc:
        notices = notices.filter(Q(hostel=alloc.hostel) | Q(hostel__isnull=True))
    else:
        notices = notices.filter(hostel__isnull=True)

    rules = m.HostelRule.objects.filter(status="published")
    if alloc:
        rules = rules.filter(Q(hostel=alloc.hostel) | Q(hostel__isnull=True))

    warden_staff = []
    if alloc:
        warden_staff = m.HostelStaff.objects.filter(
            hostel=alloc.hostel, is_active=True, staff_role__in=["chief_warden", "warden", "assistant_warden"]
        )

    return render(request, "portal/hostel/student_portal.html", {
        "student": student,
        "wards": wards,
        "alloc": alloc,
        "applications": applications,
        "mess": mess,
        "today_menu": today_menu,
        "att_pct": att_pct,
        "att_total": att_total,
        "recent_att": att_qs[:8],
        "fees": fees[:5],
        "fee_due": fee_due,
        "recent_leaves": student.hostel_leave_requests.all()[:5] if student else [],
        "recent_complaints": student.hostel_complaints.all()[:5] if student else [],
        "notices": notices[:6],
        "rules_count": rules.count(),
        "warden_staff": warden_staff,
        "is_parent": request.user.role == Role.PARENT,
    })
