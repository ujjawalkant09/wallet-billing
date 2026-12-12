"""Mock payment gateway for the demo UI (works only when DEBUG is on).

A browser must never hold the webhook secret, so the UI can't sign callbacks
itself. Instead it asks this endpoint to "pay". The endpoint signs the callback
with the server-side secret and sends it through the real RechargeCallbackView,
so the HMAC check, idempotency and locking are exactly what a real gateway hits.
"""

import json

from django.conf import settings
from django.http import Http404
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView

from core.permissions import IsUserRole

from . import webhooks
from .models import RechargeTransaction
from .serializers import RechargeCallbackSerializer
from .views import RechargeCallbackView


class DevGatewayPayView(APIView):
    """DEBUG only: simulate the gateway paying (or failing) one of *your* recharges."""

    permission_classes = [IsUserRole]

    @extend_schema(exclude=True)
    def post(self, request):
        if not settings.DEBUG:
            raise Http404
        payload = RechargeCallbackSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        # Only your own recharges: you can't "pay" someone else's.
        get_object_or_404(
            RechargeTransaction, reference=payload.validated_data["reference"], user=request.user
        )
        body = json.dumps(
            {
                "reference": str(payload.validated_data["reference"]),
                "status": payload.validated_data["status"],
            }
        ).encode()
        headers = webhooks.signed_headers(body)
        callback = APIRequestFactory().post(
            "/api/wallet/recharges/callback/",
            data=body,
            content_type="application/json",
            **{f"HTTP_{k.upper().replace('-', '_')}": v for k, v in headers.items()},
        )
        return RechargeCallbackView.as_view()(callback)
