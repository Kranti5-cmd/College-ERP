"""
Role-Based Access Control (section 4 of the requirements document).

ACCESS[role][module] -> access level. Missing module = no access.
"""
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied

from accounts.models import Role

FULL = "full"

MODULES = [
    "admission", "faculty", "attendance", "fees", "exams", "placement", "library",
    "hostel", "hostel_attendance", "hostel_leave", "hostel_mess", "hostel_visitor", "hostel_complaint", "hostel_fees",
    "reports", "masters", "users", "website", "audit",
]

ACCESS = {
    Role.SUPERADMIN: {m: FULL for m in MODULES},
    Role.PRINCIPAL: {
        "admission": "approve", "faculty": "approve", "attendance": "view", "fees": "view",
        "exams": "view", "placement": "view", "library": "view", "reports": FULL, "masters": "view", "website": FULL, "audit": "view",
        "hostel": "view", "hostel_attendance": "view", "hostel_leave": "view", "hostel_mess": "view",
        "hostel_visitor": "view", "hostel_complaint": "view", "hostel_fees": "view",
    },
    Role.HOD: {
        "admission": "view", "faculty": "dept", "attendance": "dept", "exams": "dept",
        "placement": "view", "library": "view", "reports": "dept", "masters": "dept",
    },
    Role.ADMISSION: {"admission": FULL, "reports": "admission"},
    Role.FACULTY: {"faculty": "own", "attendance": "mark", "exams": "marks", "library": "own"},
    Role.LIBRARIAN: {"library": FULL, "reports": "library"},
    Role.ACCOUNTANT: {"fees": FULL, "reports": "fees", "faculty": "payroll", "hostel_fees": FULL, "hostel": "view"},
    Role.EXAM: {"exams": FULL, "reports": "exams"},
    Role.PLACEMENT: {"placement": FULL, "reports": "placement"},
    Role.HOSTEL_ADMIN: {
        "hostel": FULL, "hostel_attendance": FULL, "hostel_leave": FULL, "hostel_mess": FULL,
        "hostel_visitor": FULL, "hostel_complaint": FULL, "hostel_fees": FULL, "reports": "hostel",
    },
    Role.CHIEF_WARDEN: {
        "hostel": FULL, "hostel_attendance": FULL, "hostel_leave": FULL, "hostel_mess": "view",
        "hostel_visitor": FULL, "hostel_complaint": FULL, "hostel_fees": "view", "reports": "hostel",
    },
    Role.WARDEN: {
        "hostel": "warden", "hostel_attendance": "warden", "hostel_leave": "warden", "hostel_mess": "view",
        "hostel_visitor": "warden", "hostel_complaint": "warden", "hostel_fees": "view",
    },
    Role.SECURITY: {
        "hostel": "ops", "hostel_leave": "gate", "hostel_visitor": FULL,
    },
    Role.MESS_MANAGER: {
        "hostel": "ops", "hostel_mess": FULL, "hostel_complaint": "mess",
    },
    Role.MAINTENANCE: {
        "hostel": "ops", "hostel_complaint": "staff",
    },
    Role.STUDENT: {
        "admission": "apply", "attendance": "own", "fees": "pay", "exams": "own", "placement": "register", "library": "own",
        "hostel": "own", "hostel_attendance": "own", "hostel_leave": "own", "hostel_mess": "own",
        "hostel_visitor": "own", "hostel_complaint": "own", "hostel_fees": "own",
    },
    Role.PARENT: {
        "attendance": "ward", "fees": "pay", "exams": "ward",
        "hostel": "ward", "hostel_attendance": "ward", "hostel_leave": "ward", "hostel_mess": "ward",
        "hostel_visitor": "ward", "hostel_fees": "ward",
    },
    Role.RECRUITER: {"placement": "jobs"},
}


def level(user, module):
    if not user.is_authenticated:
        return None
    if user.is_superuser:
        return FULL
    return ACCESS.get(user.role, {}).get(module)


def can(user, module, *levels):
    """True if the user can access `module` at one of `levels` (any level when none given). FULL always passes."""
    lvl = level(user, module)
    if lvl is None:
        return False
    return not levels or lvl == FULL or lvl in levels


def module_required(module, *levels):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not can(request.user, module, *levels):
                raise PermissionDenied("You do not have access to this section.")
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not request.user.has_role(*roles):
                raise PermissionDenied("You do not have access to this section.")
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


# Sidebar menu: (group, label, icon, url, module, levels)
MENU = [
    ("Main", "Dashboard", "fa-gauge-high", "cms:dashboard", None, ()),
    ("Main", "Notifications", "fa-bell", "cms:notifications", None, ()),

    ("Admission", "My Application", "fa-file-signature", "cms:my_applications", "admission", ("apply",)),
    ("Admission", "Applications", "fa-file-lines", "cms:applications", "admission", (FULL, "approve", "view")),
    ("Admission", "Students", "fa-user-graduate", "cms:students", "admission", (FULL, "approve", "view")),
    ("Admission", "Batches", "fa-layer-group", "cms:resource_list:batch", "admission", (FULL,)),

    ("Faculty", "My Profile", "fa-id-badge", "cms:my_faculty", "faculty", ("own", "dept")),
    ("Faculty", "Faculty", "fa-chalkboard-user", "cms:resource_list:faculty", "faculty", (FULL, "approve", "dept")),
    ("Faculty", "Leave", "fa-plane-departure", "cms:leaves", "faculty", (FULL, "approve", "dept", "own")),
    ("Faculty", "Faculty Attendance", "fa-user-check", "cms:faculty_attendance", "faculty", (FULL, "dept")),
    ("Faculty", "Timetable", "fa-calendar-week", "cms:timetable", "faculty", (FULL, "approve", "dept", "own")),
    ("Faculty", "Workload", "fa-scale-balanced", "cms:workload", "faculty", (FULL, "approve", "dept")),
    ("Faculty", "Performance", "fa-star-half-stroke", "cms:resource_list:review", "faculty", (FULL, "approve", "dept")),
    ("Faculty", "Payroll", "fa-money-check-dollar", "cms:payroll", "faculty", (FULL, "payroll", "approve", "own")),

    ("Attendance", "Take Attendance", "fa-clipboard-check", "cms:take_attendance", "attendance", (FULL, "mark", "dept")),
    ("Attendance", "My Attendance", "fa-calendar-check", "cms:my_attendance", "attendance", ("own", "ward")),
    ("Attendance", "Class Timetable", "fa-calendar-week", "cms:class_timetable", "attendance", ("own", "ward")),
    ("Attendance", "Attendance Reports", "fa-chart-column", "cms:attendance_report", "attendance", (FULL, "view", "dept", "mark")),

    ("Fees", "My Fees", "fa-wallet", "cms:my_fees", "fees", ("pay",)),
    ("Fees", "Student Fee Status", "fa-users", "cms:student_fee_status", "fees", (FULL, "view")),
    ("Fees", "Invoices", "fa-file-invoice-dollar", "cms:invoices", "fees", (FULL, "view")),
    ("Fees", "Fee Structures", "fa-sitemap", "cms:resource_list:feestructure", "fees", (FULL, "view")),
    ("Fees", "Scholarships", "fa-hand-holding-heart", "cms:resource_list:scholarship", "fees", (FULL,)),
    ("Fees", "Payments", "fa-receipt", "cms:payments", "fees", (FULL, "view")),
    ("Fees", "Refunds", "fa-rotate-left", "cms:refunds", "fees", (FULL,)),
    ("Fees", "Defaulters & Summary", "fa-triangle-exclamation", "cms:fee_reports", "fees", (FULL, "view")),

    ("Examination", "My Results", "fa-award", "cms:my_results", "exams", ("own", "ward")),
    ("Examination", "Exams", "fa-file-pen", "cms:resource_list:exam", "exams", (FULL, "view", "dept")),
    ("Examination", "Exam Schedule", "fa-calendar-days", "cms:exam_schedule", "exams", (FULL, "view", "dept", "own", "ward")),
    ("Examination", "Marks Entry", "fa-pen-to-square", "cms:marks_entry", "exams", (FULL, "marks")),
    ("Examination", "Results & Publish", "fa-bullhorn", "cms:results_admin", "exams", (FULL, "view", "dept")),
    ("Examination", "Revaluation", "fa-magnifying-glass-chart", "cms:revaluations", "exams", (FULL, "own")),

    ("Placement", "Placement Profile", "fa-id-card", "cms:placement_profile", "placement", ("register",)),
    ("Placement", "Job Board", "fa-briefcase", "cms:jobs", "placement", (FULL, "view", "register", "jobs")),
    ("Placement", "My Applications", "fa-list-check", "cms:my_job_applications", "placement", ("register",)),
    ("Placement", "Companies", "fa-building", "cms:resource_list:company", "placement", (FULL, "view", "jobs")),
    ("Placement", "Drives", "fa-bus", "cms:resource_list:drive", "placement", (FULL, "view", "jobs")),
    ("Placement", "Statistics", "fa-chart-pie", "cms:placement_stats", "placement", (FULL, "view")),

    ("Library", "Library Dashboard", "fa-book-open-reader", "cms:library_dashboard", "library", (FULL, "view")),
    ("Library", "Book Catalogue", "fa-book", "cms:resource_list:book", "library", (FULL, "view", "own")),
    ("Library", "Issue Book", "fa-hand-holding", "cms:library_issue", "library", (FULL,)),
    ("Library", "Issues & Returns", "fa-arrow-right-arrow-left", "cms:library_issues", "library", (FULL, "view")),
    ("Library", "My Library", "fa-bookmark", "cms:my_library", "library", ("own",)),

    ("Hostel Management", "Hostel Dashboard", "fa-hotel", "hostel:dashboard", "hostel", (FULL, "view", "warden")),
    ("Hostel Management", "Hostels & Rooms", "fa-bed", "hostel:hostel_list", "hostel", (FULL, "view", "warden")),
    ("Hostel Management", "Hostel Applications", "fa-file-signature", "hostel:application_list", "hostel", (FULL, "view", "warden")),
    ("Hostel Management", "Room Allocations", "fa-key", "hostel:allocation_list", "hostel", (FULL, "view", "warden")),
    ("Hostel Management", "Hostel Attendance", "fa-clipboard-user", "hostel:attendance_take", "hostel_attendance", (FULL, "view", "warden")),
    ("Hostel Management", "Leave & Outpass", "fa-suitcase-rolling", "hostel:leave_list", "hostel_leave", (FULL, "view", "warden", "gate")),
    ("Hostel Management", "Gate Verification", "fa-shield-check", "hostel:gate_desk", "hostel_leave", (FULL, "warden", "gate")),
    ("Hostel Management", "Visitors", "fa-id-card-clip", "hostel:visitor_list", "hostel_visitor", (FULL, "view", "warden")),
    ("Hostel Management", "Mess Management", "fa-utensils", "hostel:mess_dashboard", "hostel_mess", (FULL, "view")),
    ("Hostel Management", "Complaints & Maint.", "fa-screwdriver-wrench", "hostel:complaint_list", "hostel_complaint", (FULL, "view", "warden", "mess", "staff")),
    ("Hostel Management", "Hostel Staff & Duty", "fa-users-gear", "hostel:staff_list", "hostel", (FULL, "view", "warden")),
    ("Hostel Management", "Hostel Room Fee Setup", "fa-sliders", "hostel:room_fee_setup", "hostel_fees", (FULL, "view")),
    ("Hostel Management", "Fee Structures", "fa-sitemap", "hostel:fee_structure_list", "hostel_fees", (FULL, "view")),
    ("Hostel Management", "Discounts & Scholarships", "fa-tags", "hostel:discount_list", "hostel_fees", (FULL, "view")),
    ("Hostel Management", "Hostel Finance & Revenue", "fa-chart-line", "hostel:finance_dashboard", "hostel_fees", (FULL, "view")),
    ("Hostel Management", "Hostel Fees", "fa-indian-rupee-sign", "hostel:fee_list", "hostel_fees", (FULL, "view")),
    ("Hostel Management", "Rules & Regulations", "fa-scale-balanced", "hostel:rule_list", "hostel", (FULL, "view", "warden", "ops")),
    ("Hostel Management", "Disciplinary", "fa-gavel", "hostel:disciplinary_list", "hostel", (FULL, "view", "warden")),
    ("Hostel Management", "Hostel Notices", "fa-bullhorn", "hostel:notice_list", "hostel", (FULL, "view", "warden", "ops")),
    ("Hostel Management", "Hostel Reports", "fa-file-export", "hostel:reports", "hostel", (FULL, "view", "warden")),

    ("My Hostel", "Hostel Portal", "fa-hotel", "hostel:my_hostel", "hostel", ("own", "ward")),
    ("My Hostel", "Apply for Hostel", "fa-file-signature", "hostel:apply", "hostel", ("own",)),
    ("My Hostel", "My Hostel Attendance", "fa-calendar-check", "hostel:my_attendance", "hostel_attendance", ("own", "ward")),
    ("My Hostel", "Leave & Outpass", "fa-suitcase-rolling", "hostel:my_leaves", "hostel_leave", ("own", "ward")),
    ("My Hostel", "Mess & Meals", "fa-utensils", "hostel:my_mess", "hostel_mess", ("own", "ward")),
    ("My Hostel", "Hostel Complaints", "fa-screwdriver-wrench", "hostel:my_complaints", "hostel_complaint", ("own",)),
    ("My Hostel", "Hostel Fees", "fa-wallet", "hostel:my_fees", "hostel_fees", ("own", "ward")),
    ("My Hostel", "My Visitors", "fa-id-card-clip", "hostel:my_visitors", "hostel_visitor", ("own", "ward")),
    ("My Hostel", "Rules & Notices", "fa-book-open", "hostel:my_rules_notices", "hostel", ("own", "ward")),

    ("Administration", "Users", "fa-users-gear", "cms:resource_list:user", "users", (FULL,)),
    ("Administration", "Departments", "fa-building-columns", "cms:resource_list:department", "masters", (FULL, "view")),
    ("Administration", "Courses", "fa-graduation-cap", "cms:resource_list:course", "masters", (FULL, "view", "dept")),
    ("Administration", "Subjects", "fa-book", "cms:resource_list:subject", "masters", (FULL, "view", "dept")),
    ("Administration", "Events", "fa-calendar-star", "cms:resource_list:event", "website", (FULL,)),
    ("Administration", "Notices & News", "fa-newspaper", "cms:resource_list:notice", "website", (FULL,)),
    ("Administration", "FAQs", "fa-circle-question", "cms:resource_list:faq", "website", (FULL,)),
    ("Administration", "Enquiries", "fa-envelope-open-text", "cms:resource_list:contact", "website", (FULL,)),
    ("Administration", "Audit Log", "fa-shield-halved", "cms:audit_log", "audit", (FULL, "view")),
]


PERSONAL_LEVELS = {"apply", "own", "ward", "pay", "register"}


def menu_for(user, current_path=""):
    from django.urls import reverse

    dashboards = {reverse("cms:dashboard"), reverse("hostel:dashboard"), reverse("hostel:my_hostel")}
    groups = {}
    visible_items = []
    best_href = ""
    for group, label, icon, url, module, levels in MENU:
        # "My ..." pages are for the person's own records: hide them from full-access administrators
        if module and levels and set(levels) <= PERSONAL_LEVELS and level(user, module) == FULL:
            continue
        if url == "cms:my_faculty" and not hasattr(user, "faculty_profile"):
            continue
        if module is None or can(user, module, *levels) or (url == "cms:students" and user.role == Role.FACULTY):
            if url.startswith("cms:resource_list:"):
                href = reverse("cms:resource_list", args=[url.rsplit(":", 1)[1]])
            else:
                href = reverse(url)
            matches = current_path == href or (href not in dashboards and current_path.startswith(href))
            if matches and len(href) > len(best_href):
                best_href = href
            item = {"label": label, "icon": icon, "href": href, "active": False}
            groups.setdefault(group, []).append(item)
            visible_items.append(item)
    if best_href:
        for item in visible_items:
            if item["href"] == best_href:
                item["active"] = True
                break
    return list(groups.items())
