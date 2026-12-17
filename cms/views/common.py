import json
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from accounts.models import AuditLog, Notification, Role
from website.models import Notice

from .. import models as m
from ..helpers import students_for
from ..permissions import can, module_required


def _institution_stats(user):
    """Institution-wide analytics (section 3.7). HODs get department-scoped numbers."""
    dept = user.department_id if user.role == Role.HOD else None
    students = m.Student.objects.filter(is_active=True).exclude(roll_no__startswith="DEMO-")
    faculty = m.FacultyProfile.objects.all()
    apps = m.Application.objects.all()
    invoices = m.Invoice.objects.exclude(student__roll_no__startswith="DEMO-")
    records = m.AttendanceRecord.objects.exclude(student__roll_no__startswith="DEMO-")
    marks = m.Mark.objects.filter(exam__is_published=True).exclude(student__roll_no__startswith="DEMO-")
    placements = m.PlacementApplication.objects.exclude(student__roll_no__startswith="DEMO-")
    if dept:
        students = students.filter(course__department_id=dept)
        faculty = faculty.filter(department_id=dept)
        apps = apps.filter(course__department_id=dept)
        invoices = invoices.filter(student__course__department_id=dept)
        records = records.filter(student__course__department_id=dept)
        marks = marks.filter(student__course__department_id=dept)
        placements = placements.filter(student__course__department_id=dept)

    dept_students = list(students.values("course__department__code").annotate(n=Count("id")).order_by("course__department__code"))
    dept_faculty = list(faculty.values("department__code").annotate(n=Count("id")).order_by("department__code"))

    total_rec = records.count()
    present = records.filter(status__in=["P", "L"]).count()
    dept_att = []
    for row in records.values("student__course__department__code").annotate(
        total=Count("id"), present=Count("id", filter=Q(status__in=["P", "L"]))
    ):
        dept_att.append({"dept": row["student__course__department__code"], "pct": round(row["present"] * 100 / row["total"], 1)})

    invoices_list = list(invoices.only("id", "student_id", "tuition_fee", "exam_fee", "other_fee", "concession"))
    paid_by_inv = dict(
        m.Payment.objects.filter(invoice__in=invoices, status="success")
        .values_list("invoice_id")
        .annotate(s=Sum("amount"))
    )
    ref_by_inv = dict(
        m.Refund.objects.filter(invoice__in=invoices, status="processed")
        .values_list("invoice_id")
        .annotate(s=Sum("amount"))
    )
    expected = Decimal("0")
    collected = Decimal("0")
    stu_totals = {}
    for i in invoices_list:
        net = max(i.tuition_fee + i.exam_fee + i.other_fee - i.concession, Decimal("0"))
        paid_i = (paid_by_inv.get(i.pk) or Decimal("0")) - (ref_by_inv.get(i.pk) or Decimal("0"))
        bal = max(net - paid_i, Decimal("0"))
        expected += net
        collected += paid_i
        row = stu_totals.setdefault(i.student_id, {"net": Decimal("0"), "bal": Decimal("0")})
        row["net"] += net
        row["bal"] += bal
    pending = max(expected - collected, Decimal("0"))
    paid_students_count = sum(1 for r in stu_totals.values() if r["net"] > 0 and r["bal"] <= 0)
    pending_students_count = sum(1 for r in stu_totals.values() if r["bal"] > 0)
    monthly_fee = list(
        m.Payment.objects.filter(invoice__in=invoices, status="success", paid_at__isnull=False)
        .annotate(mo=TruncMonth("paid_at")).values("mo").annotate(s=Sum("amount")).order_by("mo")
    )

    total_marks = marks.count()
    passed = marks.exclude(grade="F").count()
    pass_by_exam = []
    for row in marks.values("exam__name").annotate(t=Count("id"), p=Count("id", filter=~Q(grade="F"))).order_by("exam__name")[:8]:
        pass_by_exam.append({"exam": row["exam__name"], "pct": round(row["p"] * 100 / row["t"], 1)})

    placed_students = placements.filter(stage="selected").values("student").distinct().count()
    registered = m.PlacementProfile.objects.filter(is_registered=True)
    if dept:
        registered = registered.filter(student__course__department_id=dept)
    registered = registered.count()
    status_counts = {s: 0 for s, _ in m.Application.Status.choices}
    for row in apps.values("status").annotate(n=Count("id")):
        status_counts[row["status"]] = row["n"]
    app_trend = list(apps.annotate(mo=TruncMonth("created_at")).values("mo").annotate(n=Count("id")).order_by("mo"))

    return {
        "total_students": students.count(),
        "total_faculty": faculty.count(),
        "total_courses": m.Course.objects.filter(department_id=dept).count() if dept else m.Course.objects.count(),
        "attendance_pct": round(present * 100 / total_rec, 1) if total_rec else None,
        "fee_expected": expected, "fee_collected": collected, "fee_pending": pending,
        "fee_pct": round(collected * 100 / expected, 1) if expected else None,
        "paid_students_count": paid_students_count, "pending_students_count": pending_students_count,
        "pass_pct": round(passed * 100 / total_marks, 1) if total_marks else None,
        "placed": placed_students, "registered_for_placement": registered,
        "placement_pct": round(placed_students * 100 / registered, 1) if registered else None,
        "companies": m.Company.objects.filter(is_approved=True).count(),
        "highest_package": placements.filter(stage="selected").order_by("-offered_package").values_list("offered_package", flat=True).first(),
        "app_status": status_counts,
        "applications_total": apps.count(),
        "pending_leaves": m.LeaveRequest.objects.filter(status="pending", **({"faculty__department_id": dept} if dept else {})).count(),
        "charts": json.dumps({
            "deptStudents": {"labels": [r["course__department__code"] for r in dept_students], "data": [r["n"] for r in dept_students]},
            "deptFaculty": {"labels": [r["department__code"] for r in dept_faculty], "data": [r["n"] for r in dept_faculty]},
            "deptAttendance": {"labels": [r["dept"] for r in dept_att], "data": [r["pct"] for r in dept_att]},
            "fee": {"labels": [r["mo"].strftime("%b %y") for r in monthly_fee], "data": [float(r["s"]) for r in monthly_fee]},
            "feeSplit": {"labels": ["Collected", "Pending"], "data": [float(collected), float(pending)]},
            "passByExam": {"labels": [r["exam"] for r in pass_by_exam], "data": [r["pct"] for r in pass_by_exam]},
            "appStatus": {"labels": [str(l) for _, l in m.Application.Status.choices], "data": list(status_counts.values())},
            "appTrend": {"labels": [r["mo"].strftime("%b %y") for r in app_trend], "data": [r["n"] for r in app_trend]},
        }),
    }


def _student_summary(student):
    today = timezone.localdate()
    exams = m.ExamSchedule.objects.filter(exam__course=student.course, exam__semester=student.semester, date__gte=today)[:5]
    subjects = m.Subject.objects.filter(course=student.course, semester=student.semester)
    subject_att = []
    for s in subjects:
        pct = student.attendance_percentage(s)
        subject_att.append({"subject": s, "pct": pct})
    from hostel.models import HostelAttendance, HostelFee
    from hostel.services import active_allocation_for
    h_alloc = active_allocation_for(student)
    h_att_qs = HostelAttendance.objects.filter(student=student)
    h_att_tot = h_att_qs.count()
    h_att_pct = round(h_att_qs.filter(status__in=["present", "late"]).count() * 100 / h_att_tot, 1) if h_att_tot else None
    h_fee_due = sum((hf.balance for hf in HostelFee.objects.filter(student=student).select_related("invoice")), Decimal("0"))
    return {
        "student": student,
        "attendance": student.attendance_percentage(),
        "subject_att": subject_att,
        "cgpa": student.cgpa(),
        "backlogs": len(student.backlogs()),
        "fee_due": student.fee_due(),
        "upcoming_exams": exams,
        "today_classes": m.TimetableSlot.objects.filter(batch=student.batch, day=today.weekday()).select_related("subject", "faculty"),
        "job_apps": student.job_applications.select_related("job__company")[:5],
        "hostel_alloc": h_alloc,
        "hostel_att_pct": h_att_pct,
        "hostel_fee_due": h_fee_due,
        "charts": json.dumps({
            "subjects": {"labels": [a["subject"].code for a in subject_att], "data": [a["pct"] or 0 for a in subject_att]},
        }),
    }


@login_required
def dashboard(request):
    user = request.user
    ctx = {"today": timezone.localdate()}
    if user.role == Role.LIBRARIAN:
        return redirect("cms:library_dashboard")
    if user.role in (Role.STUDENT, Role.PARENT):
        students = list(students_for(user).select_related("user", "course", "batch"))
        ctx["summaries"] = [_student_summary(s) for s in students]
        if user.role == Role.STUDENT:
            ctx["applications"] = m.Application.objects.filter(applicant=user)
            ctx["open_jobs"] = m.JobPosting.objects.filter(is_open=True, deadline__gte=timezone.localdate()).count()
        ctx["notices"] = Notice.objects.filter(is_published=True)[:5]
        return render(request, "portal/dashboard_student.html", ctx)
    if user.role == Role.FACULTY:
        prof = getattr(user, "faculty_profile", None)
        today = timezone.localdate()
        ctx.update({
            "profile": prof,
            "subjects": m.Subject.objects.filter(faculty=user).select_related("course"),
            "today_classes": m.TimetableSlot.objects.filter(faculty=user, day=today.weekday()).select_related("subject", "batch"),
            "recent_sessions": m.AttendanceSession.objects.filter(faculty=user)[:6],
            "leaves": prof.leaves.all()[:5] if prof else [],
            "open_exams": m.Exam.objects.filter(marks_locked=False, is_published=False, course__subjects__faculty=user).distinct()[:5],
        })
        return render(request, "portal/dashboard_faculty.html", ctx)
    if user.role == Role.RECRUITER:
        companies = m.Company.objects.filter(recruiters=user)
        jobs = m.JobPosting.objects.filter(company__in=companies).annotate(n=Count("applications"))
        ctx.update({"companies": companies, "jobs": jobs,
                    "applicants": m.PlacementApplication.objects.filter(job__in=jobs).count(),
                    "selected": m.PlacementApplication.objects.filter(job__in=jobs, stage="selected").count()})
        return render(request, "portal/dashboard_recruiter.html", ctx)
    if user.role in (Role.HOSTEL_ADMIN, Role.CHIEF_WARDEN, Role.WARDEN):
        return redirect("hostel:dashboard")
    if user.role == Role.SECURITY:
        return redirect("hostel:gate_desk")
    if user.role == Role.MESS_MANAGER:
        return redirect("hostel:mess_dashboard")
    if user.role == Role.MAINTENANCE:
        return redirect("hostel:complaint_list")
    ctx.update(_institution_stats(user))
    ctx["show"] = {mod: can(user, mod) for mod in ["admission", "faculty", "attendance", "fees", "exams", "placement"]}
    ctx["recent_apps"] = m.Application.objects.select_related("course")[:6] if ctx["show"]["admission"] else []
    ctx["recent_payments"] = m.Payment.objects.filter(status="success").select_related("invoice__student__user")[:6] if ctx["show"]["fees"] else []
    ctx["recent_audit"] = AuditLog.objects.select_related("user")[:8] if can(user, "audit") else []
    return render(request, "portal/dashboard_admin.html", ctx)


@login_required
def notifications(request):
    qs = request.user.notifications.all()
    if request.method == "POST":
        qs.filter(is_read=False).update(is_read=True)
        return redirect("cms:notifications")
    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    return render(request, "portal/notifications.html", {"page": page})


@login_required
def notification_open(request, pk):
    n = get_object_or_404(Notification, pk=pk, user=request.user)
    n.is_read = True
    n.save(update_fields=["is_read"])
    return redirect(n.link or "cms:notifications")


def notification_feed(request):
    """Polled by the portal header for live notification updates."""
    if not request.user.is_authenticated:
        return JsonResponse({"unread": 0, "latest": []}, status=401)
    since = request.GET.get("since")
    qs = request.user.notifications.all()
    latest = list(qs.filter(is_read=False).values("id", "title", "level", "created_at")[:5])
    return JsonResponse({
        "unread": qs.filter(is_read=False).count(),
        "latest": [{**n, "created_at": timezone.localtime(n["created_at"]).strftime("%d %b %H:%M")} for n in latest],
        "since": since,
    })


@module_required("audit")
def audit_log(request):
    qs = AuditLog.objects.select_related("user")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(action__icontains=q) | Q(target__icontains=q) | Q(user__username__icontains=q))
    page = Paginator(qs, 30).get_page(request.GET.get("page"))
    return render(request, "portal/audit_log.html", {"page": page, "q": q})
