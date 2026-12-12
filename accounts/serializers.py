from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers

from .models import User


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True)

    class Meta:
        model = User
        fields = ["id", "username", "password", "role", "rate_per_minute"]

    def validate(self, attrs):
        # Validate the password against the new user's own details too, so
        # UserAttributeSimilarityValidator can reject e.g. "alice2024" for alice.
        try:
            validate_password(attrs["password"], user=User(username=attrs.get("username", "")))
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": exc.messages}) from exc

        role = attrs.get("role", User.Role.USER)
        rate = attrs.get("rate_per_minute")
        if role == User.Role.PROVIDER and not rate:
            raise serializers.ValidationError(
                {"rate_per_minute": "Providers must set a positive rate_per_minute."}
            )
        if role == User.Role.USER:
            attrs["rate_per_minute"] = None
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        # The wallet is created by a post_save signal. Running both inside one
        # transaction means a failure leaves neither a user nor a wallet behind.
        return User.objects.create_user(**validated_data)


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "username", "role", "rate_per_minute"]
