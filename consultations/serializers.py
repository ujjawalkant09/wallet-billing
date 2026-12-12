from rest_framework import serializers

from accounts.models import User

from .models import Session
from .services import RECHARGE_WARNING, prepaid_minutes_left


class SessionSerializer(serializers.ModelSerializer):
    user = serializers.StringRelatedField()
    provider = serializers.StringRelatedField()
    # Live-session hints, null unless the session is in progress.
    prepaid_minutes_left = serializers.SerializerMethodField()
    warning = serializers.SerializerMethodField()

    def get_prepaid_minutes_left(self, obj) -> int | None:
        if obj.status != Session.Status.IN_PROGRESS:
            return None
        return prepaid_minutes_left(obj, obj.user.wallet.balance)

    def get_warning(self, obj) -> str | None:
        return RECHARGE_WARNING if self.get_prepaid_minutes_left(obj) == 0 else None

    class Meta:
        model = Session
        fields = [
            "id",
            "user",
            "provider",
            "topic",
            "status",
            "rate_per_minute",
            "billed_minutes",
            "amount_billed",
            "started_at",
            "ended_at",
            "talk_seconds",
            "ended_by",
            "end_reason",
            "prepaid_minutes_left",
            "warning",
            "created_at",
        ]
        read_only_fields = [f for f in fields if f != "topic"]


class AssignSerializer(serializers.Serializer):
    provider_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.filter(role=User.Role.PROVIDER),
        error_messages={"does_not_exist": "No provider with id {pk_value}."},
    )
