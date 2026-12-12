from rest_framework import generics
from rest_framework.permissions import AllowAny
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle
from rest_framework_simplejwt.views import TokenObtainPairView

from core.throttling import LoginUsernameThrottle

from .models import User
from .serializers import RegisterSerializer, UserSerializer


class RegisterView(generics.CreateAPIView):
    serializer_class = RegisterSerializer
    permission_classes = [AllowAny]
    throttle_scope = "auth"


class LoginView(TokenObtainPairView):
    """Obtain a JWT pair. Rate limited per client IP and per username to slow password guessing."""

    throttle_scope = "auth"
    throttle_classes = [AnonRateThrottle, ScopedRateThrottle, LoginUsernameThrottle]


class MeView(generics.RetrieveAPIView):
    serializer_class = UserSerializer

    def get_object(self):
        return self.request.user


class ProviderListView(generics.ListAPIView):
    """Lets a user discover providers (and their rates) to assign a session to."""

    serializer_class = UserSerializer
    queryset = User.objects.filter(role=User.Role.PROVIDER).order_by("id")
