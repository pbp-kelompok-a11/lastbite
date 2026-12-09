"""
API DRF Modul Surprise Bag untuk aplikasi mobile (Flutter).

Aturan bisnis (filter katalog, validasi diskon 30–50%, jam pickup, foto)
memakai ulang kode milik web: _catalog_filters/_filter_bags di views.py dan
SurpriseBagForm/SurpriseBagUpdateForm di forms.py. Jadi web dan mobile
selalu mengikuti aturan yang sama.
"""

import base64
import binascii
import io
from collections.abc import Mapping

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from PIL import Image, UnidentifiedImageError
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, UnsupportedMediaType, ValidationError
from rest_framework.generics import ListAPIView
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny, BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import is_customer, is_merchant

from .forms import MAX_DISCOUNT, MAX_PHOTO_SIZE, MIN_DISCOUNT, SurpriseBagForm, SurpriseBagUpdateForm
from .models import BagWishlist, SurpriseBag
from .views import CATALOG_PAGE_SIZE, CATALOG_SORT_CHOICES, _catalog_filters, _filter_bags

MAX_STOCK = 2_147_483_647  # batas PositiveIntegerField di database


# =========================================================
# PERMISSION & HELPER
# =========================================================

class IsMerchant(BasePermission):
    message = 'Fitur ini khusus untuk akun Merchant.'

    def has_permission(self, request, view):
        return is_merchant(request.user)


class IsCustomer(BasePermission):
    message = 'Fitur ini khusus untuk akun Customer.'

    def has_permission(self, request, view):
        return is_customer(request.user)


class JsonWritesOnly:
    """
    POST wajib berformat JSON (sama seperti API Community).
    Auth API tidak memeriksa CSRF, jadi dengan mewajibkan application/json
    browser dari situs lain dipaksa melakukan preflight CORS terlebih dahulu.
    """

    parser_classes = [JSONParser]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        media_type = request.content_type.split(';', 1)[0].strip().lower()
        if request.method == 'POST' and media_type != 'application/json':
            raise UnsupportedMediaType(request.content_type)


def _bag_not_found():
    return NotFound('Surprise Bag tidak ditemukan.')


def _visible_bag(request, pk):
    """Bag aktif untuk semua orang; bag nonaktif hanya untuk pemiliknya."""
    bag = SurpriseBag.objects.select_related('merchant__merchant_store').filter(pk=pk).first()
    if bag is None or (not bag.is_active and bag.merchant_id != request.user.pk):
        raise _bag_not_found()
    return bag


def _owned_bag(request, pk, *, for_update=False):
    """
    Bag milik merchant yang sedang login. Milik merchant lain dibalas 404
    (bukan 403) supaya keberadaan paket orang lain tidak bocor (cegah IDOR).
    """
    bags = SurpriseBag.objects.select_related('merchant__merchant_store')
    if for_update:
        bags = bags.select_for_update(of=('self',))
    bag = bags.filter(pk=pk, merchant=request.user).first()
    if bag is None:
        raise _bag_not_found()
    return bag


def _absolute(request, url):
    """Ubah '/media/...' menjadi URL lengkap agar bisa dibuka dari aplikasi."""
    if not url:
        return None
    if url.startswith('/'):
        return request.build_absolute_uri(url)
    return url


def _serializer_context(request):
    return {'request': request, 'wishlisted_ids': BagWishlist.bag_ids_for(request.user)}


def _require_mapping(data):
    if not isinstance(data, Mapping):
        raise ValidationError({'detail': 'Data harus berupa objek JSON.'})
    # Field form hanya menerima nilai tunggal (teks/angka/boolean).
    nested = {key: ['Format nilai tidak valid.'] for key, value in data.items() if isinstance(value, (list, dict))}
    if nested:
        raise ValidationError(nested)
    return data


_PHOTO_FORMATS = {'JPEG': ('jpg', 'image/jpeg'), 'PNG': ('png', 'image/png'), 'WEBP': ('webp', 'image/webp')}


def _decode_photo(value):
    """
    Foto dikirim sebagai teks base64 (boleh data URL) karena pbp_django_auth
    tidak mendukung upload multipart. Hasilnya diperiksa lagi oleh form web.
    """
    if not isinstance(value, str):
        raise ValidationError({'photo': ['Foto tidak dapat dibaca.']})
    if value.startswith('data:'):
        value = value.partition(',')[2]
    # Base64 sekitar 4/3 ukuran aslinya: tolak lebih awal sebelum di-decode.
    if len(value) > MAX_PHOTO_SIZE * 4 // 3 + 4:
        raise ValidationError({'photo': ['Ukuran foto maksimal 5 MB.']})
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise ValidationError({'photo': ['Foto tidak dapat dibaca.']})
    if len(raw) > MAX_PHOTO_SIZE:
        raise ValidationError({'photo': ['Ukuran foto maksimal 5 MB.']})

    try:
        image_format = Image.open(io.BytesIO(raw)).format
    except (UnidentifiedImageError, OSError):
        image_format = None
    if image_format not in _PHOTO_FORMATS:
        raise ValidationError({'photo': ['File harus berupa gambar (JPG, PNG, atau WEBP).']})

    extension, content_type = _PHOTO_FORMATS[image_format]
    return SimpleUploadedFile(f'paket.{extension}', raw, content_type=content_type)


def _save_form(form_class, data, instance=None):
    """Validasi dengan form web, lalu kembalikan objek (belum disimpan). Error form -> HTTP 400."""
    data = dict(data)
    photo = data.pop('photo', None)
    files = {'photo': _decode_photo(photo)} if photo else None

    form = form_class(data=data, files=files, instance=instance)
    if not form.is_valid():
        raise ValidationError({field: list(errors) for field, errors in form.errors.items()})
    return form.save(commit=False)


# =========================================================
# SERIALIZER
# =========================================================

class SurpriseBagSerializer(serializers.ModelSerializer):
    """Format satu paket. Nama field disamakan dengan StoreBagSerializer (Merchant Store)."""

    category_label = serializers.CharField(source='get_category_display', read_only=True)
    original_price = serializers.FloatField(read_only=True)
    discounted_price = serializers.FloatField(read_only=True)
    discount_percent = serializers.IntegerField(read_only=True)
    pickup_start = serializers.TimeField(format='%H:%M', read_only=True)
    pickup_end = serializers.TimeField(format='%H:%M', read_only=True)
    image_url = serializers.SerializerMethodField()
    store_name = serializers.CharField(source='merchant_name', read_only=True)
    store_id = serializers.SerializerMethodField()
    is_available = serializers.BooleanField(read_only=True)
    is_wishlisted = serializers.SerializerMethodField()
    distance_km = serializers.SerializerMethodField()
    merchant_name = serializers.CharField(read_only=True)
    image_src = serializers.CharField(read_only=True)

    class Meta:
        model = SurpriseBag
        fields = (
            'id', 'name', 'description', 'category', 'category_label',
            'original_price', 'discounted_price', 'discount_percent', 'stock',
            'pickup_start', 'pickup_end', 'image_url', 'store_name', 'store_id',
            'is_active', 'is_available', 'is_wishlisted', 'distance_km',
            'merchant_name', 'image_src',
        )

    def get_image_url(self, bag):
        return _absolute(self.context['request'], bag.image_src)

    def get_store_id(self, bag):
        store = getattr(bag.merchant, 'merchant_store', None)
        return store.id if store else None

    def get_is_wishlisted(self, bag):
        return bag.id in self.context.get('wishlisted_ids', set())

    def get_distance_km(self, bag):
        return None if bag.distance_km is None else round(bag.distance_km, 2)


class SurpriseBagDetailSerializer(SurpriseBagSerializer):
    """Detail: tambahan flag agar Flutter tahu tombol mana yang ditampilkan."""

    is_owner = serializers.SerializerMethodField()
    can_wishlist = serializers.SerializerMethodField()
    can_order = serializers.SerializerMethodField()

    class Meta(SurpriseBagSerializer.Meta):
        fields = SurpriseBagSerializer.Meta.fields + ('is_owner', 'can_wishlist', 'can_order')

    def get_is_owner(self, bag):
        return bag.merchant_id == self.context['request'].user.pk

    def get_can_wishlist(self, bag):
        return is_customer(self.context['request'].user)

    def get_can_order(self, bag):
        return is_customer(self.context['request'].user) and bag.is_available


def _bag_payload(request, bag):
    return SurpriseBagDetailSerializer(bag, context=_serializer_context(request)).data


# =========================================================
# READ: KATALOG & DETAIL (Guest, Customer, Merchant)
# =========================================================

@method_decorator(never_cache, name='dispatch')
class SurpriseBagList(JsonWritesOnly, ListAPIView):
    """
    GET  /api/surprise-bags/?q=&category=&min_price=&max_price=&stock=&sort=&lat=&lng=
         Daftar paket aktif (list, tanpa paginasi). Default hanya yang stoknya ada.
    POST /api/surprise-bags/  (Merchant) membuat paket baru.
    """

    permission_classes = [AllowAny]
    serializer_class = SurpriseBagSerializer

    def get_queryset(self):
        return _filter_bags(_catalog_filters(self.request.query_params))

    def get_serializer_context(self):
        return _serializer_context(self.request)

    def post(self, request):
        if not is_merchant(request.user):
            raise PermissionDenied(IsMerchant.message)
        data = dict(_require_mapping(request.data))
        data.setdefault('is_active', True)  # paket baru langsung tampil kecuali diminta lain

        bag = _save_form(SurpriseBagForm, data)
        bag.merchant = request.user  # pemilik selalu dari session, bukan dari payload
        bag.save()
        return Response(
            {'bag': _bag_payload(request, bag), 'message': f'Surprise Bag "{bag.name}" berhasil dibuat.'},
            status=status.HTTP_201_CREATED,
        )


@method_decorator(never_cache, name='dispatch')
class SurpriseBagCatalog(APIView):
    """GET /api/surprise-bags/catalog/?...&page=  Katalog berhalaman (format sama dengan community/feed)."""

    permission_classes = [AllowAny]

    def get(self, request):
        paginator = Paginator(_filter_bags(_catalog_filters(request.query_params)), CATALOG_PAGE_SIZE)
        page = paginator.get_page(request.query_params.get('page'))
        serializer = SurpriseBagSerializer(page.object_list, many=True, context=_serializer_context(request))
        return Response({
            'count': paginator.count,
            'page': page.number,
            'page_size': paginator.per_page,
            'total_pages': paginator.num_pages,
            'results': serializer.data,
        })


class SurpriseBagOptions(APIView):
    """GET /api/surprise-bags/options/  Pilihan kategori & urutan, supaya Flutter tidak hardcode."""

    permission_classes = [AllowAny]

    def get(self, request):
        return Response({
            'categories': [
                {'value': value, 'label': label, 'emoji': SurpriseBag.CATEGORY_EMOJI.get(value, '')}
                for value, label in SurpriseBag.CATEGORY_CHOICES
            ],
            'sort_options': [{'value': value, 'label': label} for value, label in CATALOG_SORT_CHOICES],
            'discount_range': {'min': MIN_DISCOUNT, 'max': MAX_DISCOUNT},
        })


@method_decorator(never_cache, name='dispatch')
class SurpriseBagDetail(APIView):
    """GET /api/surprise-bags/<uuid>/"""

    permission_classes = [AllowAny]

    def get(self, request, pk):
        return Response(_bag_payload(request, _visible_bag(request, pk)))


# =========================================================
# WISHLIST (Customer)
# =========================================================

class SurpriseBagWishlistToggle(JsonWritesOnly, APIView):
    """POST /api/surprise-bags/<uuid>/wishlist/  Simpan atau hapus dari wishlist."""

    permission_classes = [IsCustomer]

    def post(self, request, pk):
        bag = SurpriseBag.objects.filter(pk=pk).first()
        if bag is None:
            raise _bag_not_found()

        existing = BagWishlist.objects.filter(customer=request.user, bag=bag)
        # menghapus selalu boleh, termasuk paket yang sudah dinonaktifkan merchant
        if existing.exists():
            existing.delete()
            return Response({'wishlisted': False, 'message': 'Paket dihapus dari Wishlist.'})

        if not bag.is_active:
            raise NotFound('Surprise Bag ini sedang tidak aktif.')
        BagWishlist.objects.get_or_create(customer=request.user, bag=bag)
        return Response({'wishlisted': True, 'message': 'Paket disimpan ke Wishlist.'})


# =========================================================
# KELOLA PAKET (Merchant pemilik)
# =========================================================

@method_decorator(never_cache, name='dispatch')
class MySurpriseBags(APIView):
    """GET /api/surprise-bags/mine/?status=all|active|inactive  Inventaris milik merchant."""

    permission_classes = [IsMerchant]

    def get(self, request):
        bags = request.user.surprise_bags.select_related('merchant__merchant_store')
        status_filter = request.query_params.get('status', 'all')
        if status_filter == 'active':
            bags = bags.filter(is_active=True)
        elif status_filter == 'inactive':
            bags = bags.filter(is_active=False)
        serializer = SurpriseBagSerializer(bags, many=True, context=_serializer_context(request))
        return Response(serializer.data)


class SurpriseBagEdit(JsonWritesOnly, APIView):
    """
    POST /api/surprise-bags/<uuid>/edit/
    Field yang boleh diubah (sama dengan form edit web): photo, discounted_price,
    stock, pickup_start, pickup_end, is_active. Field yang tidak dikirim tetap.
    """

    permission_classes = [IsMerchant]

    @transaction.atomic
    def post(self, request, pk):
        bag = _owned_bag(request, pk, for_update=True)
        payload = _require_mapping(request.data)
        current = {
            'discounted_price': bag.discounted_price,
            'stock': bag.stock,
            'pickup_start': bag.pickup_start.strftime('%H:%M'),
            'pickup_end': bag.pickup_end.strftime('%H:%M'),
            'is_active': bag.is_active,
        }
        allowed = set(SurpriseBagUpdateForm.Meta.fields)
        data = {**current, **{key: value for key, value in payload.items() if key in allowed}}

        bag = _save_form(SurpriseBagUpdateForm, data, instance=bag)
        bag.save()
        return Response({'bag': _bag_payload(request, bag), 'message': f'Surprise Bag "{bag.name}" berhasil diperbarui.'})


class SurpriseBagDelete(JsonWritesOnly, APIView):
    """
    POST /api/surprise-bags/<uuid>/delete/
    Paket yang sudah punya pesanan tidak bisa dihapus (riwayat Order dijaga),
    jadi otomatis dinonaktifkan, sama seperti di web.
    """

    permission_classes = [IsMerchant]

    def post(self, request, pk):
        bag = _owned_bag(request, pk)
        name = bag.name
        try:
            with transaction.atomic():
                bag.delete()
        except ProtectedError:
            bag.is_active = False
            bag.save(update_fields=['is_active', 'updated_at'])
            return Response({
                'deleted': False,
                'deactivated': True,
                'message': f'Paket "{name}" dinonaktifkan karena memiliki riwayat pesanan.',
            })
        return Response({'deleted': True, 'deactivated': False, 'message': f'Surprise Bag "{name}" berhasil dihapus.'})


def _read_int(payload, key):
    value = payload[key]
    # bool adalah turunan int di Python, jadi ditolak secara eksplisit
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError({key: ['Harus berupa bilangan bulat.']})
    return value


class SurpriseBagStock(JsonWritesOnly, APIView):
    """POST /api/surprise-bags/<uuid>/stock/  Body: {"delta": 1} atau {"stock": 10}"""

    permission_classes = [IsMerchant]

    @transaction.atomic
    def post(self, request, pk):
        bag = _owned_bag(request, pk, for_update=True)
        payload = _require_mapping(request.data)
        if 'delta' in payload:
            new_stock = bag.stock + _read_int(payload, 'delta')
        elif 'stock' in payload:
            new_stock = _read_int(payload, 'stock')
        else:
            raise ValidationError({'detail': 'Kirim "delta" atau "stock".'})

        if new_stock < 0:
            raise ValidationError({'stock': ['Stok tidak boleh negatif.']})
        if new_stock > MAX_STOCK:
            raise ValidationError({'stock': ['Stok terlalu besar.']})

        bag.stock = new_stock
        bag.save(update_fields=['stock', 'updated_at'])
        return Response({'bag': _bag_payload(request, bag), 'message': f'Stok diperbarui menjadi {bag.stock}.'})


class SurpriseBagToggleActive(JsonWritesOnly, APIView):
    """POST /api/surprise-bags/<uuid>/toggle-active/  Body opsional: {"is_active": true}"""

    permission_classes = [IsMerchant]

    @transaction.atomic
    def post(self, request, pk):
        bag = _owned_bag(request, pk, for_update=True)
        payload = _require_mapping(request.data)
        if 'is_active' in payload:
            if not isinstance(payload['is_active'], bool):
                raise ValidationError({'is_active': ['Harus berupa true atau false.']})
            bag.is_active = payload['is_active']
        else:
            bag.is_active = not bag.is_active

        bag.save(update_fields=['is_active', 'updated_at'])
        message = 'Paket ditampilkan di katalog.' if bag.is_active else 'Paket disembunyikan dari katalog.'
        return Response({'bag': _bag_payload(request, bag), 'message': message})