from django.urls import path

from .dev_gateway import DevGatewayPayView
from .views import (
    RechargeCallbackView,
    RechargeListCreateView,
    WalletTransactionListView,
    WalletView,
)

urlpatterns = [
    path("", WalletView.as_view(), name="wallet"),
    path("transactions/", WalletTransactionListView.as_view(), name="wallet-transactions"),
    path("recharges/", RechargeListCreateView.as_view(), name="recharge-list"),
    path("recharges/callback/", RechargeCallbackView.as_view(), name="recharge-callback"),
    # DEBUG-only mock gateway used by the demo UI (404 when DEBUG is off).
    path("dev/gateway/pay/", DevGatewayPayView.as_view(), name="dev-gateway-pay"),
]
