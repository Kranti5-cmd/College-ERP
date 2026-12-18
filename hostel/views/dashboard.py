import json
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from accounts.models import Role
from cms.helpers import pick_student
from cms.models import Payment
from cms.permissions import FULL, can, module_required

from .. import models as m
from ..exports import export_pdf, export_xlsx
from ..services import active_allocation_for, hostels_for_user

ANNUAL_RENT_SCHEDULE = {
    ("non_ac", "single"): Decimal("85000.00"),
    ("non_ac", "double"): Decimal("75000.00"),
    ("non_ac", "triple"): Decimal("65000.00"),
    ("non_ac", "four"): Decimal("60000.00"),
    ("ac", "single"): Decimal("110000.00"),
    ("ac", "double"): Decimal("90000.00"),
    ("ac", "triple"): Decimal("80000.00"),
    ("ac", "four"): Decimal("70000.00"),
}
SHARING_LABELS = {
    "single": "Single",
    "double": "2 Sharing",
    "triple": "3 Sharing",
    "four": "4 Sharing",
}


def _build_register_row(alloc, alloc_fees):
    """Compute all 16 Hostel Student Register fields for an allocation."""
    raw_cat = alloc.room.category
    room_cat_code = "ac" if raw_cat in ("ac", "suite") else "non_ac"
    room_cat_label = "AC" if room_cat_code == "ac" else "Non-AC"
    rtype = alloc.room.room_type
    sharing_label = SHARING_LABELS.get(rtype, alloc.room.get_room_type_display())

    scheduled_annual = ANNUAL_RENT_SCHEDULE.get((room_cat_code, rtype))
    base_monthly = alloc.monthly_fee or alloc.monthly_rent or alloc.room.monthly_rent or Decimal("0.00")
    if alloc.payment_plan == m.HostelAllocation.PaymentPlan.ANNUAL and alloc_fees and alloc_fees[0].room_rent > 0:
        annual_rent = alloc_fees[0].room_rent.quantize(Decimal("0.01"))
        monthly_rent = (annual_rent / Decimal("12")).quantize(Decimal("0.01"))
    elif scheduled_annual and base_monthly == (scheduled_annual / Decimal("12")).quantize(Decimal("0.01")):
        annual_rent = scheduled_annual
        monthly_rent = base_monthly.quantize(Decimal("0.01"))
    else:
        monthly_rent = base_monthly.quantize(Decimal("0.01"))
        annual_rent = (monthly_rent * Decimal("12")).quantize(Decimal("0.01"))

    discount_amt = sum((f.total_discount for f in alloc_fees), Decimal("0.00")).quantize(Decimal("0.01"))
    if annual_rent > 0 and discount_amt > 0:
        discount_pct = ((discount_amt * Decimal("100")) / annual_rent).quantize(Decimal("0.01"))
    else:
        discount_pct = Decimal("0.00")
    final_annual_fee = max(annual_rent - discount_amt, Decimal("0.00")).quantize(Decimal("0.01"))

    total_billed = sum((f.net for f in alloc_fees), Decimal("0.00")).quantize(Decimal("0.01"))
    paid_amt = sum((f.paid for f in alloc_fees), Decimal("0.00")).quantize(Decimal("0.01"))
    balance_amt = sum((f.balance for f in alloc_fees), Decimal("0.00")).quantize(Decimal("0.01"))

    if alloc_fees and balance_amt <= Decimal("0.00"):
        payment_status = "Paid"
    elif paid_amt > Decimal("0.00"):
        payment_status = "Partial"
    else:
        payment_status = "Pending"

    return {
        "alloc": alloc,
        "student_name": alloc.student.user.display_name,
        "roll_no": alloc.student.roll_no,
        "hostel_name": alloc.hostel.name,
        "hostel_code": alloc.hostel.code,
        "block_name": alloc.room.block.name,
        "room_number": alloc.room.room_number,
        "room_cat_code": room_cat_code,
        "room_cat_label": room_cat_label,
        "room_type": rtype,
        "sharing_label": sharing_label,
        "monthly_rent": monthly_rent,
        "annual_rent": annual_rent,
        "discount_pct": discount_pct,
        "discount_amt": discount_amt,
        "final_annual_fee": final_annual_fee,
        "payment_plan": alloc.payment_plan,
        "payment_plan_label": "Yearly" if alloc.payment_plan == m.HostelAllocation.PaymentPlan.ANNUAL else "Monthly",
        "total_billed": total_billed,
        "paid_amt": paid_amt,
        "balance_amt": balance_amt,
        "payment_status": payment_status,
        "is_overdue": any(f.status == "Overdue" for f in alloc_fees),
        "is_demo": alloc.is_demo,
    }


@module_required("hostel", FULL, "view", "warden")
def dashboard(request):
    today = timezone.localdate()
    demo_alloc_count = m.HostelAllocation.objects.filter(
        is_demo=True, status__in=["allocated", "checked_in"]
    ).count()
    genuine_alloc_count = m.HostelAllocation.objects.filter(
        is_demo=False, status__in=["allocated", "checked_in"]
    ).count()
    raw_mode = request.GET.get("mode")
    if raw_mode in ("genuine", "demo"):
        mode = raw_mode
    elif genuine_alloc_count == 0 and demo_alloc_count > 0:
        mode = "demo"
    else:
        mode = "genuine"
    is_demo = mode == "demo"
    scoped_hostels = hostels_for_user(request.user).filter(is_demo=is_demo)
    hostels = scoped_hostels.filter(is_active=True)

    rooms = m.HostelRoom.objects.filter(hostel__in=scoped_hostels)
    beds = m.HostelBed.objects.filter(room__hostel__in=scoped_hostels)
    allocs = m.HostelAllocation.objects.filter(
        hostel__in=scoped_hostels, status__in=["allocated", "checked_in"], is_demo=is_demo
    ).select_related("student__user", "hostel", "room__block", "bed").order_by("student__roll_no")

    total_beds = beds.count()
    occupied_beds = beds.filter(is_occupied=True).count()
    available_beds = beds.filter(is_occupied=False, status="available").count()

    boys_students = allocs.filter(hostel__hostel_type=m.Hostel.HostelType.BOYS).count()
    girls_students = allocs.filter(hostel__hostel_type=m.Hostel.HostelType.GIRLS).count()

    hostel_fees = list(
        m.HostelFee.objects.filter(
            Q(allocation__hostel__in=scoped_hostels) | Q(allocation__isnull=True),
            is_demo=is_demo,
        ).select_related("invoice", "allocation")
    )
    fees_by_alloc = {}
    for hf in hostel_fees:
        if hf.allocation_id:
            fees_by_alloc.setdefault(hf.allocation_id, []).append(hf)
    pending_fees = sum((f.balance for f in hostel_fees), Decimal("0"))

    all_register_rows = [_build_register_row(a, fees_by_alloc.get(a.pk, [])) for a in allocs]

    # Register summary metrics (full scope)
    reg_total_students = len(all_register_rows)
    reg_ac_students = sum(1 for r in all_register_rows if r["room_cat_code"] == "ac")
    reg_non_ac_students = reg_total_students - reg_ac_students
    reg_monthly_students = sum(1 for r in all_register_rows if r["payment_plan"] == "monthly")
    reg_annual_students = sum(1 for r in all_register_rows if r["payment_plan"] == "annual")
    reg_total_revenue = sum((r["total_billed"] for r in all_register_rows), Decimal("0.00"))
    reg_total_collected = sum((r["paid_amt"] for r in all_register_rows), Decimal("0.00"))
    reg_total_pending = sum((r["balance_amt"] for r in all_register_rows), Decimal("0.00"))
    reg_total_discounts = sum((r["discount_amt"] for r in all_register_rows), Decimal("0.00"))

    # Search & filter Hostel Student Register
    reg_q = request.GET.get("reg_q", "").strip()
    reg_hostel = request.GET.get("reg_hostel", "").strip()
    reg_room = request.GET.get("reg_room", "").strip()
    reg_cat = request.GET.get("reg_cat", "").strip()
    reg_sharing = request.GET.get("reg_sharing", "").strip()
    reg_plan = request.GET.get("reg_plan", "").strip()
    reg_status = request.GET.get("reg_status", "").strip()

    register_rows = all_register_rows
    if reg_q:
        ql = reg_q.lower()
        register_rows = [r for r in register_rows if ql in r["student_name"].lower() or ql in r["roll_no"].lower()]
    if reg_hostel:
        register_rows = [r for r in register_rows if str(r["alloc"].hostel_id) == reg_hostel]
    if reg_room:
        rl = reg_room.lower()
        register_rows = [r for r in register_rows if rl in r["room_number"].lower()]
    if reg_cat:
        register_rows = [r for r in register_rows if r["room_cat_code"] == reg_cat]
    if reg_sharing:
        register_rows = [r for r in register_rows if r["room_type"] == reg_sharing]
    if reg_plan:
        register_rows = [r for r in register_rows if r["payment_plan"] == reg_plan]
    if reg_status:
        register_rows = [r for r in register_rows if r["payment_status"] == reg_status]

    export_fmt = request.GET.get("export", "").lower()
    if export_fmt in ("xlsx", "pdf"):
        headers = [
            "Student Full Name", "Roll Number", "Hostel Name", "Block / Building",
            "Room Number", "Room Type", "Sharing Type", "Monthly Rent (Rs)",
            "Annual Rent (Rs)", "Discount %", "Discount Amount (Rs)",
            "Final Annual Fee (Rs)", "Payment Plan", "Total Paid (Rs)",
            "Remaining Balance (Rs)", "Payment Status",
        ]
        exp_rows = [
            [
                r["student_name"], r["roll_no"], r["hostel_name"], r["block_name"],
                r["room_number"], r["room_cat_label"], r["sharing_label"], str(r["monthly_rent"]),
                str(r["annual_rent"]), f"{r['discount_pct']}%", str(r["discount_amt"]),
                str(r["final_annual_fee"]), r["payment_plan_label"], str(r["paid_amt"]),
                str(r["balance_amt"]), r["payment_status"],
            ]
            for r in register_rows
        ]
        tag = "demo" if is_demo else "genuine"
        if export_fmt == "xlsx":
            return export_xlsx(f"hostel_student_register_{tag}.xlsx", "Hostel Student Register", headers, exp_rows)
        return export_pdf(
            f"hostel_student_register_{tag}.pdf",
            "Hostel Student Register",
            f"Scope: {tag.upper()} | Total Students: {len(exp_rows)}",
            headers,
            exp_rows,
        )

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

    fee_inv_ids = [f.invoice_id for f in hostel_fees if f.invoice_id]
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
        "mode": mode,
        "is_demo": is_demo,
        "demo_alloc_count": demo_alloc_count,
        "genuine_alloc_count": genuine_alloc_count,
        "hostels": hostels,
        "register_rows": register_rows,
        "reg_total_students": reg_total_students,
        "reg_ac_students": reg_ac_students,
        "reg_non_ac_students": reg_non_ac_students,
        "reg_monthly_students": reg_monthly_students,
        "reg_annual_students": reg_annual_students,
        "reg_total_revenue": reg_total_revenue,
        "reg_total_collected": reg_total_collected,
        "reg_total_pending": reg_total_pending,
        "reg_total_discounts": reg_total_discounts,
        "reg_q": reg_q,
        "reg_hostel": reg_hostel,
        "reg_room": reg_room,
        "reg_cat": reg_cat,
        "reg_sharing": reg_sharing,
        "reg_plan": reg_plan,
        "reg_status": reg_status,
        "sharing_choices": [(k, v) for k, v in SHARING_LABELS.items()],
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


@module_required("hostel", FULL, "view", "warden")
def student_register_detail(request, alloc_id):
    scoped_hostels = hostels_for_user(request.user)
    alloc = get_object_or_404(
        m.HostelAllocation.objects.select_related(
            "student__user", "student__course", "student__batch",
            "hostel", "room__block", "room__floor", "bed",
        ),
        pk=alloc_id,
        hostel__in=scoped_hostels,
    )
    fees = list(
        m.HostelFee.objects.filter(allocation=alloc)
        .select_related("invoice", "fee_structure")
        .order_by("-created_at")
    )
    row = _build_register_row(alloc, fees)
    discounts = m.HostelDiscountRequest.objects.filter(
        Q(allocation=alloc) | Q(hostel_fee__in=fees)
    ).select_related("approved_by", "requested_by").order_by("-created_at")
    inv_ids = [f.invoice_id for f in fees if f.invoice_id]
    payments = Payment.objects.filter(invoice_id__in=inv_ids).select_related("invoice", "collected_by").order_by("-paid_at", "-created_at")
    return render(request, "portal/hostel/student_register_detail.html", {
        "alloc": alloc,
        "row": row,
        "fees": fees,
        "discounts": discounts,
        "payments": payments,
        "mode": "demo" if alloc.is_demo else "genuine",
    })
