from rest_framework.permissions import BasePermission


class IsUserRole(BasePermission):
    message = "Only accounts with role USER can do this."

    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.is_customer


class IsProviderRole(BasePermission):
    message = "Only accounts with role PROVIDER can do this."

    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.is_provider
