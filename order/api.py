from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.shortcuts import get_object_or_404
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, UnsupportedMediaType
from rest_framework.generics import ListCreateAPIView
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import is_customer, is_merchant
from .models import Order
from .services import reserve_bag, transition_order
from .views import _visible_orders


class OrderSerializer(serializers.ModelSerializer):
    customer_name = serializers.CharField(source='customer.username', read_only=True)
    merchant_name = serializers.CharField(source='surprise_bag.merchant_name', read_only=True)
    store_id = serializers.IntegerField(
        source='surprise_bag.merchant.merchant_store.pk', read_only=True, default=None,
    )

    class Meta:
        model = Order
        fields = (
            'id', 'surprise_bag', 'food_name', 'quantity', 'discounted_price',
            'total_price', 'status', 'pickup_date', 'pickup_start', 'pickup_end',
            'created_at', 'completed_at', 'customer_name', 'merchant_name', 'store_id',
        )


class ReservationSerializer(serializers.Serializer):
    surprise_bag = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1, max_value=100)
    reservation_key = serializers.UUIDField()


class PickupVerificationSerializer(serializers.Serializer):
    pickup_code = serializers.RegexField(r'^[A-Fa-f0-9]{8}$', min_length=8, max_length=8)


@method_decorator(never_cache, name='dispatch')
class OrderList(ListCreateAPIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]
    serializer_class = OrderSerializer

    def get_queryset(self):
        # Terapkan aturan akses yang sama dengan daftar pesanan di web.
        return _visible_orders(self.request.user).order_by('-created_at', '-pk')

    def create(self, request, *args, **kwargs):
        if not is_customer(request.user):
            raise PermissionDenied('Reservasi hanya tersedia untuk customer.')
        data = ReservationSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        fields = data.validated_data
        try:
            order = reserve_bag(request.user, fields['surprise_bag'], fields['quantity'],
                                fields['reservation_key'])
        except ValidationError as error:
            return Response({'detail': ' '.join(error.messages)}, status=status.HTTP_409_CONFLICT)
        except IntegrityError:
            return Response({'detail': 'Permintaan reservasi sudah dipakai.'},
                            status=status.HTTP_409_CONFLICT)
        return Response(self.get_serializer(order).data, status=status.HTTP_201_CREATED)


@method_decorator(never_cache, name='dispatch')
class OrderPickupCode(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        if not is_customer(request.user):
            raise PermissionDenied('Kode pickup hanya tersedia untuk customer pemilik pesanan.')
        order = get_object_or_404(
            Order.objects.filter(customer=request.user, status__in=(
                Order.Status.PENDING, Order.Status.READY_TO_PICKUP,
            )),
            pk=pk,
        )
        return Response({'pickup_code': order.pickup_code})


@method_decorator(never_cache, name='dispatch')
class OrderAction(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]

    def post(self, request, pk, action):
        if action not in ('cancel', 'ready', 'complete'):
            raise NotFound()
        allowed = is_customer(request.user) if action == 'cancel' else is_merchant(request.user)
        if not allowed:
            raise PermissionDenied('Akun ini tidak dapat menjalankan aksi tersebut.')
        if request.content_type.split(';', 1)[0].strip().lower() != 'application/json':
            raise UnsupportedMediaType(request.content_type)
        payload = request.data
        if not isinstance(payload, dict):
            return Response({'detail': 'Data pesanan harus berupa objek JSON.'},
                            status=status.HTTP_400_BAD_REQUEST)
        pickup_code = ''
        if action == 'complete':
            data = PickupVerificationSerializer(data=payload)
            data.is_valid(raise_exception=True)
            pickup_code = data.validated_data['pickup_code']
        try:
            order = transition_order(request.user, pk, action, pickup_code)
        except ValidationError as error:
            return Response({'detail': ' '.join(error.messages)}, status=status.HTTP_409_CONFLICT)
        return Response(OrderSerializer(order).data)
