from django.contrib import messages
from django.core.exceptions import ValidationError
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
from ..services import active_allocation_for, allocate_bed, checkout_allocation, ensure_hostel_scope, hostels_for_user


@module_required("hostel", FULL, "own", "warden")
def apply(request):
    if request.user.role == Role.STUDENT:
        student, _ = pick_student(request)
        if not student:
            messages.warning(request, "You must be an enrolled student before applying for hostel accommodation.")
            return redirect("hostel:my_hostel")
        form = f.HostelApplicationForm(request.POST or None, request.FILES or None, student=student)
        if request.method == "POST" and form.is_valid():
            app = form.save(commit=False)
            app.student = student
            app.save()
            audit(request, "hostel.apply", app)
            notify(request.user, "Hostel Application Submitted", f"Application {app.application_no} received.", reverse("hostel:my_hostel"), "success")
            messages.success(request, f"Hostel application {app.application_no} submitted.")
            return redirect("hostel:my_hostel")
        return render(request, "portal/hostel/form.html", {
            "title": "Hostel Admission Application",
            "back_url": "hostel:my_hostel",
            "form": form,
        })

    # Staff creating an application on behalf of a student
    form = f.AdminHostelApplicationForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        app = form.save()
        audit(request, "hostel.apply_staff", app)
        messages.success(request, f"Hostel application {app.application_no} created.")
        return redirect("hostel:application_detail", app.pk)
    return render(request, "portal/hostel/form.html", {
        "title": "New Hostel Application",
        "back_url": "hostel:application_list",
        "form": form,
    })


@module_required("hostel", FULL, "view", "warden")
def application_list(request):
    scoped = hostels_for_user(request.user)
    qs = m.HostelApplication.objects.select_related("student__user", "student__course", "preferred_hostel")
    if request.user.role == Role.WARDEN:
        qs = qs.filter(Q(preferred_hostel__in=scoped) | Q(preferred_hostel__isnull=True))
    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    hostel_id = request.GET.get("hostel", "")
    if q:
        qs = qs.filter(Q(application_no__icontains=q) | Q(student__roll_no__icontains=q) | Q(student__user__first_name__icontains=q))
    if status:
        qs = qs.filter(status=status)
    if hostel_id:
        qs = qs.filter(preferred_hostel_id=hostel_id)
    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    return render(request, "portal/hostel/application_list.html", {
        "page": page,
        "q": q,
        "status": status,
        "hostel_id": hostel_id,
        "statuses": m.HostelApplication.Status.choices,
        "hostels": scoped,
        "can_edit": can(request.user, "hostel", FULL, "warden"),
    })


@module_required("hostel", FULL, "view", "warden")
def application_detail(request, pk):
    app = get_object_or_404(
        m.HostelApplication.objects.select_related("student__user", "student__course", "preferred_hostel", "reviewed_by"),
        pk=pk,
    )
    if request.user.role == Role.WARDEN and app.preferred_hostel:
        ensure_hostel_scope(request.user, app.preferred_hostel)
    can_edit = can(request.user, "hostel", FULL, "warden")

    scoped_hostels = hostels_for_user(request.user)
    avail_beds = m.HostelBed.objects.filter(
        is_occupied=False, status=m.HostelBed.Status.AVAILABLE, room__hostel__in=scoped_hostels
    ).select_related("room", "room__hostel", "room__block")

    if request.method == "POST" and can_edit:
        if "verify_flags" in request.POST:
            app.student_verified = bool(request.POST.get("student_verified"))
            app.fee_verified = bool(request.POST.get("fee_verified"))
            if app.status == m.HostelApplication.Status.SUBMITTED:
                app.status = m.HostelApplication.Status.UNDER_REVIEW
            app.reviewed_by = request.user
            app.reviewed_at = timezone.now()
            app.remarks = request.POST.get("remarks", app.remarks)
            app.save()
            audit(request, "hostel.app_verify", app, f"student={app.student_verified}, fee={app.fee_verified}")
            messages.success(request, "Verification status updated.")
            return redirect("hostel:application_detail", app.pk)

        if "decide" in request.POST:
            decision = request.POST["decide"]
            if decision in (m.HostelApplication.Status.APPROVED, m.HostelApplication.Status.REJECTED, m.HostelApplication.Status.UNDER_REVIEW):
                app.status = decision
                app.remarks = request.POST.get("remarks", app.remarks)
                app.reviewed_by = request.user
                app.reviewed_at = timezone.now()
                app.save()
                audit(request, f"hostel.app_{decision}", app, app.remarks)
                notify(
                    [app.student.user, app.student.parent],
                    f"Hostel Application {app.get_status_display()}",
                    f"Application {app.application_no} is now {app.get_status_display()}. {app.remarks}",
                    reverse("hostel:my_hostel"),
                    "success" if decision == "approved" else "danger",
                    email=True,
                )
                messages.success(request, f"Application marked as {app.get_status_display()}.")
            return redirect("hostel:application_detail", app.pk)

        if "allocate" in request.POST:
            if app.status != m.HostelApplication.Status.APPROVED:
                messages.error(request, "Approve the application before allocating a bed.")
                return redirect("hostel:application_detail", app.pk)
            bed_id = request.POST.get("bed")
            if not bed_id:
                messages.error(request, "Please select an available bed.")
                return redirect("hostel:application_detail", app.pk)
            try:
                from datetime import datetime
                j_str = request.POST.get("joining_date", "").strip()
                join_dt = datetime.strptime(j_str, "%Y-%m-%d").date() if j_str else None
                alloc = allocate_bed(
                    student=app.student,
                    bed_id=bed_id,
                    academic_year=app.academic_year,
                    user=request.user,
                    application=app,
                    allocation_type="new",
                    check_in_now=bool(request.POST.get("check_in_now")),
                    joining_date=join_dt,
                    payment_plan=request.POST.get("payment_plan", "monthly"),
                    generate_first_invoice=bool(request.POST.get("generate_first_invoice", "1")),
                    request=request,
                )
                messages.success(request, f"Bed allocated! Admission No: {alloc.admission_no}.")
                return redirect("hostel:allocation_list")
            except (ValidationError, ValueError) as exc:
                msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                messages.error(request, msg)
                return redirect("hostel:application_detail", app.pk)

    return render(request, "portal/hostel/application_detail.html", {
        "app": app,
        "avail_beds": avail_beds,
        "active_alloc": active_allocation_for(app.student),
        "can_edit": can_edit,
    })


@module_required("hostel", FULL, "view", "warden")
def allocation_list(request):
    scoped = hostels_for_user(request.user)
    mode = request.GET.get("mode", "genuine")
    is_demo = mode == "demo"
    qs = m.HostelAllocation.objects.filter(hostel__in=scoped, is_demo=is_demo).select_related("student__user", "hostel", "room", "bed")
    q = request.GET.get("q", "").strip()
    hostel_id = request.GET.get("hostel", "")
    status = request.GET.get("status", "")
    if q:
        qs = qs.filter(Q(admission_no__icontains=q) | Q(student__roll_no__icontains=q) | Q(student__user__first_name__icontains=q) | Q(room__room_number__icontains=q))
    if hostel_id:
        qs = qs.filter(hostel_id=hostel_id)
    if status:
        qs = qs.filter(status=status)
    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    change_requests = m.HostelChangeRequest.objects.filter(
        current_allocation__hostel__in=scoped, status="pending"
    ).select_related("student__user", "current_allocation__room", "target_hostel")
    return render(request, "portal/hostel/allocation_list.html", {
        "page": page,
        "q": q,
        "hostel_id": hostel_id,
        "status": status,
        "mode": mode,
        "demo_count": m.HostelAllocation.objects.filter(hostel__in=scoped, is_demo=True).count(),
        "genuine_count": m.HostelAllocation.objects.filter(hostel__in=scoped, is_demo=False).count(),
        "hostels": scoped,
        "statuses": m.HostelAllocation.Status.choices,
        "change_requests": change_requests,
        "can_edit": can(request.user, "hostel", FULL, "warden"),
    })


@module_required("hostel", FULL, "warden")
def allocate_direct(request):
    scoped = hostels_for_user(request.user)
    form = f.AllocateBedForm(request.POST or None, hostels_qs=scoped)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            replace = d["allocation_type"] in ("room_change", "transfer", "renewal")
            alloc = allocate_bed(
                student=d["student"],
                bed_id=d["bed"].pk,
                academic_year=d["academic_year"],
                user=request.user,
                allocation_type=d["allocation_type"],
                check_in_now=d["check_in_now"],
                joining_date=d["joining_date"],
                payment_plan=d["payment_plan"],
                generate_first_invoice=d["generate_first_invoice"],
                notes=d["notes"],
                request=request,
                replace_existing=replace,
            )
            messages.success(request, f"Allocated {alloc.bed.bed_code} to {alloc.student} ({alloc.admission_no}).")
            return redirect("hostel:allocation_list")
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
    empty_alert = ""
    if not form.fields["bed"].queryset.exists():
        from django.urls import reverse
        empty_alert = (
            f'No available beds exist yet. First add a Block, Floor, Room, and Beds under '
            f'<a href="{reverse("hostel:hostel_list")}"><strong>Hostels &amp; Rooms</strong></a>.'
        )
    return render(request, "portal/hostel/form.html", {
        "title": "Allocate Room & Bed",
        "back_url": "hostel:allocation_list",
        "form": form,
        "empty_alert": empty_alert,
    })


@module_required("hostel", FULL, "warden")
@require_POST
def allocation_action(request, pk, action):
    alloc = get_object_or_404(m.HostelAllocation.objects.filter(hostel__in=hostels_for_user(request.user)), pk=pk)
    if action == "checkin" and alloc.status == m.HostelAllocation.Status.ALLOCATED:
        alloc.status = m.HostelAllocation.Status.CHECKED_IN
        alloc.check_in_at = timezone.now()
        alloc.save(update_fields=["status", "check_in_at", "updated_at"])
        audit(request, "hostel.checkin", alloc)
        messages.success(request, f"{alloc.student.roll_no} checked in.")
    elif action == "checkout" and alloc.is_active:
        from datetime import datetime
        exit_str = request.POST.get("exit_date", "").strip()
        exit_dt = None
        if exit_str:
            try:
                exit_dt = datetime.strptime(exit_str, "%Y-%m-%d").date()
            except ValueError:
                exit_dt = None
        checkout_allocation(
            alloc,
            user=request.user,
            request=request,
            notes=request.POST.get("notes", ""),
            exit_date=exit_dt,
            prorate=request.POST.get("prorate") == "1",
        )
        messages.success(request, f"{alloc.student.roll_no} checked out and bed freed.")
    else:
        messages.error(request, "Action not valid for current allocation state.")
    return redirect("hostel:allocation_list")


@module_required("hostel", FULL, "warden")
def change_request_handle(request, pk):
    cr = get_object_or_404(
        m.HostelChangeRequest.objects.select_related("student__user", "current_allocation__room", "current_allocation__bed"),
        pk=pk,
    )
    ensure_hostel_scope(request.user, cr.current_allocation.hostel)
    scoped = hostels_for_user(request.user)
    avail_beds = m.HostelBed.objects.filter(
        is_occupied=False, status=m.HostelBed.Status.AVAILABLE, room__hostel__in=scoped
    ).select_related("room", "room__hostel", "room__block")
    if cr.target_hostel_id:
        avail_beds = avail_beds.filter(room__hostel_id=cr.target_hostel_id)

    if request.method == "POST":
        decision = request.POST.get("decision")
        if decision == "reject":
            cr.status = m.HostelChangeRequest.Status.REJECTED
            cr.reviewed_by = request.user
            cr.remarks = request.POST.get("remarks", "")
            cr.save()
            audit(request, "hostel.change_reject", cr)
            notify([cr.student.user, cr.student.parent], "Hostel Change Request Rejected", cr.remarks or "Request declined.", reverse("hostel:my_hostel"), "warning")
            messages.info(request, "Request rejected.")
            return redirect("hostel:allocation_list")
        if decision == "approve":
            bed_id = request.POST.get("bed")
            if not bed_id:
                messages.error(request, "Select a target bed to complete the room change / transfer.")
            else:
                try:
                    new_alloc = allocate_bed(
                        student=cr.student,
                        bed_id=bed_id,
                        academic_year=request.POST.get("academic_year") or cr.current_allocation.academic_year,
                        user=request.user,
                        allocation_type=cr.request_type,
                        check_in_now=True,
                        notes=f"Approved {cr.get_request_type_display()}: {cr.reason}",
                        request=request,
                        replace_existing=True,
                    )
                    cr.status = m.HostelChangeRequest.Status.APPROVED
                    cr.reviewed_by = request.user
                    cr.remarks = request.POST.get("remarks", "")
                    cr.save()
                    messages.success(request, f"Completed! New allocation: {new_alloc.admission_no}.")
                    return redirect("hostel:allocation_list")
                except ValidationError as exc:
                    messages.error(request, "; ".join(exc.messages))
    return render(request, "portal/hostel/change_request.html", {"cr": cr, "avail_beds": avail_beds})


@module_required("hostel", "own")
def request_change(request):
    student, _ = pick_student(request)
    alloc = active_allocation_for(student)
    if not alloc:
        messages.warning(request, "You need an active hostel allocation before requesting a room change or renewal.")
        return redirect("hostel:my_hostel")
    form = f.HostelChangeRequestForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        cr = form.save(commit=False)
        cr.student = student
        cr.current_allocation = alloc
        cr.save()
        audit(request, "hostel.change_request", cr)
        messages.success(request, f"{cr.get_request_type_display()} request submitted.")
        return redirect("hostel:my_hostel")
    return render(request, "portal/hostel/form.html", {
        "title": "Room Change / Hostel Transfer / Renewal",
        "back_url": "hostel:my_hostel",
        "form": form,
    })
