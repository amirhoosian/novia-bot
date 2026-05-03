from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import ExternalIdentity
from .serializers import (
    EmailOrPhoneTokenObtainPairSerializer,
    ExternalIdentitySerializer,
    LinkTokenCreateSerializer,
    LinkTokenRedeemSerializer,
    RegisterSerializer,
)


class RegisterAPIView(generics.CreateAPIView):
    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]


class LoginAPIView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = EmailOrPhoneTokenObtainPairSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(serializer.validated_data, status=status.HTTP_200_OK)


class LinkTokenCreateAPIView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        serializer = LinkTokenCreateSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        payload = serializer.save()
        return Response(payload, status=status.HTTP_201_CREATED)


class LinkTokenRedeemAPIView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = LinkTokenRedeemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        identity = serializer.save()
        output = ExternalIdentitySerializer(identity)
        return Response(output.data, status=status.HTTP_200_OK)


class ExternalIdentityListAPIView(generics.ListAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = ExternalIdentitySerializer

    def get_queryset(self):
        return ExternalIdentity.objects.filter(user=self.request.user).order_by("-linked_at")
