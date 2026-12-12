import logging

from django.shortcuts import get_object_or_404
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    inline_serializer,
)
from rest_framework import generics, serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsUserRole
from core.serializers import ErrorSerializer

from . import services, webhooks
from .models import RechargeTransaction
from .serializers import (
    RechargeCallbackSerializer,
    RechargeSerializer,
    WalletSerializer,
    WalletTransactionSerializer,
)

logger = logging.getLogger("wallet.webhook")


class WalletView(generics.RetrieveAPIView):
    """GET current balance."""

    serializer_class = WalletSerializer

    def get_object(self):
        return self.request.user.wallet


class WalletTransactionListView(generics.ListAPIView):
    """GET the ledger of credits and debits."""

    serializer_class = WalletTransactionSerializer

    def get_queryset(self):
        return self.request.user.wallet.transactions.all()


class RechargeListCreateView(generics.ListCreateAPIView):
    """POST to start a mock recharge (status=pending). GET to list your recharges."""

    serializer_class = RechargeSerializer
    permission_classes = [IsUserRole]

    def get_queryset(self):
        return RechargeTransaction.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.instance = services.initiate_recharge(
            self.request.user, serializer.validated_data["amount"]
        )


class RechargeCallbackView(APIView):
    """Mock payment-gateway webhook, authenticated by an HMAC signature of the raw body."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_scope = "webhook"

    @extend_schema(
        summary="Payment-gateway callback (idempotent)",
        description=(
            "Called by the payment gateway, not by users. The body must be signed: "
            '`X-Webhook-Signature = hex(HMAC_SHA256(secret, "<timestamp>.<raw body>"))`. '
            "Repeating a callback is safe: the wallet is credited at most once."
        ),
        auth=[],
        request=RechargeCallbackSerializer,
        parameters=[
            OpenApiParameter(
                webhooks.TIMESTAMP_HEADER, str, OpenApiParameter.HEADER, required=True
            ),
            OpenApiParameter(
                webhooks.SIGNATURE_HEADER, str, OpenApiParameter.HEADER, required=True
            ),
        ],
        responses={
            200: inline_serializer(
                "RechargeCallbackResult",
                {"already_processed": serializers.BooleanField(), "recharge": RechargeSerializer()},
            ),
            400: ErrorSerializer,
            403: OpenApiResponse(description="Missing or invalid signature"),
            404: OpenApiResponse(description="Unknown reference"),
        },
    )
    def post(self, request):
        # Verify against the exact bytes received, before any parsing.
        try:
            webhooks.verify(
                request.body,
                request.headers.get(webhooks.TIMESTAMP_HEADER),
                request.headers.get(webhooks.SIGNATURE_HEADER),
            )
        except webhooks.InvalidSignature as exc:
            # The reason goes to our log only; telling the caller which check failed
            # would help someone probing for a valid signature.
            logger.warning("webhook.rejected", extra={"event_data": {"reason": str(exc)}})
            raise PermissionDenied("Invalid webhook signature.") from None

        payload = RechargeCallbackSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        get_object_or_404(RechargeTransaction, reference=payload.validated_data["reference"])

        recharge, changed = services.process_recharge_callback(
            payload.validated_data["reference"], payload.validated_data["status"]
        )
        return Response(
            {"already_processed": not changed, "recharge": RechargeSerializer(recharge).data},
            status=status.HTTP_200_OK,
        )
