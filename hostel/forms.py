from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone

from accounts.models import Role
from cms.forms import DateInput, TimeInput, current_academic_year
from cms.models import Student

from . import models as m

User = get_user_model()


class DateTimeInput(forms.DateTimeInput):
    input_type = "datetime-local"

    def __init__(self, attrs=None):
        super().__init__(attrs=attrs, format="%Y-%m-%dT%H:%M")


class HostelForm(forms.ModelForm):
    class Meta:
        model = m.Hostel
        fields = [
            "code", "name", "hostel_type", "capacity", "chief_warden", "warden",
            "contact_phone", "contact_email", "curfew_time", "late_return_grace_minutes",
            "address", "description", "is_active",
        ]
        widgets = {
            "curfew_time": TimeInput(),
            "address": forms.Textarea(attrs={"rows": 2}),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["chief_warden"].queryset = User.objects.filter(
            role__in=[Role.CHIEF_WARDEN, Role.HOSTEL_ADMIN, Role.SUPERADMIN, Role.PRINCIPAL]
        )
        self.fields["warden"].queryset = User.objects.filter(
            role__in=[Role.WARDEN, Role.CHIEF_WARDEN, Role.HOSTEL_ADMIN, Role.SUPERADMIN]
        )


class HostelBlockForm(forms.ModelForm):
    class Meta:
        model = m.HostelBlock
        fields = ["hostel", "code", "name", "warden", "description", "is_active"]
        widgets = {"description": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, hostels_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if hostels_qs is not None:
            self.fields["hostel"].queryset = hostels_qs
        self.fields["warden"].queryset = User.objects.filter(
            role__in=[Role.WARDEN, Role.CHIEF_WARDEN, Role.HOSTEL_ADMIN, Role.SUPERADMIN]
        )


class HostelFloorForm(forms.ModelForm):
    class Meta:
        model = m.HostelFloor
        fields = ["block", "floor_number", "label", "is_active"]

    def __init__(self, *args, hostels_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if hostels_qs is not None:
            self.fields["block"].queryset = m.HostelBlock.objects.filter(hostel__in=hostels_qs).select_related("hostel")


class HostelRoomForm(forms.ModelForm):
    auto_create_beds = forms.BooleanField(
        required=False, initial=True, label="Auto-create bed records up to room capacity"
    )

    class Meta:
        model = m.HostelRoom
        fields = [
            "floor", "room_number", "room_code", "category", "room_type",
            "capacity", "monthly_rent", "facilities", "status",
        ]
        labels = {"category": "AC / Non-AC Category"}
        widgets = {"facilities": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, hostels_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if hostels_qs is not None:
            self.fields["floor"].queryset = m.HostelFloor.objects.filter(
                block__hostel__in=hostels_qs
            ).select_related("block", "block__hostel")
        self.fields["category"].choices = list(m.HostelRoom.RoomCategory.choices)
        if not (self.instance and self.instance.pk):
            self.fields["category"].initial = m.HostelRoom.AcCategory.NON_AC


class HostelBedForm(forms.ModelForm):
    class Meta:
        model = m.HostelBed
        fields = ["room", "bed_number", "status", "notes"]

    def __init__(self, *args, hostels_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if hostels_qs is not None:
            self.fields["room"].queryset = m.HostelRoom.objects.filter(hostel__in=hostels_qs).select_related("hostel", "block")


class HostelApplicationForm(forms.ModelForm):
    class Meta:
        model = m.HostelApplication
        fields = [
            "academic_year", "preferred_hostel", "preferred_room_type",
            "parent_name", "parent_phone", "emergency_contact_name", "emergency_contact_phone",
            "emergency_relationship", "blood_group", "medical_info",
            "dietary_preference", "dietary_notes", "supporting_document",
        ]
        widgets = {"medical_info": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, student=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["academic_year"].initial = current_academic_year()
        qs = m.Hostel.objects.filter(is_active=True)
        if student and student.gender:
            g = student.gender.strip().lower()
            if g == "male":
                qs = qs.exclude(hostel_type=m.Hostel.HostelType.GIRLS)
            elif g == "female":
                qs = qs.exclude(hostel_type=m.Hostel.HostelType.BOYS)
        self.fields["preferred_hostel"].queryset = qs
        if student and not self.instance.pk:
            if student.parent:
                self.fields["parent_name"].initial = student.parent.display_name
                self.fields["parent_phone"].initial = student.parent.phone


class AdminHostelApplicationForm(HostelApplicationForm):
    student = forms.ModelChoiceField(queryset=Student.objects.filter(is_active=True).select_related("user"))

    class Meta(HostelApplicationForm.Meta):
        fields = ["student"] + HostelApplicationForm.Meta.fields


class AllocateBedForm(forms.Form):
    student = forms.ModelChoiceField(
        queryset=Student.objects.filter(is_active=True).exclude(roll_no__startswith="DEMO-").select_related("user")
    )
    bed = forms.ModelChoiceField(queryset=m.HostelBed.objects.none())
    academic_year = forms.CharField(max_length=9, initial=current_academic_year)
    joining_date = forms.DateField(widget=DateInput(), initial=timezone.localdate)
    payment_plan = forms.ChoiceField(choices=m.HostelAllocation.PaymentPlan.choices, initial="monthly")
    allocation_type = forms.ChoiceField(choices=m.HostelAllocation.AllocationType.choices, initial="new")
    check_in_now = forms.BooleanField(required=False, initial=True, label="Mark student as checked in immediately")
    generate_first_invoice = forms.BooleanField(
        required=False, initial=True, label="Generate first hostel invoice on admission"
    )
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, hostels_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        beds = m.HostelBed.objects.filter(
            is_occupied=False,
            status=m.HostelBed.Status.AVAILABLE,
            room__hostel__is_demo=False,
            room__status__in=[m.HostelRoom.Status.AVAILABLE, m.HostelRoom.Status.OCCUPIED],
        ).select_related("room", "room__hostel", "room__block")
        if hostels_qs is not None:
            beds = beds.filter(room__hostel__in=hostels_qs)
        self.fields["bed"].queryset = beds


class HostelChangeRequestForm(forms.ModelForm):
    class Meta:
        model = m.HostelChangeRequest
        fields = ["request_type", "target_hostel", "target_room_type", "reason"]
        widgets = {"reason": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["target_hostel"].queryset = m.Hostel.objects.filter(is_active=True)


class HostelLeaveRequestForm(forms.ModelForm):
    class Meta:
        model = m.HostelLeaveRequest
        fields = ["leave_type", "from_date", "to_date", "destination", "parent_contact", "reason", "supporting_document"]
        widgets = {
            "from_date": DateTimeInput(),
            "to_date": DateTimeInput(),
            "reason": forms.Textarea(attrs={"rows": 3}),
        }

    def clean(self):
        data = super().clean()
        if data.get("from_date") and data.get("to_date") and data["to_date"] <= data["from_date"]:
            raise forms.ValidationError("Return / To date & time must be after departure / From date & time.")
        return data


class HostelOutpassForm(forms.ModelForm):
    class Meta:
        model = m.HostelOutpass
        fields = ["pass_type", "destination", "expected_exit_at", "expected_return_at", "reason"]
        widgets = {
            "expected_exit_at": DateTimeInput(),
            "expected_return_at": DateTimeInput(),
            "reason": forms.Textarea(attrs={"rows": 2}),
        }

    def clean(self):
        data = super().clean()
        if data.get("expected_exit_at") and data.get("expected_return_at") and data["expected_return_at"] <= data["expected_exit_at"]:
            raise forms.ValidationError("Expected return time must be after expected exit time.")
        return data


class HostelVisitorForm(forms.ModelForm):
    class Meta:
        model = m.HostelVisitor
        fields = [
            "hostel", "student", "visitor_name", "mobile", "id_type", "id_number",
            "id_verified", "relationship", "purpose", "is_emergency", "notes",
        ]
        widgets = {"notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, hostels_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if hostels_qs is not None:
            self.fields["hostel"].queryset = hostels_qs
        active_students = m.HostelAllocation.objects.filter(status__in=["allocated", "checked_in"]).values_list("student_id", flat=True)
        self.fields["student"].queryset = Student.objects.filter(id__in=active_students).select_related("user")


class HostelMessForm(forms.ModelForm):
    class Meta:
        model = m.HostelMess
        fields = ["code", "name", "hostel", "manager", "monthly_fee", "capacity", "breakfast_time", "lunch_time", "snacks_time", "dinner_time", "is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["manager"].queryset = User.objects.filter(
            role__in=[Role.MESS_MANAGER, Role.HOSTEL_ADMIN, Role.WARDEN, Role.CHIEF_WARDEN, Role.SUPERADMIN]
        )


class HostelMessMenuForm(forms.ModelForm):
    class Meta:
        model = m.HostelMessMenu
        fields = ["mess", "is_weekly_template", "day_of_week", "menu_date", "breakfast", "lunch", "evening_snacks", "dinner", "special_notes"]
        widgets = {
            "menu_date": DateInput(),
            "breakfast": forms.Textarea(attrs={"rows": 2}),
            "lunch": forms.Textarea(attrs={"rows": 2}),
            "evening_snacks": forms.Textarea(attrs={"rows": 2}),
            "dinner": forms.Textarea(attrs={"rows": 2}),
        }


class HostelMessFeedbackForm(forms.ModelForm):
    class Meta:
        model = m.HostelMessFeedback
        fields = ["mess", "date", "meal_type", "rating", "comment"]
        widgets = {"date": DateInput(), "comment": forms.Textarea(attrs={"rows": 2})}


class HostelMessExpenseForm(forms.ModelForm):
    class Meta:
        model = m.HostelMessExpense
        fields = ["mess", "date", "category", "description", "amount", "bill_no"]
        widgets = {"date": DateInput()}


class HostelComplaintForm(forms.ModelForm):
    class Meta:
        model = m.HostelComplaint
        fields = ["category", "priority", "subject", "description", "attachment"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class HostelMaintenanceForm(forms.ModelForm):
    class Meta:
        model = m.HostelMaintenance
        fields = [
            "hostel", "room", "complaint", "title", "category", "assigned_staff",
            "scheduled_date", "deadline", "status", "estimated_cost", "actual_cost", "remarks",
        ]
        widgets = {"scheduled_date": DateInput(), "deadline": DateInput(), "remarks": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, hostels_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if hostels_qs is not None:
            self.fields["hostel"].queryset = hostels_qs
            self.fields["room"].queryset = m.HostelRoom.objects.filter(hostel__in=hostels_qs)
        self.fields["assigned_staff"].queryset = m.HostelStaff.objects.filter(is_active=True)


class HostelStaffForm(forms.ModelForm):
    class Meta:
        model = m.HostelStaff
        fields = [
            "user", "employee_code", "full_name", "staff_role", "hostel",
            "phone", "email", "shift", "duty_schedule", "responsibilities", "joining_date", "is_active",
        ]
        widgets = {"joining_date": DateInput(), "responsibilities": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, hostels_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if hostels_qs is not None:
            self.fields["hostel"].queryset = hostels_qs
        self.fields["user"].queryset = User.objects.filter(
            role__in=[
                Role.CHIEF_WARDEN, Role.WARDEN, Role.SECURITY, Role.MESS_MANAGER,
                Role.MAINTENANCE, Role.HOSTEL_ADMIN, Role.SUPERADMIN,
            ]
        )


class HostelFeeReminderSettingForm(forms.ModelForm):
    class Meta:
        model = m.HostelFeeReminderSetting
        fields = ["is_enabled", "days_before_due", "send_on_due_date", "days_after_due", "notify_parents", "send_email"]


class HostelFeeStructureForm(forms.ModelForm):
    class Meta:
        model = m.HostelFeeStructure
        fields = [
            "name", "hostel", "room_category", "room_type", "academic_year", "billing_cycle",
            "admission_fee", "room_rent", "mess_fee", "security_deposit",
            "electricity_charges", "maintenance_charges", "other_charges", "annual_discount_percent", "is_active",
        ]
        labels = {
            "room_category": "Room Category (AC / Non-AC)",
            "room_type": "Room Sharing Type",
            "billing_cycle": "Billing Frequency",
            "room_rent": "Room Rent (₹)",
            "mess_fee": "Mess Fee (₹)",
            "security_deposit": "Refundable Security Deposit (₹)",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["academic_year"].initial = current_academic_year()
        self.fields["hostel"].empty_label = "All Active Hostels"
        self.fields["hostel"].queryset = m.Hostel.objects.filter(is_active=True, is_demo=False)
        sharing = list(m.HostelRoomFeeConfig.SharingType.choices)
        if self.instance and self.instance.pk and self.instance.room_type not in dict(sharing):
            sharing.append((self.instance.room_type, self.instance.get_room_type_display()))
        self.fields["room_type"].choices = sharing
        self.fields["room_category"].required = False
        self.fields["annual_discount_percent"].required = False

    def clean_room_category(self):
        return self.cleaned_data.get("room_category") or (self.instance.room_category if self.instance.pk else m.HostelRoom.AcCategory.NON_AC)

    def clean_annual_discount_percent(self):
        val = self.cleaned_data.get("annual_discount_percent")
        if val is None:
            return self.instance.annual_discount_percent if self.instance.pk else Decimal("10.00")
        return val


class HostelDiscountRequestForm(forms.ModelForm):
    class Meta:
        model = m.HostelDiscountRequest
        fields = ["student", "hostel_fee", "discount_type", "calc_mode", "value", "reason"]
        widgets = {"reason": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["student"].queryset = Student.objects.filter(is_active=True).exclude(roll_no__startswith="DEMO-").select_related("user")
        self.fields["hostel_fee"].queryset = m.HostelFee.objects.filter(is_demo=False).select_related("student__user")


class HostelFeeGenerateForm(forms.Form):
    hostel = forms.ModelChoiceField(queryset=m.Hostel.objects.filter(is_active=True, is_demo=False), required=False, empty_label="All Active Hostels")
    fee_structure = forms.ModelChoiceField(
        queryset=m.HostelFeeStructure.objects.filter(is_active=True).select_related("hostel"),
        empty_label="— Select Fee Structure —",
    )
    academic_year = forms.CharField(max_length=9, initial=current_academic_year)
    billing_label = forms.CharField(max_length=80, initial="Sem 1 / Term Fee")
    due_date = forms.DateField(widget=DateInput(), initial=lambda: timezone.localdate() + timezone.timedelta(days=15))


class HostelFeeManualForm(forms.ModelForm):
    class Meta:
        model = m.HostelFee
        fields = [
            "student", "academic_year", "billing_label", "fee_category", "payment_plan",
            "admission_fee", "room_rent", "mess_fee", "security_deposit",
            "electricity_charges", "maintenance_charges", "other_charges", "fine_amount",
            "annual_discount_amount", "scholarship_discount_amount", "concession", "due_date", "notes",
        ]
        widgets = {"due_date": DateInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["academic_year"].initial = current_academic_year()
        self.fields["student"].queryset = Student.objects.filter(is_active=True).exclude(roll_no__startswith="DEMO-").select_related("user")


class HostelRuleForm(forms.ModelForm):
    class Meta:
        model = m.HostelRule
        fields = ["hostel", "category", "title", "description", "timing_or_limit", "default_penalty", "display_order", "status"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class HostelDisciplinaryForm(forms.ModelForm):
    class Meta:
        model = m.HostelDisciplinaryRecord
        fields = [
            "student", "hostel", "rule", "incident_date", "incident_description",
            "evidence", "action_taken", "fine_amount", "resolution_status",
        ]
        widgets = {"incident_date": DateInput(), "incident_description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, hostels_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if hostels_qs is not None:
            self.fields["hostel"].queryset = hostels_qs
        self.fields["student"].queryset = Student.objects.filter(is_active=True).select_related("user")


class HostelNoticeForm(forms.ModelForm):
    class Meta:
        model = m.HostelNotice
        fields = ["title", "category", "hostel", "body", "attachment", "is_emergency", "is_published", "expires_on"]
        widgets = {"expires_on": DateInput(), "body": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, hostels_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if hostels_qs is not None:
            self.fields["hostel"].queryset = hostels_qs
