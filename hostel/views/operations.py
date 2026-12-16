from datetime import datetime

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Avg, Q, Sum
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


# --------------------------------------------------------------------------- Visitors
@module_required("hostel_visitor", FULL, "view", "warden")
def visitor_list(request):
    scoped = hostels_for_user(request.user)
    qs = m.HostelVisitor.objects.filter(hostel__in=scoped).select_related("hostel", "student__user", "approved_by", "security_verified_by")
    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    emergency = request.GET.get("emergency", "")
    if q:
        qs = qs.filter(Q(visitor_pass_no__icontains=q) | Q(visitor_name__icontains=q) | Q(mobile__icontains=q) | Q(student__roll_no__icontains=q))
    if status:
        qs = qs.filter(approval_status=status)
    if emergency == "1":
        qs = qs.filter(is_emergency=True)

    can_edit = can(request.user, "hostel_visitor", FULL, "warden")
    form = f.HostelVisitorForm(request.POST or None, hostels_qs=scoped)
    if request.method == "POST" and can_edit and form.is_valid():
        v = form.save(commit=False)
        if can(request.user, "hostel_visitor", FULL, "warden"):
            # If warden/admin registers directly with ID verified, keep pending or allow immediate approve via button
            if request.POST.get("approve_now") and v.id_verified:
                v.is_authorized = True
                v.approval_status = m.HostelVisitor.ApprovalStatus.APPROVED
                v.approved_by = request.user
        v.save()
        audit(request, "hostel.visitor_register", v)
        notify([v.student.user, v.student.parent], "Hostel Visitor Registered", f"{v.visitor_name} ({v.relationship}) registered to visit.", reverse("hostel:my_visitors"), "info")
        messages.success(request, f"Visitor pass {v.visitor_pass_no} created.")
        return redirect("hostel:visitor_list")

    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    return render(request, "portal/hostel/visitor_list.html", {
        "page": page,
        "form": form,
        "q": q,
        "status": status,
        "emergency": emergency,
        "statuses": m.HostelVisitor.ApprovalStatus.choices,
        "can_edit": can_edit,
    })


@module_required("hostel_visitor", FULL, "warden")
@require_POST
def visitor_action(request, pk, action):
    v = get_object_or_404(m.HostelVisitor.objects.select_related("hostel", "student__user", "student__parent"), pk=pk)
    ensure_hostel_scope(request.user, v.hostel)
    if action == "approve":
        v.is_authorized = True
        v.approval_status = m.HostelVisitor.ApprovalStatus.APPROVED
        v.approved_by = request.user
        v.save()
        audit(request, "hostel.visitor_approve", v)
        messages.success(request, f"Visitor {v.visitor_pass_no} approved.")
    elif action == "reject":
        v.is_authorized = False
        v.approval_status = m.HostelVisitor.ApprovalStatus.REJECTED
        v.approved_by = request.user
        v.save()
        audit(request, "hostel.visitor_reject", v)
        messages.info(request, f"Visitor {v.visitor_pass_no} denied.")
    elif action == "checkin":
        if request.POST.get("id_verified") == "1":
            v.id_verified = True
        if not v.is_authorized or v.approval_status != m.HostelVisitor.ApprovalStatus.APPROVED:
            messages.error(request, "Only approved/authorized visitors may enter the hostel.")
            return redirect("hostel:visitor_list")
        if not v.id_verified:
            messages.error(request, "Visitor ID must be verified before check-in.")
            return redirect("hostel:visitor_list")
        v.approval_status = m.HostelVisitor.ApprovalStatus.CHECKED_IN
        v.security_verified_by = request.user
        v.entry_at = timezone.now()
        v.save()
        audit(request, "hostel.visitor_checkin", v)
        messages.success(request, f"Visitor {v.visitor_name} checked in.")
    elif action == "checkout":
        if v.approval_status == m.HostelVisitor.ApprovalStatus.CHECKED_IN:
            v.approval_status = m.HostelVisitor.ApprovalStatus.CHECKED_OUT
            v.exit_at = timezone.now()
            v.save()
            audit(request, "hostel.visitor_checkout", v)
            messages.success(request, f"Visitor {v.visitor_name} checked out.")
    return redirect("hostel:visitor_list")


@module_required("hostel_visitor", "own", "ward")
def my_visitors(request):
    student, wards = pick_student(request)
    qs = student.hostel_visitors.select_related("hostel") if student else m.HostelVisitor.objects.none()
    return render(request, "portal/hostel/my_visitors.html", {
        "student": student,
        "wards": wards,
        "visitors": qs[:30],
    })


# --------------------------------------------------------------------------- Mess Management
@module_required("hostel_mess", FULL, "view")
def mess_dashboard(request):
    today = timezone.localdate()
    messes = m.HostelMess.objects.select_related("hostel", "manager")
    mess_id = request.GET.get("mess") or request.POST.get("mess_id")
    active_mess = messes.filter(pk=mess_id).first() if mess_id else messes.first()
    can_edit = can(request.user, "hostel_mess", FULL)

    mess_form = f.HostelMessForm(request.POST if "save_mess" in request.POST else None)
    menu_form = f.HostelMessMenuForm(
        request.POST if "save_menu" in request.POST else None,
        initial={"mess": active_mess, "menu_date": today},
    )
    expense_form = f.HostelMessExpenseForm(
        request.POST if "save_expense" in request.POST else None,
        initial={"mess": active_mess, "date": today},
    )

    if request.method == "POST" and can_edit:
        if "save_mess" in request.POST and mess_form.is_valid():
            obj = mess_form.save()
            audit(request, "hostel.mess_create", obj)
            messages.success(request, f"Mess '{obj.name}' saved.")
            return redirect(f"{reverse('hostel:mess_dashboard')}?mess={obj.pk}")
        if "save_menu" in request.POST and menu_form.is_valid():
            menu = menu_form.save(commit=False)
            menu.updated_by = request.user
            menu.save()
            audit(request, "hostel.mess_menu", menu)
            messages.success(request, "Mess menu saved.")
            return redirect(f"{reverse('hostel:mess_dashboard')}?mess={menu.mess_id}")
        if "save_expense" in request.POST and expense_form.is_valid():
            exp = expense_form.save(commit=False)
            exp.recorded_by = request.user
            exp.save()
            audit(request, "hostel.mess_expense", exp)
            messages.success(request, "Mess expense recorded.")
            return redirect(f"{reverse('hostel:mess_dashboard')}?mess={exp.mess_id}")

    daily_menus = m.HostelMessMenu.objects.filter(is_weekly_template=False)
    weekly_menus = m.HostelMessMenu.objects.filter(is_weekly_template=True)
    expenses = m.HostelMessExpense.objects.select_related("mess")
    feedbacks = m.HostelMessFeedback.objects.select_related("mess", "student__user")
    meal_qs = m.HostelMealAttendance.objects.filter(date=today)
    if active_mess:
        daily_menus = daily_menus.filter(mess=active_mess)
        weekly_menus = weekly_menus.filter(mess=active_mess)
        expenses = expenses.filter(mess=active_mess)
        feedbacks = feedbacks.filter(mess=active_mess)
        meal_qs = meal_qs.filter(mess=active_mess)

    month_expense_total = expenses.filter(date__year=today.year, date__month=today.month).aggregate(s=Sum("amount"))["s"] or 0
    avg_rating = feedbacks.aggregate(a=Avg("rating"))["a"]

    return render(request, "portal/hostel/mess_dashboard.html", {
        "messes": messes,
        "active_mess": active_mess,
        "mess_form": mess_form,
        "menu_form": menu_form,
        "expense_form": expense_form,
        "daily_menus": daily_menus[:14],
        "weekly_menus": weekly_menus.order_by("day_of_week"),
        "expenses": expenses[:20],
        "feedbacks": feedbacks[:15],
        "today_meals": meal_qs.filter(attended=True).count(),
        "month_expense_total": month_expense_total,
        "avg_rating": round(avg_rating, 1) if avg_rating else None,
        "can_edit": can_edit,
    })


@module_required("hostel_mess", FULL)
def mess_attendance(request):
    messes = m.HostelMess.objects.filter(is_active=True)
    mess_id = request.GET.get("mess") or request.POST.get("mess")
    mess = messes.filter(pk=mess_id).first() if mess_id else messes.first()
    date_str = request.GET.get("date") or request.POST.get("date") or timezone.localdate().isoformat()
    try:
        meal_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        meal_date = timezone.localdate()
    meal_type = request.GET.get("meal") or request.POST.get("meal") or m.HostelMealAttendance.MealType.LUNCH

    allocs = m.HostelAllocation.objects.filter(status__in=["allocated", "checked_in"]).select_related("student__user", "hostel")
    if mess and mess.hostel_id:
        allocs = allocs.filter(hostel_id=mess.hostel_id)

    if request.method == "POST" and mess:
        for a in allocs:
            attended = request.POST.get(f"att_{a.student_id}") == "1"
            pref = request.POST.get(f"pref_{a.student_id}", "veg")
            m.HostelMealAttendance.objects.update_or_create(
                student=a.student,
                date=meal_date,
                meal_type=meal_type,
                defaults={"mess": mess, "attended": attended, "food_preference": pref, "marked_by": request.user},
            )
        audit(request, "hostel.mess_attendance", mess, f"{meal_date} {meal_type}")
        messages.success(request, "Meal attendance saved.")
        return redirect(f"{reverse('hostel:mess_attendance')}?mess={mess.pk}&date={meal_date.isoformat()}&meal={meal_type}")

    existing = {r.student_id: r for r in m.HostelMealAttendance.objects.filter(date=meal_date, meal_type=meal_type)}
    rows = [{"alloc": a, "rec": existing.get(a.student_id)} for a in allocs]
    return render(request, "portal/hostel/mess_attendance.html", {
        "messes": messes,
        "mess": mess,
        "meal_date": meal_date,
        "meal_type": meal_type,
        "meal_types": m.HostelMealAttendance.MealType.choices,
        "prefs": m.HostelApplication.DietaryPreference.choices,
        "rows": rows,
    })


@module_required("hostel_mess", "own", "ward")
def my_mess(request):
    student, wards = pick_student(request)
    alloc = active_allocation_for(student)
    today = timezone.localdate()
    messes = m.HostelMess.objects.filter(is_active=True)
    if alloc:
        mess = messes.filter(Q(hostel=alloc.hostel) | Q(hostel__isnull=True)).first()
    else:
        mess = messes.first()

    fb_form = f.HostelMessFeedbackForm(
        request.POST or None,
        initial={"mess": mess, "date": today},
    )
    if request.method == "POST" and request.user.role == Role.STUDENT and student and fb_form.is_valid():
        fb = fb_form.save(commit=False)
        fb.student = student
        fb.save()
        messages.success(request, "Thank you for your mess feedback.")
        return redirect("hostel:my_mess")

    today_menu = None
    weekly = []
    if mess:
        today_menu = (
            m.HostelMessMenu.objects.filter(mess=mess, is_weekly_template=False, menu_date=today).first()
            or m.HostelMessMenu.objects.filter(mess=mess, is_weekly_template=True, day_of_week=today.weekday()).first()
        )
        weekly = m.HostelMessMenu.objects.filter(mess=mess, is_weekly_template=True).order_by("day_of_week")

    meals = m.HostelMealAttendance.objects.filter(student=student)[:20] if student else []
    return render(request, "portal/hostel/my_mess.html", {
        "student": student,
        "wards": wards,
        "alloc": alloc,
        "mess": mess,
        "today_menu": today_menu,
        "weekly": weekly,
        "meals": meals,
        "fb_form": fb_form,
        "is_student": request.user.role == Role.STUDENT,
    })


# --------------------------------------------------------------------------- Complaints & Maintenance
@module_required("hostel_complaint", FULL, "view", "warden", "mess", "staff")
def complaint_list(request):
    scoped = hostels_for_user(request.user)
    qs = m.HostelComplaint.objects.filter(hostel__in=scoped).select_related("student__user", "hostel", "room", "assigned_to")
    lvl = can(request.user, "hostel_complaint", "mess") and not can(request.user, "hostel_complaint", FULL, "warden", "view")
    if request.user.role == Role.MESS_MANAGER:
        qs = qs.filter(category=m.HostelComplaint.Category.MESS)
    elif request.user.role == Role.MAINTENANCE:
        qs = qs.filter(Q(assigned_to__user=request.user) | Q(status__in=["assigned", "in_progress"]))

    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    category = request.GET.get("category", "")
    priority = request.GET.get("priority", "")
    if q:
        qs = qs.filter(Q(ticket_no__icontains=q) | Q(subject__icontains=q) | Q(student__roll_no__icontains=q))
    if status:
        qs = qs.filter(status=status)
    if category:
        qs = qs.filter(category=category)
    if priority:
        qs = qs.filter(priority=priority)

    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    maint_tasks = m.HostelMaintenance.objects.filter(hostel__in=scoped).select_related("hostel", "room", "assigned_staff")[:15]
    return render(request, "portal/hostel/complaint_list.html", {
        "page": page,
        "maint_tasks": maint_tasks,
        "q": q,
        "status": status,
        "category": category,
        "priority": priority,
        "statuses": m.HostelComplaint.Status.choices,
        "categories": m.HostelComplaint.Category.choices,
        "priorities": m.HostelComplaint.Priority.choices,
        "can_manage": can(request.user, "hostel_complaint", FULL, "warden", "staff", "mess"),
    })


@module_required("hostel_complaint", FULL, "view", "warden", "mess", "staff")
def complaint_detail(request, pk):
    c = get_object_or_404(
        m.HostelComplaint.objects.select_related("student__user", "hostel", "room", "assigned_to", "reviewed_by"),
        pk=pk,
    )
    ensure_hostel_scope(request.user, c.hostel)
    staff_list = m.HostelStaff.objects.filter(is_active=True).filter(Q(hostel=c.hostel) | Q(hostel__isnull=True))
    can_update = can(request.user, "hostel_complaint", FULL, "warden", "mess", "staff")

    if request.method == "POST" and can_update:
        new_status = request.POST.get("status", c.status)
        if new_status in dict(m.HostelComplaint.Status.choices):
            c.status = new_status
        staff_id = request.POST.get("assigned_to")
        if staff_id:
            c.assigned_to = m.HostelStaff.objects.filter(pk=staff_id).first()
            if c.status in (m.HostelComplaint.Status.SUBMITTED, m.HostelComplaint.Status.UNDER_REVIEW):
                c.status = m.HostelComplaint.Status.ASSIGNED
        deadline_str = request.POST.get("deadline", "").strip()
        if deadline_str:
            try:
                c.deadline = datetime.strptime(deadline_str, "%Y-%m-%d").date()
            except ValueError:
                pass
        c.resolution_notes = request.POST.get("resolution_notes", c.resolution_notes)
        if not c.reviewed_by:
            c.reviewed_by = request.user
        if c.status == m.HostelComplaint.Status.RESOLVED and not c.resolved_at:
            c.resolved_at = timezone.now()
        c.save()

        if request.POST.get("create_maintenance") == "1":
            m.HostelMaintenance.objects.get_or_create(
                complaint=c,
                defaults={
                    "hostel": c.hostel,
                    "room": c.room,
                    "title": c.subject,
                    "category": c.category,
                    "assigned_staff": c.assigned_to,
                    "deadline": c.deadline,
                    "status": "in_progress" if c.status == "in_progress" else "scheduled",
                },
            )

        audit(request, "hostel.complaint_update", c, f"status={c.status}")
        notify(
            [c.student.user],
            f"Complaint {c.ticket_no} Updated",
            f"Status is now {c.get_status_display()}. {c.resolution_notes}",
            reverse("hostel:my_complaints"),
            "success" if c.status == "resolved" else "info",
        )
        messages.success(request, f"Complaint {c.ticket_no} updated.")
        return redirect("hostel:complaint_detail", c.pk)

    return render(request, "portal/hostel/complaint_detail.html", {
        "c": c,
        "staff_list": staff_list,
        "statuses": m.HostelComplaint.Status.choices,
        "can_update": can_update,
    })


@module_required("hostel_complaint", FULL, "warden", "staff")
def maintenance_form(request, pk=None):
    scoped = hostels_for_user(request.user)
    obj = get_object_or_404(m.HostelMaintenance.objects.filter(hostel__in=scoped), pk=pk) if pk else None
    form = f.HostelMaintenanceForm(request.POST or None, instance=obj, hostels_qs=scoped)
    if request.method == "POST" and form.is_valid():
        mt = form.save(commit=False)
        if mt.status == m.HostelMaintenance.Status.COMPLETED and not mt.completed_at:
            mt.completed_at = timezone.now()
        mt.save()
        audit(request, "hostel.maintenance_save", mt)
        messages.success(request, f"Maintenance work order {mt.work_order_no} saved.")
        return redirect("hostel:complaint_list")
    return render(request, "portal/hostel/form.html", {
        "title": "Edit Maintenance Work Order" if obj else "New Maintenance Work Order",
        "back_url": "hostel:complaint_list",
        "form": form,
    })


@module_required("hostel_complaint", "own")
def my_complaints(request):
    student, _ = pick_student(request)
    alloc = active_allocation_for(student)
    form = f.HostelComplaintForm(request.POST or None, request.FILES or None)
    if request.method == "POST":
        if "feedback_id" in request.POST:
            comp = get_object_or_404(m.HostelComplaint, pk=request.POST["feedback_id"], student=student)
            try:
                rating = int(request.POST.get("rating", "5"))
                comp.student_rating = min(max(rating, 1), 5)
            except ValueError:
                comp.student_rating = 5
            comp.student_feedback = request.POST.get("student_feedback", "").strip()
            comp.status = m.HostelComplaint.Status.CLOSED
            comp.save()
            messages.success(request, "Feedback submitted. Ticket closed.")
            return redirect("hostel:my_complaints")
        if not alloc:
            messages.error(request, "You need an active hostel allocation to submit a hostel complaint.")
            return redirect("hostel:my_complaints")
        if form.is_valid():
            c = form.save(commit=False)
            c.student = student
            c.hostel = alloc.hostel
            c.room = alloc.room
            c.save()
            audit(request, "hostel.complaint_submit", c)
            notify(
                wardens_for_hostel(alloc.hostel),
                f"New Hostel Complaint ({c.ticket_no})",
                f"[{c.get_priority_display()}] {c.subject} — {student.roll_no}",
                reverse("hostel:complaint_detail", args=[c.pk]),
                "warning",
            )
            messages.success(request, f"Complaint {c.ticket_no} submitted.")
            return redirect("hostel:my_complaints")
    complaints = student.hostel_complaints.select_related("hostel", "room", "assigned_to") if student else []
    return render(request, "portal/hostel/my_complaints.html", {
        "student": student,
        "alloc": alloc,
        "form": form,
        "complaints": complaints,
    })
