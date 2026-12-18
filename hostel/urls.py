from django.urls import path

from .views import allocation, attendance, dashboard, finance_gov, leaves, masters, operations

app_name = "hostel"

urlpatterns = [
    # Dashboard & Student/Parent Portal
    path("", dashboard.dashboard, name="dashboard"),
    path("register/<int:alloc_id>/", dashboard.student_register_detail, name="student_register_detail"),
    path("my/", dashboard.my_hostel, name="my_hostel"),

    # Masters (Hostel -> Block -> Floor -> Room -> Bed)
    path("master/", masters.hostel_list, name="hostel_list"),
    path("master/add/", masters.hostel_form, name="hostel_add"),
    path("master/<int:pk>/", masters.hostel_detail, name="hostel_detail"),
    path("master/<int:pk>/edit/", masters.hostel_form, name="hostel_edit"),
    path("master/blocks/add/", masters.block_form, name="block_add"),
    path("master/blocks/<int:pk>/edit/", masters.block_form, name="block_edit"),
    path("master/floors/add/", masters.floor_form, name="floor_add"),
    path("master/floors/<int:pk>/edit/", masters.floor_form, name="floor_edit"),
    path("master/rooms/add/", masters.room_form, name="room_add"),
    path("master/rooms/<int:pk>/", masters.room_detail, name="room_detail"),
    path("master/rooms/<int:pk>/edit/", masters.room_form, name="room_edit"),
    path("master/beds/<int:pk>/status/", masters.bed_status, name="bed_status"),

    # Applications & Allocations
    path("apply/", allocation.apply, name="apply"),
    path("applications/", allocation.application_list, name="application_list"),
    path("applications/<int:pk>/", allocation.application_detail, name="application_detail"),
    path("allocations/", allocation.allocation_list, name="allocation_list"),
    path("allocations/new/", allocation.allocate_direct, name="allocate_direct"),
    path("allocations/<int:pk>/<str:action>/", allocation.allocation_action, name="allocation_action"),
    path("change-requests/new/", allocation.request_change, name="request_change"),
    path("change-requests/<int:pk>/", allocation.change_request_handle, name="change_request_handle"),

    # Attendance
    path("attendance/", attendance.attendance_take, name="attendance_take"),
    path("attendance/verify/", attendance.attendance_verify, name="attendance_verify"),
    path("attendance/report/", attendance.attendance_report, name="attendance_report"),
    path("my/attendance/", attendance.my_attendance, name="my_attendance"),

    # Leave & Outpass & Gate Security
    path("leaves/", leaves.leave_list, name="leave_list"),
    path("leaves/<int:pk>/<str:decision>/", leaves.leave_decide, name="leave_decide"),
    path("outpasses/<int:pk>/<str:decision>/", leaves.outpass_decide, name="outpass_decide"),
    path("gate/", leaves.gate_desk, name="gate_desk"),
    path("gate/<int:pk>/<str:action>/", leaves.gate_verify, name="gate_verify"),
    path("my/leaves/", leaves.my_leaves, name="my_leaves"),

    # Visitors
    path("visitors/", operations.visitor_list, name="visitor_list"),
    path("visitors/<int:pk>/<str:action>/", operations.visitor_action, name="visitor_action"),
    path("my/visitors/", operations.my_visitors, name="my_visitors"),

    # Mess Management
    path("mess/", operations.mess_dashboard, name="mess_dashboard"),
    path("mess/attendance/", operations.mess_attendance, name="mess_attendance"),
    path("my/mess/", operations.my_mess, name="my_mess"),

    # Complaints & Maintenance
    path("complaints/", operations.complaint_list, name="complaint_list"),
    path("complaints/<int:pk>/", operations.complaint_detail, name="complaint_detail"),
    path("maintenance/add/", operations.maintenance_form, name="maintenance_add"),
    path("maintenance/<int:pk>/edit/", operations.maintenance_form, name="maintenance_edit"),
    path("my/complaints/", operations.my_complaints, name="my_complaints"),

    # Staff & Duty
    path("staff/", finance_gov.staff_list, name="staff_list"),
    path("staff/add/", finance_gov.staff_form, name="staff_add"),
    path("staff/<int:pk>/edit/", finance_gov.staff_form, name="staff_edit"),
    path("staff/attendance/", finance_gov.staff_attendance, name="staff_attendance"),

    # Fees & Finance
    path("fees/", finance_gov.fee_list, name="fee_list"),
    path("fees/setup/", finance_gov.room_fee_setup, name="room_fee_setup"),
    path("fees/dashboard/", finance_gov.finance_dashboard, name="finance_dashboard"),
    path("fees/monthly-billing/", finance_gov.run_monthly_billing, name="run_monthly_billing"),
    path("fees/structures/", finance_gov.fee_structure_list, name="fee_structure_list"),
    path("fees/structures/<int:pk>/edit/", finance_gov.fee_structure_list, name="fee_structure_edit"),
    path("fees/structures/<int:pk>/toggle/", finance_gov.fee_structure_toggle, name="fee_structure_toggle"),
    path("fees/discounts/", finance_gov.discount_list, name="discount_list"),
    path("fees/discounts/<int:pk>/<str:decision>/", finance_gov.discount_decide, name="discount_decide"),
    path("fees/generate/", finance_gov.fee_generate, name="fee_generate"),
    path("fees/assign/", finance_gov.fee_manual, name="fee_manual"),
    path("fees/<int:pk>/", finance_gov.fee_detail, name="fee_detail"),
    path("receipt/<int:payment_pk>/pdf/", finance_gov.payment_receipt_pdf, name="payment_receipt_pdf"),
    path("my/fees/", finance_gov.my_fees, name="my_fees"),

    # Rules, Disciplinary & Notices
    path("rules/", finance_gov.rule_list, name="rule_list"),
    path("rules/add/", finance_gov.rule_form, name="rule_add"),
    path("rules/<int:pk>/edit/", finance_gov.rule_form, name="rule_edit"),
    path("rules/<int:pk>/<str:action>/", finance_gov.rule_action, name="rule_action"),
    path("disciplinary/", finance_gov.disciplinary_list, name="disciplinary_list"),
    path("disciplinary/add/", finance_gov.disciplinary_form, name="disciplinary_add"),
    path("disciplinary/<int:pk>/", finance_gov.disciplinary_detail, name="disciplinary_detail"),
    path("notices/", finance_gov.notice_list, name="notice_list"),
    path("notices/add/", finance_gov.notice_form, name="notice_add"),
    path("notices/<int:pk>/edit/", finance_gov.notice_form, name="notice_edit"),
    path("my/rules-notices/", finance_gov.my_rules_notices, name="my_rules_notices"),

    # Reports & Exports
    path("reports/", finance_gov.reports, name="reports"),
]
