from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.generics import ListAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import is_customer

from .forms import ImpactLogForm
from .models import ImpactLog

MONTH_NAMES_SHORT_ID = [
    'Jan', 'Feb', 'Mar', 'Apr', 'Mei', 'Jun',
    'Jul', 'Agu', 'Sep', 'Okt', 'Nov', 'Des',
]
MONTH_NAMES_FULL_ID = [
    'Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni',
    'Juli', 'Agustus', 'September', 'Oktober', 'November', 'Desember',
]


def _filter_logs_by_period(queryset, period):
    now = timezone.now()
    if period == 'weekly':
        return queryset.filter(created_at__gte=now - timedelta(days=7))
    if period == 'monthly':
        return queryset.filter(created_at__gte=now - timedelta(days=30))
    return queryset


class ImpactLogSerializer(serializers.ModelSerializer):
    store_name = serializers.SerializerMethodField()
    food_weight_kg = serializers.SerializerMethodField()
    source_display = serializers.CharField(source='get_source_display', read_only=True)
    formatted_date = serializers.SerializerMethodField()
    money_saved = serializers.SerializerMethodField()
    carbon_prevented_kg = serializers.SerializerMethodField()

    class Meta:
        model = ImpactLog
        fields = (
            'id', 'food_name', 'quantity', 'original_price', 'discounted_price',
            'source', 'source_display', 'order_id','notes', 'store_name',
            'food_weight_kg', 'money_saved', 'carbon_prevented_kg',
            'formatted_date', 'created_at',
        )

    def get_store_name(self, obj):
        if obj.source == 'order':
            orders_map = self.context.get('orders_map', {})
            return orders_map.get(obj.order_id, '[Nama Toko]')
        return obj.notes.strip() if obj.notes.strip() else '[Nama Toko]'

    def get_food_weight_kg(self, obj):
        return round(obj.quantity * 0.3, 1)

    def get_money_saved(self, obj):
        return float(obj.money_saved)

    def get_carbon_prevented_kg(self, obj):
        return round(obj.carbon_prevented_kg, 1)

    def get_formatted_date(self, obj):
        dt = timezone.localtime(obj.created_at)
        return f"{dt.day} {MONTH_NAMES_FULL_ID[dt.month - 1]} {dt.year}"


class ImpactLogList(ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ImpactLogSerializer

    def get_queryset(self):
        if not is_customer(self.request.user):
            raise PermissionDenied('Jurnal dampak hanya tersedia untuk Customer.')
        period = self.request.query_params.get('period', 'all')
        qs = ImpactLog.objects.filter(user=self.request.user).order_by('-created_at', '-pk')
        return _filter_logs_by_period(qs, period)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        logs = self.get_queryset()
        order_ids = [l.order_id for l in logs if l.source == 'order' and l.order_id]
        orders_map = {}
        if order_ids:
            from order.models import Order
            orders = Order.objects.filter(pk__in=order_ids).select_related(
                'surprise_bag__merchant__merchant_store'
            )
            for ord_obj in orders:
                store = getattr(ord_obj.surprise_bag.merchant, 'merchant_store', None)
                orders_map[ord_obj.pk] = store.name if store else '[Nama Toko]'
        context['orders_map'] = orders_map
        return context


class ImpactSummaryAPI(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not is_customer(request.user):
            raise PermissionDenied('Ringkasan dampak hanya tersedia untuk Customer.')

        period = request.query_params.get('period', 'monthly')
        all_user_logs = ImpactLog.objects.filter(user=request.user)
        filtered_logs = _filter_logs_by_period(all_user_logs, period)

        total_bags = sum(l.quantity for l in filtered_logs)
        total_food_kg = round(total_bags * 0.3, 1)
        total_carbon_kg = round(sum(l.carbon_prevented_kg for l in filtered_logs), 1)
        total_saved = sum(l.money_saved for l in filtered_logs)
        equivalent_km = int(round(total_carbon_kg * 4.0))

        saved_int = int(total_saved)
        if saved_int >= 1000000:
            money_display = f"{round(saved_int / 1000000, 1)} jt"
        elif saved_int >= 1000:
            money_display = f"{saved_int // 1000} rb"
        else:
            money_display = f"{saved_int}"

        now = timezone.now()
        months_data = []
        for i in range(5, -1, -1):
            ref_date = now - timedelta(days=i * 30)
            m_start = ref_date.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            m_next = (m_start + timedelta(days=32)).replace(day=1)
            m_logs = all_user_logs.filter(created_at__gte=m_start, created_at__lt=m_next)
            m_carbon = round(sum(l.carbon_prevented_kg for l in m_logs), 1)
            months_data.append({
                'label': MONTH_NAMES_SHORT_ID[m_start.month - 1],
                'carbon_kg': m_carbon,
            })

        max_carbon = max([m['carbon_kg'] for m in months_data] + [1.0])
        for m in months_data:
            m['percent'] = int(round((m['carbon_kg'] / max_carbon) * 100)) if m['carbon_kg'] > 0 else 0

        all_time_bags = sum(l.quantity for l in all_user_logs)
        if all_time_bags < 5:
            level_num, level_name, target_bags, next_name = 1, 'Seedling Saver', 5, 'Food Rescuer'
            progress_pct = int(round((all_time_bags / 5) * 100))
        elif all_time_bags < 12:
            level_num, level_name, target_bags, next_name = 2, 'Food Rescuer', 12, 'Waste Warrior'
            progress_pct = int(round((all_time_bags / 12) * 100))
        elif all_time_bags < 20:
            level_num, level_name, target_bags, next_name = 3, 'Waste Warrior', 20, 'Planet Protector'
            progress_pct = int(round((all_time_bags / 20) * 100))
        else:
            level_num, level_name, target_bags, next_name = 4, 'Planet Protector', all_time_bags, 'Earth Guardian'
            progress_pct = 100

        rem_bags = max(0, target_bags - all_time_bags)
        if rem_bags > 0:
            level_desc = f"Kamu sudah menyelamatkan {all_time_bags} bag. Sedikit lagi menuju {next_name}!"
        else:
            level_desc = f"Luar biasa! Kamu sudah menyelamatkan {all_time_bags} bag dan mencapai level tertinggi!"

        return Response({
            'total_food_kg': total_food_kg,
            'total_carbon_kg': total_carbon_kg,
            'total_money_saved': float(total_saved),
            'money_saved_display': money_display,
            'total_bags_count': total_bags,
            'equivalent_km': equivalent_km,
            'period': period,
            'monthly_trend': months_data,
            'level': {
                'number': level_num,
                'name': level_name,
                'description': level_desc,
                'current_bags': all_time_bags,
                'target_bags': target_bags,
                'progress_pct': min(100, max(0, progress_pct)),
            },
        })

    def _validate_and_save_log(data, instance=None):
        form = ImpactLogForm(data, instance=instance)
        if not form.is_valid():
            raise ValidationError({field: list(errors) for field, errors in form.errors.items()})
        cleaned = form.cleaned_data
        if cleaned['quantity'] < 1:
            raise ValidationError({'quantity': ['Jumlah porsi minimal 1.']})
        if cleaned['original_price'] < 0 or cleaned['discounted_price'] < 0:
            raise ValidationError({'original_price': ['Harga tidak boleh bernilai negatif.']})
        return form


class ImpactLogCreateAPI(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not is_customer(request.user):
            raise PermissionDenied('Hanya Customer yang dapat mencatat log dampak.')
        form = _validate_and_save_log(request.data)
        log = form.save(commit=False)
        log.user = request.user
        log.source = 'manual'
        log.save()
        serializer = ImpactLogSerializer(log, context={'orders_map': {}})
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class ImpactLogEditAPI(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if not is_customer(request.user):
            raise PermissionDenied('Hanya Customer yang dapat mengubah log dampak.')
        log = ImpactLog.objects.filter(pk=pk, user=request.user).first()
        if log is None:
            raise NotFound('Catatan dampak tidak ditemukan.')
        if log.source == 'order':
            raise PermissionDenied('Catatan otomatis dari pesanan tidak dapat diubah.')
        form = _validate_and_save_log(request.data, instance=log)
        log = form.save()
        serializer = ImpactLogSerializer(log, context={'orders_map': {}})
        return Response(serializer.data, status=status.HTTP_200_OK)


class ImpactLogDeleteAPI(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if not is_customer(request.user):
            raise PermissionDenied('Hanya Customer yang dapat menghapus log dampak.')
        log = ImpactLog.objects.filter(pk=pk, user=request.user).first()
        if log is None:
            raise NotFound('Catatan dampak tidak ditemukan.')
        if log.source == 'order':
            raise PermissionDenied('Catatan otomatis dari pesanan tidak dapat dihapus.')
        log.delete()
        return Response({'detail': 'Catatan berhasil dihapus.'}, status=status.HTTP_200_OK)