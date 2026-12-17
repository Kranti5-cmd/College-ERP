"""
Hostel Management System models integrated with NCET Autonomous College ERP.
"""
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator, MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q, Sum
from django.utils import timezone

from cms.models import DOC_VALIDATOR, Invoice, Payment, Student, TimeStamped

User = settings.AUTH_USER_MODEL


# --------------------------------------------------------------------------- 1. Hostel Masters
class Hostel(TimeStamped):
    class HostelType(models.TextChoices):
        BOYS = "boys", "Boys Hostel"
        GIRLS = "girls", "Girls Hostel"
        COED = "coed", "Co-Ed Hostel"

    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=150, unique=True)
    hostel_type = models.CharField(max_length=10, choices=HostelType.choices, default=HostelType.BOYS, db_index=True)
    address = models.TextField(blank=True)
    capacity = models.PositiveIntegerField(default=0, help_text="Declared capacity (beds)")
    chief_warden = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name="chief_wardened_hostels"
    )
    warden = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name="wardened_hostels"
    )
    contact_phone = models.CharField(max_length=20, blank=True)
    contact_email = models.EmailField(blank=True)
    curfew_time = models.TimeField(null=True, blank=True, help_text="Night entry closing time")
    late_return_grace_minutes = models.PositiveSmallIntegerField(default=15)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    is_demo = models.BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ["name"]

    @property
    def total_rooms(self):
        return self.rooms.count()

    @property
    def total_beds(self):
        return HostelBed.objects.filter(room__hostel=self).count()

    @property
    def occupied_beds(self):
        return HostelBed.objects.filter(room__hostel=self, is_occupied=True).count()

    @property
    def available_beds(self):
        return HostelBed.objects.filter(room__hostel=self, is_occupied=False, status="available").count()

    def __str__(self):
        return f"{self.name} ({self.code})"


class HostelBlock(TimeStamped):
    hostel = models.ForeignKey(Hostel, on_delete=models.CASCADE, related_name="blocks")
    name = models.CharField(max_length=80)
    code = models.CharField(max_length=20)
    warden = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name="assigned_hostel_blocks"
    )
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ("hostel", "code")
        ordering = ["hostel__name", "name"]

    def __str__(self):
        return f"{self.hostel.code} - {self.name}"


class HostelFloor(TimeStamped):
    block = models.ForeignKey(HostelBlock, on_delete=models.CASCADE, related_name="floors")
    floor_number = models.IntegerField(validators=[MinValueValidator(-2), MaxValueValidator(50)])
    label = models.CharField(max_length=50, blank=True, help_text="e.g. Ground Floor, 1st Floor")
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ("block", "floor_number")
        ordering = ["block", "floor_number"]

    def save(self, *args, **kwargs):
        if not self.label:
            self.label = "Ground Floor" if self.floor_number == 0 else f"Floor {self.floor_number}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.block} / {self.label}"


class HostelRoom(TimeStamped):
    class AcCategory(models.TextChoices):
        NON_AC = "non_ac", "Non-AC"
        AC = "ac", "AC"

    class RoomCategory(models.TextChoices):
        NON_AC = "non_ac", "Non-AC"
        AC = "ac", "AC"
        STANDARD = "standard", "Standard (Non-AC)"
        DELUXE = "deluxe", "Deluxe"
        SUITE = "suite", "Suite (AC)"

    class RoomType(models.TextChoices):
        SINGLE = "single", "Single Sharing"
        DOUBLE = "double", "Double Sharing"
        TRIPLE = "triple", "Triple Sharing"
        FOUR = "four", "Four Sharing"
        DORMITORY = "dormitory", "Dormitory"

    class Status(models.TextChoices):
        AVAILABLE = "available", "Available"
        OCCUPIED = "occupied", "Occupied"
        MAINTENANCE = "maintenance", "Maintenance"
        RESERVED = "reserved", "Reserved"

    hostel = models.ForeignKey(Hostel, on_delete=models.CASCADE, related_name="rooms")
    block = models.ForeignKey(HostelBlock, on_delete=models.CASCADE, related_name="rooms")
    floor = models.ForeignKey(HostelFloor, on_delete=models.CASCADE, related_name="rooms")
    room_number = models.CharField(max_length=20)
    room_code = models.CharField(max_length=60, unique=True, blank=True)
    category = models.CharField(max_length=15, choices=RoomCategory.choices, default=RoomCategory.STANDARD)
    room_type = models.CharField(max_length=15, choices=RoomType.choices, default=RoomType.DOUBLE, db_index=True)
    capacity = models.PositiveSmallIntegerField(default=2, validators=[MinValueValidator(1), MaxValueValidator(30)])
    monthly_rent = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    facilities = models.TextField(blank=True, help_text="Comma-separated facilities, e.g. Wi-Fi, Study Desk, Attached Bath")
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.AVAILABLE, db_index=True)

    class Meta:
        unique_together = ("block", "room_number")
        ordering = ["hostel__name", "block__name", "floor__floor_number", "room_number"]

    def clean(self):
        if self.floor_id:
            self.block = self.floor.block
            self.hostel = self.floor.block.hostel
        if self.block_id and self.hostel_id and self.block.hostel_id != self.hostel_id:
            raise ValidationError("Selected block does not belong to the selected hostel.")
        if self.pk and self.beds.filter(is_occupied=True).count() > self.capacity:
            raise ValidationError("Capacity cannot be less than currently occupied beds.")

    def save(self, *args, **kwargs):
        if self.floor_id:
            self.block = self.floor.block
            self.hostel = self.floor.block.hostel
        if not self.room_code and self.hostel_id and self.block_id:
            self.room_code = f"{self.hostel.code}-{self.block.code}-{self.room_number}".upper()
        super().save(*args, **kwargs)

    @property
    def ac_category(self):
        return self.AcCategory.AC if self.category in ("ac", "suite") else self.AcCategory.NON_AC

    @property
    def ac_label(self):
        return "AC" if self.ac_category == self.AcCategory.AC else "Non-AC"

    @property
    def occupied_beds_count(self):
        return self.beds.filter(is_occupied=True).count()

    @property
    def available_beds_count(self):
        return self.beds.filter(is_occupied=False, status=HostelBed.Status.AVAILABLE).count()

    def sync_status(self):
        if self.status in (self.Status.MAINTENANCE, self.Status.RESERVED):
            return
        total = self.beds.count()
        avail = self.available_beds_count
        new_status = self.Status.OCCUPIED if (total > 0 and avail == 0) or self.occupied_beds_count >= self.capacity else self.Status.AVAILABLE
        if new_status != self.status:
            self.status = new_status
            self.save(update_fields=["status", "updated_at"])

    def __str__(self):
        return f"{self.hostel.code} · {self.block.code}-{self.room_number} ({self.get_room_type_display()})"


class HostelBed(TimeStamped):
    class Status(models.TextChoices):
        AVAILABLE = "available", "Available"
        OCCUPIED = "occupied", "Occupied"
        MAINTENANCE = "maintenance", "Maintenance"
        RESERVED = "reserved", "Reserved"

    room = models.ForeignKey(HostelRoom, on_delete=models.CASCADE, related_name="beds")
    bed_number = models.CharField(max_length=20)
    bed_code = models.CharField(max_length=80, unique=True, blank=True)
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.AVAILABLE, db_index=True)
    is_occupied = models.BooleanField(default=False, db_index=True)
    notes = models.CharField(max_length=200, blank=True)

    class Meta:
        unique_together = ("room", "bed_number")
        ordering = ["room__room_code", "bed_number"]

    def clean(self):
        if self.room_id and not self.pk:
            if self.room.beds.count() >= self.room.capacity:
                raise ValidationError(f"Room {self.room} already has its maximum capacity of {self.room.capacity} bed(s).")

    def save(self, *args, **kwargs):
        if not self.bed_code and self.room_id:
            self.bed_code = f"{self.room.room_code}-{self.bed_number}".upper()
        if self.is_occupied:
            self.status = self.Status.OCCUPIED
        elif self.status == self.Status.OCCUPIED:
            self.status = self.Status.AVAILABLE
        super().save(*args, **kwargs)

    @property
    def current_allocation(self):
        return self.allocations.filter(status__in=["allocated", "checked_in"]).select_related("student__user").first()

    def __str__(self):
        return f"{self.room.room_code} · Bed {self.bed_number}"


# --------------------------------------------------------------------------- 2. Admission & Allocation
class HostelApplication(TimeStamped):
    class Status(models.TextChoices):
        SUBMITTED = "submitted", "Submitted"
        UNDER_REVIEW = "under_review", "Under Review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        ALLOCATED = "allocated", "Allocated"
        CANCELLED = "cancelled", "Cancelled"

    class DietaryPreference(models.TextChoices):
        VEG = "veg", "Vegetarian"
        NON_VEG = "non_veg", "Non-Vegetarian"
        JAIN = "jain", "Jain"
        VEGAN = "vegan", "Vegan"
        SPECIAL = "special", "Special / Medical Diet"

    application_no = models.CharField(max_length=25, unique=True, blank=True)
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="hostel_applications")
    academic_year = models.CharField(max_length=9)
    preferred_hostel = models.ForeignKey(Hostel, null=True, blank=True, on_delete=models.SET_NULL, related_name="applications")
    preferred_room_type = models.CharField(max_length=15, choices=HostelRoom.RoomType.choices, default=HostelRoom.RoomType.DOUBLE)
    parent_name = models.CharField(max_length=150)
    parent_phone = models.CharField(max_length=20)
    emergency_contact_name = models.CharField(max_length=150)
    emergency_contact_phone = models.CharField(max_length=20)
    emergency_relationship = models.CharField(max_length=50, blank=True)
    blood_group = models.CharField(max_length=10, blank=True)
    medical_info = models.TextField(blank=True)
    dietary_preference = models.CharField(max_length=15, choices=DietaryPreference.choices, default=DietaryPreference.VEG)
    dietary_notes = models.CharField(max_length=255, blank=True)
    supporting_document = models.FileField(upload_to="hostel/applications/%Y/", blank=True, validators=[DOC_VALIDATOR])
    student_verified = models.BooleanField(default=False)
    fee_verified = models.BooleanField(default=False)
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.SUBMITTED, db_index=True)
    remarks = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="reviewed_hostel_applications")
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.application_no:
            self.application_no = f"HAPP{timezone.now():%y}{self.pk:05d}"
            super().save(update_fields=["application_no"])

    def __str__(self):
        return f"{self.application_no} - {self.student}"


class HostelAllocation(TimeStamped):
    class AllocationType(models.TextChoices):
        NEW = "new", "New Admission"
        RENEWAL = "renewal", "Renewal"
        ROOM_CHANGE = "room_change", "Room Change"
        TRANSFER = "transfer", "Hostel Transfer"

    class Status(models.TextChoices):
        ALLOCATED = "allocated", "Allocated (Pending Check-in)"
        CHECKED_IN = "checked_in", "Checked In"
        CHECKED_OUT = "checked_out", "Checked Out"
        TRANSFERRED = "transferred", "Transferred"
        CANCELLED = "cancelled", "Cancelled"

    class PaymentPlan(models.TextChoices):
        MONTHLY = "monthly", "Monthly Plan"
        ANNUAL = "annual", "Annual Advance Plan"

    admission_no = models.CharField(max_length=25, unique=True, blank=True)
    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="hostel_allocations")
    application = models.ForeignKey(HostelApplication, null=True, blank=True, on_delete=models.SET_NULL, related_name="allocations")
    hostel = models.ForeignKey(Hostel, on_delete=models.PROTECT, related_name="allocations")
    room = models.ForeignKey(HostelRoom, on_delete=models.PROTECT, related_name="allocations")
    bed = models.ForeignKey(HostelBed, on_delete=models.PROTECT, related_name="allocations")
    academic_year = models.CharField(max_length=9)
    allocation_type = models.CharField(max_length=15, choices=AllocationType.choices, default=AllocationType.NEW)
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.ALLOCATED, db_index=True)
    allocated_date = models.DateField(default=timezone.localdate)
    joining_date = models.DateField(default=timezone.localdate)
    first_billing_date = models.DateField(null=True, blank=True)
    billing_day = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(31)])
    next_due_date = models.DateField(null=True, blank=True)
    effective_exit_date = models.DateField(null=True, blank=True)
    check_in_at = models.DateTimeField(null=True, blank=True)
    expected_checkout_date = models.DateField(null=True, blank=True)
    check_out_at = models.DateTimeField(null=True, blank=True)
    monthly_rent = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    monthly_fee = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0"),
        help_text="Locked-in per-student monthly hostel room rent saved at admission.",
    )
    locked_mess_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    locked_security_deposit = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    locked_admission_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    locked_additional_charges = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    payment_plan = models.CharField(max_length=10, choices=PaymentPlan.choices, default=PaymentPlan.MONTHLY, db_index=True)
    annual_discount_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("10.00"))
    is_demo = models.BooleanField(default=False, db_index=True)
    allocated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="hostel_allocations_done")
    previous_allocation = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="next_allocations")
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["bed"],
                condition=Q(status__in=["allocated", "checked_in"]),
                name="unique_active_hostel_bed_alloc",
            ),
            models.UniqueConstraint(
                fields=["student"],
                condition=Q(status__in=["allocated", "checked_in"]),
                name="unique_active_hostel_student_alloc",
            ),
        ]

    def clean(self):
        if self.bed_id and self.room_id and self.bed.room_id != self.room_id:
            raise ValidationError("Selected bed does not belong to the selected room.")
        if self.room_id and self.hostel_id and self.room.hostel_id != self.hostel_id:
            raise ValidationError("Selected room does not belong to the selected hostel.")
        if self.student_id and self.hostel_id:
            gender = (self.student.gender or "").strip().lower()
            if gender == "male" and self.hostel.hostel_type == Hostel.HostelType.GIRLS:
                raise ValidationError("Male students cannot be allocated to a Girls Hostel.")
            if gender == "female" and self.hostel.hostel_type == Hostel.HostelType.BOYS:
                raise ValidationError("Female students cannot be allocated to a Boys Hostel.")

    def save(self, *args, **kwargs):
        if self.bed_id and not self.room_id:
            self.room = self.bed.room
        if self.room_id and not self.hostel_id:
            self.hostel = self.room.hostel
        if not self.monthly_fee and self.monthly_rent:
            self.monthly_fee = self.monthly_rent
        elif not self.monthly_rent and self.monthly_fee:
            self.monthly_rent = self.monthly_fee
        elif not self.monthly_rent and not self.monthly_fee and self.room_id:
            self.monthly_rent = self.room.monthly_rent
            self.monthly_fee = self.room.monthly_rent
        if self.joining_date and not self.first_billing_date:
            self.first_billing_date = self.joining_date
        if self.first_billing_date:
            self.billing_day = self.first_billing_date.day
        super().save(*args, **kwargs)
        if not self.admission_no:
            self.admission_no = f"HST{timezone.now():%y}{self.pk:05d}"
            super().save(update_fields=["admission_no"])

    @property
    def is_active(self):
        return self.status in (self.Status.ALLOCATED, self.Status.CHECKED_IN)

    def __str__(self):
        return f"{self.admission_no} · {self.student.roll_no} -> {self.bed.bed_code}"


class HostelChangeRequest(TimeStamped):
    class RequestType(models.TextChoices):
        ROOM_CHANGE = "room_change", "Room Change"
        TRANSFER = "transfer", "Hostel Transfer"
        RENEWAL = "renewal", "Hostel Renewal"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="hostel_change_requests")
    current_allocation = models.ForeignKey(HostelAllocation, on_delete=models.CASCADE, related_name="change_requests")
    request_type = models.CharField(max_length=15, choices=RequestType.choices, default=RequestType.ROOM_CHANGE)
    target_hostel = models.ForeignKey(Hostel, null=True, blank=True, on_delete=models.SET_NULL)
    target_room_type = models.CharField(max_length=15, choices=HostelRoom.RoomType.choices, blank=True)
    reason = models.TextField()
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.PENDING, db_index=True)
    reviewed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="reviewed_hostel_changes")
    remarks = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.student.roll_no} {self.get_request_type_display()} ({self.status})"


# --------------------------------------------------------------------------- 3. Hostel Staff & Duty
class HostelStaff(TimeStamped):
    class StaffRole(models.TextChoices):
        CHIEF_WARDEN = "chief_warden", "Chief Warden"
        WARDEN = "warden", "Hostel Warden"
        ASSISTANT_WARDEN = "assistant_warden", "Assistant Warden"
        SECURITY = "security", "Security Guard"
        MESS_MANAGER = "mess_manager", "Mess Manager"
        MESS_STAFF = "mess_staff", "Mess Staff"
        HOUSEKEEPING = "housekeeping", "Housekeeping Staff"
        MAINTENANCE = "maintenance", "Maintenance Staff"

    class Shift(models.TextChoices):
        MORNING = "morning", "Morning (06:00–14:00)"
        AFTERNOON = "afternoon", "Afternoon (14:00–22:00)"
        NIGHT = "night", "Night (22:00–06:00)"
        GENERAL = "general", "General (09:00–18:00)"
        ROTATIONAL = "rotational", "Rotational"

    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="hostel_staff_profiles")
    employee_code = models.CharField(max_length=20, unique=True)
    full_name = models.CharField(max_length=150)
    staff_role = models.CharField(max_length=20, choices=StaffRole.choices, db_index=True)
    hostel = models.ForeignKey(Hostel, null=True, blank=True, on_delete=models.SET_NULL, related_name="staff_members")
    phone = models.CharField(max_length=20)
    email = models.EmailField(blank=True)
    shift = models.CharField(max_length=15, choices=Shift.choices, default=Shift.GENERAL)
    duty_schedule = models.CharField(max_length=200, blank=True, help_text="e.g. Mon-Sat · Main Gate / Block A")
    responsibilities = models.TextField(blank=True)
    joining_date = models.DateField(default=timezone.localdate)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["hostel__name", "staff_role", "full_name"]
        verbose_name_plural = "hostel staff"

    def __str__(self):
        return f"{self.full_name} ({self.get_staff_role_display()})"


class HostelStaffAttendance(TimeStamped):
    STATUS = [("P", "Present"), ("A", "Absent"), ("L", "On Leave"), ("H", "Half Day")]
    staff = models.ForeignKey(HostelStaff, on_delete=models.CASCADE, related_name="attendance")
    date = models.DateField(default=timezone.localdate)
    status = models.CharField(max_length=1, choices=STATUS, default="P")
    check_in = models.TimeField(null=True, blank=True)
    check_out = models.TimeField(null=True, blank=True)
    notes = models.CharField(max_length=200, blank=True)

    class Meta:
        unique_together = ("staff", "date")
        ordering = ["-date", "staff__full_name"]

    def __str__(self):
        return f"{self.staff.full_name} {self.date} {self.status}"


# --------------------------------------------------------------------------- 4. Hostel Attendance
class HostelAttendance(TimeStamped):
    class SessionType(models.TextChoices):
        MORNING = "morning", "Morning"
        EVENING = "evening", "Evening"
        NIGHT = "night", "Night Roll Call"

    class Status(models.TextChoices):
        PRESENT = "present", "Present"
        ABSENT = "absent", "Absent"
        ON_LEAVE = "leave", "On Leave"
        LATE = "late", "Late Entry"

    class Method(models.TextChoices):
        MANUAL = "manual", "Manual"
        BIOMETRIC = "biometric", "Biometric"
        RFID = "rfid", "RFID"

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="hostel_attendance")
    allocation = models.ForeignKey(HostelAllocation, null=True, blank=True, on_delete=models.SET_NULL, related_name="attendance_records")
    hostel = models.ForeignKey(Hostel, on_delete=models.CASCADE, related_name="attendance_records")
    date = models.DateField(default=timezone.localdate, db_index=True)
    session_type = models.CharField(max_length=10, choices=SessionType.choices, default=SessionType.NIGHT, db_index=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PRESENT, db_index=True)
    method = models.CharField(max_length=12, choices=Method.choices, default=Method.MANUAL)
    check_in_time = models.TimeField(null=True, blank=True)
    is_late_entry = models.BooleanField(default=False)
    late_reason = models.CharField(max_length=255, blank=True)
    marked_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="marked_hostel_attendance")
    verified_by_warden = models.BooleanField(default=False)
    verified_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="verified_hostel_attendance")
    verified_at = models.DateTimeField(null=True, blank=True)
    remarks = models.CharField(max_length=255, blank=True)

    class Meta:
        unique_together = ("student", "date", "session_type")
        ordering = ["-date", "session_type", "student__roll_no"]

    def __str__(self):
        return f"{self.student.roll_no} {self.date} {self.session_type}: {self.status}"


# --------------------------------------------------------------------------- 5. Leave & Outpass
class HostelLeaveRequest(TimeStamped):
    class LeaveType(models.TextChoices):
        HOME = "home", "Home Leave"
        WEEKEND = "weekend", "Weekend Leave"
        MEDICAL = "medical", "Medical Leave"
        EMERGENCY = "emergency", "Emergency Leave"
        PERSONAL = "personal", "Personal Leave"
        OFFICIAL = "official", "Official College Leave"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending Warden Review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        OUT = "out", "Checked Out at Gate"
        RETURNED = "returned", "Returned"
        LATE_RETURN = "late_return", "Late Return"
        CANCELLED = "cancelled", "Cancelled"

    request_no = models.CharField(max_length=25, unique=True, blank=True)
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="hostel_leave_requests")
    allocation = models.ForeignKey(HostelAllocation, null=True, blank=True, on_delete=models.SET_NULL, related_name="leave_requests")
    hostel = models.ForeignKey(Hostel, on_delete=models.CASCADE, related_name="leave_requests")
    leave_type = models.CharField(max_length=15, choices=LeaveType.choices, default=LeaveType.HOME)
    from_date = models.DateTimeField()
    to_date = models.DateTimeField()
    reason = models.TextField()
    destination = models.CharField(max_length=200)
    parent_contact = models.CharField(max_length=20)
    supporting_document = models.FileField(upload_to="hostel/leaves/%Y/", blank=True, validators=[DOC_VALIDATOR])
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.PENDING, db_index=True)
    reviewed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="reviewed_hostel_leaves")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    warden_remarks = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.request_no:
            self.request_no = f"HLV{timezone.now():%y}{self.pk:05d}"
            super().save(update_fields=["request_no"])

    def __str__(self):
        return f"{self.request_no} · {self.student.roll_no} ({self.get_leave_type_display()})"


class HostelOutpass(TimeStamped):
    class PassType(models.TextChoices):
        LEAVE = "leave", "Leave Outpass"
        DAY = "day", "Day / Market Outpass"
        EMERGENCY = "emergency", "Emergency Outpass"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending Approval"
        APPROVED = "approved", "Approved (Gate Ready)"
        REJECTED = "rejected", "Rejected"
        EXITED = "exited", "Exited Gate"
        RETURNED = "returned", "Returned"
        OVERDUE = "overdue", "Late Return"

    pass_no = models.CharField(max_length=25, unique=True, blank=True)
    leave_request = models.OneToOneField(HostelLeaveRequest, null=True, blank=True, on_delete=models.CASCADE, related_name="outpass")
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="hostel_outpasses")
    hostel = models.ForeignKey(Hostel, on_delete=models.CASCADE, related_name="outpasses")
    pass_type = models.CharField(max_length=15, choices=PassType.choices, default=PassType.DAY)
    destination = models.CharField(max_length=200)
    reason = models.TextField(blank=True)
    expected_exit_at = models.DateTimeField()
    expected_return_at = models.DateTimeField()
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.PENDING, db_index=True)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="approved_outpasses")
    exit_verified_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="exit_verified_outpasses")
    actual_exit_at = models.DateTimeField(null=True, blank=True)
    return_verified_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="return_verified_outpasses")
    actual_return_at = models.DateTimeField(null=True, blank=True)
    is_late_return = models.BooleanField(default=False)
    late_minutes = models.PositiveIntegerField(default=0)
    security_remarks = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "hostel outpasses"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.pass_no:
            self.pass_no = f"OP{timezone.now():%y}{self.pk:05d}"
            super().save(update_fields=["pass_no"])

    def __str__(self):
        return f"{self.pass_no} · {self.student.roll_no}"


# --------------------------------------------------------------------------- 6. Visitor Management
class HostelVisitor(TimeStamped):
    class IdType(models.TextChoices):
        AADHAAR = "aadhaar", "Aadhaar Card"
        PAN = "pan", "PAN Card"
        DL = "dl", "Driving License"
        PASSPORT = "passport", "Passport"
        VOTER_ID = "voter_id", "Voter ID"
        OTHER = "other", "Other Govt/Org ID"

    class ApprovalStatus(models.TextChoices):
        PENDING = "pending", "Pending Approval"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Denied"
        CHECKED_IN = "checked_in", "Inside Hostel"
        CHECKED_OUT = "checked_out", "Checked Out"

    visitor_pass_no = models.CharField(max_length=25, unique=True, blank=True)
    hostel = models.ForeignKey(Hostel, on_delete=models.CASCADE, related_name="visitors")
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="hostel_visitors")
    visitor_name = models.CharField(max_length=150)
    mobile = models.CharField(max_length=20)
    id_type = models.CharField(max_length=20, choices=IdType.choices, default=IdType.AADHAAR)
    id_number = models.CharField(max_length=50)
    id_verified = models.BooleanField(default=False)
    relationship = models.CharField(max_length=60)
    purpose = models.CharField(max_length=255)
    is_authorized = models.BooleanField(default=False)
    approval_status = models.CharField(max_length=15, choices=ApprovalStatus.choices, default=ApprovalStatus.PENDING, db_index=True)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="approved_visitors")
    security_verified_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="verified_visitors")
    entry_at = models.DateTimeField(null=True, blank=True)
    exit_at = models.DateTimeField(null=True, blank=True)
    is_emergency = models.BooleanField(default=False)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.visitor_pass_no:
            self.visitor_pass_no = f"VIS{timezone.now():%y}{self.pk:05d}"
            super().save(update_fields=["visitor_pass_no"])

    def __str__(self):
        return f"{self.visitor_pass_no} · {self.visitor_name} -> {self.student.roll_no}"


# --------------------------------------------------------------------------- 7. Mess Management
class HostelMess(TimeStamped):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    hostel = models.ForeignKey(Hostel, null=True, blank=True, on_delete=models.SET_NULL, related_name="messes")
    manager = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="managed_messes")
    monthly_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("3500"))
    capacity = models.PositiveIntegerField(default=200)
    breakfast_time = models.CharField(max_length=40, default="07:30 – 09:00")
    lunch_time = models.CharField(max_length=40, default="12:30 – 14:15")
    snacks_time = models.CharField(max_length=40, default="17:00 – 18:00")
    dinner_time = models.CharField(max_length=40, default="19:30 – 21:15")
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name_plural = "hostel messes"
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.code})"


class HostelMessMenu(TimeStamped):
    DAYS = [(i, d) for i, d in enumerate(["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"])]

    mess = models.ForeignKey(HostelMess, on_delete=models.CASCADE, related_name="menus")
    menu_date = models.DateField(null=True, blank=True, db_index=True, help_text="Set for a specific daily menu override")
    day_of_week = models.PositiveSmallIntegerField(choices=DAYS, null=True, blank=True, help_text="Set for weekly recurring template")
    is_weekly_template = models.BooleanField(default=False, db_index=True)
    breakfast = models.TextField()
    lunch = models.TextField()
    evening_snacks = models.TextField(blank=True)
    dinner = models.TextField()
    special_notes = models.CharField(max_length=255, blank=True)
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-menu_date", "day_of_week"]

    def clean(self):
        if not self.is_weekly_template and not self.menu_date:
            raise ValidationError("Daily menu must have a menu date.")
        if self.is_weekly_template and self.day_of_week is None:
            raise ValidationError("Weekly template must specify a day of week.")

    def __str__(self):
        if self.is_weekly_template and self.day_of_week is not None:
            return f"{self.mess.code} Weekly {self.get_day_of_week_display()}"
        return f"{self.mess.code} Menu {self.menu_date}"


class HostelMealAttendance(TimeStamped):
    class MealType(models.TextChoices):
        BREAKFAST = "breakfast", "Breakfast"
        LUNCH = "lunch", "Lunch"
        SNACKS = "snacks", "Evening Snacks"
        DINNER = "dinner", "Dinner"

    mess = models.ForeignKey(HostelMess, on_delete=models.CASCADE, related_name="meal_attendance")
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="meal_attendance")
    date = models.DateField(default=timezone.localdate, db_index=True)
    meal_type = models.CharField(max_length=12, choices=MealType.choices)
    food_preference = models.CharField(
        max_length=15, choices=HostelApplication.DietaryPreference.choices, default=HostelApplication.DietaryPreference.VEG
    )
    attended = models.BooleanField(default=True)
    marked_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        unique_together = ("student", "date", "meal_type")
        ordering = ["-date", "meal_type"]

    def __str__(self):
        return f"{self.student.roll_no} {self.date} {self.meal_type}"


class HostelMessFeedback(TimeStamped):
    mess = models.ForeignKey(HostelMess, on_delete=models.CASCADE, related_name="feedbacks")
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="mess_feedbacks")
    date = models.DateField(default=timezone.localdate)
    meal_type = models.CharField(max_length=12, choices=HostelMealAttendance.MealType.choices, default=HostelMealAttendance.MealType.LUNCH)
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    comment = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.mess.code} {self.rating}/5 by {self.student.roll_no}"


class HostelMessExpense(TimeStamped):
    class ExpenseCategory(models.TextChoices):
        GROCERIES = "groceries", "Groceries & Grains"
        VEGETABLES = "vegetables", "Vegetables & Fruits"
        DAIRY = "dairy", "Dairy & Bakery"
        FUEL = "fuel", "LPG / Fuel"
        UTILITIES = "utilities", "Utilities & Equipment"
        OTHER = "other", "Other"

    mess = models.ForeignKey(HostelMess, on_delete=models.CASCADE, related_name="expenses")
    date = models.DateField(default=timezone.localdate, db_index=True)
    category = models.CharField(max_length=20, choices=ExpenseCategory.choices, default=ExpenseCategory.GROCERIES)
    description = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    bill_no = models.CharField(max_length=60, blank=True)
    recorded_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-date", "-created_at"]

    def __str__(self):
        return f"{self.mess.code} {self.date} ₹{self.amount}"


# --------------------------------------------------------------------------- 8. Complaints & Maintenance
class HostelComplaint(TimeStamped):
    class Category(models.TextChoices):
        ELECTRICAL = "electrical", "Electrical"
        PLUMBING = "plumbing", "Plumbing"
        CLEANING = "cleaning", "Cleaning"
        WIFI = "wifi", "Wi-Fi"
        FURNITURE = "furniture", "Furniture"
        ROOM_MAINT = "room_maintenance", "Room Maintenance"
        WATER = "water_supply", "Water Supply"
        WASHROOM = "washroom", "Washroom"
        MESS = "mess", "Mess"
        SECURITY = "security", "Security"
        OTHER = "other", "Other"

    class Priority(models.TextChoices):
        LOW = "low", "Low"
        MEDIUM = "medium", "Medium"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    class Status(models.TextChoices):
        SUBMITTED = "submitted", "Submitted"
        UNDER_REVIEW = "under_review", "Warden Review"
        ASSIGNED = "assigned", "Staff Assigned"
        IN_PROGRESS = "in_progress", "Work in Progress"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"
        REJECTED = "rejected", "Rejected"

    ticket_no = models.CharField(max_length=25, unique=True, blank=True)
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="hostel_complaints")
    hostel = models.ForeignKey(Hostel, on_delete=models.CASCADE, related_name="complaints")
    room = models.ForeignKey(HostelRoom, null=True, blank=True, on_delete=models.SET_NULL, related_name="complaints")
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.ROOM_MAINT, db_index=True)
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.MEDIUM, db_index=True)
    subject = models.CharField(max_length=200)
    description = models.TextField()
    attachment = models.FileField(upload_to="hostel/complaints/%Y/", blank=True, validators=[DOC_VALIDATOR])
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUBMITTED, db_index=True)
    reviewed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="reviewed_hostel_complaints")
    assigned_to = models.ForeignKey(HostelStaff, null=True, blank=True, on_delete=models.SET_NULL, related_name="assigned_complaints")
    deadline = models.DateField(null=True, blank=True)
    resolution_notes = models.TextField(blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    student_rating = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(5)])
    student_feedback = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.ticket_no:
            self.ticket_no = f"CMP{timezone.now():%y}{self.pk:05d}"
            super().save(update_fields=["ticket_no"])

    def __str__(self):
        return f"{self.ticket_no} · {self.subject}"


class HostelMaintenance(TimeStamped):
    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        IN_PROGRESS = "in_progress", "In Progress"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    work_order_no = models.CharField(max_length=25, unique=True, blank=True)
    complaint = models.ForeignKey(HostelComplaint, null=True, blank=True, on_delete=models.SET_NULL, related_name="maintenance_logs")
    hostel = models.ForeignKey(Hostel, on_delete=models.CASCADE, related_name="maintenance_tasks")
    room = models.ForeignKey(HostelRoom, null=True, blank=True, on_delete=models.SET_NULL, related_name="maintenance_tasks")
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=20, choices=HostelComplaint.Category.choices, default=HostelComplaint.Category.ROOM_MAINT)
    assigned_staff = models.ForeignKey(HostelStaff, null=True, blank=True, on_delete=models.SET_NULL, related_name="maintenance_tasks")
    scheduled_date = models.DateField(default=timezone.localdate)
    deadline = models.DateField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.SCHEDULED, db_index=True)
    estimated_cost = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    actual_cost = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    remarks = models.TextField(blank=True)

    class Meta:
        ordering = ["-scheduled_date", "-created_at"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.work_order_no:
            self.work_order_no = f"MNT{timezone.now():%y}{self.pk:05d}"
            super().save(update_fields=["work_order_no"])

    def __str__(self):
        return f"{self.work_order_no} · {self.title}"


# --------------------------------------------------------------------------- 9. Hostel Fees & Finance
class HostelRoomFeeConfig(TimeStamped):
    """Per-student monthly fee configuration by AC/Non-AC & room sharing type (Single, 2, 3, 4 Sharing)."""
    class SharingType(models.TextChoices):
        SINGLE = "single", "Single Sharing"
        DOUBLE = "double", "2 Sharing"
        TRIPLE = "triple", "3 Sharing"
        FOUR = "four", "4 Sharing"

    hostel = models.ForeignKey(
        Hostel, null=True, blank=True, on_delete=models.CASCADE, related_name="room_fee_configs",
        help_text="Leave blank for institution-wide default; hostel-specific overrides default.",
    )
    academic_year = models.CharField(max_length=9, blank=True, default="", db_index=True)
    room_category = models.CharField(
        max_length=10, choices=HostelRoom.AcCategory.choices, default=HostelRoom.AcCategory.NON_AC, db_index=True
    )
    room_type = models.CharField(max_length=15, choices=SharingType.choices, db_index=True)
    monthly_fee = models.DecimalField("Monthly Room Rent per Student (₹)", max_digits=10, decimal_places=2)
    mess_fee = models.DecimalField("Monthly Mess Fee per Student (₹)", max_digits=10, decimal_places=2, default=Decimal("0"))
    room_capacity = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(30)])
    security_deposit = models.DecimalField("Refundable Security Deposit (₹)", max_digits=10, decimal_places=2, default=Decimal("0"))
    admission_fee = models.DecimalField("Admission Fee (₹)", max_digits=10, decimal_places=2, default=Decimal("0"))
    additional_charges = models.DecimalField("Additional Charges (₹)", max_digits=10, decimal_places=2, default=Decimal("0"))
    annual_discount_percent = models.DecimalField(
        "Annual Advance Discount (%)", max_digits=5, decimal_places=2, default=Decimal("10.00"),
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    effective_date = models.DateField(default=timezone.localdate, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="updated_room_fee_configs")

    class Meta:
        ordering = ["-effective_date", "-updated_at", "room_category", "room_type"]

    def __str__(self):
        scope = self.hostel.code if self.hostel_id else "All Hostels"
        return (
            f"{scope} · {self.get_room_category_display()} · {self.get_room_type_display()}: "
            f"Rent ₹{self.monthly_fee}/mo + Mess ₹{self.mess_fee}/mo (eff. {self.effective_date})"
        )


class HostelFeeStructure(TimeStamped):
    class BillingCycle(models.TextChoices):
        SEMESTER = "semester", "Semester"
        TERM = "term", "Term"
        ANNUAL = "annual", "Yearly"
        MONTHLY = "monthly", "Monthly"

    name = models.CharField(max_length=120)
    hostel = models.ForeignKey(Hostel, null=True, blank=True, on_delete=models.CASCADE, related_name="fee_structures")
    room_category = models.CharField(
        max_length=10, choices=HostelRoom.AcCategory.choices, default=HostelRoom.AcCategory.NON_AC, db_index=True
    )
    room_type = models.CharField(max_length=15, choices=HostelRoom.RoomType.choices, default=HostelRoom.RoomType.DOUBLE)
    academic_year = models.CharField(max_length=9)
    billing_cycle = models.CharField(max_length=15, choices=BillingCycle.choices, default=BillingCycle.SEMESTER)
    admission_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    room_rent = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    mess_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    security_deposit = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    electricity_charges = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    maintenance_charges = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    other_charges = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    annual_discount_percent = models.DecimalField(
        "Annual Advance Discount (%)", max_digits=5, decimal_places=2, default=Decimal("10.00"),
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["-academic_year", "room_category", "name"]

    @property
    def total(self):
        return (
            self.admission_fee + self.room_rent + self.mess_fee + self.security_deposit
            + self.electricity_charges + self.maintenance_charges + self.other_charges
        )

    @property
    def sharing_label(self):
        return dict(HostelRoomFeeConfig.SharingType.choices).get(self.room_type, self.get_room_type_display())

    def __str__(self):
        scope = self.hostel.code if self.hostel_id else "All Hostels"
        return f"{self.name} ({scope} · {self.get_room_category_display()} · {self.sharing_label} · {self.academic_year} · {self.get_billing_cycle_display()} · ₹{self.total})"


class HostelFee(TimeStamped):
    class FeeCategory(models.TextChoices):
        MONTHLY = "monthly", "Monthly Hostel Fee"
        COMPOSITE = "composite", "Hostel Package"
        ADMISSION = "admission", "Hostel Admission Fee"
        ROOM_RENT = "room_rent", "Room Rent"
        MESS = "mess", "Mess Fee"
        SECURITY_DEPOSIT = "security_deposit", "Security Deposit"
        ELECTRICITY = "electricity", "Electricity Charges"
        MAINTENANCE = "maintenance", "Maintenance Charges"
        FINE = "fine", "Fine / Recovery Charge"
        OTHER = "other", "Other Approved Charges"

    fee_no = models.CharField(max_length=25, unique=True, blank=True)
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="hostel_fees")
    allocation = models.ForeignKey(HostelAllocation, null=True, blank=True, on_delete=models.SET_NULL, related_name="fees")
    fee_structure = models.ForeignKey(HostelFeeStructure, null=True, blank=True, on_delete=models.SET_NULL)
    invoice = models.OneToOneField(Invoice, null=True, blank=True, on_delete=models.SET_NULL, related_name="hostel_fee")
    academic_year = models.CharField(max_length=9)
    billing_label = models.CharField(max_length=80, help_text="e.g. Dec 2026 or 2026-27 Sem 1")
    billing_month = models.DateField(null=True, blank=True, db_index=True, help_text="First day of billed month")
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    is_prorated = models.BooleanField(default=False)
    fee_category = models.CharField(max_length=20, choices=FeeCategory.choices, default=FeeCategory.COMPOSITE)
    admission_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    room_rent = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    mess_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    security_deposit = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    electricity_charges = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    maintenance_charges = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    other_charges = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    fine_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    concession = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    payment_plan = models.CharField(
        max_length=10, choices=HostelAllocation.PaymentPlan.choices, default=HostelAllocation.PaymentPlan.MONTHLY, db_index=True
    )
    annual_discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    scholarship_discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    due_date = models.DateField()
    notes = models.CharField(max_length=255, blank=True)
    adjustment_notes = models.CharField(max_length=255, blank=True)
    last_reminder_sent_on = models.DateField(null=True, blank=True)
    last_reminder_stage = models.CharField(max_length=20, blank=True)
    is_demo = models.BooleanField(default=False, db_index=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-due_date", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["student", "billing_month"],
                condition=Q(billing_month__isnull=False, fee_category="monthly"),
                name="unique_student_monthly_hostel_fee",
            ),
        ]

    @property
    def gross(self):
        return (
            self.admission_fee + self.room_rent + self.mess_fee + self.security_deposit
            + self.electricity_charges + self.maintenance_charges + self.other_charges + self.fine_amount
        )

    @property
    def ancillary_charges(self):
        return (
            self.admission_fee + self.security_deposit + self.electricity_charges
            + self.maintenance_charges + self.other_charges + self.fine_amount
        )

    @property
    def total_discount(self):
        return self.concession + self.annual_discount_amount + self.scholarship_discount_amount

    @property
    def net(self):
        return max(self.gross - self.total_discount, Decimal("0"))

    @property
    def paid(self):
        if self.invoice_id:
            return self.invoice.paid
        return Decimal("0")

    @property
    def balance(self):
        if self.invoice_id:
            return self.invoice.balance
        return self.net

    @property
    def status(self):
        if self.balance <= 0:
            return "Paid"
        if self.due_date < timezone.localdate():
            return "Overdue"
        return "Partially Paid" if self.paid > 0 else "Pending"

    def ensure_invoice(self):
        """Create or update the linked cms.Invoice so existing payment/receipt/refund workflows work seamlessly."""
        if self.invoice_id:
            inv = self.invoice
            inv.other_fee = self.gross
            inv.concession = self.total_discount
            inv.due_date = self.due_date
            inv.save(update_fields=["other_fee", "concession", "due_date", "updated_at"])
            return inv
        inv = Invoice.objects.create(
            student=self.student,
            semester=0,
            tuition_fee=Decimal("0"),
            exam_fee=Decimal("0"),
            other_fee=self.gross,
            concession=self.total_discount,
            due_date=self.due_date,
        )
        self.invoice = inv
        self.save(update_fields=["invoice"])
        return inv

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.fee_no:
            self.fee_no = f"HFEE{timezone.now():%y}{self.pk:05d}"
            super().save(update_fields=["fee_no"])

    def __str__(self):
        return f"{self.fee_no} · {self.student.roll_no} ({self.billing_label})"


class HostelPayment(TimeStamped):
    """Links a HostelFee directly to the shared cms.Payment record (no duplicate payment rows)."""
    hostel_fee = models.ForeignKey(HostelFee, on_delete=models.CASCADE, related_name="hostel_payments")
    payment = models.OneToOneField(Payment, on_delete=models.CASCADE, related_name="hostel_payment")
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def amount(self):
        return self.payment.amount

    @property
    def receipt_no(self):
        return self.payment.receipt_no

    @property
    def status(self):
        return self.payment.status

    def __str__(self):
        return f"{self.hostel_fee.fee_no} -> {self.payment}"


def sync_hostel_payment_from_cms(sender, instance, **kwargs):
    """Whenever a cms.Payment succeeds on an invoice linked to a HostelFee, ensure HostelPayment exists."""
    if instance.status == "success" and instance.invoice_id:
        hf = HostelFee.objects.filter(invoice_id=instance.invoice_id).first()
        if hf:
            HostelPayment.objects.get_or_create(payment=instance, defaults={"hostel_fee": hf})


class HostelFeeAdjustment(TimeStamped):
    class AdjustmentType(models.TextChoices):
        PRORATION_CREDIT = "proration_credit", "Exit / Mid-cycle Proration Credit"
        ROOM_CHANGE_DIFF = "room_change_diff", "Room Change Fee Adjustment"
        WAIVER = "waiver", "Fee Waiver / Concession"
        SURCHARGE = "surcharge", "Additional Charge / Fine"
        REFUND_NOTE = "refund_note", "Refund Adjustment"

    hostel_fee = models.ForeignKey(HostelFee, on_delete=models.CASCADE, related_name="adjustments")
    adjustment_type = models.CharField(max_length=20, choices=AdjustmentType.choices)
    amount = models.DecimalField(max_digits=10, decimal_places=2, help_text="Positive for charge, negative or credit via concession")
    reason = models.CharField(max_length=255)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.hostel_fee.fee_no} {self.get_adjustment_type_display()} ₹{self.amount}"


class HostelFeeReminderSetting(TimeStamped):
    is_enabled = models.BooleanField(default=True)
    days_before_due = models.PositiveSmallIntegerField(default=5, help_text="Send reminder X days before due date")
    send_on_due_date = models.BooleanField(default=True)
    days_after_due = models.PositiveSmallIntegerField(default=3, help_text="Send overdue reminder X days after due date")
    notify_parents = models.BooleanField(default=True)
    send_email = models.BooleanField(default=True)
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return f"Reminders (before={self.days_before_due}d, on_due={self.send_on_due_date}, after={self.days_after_due}d)"


class HostelDiscountRequest(TimeStamped):
    class DiscountType(models.TextChoices):
        SCHOLARSHIP = "scholarship", "Scholarship"
        MERIT = "merit", "Merit Discount"
        SIBLING = "sibling", "Sibling Concession"
        FINANCIAL_AID = "financial_aid", "Financial Aid"
        SPECIAL = "special", "Special Admin Discount"

    class CalcMode(models.TextChoices):
        PERCENT = "percent", "Percentage (%)"
        FLAT = "flat", "Flat Amount (₹)"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending Admin Approval"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="hostel_discount_requests")
    hostel_fee = models.ForeignKey(HostelFee, null=True, blank=True, on_delete=models.CASCADE, related_name="discount_requests")
    allocation = models.ForeignKey(HostelAllocation, null=True, blank=True, on_delete=models.SET_NULL, related_name="discount_requests")
    discount_type = models.CharField(max_length=20, choices=DiscountType.choices, default=DiscountType.SCHOLARSHIP)
    calc_mode = models.CharField(max_length=10, choices=CalcMode.choices, default=CalcMode.PERCENT)
    value = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    approved_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    reason = models.TextField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    requested_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="requested_hostel_discounts")
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="approved_hostel_discounts")
    approved_at = models.DateTimeField(null=True, blank=True)
    remarks = models.CharField(max_length=255, blank=True)
    is_demo = models.BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.student.roll_no} {self.get_discount_type_display()} ({self.status})"


# --------------------------------------------------------------------------- 10. Rules, Discipline & Notices
class HostelRule(TimeStamped):
    class Category(models.TextChoices):
        ENTRY_EXIT = "entry_exit", "A. Entry and Exit Rules"
        ATTENDANCE = "attendance", "B. Attendance Rules"
        LEAVE = "leave", "C. Leave Rules"
        VISITOR = "visitor", "D. Visitor Rules"
        DISCIPLINE = "discipline", "E. Discipline Rules"
        ROOM = "room", "F. Room Rules"
        MESS = "mess", "G. Mess Rules"
        SAFETY = "safety", "H. Safety and Security"
        STUDY = "study", "I. Study and Quiet Hours"
        PROPERTY = "property", "J. Property and Damage"
        PROHIBITED = "prohibited", "K. Prohibited Activities"
        PENALTIES = "penalties", "L. Penalties and Disciplinary Actions"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        INACTIVE = "inactive", "Inactive"

    hostel = models.ForeignKey(
        Hostel, null=True, blank=True, on_delete=models.CASCADE, related_name="rules",
        help_text="Leave blank for institution-wide hostel rules."
    )
    category = models.CharField(max_length=20, choices=Category.choices, db_index=True)
    title = models.CharField(max_length=200)
    description = models.TextField()
    timing_or_limit = models.CharField(max_length=120, blank=True, help_text="Configured timing, grace limit, or threshold")
    default_penalty = models.CharField(max_length=150, blank=True, help_text="Approved policy penalty (optional)")
    display_order = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.DRAFT, db_index=True)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="approved_hostel_rules")
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["category", "display_order", "id"]

    def __str__(self):
        return f"[{self.get_category_display()}] {self.title}"


class HostelDisciplinaryRecord(TimeStamped):
    class ActionTaken(models.TextChoices):
        NONE = "none", "Under Review"
        VERBAL_WARNING = "verbal_warning", "Verbal Warning"
        WRITTEN_WARNING = "written_warning", "Written Warning"
        PARENT_NOTIFICATION = "parent_notification", "Parent Notification"
        FINE = "fine", "Fine (Approved Policy)"
        DISCIPLINARY_REVIEW = "disciplinary_review", "Disciplinary Review"
        TEMP_RESTRICTION = "temp_restriction", "Temporary Hostel Restriction"
        INSTITUTIONAL_ACTION = "institutional_action", "Further Institutional Disciplinary Action"

    class ResolutionStatus(models.TextChoices):
        OPEN = "open", "Open"
        UNDER_REVIEW = "under_review", "Under Review"
        ACTION_TAKEN = "action_taken", "Action Taken"
        APPEALED = "appealed", "Appeal Submitted"
        RESOLVED = "resolved", "Resolved"

    case_no = models.CharField(max_length=25, unique=True, blank=True)
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="hostel_disciplinary_records")
    hostel = models.ForeignKey(Hostel, null=True, blank=True, on_delete=models.SET_NULL, related_name="disciplinary_records")
    rule = models.ForeignKey(HostelRule, null=True, blank=True, on_delete=models.SET_NULL, related_name="incidents")
    incident_date = models.DateField(default=timezone.localdate)
    incident_description = models.TextField()
    evidence = models.FileField(upload_to="hostel/disciplinary/%Y/", blank=True, validators=[DOC_VALIDATOR])
    reported_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="reported_hostel_incidents")
    reviewed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="reviewed_hostel_incidents")
    action_taken = models.CharField(max_length=30, choices=ActionTaken.choices, default=ActionTaken.NONE)
    fine_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    parent_notified = models.BooleanField(default=False)
    parent_notified_at = models.DateTimeField(null=True, blank=True)
    resolution_status = models.CharField(max_length=20, choices=ResolutionStatus.choices, default=ResolutionStatus.OPEN, db_index=True)
    appeal_text = models.TextField(blank=True)
    appeal_submitted_at = models.DateTimeField(null=True, blank=True)
    appeal_decision = models.TextField(blank=True)
    appeal_reviewed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="reviewed_hostel_appeals")

    class Meta:
        ordering = ["-incident_date", "-created_at"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.case_no:
            self.case_no = f"DISC{timezone.now():%y}{self.pk:05d}"
            super().save(update_fields=["case_no"])

    def __str__(self):
        return f"{self.case_no} · {self.student.roll_no}"


class HostelNotice(TimeStamped):
    class Category(models.TextChoices):
        GENERAL = "general", "Hostel Notice"
        EMERGENCY = "emergency", "Emergency Announcement"
        MESS = "mess", "Mess Update"
        HOLIDAY = "holiday", "Holiday Notice"
        MAINTENANCE = "maintenance", "Maintenance Alert"
        RULE_UPDATE = "rule_update", "Rule Update"
        FEE_REMINDER = "fee_reminder", "Fee Reminder"

    title = models.CharField(max_length=200)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.GENERAL, db_index=True)
    hostel = models.ForeignKey(Hostel, null=True, blank=True, on_delete=models.CASCADE, related_name="notices")
    body = models.TextField()
    attachment = models.FileField(upload_to="hostel/notices/%Y/", blank=True, validators=[DOC_VALIDATOR])
    is_emergency = models.BooleanField(default=False, db_index=True)
    is_published = models.BooleanField(default=True, db_index=True)
    expires_on = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="hostel_notices")

    class Meta:
        ordering = ["-is_emergency", "-created_at"]

    def __str__(self):
        return self.title
