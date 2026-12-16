from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.db import connection
from django.http import JsonResponse
from django.urls import include, path

admin.site.site_header = "GIFT Autonomous — Administration"
admin.site.site_title = "GIFT CMS Admin"


def health_check(_request):
    """Lightweight health check for EC2/ALB/Nginx monitoring."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return JsonResponse({"status": "ok", "database": "ok"})
    except Exception:
        return JsonResponse({"status": "error", "database": "unavailable"}, status=503)


urlpatterns = [
    path("health/", health_check, name="health_check"),
    path("django-admin/", admin.site.urls),
    path("accounts/", include("accounts.urls")),
    path("portal/hostel/", include("hostel.urls")),
    path("portal/", include("cms.urls")),
    path("api/", include("api.urls")),
    path("", include("website.urls")),
]
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

handler404 = "website.views.error_404"
handler403 = "website.views.error_403"
