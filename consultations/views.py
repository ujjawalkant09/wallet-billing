from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from core.permissions import IsProviderRole, IsUserRole
from core.serializers import ErrorSerializer

from . import services
from .models import Session
from .serializers import AssignSerializer, SessionSerializer


def transition_schema(summary, request=None):
    """Shared OpenAPI description for the POST-per-transition endpoints."""
    return extend_schema(
        summary=summary,
        request=request,
        responses={
            200: SessionSerializer,
            400: OpenApiResponse(ErrorSerializer, description="Business rule violated"),
            403: OpenApiResponse(description="Wrong role for this action"),
            404: OpenApiResponse(description="Not your session"),
        },
    )


class SessionViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Sessions plus one POST endpoint per state transition.

    Who can see what: a USER sees their own sessions, a PROVIDER sees sessions
    assigned to them. Anyone else gets 404. Business-rule errors give 400.
    """

    serializer_class = SessionSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):  # schema generation has no real user
            return Session.objects.none()
        me = self.request.user
        qs = Session.objects.select_related("user__wallet", "provider")
        return qs.filter(provider=me) if me.is_provider else qs.filter(user=me)

    def get_permissions(self):
        if self.action in ("create", "assign", "start"):
            return [IsUserRole()]
        if self.action == "accept":
            return [IsProviderRole()]
        return super().get_permissions()

    def perform_create(self, serializer):
        serializer.instance = services.create_session(
            self.request.user, serializer.validated_data.get("topic", "")
        )

    def _ok(self, session):
        return Response(SessionSerializer(session).data)

    def _actor(self):
        return Session.EndedBy.PROVIDER if self.request.user.is_provider else Session.EndedBy.USER

    @transition_schema("Assign a provider (unassigned → assigned)", AssignSerializer)
    @action(detail=True, methods=["post"])
    def assign(self, request, pk=None):
        body = AssignSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        return self._ok(services.assign(self.get_object(), body.validated_data["provider_id"]))

    @transition_schema("Provider accepts (assigned → accepted_by_provider)")
    @action(detail=True, methods=["post"])
    def accept(self, request, pk=None):
        return self._ok(services.accept(self.get_object()))

    @transition_schema("Start; charges minute 1 (accepted_by_provider → in_progress)")
    @action(detail=True, methods=["post"])
    def start(self, request, pk=None):
        return self._ok(services.start(self.get_object()))

    @transition_schema("Billing tick for started-but-unpaid minutes (idempotent)")
    @action(detail=True, methods=["post"])
    def bill(self, request, pk=None):
        return self._ok(services.bill(self.get_object()))

    @transition_schema("End the session (in_progress → completed)")
    @action(detail=True, methods=["post"])
    def end(self, request, pk=None):
        return self._ok(services.end(self.get_object(), ended_by=self._actor()))

    @transition_schema("Cancel before start (→ cancelled)")
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        return self._ok(services.cancel(self.get_object(), cancelled_by=self._actor()))
