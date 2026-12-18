import json
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate, TruncMonth, TruncYear
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import Role
from accounts.utils import audit, notify
from cms.helpers import ensure_student_access, pick_student
from cms.models import Payment, Refund
from cms.permissions import FULL, can, module_required

from .. import forms as f
from .. import models as m
from ..exports import export_pdf, export_receipt_pdf, export_xlsx
from ..services import (
    active_allocation_for,
    approve_discount_request,
    create_hostel_fee_with_invoice,
    ensure_hostel_scope,
    generate_monthly_invoices,
    get_active_room_fee_config,
    hostel_recipients_for_notice,
    hostels_for_user,
    seed_initial_fee_chart,
    send_hostel_fee_reminders,
)


# --------------------------------------------------------------------------- Staff & Duty
@module_required("hostel", FULL, "view", "warden")
def staff_list(request):
    scoped = hostels_for_user(request.user)
    qs = m.HostelStaff.objects.filter(Q(hostel__in=scoped) | Q(hostel__isnull=True)).select_related("hostel", "user")
    q = request.GET.get("q", "").strip()
    role = request.GET.get("role", "")
    hostel_id = request.GET.get("hostel", "")
    if q:
        qs = qs.filter(Q(employee_code__icontains=q) | Q(full_name__icontains=q) | Q(phone__icontains=q))
    if role:
        qs = qs.filter(staff_role=role)
    if hostel_id:
        qs = qs.filter(hostel_id=hostel_id)
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(request, "portal/hostel/staff_list.html", {
        "page": page,
        "q": q,
        "role": role,
        "hostel_id": hostel_id,
        "roles": m.HostelStaff.StaffRole.choices,
        "hostels": scoped,
        "can_edit": can(request.user, "hostel", FULL, "warden"),
    })


@module_required("hostel", FULL, "warden")
def staff_form(request, pk=None):
    scoped = hostels_for_user(request.user)
    obj = get_object_or_404(m.HostelStaff.objects.filter(Q(hostel__in=scoped) | Q(hostel__isnull=True)), pk=pk) if pk else None
    form = f.HostelStaffForm(request.POST or None, instance=obj, hostels_qs=scoped)
    if request.method == "POST" and form.is_valid():
        s = form.save()
        audit(request, f"hostel.staff_{'update' if obj else 'create'}", s)
        messages.success(request, f"Staff profile '{s.full_name}' saved.")
        return redirect("hostel:staff_list")
    return render(request, "portal/hostel/form.html", {
        "title": "Edit Hostel Staff" if obj else "Add Hostel Staff",
        "back_url": "hostel:staff_list",
        "form": form,
    })


@module_required("hostel", FULL, "warden")
def staff_attendance(request):
    scoped = hostels_for_user(request.user)
    date_str = request.GET.get("date") or request.POST.get("date") or timezone.localdate().isoformat()
    try:
        att_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        att_date = timezone.localdate()

    staff_qs = list(m.HostelStaff.objects.filter(Q(hostel__in=scoped) | Q(hostel__isnull=True), is_active=True).select_related("hostel"))
    if request.method == "POST":
        for s in staff_qs:
            st = request.POST.get(f"st_{s.pk}", "P")
            if st not in dict(m.HostelStaffAttendance.STATUS):
                st = "P"
            notes = request.POST.get(f"notes_{s.pk}", "").strip()
            m.HostelStaffAttendance.objects.update_or_create(
                staff=s, date=att_date, defaults={"status": st, "notes": notes}
            )
        audit(request, "hostel.staff_attendance", str(att_date), f"{len(staff_qs)} staff")
        messages.success(request, f"Staff attendance saved for {att_date:%d %b %Y}.")
        return redirect(f"{reverse('hostel:staff_attendance')}?date={att_date.isoformat()}")

    existing = {r.staff_id: r for r in m.HostelStaffAttendance.objects.filter(date=att_date, staff__in=staff_qs)}
    rows = [{"staff": s, "rec": existing.get(s.pk)} for s in staff_qs]
    return render(request, "portal/hostel/staff_attendance.html", {"att_date": att_date, "rows": rows})


# --------------------------------------------------------------------------- Fees & Finance
DEFAULT_CAPACITIES = {"single": 1, "double": 2, "triple": 3, "four": 4}


@module_required("hostel_fees", FULL, "view")
def room_fee_setup(request):
    """Hostel Room Fee Setup page for AC & Non-AC (Single, 2, 3, 4 Sharing) with academic-year history."""
    from cms.forms import current_academic_year

    can_configure = request.user.is_superuser or request.user.role in (
        Role.SUPERADMIN, Role.HOSTEL_ADMIN, Role.CHIEF_WARDEN, Role.ACCOUNTANT
    ) and can(request.user, "hostel_fees", FULL)
    hostels = m.Hostel.objects.filter(is_active=True, is_demo=False)
    hostel_id = request.GET.get("hostel") or request.POST.get("hostel") or ""
    selected_hostel = hostels.filter(pk=hostel_id).first() if hostel_id else None
    ay_filter = request.GET.get("academic_year") or request.POST.get("academic_year") or current_academic_year()

    reminder_setting = m.HostelFeeReminderSetting.get_solo()
    reminder_form = f.HostelFeeReminderSettingForm(
        request.POST if "save_reminders" in request.POST else None, instance=reminder_setting
    )

    if request.method == "POST":
        if "load_initial_chart" in request.POST and can_configure:
            cfgs, structs = seed_initial_fee_chart(academic_year=ay_filter, user=request.user)
            audit(request, "hostel.seed_fee_chart", f"{ay_filter}", f"configs={cfgs}, structs={structs}")
            messages.success(request, f"Loaded initial AC & Non-AC fee chart ({cfgs} room configs, {structs} fee structures).")
            return redirect(f"{reverse('hostel:room_fee_setup')}?hostel={hostel_id}&academic_year={ay_filter}")

        if "send_reminders_now" in request.POST and can(request.user, "hostel_fees", FULL):
            sent = send_hostel_fee_reminders(user=request.user, request=request)
            messages.success(request, f"Sent {sent} hostel fee reminder notification(s).")
            return redirect("hostel:room_fee_setup")

        if "save_reminders" in request.POST and can_configure:
            if reminder_form.is_valid():
                rs = reminder_form.save(commit=False)
                rs.updated_by = request.user
                rs.save()
                audit(request, "hostel.reminder_settings", rs)
                messages.success(request, "Reminder settings saved.")
                return redirect("hostel:room_fee_setup")

        if "save_room_fees" in request.POST and can_configure:
            saved_count = 0
            for cat_code, cat_label in m.HostelRoom.AcCategory.choices:
                for rtype, label in m.HostelRoomFeeConfig.SharingType.choices:
                    key = f"{cat_code}_{rtype}"
                    raw_fee = request.POST.get(f"fee_{key}", "").strip()
                    # Backwards-compatible fallback if old field name fee_{rtype} is posted
                    if raw_fee == "" and cat_code == "non_ac":
                        raw_fee = request.POST.get(f"fee_{rtype}", "").strip()
                        key_eff = rtype if raw_fee != "" else key
                    else:
                        key_eff = key
                    if raw_fee == "":
                        continue
                    try:
                        monthly_fee = Decimal(raw_fee).quantize(Decimal("0.01"))
                        mess_fee = Decimal(request.POST.get(f"mess_{key_eff}") or "0").quantize(Decimal("0.01"))
                        cap = int(request.POST.get(f"cap_{key_eff}") or DEFAULT_CAPACITIES[rtype])
                        sec_dep = Decimal(request.POST.get(f"dep_{key_eff}") or "0").quantize(Decimal("0.01"))
                        adm_fee = Decimal(request.POST.get(f"adm_{key_eff}") or "0").quantize(Decimal("0.01"))
                        add_chg = Decimal(request.POST.get(f"add_{key_eff}") or "0").quantize(Decimal("0.01"))
                        disc_pct = Decimal(request.POST.get(f"disc_{key_eff}") or "10.00").quantize(Decimal("0.01"))
                        eff_str = request.POST.get(f"eff_{key_eff}", "").strip()
                        eff_dt = datetime.strptime(eff_str, "%Y-%m-%d").date() if eff_str else timezone.localdate()
                    except (InvalidOperation, ValueError):
                        messages.error(request, f"Invalid numeric or date value for {cat_label} {label}.")
                        return redirect(f"{reverse('hostel:room_fee_setup')}?hostel={hostel_id}")

                    if min(monthly_fee, mess_fee, sec_dep, adm_fee, add_chg, disc_pct) < 0 or disc_pct > 100 or cap < 1:
                        messages.error(request, f"Invalid fee/discount values for {cat_label} {label}.")
                        return redirect(f"{reverse('hostel:room_fee_setup')}?hostel={hostel_id}")

                    cfg = m.HostelRoomFeeConfig.objects.create(
                        hostel=selected_hostel,
                        academic_year=ay_filter,
                        room_category=cat_code,
                        room_type=rtype,
                        monthly_fee=monthly_fee,
                        mess_fee=mess_fee,
                        room_capacity=cap,
                        security_deposit=sec_dep,
                        admission_fee=adm_fee,
                        additional_charges=add_chg,
                        annual_discount_percent=disc_pct,
                        effective_date=eff_dt,
                        is_active=True,
                        updated_by=request.user,
                    )
                    rooms_qs = m.HostelRoom.objects.filter(room_type=rtype)
                    if cat_code == "ac":
                        rooms_qs = rooms_qs.filter(category__in=["ac", "suite"])
                    else:
                        rooms_qs = rooms_qs.exclude(category__in=["ac", "suite"])
                    if selected_hostel:
                        rooms_qs = rooms_qs.filter(hostel=selected_hostel)
                    rooms_qs.update(monthly_rent=monthly_fee)
                    audit(request, "hostel.room_fee_setup", cfg, f"{cat_label} {label}: Rent ₹{monthly_fee} + Mess ₹{mess_fee}")
                    saved_count += 1

            messages.success(request, f"Saved {saved_count} AC/Non-AC room fee configuration(s). Existing student admissions remain unchanged.")
            return redirect(f"{reverse('hostel:room_fee_setup')}?hostel={hostel_id}&academic_year={ay_filter}")

    category_groups = []
    today = timezone.localdate()
    for cat_code, cat_label in m.HostelRoom.AcCategory.choices:
        tiers = []
        for rtype, label in m.HostelRoomFeeConfig.SharingType.choices:
            cfg = (
                m.HostelRoomFeeConfig.objects.filter(
                    is_active=True, hostel=selected_hostel, room_category=cat_code, room_type=rtype
                ).order_by("-effective_date", "-id").first()
            )
            if not cfg and selected_hostel:
                cfg = get_active_room_fee_config(None, rtype, cat_code, on_date=today)
            tiers.append({
                "key": f"{cat_code}_{rtype}",
                "code": rtype,
                "label": label,
                "default_cap": DEFAULT_CAPACITIES[rtype],
                "cfg": cfg,
                "effective_date": (cfg.effective_date if cfg else today).strftime("%Y-%m-%d"),
            })
        category_groups.append({"code": cat_code, "label": cat_label, "tiers": tiers})

    history = m.HostelRoomFeeConfig.objects.select_related("hostel", "updated_by")
    if request.GET.get("hist_ay"):
        history = history.filter(academic_year=request.GET["hist_ay"])
    years = list(
        m.HostelRoomFeeConfig.objects.exclude(academic_year="").values_list("academic_year", flat=True).distinct().order_by("-academic_year")
    )
    return render(request, "portal/hostel/room_fee_setup.html", {
        "hostels": hostels,
        "selected_hostel": selected_hostel,
        "hostel_id": hostel_id,
        "ay_filter": ay_filter,
        "category_groups": category_groups,
        "history": history[:30],
        "years": years,
        "reminder_form": reminder_form,
        "can_configure": can_configure,
        "can_edit": can(request.user, "hostel_fees", FULL),
    })


@module_required("hostel_fees", FULL, "view")
def finance_dashboard(request):
    """Live Hostel Finance & Revenue Dashboard with isolated Genuine vs Demo mode."""
    today = timezone.localdate()
    mode = request.GET.get("mode", "genuine")
    is_demo = mode == "demo"
    scoped = hostels_for_user(request.user).filter(is_demo=is_demo)
    active_allocs = list(
        m.HostelAllocation.objects.filter(
            hostel__in=scoped, status__in=["allocated", "checked_in"], student__is_active=True, is_demo=is_demo
        ).select_related("room", "hostel", "student__user")
    )

    rooms_qs = m.HostelRoom.objects.filter(hostel__in=scoped)
    occupied_rooms = rooms_qs.filter(beds__is_occupied=True).distinct().count()
    vacant_rooms = max(rooms_qs.count() - occupied_rooms, 0)

    expected_monthly = sum((a.monthly_fee + a.locked_mess_fee for a in active_allocs), Decimal("0"))

    fees = list(
        m.HostelFee.objects.filter(Q(allocation__hostel__in=scoped) | Q(allocation__isnull=True), is_demo=is_demo)
        .select_related("invoice", "allocation__room", "student__user")
    )
    total_billed = sum((hf.net for hf in fees), Decimal("0"))
    total_collected = sum((hf.paid for hf in fees), Decimal("0"))
    total_annual_discounts = sum((hf.annual_discount_amount for hf in fees), Decimal("0"))
    total_scholarship_discounts = sum((hf.scholarship_discount_amount + hf.concession for hf in fees), Decimal("0"))
    overdue_amount = sum((hf.balance for hf in fees if hf.balance > 0 and hf.due_date < today), Decimal("0"))
    pending_amount = sum((hf.balance for hf in fees if hf.balance > 0 and hf.due_date >= today), Decimal("0"))
    total_outstanding = overdue_amount + pending_amount
    collection_pct = round(float(total_collected) * 100 / float(total_billed), 1) if total_billed > 0 else 0.0

    inv_ids = [hf.invoice_id for hf in fees if hf.invoice_id]
    paid_qs = Payment.objects.filter(invoice_id__in=inv_ids, status="success", paid_at__isnull=False)

    daily_total = paid_qs.filter(paid_at__date=today).aggregate(s=Sum("amount"))["s"] or Decimal("0")
    monthly_total = paid_qs.filter(paid_at__year=today.year, paid_at__month=today.month).aggregate(s=Sum("amount"))["s"] or Decimal("0")
    yearly_total = paid_qs.filter(paid_at__year=today.year).aggregate(s=Sum("amount"))["s"] or Decimal("0")

    month_series = list(
        paid_qs.annotate(mo=TruncMonth("paid_at")).values("mo").annotate(total=Sum("amount")).order_by("mo")
    )
    daily_series = list(
        paid_qs.annotate(d=TruncDate("paid_at")).values("d").annotate(total=Sum("amount")).order_by("-d")[:14]
    )
    yearly_series = list(
        paid_qs.annotate(y=TruncYear("paid_at")).values("y").annotate(total=Sum("amount")).order_by("-y")[:5]
    )

    # Room-sharing-wise revenue breakdown
    sharing_rows = []
    for rtype, label in m.HostelRoom.RoomType.choices:
        type_allocs = [a for a in active_allocs if a.room.room_type == rtype]
        type_fees = [hf for hf in fees if hf.allocation and hf.allocation.room.room_type == rtype]
        exp_mo = sum((a.monthly_fee + a.locked_mess_fee for a in type_allocs), Decimal("0"))
        billed = sum((hf.net for hf in type_fees), Decimal("0"))
        coll = sum((hf.paid for hf in type_fees), Decimal("0"))
        pend = sum((hf.balance for hf in type_fees), Decimal("0"))
        if type_allocs or type_fees:
            sharing_rows.append({
                "code": rtype,
                "label": label,
                "students": len(type_allocs),
                "expected_monthly": exp_mo,
                "billed": billed,
                "collected": coll,
                "pending": pend,
            })

    # AC vs Non-AC revenue breakdown
    ac_rows = []
    for cat_code, cat_label in m.HostelRoom.AcCategory.choices:
        c_allocs = [a for a in active_allocs if a.room.ac_category == cat_code]
        c_fees = [hf for hf in fees if hf.allocation and hf.allocation.room.ac_category == cat_code]
        ac_rows.append({
            "label": cat_label,
            "students": len(c_allocs),
            "billed": sum((hf.net for hf in c_fees), Decimal("0")),
            "collected": sum((hf.paid for hf in c_fees), Decimal("0")),
            "pending": sum((hf.balance for hf in c_fees), Decimal("0")),
        })

    # Monthly vs Annual Plan breakdown
    plan_rows = []
    for p_code, p_label in m.HostelAllocation.PaymentPlan.choices:
        p_allocs = [a for a in active_allocs if a.payment_plan == p_code]
        p_fees = [hf for hf in fees if hf.payment_plan == p_code]
        plan_rows.append({
            "label": p_label,
            "students": len(p_allocs),
            "billed": sum((hf.net for hf in p_fees), Decimal("0")),
            "collected": sum((hf.paid for hf in p_fees), Decimal("0")),
            "discounts": sum((hf.total_discount for hf in p_fees), Decimal("0")),
            "pending": sum((hf.balance for hf in p_fees), Decimal("0")),
        })

    pending_discounts = m.HostelDiscountRequest.objects.filter(status="pending", is_demo=is_demo).count()
    demo_alloc_count = m.HostelAllocation.objects.filter(is_demo=True, status__in=["allocated", "checked_in"]).count()
    genuine_alloc_count = m.HostelAllocation.objects.filter(is_demo=False, status__in=["allocated", "checked_in"]).count()

    charts = json.dumps({
        "monthlyRevenue": {
            "labels": [r["mo"].strftime("%b %Y") for r in month_series],
            "data": [float(r["total"]) for r in month_series],
        },
        "sharingRevenue": {
            "labels": [r["label"] for r in sharing_rows],
            "collected": [float(r["collected"]) for r in sharing_rows],
            "pending": [float(r["pending"]) for r in sharing_rows],
        },
    })

    return render(request, "portal/hostel/finance_dashboard.html", {
        "mode": mode,
        "is_demo": is_demo,
        "demo_alloc_count": demo_alloc_count,
        "genuine_alloc_count": genuine_alloc_count,
        "total_students": len(active_allocs),
        "occupied_rooms": occupied_rooms,
        "vacant_rooms": vacant_rooms,
        "expected_monthly": expected_monthly,
        "total_billed": total_billed,
        "total_collected": total_collected,
        "total_annual_discounts": total_annual_discounts,
        "total_scholarship_discounts": total_scholarship_discounts,
        "pending_amount": pending_amount,
        "overdue_amount": overdue_amount,
        "total_outstanding": total_outstanding,
        "collection_pct": collection_pct,
        "daily_total": daily_total,
        "monthly_total": monthly_total,
        "yearly_total": yearly_total,
        "sharing_rows": sharing_rows,
        "ac_rows": ac_rows,
        "plan_rows": plan_rows,
        "pending_discounts": pending_discounts,
        "daily_series": daily_series,
        "yearly_series": yearly_series,
        "charts": charts,
        "hostels": scoped,
        "default_month": today.strftime("%Y-%m"),
        "can_edit": can(request.user, "hostel_fees", FULL),
    })


@module_required("hostel_fees", FULL)
@require_POST
def run_monthly_billing(request):
    month_str = request.POST.get("billing_month", "").strip()
    hostel_id = request.POST.get("hostel")
    hostel = m.Hostel.objects.filter(pk=hostel_id).first() if hostel_id else None
    target_month = None
    if month_str:
        try:
            target_month = datetime.strptime(month_str + "-01", "%Y-%m-%d").date()
        except ValueError:
            messages.error(request, "Invalid billing month format.")
            return redirect("hostel:finance_dashboard")
    created, skipped = generate_monthly_invoices(
        target_month=target_month, hostel=hostel, user=request.user, request=request
    )
    messages.success(request, f"Monthly billing completed: {created} invoice(s) generated, {skipped} skipped.")
    nxt = request.POST.get("next") or "hostel:finance_dashboard"
    return redirect(nxt)


@login_required
def payment_receipt_pdf(request, payment_pk):
    payment = get_object_or_404(
        Payment.objects.select_related("invoice__student__user", "invoice__student__course", "collected_by"),
        pk=payment_pk,
        status="success",
    )
    if not can(request.user, "hostel_fees", FULL, "view") and not can(request.user, "fees", FULL, "view"):
        ensure_student_access(request.user, payment.invoice.student)
    hf = m.HostelFee.objects.filter(invoice_id=payment.invoice_id).select_related(
        "allocation__hostel", "allocation__room__block"
    ).first()
    return export_receipt_pdf(payment, hostel_fee=hf)


@module_required("hostel_fees", FULL, "view")
def fee_list(request):
    mode = request.GET.get("mode", "genuine")
    is_demo = mode == "demo"
    scoped = hostels_for_user(request.user).filter(is_demo=is_demo)
    qs = m.HostelFee.objects.filter(
        Q(allocation__hostel__in=scoped) | Q(allocation__isnull=True),
        is_demo=is_demo,
    ).select_related("student__user", "allocation__hostel", "allocation__room", "invoice")
    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    category = request.GET.get("category", "")
    plan = request.GET.get("plan", "")
    if q:
        qs = qs.filter(Q(fee_no__icontains=q) | Q(student__roll_no__icontains=q) | Q(student__user__first_name__icontains=q))
    if category:
        qs = qs.filter(fee_category=category)
    if plan:
        qs = qs.filter(payment_plan=plan)

    items = list(qs)
    if status:
        items = [i for i in items if i.status == status]

    total_expected = sum((i.net for i in items), Decimal("0"))
    total_collected = sum((i.paid for i in items), Decimal("0"))
    total_pending = sum((i.balance for i in items), Decimal("0"))

    page = Paginator(items, 25).get_page(request.GET.get("page"))
    gen_form = f.HostelFeeGenerateForm()
    return render(request, "portal/hostel/fee_list.html", {
        "mode": mode,
        "is_demo": is_demo,
        "demo_count": m.HostelFee.objects.filter(is_demo=True).count(),
        "genuine_count": m.HostelFee.objects.filter(is_demo=False).count(),
        "page": page,
        "q": q,
        "status": status,
        "category": category,
        "plan": plan,
        "plans": m.HostelAllocation.PaymentPlan.choices,
        "categories": m.HostelFee.FeeCategory.choices,
        "gen_form": gen_form,
        "has_fee_structures": gen_form.fields["fee_structure"].queryset.exists(),
        "total_expected": total_expected,
        "total_collected": total_collected,
        "total_pending": total_pending,
        "can_edit": can(request.user, "hostel_fees", FULL),
    })


@module_required("hostel_fees", FULL, "view")
def fee_structure_list(request, pk=None):
    from cms.forms import current_academic_year

    structures = m.HostelFeeStructure.objects.select_related("hostel")
    can_edit = can(request.user, "hostel_fees", FULL)
    edit_pk = pk or request.GET.get("edit")
    editing = get_object_or_404(m.HostelFeeStructure, pk=edit_pk) if edit_pk else None
    form = f.HostelFeeStructureForm(
        request.POST if (request.method == "POST" and "save_sharing_structures" not in request.POST) else None,
        instance=editing,
    )
    hostels = m.Hostel.objects.filter(is_active=True)

    if request.method == "POST" and can_edit:
        if "load_initial_chart" in request.POST:
            cfgs, structs = seed_initial_fee_chart(academic_year=current_academic_year(), user=request.user)
            audit(request, "hostel.seed_fee_chart", current_academic_year(), f"configs={cfgs}, structs={structs}")
            messages.success(request, f"Loaded initial AC & Non-AC fee structures ({structs} structures, {cfgs} room configs).")
            return redirect("hostel:fee_structure_list")

        if "save_sharing_structures" in request.POST:
            hostel_id = request.POST.get("bulk_hostel") or ""
            target_hostel = hostels.filter(pk=hostel_id).first() if hostel_id else None
            ay = (request.POST.get("bulk_academic_year") or current_academic_year()).strip()
            cycle = request.POST.get("bulk_billing_cycle") or m.HostelFeeStructure.BillingCycle.SEMESTER
            cat = request.POST.get("bulk_room_category") or m.HostelRoom.AcCategory.NON_AC
            disc_pct = Decimal(request.POST.get("bulk_annual_discount") or "10.00").quantize(Decimal("0.01"))
            if cycle not in dict(m.HostelFeeStructure.BillingCycle.choices):
                cycle = m.HostelFeeStructure.BillingCycle.SEMESTER
            saved = 0
            for rtype, label in m.HostelRoomFeeConfig.SharingType.choices:
                raw_rent = request.POST.get(f"bulk_rent_{rtype}", "").strip()
                if raw_rent == "":
                    continue
                try:
                    rent = Decimal(raw_rent).quantize(Decimal("0.01"))
                    mess = Decimal(request.POST.get(f"bulk_mess_{rtype}") or "0").quantize(Decimal("0.01"))
                    dep = Decimal(request.POST.get(f"bulk_dep_{rtype}") or "0").quantize(Decimal("0.01"))
                    adm = Decimal(request.POST.get(f"bulk_adm_{rtype}") or "0").quantize(Decimal("0.01"))
                    other = Decimal(request.POST.get(f"bulk_other_{rtype}") or "0").quantize(Decimal("0.01"))
                except (InvalidOperation, ValueError):
                    messages.error(request, f"Invalid amount entered for {label}.")
                    return redirect("hostel:fee_structure_list")
                if min(rent, mess, dep, adm, other) < 0:
                    messages.error(request, f"Amounts cannot be negative for {label}.")
                    return redirect("hostel:fee_structure_list")

                scope_label = target_hostel.code if target_hostel else "All Hostels"
                cat_lbl = dict(m.HostelRoom.AcCategory.choices).get(cat, "Non-AC")
                name = (request.POST.get(f"bulk_name_{rtype}", "").strip()
                        or f"{scope_label} {cat_lbl} {label} ({dict(m.HostelFeeStructure.BillingCycle.choices)[cycle]})")
                fs, created = m.HostelFeeStructure.objects.update_or_create(
                    hostel=target_hostel,
                    room_category=cat,
                    room_type=rtype,
                    academic_year=ay,
                    billing_cycle=cycle,
                    defaults={
                        "name": name,
                        "room_rent": rent,
                        "mess_fee": mess,
                        "security_deposit": dep,
                        "admission_fee": adm,
                        "other_charges": other,
                        "annual_discount_percent": disc_pct,
                        "is_active": True,
                    },
                )
                audit(request, f"hostel.fee_structure_{'create' if created else 'update'}", fs, f"₹{fs.total}")
                saved += 1
            if saved:
                messages.success(request, f"Saved {saved} active hostel fee structure(s).")
            else:
                messages.warning(request, "Enter a fee amount for at least one sharing type before saving.")
            return redirect("hostel:fee_structure_list")

        if form.is_valid():
            fs = form.save()
            audit(request, f"hostel.fee_structure_{'update' if editing else 'create'}", fs, f"₹{fs.total}")
            messages.success(request, f"Fee structure '{fs.name}' saved.")
            return redirect("hostel:fee_structure_list")

    return render(request, "portal/hostel/fee_structures.html", {
        "structures": structures,
        "form": form,
        "editing": editing,
        "hostels": hostels.filter(is_demo=False),
        "ac_categories": m.HostelRoom.AcCategory.choices,
        "sharing_types": m.HostelRoomFeeConfig.SharingType.choices,
        "billing_cycles": m.HostelFeeStructure.BillingCycle.choices,
        "default_ay": current_academic_year(),
        "can_edit": can_edit,
    })


@module_required("hostel_fees", FULL)
@require_POST
def fee_structure_toggle(request, pk):
    fs = get_object_or_404(m.HostelFeeStructure, pk=pk)
    fs.is_active = not fs.is_active
    fs.save(update_fields=["is_active", "updated_at"])
    state = "activated" if fs.is_active else "deactivated"
    audit(request, "hostel.fee_structure_toggle", fs, state)
    messages.success(request, f"Fee structure '{fs.name}' {state}.")
    return redirect("hostel:fee_structure_list")


@module_required("hostel_fees", FULL, "view")
def discount_list(request):
    mode = request.GET.get("mode", "genuine")
    is_demo = mode == "demo"
    qs = m.HostelDiscountRequest.objects.filter(is_demo=is_demo).select_related(
        "student__user", "hostel_fee", "requested_by", "approved_by"
    )
    status = request.GET.get("status", "")
    if status:
        qs = qs.filter(status=status)

    can_edit = can(request.user, "hostel_fees", FULL)
    can_approve = request.user.is_superuser or request.user.role in (
        Role.SUPERADMIN, Role.HOSTEL_ADMIN, Role.CHIEF_WARDEN, Role.PRINCIPAL
    )
    form = f.HostelDiscountRequestForm(request.POST or None)
    if request.method == "POST" and can_edit and form.is_valid():
        dr = form.save(commit=False)
        dr.requested_by = request.user
        dr.save()
        if request.POST.get("approve_now") == "1" and can_approve and dr.hostel_fee_id:
            approve_discount_request(dr, request.user, approve=True, remarks="Approved on creation", request=request)
            messages.success(request, f"Scholarship/Discount approved (₹{dr.approved_amount}).")
        else:
            audit(request, "hostel.discount_request", dr)
            messages.success(request, "Discount request submitted for Admin approval.")
        return redirect("hostel:discount_list")

    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    return render(request, "portal/hostel/discount_list.html", {
        "mode": mode,
        "is_demo": is_demo,
        "page": page,
        "status": status,
        "statuses": m.HostelDiscountRequest.Status.choices,
        "form": form,
        "can_edit": can_edit,
        "can_approve": can_approve,
    })


@module_required("hostel_fees", FULL)
@require_POST
def discount_decide(request, pk, decision):
    if not (request.user.is_superuser or request.user.role in (
        Role.SUPERADMIN, Role.HOSTEL_ADMIN, Role.CHIEF_WARDEN, Role.PRINCIPAL
    )):
        raise PermissionDenied("Only Admin / Chief Warden / Principal can approve hostel discounts.")
    dr = get_object_or_404(m.HostelDiscountRequest, pk=pk)
    try:
        approve_discount_request(
            dr, request.user, approve=(decision == "approve"),
            remarks=request.POST.get("remarks", "").strip(), request=request,
        )
        messages.success(request, f"Discount request {decision}d.")
    except Exception as exc:
        messages.error(request, str(exc))
    return redirect("hostel:discount_list")


@module_required("hostel_fees", FULL)
@require_POST
def fee_generate(request):
    form = f.HostelFeeGenerateForm(request.POST)
    if form.is_valid():
        d = form.cleaned_data
        fs = d["fee_structure"]
        if fs.total <= Decimal("0"):
            messages.warning(
                request,
                f"Fee structure '{fs.name}' has ₹0.00 total. Please configure its fee amount in Fee Structure Management first.",
            )
            return redirect("hostel:fee_list")
        allocs = m.HostelAllocation.objects.filter(
            status__in=["allocated", "checked_in"], room__room_type=fs.room_type
        ).select_related("student__user", "student__parent", "hostel")
        if d["hostel"]:
            allocs = allocs.filter(hostel=d["hostel"])
        elif fs.hostel_id:
            allocs = allocs.filter(hostel_id=fs.hostel_id)

        if not allocs.exists():
            scope = d["hostel"].name if d["hostel"] else (fs.hostel.name if fs.hostel else "All Hostels")
            messages.warning(
                request,
                f"No active student allocations matched {scope} for {fs.sharing_label}.",
            )
            return redirect("hostel:fee_list")

        created = skipped = 0
        for alloc in allocs:
            if m.HostelFee.objects.filter(
                student=alloc.student, academic_year=d["academic_year"], billing_label=d["billing_label"]
            ).exists():
                skipped += 1
                continue
            ann_disc = Decimal("0")
            if fs.billing_cycle == m.HostelFeeStructure.BillingCycle.ANNUAL and fs.annual_discount_percent > 0:
                ann_disc = ((fs.room_rent + fs.mess_fee) * fs.annual_discount_percent / Decimal("100")).quantize(Decimal("0.01"))
            plan = "annual" if fs.billing_cycle == m.HostelFeeStructure.BillingCycle.ANNUAL else "monthly"
            create_hostel_fee_with_invoice(
                student=alloc.student,
                allocation=alloc,
                fee_structure=fs,
                academic_year=d["academic_year"],
                billing_label=d["billing_label"],
                fee_category=m.HostelFee.FeeCategory.COMPOSITE,
                admission_fee=fs.admission_fee,
                room_rent=fs.room_rent,
                mess_fee=fs.mess_fee,
                security_deposit=fs.security_deposit,
                electricity_charges=fs.electricity_charges,
                maintenance_charges=fs.maintenance_charges,
                other_charges=fs.other_charges,
                payment_plan=plan,
                annual_discount_amount=ann_disc,
                due_date=d["due_date"],
                created_by=request.user,
                request=request,
            )
            created += 1
        messages.success(request, f"Generated {created} hostel fee invoice(s); skipped {skipped} already billed.")
    else:
        errs = "; ".join(f"{k}: {', '.join(v)}" for k, v in form.errors.items())
        messages.error(request, f"Could not generate invoices — {errs}")
    return redirect("hostel:fee_list")


@module_required("hostel_fees", FULL)
def fee_manual(request):
    form = f.HostelFeeManualForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        alloc = active_allocation_for(d["student"])
        hf = create_hostel_fee_with_invoice(
            student=d["student"],
            allocation=alloc,
            academic_year=d["academic_year"],
            billing_label=d["billing_label"],
            fee_category=d["fee_category"],
            payment_plan=d["payment_plan"],
            admission_fee=d["admission_fee"],
            room_rent=d["room_rent"],
            mess_fee=d["mess_fee"],
            security_deposit=d["security_deposit"],
            electricity_charges=d["electricity_charges"],
            maintenance_charges=d["maintenance_charges"],
            other_charges=d["other_charges"],
            fine_amount=d["fine_amount"],
            annual_discount_amount=d["annual_discount_amount"],
            scholarship_discount_amount=d["scholarship_discount_amount"],
            concession=d["concession"],
            due_date=d["due_date"],
            notes=d["notes"],
            created_by=request.user,
            request=request,
        )
        messages.success(request, f"Hostel fee {hf.fee_no} created with invoice {hf.invoice.invoice_no}.")
        return redirect("hostel:fee_detail", hf.pk)
    return render(request, "portal/hostel/form.html", {
        "title": "Assign Individual Hostel Fee / Fine",
        "back_url": "hostel:fee_list",
        "form": form,
    })


@module_required("hostel_fees", FULL, "view")
def fee_detail(request, pk):
    hf = get_object_or_404(
        m.HostelFee.objects.select_related("student__user", "student__parent", "allocation__hostel", "invoice"),
        pk=pk,
    )
    inv = hf.ensure_invoice()
    can_edit = can(request.user, "hostel_fees", FULL)
    payments = inv.payments.exclude(status="created")
    refunds = inv.refunds.all()

    if request.method == "POST" and can_edit:
        if "collect_offline" in request.POST:
            try:
                amt = Decimal(request.POST.get("amount", "0")).quantize(Decimal("0.01"))
            except Exception:
                amt = Decimal("0")
            method = request.POST.get("method", "cash")
            txn = request.POST.get("transaction_id", "").strip()
            if amt <= 0 or amt > hf.balance:
                messages.error(request, f"Amount must be between ₹1 and balance ₹{hf.balance}.")
            else:
                p = Payment.objects.create(
                    invoice=inv, amount=amt, method=method, transaction_id=txn, collected_by=request.user
                )
                p.mark_success(txn)
                # post_save signal creates HostelPayment automatically
                audit(request, "hostel.fee_collect", hf, f"₹{amt} {method} ({p.receipt_no})")
                notify(
                    [hf.student.user, hf.student.parent],
                    "Hostel Fee Payment Received",
                    f"₹{amt} received for {hf.fee_no}. Receipt {p.receipt_no}.",
                    reverse("cms:receipt", args=[p.pk]),
                    "success",
                    email=True,
                )
                messages.success(request, f"Payment recorded. Receipt {p.receipt_no}.")
                return redirect("cms:receipt", p.pk)

        if "add_fine" in request.POST:
            try:
                fine = Decimal(request.POST.get("fine", "0")).quantize(Decimal("0.01"))
            except Exception:
                fine = Decimal("0")
            reason = request.POST.get("fine_reason", "").strip() or "Approved fine / recovery charge"
            if fine > 0:
                hf.fine_amount += fine
                hf.save(update_fields=["fine_amount", "updated_at"])
                hf.ensure_invoice()
                m.HostelFeeAdjustment.objects.create(
                    hostel_fee=hf, adjustment_type=m.HostelFeeAdjustment.AdjustmentType.SURCHARGE,
                    amount=fine, reason=reason, created_by=request.user,
                )
                audit(request, "hostel.fee_fine", hf, f"+₹{fine} ({reason})")
                messages.success(request, f"Fine of ₹{fine} added.")
                return redirect("hostel:fee_detail", hf.pk)

        if "add_waiver" in request.POST:
            try:
                waiver = Decimal(request.POST.get("waiver", "0")).quantize(Decimal("0.01"))
            except Exception:
                waiver = Decimal("0")
            reason = request.POST.get("waiver_reason", "").strip() or "Approved fee adjustment / concession"
            if waiver > 0:
                hf.concession += waiver
                hf.adjustment_notes = reason
                hf.save(update_fields=["concession", "adjustment_notes", "updated_at"])
                hf.ensure_invoice()
                m.HostelFeeAdjustment.objects.create(
                    hostel_fee=hf, adjustment_type=m.HostelFeeAdjustment.AdjustmentType.WAIVER,
                    amount=-waiver, reason=reason, created_by=request.user,
                )
                audit(request, "hostel.fee_adjustment", hf, f"-₹{waiver} ({reason})")
                messages.success(request, f"Concession/adjustment of ₹{waiver} applied.")
                return redirect("hostel:fee_detail", hf.pk)

        if "process_refund" in request.POST:
            try:
                ramt = Decimal(request.POST.get("refund_amount", "0")).quantize(Decimal("0.01"))
            except Exception:
                ramt = Decimal("0")
            reason = request.POST.get("refund_reason", "").strip() or "Hostel security/fee refund"
            if ramt <= 0 or ramt > inv.paid:
                messages.error(request, f"Refund amount must be up to paid amount (₹{inv.paid}).")
            else:
                r = Refund.objects.create(
                    invoice=inv, amount=ramt, reason=reason, status="processed", processed_by=request.user
                )
                m.HostelFeeAdjustment.objects.create(
                    hostel_fee=hf, adjustment_type=m.HostelFeeAdjustment.AdjustmentType.REFUND_NOTE,
                    amount=-ramt, reason=reason, created_by=request.user,
                )
                audit(request, "hostel.fee_refund", r, f"₹{ramt}")
                notify([hf.student.user, hf.student.parent], "Hostel Refund Processed", f"Refund of ₹{ramt} processed for {hf.fee_no}.", reverse("hostel:my_fees"), "info")
                messages.success(request, f"Refund of ₹{ramt} processed.")
                return redirect("hostel:fee_detail", hf.pk)

    return render(request, "portal/hostel/fee_detail.html", {
        "hf": hf,
        "inv": inv,
        "payments": payments,
        "refunds": refunds,
        "adjustments": hf.adjustments.select_related("created_by"),
        "methods": [c for c in Payment.METHODS if c[0] != "online"],
        "can_edit": can_edit,
    })


@module_required("hostel_fees", "own", "ward")
def my_fees(request):
    student, wards = pick_student(request)
    alloc = active_allocation_for(student)
    fees = list(m.HostelFee.objects.filter(student=student).select_related("invoice", "allocation__hostel")) if student else []
    for hf in fees:
        hf.ensure_invoice()
    inv_ids = [hf.invoice_id for hf in fees if hf.invoice_id]
    payments = Payment.objects.filter(invoice_id__in=inv_ids, status="success").select_related("invoice") if inv_ids else []
    total_invoiced = sum((hf.net for hf in fees), Decimal("0"))
    total_paid = sum((hf.paid for hf in fees), Decimal("0"))
    total_due = sum((hf.balance for hf in fees), Decimal("0"))
    return render(request, "portal/hostel/my_fees.html", {
        "student": student,
        "wards": wards,
        "alloc": alloc,
        "fees": fees,
        "payments": payments,
        "total_invoiced": total_invoiced,
        "total_paid": total_paid,
        "total_due": total_due,
    })


# --------------------------------------------------------------------------- Rules & Regulations
@module_required("hostel", FULL, "view", "warden", "ops")
def rule_list(request):
    scoped = hostels_for_user(request.user)
    qs = m.HostelRule.objects.filter(Q(hostel__in=scoped) | Q(hostel__isnull=True)).select_related("hostel", "approved_by")
    cat = request.GET.get("category", "")
    status = request.GET.get("status", "")
    if cat:
        qs = qs.filter(category=cat)
    if status:
        qs = qs.filter(status=status)
    return render(request, "portal/hostel/rule_list.html", {
        "rules": qs,
        "cat": cat,
        "status": status,
        "categories": m.HostelRule.Category.choices,
        "statuses": m.HostelRule.Status.choices,
        "can_edit": can(request.user, "hostel", FULL, "warden"),
        "can_publish": can(request.user, "hostel", FULL),
    })


@module_required("hostel", FULL, "warden")
def rule_form(request, pk=None):
    obj = get_object_or_404(m.HostelRule, pk=pk) if pk else None
    form = f.HostelRuleForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        rule = form.save(commit=False)
        if rule.status == m.HostelRule.Status.PUBLISHED and not rule.approved_by:
            if can(request.user, "hostel", FULL):
                rule.approved_by = request.user
                rule.published_at = timezone.now()
            else:
                rule.status = m.HostelRule.Status.DRAFT
                messages.info(request, "Rule saved as Draft — requires Administrator/Chief Warden approval to publish.")
        rule.save()
        audit(request, f"hostel.rule_{'update' if obj else 'create'}", rule)
        messages.success(request, f"Rule '{rule.title}' saved.")
        return redirect("hostel:rule_list")
    return render(request, "portal/hostel/form.html", {
        "title": "Edit Hostel Rule" if obj else "Create Hostel Rule",
        "back_url": "hostel:rule_list",
        "form": form,
    })


@module_required("hostel", FULL)
@require_POST
def rule_action(request, pk, action):
    rule = get_object_or_404(m.HostelRule, pk=pk)
    if action == "publish":
        rule.status = m.HostelRule.Status.PUBLISHED
        rule.approved_by = request.user
        rule.published_at = timezone.now()
        rule.save()
        audit(request, "hostel.rule_publish", rule)
        messages.success(request, f"Rule '{rule.title}' published.")
    elif action == "deactivate":
        rule.status = m.HostelRule.Status.INACTIVE
        rule.save(update_fields=["status", "updated_at"])
        audit(request, "hostel.rule_deactivate", rule)
        messages.info(request, f"Rule '{rule.title}' deactivated.")
    return redirect("hostel:rule_list")


# --------------------------------------------------------------------------- Disciplinary
@module_required("hostel", FULL, "view", "warden")
def disciplinary_list(request):
    scoped = hostels_for_user(request.user)
    qs = m.HostelDisciplinaryRecord.objects.filter(Q(hostel__in=scoped) | Q(hostel__isnull=True)).select_related(
        "student__user", "hostel", "rule", "reported_by", "reviewed_by"
    )
    status = request.GET.get("status", "")
    q = request.GET.get("q", "").strip()
    if status:
        qs = qs.filter(resolution_status=status)
    if q:
        qs = qs.filter(Q(case_no__icontains=q) | Q(student__roll_no__icontains=q) | Q(incident_description__icontains=q))
    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    return render(request, "portal/hostel/disciplinary_list.html", {
        "page": page,
        "status": status,
        "q": q,
        "statuses": m.HostelDisciplinaryRecord.ResolutionStatus.choices,
        "can_edit": can(request.user, "hostel", FULL, "warden"),
    })


@module_required("hostel", FULL, "warden")
def disciplinary_form(request):
    scoped = hostels_for_user(request.user)
    form = f.HostelDisciplinaryForm(request.POST or None, request.FILES or None, hostels_qs=scoped)
    if request.method == "POST" and form.is_valid():
        rec = form.save(commit=False)
        rec.reported_by = request.user
        if not rec.hostel_id:
            alloc = active_allocation_for(rec.student)
            if alloc:
                rec.hostel = alloc.hostel
        rec.save()
        audit(request, "hostel.disciplinary_create", rec)
        messages.success(request, f"Disciplinary record {rec.case_no} logged.")
        return redirect("hostel:disciplinary_detail", rec.pk)
    return render(request, "portal/hostel/form.html", {
        "title": "Record Disciplinary Incident",
        "back_url": "hostel:disciplinary_list",
        "form": form,
    })


@module_required("hostel", FULL, "view", "warden", "own")
def disciplinary_detail(request, pk):
    rec = get_object_or_404(
        m.HostelDisciplinaryRecord.objects.select_related("student__user", "student__parent", "hostel", "rule", "reported_by", "reviewed_by", "appeal_reviewed_by"),
        pk=pk,
    )
    is_student = request.user.role == Role.STUDENT
    if is_student:
        if rec.student.user_id != request.user.pk:
            raise PermissionDenied
    else:
        ensure_hostel_scope(request.user, rec.hostel)

    can_edit = can(request.user, "hostel", FULL, "warden")
    if request.method == "POST":
        if is_student and "submit_appeal" in request.POST:
            appeal = request.POST.get("appeal_text", "").strip()
            if appeal:
                rec.appeal_text = appeal
                rec.appeal_submitted_at = timezone.now()
                rec.resolution_status = m.HostelDisciplinaryRecord.ResolutionStatus.APPEALED
                rec.save()
                audit(request, "hostel.disciplinary_appeal", rec)
                messages.success(request, "Your appeal has been submitted for review.")
            return redirect("hostel:disciplinary_detail", rec.pk)

        if can_edit and "update_case" in request.POST:
            rec.action_taken = request.POST.get("action_taken", rec.action_taken)
            rec.resolution_status = request.POST.get("resolution_status", rec.resolution_status)
            rec.reviewed_by = request.user
            try:
                rec.fine_amount = Decimal(request.POST.get("fine_amount") or "0")
            except Exception:
                pass
            if request.POST.get("notify_parent") == "1":
                rec.parent_notified = True
                rec.parent_notified_at = timezone.now()
                notify(
                    [rec.student.parent, rec.student.user],
                    f"Hostel Disciplinary Notice ({rec.case_no})",
                    f"Action: {rec.get_action_taken_display()}. Incident on {rec.incident_date:%d %b %Y}.",
                    reverse("hostel:disciplinary_detail", args=[rec.pk]),
                    "danger",
                    email=True,
                )
            if request.POST.get("appeal_decision"):
                rec.appeal_decision = request.POST["appeal_decision"]
                rec.appeal_reviewed_by = request.user
            rec.save()
            audit(request, "hostel.disciplinary_update", rec, f"{rec.action_taken} / {rec.resolution_status}")
            messages.success(request, f"Disciplinary record {rec.case_no} updated.")
            return redirect("hostel:disciplinary_detail", rec.pk)

    return render(request, "portal/hostel/disciplinary_detail.html", {
        "rec": rec,
        "actions": m.HostelDisciplinaryRecord.ActionTaken.choices,
        "statuses": m.HostelDisciplinaryRecord.ResolutionStatus.choices,
        "can_edit": can_edit,
        "is_student": is_student,
    })


# --------------------------------------------------------------------------- Notices & Student/Parent Rules
@module_required("hostel", FULL, "view", "warden", "ops")
def notice_list(request):
    scoped = hostels_for_user(request.user)
    qs = m.HostelNotice.objects.filter(Q(hostel__in=scoped) | Q(hostel__isnull=True)).select_related("hostel", "created_by")
    return render(request, "portal/hostel/notice_list.html", {
        "notices": qs[:50],
        "can_edit": can(request.user, "hostel", FULL, "warden"),
    })


@module_required("hostel", FULL, "warden")
def notice_form(request, pk=None):
    scoped = hostels_for_user(request.user)
    obj = get_object_or_404(m.HostelNotice.objects.filter(Q(hostel__in=scoped) | Q(hostel__isnull=True)), pk=pk) if pk else None
    form = f.HostelNoticeForm(request.POST or None, request.FILES or None, instance=obj, hostels_qs=scoped)
    if request.method == "POST" and form.is_valid():
        n = form.save(commit=False)
        n.created_by = request.user
        n.save()
        if n.is_published:
            recipients = hostel_recipients_for_notice(n.hostel)
            if recipients:
                notify(
                    recipients,
                    f"{'EMERGENCY: ' if n.is_emergency else ''}{n.title}",
                    n.body[:220],
                    reverse("hostel:my_rules_notices"),
                    "danger" if n.is_emergency else "info",
                    email=n.is_emergency,
                )
        audit(request, f"hostel.notice_{'update' if obj else 'create'}", n)
        messages.success(request, f"Hostel notice '{n.title}' saved.")
        return redirect("hostel:notice_list")
    return render(request, "portal/hostel/form.html", {
        "title": "Edit Hostel Notice" if obj else "Publish Hostel Notice",
        "back_url": "hostel:notice_list",
        "form": form,
    })


@module_required("hostel", "own", "ward")
def my_rules_notices(request):
    student, wards = pick_student(request)
    alloc = active_allocation_for(student)
    rules = m.HostelRule.objects.filter(status="published")
    notices = m.HostelNotice.objects.filter(is_published=True)
    if alloc:
        rules = rules.filter(Q(hostel=alloc.hostel) | Q(hostel__isnull=True))
        notices = notices.filter(Q(hostel=alloc.hostel) | Q(hostel__isnull=True))
    else:
        rules = rules.filter(hostel__isnull=True)
        notices = notices.filter(hostel__isnull=True)
    incidents = student.hostel_disciplinary_records.select_related("rule") if student else []
    return render(request, "portal/hostel/my_rules_notices.html", {
        "student": student,
        "wards": wards,
        "alloc": alloc,
        "rules": rules,
        "notices": notices,
        "incidents": incidents,
    })


# --------------------------------------------------------------------------- Reports & Exports (PDF & XLSX)
REPORT_TYPES = [
    ("occupancy", "Hostel Occupancy Report"),
    ("allocation", "Student Allocation Report"),
    ("available_beds", "Available Beds Report"),
    ("attendance", "Attendance Report"),
    ("leave", "Leave Report"),
    ("visitor", "Visitor Report"),
    ("mess", "Mess Report"),
    ("fee_collection", "Fee Collection Report"),
    ("fee_defaulters", "Fee Defaulters Report"),
    ("complaints", "Complaints Report"),
    ("maintenance", "Maintenance Report"),
    ("disciplinary", "Disciplinary Report"),
    ("staff_duty", "Staff Duty Report"),
]


def _build_report(rtype, scoped_hostels, hostel_id, date_from, date_to, extra=None):
    extra = extra or {}
    block_id = extra.get("block_id", "")
    room_type = extra.get("room_type", "")
    room_category = extra.get("room_category", "")
    student_q = extra.get("student_q", "")
    pay_status = extra.get("payment_status", "")
    month_val = extra.get("month_val", "")
    year_val = extra.get("year_val", "")
    is_demo = bool(extra.get("is_demo", False))

    if hostel_id:
        scoped_hostels = scoped_hostels.filter(pk=hostel_id)

    if rtype == "occupancy":
        headers = ["Code", "Hostel", "Type", "Rooms", "Total Beds", "Occupied", "Available", "Occupancy %"]
        rows = []
        for h in scoped_hostels:
            tot = h.total_beds
            occ = h.occupied_beds
            pct = f"{round(occ * 100 / tot, 1)}%" if tot else "0%"
            rows.append([h.code, h.name, h.get_hostel_type_display(), h.total_rooms, tot, occ, h.available_beds, pct])
        return "Hostel Occupancy Report", headers, rows

    if rtype == "allocation":
        qs = m.HostelAllocation.objects.filter(hostel__in=scoped_hostels).select_related("student__user", "hostel", "room", "bed")
        if date_from:
            qs = qs.filter(allocated_date__gte=date_from)
        if date_to:
            qs = qs.filter(allocated_date__lte=date_to)
        headers = ["Admission No", "Roll No", "Student", "Hostel", "Room", "Bed", "Type", "Status", "Allocated Date"]
        rows = [[a.admission_no, a.student.roll_no, a.student.user.display_name, a.hostel.code, a.room.room_number, a.bed.bed_number, a.get_allocation_type_display(), a.get_status_display(), a.allocated_date] for a in qs]
        return "Student Allocation Report", headers, rows

    if rtype == "available_beds":
        qs = m.HostelBed.objects.filter(room__hostel__in=scoped_hostels, is_occupied=False, status="available").select_related("room__hostel", "room__block", "room__floor")
        headers = ["Bed Code", "Hostel", "Block", "Floor", "Room", "Room Type", "Monthly Rent"]
        rows = [[b.bed_code, b.room.hostel.code, b.room.block.name, b.room.floor.label, b.room.room_number, b.room.get_room_type_display(), b.room.monthly_rent] for b in qs]
        return "Available Beds Report", headers, rows

    if rtype == "attendance":
        qs = m.HostelAttendance.objects.filter(hostel__in=scoped_hostels).select_related("student__user", "hostel")
        if date_from:
            qs = qs.filter(date__gte=date_from)
        if date_to:
            qs = qs.filter(date__lte=date_to)
        headers = ["Date", "Session", "Hostel", "Roll No", "Student", "Status", "Method", "Verified"]
        rows = [[r.date, r.get_session_type_display(), r.hostel.code, r.student.roll_no, r.student.user.display_name, r.get_status_display(), r.get_method_display(), "Yes" if r.verified_by_warden else "No"] for r in qs[:500]]
        return "Hostel Attendance Report", headers, rows

    if rtype == "leave":
        qs = m.HostelLeaveRequest.objects.filter(hostel__in=scoped_hostels).select_related("student__user", "hostel")
        if date_from:
            qs = qs.filter(from_date__date__gte=date_from)
        if date_to:
            qs = qs.filter(from_date__date__lte=date_to)
        headers = ["Req No", "Hostel", "Roll No", "Student", "Leave Type", "From", "To", "Destination", "Status"]
        rows = [[l.request_no, l.hostel.code, l.student.roll_no, l.student.user.display_name, l.get_leave_type_display(), f"{l.from_date:%Y-%m-%d %H:%M}", f"{l.to_date:%Y-%m-%d %H:%M}", l.destination, l.get_status_display()] for l in qs]
        return "Hostel Leave Report", headers, rows

    if rtype == "visitor":
        qs = m.HostelVisitor.objects.filter(hostel__in=scoped_hostels).select_related("student__user", "hostel")
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        headers = ["Pass No", "Hostel", "Visitor", "Mobile", "Student", "Relationship", "Status", "Emergency", "Entry", "Exit"]
        rows = [[v.visitor_pass_no, v.hostel.code, v.visitor_name, v.mobile, v.student.roll_no, v.relationship, v.get_approval_status_display(), "Yes" if v.is_emergency else "No", v.entry_at.strftime("%Y-%m-%d %H:%M") if v.entry_at else "-", v.exit_at.strftime("%Y-%m-%d %H:%M") if v.exit_at else "-"] for v in qs]
        return "Visitor Log Report", headers, rows

    if rtype == "mess":
        qs = m.HostelMessExpense.objects.filter(Q(mess__hostel__in=scoped_hostels) | Q(mess__hostel__isnull=True)).select_related("mess")
        if date_from:
            qs = qs.filter(date__gte=date_from)
        if date_to:
            qs = qs.filter(date__lte=date_to)
        headers = ["Date", "Mess", "Category", "Description", "Bill No", "Amount"]
        rows = [[e.date, e.mess.name, e.get_category_display(), e.description, e.bill_no, e.amount] for e in qs]
        return "Mess Expenses Report", headers, rows

    if rtype == "fee_collection":
        qs = m.HostelFee.objects.filter(
            Q(allocation__hostel__in=scoped_hostels) | Q(allocation__isnull=True),
            is_demo=is_demo,
        ).select_related(
            "student__user", "invoice", "allocation__room__block", "allocation__hostel"
        )
        if date_from:
            qs = qs.filter(due_date__gte=date_from)
        if date_to:
            qs = qs.filter(due_date__lte=date_to)
        if month_val:
            qs = qs.filter(due_date__month=int(month_val))
        if year_val:
            qs = qs.filter(due_date__year=int(year_val))
        if block_id:
            qs = qs.filter(allocation__room__block_id=block_id)
        if room_type:
            qs = qs.filter(allocation__room__room_type=room_type)
        if room_category == "ac":
            qs = qs.filter(allocation__room__category__in=["ac", "suite"])
        elif room_category == "non_ac":
            qs = qs.exclude(allocation__room__category__in=["ac", "suite"])
        if student_q:
            qs = qs.filter(Q(student__roll_no__icontains=student_q) | Q(student__user__first_name__icontains=student_q))
        items = list(qs)
        if pay_status:
            items = [hf for hf in items if hf.status == pay_status]
        headers = ["Fee No", "Roll No", "Student", "Room / AC", "Plan", "Billing", "Discount", "Net", "Paid", "Balance", "Due Date", "Status"]
        rows = [[
            hf.fee_no, hf.student.roll_no, hf.student.user.display_name,
            f"{hf.allocation.room.get_room_type_display()} ({hf.allocation.room.ac_label})" if hf.allocation else "-",
            hf.get_payment_plan_display(),
            hf.billing_label, hf.total_discount, hf.net, hf.paid, hf.balance, hf.due_date, hf.status
        ] for hf in items]
        return "Hostel Fee Collection Report", headers, rows

    if rtype == "fee_defaulters":
        today = timezone.localdate()
        qs = m.HostelFee.objects.filter(
            Q(allocation__hostel__in=scoped_hostels) | Q(allocation__isnull=True),
            is_demo=is_demo,
        ).select_related(
            "student__user", "invoice", "allocation__room"
        )
        if block_id:
            qs = qs.filter(allocation__room__block_id=block_id)
        if room_type:
            qs = qs.filter(allocation__room__room_type=room_type)
        if room_category == "ac":
            qs = qs.filter(allocation__room__category__in=["ac", "suite"])
        elif room_category == "non_ac":
            qs = qs.exclude(allocation__room__category__in=["ac", "suite"])
        if student_q:
            qs = qs.filter(Q(student__roll_no__icontains=student_q) | Q(student__user__first_name__icontains=student_q))
        headers = ["Fee No", "Roll No", "Student", "Billing", "Due Date", "Net", "Paid", "Balance", "Status"]
        rows = [[hf.fee_no, hf.student.roll_no, hf.student.user.display_name, hf.billing_label, hf.due_date, hf.net, hf.paid, hf.balance, hf.status] for hf in qs if hf.balance > 0 and hf.due_date <= today]
        return "Hostel Fee Defaulters Report", headers, rows

    if rtype == "complaints":
        qs = m.HostelComplaint.objects.filter(hostel__in=scoped_hostels).select_related("student__user", "hostel", "assigned_to")
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        headers = ["Ticket", "Hostel", "Roll No", "Category", "Priority", "Subject", "Assigned To", "Status"]
        rows = [[c.ticket_no, c.hostel.code, c.student.roll_no, c.get_category_display(), c.get_priority_display(), c.subject, c.assigned_to.full_name if c.assigned_to else "-", c.get_status_display()] for c in qs]
        return "Hostel Complaints Report", headers, rows

    if rtype == "maintenance":
        qs = m.HostelMaintenance.objects.filter(hostel__in=scoped_hostels).select_related("hostel", "room", "assigned_staff")
        if date_from:
            qs = qs.filter(scheduled_date__gte=date_from)
        if date_to:
            qs = qs.filter(scheduled_date__lte=date_to)
        headers = ["Work Order", "Hostel", "Room", "Title", "Staff", "Scheduled", "Status", "Actual Cost"]
        rows = [[mt.work_order_no, mt.hostel.code, mt.room.room_number if mt.room else "-", mt.title, mt.assigned_staff.full_name if mt.assigned_staff else "-", mt.scheduled_date, mt.get_status_display(), mt.actual_cost] for mt in qs]
        return "Hostel Maintenance Report", headers, rows

    if rtype == "disciplinary":
        qs = m.HostelDisciplinaryRecord.objects.filter(Q(hostel__in=scoped_hostels) | Q(hostel__isnull=True)).select_related("student__user", "hostel")
        if date_from:
            qs = qs.filter(incident_date__gte=date_from)
        if date_to:
            qs = qs.filter(incident_date__lte=date_to)
        headers = ["Case No", "Hostel", "Roll No", "Student", "Date", "Action", "Fine", "Status"]
        rows = [[d.case_no, d.hostel.code if d.hostel else "-", d.student.roll_no, d.student.user.display_name, d.incident_date, d.get_action_taken_display(), d.fine_amount, d.get_resolution_status_display()] for d in qs]
        return "Hostel Disciplinary Report", headers, rows

    # staff_duty
    qs = m.HostelStaff.objects.filter(Q(hostel__in=scoped_hostels) | Q(hostel__isnull=True)).select_related("hostel")
    headers = ["Emp Code", "Name", "Role", "Hostel", "Shift", "Duty Schedule", "Phone", "Active"]
    rows = [[s.employee_code, s.full_name, s.get_staff_role_display(), s.hostel.code if s.hostel else "All", s.get_shift_display(), s.duty_schedule, s.phone, "Yes" if s.is_active else "No"] for s in qs]
    return "Hostel Staff Duty Report", headers, rows


@module_required("hostel", FULL, "view", "warden")
def reports(request):
    mode = request.GET.get("mode", "genuine")
    is_demo = mode == "demo"
    scoped = hostels_for_user(request.user).filter(is_demo=is_demo)
    rtype = request.GET.get("type", "occupancy")
    if rtype not in dict(REPORT_TYPES):
        rtype = "occupancy"
    hostel_id = request.GET.get("hostel", "")
    block_id = request.GET.get("block", "")
    room_type = request.GET.get("room_type", "")
    room_category = request.GET.get("room_category", "")
    student_q = request.GET.get("student", "").strip()
    payment_status = request.GET.get("payment_status", "")
    month_val = request.GET.get("month", "")
    year_val = request.GET.get("year", "")
    date_from_str = request.GET.get("from_date", "")
    date_to_str = request.GET.get("to_date", "")
    date_from = date_to = None
    try:
        if date_from_str:
            date_from = datetime.strptime(date_from_str, "%Y-%m-%d").date()
        if date_to_str:
            date_to = datetime.strptime(date_to_str, "%Y-%m-%d").date()
    except ValueError:
        pass

    extra = {
        "block_id": block_id,
        "room_type": room_type,
        "room_category": room_category,
        "student_q": student_q,
        "payment_status": payment_status,
        "month_val": month_val if month_val.isdigit() else "",
        "year_val": year_val if year_val.isdigit() else "",
        "is_demo": is_demo,
    }
    title, headers, rows = _build_report(rtype, scoped, hostel_id, date_from, date_to, extra=extra)
    exp = request.GET.get("export")
    if exp == "xlsx":
        return export_xlsx(f"hostel_{rtype}.xlsx", title, headers, rows)
    if exp == "pdf":
        subtitle = f"Generated {timezone.localtime():%d %b %Y %H:%M} | Mode: {'DEMO' if is_demo else 'Genuine'} | Records: {len(rows)}"
        return export_pdf(f"hostel_{rtype}.pdf", title, subtitle, headers, rows)

    blocks = m.HostelBlock.objects.filter(hostel__in=scoped).select_related("hostel")
    return render(request, "portal/hostel/reports.html", {
        "mode": "demo" if is_demo else "genuine",
        "is_demo": is_demo,
        "report_types": REPORT_TYPES,
        "rtype": rtype,
        "title": title,
        "headers": headers,
        "rows": rows,
        "hostels": scoped,
        "blocks": blocks,
        "room_types": m.HostelRoom.RoomType.choices,
        "ac_categories": m.HostelRoom.AcCategory.choices,
        "hostel_id": hostel_id,
        "block_id": block_id,
        "room_type": room_type,
        "room_category": room_category,
        "student_q": student_q,
        "payment_status": payment_status,
        "month_val": month_val,
        "year_val": year_val,
        "from_date": date_from_str,
        "to_date": date_to_str,
    })
