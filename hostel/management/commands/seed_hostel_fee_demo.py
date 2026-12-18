"""
Seed 50 clearly identified DEMO student records for the Hostel Fee Management System.
All demo records use DEMO- roll numbers and is_demo=True so genuine ERP data is never altered.

Usage:
    python manage.py seed_hostel_fee_demo            # idempotent seed
    python manage.py seed_hostel_fee_demo --flush    # remove ONLY DEMO records and recreate
"""
import random
from datetime import date, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import Role
from cms import models as cm
from hostel import models as hm
from hostel.services import allocate_bed, approve_discount_request, seed_initial_fee_chart

User = get_user_model()
DEMO_PASSWORD = "Demo@2026"

DEMO_BOYS = [
    ("Aarav", "Kulkarni"), ("Vihaan", "Deshmukh"), ("Aditya", "Shukla"), ("Kabir", "Malhotra"),
    ("Ishaan", "Bhattacharya"), ("Arjun", "Nair"), ("Reyansh", "Chatterjee"), ("Vivaan", "Verma"),
    ("Rohan", "Banerjee"), ("Karthik", "Subramanian"), ("Devansh", "Joshi"), ("Pranav", "Iyer"),
    ("Siddharth", "Menon"), ("Harshvardhan", "Saxena"), ("Tanmay", "Agarwal"), ("Yash", "Tiwari"),
    ("Nikhil", "Bhardwaj"), ("Varun", "Choudhary"), ("Gaurav", "Kapoor"), ("Mayank", "Rastogi"),
    ("Saurabh", "Khanna"), ("Deepak", "Mehta"), ("Kunal", "Sengupta"), ("Rishabh", "Sinha"),
    ("Tejas", "Kulkarni"), ("Omkar", "Gokhale"), ("Samarth", "Apte"), ("Darshan", "Shetty"),
]
DEMO_GIRLS = [
    ("Ananya", "Kulkarni"), ("Diya", "Deshmukh"), ("Saanvi", "Sharma"), ("Myra", "Nair"),
    ("Aadhya", "Chatterjee"), ("Ira", "Bhattacharya"), ("Kavya", "Iyer"), ("Riya", "Banerjee"),
    ("Meera", "Menon"), ("Nandini", "Joshi"), ("Ishita", "Agarwal"), ("Trisha", "Malhotra"),
    ("Tanvi", "Sinha"), ("Snehal", "Gokhale"), ("Shreya", "Saxena"), ("Aditi", "Kapoor"),
    ("Avni", "Tiwari"), ("Niharika", "Khanna"), ("Prachi", "Verma"), ("Kritika", "Mehta"),
    ("Vaishnavi", "Shetty"), ("Anushka", "Rastogi"),
]


class Command(BaseCommand):
    help = "Create 50 isolated DEMO hostel students (DEMO-26-001..050) across AC/Non-AC & sharing tiers."

    def add_arguments(self, parser):
        parser.add_argument(
            "--flush",
            action="store_true",
            help="Delete ONLY isolated DEMO hostel/fee/student records and recreate them.",
        )

    def _flush_demo_only(self):
        demo_students = cm.Student.objects.filter(roll_no__startswith="DEMO-")
        demo_fee_invs = list(
            hm.HostelFee.objects.filter(is_demo=True)
            .exclude(invoice_id__isnull=True)
            .values_list("invoice_id", flat=True)
        )
        demo_student_invs = list(
            cm.Invoice.objects.filter(student__in=demo_students).values_list("pk", flat=True)
        )
        inv_ids = set(demo_fee_invs) | set(demo_student_invs)

        hm.HostelDiscountRequest.objects.filter(is_demo=True).delete()
        hm.HostelPayment.objects.filter(hostel_fee__is_demo=True).delete()
        hm.HostelFee.objects.filter(is_demo=True).delete()
        hm.HostelAllocation.objects.filter(is_demo=True).delete()
        hm.HostelApplication.objects.filter(student__in=demo_students).delete()
        hm.Hostel.objects.filter(is_demo=True).delete()
        if inv_ids:
            cm.Payment.objects.filter(invoice_id__in=inv_ids).delete()
            cm.Invoice.objects.filter(pk__in=inv_ids).delete()
        demo_user_ids = list(demo_students.values_list("user_id", flat=True))
        demo_students.delete()
        User.objects.filter(pk__in=demo_user_ids, username__startswith="demo_hostel_").delete()

    @transaction.atomic
    def handle(self, *args, **opts):
        random.seed(202650)
        if opts["flush"]:
            self._flush_demo_only()

        today = timezone.localdate()
        year = today.year if today.month >= 6 else today.year - 1
        ay = f"{year}-{year + 1}"

        admin_user = (
            User.objects.filter(role=Role.SUPERADMIN).first()
            or User.objects.filter(role=Role.HOSTEL_ADMIN).first()
            or User.objects.filter(is_superuser=True).first()
        )
        accountant = User.objects.filter(role=Role.ACCOUNTANT).first() or admin_user

        # 1. Seed editable AC & Non-AC initial fee chart if not yet populated
        seed_initial_fee_chart(academic_year=ay, user=admin_user)

        if hm.HostelAllocation.objects.filter(is_demo=True, status__in=["allocated", "checked_in"]).count() >= 50:
            self.stdout.write(
                self.style.WARNING("50 isolated DEMO hostel allocations already exist. Use --flush to reset demo records.")
            )
            return

        # Make sure we have a Course + Batch to link demo Student profiles
        batch = cm.Batch.objects.select_related("course").first()
        if not batch:
            dept, _ = cm.Department.objects.get_or_create(code="DEMO-CSE", defaults={"name": "Computer Science & Engineering"})
            course, _ = cm.Course.objects.get_or_create(
                code="DEMO-BTCS", defaults={"name": "B.Tech Computer Science", "department": dept, "duration_semesters": 8}
            )
            batch, _ = cm.Batch.objects.get_or_create(course=course, start_year=year, name="Demo Batch")

        # 2. Create isolated DEMO Boys & Girls Hostels (with AC and Non-AC blocks/rooms)
        demo_bh, _ = hm.Hostel.objects.get_or_create(
            code="DEMO-BH",
            defaults={
                "name": "DEMO Tagore Boys Hostel",
                "hostel_type": hm.Hostel.HostelType.BOYS,
                "address": "Demo Block North Campus",
                "capacity": 60,
                "chief_warden": admin_user,
                "warden": admin_user,
                "curfew_time": time(21, 30),
                "is_demo": True,
                "description": "Isolated DEMO boys hostel for testing AC/Non-AC fees and 50 sample records.",
            },
        )
        demo_gh, _ = hm.Hostel.objects.get_or_create(
            code="DEMO-GH",
            defaults={
                "name": "DEMO Sarojini Girls Hostel",
                "hostel_type": hm.Hostel.HostelType.GIRLS,
                "address": "Demo Block East Campus",
                "capacity": 50,
                "chief_warden": admin_user,
                "warden": admin_user,
                "curfew_time": time(21, 0),
                "is_demo": True,
                "description": "Isolated DEMO girls hostel for testing AC/Non-AC fees and 50 sample records.",
            },
        )

        # Map current active rent per (room_category, room_type) using the exact annual fee schedule
        demo_annual_schedule = {
            ("non_ac", "single"): Decimal("85000.00"),
            ("non_ac", "double"): Decimal("75000.00"),
            ("non_ac", "triple"): Decimal("65000.00"),
            ("non_ac", "four"): Decimal("60000.00"),
            ("ac", "single"): Decimal("110000.00"),
            ("ac", "double"): Decimal("90000.00"),
            ("ac", "triple"): Decimal("80000.00"),
            ("ac", "four"): Decimal("70000.00"),
        }
        cap_map = {"single": 1, "double": 2, "triple": 3, "four": 4}
        for demo_hostel in (demo_bh, demo_gh):
            for (rcat, rtype), annual_amt in demo_annual_schedule.items():
                monthly_amt = (annual_amt / Decimal("12")).quantize(Decimal("0.01"))
                hm.HostelRoomFeeConfig.objects.update_or_create(
                    hostel=demo_hostel,
                    academic_year=ay,
                    room_category=rcat,
                    room_type=rtype,
                    defaults={
                        "monthly_fee": monthly_amt,
                        "mess_fee": Decimal("0.00"),
                        "room_capacity": cap_map[rtype],
                        "security_deposit": Decimal("0.00"),
                        "admission_fee": Decimal("0.00"),
                        "additional_charges": Decimal("0.00"),
                        "annual_discount_percent": Decimal("10.00"),
                        "effective_date": today,
                        "is_active": True,
                        "updated_by": admin_user,
                    },
                )

        def active_rent(rtype, rcat):
            annual_amt = demo_annual_schedule.get((rcat, rtype), Decimal("60000.00"))
            return (annual_amt / Decimal("12")).quantize(Decimal("0.01"))

        def build_demo_rooms(hostel, spec):
            beds_by_key = {}
            for bcode, bname, rcat, rtype, room_nums in spec:
                block, _ = hm.HostelBlock.objects.get_or_create(hostel=hostel, code=bcode, defaults={"name": bname})
                floor, _ = hm.HostelFloor.objects.get_or_create(block=block, floor_number=1, defaults={"label": "First Floor"})
                cap = cap_map[rtype]
                rent = active_rent(rtype, rcat)
                for rnum in room_nums:
                    room, _ = hm.HostelRoom.objects.get_or_create(
                        block=block,
                        room_number=rnum,
                        defaults={
                            "hostel": hostel,
                            "floor": floor,
                            "category": rcat,
                            "room_type": rtype,
                            "capacity": cap,
                            "monthly_rent": rent,
                            "facilities": "Wi-Fi, Study Table, Wardrobe" + (", Split AC" if rcat == "ac" else ", Ceiling Fan"),
                        },
                    )
                    for b_i in range(1, cap + 1):
                        bed, _ = hm.HostelBed.objects.get_or_create(room=room, bed_number=f"B{b_i}")
                        if not bed.is_occupied:
                            beds_by_key.setdefault((rcat, rtype), []).append(bed)
            return beds_by_key

        bh_beds = build_demo_rooms(demo_bh, [
            ("AC-S", "DEMO Boys AC Wing", "ac", "single", ["A101", "A102", "A103"]),
            ("AC-D", "DEMO Boys AC Double", "ac", "double", ["A201", "A202", "A203", "A204"]),
            ("AC-T", "DEMO Boys AC Triple", "ac", "triple", ["A301", "A302"]),
            ("AC-F", "DEMO Boys AC Four", "ac", "four", ["A401", "A402"]),
            ("NA-S", "DEMO Boys Non-AC Wing", "non_ac", "single", ["N101", "N102", "N103"]),
            ("NA-D", "DEMO Boys Non-AC Double", "non_ac", "double", ["N201", "N202", "N203", "N204"]),
            ("NA-T", "DEMO Boys Non-AC Triple", "non_ac", "triple", ["N301", "N302", "N303"]),
            ("NA-F", "DEMO Boys Non-AC Four", "non_ac", "four", ["N401", "N402", "N403"]),
        ])
        gh_beds = build_demo_rooms(demo_gh, [
            ("AC-S", "DEMO Girls AC Wing", "ac", "single", ["GA101", "GA102"]),
            ("AC-D", "DEMO Girls AC Double", "ac", "double", ["GA201", "GA202", "GA203", "GA204"]),
            ("AC-T", "DEMO Girls AC Triple", "ac", "triple", ["GA301", "GA302"]),
            ("AC-F", "DEMO Girls AC Four", "ac", "four", ["GA401", "GA402"]),
            ("NA-S", "DEMO Girls Non-AC Wing", "non_ac", "single", ["GN101", "GN102", "GN103"]),
            ("NA-D", "DEMO Girls Non-AC Double", "non_ac", "double", ["GN201", "GN202", "GN203", "GN204"]),
            ("NA-T", "DEMO Girls Non-AC Triple", "non_ac", "triple", ["GN301", "GN302"]),
            ("NA-F", "DEMO Girls Non-AC Four", "non_ac", "four", ["GN401", "GN402"]),
        ])

        # 3. Build deterministic 50-student allocation & payment scenarios
        slot_cycle = [
            ("ac", "single"), ("non_ac", "single"),
            ("ac", "double"), ("ac", "double"), ("non_ac", "double"), ("non_ac", "double"),
            ("ac", "triple"), ("non_ac", "triple"),
            ("ac", "four"), ("non_ac", "four"),
        ]
        methods = ["upi", "bank_transfer", "cash", "online"]

        all_profiles = [("Male", i, DEMO_BOYS[i]) for i in range(28)] + [
            ("Female", 28 + j, DEMO_GIRLS[j]) for j in range(22)
        ]

        created_count = 0
        for gender, idx, (fn, ln) in all_profiles:
            num = idx + 1
            roll_no = f"DEMO-26-{num:03d}"
            uname = f"demo_hostel_{num:02d}"
            user, u_created = User.objects.get_or_create(
                username=uname,
                defaults={
                    "first_name": f"[DEMO] {fn}",
                    "last_name": ln,
                    "role": Role.STUDENT,
                    "email": f"{uname}@demo.invalid",
                    "phone": f"+91 90000{num:05d}",
                    "is_active": True,
                },
            )
            if u_created:
                user.set_password(DEMO_PASSWORD)
                user.save()

            student, _ = cm.Student.objects.get_or_create(
                roll_no=roll_no,
                defaults={
                    "user": user,
                    "course": batch.course,
                    "batch": batch,
                    "category": "GEN",
                    "date_of_birth": date(2005, ((num - 1) % 12) + 1, ((num - 1) % 27) + 1),
                    "gender": gender,
                    "address": f"DEMO City {num}, India (Sample Record)",
                    "admission_date": date(year, 8, 1),
                },
            )

            if hm.HostelAllocation.objects.filter(student=student, is_demo=True).exists():
                continue

            rcat, rtype = slot_cycle[idx % len(slot_cycle)]
            pool = bh_beds if gender == "Male" else gh_beds
            cand_beds = pool.get((rcat, rtype)) or []
            if not cand_beds:
                for lst in pool.values():
                    if lst:
                        cand_beds = lst
                        break
            bed = cand_beds.pop(0)

            # Mix Annual Advance (18 students) and Monthly (32 students)
            plan = hm.HostelAllocation.PaymentPlan.ANNUAL if (idx % 3 == 0) else hm.HostelAllocation.PaymentPlan.MONTHLY

            # Stagger joining dates so ~10 have overdue due dates (< today) and rest future/current
            if 34 <= idx <= 41:
                # Joined 50 days ago -> first due date 20 days ago -> Overdue!
                join_dt = today - timedelta(days=50)
            elif 42 <= idx <= 49:
                # Recently joined -> due date 10-15 days ahead -> Pending
                join_dt = today - timedelta(days=2)
            else:
                join_dt = today - timedelta(days=15 + (idx % 20))

            alloc = allocate_bed(
                student=student,
                bed_id=bed.pk,
                academic_year=ay,
                user=admin_user,
                check_in_now=True,
                joining_date=join_dt,
                payment_plan=plan,
                generate_first_invoice=True,
                notes=f"DEMO 50-record seed ({rcat.upper()} {rtype}, {plan})",
                is_demo=True,
            )

            hf = hm.HostelFee.objects.filter(allocation=alloc, is_demo=True).first()
            if not hf:
                continue

            # Ensure exact annual rent & 10% annual advance discount from the schedule
            exact_annual_rent = demo_annual_schedule[(rcat, rtype)]
            exact_monthly_rent = (exact_annual_rent / Decimal("12")).quantize(Decimal("0.01"))
            if plan == hm.HostelAllocation.PaymentPlan.ANNUAL:
                hf.room_rent = exact_annual_rent
                hf.annual_discount_amount = (exact_annual_rent * Decimal("0.10")).quantize(Decimal("0.01"))
            else:
                hf.room_rent = exact_monthly_rent
                hf.annual_discount_amount = Decimal("0.00")
            hf.save(update_fields=["room_rent", "annual_discount_amount", "updated_at"])
            hf.ensure_invoice()

            # Backdate due_date for overdue cohort cleanly
            if 34 <= idx <= 41:
                hf.due_date = today - timedelta(days=7 + (idx - 34) * 3)
                hf.save(update_fields=["due_date", "updated_at"])
                hf.ensure_invoice()

            # Apply scholarship / special discounts to selected students
            if idx in (0, 6, 12, 18, 24, 30, 36, 44):
                dr = hm.HostelDiscountRequest.objects.create(
                    student=student,
                    hostel_fee=hf,
                    allocation=alloc,
                    discount_type=(
                        hm.HostelDiscountRequest.DiscountType.SCHOLARSHIP
                        if idx % 2 == 0
                        else hm.HostelDiscountRequest.DiscountType.MERIT
                    ),
                    calc_mode=hm.HostelDiscountRequest.CalcMode.PERCENT,
                    value=Decimal("5.00") if idx % 4 == 0 else Decimal("10.00"),
                    reason="DEMO Academic Merit / Scholarship Waiver",
                    requested_by=admin_user,
                    is_demo=True,
                )
                approve_discount_request(dr, admin_user, approve=True, remarks="Approved in DEMO seed")
                hf.refresh_from_db()
            elif idx in (3, 15, 27):
                # Pending requests awaiting Admin review
                hm.HostelDiscountRequest.objects.create(
                    student=student,
                    hostel_fee=hf,
                    allocation=alloc,
                    discount_type=hm.HostelDiscountRequest.DiscountType.FINANCIAL_AID,
                    calc_mode=hm.HostelDiscountRequest.CalcMode.FLAT,
                    value=Decimal("2500.00"),
                    reason="DEMO Pending Special Discount Request for Admin Testing",
                    requested_by=admin_user,
                    is_demo=True,
                )

            inv = hf.ensure_invoice()

            # Payment behavior across 50 students:
            # 0..21 (22 students): Full Paid
            # 22..33 (12 students): Partially Paid (40%-65%)
            # 34..41 (8 students): Overdue (due_date < today, mostly unpaid; 1 small partial)
            # 42..49 (8 students): Pending (due_date >= today, unpaid)
            if idx <= 21:
                pay_amt = hf.balance
            elif idx <= 33:
                pct = Decimal(str(40 + (idx % 5) * 6)) / Decimal("100")
                pay_amt = (hf.balance * pct).quantize(Decimal("1."))
            elif idx in (34, 35):
                pay_amt = (hf.balance * Decimal("0.25")).quantize(Decimal("1."))
            else:
                pay_amt = Decimal("0")

            if pay_amt > 0 and pay_amt <= hf.balance:
                p = cm.Payment.objects.create(
                    invoice=inv,
                    amount=pay_amt,
                    method=methods[idx % len(methods)],
                    transaction_id=f"DEMO-TXN-{num:03d}",
                    collected_by=accountant,
                )
                p.mark_success(p.transaction_id)
                # Spread paid_at across recent months for month-wise revenue charts
                days_ago = (idx * 7) % 110
                cm.Payment.objects.filter(pk=p.pk).update(paid_at=timezone.now() - timedelta(days=days_ago))

            created_count += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {created_count} isolated DEMO hostel student allocation(s) (DEMO-26-001..050) across AC/Non-AC & Monthly/Annual plans."
            )
        )
