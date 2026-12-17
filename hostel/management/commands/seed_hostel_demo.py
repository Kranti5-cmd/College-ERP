"""
Seed realistic demo data for the Hostel Management module with 100 hostel students.

    python manage.py seed_hostel_demo            # populate hostel data (idempotent)
    python manage.py seed_hostel_demo --flush    # wipe hostel data and recreate
"""
import random
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import Role
from cms import models as cm
from hostel import models as hm
from hostel.services import add_months_clamped

User = get_user_model()
DEMO_PASSWORD = "Gift@2026"

BOYS_FIRST = [
    "Aarav", "Rohit", "Subham", "Ankit", "Rakesh", "Debasish", "Sourav", "Abhishek",
    "Amit", "Biswajit", "Satyajit", "Ashutosh", "Sandeep", "Manas", "Pritam", "Sagar",
    "Bikash", "Om", "Arpit", "Kiran", "Pratyush", "Chinmay", "Subhashis", "Debendra",
    "Smruti", "Nikhil", "Vivek", "Rohan", "Siddharth", "Ayush", "Harsh", "Aditya",
]
GIRLS_FIRST = [
    "Ananya", "Sneha", "Priyanka", "Ipsita", "Smruti", "Pooja", "Lipsa", "Sasmita",
    "Monalisa", "Swati", "Pragyan", "Riya", "Barsha", "Sonali", "Tanuja", "Jyoti",
    "Ritika", "Shreya", "Nandini", "Subhashree", "Ankita", "Madhusmita", "Sradha",
    "Dipti", "Kalyani", "Pallavi", "Aditi", "Megha", "Shruti", "Neha",
]
LAST_NAMES = [
    "Mohanty", "Panda", "Sahoo", "Das", "Mishra", "Behera", "Nayak", "Pradhan",
    "Swain", "Rout", "Patnaik", "Jena", "Dash", "Parida", "Samal", "Biswal",
    "Tripathy", "Rath", "Senapati", "Kar", "Pattnaik", "Bhoi", "Majhi", "Lenka",
]
CITIES = [
    "Cuttack, Odisha", "Puri, Odisha", "Rourkela, Odisha", "Sambalpur, Odisha",
    "Berhampur, Odisha", "Balasore, Odisha", "Bhadrak, Odisha", "Jharsuguda, Odisha",
    "Angul, Odisha", "Jeypore, Odisha", "Dhenkanal, Odisha", "Bhubaneswar, Odisha",
    "Ranchi, Jharkhand", "Visakhapatnam, AP", "Kolkata, WB", "Raipur, CG",
]
BLOOD_GROUPS = ["O+", "A+", "B+", "AB+", "O-", "A-", "B+"]
DIETARY_CHOICES = ["veg", "non_veg", "veg", "non_veg", "jain", "vegan"]


class Command(BaseCommand):
    help = "Seed Hostel Management with 100 student records, rooms, attendance, leaves, visitors, mess, complaints, and fees."

    def add_arguments(self, parser):
        parser.add_argument("--flush", action="store_true", help="Delete existing hostel module data first")

    def _get_or_create_user(self, username, first, last, role, email=None, phone=None):
        u, created = User.objects.get_or_create(
            username=username,
            defaults={
                "first_name": first,
                "last_name": last,
                "role": role,
                "email": email or f"{username}@gift.edu.in",
                "phone": phone or f"+91 9{random.randint(100000000, 999999999)}",
            },
        )
        if created:
            u.set_password(DEMO_PASSWORD)
            u.save()
        return u

    def _flush_hostel_data(self):
        # Delete hostel fees and their linked invoices first
        inv_ids = list(hm.HostelFee.objects.exclude(invoice_id__isnull=True).values_list("invoice_id", flat=True))
        for model in [
            hm.HostelNotice, hm.HostelDisciplinaryRecord, hm.HostelRule,
            hm.HostelFeeReminderSetting, hm.HostelFeeAdjustment, hm.HostelPayment,
            hm.HostelFee, hm.HostelFeeStructure, hm.HostelRoomFeeConfig,
            hm.HostelMaintenance, hm.HostelComplaint,
            hm.HostelMessExpense, hm.HostelMessFeedback, hm.HostelMealAttendance, hm.HostelMessMenu, hm.HostelMess,
            hm.HostelVisitor, hm.HostelOutpass, hm.HostelLeaveRequest, hm.HostelAttendance,
            hm.HostelStaffAttendance, hm.HostelStaff,
            hm.HostelChangeRequest, hm.HostelAllocation, hm.HostelApplication,
            hm.HostelBed, hm.HostelRoom, hm.HostelFloor, hm.HostelBlock, hm.Hostel,
        ]:
            model.objects.all().delete()
        if inv_ids:
            cm.Invoice.objects.filter(pk__in=inv_ids).delete()

    @transaction.atomic
    def handle(self, *args, **opts):
        random.seed(202612)
        if opts["flush"]:
            self._flush_hostel_data()

        if hm.HostelAllocation.objects.filter(status__in=["allocated", "checked_in"]).count() >= 100:
            self.stdout.write(self.style.WARNING("Hostel already has >= 100 active student allocations. Use --flush to reset."))
            return

        today = timezone.localdate()
        now = timezone.now()
        year = today.year if today.month >= 6 else today.year - 1
        ay = f"{year}-{year + 1}"

        # ---------------------------------------------------------------- 1. Hostel Staff Users & Profiles
        hostel_admin = self._get_or_create_user("hostel.admin", "Suresh", "Mohapatra", Role.HOSTEL_ADMIN)
        chief_warden = self._get_or_create_user("chief.warden", "Dr. Bijay", "Patnaik", Role.CHIEF_WARDEN)
        warden_boys = self._get_or_create_user("warden.boys", "Rajendra", "Sahoo", Role.WARDEN)
        warden_girls = self._get_or_create_user("warden.girls", "Madhusmita", "Nayak", Role.WARDEN)
        guard_user = self._get_or_create_user("guard.hostel", "Ramesh", "Behera", Role.SECURITY)
        mess_mgr_user = self._get_or_create_user("mess.manager", "Prakash", "Panda", Role.MESS_MANAGER)
        maint_user = self._get_or_create_user("hostel.maint", "Surya", "Das", Role.MAINTENANCE)
        accountant = User.objects.filter(role=Role.ACCOUNTANT).first() or hostel_admin

        # ---------------------------------------------------------------- 2. Hostels, Blocks, Floors, Rooms, Beds
        boys_hostel, _ = hm.Hostel.objects.get_or_create(
            code="BH01",
            defaults={
                "name": "Mahanadi Boys Hostel",
                "hostel_type": hm.Hostel.HostelType.BOYS,
                "address": "North Campus, GIFT Autonomous, Bhubaneswar",
                "capacity": 70,
                "chief_warden": chief_warden,
                "warden": warden_boys,
                "contact_phone": "+91 674-2910101",
                "contact_email": "boys.hostel@gift.edu.in",
                "curfew_time": time(21, 30),
                "late_return_grace_minutes": 15,
                "description": "Primary boys residential complex with Wi-Fi, study halls, gym, and indoor games.",
            },
        )
        girls_hostel, _ = hm.Hostel.objects.get_or_create(
            code="GH01",
            defaults={
                "name": "Kaveri Girls Hostel",
                "hostel_type": hm.Hostel.HostelType.GIRLS,
                "address": "East Campus, GIFT Autonomous, Bhubaneswar",
                "capacity": 60,
                "chief_warden": chief_warden,
                "warden": warden_girls,
                "contact_phone": "+91 674-2910102",
                "contact_email": "girls.hostel@gift.edu.in",
                "curfew_time": time(21, 0),
                "late_return_grace_minutes": 15,
                "description": "24x7 secured girls hostel with biometric entry, reading room, and medical bay.",
            },
        )

        # Room Fee Configs (effective 120 days ago)
        fee_specs = [
            ("single", Decimal("6500"), 1, Decimal("5000"), Decimal("2000"), Decimal("500")),
            ("double", Decimal("4500"), 2, Decimal("4000"), Decimal("1500"), Decimal("400")),
            ("triple", Decimal("3500"), 3, Decimal("3000"), Decimal("1500"), Decimal("300")),
            ("four", Decimal("2800"), 4, Decimal("2500"), Decimal("1000"), Decimal("250")),
        ]
        eff_date = today - timedelta(days=120)
        for rtype, mfee, cap, sec, adm, addl in fee_specs:
            hm.HostelRoomFeeConfig.objects.get_or_create(
                hostel=None,
                room_type=rtype,
                effective_date=eff_date,
                defaults={
                    "monthly_fee": mfee,
                    "room_capacity": cap,
                    "security_deposit": sec,
                    "admission_fee": adm,
                    "additional_charges": addl,
                    "is_active": True,
                    "updated_by": hostel_admin,
                },
            )
            hm.HostelFeeStructure.objects.get_or_create(
                name=f"Standard {dict(hm.HostelRoom.RoomType.choices)[rtype]} Package",
                academic_year=ay,
                room_type=rtype,
                defaults={
                    "billing_cycle": hm.HostelFeeStructure.BillingCycle.MONTHLY,
                    "admission_fee": adm,
                    "room_rent": mfee,
                    "mess_fee": Decimal("3200"),
                    "security_deposit": sec,
                    "electricity_charges": addl,
                    "maintenance_charges": Decimal("200"),
                    "is_active": True,
                },
            )

        rent_by_type = {r: f for r, f, *_ in fee_specs}
        cap_by_type = {r: c for r, _, c, *_ in fee_specs}

        def build_hostel_layout(hostel, warden, block_specs):
            beds = []
            rooms = []
            for bcode, bname, floors_spec in block_specs:
                block, _ = hm.HostelBlock.objects.get_or_create(
                    hostel=hostel,
                    code=bcode,
                    defaults={"name": bname, "warden": warden},
                )
                for fnum, flabel, room_list in floors_spec:
                    floor, _ = hm.HostelFloor.objects.get_or_create(
                        block=block,
                        floor_number=fnum,
                        defaults={"label": flabel},
                    )
                    for rnum, rtype, rcat in room_list:
                        cap = cap_by_type[rtype]
                        rent = rent_by_type[rtype]
                        if rcat == "ac":
                            rent += Decimal("1000")
                        elif rcat == "deluxe":
                            rent += Decimal("500")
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
                                "facilities": "Wi-Fi, Study Table, Wardrobe, Ceiling Fan" + (", AC" if rcat == "ac" else ""),
                            },
                        )
                        rooms.append(room)
                        for b_idx in range(1, cap + 1):
                            bed, _ = hm.HostelBed.objects.get_or_create(
                                room=room,
                                bed_number=f"B{b_idx}",
                            )
                            beds.append(bed)
            return rooms, beds

        # Boys Hostel: 70 beds (Block A: 40 beds, Block B: 30 beds)
        bh_rooms, bh_beds = build_hostel_layout(
            boys_hostel,
            warden_boys,
            [
                ("A", "North Wing (Block A)", [
                    (0, "Ground Floor", [("G01", "four", "standard"), ("G02", "four", "standard"), ("G03", "triple", "standard"), ("G04", "triple", "standard")]),
                    (1, "First Floor", [("101", "triple", "standard"), ("102", "triple", "deluxe"), ("103", "double", "deluxe"), ("104", "double", "ac"), ("105", "double", "standard"), ("106", "single", "ac")]),
                    (2, "Second Floor", [("201", "triple", "standard"), ("202", "triple", "standard"), ("203", "double", "deluxe"), ("204", "double", "ac"), ("205", "double", "standard"), ("206", "single", "deluxe")]),
                ]),
                ("B", "South Wing (Block B)", [
                    (0, "Ground Floor", [("G01", "four", "standard"), ("G02", "four", "standard"), ("G03", "triple", "standard"), ("G04", "double", "standard")]),
                    (1, "First Floor", [("101", "triple", "deluxe"), ("102", "triple", "standard"), ("103", "triple", "standard"), ("104", "double", "deluxe"), ("105", "double", "ac"), ("106", "double", "standard"), ("107", "single", "ac"), ("108", "single", "deluxe")]),
                ]),
            ],
        )

        # Girls Hostel: 60 beds (Block A: 34 beds, Block B: 26 beds)
        gh_rooms, gh_beds = build_hostel_layout(
            girls_hostel,
            warden_girls,
            [
                ("A", "East Wing (Block A)", [
                    (0, "Ground Floor", [("G01", "triple", "standard"), ("G02", "triple", "standard"), ("G03", "double", "deluxe"), ("G04", "double", "standard")]),
                    (1, "First Floor", [("101", "triple", "deluxe"), ("102", "triple", "standard"), ("103", "double", "ac"), ("104", "double", "deluxe"), ("105", "double", "standard")]),
                    (2, "Second Floor", [("201", "triple", "standard"), ("202", "triple", "deluxe"), ("203", "double", "ac"), ("204", "double", "deluxe"), ("205", "single", "ac"), ("206", "single", "deluxe")]),
                ]),
                ("B", "West Wing (Block B)", [
                    (0, "Ground Floor", [("G01", "four", "standard"), ("G02", "triple", "standard"), ("G03", "double", "deluxe"), ("G04", "double", "standard")]),
                    (1, "First Floor", [("101", "triple", "deluxe"), ("102", "triple", "standard"), ("103", "double", "ac"), ("104", "double", "deluxe"), ("105", "double", "standard"), ("106", "double", "standard"), ("107", "single", "ac")]),
                ]),
            ],
        )

        # ---------------------------------------------------------------- 3. Hostel Staff & Attendance
        staff_specs = [
            ("HST-S001", "Dr. Bijay Patnaik", "chief_warden", boys_hostel, chief_warden, "9437011001", "general", "Mon-Sat · All Hostels Supervision"),
            ("HST-S002", "Rajendra Sahoo", "warden", boys_hostel, warden_boys, "9437011002", "general", "Mon-Sat · Mahanadi Boys Hostel"),
            ("HST-S003", "Madhusmita Nayak", "warden", girls_hostel, warden_girls, "9437011003", "general", "Mon-Sat · Kaveri Girls Hostel"),
            ("HST-S004", "Bibhuti Dash", "assistant_warden", boys_hostel, None, "9437011004", "afternoon", "Mon-Sat · Boys Block B"),
            ("HST-S005", "Sujata Mohanty", "assistant_warden", girls_hostel, None, "9437011005", "afternoon", "Mon-Sat · Girls Block B"),
            ("HST-S006", "Ramesh Behera", "security", boys_hostel, guard_user, "9437011006", "night", "All Days · Boys Main Gate"),
            ("HST-S007", "Manoj Swain", "security", boys_hostel, None, "9437011007", "morning", "All Days · Boys Main Gate"),
            ("HST-S008", "Sunita Parida", "security", girls_hostel, None, "9437011008", "night", "All Days · Girls Main Gate"),
            ("HST-S009", "Prakash Panda", "mess_manager", boys_hostel, mess_mgr_user, "9437011009", "general", "All Days · Central Dining"),
            ("HST-S010", "Kailash Rout", "mess_staff", boys_hostel, None, "9437011010", "morning", "All Days · Kitchen & Serving"),
            ("HST-S011", "Laxmi Jena", "mess_staff", girls_hostel, None, "9437011011", "morning", "All Days · Girls Dining"),
            ("HST-S012", "Surya Das", "maintenance", boys_hostel, maint_user, "9437011012", "general", "Mon-Sat · Electrical & Plumbing"),
            ("HST-S013", "Pabitra Bhoi", "housekeeping", boys_hostel, None, "9437011013", "morning", "Mon-Sat · Block A & B Cleaning"),
            ("HST-S014", "Kanak Majhi", "housekeeping", girls_hostel, None, "9437011014", "morning", "Mon-Sat · Girls Wings Cleaning"),
        ]
        staff_objs = []
        for code, fname, srole, host, usr, phone, shift, sched in staff_specs:
            st, _ = hm.HostelStaff.objects.get_or_create(
                employee_code=code,
                defaults={
                    "user": usr,
                    "full_name": fname,
                    "staff_role": srole,
                    "hostel": host,
                    "phone": phone,
                    "email": f"{code.lower()}@gift.edu.in",
                    "shift": shift,
                    "duty_schedule": sched,
                    "joining_date": today - timedelta(days=random.randint(180, 900)),
                },
            )
            staff_objs.append(st)
            for back in range(0, 7):
                d = today - timedelta(days=back)
                hm.HostelStaffAttendance.objects.get_or_create(
                    staff=st,
                    date=d,
                    defaults={
                        "status": random.choice(["P"] * 9 + ["L"]),
                        "check_in": time(8, random.randint(45, 59)),
                        "check_out": time(17, random.randint(0, 20)),
                    },
                )

        # ---------------------------------------------------------------- 4. Ensure 100 Students Exist (and default batches if DB is fresh)
        if not cm.Batch.objects.exists():
            default_programs = [
                ("Computer Science & Engineering", "CSE", "B.Tech in Computer Science & Engineering", "BTCSE", "UG", 4, 8, 180, 1),
                ("Electronics & Communication Engineering", "ECE", "B.Tech in Electronics & Communication", "BTECE", "UG", 4, 8, 120, 3),
                ("Mechanical Engineering", "ME", "B.Tech in Mechanical Engineering", "BTME", "UG", 4, 8, 120, 3),
                ("Business Administration", "MBA", "Master of Business Administration", "MBA", "PG", 2, 4, 120, 1),
                ("Computer Applications", "MCA", "Master of Computer Applications", "MCA", "PG", 2, 4, 60, 1),
            ]
            for dname, dcode, cname, ccode, level, yrs, sems, seats, sem in default_programs:
                dept, _ = cm.Department.objects.get_or_create(code=dcode, defaults={"name": dname})
                course, _ = cm.Course.objects.get_or_create(
                    code=ccode,
                    defaults={
                        "name": cname, "department": dept, "level": level,
                        "duration_years": yrs, "total_semesters": sems, "seats": seats,
                    },
                )
                cm.Batch.objects.get_or_create(
                    course=course, start_year=year - (sem // 2), section="A",
                    defaults={"academic_year": ay, "current_semester": sem},
                )

        batches = list(cm.Batch.objects.select_related("course").all())
        existing_students = list(cm.Student.objects.select_related("user", "course", "batch").order_by("id"))
        students_pool = list(existing_students)

        # Ensure at least 55 Male and 45 Female students exist (100 hostel students total)
        current_male = sum(1 for s in students_pool if (s.gender or "").strip().lower() == "male")
        current_female = sum(1 for s in students_pool if (s.gender or "").strip().lower() == "female")
        needed_male = max(0, 55 - current_male)
        needed_female = max(0, 45 - current_female)

        genders_to_create = ["Male"] * needed_male + ["Female"] * needed_female
        random.shuffle(genders_to_create)

        next_idx = len(students_pool) + 1
        for g in genders_to_create:
            fn = random.choice(BOYS_FIRST if g == "Male" else GIRLS_FIRST)
            ln = random.choice(LAST_NAMES)
            uname = f"stu{next_idx:03d}"
            while User.objects.filter(username=uname).exists():
                next_idx += 1
                uname = f"stu{next_idx:03d}"
            u = self._get_or_create_user(uname, fn, ln, Role.STUDENT)
            b = batches[next_idx % len(batches)]
            s = cm.Student.objects.create(
                user=u,
                course=b.course,
                batch=b,
                category=random.choice(["GEN", "GEN", "GEN", "OBC", "SC", "ST", "EWS"]),
                date_of_birth=date(2005 - (b.current_semester // 2), random.randint(1, 12), random.randint(1, 28)),
                gender=g,
                address=random.choice(CITIES),
                admission_date=date(b.start_year, 8, 1),
            )
            students_pool.append(s)
            next_idx += 1

        # Pick 100 students (up to 55 Male, 45 Female)
        male_students = [s for s in students_pool if (s.gender or "").strip().lower() == "male"][:55]
        female_students = [s for s in students_pool if (s.gender or "").strip().lower() == "female"][:45]
        hostel_students = male_students + female_students

        # ---------------------------------------------------------------- 5. Applications + Allocations + Monthly Fees for 100 Students
        avail_bh_beds = [b for b in bh_beds if not b.is_occupied and b.status == hm.HostelBed.Status.AVAILABLE]
        avail_gh_beds = [b for b in gh_beds if not b.is_occupied and b.status == hm.HostelBed.Status.AVAILABLE]
        bh_idx = 0
        gh_idx = 0

        allocations = []
        fee_cfg_map = {
            cfg.room_type: cfg
            for cfg in hm.HostelRoomFeeConfig.objects.filter(hostel__isnull=True, is_active=True)
        }

        for idx, stu in enumerate(hostel_students):
            is_female = (stu.gender or "").strip().lower() == "female"
            if is_female:
                bed = avail_gh_beds[gh_idx]
                gh_idx += 1
                hostel = girls_hostel
                reviewer = warden_girls
            else:
                bed = avail_bh_beds[bh_idx]
                bh_idx += 1
                hostel = boys_hostel
                reviewer = warden_boys

            room = bed.room
            existing_alloc = hm.HostelAllocation.objects.filter(
                student=stu, status__in=["allocated", "checked_in"]
            ).first()
            if existing_alloc:
                allocations.append(existing_alloc)
                continue

            join_dt = today - timedelta(days=random.randint(45, 85))
            parent_first = random.choice(BOYS_FIRST)
            parent_name = f"{parent_first} {stu.user.last_name or random.choice(LAST_NAMES)}"
            parent_phone = f"+91 9{random.randint(100000000, 999999999)}"
            emerg_phone = f"+91 8{random.randint(100000000, 999999999)}"
            diet = random.choice(DIETARY_CHOICES)

            app = hm.HostelApplication.objects.create(
                student=stu,
                academic_year=ay,
                preferred_hostel=hostel,
                preferred_room_type=room.room_type,
                parent_name=parent_name,
                parent_phone=parent_phone,
                emergency_contact_name=f"{random.choice(GIRLS_FIRST)} {stu.user.last_name or 'Mohanty'}",
                emergency_contact_phone=emerg_phone,
                emergency_relationship=random.choice(["Mother", "Father", "Uncle", "Guardian"]),
                blood_group=random.choice(BLOOD_GROUPS),
                medical_info=random.choice(["None", "None", "None", "Mild dust allergy", "Requires spectacles"]),
                dietary_preference=diet,
                student_verified=True,
                fee_verified=True,
                status=hm.HostelApplication.Status.ALLOCATED,
                remarks="Verified and allotted room as per availability.",
                reviewed_by=reviewer,
                reviewed_at=now - timedelta(days=random.randint(46, 90)),
            )

            cfg = fee_cfg_map.get(room.room_type)
            monthly_fee = cfg.monthly_fee if cfg else room.monthly_rent
            sec_dep = cfg.security_deposit if cfg else Decimal("3000")
            adm_fee = cfg.admission_fee if cfg else Decimal("1500")
            addl_chg = cfg.additional_charges if cfg else Decimal("300")
            is_checked_in = (idx % 12) != 0  # ~92 checked_in, ~8 allocated

            alloc = hm.HostelAllocation.objects.create(
                student=stu,
                application=app,
                hostel=hostel,
                room=room,
                bed=bed,
                academic_year=ay,
                allocation_type=hm.HostelAllocation.AllocationType.NEW,
                status=hm.HostelAllocation.Status.CHECKED_IN if is_checked_in else hm.HostelAllocation.Status.ALLOCATED,
                allocated_date=join_dt,
                joining_date=join_dt,
                first_billing_date=join_dt,
                billing_day=join_dt.day,
                next_due_date=add_months_clamped(today.replace(day=min(join_dt.day, 28)), 1, join_dt.day),
                check_in_at=(now - timedelta(days=random.randint(40, 80))) if is_checked_in else None,
                monthly_rent=monthly_fee,
                monthly_fee=monthly_fee,
                locked_security_deposit=sec_dep,
                locked_admission_fee=adm_fee,
                locked_additional_charges=addl_chg,
                allocated_by=hostel_admin,
                notes=f"Allotted {room.get_room_type_display()} ({room.get_category_display()})",
            )
            bed.is_occupied = True
            bed.status = hm.HostelBed.Status.OCCUPIED
            bed.save()
            room.sync_status()
            allocations.append(alloc)

            # Create 3 monthly fee invoices (2 months ago, last month, current month)
            for m_offset in (2, 1, 0):
                b_month = add_months_clamped(today.replace(day=1), -m_offset, 1)
                if hm.HostelFee.objects.filter(
                    student=stu, billing_month=b_month, fee_category=hm.HostelFee.FeeCategory.MONTHLY
                ).exists():
                    continue
                due_dt = b_month + timedelta(days=9)
                is_first_bill = m_offset == 2
                hf = hm.HostelFee.objects.create(
                    student=stu,
                    allocation=alloc,
                    academic_year=ay,
                    billing_label=f"{b_month:%b %Y} Monthly Hostel Fee",
                    billing_month=b_month,
                    period_start=b_month,
                    period_end=add_months_clamped(b_month, 1, 1) - timedelta(days=1),
                    fee_category=hm.HostelFee.FeeCategory.MONTHLY,
                    admission_fee=adm_fee if is_first_bill else Decimal("0"),
                    room_rent=monthly_fee,
                    mess_fee=Decimal("3200"),
                    security_deposit=sec_dep if is_first_bill else Decimal("0"),
                    other_charges=addl_chg,
                    concession=Decimal("500") if idx % 10 == 0 else Decimal("0"),
                    due_date=due_dt,
                    notes=f"Monthly billing for {room.room_code}",
                    created_by=accountant,
                )
                inv = hf.ensure_invoice()
                # Older months paid for almost everyone; current month paid for ~65%
                should_pay = (m_offset > 0) or (idx % 3 != 0)
                if should_pay:
                    partial = (m_offset == 0 and idx % 7 == 0)
                    pay_amt = (inv.net / 2).quantize(Decimal("1")) if partial else inv.net
                    p = cm.Payment.objects.create(
                        invoice=inv,
                        amount=pay_amt,
                        method=random.choice(["online", "online", "upi", "neft", "cash"]),
                        collected_by=accountant,
                        paid_by=stu.user,
                    )
                    p.mark_success(f"HSTTXN{p.pk:07d}")
                    paid_dt = timezone.make_aware(
                        datetime.combine(min(due_dt, today), time(random.randint(9, 18), random.randint(0, 59)))
                    )
                    p.paid_at = paid_dt
                    p.save(update_fields=["paid_at"])

        # ---------------------------------------------------------------- 6. Hostel Attendance (last 14 days for 100 students)
        if not hm.HostelAttendance.objects.exists():
            att_batch = []
            for back in range(13, -1, -1):
                d = today - timedelta(days=back)
                for i, alloc in enumerate(allocations):
                    if alloc.status != hm.HostelAllocation.Status.CHECKED_IN:
                        continue
                    r = random.random()
                    if r < 0.87:
                        st = hm.HostelAttendance.Status.PRESENT
                        late = False
                        cin = time(21, random.randint(0, 25))
                    elif r < 0.93:
                        st = hm.HostelAttendance.Status.LATE
                        late = True
                        cin = time(21, random.randint(46, 59))
                    elif r < 0.97:
                        st = hm.HostelAttendance.Status.ON_LEAVE
                        late = False
                        cin = None
                    else:
                        st = hm.HostelAttendance.Status.ABSENT
                        late = False
                        cin = None
                    att_batch.append(
                        hm.HostelAttendance(
                            student=alloc.student,
                            allocation=alloc,
                            hostel=alloc.hostel,
                            date=d,
                            session_type=hm.HostelAttendance.SessionType.NIGHT,
                            status=st,
                            method=random.choice(["manual", "biometric", "rfid"]),
                            check_in_time=cin,
                            is_late_entry=late,
                            late_reason="Library / Lab work" if late else "",
                            marked_by=warden_boys if alloc.hostel_id == boys_hostel.id else warden_girls,
                            verified_by_warden=back > 0,
                        )
                    )
            hm.HostelAttendance.objects.bulk_create(att_batch, batch_size=500)

        # ---------------------------------------------------------------- 7. Leave Requests & Outpasses
        if not hm.HostelLeaveRequest.objects.exists():
            leave_statuses = [
                ("pending", 5), ("approved", 5), ("out", 4),
                ("returned", 8), ("late_return", 2), ("rejected", 2),
            ]
            l_idx = 0
            for l_status, count in leave_statuses:
                for _ in range(count):
                    alloc = allocations[(l_idx * 4) % len(allocations)]
                    l_idx += 1
                    reviewer = warden_boys if alloc.hostel_id == boys_hostel.id else warden_girls
                    f_dt = now + timedelta(days=random.randint(1, 3)) if l_status in ("pending", "approved") else now - timedelta(days=random.randint(1, 12))
                    t_dt = f_dt + timedelta(days=random.randint(1, 4))
                    lv = hm.HostelLeaveRequest.objects.create(
                        student=alloc.student,
                        allocation=alloc,
                        hostel=alloc.hostel,
                        leave_type=random.choice(["home", "weekend", "medical", "personal", "official"]),
                        from_date=f_dt,
                        to_date=t_dt,
                        reason=random.choice(["Family function", "Weekend home visit", "Medical checkup", "Hackathon participation", "Personal work"]),
                        destination=random.choice(CITIES),
                        parent_contact=f"+91 9{random.randint(100000000, 999999999)}",
                        status=l_status,
                        reviewed_by=None if l_status == "pending" else reviewer,
                        reviewed_at=None if l_status == "pending" else now - timedelta(days=1),
                        warden_remarks="Parent verified over phone." if l_status != "pending" else "",
                    )
                    op_status_map = {
                        "pending": "pending",
                        "approved": "approved",
                        "out": "exited",
                        "returned": "returned",
                        "late_return": "overdue",
                        "rejected": "rejected",
                    }
                    hm.HostelOutpass.objects.create(
                        leave_request=lv,
                        student=alloc.student,
                        hostel=alloc.hostel,
                        pass_type=hm.HostelOutpass.PassType.LEAVE,
                        destination=lv.destination,
                        reason=lv.reason,
                        expected_exit_at=f_dt,
                        expected_return_at=t_dt,
                        status=op_status_map[l_status],
                        approved_by=None if l_status == "pending" else reviewer,
                        exit_verified_by=guard_user if l_status in ("out", "returned", "late_return") else None,
                        actual_exit_at=f_dt if l_status in ("out", "returned", "late_return") else None,
                        return_verified_by=guard_user if l_status in ("returned", "late_return") else None,
                        actual_return_at=(t_dt + timedelta(minutes=45)) if l_status == "late_return" else (t_dt if l_status == "returned" else None),
                        is_late_return=(l_status == "late_return"),
                        late_minutes=45 if l_status == "late_return" else 0,
                    )
            # Also add 10 Day/Market Outpasses
            for d_idx in range(10):
                alloc = allocations[(d_idx * 9 + 3) % len(allocations)]
                st = random.choice(["pending", "approved", "exited", "returned"])
                ex_dt = now - timedelta(hours=3) if st in ("exited", "returned") else now + timedelta(hours=2)
                ret_dt = ex_dt + timedelta(hours=4)
                hm.HostelOutpass.objects.create(
                    student=alloc.student,
                    hostel=alloc.hostel,
                    pass_type=hm.HostelOutpass.PassType.DAY,
                    destination=random.choice(["Patia Market", "Esplanade Mall", "KIIT Square", "Railway Station", "City Hospital"]),
                    reason=random.choice(["Books & stationery", "Bank work", "Dental checkup", "Shopping"]),
                    expected_exit_at=ex_dt,
                    expected_return_at=ret_dt,
                    status=st,
                    approved_by=warden_boys if (st != "pending" and alloc.hostel_id == boys_hostel.id) else (warden_girls if st != "pending" else None),
                    exit_verified_by=guard_user if st in ("exited", "returned") else None,
                    actual_exit_at=ex_dt if st in ("exited", "returned") else None,
                    return_verified_by=guard_user if st == "returned" else None,
                    actual_return_at=ret_dt if st == "returned" else None,
                )

        # ---------------------------------------------------------------- 8. Visitors
        if not hm.HostelVisitor.objects.exists():
            vis_statuses = ["checked_in"] * 5 + ["checked_out"] * 12 + ["approved"] * 4 + ["pending"] * 3 + ["rejected"] * 1
            for v_idx, v_st in enumerate(vis_statuses):
                alloc = allocations[(v_idx * 3 + 1) % len(allocations)]
                v_fn = random.choice(BOYS_FIRST + GIRLS_FIRST)
                v_ln = alloc.student.user.last_name or random.choice(LAST_NAMES)
                reviewer = warden_boys if alloc.hostel_id == boys_hostel.id else warden_girls
                ent = now - timedelta(hours=random.randint(1, 3)) if v_st in ("checked_in", "checked_out") else None
                ext = (ent + timedelta(hours=1)) if v_st == "checked_out" else None
                hm.HostelVisitor.objects.create(
                    hostel=alloc.hostel,
                    student=alloc.student,
                    visitor_name=f"{v_fn} {v_ln}",
                    mobile=f"+91 9{random.randint(100000000, 999999999)}",
                    id_type=random.choice(["aadhaar", "dl", "pan", "voter_id"]),
                    id_number=f"XXXX-XXXX-{random.randint(1000, 9999)}",
                    id_verified=v_st in ("checked_in", "checked_out", "approved"),
                    relationship=random.choice(["Father", "Mother", "Brother", "Sister", "Uncle", "Local Guardian"]),
                    purpose=random.choice(["Dropping luggage", "Family visit", "Delivering medicines", "Parent meeting"]),
                    is_authorized=v_st != "rejected",
                    approval_status=v_st,
                    approved_by=None if v_st == "pending" else reviewer,
                    security_verified_by=guard_user if v_st in ("checked_in", "checked_out") else None,
                    entry_at=ent,
                    exit_at=ext,
                )

        # ---------------------------------------------------------------- 9. Mess Management (Messes, Weekly Menus, Meal Attendance, Feedback, Expenses)
        boys_mess, _ = hm.HostelMess.objects.get_or_create(
            code="MESS-B1",
            defaults={"name": "Mahanadi Central Dining", "hostel": boys_hostel, "manager": mess_mgr_user, "monthly_fee": Decimal("3200"), "capacity": 250},
        )
        girls_mess, _ = hm.HostelMess.objects.get_or_create(
            code="MESS-G1",
            defaults={"name": "Kaveri Dining Hall", "hostel": girls_hostel, "manager": mess_mgr_user, "monthly_fee": Decimal("3200"), "capacity": 200},
        )
        weekly_menu = [
            ("Idli, Sambar, Chutney, Tea/Milk", "Rice, Dal Tadka, Aloo Gobi, Curd, Salad", "Samosa & Masala Tea", "Roti, Rice, Paneer Butter Masala, Dal"),
            ("Poha, Boiled Egg/Banana, Coffee", "Rice, Dalma, Bhindi Fry, Papad, Curd", "Veg Cutlet & Tea", "Roti, Jeera Rice, Rajma Masala, Mix Veg"),
            ("Aloo Paratha, Curd, Pickle, Tea", "Rice, Dal, Chicken Curry / Paneer Masala, Salad", "Biscuits & Hot Milk/Coffee", "Roti, Rice, Chana Masala, Aloo Jeera"),
            ("Upma, Ghuguni, Tea/Milk", "Rice, Dal Fry, Baingan Bharta, Curd", "Veg Sandwich & Tea", "Roti, Pulao, Egg Curry / Malai Kofta"),
            ("Masala Dosa, Sambar, Chutney, Coffee", "Rice, Dal, Fish Curry / Kadai Paneer, Salad", "Pakora & Ginger Tea", "Roti, Rice, Dal Makhani, Cabbage Peas"),
            ("Puri, Aloo Sabji, Halwa, Tea", "Khichdi, Beguni, Papad, Curd, Pickle", "Bhel Puri & Lemonade", "Roti, Fried Rice, Veg Manchurian, Soup"),
            ("Chole Bhature, Lassi/Tea", "Special Veg Biryani / Chicken Biryani, Raita", "Cake Slice & Coffee", "Roti, Rice, Dal, Mix Veg, Gulab Jamun"),
        ]
        for mess in (boys_mess, girls_mess):
            for day_idx, (brk, lun, snk, din) in enumerate(weekly_menu):
                hm.HostelMessMenu.objects.get_or_create(
                    mess=mess,
                    is_weekly_template=True,
                    day_of_week=day_idx,
                    defaults={"breakfast": brk, "lunch": lun, "evening_snacks": snk, "dinner": din, "updated_by": mess_mgr_user},
                )
        if not hm.HostelMealAttendance.objects.exists():
            meal_recs = []
            for back in range(3):
                d = today - timedelta(days=back)
                for alloc in allocations:
                    mess = boys_mess if alloc.hostel_id == boys_hostel.id else girls_mess
                    pref = alloc.application.dietary_preference if alloc.application else "veg"
                    for mtype in ("breakfast", "lunch", "dinner"):
                        meal_recs.append(
                            hm.HostelMealAttendance(
                                mess=mess,
                                student=alloc.student,
                                date=d,
                                meal_type=mtype,
                                food_preference=pref,
                                attended=random.random() < 0.88,
                                marked_by=mess_mgr_user,
                            )
                        )
            hm.HostelMealAttendance.objects.bulk_create(meal_recs, batch_size=500)
            for f_idx in range(18):
                alloc = allocations[(f_idx * 5) % len(allocations)]
                mess = boys_mess if alloc.hostel_id == boys_hostel.id else girls_mess
                hm.HostelMessFeedback.objects.create(
                    mess=mess,
                    student=alloc.student,
                    date=today - timedelta(days=random.randint(0, 6)),
                    meal_type=random.choice(["breakfast", "lunch", "dinner"]),
                    rating=random.choice([3, 4, 4, 5, 5]),
                    comment=random.choice(["Good quality and hygienic.", "Lunch was tasty today.", "Could improve evening snacks variety.", "Clean dining hall and prompt service."]),
                )
            for e_idx, (cat, desc, amt) in enumerate([
                ("groceries", "Rice, Atta & Pulses Monthly Stock", Decimal("48500")),
                ("vegetables", "Fresh Vegetables & Fruits Weekly Supply", Decimal("16200")),
                ("dairy", "Milk, Curd & Paneer Weekly Supply", Decimal("12400")),
                ("fuel", "Commercial LPG Cylinders (12 Nos)", Decimal("21600")),
                ("utilities", "Kitchen Deep Cleaning & Gas Servicing", Decimal("4500")),
            ]):
                for mess in (boys_mess, girls_mess):
                    hm.HostelMessExpense.objects.create(
                        mess=mess,
                        date=today - timedelta(days=e_idx * 3 + 1),
                        category=cat,
                        description=desc,
                        amount=amt if mess == boys_mess else (amt * Decimal("0.85")).quantize(Decimal("1")),
                        bill_no=f"BILL-{mess.code}-{e_idx + 101}",
                        recorded_by=mess_mgr_user,
                    )

        # ---------------------------------------------------------------- 10. Complaints & Maintenance
        if not hm.HostelComplaint.objects.exists():
            maint_staff = hm.HostelStaff.objects.filter(staff_role="maintenance").first()
            comp_specs = [
                ("electrical", "high", "Ceiling fan regulator not working", "resolved"),
                ("plumbing", "urgent", "Washroom tap leaking continuously", "in_progress"),
                ("wifi", "medium", "Weak Wi-Fi signal in 2nd floor corridor", "assigned"),
                ("cleaning", "medium", "Corridor floor requires deep mopping", "closed"),
                ("furniture", "low", "Study chair hinge loose", "submitted"),
                ("water_supply", "high", "Water cooler on 1st floor needs servicing", "under_review"),
                ("electrical", "medium", "Tube light flickering in room", "resolved"),
                ("mess", "medium", "Dining water filter pressure low", "in_progress"),
                ("washroom", "high", "Exhaust fan not turning on", "assigned"),
                ("room_maintenance", "low", "Window latch misaligned", "submitted"),
                ("wifi", "high", "Frequent Wi-Fi disconnect at night", "under_review"),
                ("plumbing", "medium", "Sink drain partially clogged", "resolved"),
                ("electrical", "urgent", "Power socket sparking near study desk", "in_progress"),
                ("cleaning", "low", "Balcony drain cleaning needed", "closed"),
                ("furniture", "medium", "Wardrobe lock replacement needed", "assigned"),
                ("security", "medium", "Corridor motion sensor light faulty", "resolved"),
                ("water_supply", "medium", "Hot water geyser thermostat check", "submitted"),
                ("room_maintenance", "low", "Curtain rod loose", "closed"),
            ]
            for c_idx, (cat, prio, subj, st) in enumerate(comp_specs):
                alloc = allocations[(c_idx * 5 + 2) % len(allocations)]
                reviewer = warden_boys if alloc.hostel_id == boys_hostel.id else warden_girls
                cmp = hm.HostelComplaint.objects.create(
                    student=alloc.student,
                    hostel=alloc.hostel,
                    room=alloc.room,
                    category=cat,
                    priority=prio,
                    subject=subj,
                    description=f"Reported by {alloc.student.user.display_name} ({alloc.room.room_code}): {subj}.",
                    status=st,
                    reviewed_by=None if st == "submitted" else reviewer,
                    assigned_to=maint_staff if st in ("assigned", "in_progress", "resolved", "closed") else None,
                    deadline=today + timedelta(days=3),
                    resolution_notes="Completed and tested." if st in ("resolved", "closed") else "",
                    resolved_at=now - timedelta(days=1) if st in ("resolved", "closed") else None,
                    student_rating=random.choice([4, 5]) if st in ("resolved", "closed") else None,
                )
                if st in ("assigned", "in_progress", "resolved", "closed"):
                    m_st = "completed" if st in ("resolved", "closed") else ("in_progress" if st == "in_progress" else "scheduled")
                    hm.HostelMaintenance.objects.create(
                        complaint=cmp,
                        hostel=alloc.hostel,
                        room=alloc.room,
                        title=subj,
                        category=cat,
                        assigned_staff=maint_staff,
                        scheduled_date=today - timedelta(days=1) if m_st == "completed" else today,
                        deadline=today + timedelta(days=2),
                        completed_at=now - timedelta(hours=6) if m_st == "completed" else None,
                        status=m_st,
                        estimated_cost=Decimal(random.choice([300, 500, 800, 1200])),
                        actual_cost=Decimal(random.choice([250, 450, 750])) if m_st == "completed" else Decimal("0"),
                    )

        # ---------------------------------------------------------------- 11. Hostel Rules & Notices
        if not hm.HostelRule.objects.exists():
            rules = [
                ("entry_exit", "Night Curfew & Gate Closing", "All residents must return to their hostel before curfew (21:30 Boys / 21:00 Girls).", "21:30 / 21:00", "Parent alert + Written warning"),
                ("attendance", "Mandatory Night Roll Call", "Biometric / warden night roll call is mandatory between 21:30 and 22:15.", "85% monthly attendance", "Attendance shortage notice"),
                ("leave", "Prior Outpass for Leave", "Students leaving campus overnight must obtain an approved leave outpass before exit.", "24h prior notice", "Gate exit denied"),
                ("visitor", "Visitor Timings & ID Verification", "Visitors are permitted in the common lounge only with valid Govt ID verification.", "09:00 – 18:00", "Entry restricted"),
                ("mess", "Dining Hall Timings & No Food Wastage", "Meals are served strictly during scheduled hours; wasting food is discouraged.", "Scheduled meal hours", "Advisory warning"),
                ("safety", "Electrical Appliances Policy", "High-wattage heating coils, irons without auto-cutoff, and hot plates are prohibited.", "Max 500W appliances", "Confiscation + ₹500 fine"),
            ]
            for order, (cat, title, desc, lim, pen) in enumerate(rules, start=1):
                hm.HostelRule.objects.create(
                    category=cat, title=title, description=desc, timing_or_limit=lim,
                    default_penalty=pen, display_order=order, status=hm.HostelRule.Status.PUBLISHED,
                    approved_by=chief_warden, published_at=now,
                )

        if not hm.HostelNotice.objects.exists():
            hm.HostelNotice.objects.create(
                title="Hostel Fee Due Reminder for Current Month",
                category=hm.HostelNotice.Category.FEE_REMINDER,
                body="Residents with pending monthly hostel fee invoices are requested to clear dues before the due date via the student portal.",
                is_emergency=False, is_published=True, created_by=hostel_admin,
            )
            hm.HostelNotice.objects.create(
                title="Biometric Night Roll Call Timing Update",
                category=hm.HostelNotice.Category.RULE_UPDATE,
                body="Night roll call will be recorded daily between 21:30 and 22:15 across Mahanadi Boys Hostel and Kaveri Girls Hostel.",
                is_emergency=False, is_published=True, created_by=chief_warden,
            )
            hm.HostelNotice.objects.create(
                title="Scheduled Overhead Tank Cleaning (Sunday 10:00–13:00)",
                category=hm.HostelNotice.Category.MAINTENANCE,
                body="Water supply in Block A will be paused briefly on Sunday morning for tank sanitization. Please store water in advance.",
                is_emergency=True, is_published=True, created_by=warden_boys,
            )

        self.stdout.write(self.style.SUCCESS(
            f"Hostel demo ready: {hm.Hostel.objects.count()} hostels, "
            f"{hm.HostelRoom.objects.count()} rooms, {hm.HostelBed.objects.count()} beds, "
            f"{hm.HostelAllocation.objects.filter(status__in=['allocated', 'checked_in']).count()} allocated students, "
            f"{hm.HostelAttendance.objects.count()} attendance records, "
            f"{hm.HostelFee.objects.count()} fee invoices."
        ))
