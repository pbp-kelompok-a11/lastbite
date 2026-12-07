"""
API DRF Modul Merchant Store untuk aplikasi mobile (Flutter).
"""

import base64
import binascii
import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from PIL import Image, UnidentifiedImageError
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, ParseError
from rest_framework.permissions import AllowAny, BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import is_customer, is_merchant
from surprise_bag.models import BagWishlist, SurpriseBag

from .forms import MAX_PHOTO_SIZE, MerchantStoreForm
from .models import MerchantStore, StoreRating, StoreWishlist
from .ratings import get_rating, get_rating_map
from .services import GeocodingError, bounding_box, geocode_address, haversine_km
from .views import (
    MAX_RADIUS_KM,
    MAX_RESULTS,
    _directory_stores,
    _is_throttled,
    _parse_float,
    _wishlisted_ids,
)


# =========================================================
# PERMISSION
# =========================================================

class IsCustomer(BasePermission):
    message = 'Fitur ini khusus untuk akun customer.'

    def has_permission(self, request, view):
        return request.user.is_authenticated and is_customer(request.user)


class IsMerchant(BasePermission):
    message = 'Fitur ini khusus untuk akun merchant.'

    def has_permission(self, request, view):
        return request.user.is_authenticated and is_merchant(request.user)


# =========================================================
# HELPER
# =========================================================

def _absolute(request, url):
    """Ubah '/media/...' menjadi URL lengkap agar bisa dibuka dari aplikasi."""
    if not url:
        return None
    if url.startswith('/') and request is not None:
        return request.build_absolute_uri(url)
    return url


def _with_bag_count(queryset):
    return queryset.annotate(
        bag_count=Count(
            'owner__surprise_bags',
            filter=Q(
                owner__surprise_bags__is_active=True,
                owner__surprise_bags__stock__gt=0,
            ),
        ),
    )


def _read_location(params, *, allow_radius=True):
    """
    Membaca lat, lng, radius dari query string.
    Return (lat, lng, radius) atau raise ParseError (HTTP 400).
    """
    try:
        lat = _parse_float(params.get('lat'), -90, 90)
        lng = _parse_float(params.get('lng'), -180, 180)
        radius = (
            _parse_float(params.get('radius'), 0.1, MAX_RADIUS_KM)
            if allow_radius else None
        )
    except ValueError:
        raise ParseError('Parameter lat, lng, atau radius tidak valid.')

    if (lat is None) != (lng is None):
        raise ParseError('lat dan lng harus dikirim bersamaan.')
    if radius is not None and lat is None:
        raise ParseError('Tentukan lokasi terlebih dahulu untuk memakai filter radius.')
    return lat, lng, radius


def _get_store_or_404(queryset, **filters):
    """Seperti get_object_or_404, tapi dengan pesan berbahasa Indonesia."""
    store = queryset.filter(**filters).first()
    if store is None:
        raise NotFound('Toko tidak ditemukan.')
    return store


def _distance(store, lat, lng):
    if lat is None or not store.has_coordinates:
        return None
    return haversine_km(lat, lng, store.latitude, store.longitude)


def _store_context(request, stores, distances=None):
    """Context bersama untuk serializer toko: rating, wishlist, jarak."""
    return {
        'request': request,
        'rating_map': get_rating_map([store.id for store in stores]),
        'wishlisted_ids': _wishlisted_ids(request.user),
        'distances': distances or {},
    }


def _apply_geocode(store):
    """
    Isi latitude/longitude dari alamat toko.
    Return pesan peringatan (str) jika gagal, None jika berhasil.
    Kegagalan geocoding tidak membatalkan penyimpanan toko (sama seperti web).
    """
    try:
        result = geocode_address(store.address)
    except GeocodingError:
        store.latitude = store.longitude = None
        return (
            'Toko tersimpan, tetapi layanan peta (OpenStreetMap) sedang tidak '
            'dapat dihubungi. Simpan ulang beberapa saat lagi untuk memuat lokasi peta.'
        )

    if result is None:
        store.latitude = store.longitude = None
        return (
            'Toko tersimpan, tetapi alamat belum ditemukan di peta. Coba perbarui '
            'alamat dengan nama jalan, kelurahan, dan kota yang lebih jelas.'
        )

    store.latitude = result['lat']
    store.longitude = result['lng']
    return None


_PHOTO_FORMATS = {'JPEG': ('jpg', 'image/jpeg'), 'PNG': ('png', 'image/png'), 'WEBP': ('webp', 'image/webp')}


def _decode_photo(value):
    """Ubah foto base64 (boleh berupa data URL) menjadi file unggahan."""
    if value.startswith('data:'):
        _, _, value = value.partition(',')
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise serializers.ValidationError({'photo': ['Foto tidak dapat dibaca.']})

    if len(raw) > MAX_PHOTO_SIZE:
        raise serializers.ValidationError({'photo': ['Ukuran foto maksimal 5 MB.']})

    try:
        image_format = Image.open(io.BytesIO(raw)).format
    except (UnidentifiedImageError, OSError):
        image_format = None
    if image_format not in _PHOTO_FORMATS:
        raise serializers.ValidationError(
            {'photo': ['File harus berupa gambar (JPG, PNG, atau WEBP).']}
        )

    extension, content_type = _PHOTO_FORMATS[image_format]
    return SimpleUploadedFile(f'toko.{extension}', raw, content_type=content_type)


# =========================================================
# SERIALIZER
# =========================================================

class StoreBagSerializer(serializers.ModelSerializer):
    """Paket Surprise Bag (data milik modul Surprise Bag, di sini hanya dibaca)."""

    original_price = serializers.FloatField()
    discounted_price = serializers.FloatField()
    discount_percent = serializers.IntegerField()
    pickup_start = serializers.TimeField(format='%H:%M')
    pickup_end = serializers.TimeField(format='%H:%M')
    image_url = serializers.SerializerMethodField()
    store_name = serializers.CharField(source='merchant_name')
    store_id = serializers.SerializerMethodField()

    class Meta:
        model = SurpriseBag
        fields = (
            'id', 'name', 'description', 'category', 'original_price',
            'discounted_price', 'discount_percent', 'stock', 'pickup_start',
            'pickup_end', 'image_url', 'store_name', 'store_id', 'is_available',
        )

    def get_image_url(self, bag):
        return _absolute(self.context.get('request'), bag.image_src)

    def get_store_id(self, bag):
        store = getattr(bag.merchant, 'merchant_store', None)
        return store.id if store else None


class MerchantStoreSerializer(serializers.ModelSerializer):
    """Ringkasan toko untuk direktori, peta, dan wishlist."""

    opening_time = serializers.TimeField(format='%H:%M')
    closing_time = serializers.TimeField(format='%H:%M')
    hours = serializers.CharField(source='hours_display')
    is_open = serializers.SerializerMethodField()
    photo = serializers.SerializerMethodField()
    distance_km = serializers.SerializerMethodField()
    rating = serializers.SerializerMethodField()
    rating_count = serializers.SerializerMethodField()
    bag_count = serializers.SerializerMethodField()
    wishlisted = serializers.SerializerMethodField()

    class Meta:
        model = MerchantStore
        fields = (
            'id', 'name', 'description', 'address', 'phone', 'business_email',
            'opening_time', 'closing_time', 'hours', 'is_open', 'is_active',
            'photo', 'latitude', 'longitude', 'distance_km', 'rating',
            'rating_count', 'bag_count', 'wishlisted',
        )

    def get_is_open(self, store):
        return store.is_open_now()

    def get_photo(self, store):
        return _absolute(self.context.get('request'), store.photo.url if store.photo else '')

    def get_distance_km(self, store):
        distance = self.context.get('distances', {}).get(store.id)
        return None if distance is None else round(distance, 2)

    def _rating(self, store):
        return self.context.get('rating_map', {}).get(store.id, (None, 0))

    def get_rating(self, store):
        return self._rating(store)[0]

    def get_rating_count(self, store):
        return self._rating(store)[1]

    def get_bag_count(self, store):
        bag_count = getattr(store, 'bag_count', None)
        if bag_count is None:
            bag_count = SurpriseBag.objects.filter(
                merchant_id=store.owner_id, is_active=True, stock__gt=0,
            ).count()
        return bag_count

    def get_wishlisted(self, store):
        return store.id in self.context.get('wishlisted_ids', set())


class MerchantStoreDetailSerializer(MerchantStoreSerializer):
    """Detail toko: tambahan status pengguna dan paket yang tersedia."""

    is_owner = serializers.SerializerMethodField()
    can_wishlist = serializers.SerializerMethodField()
    can_rate = serializers.SerializerMethodField()
    user_rating = serializers.SerializerMethodField()
    bags = serializers.SerializerMethodField()

    class Meta(MerchantStoreSerializer.Meta):
        fields = MerchantStoreSerializer.Meta.fields + (
            'is_owner', 'can_wishlist', 'can_rate', 'user_rating', 'bags',
        )

    def _user(self):
        request = self.context.get('request')
        return request.user if request else None

    def get_is_owner(self, store):
        user = self._user()
        return bool(user and user.is_authenticated and store.owner_id == user.id)

    def get_can_wishlist(self, store):
        user = self._user()
        return bool(user and is_customer(user))

    def get_can_rate(self, store):
        return self.get_can_wishlist(store)

    def get_user_rating(self, store):
        user = self._user()
        if not (user and is_customer(user)):
            return 0
        return (
            StoreRating.objects.filter(customer=user, store=store)
            .values_list('rating', flat=True).first()
            or 0
        )

    def get_bags(self, store):
        bags = (
            SurpriseBag.objects
            .filter(merchant_id=store.owner_id, is_active=True, stock__gt=0)
            .select_related('merchant__merchant_store')
            .order_by('pickup_start', 'name')
        )
        return StoreBagSerializer(bags, many=True, context=self.context).data


class MerchantStoreWriteSerializer(serializers.Serializer):
    """
    Data form Buat/Edit toko dari aplikasi.
    Validasi akhirnya memakai MerchantStoreForm milik web,
    jadi aturan nama, alamat, telepon, jam, dan foto sama persis.
    """

    name = serializers.CharField(max_length=120)
    description = serializers.CharField(allow_blank=True, required=False)
    address = serializers.CharField(max_length=255)
    phone = serializers.CharField(max_length=20)
    business_email = serializers.CharField(allow_blank=True, required=False)
    opening_time = serializers.TimeField(input_formats=['%H:%M', '%H:%M:%S'])
    closing_time = serializers.TimeField(input_formats=['%H:%M', '%H:%M:%S'])
    # Foto dikirim sebagai teks base64 karena pbp_django_auth tidak mendukung upload file.
    photo = serializers.CharField(required=False, allow_blank=True, write_only=True)

    FORM_FIELDS = (
        'name', 'description', 'address', 'phone',
        'business_email', 'opening_time', 'closing_time',
    )

    def validate(self, attrs):
        instance = self.instance
        data = {}
        for field in self.FORM_FIELDS:
            if field in attrs:
                data[field] = attrs[field]
            elif instance is not None:
                data[field] = getattr(instance, field)
            else:
                data[field] = ''

        files = {}
        if attrs.get('photo'):
            files['photo'] = _decode_photo(attrs['photo'])

        form = MerchantStoreForm(data=data, files=files or None, instance=instance)
        if not form.is_valid():
            raise serializers.ValidationError(
                {field: list(errors) for field, errors in form.errors.items()}
            )
        self._form = form
        return attrs

    def save_store(self, owner=None):
        """Simpan lewat form, geocode bila perlu. Return (store, warning)."""
        form = self._form
        is_new = form.instance.pk is None
        address_changed = 'address' in form.changed_data

        store = form.save(commit=False)
        if owner is not None:
            store.owner = owner

        warning = None
        if is_new or address_changed or not store.has_coordinates:
            warning = _apply_geocode(store)
        store.save()
        return store, warning


# =========================================================
# READ: DIREKTORI & DETAIL (Guest, Customer, Merchant)
# =========================================================

class MerchantStoreList(APIView):
    """
    GET /api/merchant-stores/?q=&lat=&lng=&radius=&open=1

    Daftar toko aktif. Jika lat & lng dikirim, hasil diurutkan dari yang
    terdekat dan memuat distance_km. radius (km) menyaring berdasarkan jarak.
    """

    permission_classes = [AllowAny]

    def get(self, request):
        lat, lng, radius = _read_location(request.query_params)

        stores = _with_bag_count(_directory_stores().filter(is_active=True))

        query = request.query_params.get('q', '').strip()
        if query:
            stores = stores.filter(
                Q(name__icontains=query)
                | Q(address__icontains=query)
                | Q(description__icontains=query)
            )

        if radius is not None:
            min_lat, max_lat, min_lng, max_lng = bounding_box(lat, lng, radius)
            stores = stores.filter(
                latitude__range=(min_lat, max_lat),
                longitude__range=(min_lng, max_lng),
            )

        only_open = request.query_params.get('open') == '1'

        rows = []
        for store in stores.order_by('name', 'pk'):
            if only_open and not store.is_open_now():
                continue
            distance = _distance(store, lat, lng)
            if radius is not None and (distance is None or distance > radius):
                continue
            rows.append((store, distance))

        if lat is not None:
            # Toko tanpa koordinat diletakkan paling belakang.
            rows.sort(key=lambda row: (row[1] is None, row[1] or 0, row[0].name.lower()))

        rows = rows[:MAX_RESULTS]
        result = [store for store, _ in rows]
        distances = {store.id: distance for store, distance in rows}

        serializer = MerchantStoreSerializer(
            result, many=True, context=_store_context(request, result, distances),
        )
        return Response(serializer.data)


class MerchantStoreDetail(APIView):
    """GET /api/merchant-stores/<id>/?lat=&lng="""

    permission_classes = [AllowAny]

    def get(self, request, pk):
        lat, lng, _ = _read_location(request.query_params, allow_radius=False)
        store = _get_store_or_404(_with_bag_count(MerchantStore.objects.all()), pk=pk)

        is_owner = request.user.is_authenticated and store.owner_id == request.user.id
        if not store.is_active and not is_owner:
            raise NotFound('Toko tidak ditemukan.')

        context = _store_context(request, [store], {store.id: _distance(store, lat, lng)})
        return Response(MerchantStoreDetailSerializer(store, context=context).data)


# =========================================================
# WISHLIST & RATING (Customer)
# =========================================================

class WishlistView(APIView):
    """GET /api/merchant-stores/wishlist/?lat=&lng= : toko dan paket yang disimpan."""

    permission_classes = [IsCustomer]

    def get(self, request):
        lat, lng, _ = _read_location(request.query_params, allow_radius=False)

        store_ids = list(
            StoreWishlist.objects.filter(customer=request.user)
            .values_list('store_id', flat=True)
        )
        stores_by_id = _with_bag_count(MerchantStore.objects.filter(pk__in=store_ids)).in_bulk()
        # Urutan mengikuti waktu disimpan (terbaru dulu), sama seperti web.
        stores = [stores_by_id[pk] for pk in store_ids if pk in stores_by_id]
        distances = {store.id: _distance(store, lat, lng) for store in stores}

        bags = [
            item.bag
            for item in BagWishlist.objects
            .filter(customer=request.user, bag__is_active=True)
            .select_related('bag__merchant__merchant_store')
        ]

        return Response({
            'stores': MerchantStoreSerializer(
                stores, many=True, context=_store_context(request, stores, distances),
            ).data,
            'bags': StoreBagSerializer(bags, many=True, context={'request': request}).data,
        })


class WishlistToggleView(APIView):
    """POST /api/merchant-stores/<id>/wishlist/ : simpan atau hapus dari wishlist."""

    permission_classes = [IsCustomer]

    def post(self, request, pk):
        store = _get_store_or_404(MerchantStore.objects.all(), pk=pk)
        existing = StoreWishlist.objects.filter(customer=request.user, store=store)

        if existing.exists():
            existing.delete()
            return Response({'wishlisted': False, 'message': 'Toko dihapus dari Wishlist.'})

        if not store.is_active:
            raise NotFound('Toko ini sedang tidak aktif.')

        StoreWishlist.objects.get_or_create(customer=request.user, store=store)
        return Response({'wishlisted': True, 'message': 'Toko ditambahkan ke Wishlist.'})


class StoreRateSerializer(serializers.Serializer):
    rating = serializers.IntegerField(
        min_value=1, max_value=5,
        error_messages={
            'min_value': 'Rating harus antara 1 sampai 5 bintang.',
            'max_value': 'Rating harus antara 1 sampai 5 bintang.',
            'invalid': 'Rating harus berupa angka 1 sampai 5.',
        },
    )


class StoreRateView(APIView):
    """POST /api/merchant-stores/<id>/rate/ {"rating": 1-5}"""

    permission_classes = [IsCustomer]

    def post(self, request, pk):
        store = _get_store_or_404(MerchantStore.objects.all(), pk=pk, is_active=True)
        serializer = StoreRateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        saved, created = StoreRating.objects.update_or_create(
            customer=request.user,
            store=store,
            defaults={'rating': serializer.validated_data['rating']},
        )
        average, count = get_rating(store.id)
        return Response({
            'user_rating': saved.rating,
            'rating': average,
            'rating_count': count,
            'message': 'Rating berhasil disimpan.' if created else 'Rating berhasil diperbarui.',
        })


# =========================================================
# CREATE / UPDATE / DELETE: KELOLA TOKO (Merchant pemilik)
# =========================================================

class MyStoreView(APIView):
    """
    GET    /api/merchant-stores/my/  -> {"store": {...} | null}
    POST   /api/merchant-stores/my/  -> buat toko
    PATCH  /api/merchant-stores/my/  -> ubah sebagian data toko
    PUT    /api/merchant-stores/my/  -> sama dengan PATCH
    DELETE /api/merchant-stores/my/  -> hapus toko
    """

    permission_classes = [IsMerchant]

    def _own_store(self, request):
        return _with_bag_count(MerchantStore.objects.filter(owner=request.user)).first()

    def _store_payload(self, request, store):
        context = _store_context(request, [store])
        return MerchantStoreDetailSerializer(store, context=context).data

    def get(self, request):
        store = self._own_store(request)
        return Response({'store': self._store_payload(request, store) if store else None})

    def post(self, request):
        if self._own_store(request) is not None:
            return Response(
                {'detail': 'Kamu sudah memiliki profil toko.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = MerchantStoreWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                store, warning = serializer.save_store(owner=request.user)
        except IntegrityError:
            return Response(
                {'detail': 'Kamu sudah memiliki profil toko.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        store = self._own_store(request)
        return Response(
            {
                'store': self._store_payload(request, store),
                'message': 'Profil toko berhasil dibuat.',
                'warning': warning,
            },
            status=status.HTTP_201_CREATED,
        )

    def patch(self, request):
        store = self._own_store(request)
        if store is None:
            raise NotFound('Kamu belum memiliki profil toko.')

        serializer = MerchantStoreWriteSerializer(store, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        store, warning = serializer.save_store()

        store = self._own_store(request)
        return Response({
            'store': self._store_payload(request, store),
            'message': 'Profil toko berhasil diperbarui.',
            'warning': warning,
        })

    def put(self, request):
        return self.patch(request)

    def delete(self, request):
        store = self._own_store(request)
        if store is None:
            raise NotFound('Kamu belum memiliki profil toko.')
        store.delete()
        return Response({'message': 'Profil toko berhasil dihapus.'})


class MyStoreEditView(MyStoreView):
    """
    POST /api/merchant-stores/my/edit/

    CookieRequest (pbp_django_auth) hanya bisa GET/POST,
    jadi aplikasi memakai endpoint ini untuk mengubah toko.
    """

    http_method_names = ['post', 'options']

    def post(self, request):
        return self.patch(request)


class MyStoreDeleteView(MyStoreView):
    """POST /api/merchant-stores/my/delete/ (alternatif DELETE untuk aplikasi)."""

    http_method_names = ['post', 'options']

    def post(self, request):
        return self.delete(request)


class MyStoreToggleActiveView(APIView):
    """POST /api/merchant-stores/my/toggle-active/"""

    permission_classes = [IsMerchant]

    def post(self, request):
        store = MerchantStore.objects.filter(owner=request.user).first()
        if store is None:
            raise NotFound('Kamu belum memiliki profil toko.')

        store.is_active = not store.is_active
        store.save(update_fields=['is_active', 'updated_at'])
        message = (
            'Toko diaktifkan kembali dan tampil di direktori.'
            if store.is_active
            else 'Toko dinonaktifkan dan disembunyikan dari direktori.'
        )
        return Response({'is_active': store.is_active, 'message': message})


# =========================================================
# INTEGRASI PUBLIC API: GEOCODING NOMINATIM
# =========================================================

class GeocodeView(APIView):
    """GET /api/merchant-stores/geocode/?q=alamat -> {lat, lng, display_name}"""

    permission_classes = [AllowAny]

    def get(self, request):
        query = request.query_params.get('q', '').strip()
        if len(query) < 3:
            return Response({'detail': 'Masukkan minimal 3 karakter.'}, status=400)
        if len(query) > 255:
            return Response({'detail': 'Teks pencarian terlalu panjang.'}, status=400)
        if _is_throttled(request):
            return Response(
                {'detail': 'Terlalu banyak permintaan. Coba lagi sebentar lagi.'},
                status=429,
            )

        try:
            result = geocode_address(query)
        except GeocodingError:
            return Response(
                {'detail': 'Layanan peta sedang tidak dapat dihubungi. Coba lagi nanti.'},
                status=502,
            )
        if result is None:
            return Response(
                {'detail': 'Lokasi tidak ditemukan. Coba kata kunci yang lebih spesifik.'},
                status=404,
            )
        return Response(result)