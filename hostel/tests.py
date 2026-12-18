"""
End-to-end workflow & RBAC tests for the Hostel Management Module (requirements §20).
"""
import io
import zipfile
from datetime import date, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditLog, Notification, Role
from cms import models as cm
from hostel import models as hm
from hostel.services import allocate_bed

User = get_user_model()
PWD = "Hostel@2026x"


def mk_user(username, role, dept=None):
    return User.objects.create_user(
        username=username,
        password=PWD,
        role=role,
        department=dept,
        email=f"{username}@ncet.test",
        first_name=username.title(),
        phone="9876543210",
    )


@override_settings(ALLOWED_HOSTS=["*"], MEDIA_ROOT="test_media")
class HostelWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.dept = cm.Department.objects.create(name="Computer Science", code="CSE")
        cls.course = cm.Course.objects.create(name="B.Tech CSE", code="BTCSE", department=cls.dept)
        cls.batch = cm.Batch.objects.create(course=cls.course, academic_year="2026-2027", start_year=2026, current_semester=1)

        cls.hostel_admin = mk_user("hadmin", Role.HOSTEL_ADMIN)
        cls.chief_warden = mk_user("cwarden", Role.CHIEF_WARDEN)
        cls.warden_a = mk_user("wardena", Role.WARDEN)
        cls.warden_b = mk_user("wardenb", Role.WARDEN)
        cls.security = mk_user("guard1", Role.SECURITY)
        cls.mess_mgr = mk_user("messmgr", Role.MESS_MANAGER)
        cls.accountant = mk_user("hacct", Role.ACCOUNTANT)
        cls.maint_user = mk_user("maint1", Role.MAINTENANCE)

        cls.parent1 = mk_user("parent1", Role.PARENT)
        cls.parent2 = mk_user("parent2", Role.PARENT)

        u1 = mk_user("hstu1", Role.STUDENT)
        u2 = mk_user("hstu2", Role.STUDENT)
        u3 = mk_user("hstu3", Role.STUDENT)
        cls.stu1 = cm.Student.objects.create(user=u1, course=cls.course, batch=cls.batch, gender="Male", parent=cls.parent1)
        cls.stu2 = cm.Student.objects.create(user=u2, course=cls.course, batch=cls.batch, gender="Male", parent=cls.parent2)
        cls.stu3 = cm.Student.objects.create(user=u3, course=cls.course, batch=cls.batch, gender="Female")

    def login(self, user):
        self.client.force_login(user)

    def _setup_hostel_hierarchy(self):
        self.login(self.hostel_admin)
        # 1. Create hostel
        r = self.client.post(reverse("hostel:hostel_add"), {
            "code": "BH01",
            "name": "Kaveri Boys Hostel",
            "hostel_type": "boys",
            "capacity": 4,
            "chief_warden": self.chief_warden.pk,
            "warden": self.warden_a.pk,
            "contact_phone": "9000000010",
            "contact_email": "bh01@ncet.test",
            "curfew_time": "21:30",
            "late_return_grace_minutes": 15,
            "is_active": True,
        })
        hostel = hm.Hostel.objects.get(code="BH01")
        self.assertRedirects(r, reverse("hostel:hostel_detail", args=[hostel.pk]))

        # 2. Create block & floor
        self.client.post(reverse("hostel:block_add"), {
            "hostel": hostel.pk, "code": "A", "name": "Block A", "warden": self.warden_a.pk, "is_active": True,
        })
        block = hm.HostelBlock.objects.get(hostel=hostel, code="A")
        self.client.post(reverse("hostel:floor_add"), {"block": block.pk, "floor_number": 1, "label": "First Floor", "is_active": True})
        floor = hm.HostelFloor.objects.get(block=block, floor_number=1)

        # 3. Create room with auto-created beds (capacity 2)
        self.client.post(reverse("hostel:room_add"), {
            "floor": floor.pk, "room_number": "101", "category": "standard", "room_type": "double",
            "capacity": 2, "monthly_rent": "4500.00", "facilities": "Wi-Fi, Desk", "status": "available",
            "auto_create_beds": True,
        })
        room = hm.HostelRoom.objects.get(block=block, room_number="101")
        self.assertEqual(room.beds.count(), 2)

        # Prevent creating a 3rd bed beyond room capacity=2
        extra_bed = hm.HostelBed(room=room, bed_number="B3")
        with self.assertRaises(ValidationError):
            extra_bed.full_clean()

        return hostel, block, floor, room

    def test_1_to_7_masters_application_and_atomic_allocation(self):
        hostel, _, _, room = self._setup_hostel_hierarchy()
        bed1, bed2 = list(room.beds.order_by("bed_number"))

        # 4. Student submits hostel application
        self.login(self.stu1.user)
        r = self.client.post(reverse("hostel:apply"), {
            "academic_year": "2026-2027",
            "preferred_hostel": hostel.pk,
            "preferred_room_type": "double",
            "parent_name": "Father One",
            "parent_phone": "9888888881",
            "emergency_contact_name": "Uncle One",
            "emergency_contact_phone": "9888888882",
            "emergency_relationship": "Uncle",
            "blood_group": "O+",
            "dietary_preference": "veg",
        })
        self.assertRedirects(r, reverse("hostel:my_hostel"))
        app = hm.HostelApplication.objects.get(student=self.stu1)
        self.assertTrue(app.application_no.startswith("HAPP"))

        # 5. Warden verifies & approves application
        self.login(self.warden_a)
        self.client.post(reverse("hostel:application_detail", args=[app.pk]), {
            "verify_flags": "1", "student_verified": "on", "fee_verified": "on", "remarks": "Verified",
        })
        self.client.post(reverse("hostel:application_detail", args=[app.pk]), {
            "decide": "approved", "remarks": "Approved for BH01",
        })
        app.refresh_from_db()
        self.assertEqual(app.status, "approved")

        # 6. Allocate available bed1
        self.client.post(reverse("hostel:application_detail", args=[app.pk]), {
            "allocate": "1", "bed": bed1.pk, "check_in_now": "on",
        })
        alloc1 = hm.HostelAllocation.objects.get(student=self.stu1)
        self.assertTrue(alloc1.admission_no.startswith("HST"))
        self.assertEqual(alloc1.status, "checked_in")
        bed1.refresh_from_db()
        self.assertTrue(bed1.is_occupied)

        # 7. Verify occupied bed1 CANNOT be allocated to stu2
        with self.assertRaises(ValidationError):
            allocate_bed(student=self.stu2, bed_id=bed1.pk, academic_year="2026-2027", user=self.warden_a)

        # Verify female student cannot be allocated to boys hostel
        with self.assertRaises(ValidationError):
            allocate_bed(student=self.stu3, bed_id=bed2.pk, academic_year="2026-2027", user=self.warden_a)

        # Allocate bed2 to stu2, check room status becomes 'occupied'
        allocate_bed(student=self.stu2, bed_id=bed2.pk, academic_year="2026-2027", user=self.warden_a, check_in_now=True)
        room.refresh_from_db()
        self.assertEqual(room.status, "occupied")
        self.assertEqual(room.available_beds_count, 0)

        # Checkout stu2 -> bed2 becomes available again
        self.client.post(reverse("hostel:allocation_action", args=[self.stu2.hostel_allocations.get().pk, "checkout"]))
        bed2.refresh_from_db()
        room.refresh_from_db()
        self.assertFalse(bed2.is_occupied)
        self.assertEqual(room.status, "available")

    def test_8_to_11_attendance_leaves_and_gate_verification(self):
        hostel, _, _, room = self._setup_hostel_hierarchy()
        bed1, bed2 = list(room.beds.order_by("bed_number"))
        allocate_bed(student=self.stu1, bed_id=bed1.pk, academic_year="2026-2027", user=self.warden_a, check_in_now=True)
        allocate_bed(student=self.stu2, bed_id=bed2.pk, academic_year="2026-2027", user=self.warden_a, check_in_now=True)

        # 8. Mark hostel attendance: stu1 present, stu2 absent without leave -> triggers warden alert
        self.login(self.warden_a)
        today = date.today().isoformat()
        self.client.post(reverse("hostel:attendance_take"), {
            "hostel": hostel.pk, "date": today, "session": "night", "method": "manual",
            "verify_now": "1", f"st_{self.stu1.pk}": "present", f"st_{self.stu2.pk}": "absent",
        })
        self.assertEqual(hm.HostelAttendance.objects.get(student=self.stu1, session_type="night").status, "present")
        self.assertTrue(Notification.objects.filter(user=self.warden_a, title__icontains="Unexplained Hostel Absence").exists())

        # 9. Student submits leave request
        self.login(self.stu1.user)
        now = timezone.now()
        self.client.post(reverse("hostel:my_leaves"), {
            "submit_leave": "1",
            "leave_type": "home",
            "from_date": (now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M"),
            "to_date": (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),  # in the past so return triggers late alert
            "destination": "Cuttack",
            "parent_contact": "9888888881",
            "reason": "Family function",
        })
        lr = hm.HostelLeaveRequest.objects.get(student=self.stu1)
        self.assertEqual(lr.status, "pending")

        # 10. Warden approves leave -> auto-creates approved outpass
        self.login(self.warden_a)
        self.client.post(reverse("hostel:leave_decide", args=[lr.pk, "approve"]), {"remarks": "Safe journey"})
        lr.refresh_from_db()
        self.assertEqual(lr.status, "approved")
        op = lr.outpass
        self.assertEqual(op.status, "approved")
        self.assertTrue(Notification.objects.filter(user=self.parent1, title__icontains="Leave Approved").exists())

        # 11. Security Guard verifies Gate Exit & Gate Return (late return triggers alert)
        self.login(self.security)
        self.client.post(reverse("hostel:gate_verify", args=[op.pk, "exit"]))
        op.refresh_from_db()
        self.assertEqual(op.status, "exited")
        self.assertIsNotNone(op.actual_exit_at)

        self.client.post(reverse("hostel:gate_verify", args=[op.pk, "return"]))
        op.refresh_from_db()
        lr.refresh_from_db()
        self.assertEqual(op.status, "returned")
        self.assertTrue(op.is_late_return)
        self.assertEqual(lr.status, "late_return")
        self.assertTrue(Notification.objects.filter(user=self.parent1, title="Late Return Alert").exists())

    def test_12_to_14_visitors_complaints_and_mess(self):
        hostel, _, _, room = self._setup_hostel_hierarchy()
        bed1 = room.beds.first()
        allocate_bed(student=self.stu1, bed_id=bed1.pk, academic_year="2026-2027", user=self.warden_a, check_in_now=True)

        # 12. Visitor registration, approval, ID-verified check-in, check-out
        self.login(self.security)
        self.client.post(reverse("hostel:visitor_list"), {
            "hostel": hostel.pk, "student": self.stu1.pk, "visitor_name": "Ramesh Das",
            "mobile": "9111111111", "id_type": "aadhaar", "id_number": "1234-5678-9012",
            "relationship": "Father", "purpose": "Meeting",
        })
        vis = hm.HostelVisitor.objects.get(visitor_name="Ramesh Das")
        # Unapproved visitor cannot check in
        self.client.post(reverse("hostel:visitor_action", args=[vis.pk, "checkin"]), {"id_verified": "1"})
        vis.refresh_from_db()
        self.assertEqual(vis.approval_status, "pending")

        self.login(self.warden_a)
        self.client.post(reverse("hostel:visitor_action", args=[vis.pk, "approve"]))
        self.login(self.security)
        self.client.post(reverse("hostel:visitor_action", args=[vis.pk, "checkin"]), {"id_verified": "1"})
        vis.refresh_from_db()
        self.assertEqual(vis.approval_status, "checked_in")
        self.client.post(reverse("hostel:visitor_action", args=[vis.pk, "checkout"]))
        vis.refresh_from_db()
        self.assertEqual(vis.approval_status, "checked_out")

        # 13. Student submits complaint -> Warden assigns maintenance staff -> Maintenance resolves -> Student feedback
        m_staff = hm.HostelStaff.objects.create(
            user=self.maint_user, employee_code="MNT01", full_name="Suresh Tech",
            staff_role="maintenance", hostel=hostel, phone="9222222222",
        )
        self.login(self.stu1.user)
        self.client.post(reverse("hostel:my_complaints"), {
            "category": "electrical", "priority": "high", "subject": "Fan not working", "description": "Ceiling fan stopped",
        })
        comp = hm.HostelComplaint.objects.get(student=self.stu1)
        self.login(self.warden_a)
        self.client.post(reverse("hostel:complaint_detail", args=[comp.pk]), {
            "status": "assigned", "assigned_to": m_staff.pk,
            "deadline": (date.today() + timedelta(days=2)).isoformat(), "create_maintenance": "1",
        })
        comp.refresh_from_db()
        self.assertEqual(comp.status, "assigned")
        self.assertTrue(hm.HostelMaintenance.objects.filter(complaint=comp).exists())

        self.login(self.maint_user)
        self.client.post(reverse("hostel:complaint_detail", args=[comp.pk]), {
            "status": "resolved", "resolution_notes": "Replaced capacitor",
        })
        comp.refresh_from_db()
        self.assertEqual(comp.status, "resolved")

        self.login(self.stu1.user)
        self.client.post(reverse("hostel:my_complaints"), {
            "feedback_id": comp.pk, "rating": "5", "student_feedback": "Quick fix",
        })
        comp.refresh_from_db()
        self.assertEqual(comp.status, "closed")
        self.assertEqual(comp.student_rating, 5)

        # 14. Mess management: register mess, daily menu, meal attendance, feedback
        self.login(self.mess_mgr)
        self.client.post(reverse("hostel:mess_dashboard"), {
            "save_mess": "1", "code": "MESS1", "name": "Central Mess", "hostel": hostel.pk,
            "manager": self.mess_mgr.pk, "monthly_fee": "3500", "capacity": 200,
            "breakfast_time": "07:30-09:00", "lunch_time": "12:30-14:00", "snacks_time": "17:00-18:00", "dinner_time": "19:30-21:00",
            "is_active": True,
        })
        mess = hm.HostelMess.objects.get(code="MESS1")
        self.client.post(reverse("hostel:mess_dashboard"), {
            "save_menu": "1", "mess": mess.pk, "menu_date": date.today().isoformat(),
            "breakfast": "Idli, Sambar", "lunch": "Rice, Dal, Paneer", "evening_snacks": "Tea, Biscuits", "dinner": "Roti, Veg Curry",
        })
        self.assertEqual(hm.HostelMessMenu.objects.filter(mess=mess).count(), 1)
        self.client.post(reverse("hostel:mess_attendance"), {
            "mess": mess.pk, "date": date.today().isoformat(), "meal": "lunch",
            f"att_{self.stu1.pk}": "1", f"pref_{self.stu1.pk}": "veg",
        })
        self.assertTrue(hm.HostelMealAttendance.objects.filter(mess=mess, student=self.stu1, attended=True).exists())

    def test_15_to_20_fees_rules_discipline_rbac_and_reports(self):
        hostel, _, _, room = self._setup_hostel_hierarchy()
        bed1, _ = list(room.beds.order_by("bed_number"))
        allocate_bed(student=self.stu1, bed_id=bed1.pk, academic_year="2026-2027", user=self.warden_a, check_in_now=True)

        # 15. Generate hostel fees via fee structure
        self.login(self.accountant)
        self.client.post(reverse("hostel:fee_structure_list"), {
            "name": "Boys Double 2026", "hostel": hostel.pk, "room_type": "double", "academic_year": "2026-2027",
            "billing_cycle": "semester", "admission_fee": "2000", "room_rent": "18000", "mess_fee": "14000",
            "security_deposit": "5000", "electricity_charges": "1000", "maintenance_charges": "500", "other_charges": "0",
            "is_active": True,
        })
        fs = hm.HostelFeeStructure.objects.get(name="Boys Double 2026")
        self.client.post(reverse("hostel:fee_generate"), {
            "hostel": hostel.pk, "fee_structure": fs.pk, "academic_year": "2026-2027",
            "billing_label": "2026-27 Sem 1", "due_date": (date.today() + timedelta(days=15)).isoformat(),
        })
        hf = hm.HostelFee.objects.get(student=self.stu1)
        self.assertEqual(hf.net, Decimal("40500.00"))
        self.assertIsNotNone(hf.invoice)

        # 16. Student pays online reusing existing cms:pay_invoice & cms:payment_callback -> creates HostelPayment
        self.login(self.stu1.user)
        self.client.post(reverse("cms:pay_invoice", args=[hf.invoice.pk]), {"amount": "40500.00"})
        pay = hf.invoice.payments.get()
        r = self.client.post(reverse("cms:payment_callback", args=[pay.pk]), {
            "result": "success", "order": pay.gateway_order_id,
        })
        self.assertRedirects(r, reverse("cms:receipt", args=[pay.pk]))
        hf.refresh_from_db()
        self.assertEqual(hf.balance, Decimal("0"))
        self.assertTrue(hm.HostelPayment.objects.filter(hostel_fee=hf, payment=pay).exists())

        # 17. Create and publish hostel rules
        self.login(self.hostel_admin)
        self.client.post(reverse("hostel:rule_add"), {
            "hostel": hostel.pk, "category": "entry_exit", "title": "Night Curfew",
            "description": "Students must return before 9:30 PM.", "timing_or_limit": "21:30",
            "default_penalty": "Written Warning", "display_order": 1, "status": "draft",
        })
        rule = hm.HostelRule.objects.get(title="Night Curfew")
        self.client.post(reverse("hostel:rule_action", args=[rule.pk, "publish"]))
        rule.refresh_from_db()
        self.assertEqual(rule.status, "published")

        # 18. Record disciplinary incident + parent notification + student appeal
        self.login(self.warden_a)
        self.client.post(reverse("hostel:disciplinary_add"), {
            "student": self.stu1.pk, "hostel": hostel.pk, "rule": rule.pk,
            "incident_date": date.today().isoformat(), "incident_description": "Returned after curfew without pass",
            "action_taken": "written_warning", "fine_amount": "0", "resolution_status": "action_taken",
        })
        rec = hm.HostelDisciplinaryRecord.objects.get(student=self.stu1)
        self.client.post(reverse("hostel:disciplinary_detail", args=[rec.pk]), {
            "update_case": "1", "action_taken": "written_warning", "fine_amount": "0",
            "resolution_status": "action_taken", "notify_parent": "1",
        })
        rec.refresh_from_db()
        self.assertTrue(rec.parent_notified)

        # Student submits appeal
        self.login(self.stu1.user)
        self.client.post(reverse("hostel:disciplinary_detail", args=[rec.pk]), {
            "submit_appeal": "1", "appeal_text": "College bus was delayed due to rain.",
        })
        rec.refresh_from_db()
        self.assertEqual(rec.resolution_status, "appealed")

        # 19. RBAC & isolation checks
        # stu2 cannot view stu1's disciplinary record
        self.login(self.stu2.user)
        self.assertEqual(self.client.get(reverse("hostel:disciplinary_detail", args=[rec.pk])).status_code, 403)
        # student cannot access staff dashboard, fee generation, or reports
        for url_name in ["hostel:dashboard", "hostel:fee_list", "hostel:reports", "hostel:gate_desk"]:
            self.assertEqual(self.client.get(reverse(url_name)).status_code, 403, url_name)
        # warden_b (not assigned to BH01) cannot access BH01 detail
        self.login(self.warden_b)
        self.assertEqual(self.client.get(reverse("hostel:hostel_detail", args=[hostel.pk])).status_code, 404)
        # parent1 can view ward hostel portal & fees, cannot access parent2's ward
        self.login(self.parent1)
        self.assertEqual(self.client.get(reverse("hostel:my_hostel")).status_code, 200)
        self.assertEqual(self.client.get(reverse("hostel:my_hostel") + f"?ward={self.stu2.pk}").status_code, 404)

        # 20. Dashboard, reports & PDF / XLSX exports
        self.login(self.hostel_admin)
        dash = self.client.get(reverse("hostel:dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, "BH01")
        self.assertContains(dash, "HST2600001")

        for rtype in ["occupancy", "allocation", "available_beds", "attendance", "leave", "visitor",
                      "mess", "fee_collection", "fee_defaulters", "complaints", "maintenance", "disciplinary", "staff_duty"]:
            r_html = self.client.get(reverse("hostel:reports") + f"?type={rtype}")
            self.assertEqual(r_html.status_code, 200, rtype)

        r_xlsx = self.client.get(reverse("hostel:reports") + "?type=occupancy&export=xlsx")
        self.assertEqual(r_xlsx.status_code, 200)
        self.assertTrue(r_xlsx.content.startswith(b"PK"))
        with zipfile.ZipFile(io.BytesIO(r_xlsx.content)) as zf:
            self.assertIn("xl/worksheets/sheet1.xml", zf.namelist())

        r_pdf = self.client.get(reverse("hostel:reports") + "?type=fee_collection&export=pdf")
        self.assertEqual(r_pdf.status_code, 200)
        self.assertTrue(r_pdf.content.startswith(b"%PDF-1.4"))
        self.assertTrue(AuditLog.objects.filter(action__startswith="hostel.").exists())

    def test_room_sharing_fee_setup_billing_proration_and_revenue(self):
        from hostel.services import add_months_clamped, checkout_allocation, generate_monthly_invoices, send_hostel_fee_reminders

        hostel, block, floor, room_double = self._setup_hostel_hierarchy()
        # Add Single, Triple, and Four sharing rooms with beds
        room_single = hm.HostelRoom.objects.create(
            hostel=hostel, block=block, floor=floor, room_number="102",
            room_type="single", capacity=1, status="available",
        )
        bed_single = hm.HostelBed.objects.create(room=room_single, bed_number="B1")
        room_triple = hm.HostelRoom.objects.create(
            hostel=hostel, block=block, floor=floor, room_number="103",
            room_type="triple", capacity=3, status="available",
        )
        bed_triple = hm.HostelBed.objects.create(room=room_triple, bed_number="B1")
        room_four = hm.HostelRoom.objects.create(
            hostel=hostel, block=block, floor=floor, room_number="104",
            room_type="four", capacity=4, status="available",
        )
        hm.HostelBed.objects.create(room=room_four, bed_number="B1")

        # 1. Configure all 4 sharing fees via Hostel Room Fee Setup page
        self.login(self.hostel_admin)
        eff = date(2026, 1, 1).isoformat()
        r = self.client.post(reverse("hostel:room_fee_setup"), {
            "save_room_fees": "1",
            "hostel": "",
            "fee_single": "9000", "cap_single": "1", "dep_single": "5000", "adm_single": "1000", "add_single": "500", "eff_single": eff,
            "fee_double": "6000", "cap_double": "2", "dep_double": "5000", "adm_double": "1000", "add_double": "0", "eff_double": eff,
            "fee_triple": "4500", "cap_triple": "3", "dep_triple": "4000", "adm_triple": "1000", "add_triple": "0", "eff_triple": eff,
            "fee_four": "3500", "cap_four": "4", "dep_four": "3000", "adm_four": "1000", "add_four": "0", "eff_four": eff,
        })
        self.assertEqual(r.status_code, 302)
        self.assertEqual(hm.HostelRoomFeeConfig.objects.count(), 4)

        # 2. Month-end & mid-month joining dates: Dec 15 -> Jan 15, Jan 31 -> Feb 28 -> Mar 31
        self.assertEqual(add_months_clamped(date(2026, 12, 15), 1, 15), date(2027, 1, 15))
        self.assertEqual(add_months_clamped(date(2026, 1, 31), 1, 31), date(2026, 2, 28))
        self.assertEqual(add_months_clamped(date(2024, 1, 31), 1, 31), date(2024, 2, 29))
        self.assertEqual(add_months_clamped(date(2026, 2, 28), 1, 31), date(2026, 3, 31))

        # Allocate stu1 (2 Sharing, joining Dec 15, 2026) and stu2 (3 Sharing, joining Jan 31, 2026)
        bed_d1 = room_double.beds.first()
        alloc1 = allocate_bed(
            student=self.stu1, bed_id=bed_d1.pk, academic_year="2026-2027",
            user=self.hostel_admin, check_in_now=True, joining_date=date(2026, 12, 15),
        )
        self.assertEqual(alloc1.monthly_fee, Decimal("6000.00"))
        self.assertEqual(alloc1.next_due_date, date(2027, 1, 15))
        inv1 = hm.HostelFee.objects.get(student=self.stu1, billing_month=date(2026, 12, 1))
        self.assertEqual(inv1.room_rent, Decimal("6000.00"))
        self.assertEqual(inv1.security_deposit, Decimal("5000.00"))
        self.assertEqual(inv1.admission_fee, Decimal("1000.00"))
        self.assertEqual(inv1.due_date, date(2027, 1, 15))

        alloc2 = allocate_bed(
            student=self.stu2, bed_id=bed_triple.pk, academic_year="2026-2027",
            user=self.hostel_admin, check_in_now=True, joining_date=date(2026, 1, 31),
        )
        self.assertEqual(alloc2.monthly_fee, Decimal("4500.00"))
        self.assertEqual(alloc2.next_due_date, date(2026, 2, 28))

        # Updating future fee config must NOT silently alter stu1's locked monthly_fee or inv1
        self.client.post(reverse("hostel:room_fee_setup"), {
            "save_room_fees": "1", "hostel": "",
            "fee_double": "7200", "cap_double": "2", "dep_double": "5000", "adm_double": "1000", "add_double": "0",
            "eff_double": date(2026, 12, 20).isoformat(),
        })
        alloc1.refresh_from_db()
        inv1.refresh_from_db()
        self.assertEqual(alloc1.monthly_fee, Decimal("6000.00"))
        self.assertEqual(inv1.room_rent, Decimal("6000.00"))

        # 3. Monthly billing + duplicate prevention
        created, _ = generate_monthly_invoices(target_month=date(2027, 1, 1), user=self.hostel_admin)
        self.assertGreaterEqual(created, 1)
        inv1_jan = hm.HostelFee.objects.get(student=self.stu1, billing_month=date(2027, 1, 1))
        self.assertEqual(inv1_jan.room_rent, Decimal("6000.00"))
        self.assertEqual(inv1_jan.due_date, date(2027, 1, 15))
        # Running again for same month creates 0 duplicates
        created_dup, _ = generate_monthly_invoices(target_month=date(2027, 1, 1), user=self.hostel_admin)
        self.assertEqual(created_dup, 0)

        # 4. Partial + full payment, overdue check, adjustment, PDF receipt
        self.login(self.accountant)
        self.client.post(reverse("hostel:fee_detail", args=[inv1.pk]), {
            "collect_offline": "1", "amount": "5000.00", "method": "upi", "transaction_id": "UPI12345",
        })
        inv1.refresh_from_db()
        self.assertEqual(inv1.status, "Partially Paid")
        self.assertEqual(inv1.balance, Decimal("7000.00"))
        pay1 = inv1.invoice.payments.get(status="success")

        # Download PDF receipt as student & verify other student blocked
        self.login(self.stu1.user)
        pdf_resp = self.client.get(reverse("hostel:payment_receipt_pdf", args=[pay1.pk]))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertTrue(pdf_resp.content.startswith(b"%PDF-1.4"))
        self.login(self.stu2.user)
        self.assertEqual(self.client.get(reverse("hostel:payment_receipt_pdf", args=[pay1.pk])).status_code, 403)

        # Overdue invoice check for stu2's Feb 28, 2026 due invoice
        inv2 = hm.HostelFee.objects.get(student=self.stu2, billing_month=date(2026, 1, 1))
        self.assertEqual(inv2.status, "Overdue")

        # 5. Room change: stu1 transfers from 2 Sharing -> Single Sharing (₹9000) in Dec 2026
        alloc1_new = allocate_bed(
            student=self.stu1, bed_id=bed_single.pk, academic_year="2026-2027",
            user=self.hostel_admin, check_in_now=True, joining_date=date(2026, 12, 20), replace_existing=True,
        )
        self.assertEqual(alloc1_new.monthly_fee, Decimal("9000.00"))
        self.assertTrue(hm.HostelFeeAdjustment.objects.filter(hostel_fee=inv1, adjustment_type="room_change_diff").exists())

        # 6. Hostel exit with proration -> no future invoices generated after exit
        checkout_allocation(alloc2, user=self.hostel_admin, exit_date=date(2026, 2, 10), prorate=True)
        alloc2.refresh_from_db()
        self.assertEqual(alloc2.status, "checked_out")
        c_after, _ = generate_monthly_invoices(target_month=date(2027, 2, 1), user=self.hostel_admin)
        self.assertFalse(hm.HostelFee.objects.filter(student=self.stu2, billing_month=date(2027, 2, 1)).exists())
        self.assertEqual(c_after, 1)  # only stu1

        # 7. Finance dashboard, Student profile & My Fees, filtered reports, reminders
        self.login(self.accountant)
        fd = self.client.get(reverse("hostel:finance_dashboard"))
        self.assertEqual(fd.status_code, 200)
        self.assertContains(fd, "Single Sharing")
        self.assertContains(fd, "5,000")

        self.login(self.hostel_admin)
        prof = self.client.get(reverse("cms:student_detail", args=[self.stu1.pk]))
        self.assertEqual(prof.status_code, 200)
        self.assertContains(prof, "Hostel Fee Details")

        self.login(self.stu1.user)
        mf = self.client.get(reverse("hostel:my_fees"))
        self.assertEqual(mf.status_code, 200)
        self.assertContains(mf, "PDF Receipt")

        self.login(self.accountant)
        rep = self.client.get(reverse("hostel:reports") + "?type=fee_collection&room_type=single&payment_status=Partially+Paid&export=xlsx")
        self.assertEqual(rep.status_code, 200)
        self.assertTrue(rep.content.startswith(b"PK"))

        # Reminders
        sent = send_hostel_fee_reminders(as_of_date=date(2027, 1, 15))
        self.assertGreaterEqual(sent, 1)
        self.assertTrue(Notification.objects.filter(user=self.stu1.user, title__icontains="Hostel Fee").exists())

    def test_fee_structure_sharing_crud_toggle_and_batch_generate(self):
        hostel, _, _, room_double = self._setup_hostel_hierarchy()
        bed_d1 = room_double.beds.first()
        allocate_bed(
            student=self.stu1, bed_id=bed_d1.pk, academic_year="2026-2027",
            user=self.hostel_admin, check_in_now=True,
        )

        # Admin configures Single, 2, 3, 4 Sharing fee structures via bulk form
        self.login(self.hostel_admin)
        r = self.client.post(reverse("hostel:fee_structure_list"), {
            "save_sharing_structures": "1",
            "bulk_hostel": hostel.pk,
            "bulk_academic_year": "2026-2027",
            "bulk_billing_cycle": "term",
            "bulk_rent_single": "36000", "bulk_mess_single": "12000", "bulk_dep_single": "5000", "bulk_adm_single": "1000", "bulk_other_single": "0",
            "bulk_rent_double": "24000", "bulk_mess_double": "12000", "bulk_dep_double": "5000", "bulk_adm_double": "1000", "bulk_other_double": "500",
            "bulk_rent_triple": "18000", "bulk_mess_triple": "12000", "bulk_dep_triple": "4000", "bulk_adm_triple": "1000", "bulk_other_triple": "0",
            "bulk_rent_four": "14000", "bulk_mess_four": "12000", "bulk_dep_four": "3000", "bulk_adm_four": "1000", "bulk_other_four": "0",
        })
        self.assertRedirects(r, reverse("hostel:fee_structure_list"))
        self.assertEqual(hm.HostelFeeStructure.objects.filter(is_active=True).count(), 4)

        fs_double = hm.HostelFeeStructure.objects.get(room_type="double", billing_cycle="term")
        self.assertEqual(fs_double.total, Decimal("42500.00"))

        # Edit fs_double
        self.client.post(reverse("hostel:fee_structure_edit", args=[fs_double.pk]), {
            "save_single": "1",
            "name": "Chanukya 2 Sharing Term 1",
            "hostel": hostel.pk,
            "room_type": "double",
            "academic_year": "2026-2027",
            "billing_cycle": "semester",
            "admission_fee": "1000",
            "room_rent": "25000",
            "mess_fee": "12000",
            "security_deposit": "5000",
            "electricity_charges": "0",
            "maintenance_charges": "0",
            "other_charges": "500",
            "is_active": True,
        })
        fs_double.refresh_from_db()
        self.assertEqual(fs_double.name, "Chanukya 2 Sharing Term 1")
        self.assertEqual(fs_double.total, Decimal("43500.00"))

        # Verify active structure appears in /portal/hostel/fees/ dropdown
        fee_page = self.client.get(reverse("hostel:fee_list"))
        self.assertContains(fee_page, "Chanukya 2 Sharing Term 1")

        # Deactivate single sharing structure -> hidden from dropdown; re-activate -> shown again
        fs_single = hm.HostelFeeStructure.objects.get(room_type="single")
        self.client.post(reverse("hostel:fee_structure_toggle", args=[fs_single.pk]), follow=True)
        fs_single.refresh_from_db()
        self.assertFalse(fs_single.is_active)
        self.assertNotContains(self.client.get(reverse("hostel:fee_list")), fs_single.name)
        self.client.post(reverse("hostel:fee_structure_toggle", args=[fs_single.pk]), follow=True)
        fs_single.refresh_from_db()
        self.assertTrue(fs_single.is_active)
        self.assertContains(self.client.get(reverse("hostel:fee_list")), fs_single.name)

        # Batch generate invoice using selected fs_double
        self.client.post(reverse("hostel:fee_generate"), {
            "hostel": hostel.pk,
            "fee_structure": fs_double.pk,
            "academic_year": "2026-2027",
            "billing_label": "Sem 1 Fee",
            "due_date": (date.today() + timedelta(days=15)).isoformat(),
        })
        hf = hm.HostelFee.objects.get(student=self.stu1, fee_structure=fs_double)
        self.assertEqual(hf.net, Decimal("43500.00"))
        self.assertIsNotNone(hf.invoice)

    def test_ac_non_ac_fee_chart_annual_discount_and_scholarship_workflow(self):
        hostel, block, floor, _ = self._setup_hostel_hierarchy()
        room_ac_single = hm.HostelRoom.objects.create(
            hostel=hostel, block=block, floor=floor, room_number="301",
            category="ac", room_type="single", capacity=1, monthly_rent=Decimal("7500"),
        )
        bed_ac = hm.HostelBed.objects.create(room=room_ac_single, bed_number="B1")

        # 1. Load initial AC & Non-AC fee chart (configurable defaults)
        self.login(self.hostel_admin)
        resp = self.client.post(reverse("hostel:room_fee_setup"), {"load_initial_chart": "1"}, follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(hm.HostelRoomFeeConfig.objects.filter(hostel__isnull=True, is_active=True).count(), 8)
        self.assertEqual(hm.HostelFeeStructure.objects.filter(is_active=True).count(), 16)

        # 2. Admin updates AC Single fee & 12% discount for next academic year -> preserves AY history
        self.client.post(reverse("hostel:room_fee_setup"), {
            "save_room_fees": "1",
            "academic_year": "2027-2028",
            "fee_ac_single": "9000", "mess_ac_single": "3500", "cap_ac_single": "1",
            "dep_ac_single": "10000", "adm_ac_single": "2000", "add_ac_single": "0",
            "disc_ac_single": "12.00", "eff_ac_single": "2027-06-01",
        })
        self.assertTrue(hm.HostelRoomFeeConfig.objects.filter(academic_year="2026-2027", room_category="ac", room_type="single").exists())
        self.assertTrue(hm.HostelRoomFeeConfig.objects.filter(academic_year="2027-2028", room_category="ac", room_type="single", monthly_fee=Decimal("9000")).exists())

        # 3. Allocate stu1 into AC Single on Annual Advance plan (effective today uses active 2026-2027 config: rent 11000, mess 3500, deposit 15000, adm 1000, 10% annual discount)
        alloc = allocate_bed(
            student=self.stu1, bed_id=bed_ac.pk, academic_year="2026-2027",
            user=self.hostel_admin, check_in_now=True,
            joining_date=date.today(), payment_plan="annual", generate_first_invoice=True,
        )
        self.assertEqual(alloc.payment_plan, "annual")
        hf = hm.HostelFee.objects.get(allocation=alloc)
        # (11000 + 3500) * 12 = 174000; 10% discount = 17400; + 15000 dep + 1000 adm = 172600 net
        self.assertEqual(hf.room_rent, Decimal("132000.00"))
        self.assertEqual(hf.mess_fee, Decimal("42000.00"))
        self.assertEqual(hf.annual_discount_amount, Decimal("17400.00"))
        self.assertEqual(hf.net, Decimal("172600.00"))

        # 4. Non-admin (Accountant) cannot approve scholarship; Admin approves 5% scholarship
        self.client.post(reverse("hostel:discount_list"), {
            "student": self.stu1.pk,
            "hostel_fee": hf.pk,
            "discount_type": "scholarship",
            "calc_mode": "percent",
            "value": "5.00",
            "reason": "Dean's Merit Scholarship",
        })
        dr = hm.HostelDiscountRequest.objects.get(student=self.stu1)
        self.login(self.accountant)
        deny = self.client.post(reverse("hostel:discount_decide", args=[dr.pk, "approve"]))
        self.assertEqual(deny.status_code, 403)

        self.login(self.hostel_admin)
        self.client.post(reverse("hostel:discount_decide", args=[dr.pk, "approve"]), {"remarks": "Approved"})
        dr.refresh_from_db()
        hf.refresh_from_db()
        self.assertEqual(dr.status, "approved")
        self.assertGreater(hf.scholarship_discount_amount, Decimal("0"))
        self.assertEqual(hf.invoice.concession, hf.total_discount)

        # Finance dashboard renders AC vs Non-AC & Monthly vs Annual breakdowns
        fd = self.client.get(reverse("hostel:finance_dashboard"))
        self.assertEqual(fd.status_code, 200)
        self.assertContains(fd, "AC vs Non-AC Revenue Breakdown")
        self.assertContains(fd, "Monthly vs Annual Plan Breakdown")

    def test_50_demo_student_records_isolation(self):
        from django.core.management import call_command

        hostel, _, _, room = self._setup_hostel_hierarchy()
        bed1 = room.beds.first()
        allocate_bed(
            student=self.stu1, bed_id=bed1.pk, academic_year="2026-2027",
            user=self.hostel_admin, check_in_now=True,
            joining_date=date.today(), payment_plan="monthly", generate_first_invoice=True,
        )

        call_command("seed_hostel_fee_demo")

        demo_allocs = hm.HostelAllocation.objects.filter(is_demo=True)
        self.assertEqual(demo_allocs.count(), 50)
        self.assertEqual(hm.HostelFee.objects.filter(is_demo=True).count(), 50)
        self.assertTrue(demo_allocs.filter(payment_plan="annual").exists())
        self.assertTrue(demo_allocs.filter(payment_plan="monthly").exists())
        self.assertTrue(demo_allocs.filter(room__category="ac").exists())
        self.assertTrue(demo_allocs.filter(room__category="non_ac").exists())

        demo_statuses = {hf.status for hf in hm.HostelFee.objects.filter(is_demo=True)}
        self.assertTrue({"Paid", "Partially Paid", "Pending", "Overdue"}.issubset(demo_statuses))

        # Genuine mode must show ONLY genuine student count (1 allocation) and exclude DEMO- roll numbers
        self.login(self.hostel_admin)
        gen_dash = self.client.get(reverse("hostel:finance_dashboard") + "?mode=genuine")
        self.assertEqual(gen_dash.context["total_students"], 1)
        self.assertEqual(gen_dash.context["demo_alloc_count"], 50)

        demo_dash = self.client.get(reverse("hostel:finance_dashboard") + "?mode=demo")
        self.assertEqual(demo_dash.context["total_students"], 50)
        self.assertGreater(demo_dash.context["total_annual_discounts"], Decimal("0"))
        self.assertGreater(demo_dash.context["total_scholarship_discounts"], Decimal("0"))

        # Existing ERP Student list & Invoices & Dashboard must exclude DEMO- records
        super_u = mk_user("super_demo_chk", Role.SUPERADMIN)
        self.login(super_u)
        stu_list = self.client.get(reverse("cms:students"))
        self.assertEqual(stu_list.status_code, 200)
        self.assertNotContains(stu_list, "DEMO-26-001")
        inv_list = self.client.get(reverse("cms:invoices"))
        self.assertEqual(inv_list.status_code, 200)
        self.assertNotContains(inv_list, "DEMO-26-001")

    def test_init_configurable_fee_structures_no_dummy_and_zero_guard(self):
        from django.core.management import call_command

        hostel, _, _, room_double = self._setup_hostel_hierarchy()
        bed_d1 = room_double.beds.first()
        allocate_bed(
            student=self.stu1, bed_id=bed_d1.pk, academic_year="2026-2027",
            user=self.hostel_admin, check_in_now=True,
            joining_date=date.today(), payment_plan="monthly", generate_first_invoice=False,
        )

        call_command("init_hostel_fee_structures", academic_year="2026-2027")
        self.assertEqual(
            set(hm.HostelFeeStructure.objects.filter(is_active=True).values_list("room_type", flat=True)),
            {"single", "double", "triple", "four"},
        )
        for fs in hm.HostelFeeStructure.objects.all():
            self.assertEqual(fs.total, Decimal("0.00"))

        self.login(self.hostel_admin)
        fee_page = self.client.get(reverse("hostel:fee_list"))
        self.assertContains(fee_page, "Single Sharing")
        self.assertContains(fee_page, "2 Sharing")
        self.assertContains(fee_page, "3 Sharing")
        self.assertContains(fee_page, "4 Sharing")

        fs_double = hm.HostelFeeStructure.objects.get(room_type="double")
        # Attempting to generate with unconfigured ₹0.00 structure should not create a ₹0 invoice
        self.client.post(reverse("hostel:fee_generate"), {
            "hostel": hostel.pk,
            "fee_structure": fs_double.pk,
            "academic_year": "2026-2027",
            "billing_label": "Sem 1 Fee",
            "due_date": (date.today() + timedelta(days=15)).isoformat(),
        })
        self.assertFalse(hm.HostelFee.objects.filter(student=self.stu1, fee_structure=fs_double).exists())

        # Edit via ?edit=<pk> and configure real fee amount
        edit_page = self.client.get(reverse("hostel:fee_structure_list") + f"?edit={fs_double.pk}")
        self.assertEqual(edit_page.context["editing"], fs_double)
        self.client.post(reverse("hostel:fee_structure_edit", args=[fs_double.pk]), {
            "name": "2 Sharing Semester",
            "hostel": hostel.pk,
            "room_type": "double",
            "academic_year": "2026-2027",
            "billing_cycle": "semester",
            "admission_fee": "0",
            "room_rent": "24000",
            "mess_fee": "12000",
            "security_deposit": "0",
            "electricity_charges": "0",
            "maintenance_charges": "0",
            "other_charges": "0",
            "is_active": True,
        })
        fs_double.refresh_from_db()
        self.assertEqual(fs_double.total, Decimal("36000.00"))

        self.client.post(reverse("hostel:fee_generate"), {
            "hostel": hostel.pk,
            "fee_structure": fs_double.pk,
            "academic_year": "2026-2027",
            "billing_label": "Sem 1 Fee",
            "due_date": (date.today() + timedelta(days=15)).isoformat(),
        })
        hf = hm.HostelFee.objects.get(student=self.stu1, fee_structure=fs_double)
        self.assertEqual(hf.net, Decimal("36000.00"))
        self.assertEqual(hf.invoice.net, Decimal("36000.00"))

    def test_hostel_student_register_50_demo_filters_profile_and_exports(self):
        from django.core.management import call_command

        call_command("seed_hostel_fee_demo")
        self.login(self.hostel_admin)

        # Dashboard auto-shows 50 DEMO students when no genuine allocations exist
        dash = self.client.get(reverse("hostel:dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertEqual(dash.context["reg_total_students"], 50)
        self.assertEqual(len(dash.context["register_rows"]), 50)
        self.assertEqual(
            dash.context["reg_ac_students"] + dash.context["reg_non_ac_students"], 50
        )
        self.assertEqual(
            dash.context["reg_monthly_students"] + dash.context["reg_annual_students"], 50
        )
        self.assertContains(dash, "DEMO-26-001")
        self.assertContains(dash, "DEMO-26-050")

        # Search & Filters
        r_q = self.client.get(reverse("hostel:dashboard") + "?mode=demo&reg_q=DEMO-26-001")
        self.assertEqual(len(r_q.context["register_rows"]), 1)
        row1 = r_q.context["register_rows"][0]
        self.assertEqual(row1["annual_rent"], Decimal("110000.00"))
        self.assertEqual(row1["monthly_rent"], Decimal("9166.67"))
        self.assertEqual(row1["payment_plan_label"], "Yearly")

        r_ac = self.client.get(reverse("hostel:dashboard") + "?mode=demo&reg_cat=ac&reg_plan=annual")
        self.assertTrue(all(r["room_cat_code"] == "ac" and r["payment_plan"] == "annual" for r in r_ac.context["register_rows"]))

        r_paid = self.client.get(reverse("hostel:dashboard") + "?mode=demo&reg_status=Paid")
        self.assertTrue(all(r["payment_status"] == "Paid" for r in r_paid.context["register_rows"]))

        # Student Profile detail view
        prof = self.client.get(reverse("hostel:student_register_detail", args=[row1["alloc"].pk]))
        self.assertEqual(prof.status_code, 200)
        self.assertContains(prof, "DEMO-26-001")
        self.assertContains(prof, "Payment History")

        # Excel & PDF exports
        xlsx_resp = self.client.get(reverse("hostel:dashboard") + "?mode=demo&export=xlsx")
        self.assertEqual(xlsx_resp.status_code, 200)
        self.assertIn("spreadsheetml", xlsx_resp["Content-Type"])
        self.assertTrue(xlsx_resp.content.startswith(b"PK"))

        pdf_resp = self.client.get(reverse("hostel:dashboard") + "?mode=demo&export=pdf")
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
        self.assertTrue(pdf_resp.content.startswith(b"%PDF"))
