"""
Transactional services, billing engine, proration, reminders, and scoped queries for Hostel Management.
"""
import calendar
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from accounts.utils import audit, notify

from . import models as m


def add_months_clamped(anchor_date, months=1, anchor_day=None):
    """
    Add `months` calendar months to `anchor_date`, preserving `anchor_day` where valid
    and clamping to the last day of the target month (e.g. Jan 31 + 1 mo -> Feb 28/29,
    then +1 mo with anchor_day=31 -> Mar 31).
    """
    target_day = anchor_day or anchor_date.day
    total_months = (anchor_date.year * 12 + (anchor_date.month - 1)) + months
    year, month_zero = divmod(total_months, 12)
    month = month_zero + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(target_day, last_day))


def academic_year_for(dt):
    start = dt.year if dt.month >= 6 else dt.year - 1
    return f"{start}-{start + 1}"


def get_active_room_fee_config(hostel, room_type, on_date=None):
    """Return hostel-specific active HostelRoomFeeConfig if present, else institution default."""
    dt = on_date or timezone.localdate()
    if hostel is not None:
        specific = (
            m.HostelRoomFeeConfig.objects.filter(
                is_active=True, hostel=hostel, room_type=room_type, effective_date__lte=dt
            )
            .order_by("-effective_date", "-id")
            .first()
        )
        if specific:
            return specific
    return (
        m.HostelRoomFeeConfig.objects.filter(
            is_active=True, hostel__isnull=True, room_type=room_type, effective_date__lte=dt
        )
        .order_by("-effective_date", "-id")
        .first()
    )


def hostels_for_user(user):
    """Return hostels accessible to this user (wardens are scoped to assigned hostels)."""
    qs = m.Hostel.objects.all()
    if user.is_superuser or user.role in (
        Role.SUPERADMIN, Role.PRINCIPAL, Role.HOSTEL_ADMIN, Role.CHIEF_WARDEN, Role.ACCOUNTANT
    ):
        return qs
    if user.role == Role.WARDEN:
        staff_hostels = m.HostelStaff.objects.filter(
            user=user, is_active=True, hostel__isnull=False
        ).values_list("hostel_id", flat=True)
        block_hostels = m.HostelBlock.objects.filter(warden=user).values_list("hostel_id", flat=True)
        return qs.filter(
            Q(warden=user) | Q(chief_warden=user) | Q(id__in=staff_hostels) | Q(id__in=block_hostels)
        ).distinct()
    return qs


def ensure_hostel_scope(user, hostel):
    if hostel is None:
        return
    if not hostels_for_user(user).filter(pk=hostel.pk).exists():
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied("You are not assigned to manage this hostel.")


def active_allocation_for(student):
    if not student:
        return None
    return (
        m.HostelAllocation.objects.filter(student=student, status__in=["allocated", "checked_in"])
        .select_related("hostel", "room", "room__block", "room__floor", "bed", "hostel__warden", "hostel__chief_warden")
        .first()
    )


def hostel_recipients_for_notice(hostel=None):
    """Resident students + linked parents for a hostel (or all hostels)."""
    allocs = m.HostelAllocation.objects.filter(status__in=["allocated", "checked_in"]).select_related(
        "student__user", "student__parent"
    )
    if hostel:
        allocs = allocs.filter(hostel=hostel)
    users = []
    for a in allocs:
        if a.student.user:
            users.append(a.student.user)
        if a.student.parent:
            users.append(a.student.parent)
    return list({u.pk: u for u in users}.values())


def wardens_for_hostel(hostel):
    users = []
    if hostel:
        if hostel.warden:
            users.append(hostel.warden)
        if hostel.chief_warden:
            users.append(hostel.chief_warden)
        for hs in m.HostelStaff.objects.filter(
            hostel=hostel, is_active=True, staff_role__in=["warden", "chief_warden", "assistant_warden"], user__isnull=False
        ).select_related("user"):
            users.append(hs.user)
    return list({u.pk: u for u in users}.values())


def generate_beds_for_room(room):
    """Create missing bed records up to room.capacity without exceeding capacity."""
    existing = room.beds.count()
    created = []
    idx = 1
    while existing + len(created) < room.capacity:
        label = f"B{idx}"
        if not room.beds.filter(bed_number=label).exists():
            created.append(m.HostelBed.objects.create(room=room, bed_number=label))
        idx += 1
    room.sync_status()
    return created


def create_hostel_fee_with_invoice(
    *,
    student,
    allocation,
    academic_year,
    billing_label,
    fee_category,
    admission_fee=Decimal("0"),
    room_rent=Decimal("0"),
    mess_fee=Decimal("0"),
    security_deposit=Decimal("0"),
    electricity_charges=Decimal("0"),
    maintenance_charges=Decimal("0"),
    other_charges=Decimal("0"),
    fine_amount=Decimal("0"),
    concession=Decimal("0"),
    due_date=None,
    fee_structure=None,
    billing_month=None,
    period_start=None,
    period_end=None,
    is_prorated=False,
    notes="",
    created_by=None,
    request=None,
):
    with transaction.atomic():
        hf = m.HostelFee.objects.create(
            student=student,
            allocation=allocation,
            fee_structure=fee_structure,
            academic_year=academic_year,
            billing_label=billing_label,
            billing_month=billing_month,
            period_start=period_start,
            period_end=period_end,
            is_prorated=is_prorated,
            fee_category=fee_category,
            admission_fee=admission_fee,
            room_rent=room_rent,
            mess_fee=mess_fee,
            security_deposit=security_deposit,
            electricity_charges=electricity_charges,
            maintenance_charges=maintenance_charges,
            other_charges=other_charges,
            fine_amount=fine_amount,
            concession=concession,
            due_date=due_date or (timezone.localdate() + timedelta(days=15)),
            notes=notes,
            created_by=created_by,
        )
        inv = hf.ensure_invoice()
        audit(request, "hostel.fee_create", hf, f"₹{hf.net} ({inv.invoice_no})", user=created_by)
        notify(
            [student.user, student.parent],
            "New Hostel Fee Invoice",
            f"{hf.fee_no} ({billing_label}): ₹{hf.net} due on {hf.due_date:%d %b %Y}.",
            reverse("hostel:my_fees"),
            "warning",
            email=True,
        )
        return hf


def _create_monthly_invoice_for_cycle(alloc, period_start, due_date, include_admission_charges=False, created_by=None, request=None):
    """Create one monthly HostelFee for `alloc` if not already billed for `period_start.replace(day=1)`."""
    b_month = period_start.replace(day=1)
    if m.HostelFee.objects.filter(
        student=alloc.student, billing_month=b_month, fee_category=m.HostelFee.FeeCategory.MONTHLY
    ).exists():
        return None
    period_end = add_months_clamped(period_start, 1, alloc.billing_day) - timedelta(days=1)
    adm_fee = alloc.locked_admission_fee if include_admission_charges else Decimal("0")
    sec_dep = alloc.locked_security_deposit if include_admission_charges else Decimal("0")
    other = alloc.locked_additional_charges
    total_expected = alloc.monthly_fee + adm_fee + sec_dep + other
    if total_expected <= 0:
        return None
    return create_hostel_fee_with_invoice(
        student=alloc.student,
        allocation=alloc,
        academic_year=alloc.academic_year or academic_year_for(period_start),
        billing_label=f"{period_start:%b %Y} Monthly Hostel Fee",
        fee_category=m.HostelFee.FeeCategory.MONTHLY,
        admission_fee=adm_fee,
        room_rent=alloc.monthly_fee,
        security_deposit=sec_dep,
        other_charges=other,
        due_date=due_date,
        billing_month=b_month,
        period_start=period_start,
        period_end=period_end,
        notes=f"Auto-billed for {alloc.room.get_room_type_display()} ({alloc.room.room_code})",
        created_by=created_by,
        request=request,
    )


@transaction.atomic
def allocate_bed(
    *,
    student,
    bed_id,
    academic_year,
    user=None,
    application=None,
    allocation_type="new",
    check_in_now=False,
    joining_date=None,
    generate_first_invoice=None,
    notes="",
    request=None,
    replace_existing=False,
):
    """
    Atomically allocate a bed to a student, locking the bed row, applying the configured
    per-student monthly fee for the room sharing type, saving joining/billing dates,
    and generating the initial invoice when configured.
    """
    bed = m.HostelBed.objects.select_for_update().select_related("room", "room__hostel").get(pk=bed_id)
    room = m.HostelRoom.objects.select_for_update().get(pk=bed.room_id)
    hostel = room.hostel

    if bed.is_occupied or bed.status != m.HostelBed.Status.AVAILABLE:
        raise ValidationError(f"Bed {bed.bed_code} is not available (status: {bed.get_status_display()}).")
    if room.status in (m.HostelRoom.Status.MAINTENANCE, m.HostelRoom.Status.RESERVED):
        raise ValidationError(f"Room {room.room_code} is currently under {room.get_status_display()} and cannot be allocated.")
    if room.beds.filter(is_occupied=True).count() >= room.capacity:
        raise ValidationError(f"Room {room.room_code} is already at full capacity ({room.capacity}).")

    join_dt = joining_date or timezone.localdate()
    cfg = get_active_room_fee_config(hostel, room.room_type, on_date=join_dt)

    if cfg:
        locked_monthly = cfg.monthly_fee
        locked_deposit = cfg.security_deposit
        locked_admission = cfg.admission_fee
        locked_additional = cfg.additional_charges
    else:
        locked_monthly = room.monthly_rent
        locked_deposit = Decimal("0")
        locked_admission = Decimal("0")
        locked_additional = Decimal("0")

    existing = m.HostelAllocation.objects.select_for_update().filter(
        student=student, status__in=["allocated", "checked_in"]
    ).first()

    prev_alloc = None
    if existing:
        if not replace_existing:
            raise ValidationError(f"{student} already has an active allocation ({existing.admission_no} in {existing.bed.bed_code}).")
        prev_alloc = existing
        old_bed = m.HostelBed.objects.select_for_update().get(pk=existing.bed_id)
        old_room = m.HostelRoom.objects.select_for_update().get(pk=existing.room_id)
        old_bed.is_occupied = False
        old_bed.status = m.HostelBed.Status.AVAILABLE
        old_bed.save()
        old_room.sync_status()
        existing.status = m.HostelAllocation.Status.TRANSFERRED
        existing.effective_exit_date = join_dt
        existing.check_out_at = timezone.now()
        existing.save(update_fields=["status", "effective_exit_date", "check_out_at", "updated_at"])

    first_bill_dt = join_dt
    next_due = add_months_clamped(first_bill_dt, 1, first_bill_dt.day)

    alloc = m.HostelAllocation(
        student=student,
        application=application,
        hostel=hostel,
        room=room,
        bed=bed,
        academic_year=academic_year,
        allocation_type=allocation_type,
        status=m.HostelAllocation.Status.CHECKED_IN if check_in_now else m.HostelAllocation.Status.ALLOCATED,
        allocated_date=join_dt,
        joining_date=join_dt,
        first_billing_date=first_bill_dt,
        billing_day=first_bill_dt.day,
        next_due_date=next_due,
        check_in_at=timezone.now() if check_in_now else None,
        monthly_rent=locked_monthly,
        monthly_fee=locked_monthly,
        locked_security_deposit=locked_deposit if allocation_type == "new" else Decimal("0"),
        locked_admission_fee=locked_admission if allocation_type == "new" else Decimal("0"),
        locked_additional_charges=locked_additional,
        allocated_by=user,
        previous_allocation=prev_alloc,
        notes=notes,
    )
    alloc.full_clean()
    alloc.save()

    bed.is_occupied = True
    bed.status = m.HostelBed.Status.OCCUPIED
    bed.save()
    room.sync_status()

    if application and application.status != m.HostelApplication.Status.ALLOCATED:
        application.status = m.HostelApplication.Status.ALLOCATED
        application.save(update_fields=["status", "updated_at"])

    should_bill = generate_first_invoice if generate_first_invoice is not None else (cfg is not None)
    if should_bill:
        if prev_alloc is not None:
            # Room change / transfer: if current month already has an invoice, apply prorated difference adjustment
            current_inv = m.HostelFee.objects.filter(
                student=student,
                billing_month=join_dt.replace(day=1),
                fee_category=m.HostelFee.FeeCategory.MONTHLY,
            ).first()
            if current_inv and prev_alloc.monthly_fee != locked_monthly:
                p_start = current_inv.period_start or join_dt.replace(day=1)
                p_end = current_inv.period_end or (add_months_clamped(p_start, 1, p_start.day) - timedelta(days=1))
                total_days = max((p_end - p_start).days + 1, 1)
                rem_days = max((p_end - join_dt).days + 1, 0)
                diff = ((locked_monthly - prev_alloc.monthly_fee) * Decimal(rem_days) / Decimal(total_days)).quantize(Decimal("0.01"))
                if diff > 0:
                    current_inv.other_charges += diff
                    current_inv.is_prorated = True
                    current_inv.adjustment_notes = f"Room change prorated diff (+₹{diff}) from {join_dt:%d %b %Y}"
                    current_inv.save()
                    current_inv.ensure_invoice()
                    m.HostelFeeAdjustment.objects.create(
                        hostel_fee=current_inv,
                        adjustment_type=m.HostelFeeAdjustment.AdjustmentType.ROOM_CHANGE_DIFF,
                        amount=diff,
                        reason=f"Transferred {prev_alloc.room.room_code} -> {room.room_code} ({rem_days}/{total_days} days)",
                        created_by=user,
                    )
                elif diff < 0:
                    credit = abs(diff)
                    current_inv.concession += credit
                    current_inv.is_prorated = True
                    current_inv.adjustment_notes = f"Room change prorated credit (-₹{credit}) from {join_dt:%d %b %Y}"
                    current_inv.save()
                    current_inv.ensure_invoice()
                    m.HostelFeeAdjustment.objects.create(
                        hostel_fee=current_inv,
                        adjustment_type=m.HostelFeeAdjustment.AdjustmentType.ROOM_CHANGE_DIFF,
                        amount=-credit,
                        reason=f"Transferred {prev_alloc.room.room_code} -> {room.room_code} ({rem_days}/{total_days} days)",
                        created_by=user,
                    )
            elif not current_inv:
                _create_monthly_invoice_for_cycle(
                    alloc, first_bill_dt, next_due, include_admission_charges=False, created_by=user, request=request
                )
        else:
            _create_monthly_invoice_for_cycle(
                alloc, first_bill_dt, next_due, include_admission_charges=(allocation_type == "new"), created_by=user, request=request
            )

    audit(request, f"hostel.allocate_{allocation_type}", alloc, f"{student.roll_no} -> {bed.bed_code} (₹{locked_monthly}/mo)", user=user)
    notify(
        [student.user, student.parent],
        "Hostel Room Allocated",
        f"Hostel admission {alloc.admission_no}: {hostel.name}, Room {room.room_number} ({room.get_room_type_display()}), "
        f"Bed {bed.bed_number}. Monthly Fee: ₹{locked_monthly}.",
        reverse("hostel:my_hostel"),
        "success",
        email=True,
    )
    return alloc


@transaction.atomic
def checkout_allocation(alloc, user=None, request=None, notes="", exit_date=None, prorate=False):
    alloc = m.HostelAllocation.objects.select_for_update().select_related(
        "bed", "room", "student__user", "student__parent"
    ).get(pk=alloc.pk)
    if not alloc.is_active:
        raise ValidationError("Allocation is already closed.")
    eff_exit = exit_date or timezone.localdate()
    bed = m.HostelBed.objects.select_for_update().get(pk=alloc.bed_id)
    room = m.HostelRoom.objects.select_for_update().get(pk=alloc.room_id)
    bed.is_occupied = False
    bed.status = m.HostelBed.Status.AVAILABLE
    bed.save()
    room.sync_status()

    alloc.status = m.HostelAllocation.Status.CHECKED_OUT
    alloc.effective_exit_date = eff_exit
    alloc.check_out_at = timezone.now()
    if notes:
        alloc.notes = f"{alloc.notes}\n{notes}".strip()
    alloc.save(update_fields=["status", "effective_exit_date", "check_out_at", "notes", "updated_at"])

    if prorate:
        inv_fee = (
            m.HostelFee.objects.filter(
                student=alloc.student,
                allocation=alloc,
                fee_category=m.HostelFee.FeeCategory.MONTHLY,
                period_start__lte=eff_exit,
                period_end__gte=eff_exit,
            )
            .order_by("-billing_month")
            .first()
        )
        if inv_fee and inv_fee.room_rent > 0 and inv_fee.period_start and inv_fee.period_end:
            total_days = max((inv_fee.period_end - inv_fee.period_start).days + 1, 1)
            used_days = max((eff_exit - inv_fee.period_start).days + 1, 0)
            unused_days = max(total_days - used_days, 0)
            if unused_days > 0:
                credit = (inv_fee.room_rent * Decimal(unused_days) / Decimal(total_days)).quantize(Decimal("0.01"))
                if credit > 0:
                    inv_fee.concession += credit
                    inv_fee.is_prorated = True
                    inv_fee.adjustment_notes = f"Exit proration credit ₹{credit} ({unused_days} unused days from {eff_exit:%d %b %Y})"
                    inv_fee.save()
                    inv_fee.ensure_invoice()
                    m.HostelFeeAdjustment.objects.create(
                        hostel_fee=inv_fee,
                        adjustment_type=m.HostelFeeAdjustment.AdjustmentType.PRORATION_CREDIT,
                        amount=-credit,
                        reason=f"Hostel exit on {eff_exit:%d %b %Y} ({used_days}/{total_days} days stayed)",
                        created_by=user,
                    )

    audit(request, "hostel.checkout", alloc, f"{alloc.student.roll_no} exited {eff_exit} freed {bed.bed_code}", user=user)
    notify(
        [alloc.student.user, alloc.student.parent],
        "Hostel Check-Out Completed",
        f"Check-out recorded for {alloc.admission_no} ({bed.bed_code}) effective {eff_exit:%d %b %Y}.",
        reverse("hostel:my_hostel"),
        "info",
    )
    return alloc


@transaction.atomic
def generate_monthly_invoices(target_month=None, as_of_date=None, hostel=None, user=None, request=None):
    """
    Generate monthly invoices for all active hostel allocations using each student's
    individual joining billing day and locked-in monthly fee.
    """
    today = as_of_date or timezone.localdate()
    allocs = m.HostelAllocation.objects.filter(
        status__in=["allocated", "checked_in"],
        student__is_active=True,
    ).select_related("student__user", "student__parent", "hostel", "room")
    if hostel:
        allocs = allocs.filter(hostel=hostel)

    created = []
    skipped = 0

    for alloc in allocs:
        if alloc.effective_exit_date and alloc.effective_exit_date < (target_month or today):
            skipped += 1
            continue
        if alloc.monthly_fee <= 0 and alloc.locked_additional_charges <= 0:
            skipped += 1
            continue

        if target_month is not None:
            b_month = target_month.replace(day=1)
            month_last = calendar.monthrange(b_month.year, b_month.month)[1]
            month_end = date(b_month.year, b_month.month, month_last)
            if alloc.joining_date > month_end:
                skipped += 1
                continue
            if alloc.effective_exit_date and alloc.effective_exit_date < b_month:
                skipped += 1
                continue
            due_dt = date(b_month.year, b_month.month, min(alloc.billing_day or alloc.joining_date.day, month_last))
            # If target_month is the joining month, due date is 1 month from joining date
            if b_month == alloc.joining_date.replace(day=1):
                period_start = alloc.joining_date
                due_dt = add_months_clamped(alloc.joining_date, 1, alloc.billing_day)
            else:
                # Cycle starts on previous month's billing day or the 1st if clamped
                prev_cycle = add_months_clamped(b_month, -1, alloc.billing_day)
                period_start = date(prev_cycle.year, prev_cycle.month, min(alloc.billing_day, calendar.monthrange(prev_cycle.year, prev_cycle.month)[1]))
                if period_start < alloc.joining_date:
                    period_start = alloc.joining_date
            hf = _create_monthly_invoice_for_cycle(
                alloc, b_month, due_dt, include_admission_charges=False, created_by=user, request=request
            )
            if hf:
                hf.period_start = period_start
                hf.period_end = due_dt - timedelta(days=1) if due_dt > period_start else month_end
                hf.save(update_fields=["period_start", "period_end", "updated_at"])
                alloc.next_due_date = add_months_clamped(due_dt, 1, alloc.billing_day)
                alloc.save(update_fields=["next_due_date", "updated_at"])
                created.append(hf)
            else:
                skipped += 1
        else:
            # Due-cycle driven: bill any cycle whose start/due has arrived up to `today`
            next_due = alloc.next_due_date or add_months_clamped(alloc.joining_date, 1, alloc.billing_day)
            # First ensure joining month invoice if missing
            join_b_month = alloc.joining_date.replace(day=1)
            if not m.HostelFee.objects.filter(
                student=alloc.student, billing_month=join_b_month, fee_category=m.HostelFee.FeeCategory.MONTHLY
            ).exists():
                hf = _create_monthly_invoice_for_cycle(
                    alloc, alloc.joining_date, next_due, include_admission_charges=(alloc.allocation_type == "new"),
                    created_by=user, request=request,
                )
                if hf:
                    created.append(hf)
            # Then advance cycles while next_due <= today
            guard = 0
            while next_due <= today and guard < 24:
                guard += 1
                cycle_start = next_due
                cycle_due = add_months_clamped(cycle_start, 1, alloc.billing_day)
                if alloc.effective_exit_date and cycle_start > alloc.effective_exit_date:
                    break
                hf = _create_monthly_invoice_for_cycle(
                    alloc, cycle_start, cycle_due, include_admission_charges=False, created_by=user, request=request
                )
                if hf:
                    created.append(hf)
                else:
                    skipped += 1
                next_due = cycle_due
                alloc.next_due_date = next_due
                alloc.save(update_fields=["next_due_date", "updated_at"])

    if created:
        audit(request, "hostel.monthly_billing", f"{len(created)} invoice(s)", f"skipped={skipped}", user=user)
    return len(created), skipped


def send_hostel_fee_reminders(as_of_date=None, user=None, request=None):
    """Send before-due, on-due, and overdue reminders using existing notify() infrastructure."""
    setting = m.HostelFeeReminderSetting.get_solo()
    if not setting.is_enabled:
        return 0
    today = as_of_date or timezone.localdate()
    fees = m.HostelFee.objects.select_related("student__user", "student__parent", "invoice").all()
    sent = 0
    for hf in fees:
        if hf.balance <= 0:
            continue
        delta = (hf.due_date - today).days
        stage = None
        if 0 < delta <= setting.days_before_due:
            stage = "before_due"
            title = f"Upcoming Hostel Fee Due ({hf.fee_no})"
            msg = f"₹{hf.balance} for {hf.billing_label} is due on {hf.due_date:%d %b %Y} (in {delta} day(s))."
            lvl = "info"
        elif delta == 0 and setting.send_on_due_date:
            stage = "on_due"
            title = f"Hostel Fee Due Today ({hf.fee_no})"
            msg = f"₹{hf.balance} for {hf.billing_label} is due today ({hf.due_date:%d %b %Y})."
            lvl = "warning"
        elif delta < 0 and abs(delta) >= setting.days_after_due:
            stage = "overdue"
            title = f"Overdue Hostel Fee Reminder ({hf.fee_no})"
            msg = f"₹{hf.balance} for {hf.billing_label} was due on {hf.due_date:%d %b %Y} ({abs(delta)} day(s) overdue)."
            lvl = "danger"
        else:
            continue

        if hf.last_reminder_sent_on == today and hf.last_reminder_stage == stage:
            continue
        recipients = [hf.student.user]
        if setting.notify_parents and hf.student.parent:
            recipients.append(hf.student.parent)
        notify(recipients, title, msg, reverse("hostel:my_fees"), lvl, email=setting.send_email)
        hf.last_reminder_sent_on = today
        hf.last_reminder_stage = stage
        hf.save(update_fields=["last_reminder_sent_on", "last_reminder_stage", "updated_at"])
        sent += 1

    if sent:
        audit(request, "hostel.fee_reminders", f"{sent} reminder(s)", str(today), user=user)
    return sent
