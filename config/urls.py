from django.conf import settings
from django.urls import include, path, re_path
from django.views.static import serve
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView
from rest_framework.routers import DefaultRouter

from consultations.views import SessionViewSet

router = DefaultRouter()
router.register("sessions", SessionViewSet, basename="session")

urlpatterns = [
    path("api/auth/", include("accounts.urls")),
    path("api/wallet/", include("wallet.urls")),
    path("api/", include(router.urls)),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
]

if settings.DEBUG:
    # Login/logout pages for the browsable API.
    urlpatterns.append(path("api-auth/", include("rest_framework.urls")))
    # Demo UI (plain HTML/CSS/JS in frontend/). In production a web server or CDN would serve it.
    frontend = settings.BASE_DIR / "frontend"
    urlpatterns += [
        path("", serve, {"path": "index.html", "document_root": frontend}, name="ui"),
        re_path(r"^ui/(?P<path>.+)$", serve, {"document_root": frontend}),
    ]
