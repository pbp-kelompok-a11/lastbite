from copy import copy
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from rest_framework import serializers
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from accounts.forms import ProfileForm
from .serializers import UserSerializer

log = logging.getLogger(__name__)
User = get_user_model()


class ProfileView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        form = ProfileForm(request.data, instance=copy(request.user))
        if not form.is_valid():
            raise serializers.ValidationError(form.errors)
        try:
            with transaction.atomic():
                user = form.save(commit=False)
                user.save(update_fields=['first_name', 'last_name', 'username', 'email'])
        except IntegrityError:
            raise serializers.ValidationError({'username': ['Username sudah digunakan.']})
        return Response({'status': True, **UserSerializer(user).data})


class ResetRequestSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField()


class ResetConfirmSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    code = serializers.CharField(max_length=100)
    new_password1 = serializers.CharField(max_length=1024, trim_whitespace=False)
    new_password2 = serializers.CharField(max_length=1024, trim_whitespace=False)


class ResetRequestThrottle(UserRateThrottle):
    scope = 'mobile_password_reset_request'
    rate = '5/hour'


class ResetConfirmThrottle(UserRateThrottle):
    scope = 'mobile_password_reset_confirm'
    rate = '15/hour'


class PasswordResetRequestView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ResetRequestThrottle]

    def post(self, request):
        serializer = ResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = User.objects.filter(
            username=data['username'], email__iexact=data['email'], is_active=True,
        ).first()
        if user is not None and user.has_usable_password():
            code = default_token_generator.make_token(user)
            try:
                send_mail(
                    'Kode reset kata sandi LastBite',
                    f'Masukkan kode ini di aplikasi LastBite: {code}\n\n'
                    'Abaikan email ini jika kamu tidak meminta reset kata sandi.',
                    settings.DEFAULT_FROM_EMAIL,
                    [user.email],
                )
            except Exception:
                log.exception('Gagal mengirim email reset kata sandi')
        return Response({
            'status': True,
            'message': 'Jika data cocok, kode reset akan dikirim ke email akunmu.',
        })


class PasswordResetConfirmView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ResetConfirmThrottle]

    @transaction.atomic
    def post(self, request):
        serializer = ResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = User.objects.select_for_update().filter(
            username=data['username'], is_active=True,
        ).first()
        if user is None or not default_token_generator.check_token(user, data['code']):
            raise serializers.ValidationError({'code': ['Kode tidak valid atau sudah kedaluwarsa.']})
        form = SetPasswordForm(user, data)
        if not form.is_valid():
            raise serializers.ValidationError(form.errors)
        form.save()
        return Response({'status': True, 'message': 'Kata sandi berhasil diperbarui.'})
