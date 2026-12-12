from rest_framework import serializers


class ErrorSerializer(serializers.Serializer):
    """Shape of every business-rule error (HTTP 400)."""

    error = serializers.CharField(help_text="Machine-readable code, e.g. invalid_transition")
    detail = serializers.CharField(help_text="Human-readable explanation")
