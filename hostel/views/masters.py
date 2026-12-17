from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.utils import audit
from cms.permissions import FULL, can, module_required

from .. import forms as f
from .. import models as m
from ..services import ensure_hostel_scope, generate_beds_for_room, hostels_for_user


@module_required("hostel", FULL, "view", "warden")
def hostel_list(request):
    mode = request.GET.get("mode", "genuine")
    is_demo = mode == "demo"
    base = hostels_for_user(request.user)
    demo_count = base.filter(is_demo=True).count()
    genuine_count = base.filter(is_demo=False).count()
    qs = base.filter(is_demo=is_demo).select_related("warden", "chief_warden")
    q = request.GET.get("q", "").strip()
    htype = request.GET.get("type", "")
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q))
    if htype:
        qs = qs.filter(hostel_type=htype)
    can_edit = can(request.user, "hostel", FULL)
    return render(request, "portal/hostel/hostel_list.html", {
        "mode": "demo" if is_demo else "genuine",
        "is_demo": is_demo,
        "demo_count": demo_count,
        "genuine_count": genuine_count,
        "hostels": qs,
        "q": q,
        "htype": htype,
        "types": m.Hostel.HostelType.choices,
        "can_edit": can_edit,
        "can_manage_rooms": can(request.user, "hostel", FULL, "warden"),
    })


@module_required("hostel", FULL)
def hostel_form(request, pk=None):
    obj = get_object_or_404(m.Hostel, pk=pk) if pk else None
    form = f.HostelForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        item = form.save()
        audit(request, f"hostel.{'update' if obj else 'create'}", item)
        messages.success(request, f"Hostel '{item.name}' saved.")
        return redirect("hostel:hostel_detail", item.pk)
    return render(request, "portal/hostel/form.html", {
        "title": "Edit Hostel" if obj else "Register Hostel",
        "back_url": "hostel:hostel_list",
        "form": form,
    })


@module_required("hostel", FULL, "view", "warden")
def hostel_detail(request, pk):
    hostel = get_object_or_404(hostels_for_user(request.user), pk=pk)
    blocks = hostel.blocks.select_related("warden").prefetch_related("floors")
    rooms = hostel.rooms.select_related("block", "floor").prefetch_related("beds")
    room_type = request.GET.get("room_type", "")
    status = request.GET.get("status", "")
    q = request.GET.get("q", "").strip()
    if room_type:
        rooms = rooms.filter(room_type=room_type)
    if status:
        rooms = rooms.filter(status=status)
    if q:
        rooms = rooms.filter(Q(room_number__icontains=q) | Q(room_code__icontains=q))
    page = Paginator(rooms, 25).get_page(request.GET.get("page"))
    return render(request, "portal/hostel/hostel_detail.html", {
        "hostel": hostel,
        "blocks": blocks,
        "page": page,
        "q": q,
        "room_type": room_type,
        "status": status,
        "room_types": m.HostelRoom.RoomType.choices,
        "room_statuses": m.HostelRoom.Status.choices,
        "can_edit": can(request.user, "hostel", FULL, "warden"),
    })


@module_required("hostel", FULL, "warden")
def block_form(request, pk=None):
    hostels_qs = hostels_for_user(request.user)
    obj = get_object_or_404(m.HostelBlock.objects.filter(hostel__in=hostels_qs), pk=pk) if pk else None
    initial = {}
    if not obj and request.GET.get("hostel"):
        initial["hostel"] = request.GET.get("hostel")
    form = f.HostelBlockForm(request.POST or None, instance=obj, initial=initial, hostels_qs=hostels_qs)
    if request.method == "POST" and form.is_valid():
        item = form.save()
        audit(request, f"hostel.block_{'update' if obj else 'create'}", item)
        messages.success(request, f"Block '{item}' saved.")
        return redirect("hostel:hostel_detail", item.hostel_id)
    return render(request, "portal/hostel/form.html", {
        "title": "Edit Hostel Block" if obj else "Add Hostel Block",
        "back_url": "hostel:hostel_list",
        "form": form,
    })


@module_required("hostel", FULL, "warden")
def floor_form(request, pk=None):
    hostels_qs = hostels_for_user(request.user)
    obj = get_object_or_404(m.HostelFloor.objects.filter(block__hostel__in=hostels_qs), pk=pk) if pk else None
    initial = {}
    if not obj and request.GET.get("block"):
        initial["block"] = request.GET.get("block")
    form = f.HostelFloorForm(request.POST or None, instance=obj, initial=initial, hostels_qs=hostels_qs)
    if request.method == "POST" and form.is_valid():
        item = form.save()
        audit(request, f"hostel.floor_{'update' if obj else 'create'}", item)
        messages.success(request, f"Floor '{item}' saved.")
        return redirect("hostel:hostel_detail", item.block.hostel_id)
    return render(request, "portal/hostel/form.html", {
        "title": "Edit Hostel Floor" if obj else "Add Hostel Floor",
        "back_url": "hostel:hostel_list",
        "form": form,
    })


@module_required("hostel", FULL, "warden")
def room_form(request, pk=None):
    hostels_qs = hostels_for_user(request.user)
    obj = get_object_or_404(m.HostelRoom.objects.filter(hostel__in=hostels_qs), pk=pk) if pk else None
    initial = {}
    if not obj and request.GET.get("floor"):
        initial["floor"] = request.GET.get("floor")
    form = f.HostelRoomForm(request.POST or None, instance=obj, initial=initial, hostels_qs=hostels_qs)
    if request.method == "POST" and form.is_valid():
        room = form.save(commit=False)
        room.block = room.floor.block
        room.hostel = room.floor.block.hostel
        ensure_hostel_scope(request.user, room.hostel)
        room.save()
        if form.cleaned_data.get("auto_create_beds"):
            generate_beds_for_room(room)
        room.sync_status()
        audit(request, f"hostel.room_{'update' if obj else 'create'}", room)
        messages.success(request, f"Room '{room.room_code}' saved.")
        return redirect("hostel:room_detail", room.pk)
    empty_alert = ""
    if not form.fields["floor"].queryset.exists():
        from django.urls import reverse
        empty_alert = (
            f'No floors exist yet. Open a hostel in '
            f'<a href="{reverse("hostel:hostel_list")}"><strong>Hostels &amp; Rooms</strong></a> '
            f'and add a Block and Floor before creating a room.'
        )
    return render(request, "portal/hostel/form.html", {
        "title": "Edit Room" if obj else "Add Hostel Room",
        "back_url": "hostel:hostel_list",
        "form": form,
        "empty_alert": empty_alert,
    })


@module_required("hostel", FULL, "view", "warden")
def room_detail(request, pk):
    room = get_object_or_404(
        m.HostelRoom.objects.filter(hostel__in=hostels_for_user(request.user)).select_related("hostel", "block", "floor"),
        pk=pk,
    )
    beds = room.beds.all()
    can_edit = can(request.user, "hostel", FULL, "warden")
    bed_form = f.HostelBedForm(initial={"room": room}, hostels_qs=hostels_for_user(request.user))
    if request.method == "POST" and can_edit:
        if "add_bed" in request.POST:
            bed_form = f.HostelBedForm(request.POST, hostels_qs=hostels_for_user(request.user))
            if bed_form.is_valid():
                try:
                    b = bed_form.save()
                    room.sync_status()
                    audit(request, "hostel.bed_create", b)
                    messages.success(request, f"Bed {b.bed_code} added.")
                    return redirect("hostel:room_detail", room.pk)
                except ValidationError as exc:
                    messages.error(request, "; ".join(exc.messages))
        elif "generate_beds" in request.POST:
            created = generate_beds_for_room(room)
            messages.success(request, f"{len(created)} bed(s) created.")
            return redirect("hostel:room_detail", room.pk)
    return render(request, "portal/hostel/room_detail.html", {
        "room": room,
        "beds": beds,
        "bed_form": bed_form,
        "can_edit": can_edit,
    })


@module_required("hostel", FULL, "warden")
@require_POST
def bed_status(request, pk):
    bed = get_object_or_404(m.HostelBed.objects.filter(room__hostel__in=hostels_for_user(request.user)), pk=pk)
    new_status = request.POST.get("status")
    if bed.is_occupied:
        messages.error(request, "Cannot manually change status of an occupied bed. Check out the student first.")
    elif new_status in (m.HostelBed.Status.AVAILABLE, m.HostelBed.Status.MAINTENANCE, m.HostelBed.Status.RESERVED):
        bed.status = new_status
        bed.save(update_fields=["status", "updated_at"])
        bed.room.sync_status()
        audit(request, "hostel.bed_status", bed, new_status)
        messages.success(request, f"Bed {bed.bed_code} marked as {bed.get_status_display()}.")
    return redirect("hostel:room_detail", bed.room_id)
