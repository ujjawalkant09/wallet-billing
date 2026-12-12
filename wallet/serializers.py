from decimal import Decimal

from rest_framework import serializers

from .models import RechargeTransaction, Wallet, WalletTransaction


class WalletSerializer(serializers.ModelSerializer):
    class Meta:
        model = Wallet
        fields = ["balance", "updated_at"]


class WalletTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = WalletTransaction
        fields = ["id", "kind", "amount", "balance_after", "description", "created_at"]


class RechargeSerializer(serializers.ModelSerializer):
    amount = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=Decimal("1.00"), max_value=Decimal("100000.00")
    )

    class Meta:
        model = RechargeTransaction
        fields = ["id", "amount", "reference", "status", "created_at", "completed_at"]
        read_only_fields = ["id", "reference", "status", "created_at", "completed_at"]


class RechargeCallbackSerializer(serializers.Serializer):
    reference = serializers.UUIDField()
    status = serializers.ChoiceField(
        choices=[RechargeTransaction.Status.SUCCESS, RechargeTransaction.Status.FAILED]
    )
