"""Test API DRF Modul Merchant Store (dipakai aplikasi mobile)."""

import base64
import io
from datetime import time
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from PIL import Image
from rest_framework.test import APIClient, APITestCase

from accounts.models import UserProfile
from surprise_bag.models import BagWishlist, SurpriseBag

from .models import MerchantStore, StoreRating, StoreWishlist
from .services import GeocodingError

User = get_user_model()
BASE = '/api/merchant-stores/'
# Titik kampus UI Depok, sama dengan titik awal peta di web.
UI_LAT, UI_LNG = -6.3628, 106.8272


def make_user(username, role):
    user = User.objects.create_user(username=username, password='Lastbite#2026x')
    UserProfile.objects.create(user=user, role=role)
    return user


def png_base64():
    buffer = io.BytesIO()
    Image.new('RGB', (4, 4), 'green').save(buffer, format='PNG')
    return base64.b64encode(buffer.getvalue()).decode()


class MerchantStoreApiTestCase(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.customer = make_user('cust', UserProfile.Role.CUSTOMER)
        cls.merchant = make_user('merch', UserProfile.Role.MERCHANT)
        cls.far_merchant = make_user('merch-far', UserProfile.Role.MERCHANT)
        cls.new_merchant = make_user('merch-new', UserProfile.Role.MERCHANT)
        cls.inactive_merchant = make_user('merch-off', UserProfile.Role.MERCHANT)

        hours = {'opening_time': time(0, 0), 'closing_time': time(23, 59)}
        cls.near = MerchantStore.objects.create(
            owner=cls.merchant, name='Roti Senja', address='Jl. Margonda Raya No. 18, Beji, Depok',
            phone='081200001024', latitude=-6.3600, longitude=106.8300, **hours,
        )
        cls.far = MerchantStore.objects.create(
            owner=cls.far_merchant, name='Kopi Jauh', address='Jl. Sudirman, Jakarta Pusat',
            phone='081200001025', latitude=-6.2000, longitude=106.8200, **hours,
        )
        cls.inactive = MerchantStore.objects.create(
            owner=cls.inactive_merchant, name='Toko Tutup', address='Jl. Kukusan, Depok',
            phone='081200001026', is_active=False, **hours,
        )

        bag_fields = {
            'merchant': cls.merchant, 'description': 'Roti sisa hari ini',
            'original_price': 40000, 'discounted_price': 20000,
            'pickup_start': time(18), 'pickup_end': time(20),
        }
        cls.bag = SurpriseBag.objects.create(name='Roti Pilihan', stock=4, **bag_fields)
        SurpriseBag.objects.create(name='Habis', stock=0, **bag_fields)
        SurpriseBag.objects.create(name='Nonaktif', is_active=False, **bag_fields)

    def setUp(self):
        cache.clear()
        # Sama seperti aplikasi: request tanpa token CSRF.
        self.client = APIClient(enforce_csrf_checks=True)

    def login(self, user):
        self.client.force_login(user)


class DirectoryTests(MerchantStoreApiTestCase):
    def test_guest_sees_active_stores_only(self):
        response = self.client.get(BASE)
        self.assertEqual(response.status_code, 200)
        names = {store['name'] for store in response.json()}
        self.assertEqual(names, {'Roti Senja', 'Kopi Jauh'})

    def test_store_payload_fields(self):
        store = next(s for s in self.client.get(BASE).json() if s['id'] == self.near.id)
        self.assertEqual(store['hours'], '00:00 - 23:59')
        self.assertEqual(store['opening_time'], '00:00')
        self.assertEqual(store['bag_count'], 1)
        self.assertIn('is_open', store)
        self.assertIsNone(store['rating'])
        self.assertEqual(store['rating_count'], 0)
        self.assertFalse(store['wishlisted'])
        self.assertIsNone(store['distance_km'])

    def test_search_by_name_or_address(self):
        names = [s['name'] for s in self.client.get(BASE, {'q': 'jakarta'}).json()]
        self.assertEqual(names, ['Kopi Jauh'])

    def test_location_sorts_by_distance_and_radius_filters(self):
        stores = self.client.get(BASE, {'lat': UI_LAT, 'lng': UI_LNG}).json()
        self.assertEqual([s['name'] for s in stores], ['Roti Senja', 'Kopi Jauh'])
        self.assertLess(stores[0]['distance_km'], 1)

        nearby = self.client.get(BASE, {'lat': UI_LAT, 'lng': UI_LNG, 'radius': 3}).json()
        self.assertEqual([s['name'] for s in nearby], ['Roti Senja'])

    def test_invalid_location_params(self):
        for params in ({'lat': 'abc', 'lng': 1}, {'lat': UI_LAT}, {'radius': 3}):
            with self.subTest(params=params):
                response = self.client.get(BASE, params)
                self.assertEqual(response.status_code, 400)
                self.assertIsInstance(response.json()['detail'], str)

    def test_open_filter(self):
        with mock.patch.object(
            MerchantStore, 'is_open_now', autospec=True,
            side_effect=lambda store: store.pk == self.near.pk,
        ):
            names = [s['name'] for s in self.client.get(BASE, {'open': '1'}).json()]
        self.assertEqual(names, ['Roti Senja'])

    def test_rating_and_wishlist_flags_for_customer(self):
        StoreRating.objects.create(customer=self.customer, store=self.near, rating=4)
        StoreWishlist.objects.create(customer=self.customer, store=self.near)
        self.login(self.customer)
        store = next(s for s in self.client.get(BASE).json() if s['id'] == self.near.id)
        self.assertEqual(store['rating'], 4.0)
        self.assertEqual(store['rating_count'], 1)
        self.assertTrue(store['wishlisted'])


class DetailTests(MerchantStoreApiTestCase):
    def test_guest_reads_detail_with_available_bags(self):
        response = self.client.get(f'{BASE}{self.near.id}/', {'lat': UI_LAT, 'lng': UI_LNG})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['name'], 'Roti Senja')
        self.assertFalse(body['can_wishlist'])
        self.assertFalse(body['is_owner'])
        self.assertIsNotNone(body['distance_km'])
        self.assertEqual([bag['name'] for bag in body['bags']], ['Roti Pilihan'])
        bag = body['bags'][0]
        self.assertEqual(bag['discount_percent'], 50)
        self.assertEqual(bag['pickup_start'], '18:00')
        self.assertEqual(bag['store_id'], self.near.id)

    def test_customer_detail_shows_own_rating(self):
        StoreRating.objects.create(customer=self.customer, store=self.near, rating=5)
        self.login(self.customer)
        body = self.client.get(f'{BASE}{self.near.id}/').json()
        self.assertTrue(body['can_wishlist'])
        self.assertTrue(body['can_rate'])
        self.assertEqual(body['user_rating'], 5)

    def test_unknown_store_returns_indonesian_message(self):
        response = self.client.get(f'{BASE}999999/')
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()['detail'], 'Toko tidak ditemukan.')

    def test_inactive_store_hidden_except_for_owner(self):
        self.assertEqual(self.client.get(f'{BASE}{self.inactive.id}/').status_code, 404)
        self.login(self.inactive_merchant)
        response = self.client.get(f'{BASE}{self.inactive.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['is_owner'])


class WishlistAndRatingTests(MerchantStoreApiTestCase):
    def test_guest_and_merchant_cannot_use_wishlist(self):
        self.assertEqual(self.client.post(f'{BASE}{self.near.id}/wishlist/').status_code, 403)
        self.login(self.merchant)
        self.assertEqual(self.client.post(f'{BASE}{self.near.id}/wishlist/').status_code, 403)
        self.assertEqual(self.client.get(f'{BASE}wishlist/').status_code, 403)

    def test_toggle_and_list_wishlist(self):
        self.login(self.customer)
        first = self.client.post(f'{BASE}{self.near.id}/wishlist/')
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()['wishlisted'])

        BagWishlist.objects.create(customer=self.customer, bag=self.bag)
        body = self.client.get(f'{BASE}wishlist/', {'lat': UI_LAT, 'lng': UI_LNG}).json()
        self.assertEqual([s['name'] for s in body['stores']], ['Roti Senja'])
        self.assertTrue(body['stores'][0]['wishlisted'])
        self.assertIsNotNone(body['stores'][0]['distance_km'])
        self.assertEqual([b['name'] for b in body['bags']], ['Roti Pilihan'])

        second = self.client.post(f'{BASE}{self.near.id}/wishlist/')
        self.assertFalse(second.json()['wishlisted'])
        self.assertEqual(self.client.get(f'{BASE}wishlist/').json()['stores'], [])

    def test_cannot_wishlist_inactive_store(self):
        self.login(self.customer)
        self.assertEqual(self.client.post(f'{BASE}{self.inactive.id}/wishlist/').status_code, 404)

    def test_rate_store(self):
        self.login(self.customer)
        created = self.client.post(f'{BASE}{self.near.id}/rate/', {'rating': 4}, format='json')
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.json()['rating'], 4.0)
        self.assertEqual(created.json()['message'], 'Rating berhasil disimpan.')

        updated = self.client.post(f'{BASE}{self.near.id}/rate/', {'rating': 2}, format='json')
        self.assertEqual(updated.json()['user_rating'], 2)
        self.assertEqual(updated.json()['rating_count'], 1)
        self.assertEqual(updated.json()['message'], 'Rating berhasil diperbarui.')

    def test_rate_validation_and_permission(self):
        self.assertEqual(
            self.client.post(f'{BASE}{self.near.id}/rate/', {'rating': 5}, format='json').status_code, 403,
        )
        self.login(self.customer)
        for value in (0, 6, 'lima'):
            with self.subTest(value=value):
                response = self.client.post(f'{BASE}{self.near.id}/rate/', {'rating': value}, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertIn('rating', response.json())


@mock.patch('merchant_store.api.geocode_address', return_value={'lat': -6.36, 'lng': 106.83, 'display_name': 'Depok'})
class MyStoreTests(MerchantStoreApiTestCase):
    valid = {
        'name': 'Bakers Corner',
        'description': 'Bakery rumahan',
        'address': 'Jl. Margonda Raya No. 100, Pondok Cina, Depok',
        'phone': '081234567890',
        'business_email': 'toko@contoh.com',
        'opening_time': '10:00',
        'closing_time': '20:00',
    }

    def test_only_merchant_can_access(self, _geocode):
        self.assertEqual(self.client.get(f'{BASE}my/').status_code, 403)
        self.login(self.customer)
        self.assertEqual(self.client.get(f'{BASE}my/').status_code, 403)

    def test_get_my_store(self, _geocode):
        self.login(self.merchant)
        body = self.client.get(f'{BASE}my/').json()
        self.assertEqual(body['store']['name'], 'Roti Senja')
        self.assertTrue(body['store']['is_owner'])

        self.login(self.new_merchant)
        self.assertIsNone(self.client.get(f'{BASE}my/').json()['store'])

    def test_create_store_geocodes_address(self, geocode):
        self.login(self.new_merchant)
        response = self.client.post(f'{BASE}my/', self.valid, format='json')
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body['store']['name'], 'Bakers Corner')
        self.assertEqual(body['store']['latitude'], -6.36)
        self.assertIsNone(body['warning'])
        geocode.assert_called_once()
        self.assertTrue(MerchantStore.objects.filter(owner=self.new_merchant).exists())

    def test_create_rejects_second_store(self, _geocode):
        self.login(self.merchant)
        response = self.client.post(f'{BASE}my/', self.valid, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['detail'], 'Kamu sudah memiliki profil toko.')

    def test_create_uses_web_form_validation(self, _geocode):
        self.login(self.new_merchant)
        data = {**self.valid, 'name': 'AB', 'phone': 'abc', 'closing_time': '10:00'}
        response = self.client.post(f'{BASE}my/', data, format='json')
        self.assertEqual(response.status_code, 400)
        errors = response.json()
        self.assertEqual(errors['name'], ['Nama gerai minimal 3 karakter.'])
        self.assertIn('phone', errors)
        self.assertIn('closing_time', errors)

    def test_create_warns_when_geocoding_fails(self, geocode):
        geocode.side_effect = GeocodingError('timeout')
        self.login(self.new_merchant)
        response = self.client.post(f'{BASE}my/', self.valid, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertIsNotNone(response.json()['warning'])
        self.assertIsNone(response.json()['store']['latitude'])

    def test_partial_update_regeocodes_only_when_address_changes(self, geocode):
        self.login(self.merchant)
        response = self.client.patch(f'{BASE}my/', {'phone': '089999999999'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['store']['phone'], '089999999999')
        geocode.assert_not_called()

        response = self.client.patch(
            f'{BASE}my/', {'address': 'Jl. Kober No. 5, Beji, Depok'}, format='json',
        )
        self.assertEqual(response.status_code, 200)
        geocode.assert_called_once()
        self.near.refresh_from_db()
        self.assertEqual(self.near.address, 'Jl. Kober No. 5, Beji, Depok')
        self.assertEqual(self.near.name, 'Roti Senja')

    def test_update_with_photo(self, _geocode):
        self.login(self.merchant)
        response = self.client.patch(
            f'{BASE}my/', {'photo': f'data:image/png;base64,{png_base64()}'}, format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['store']['photo'].startswith('http'))

    def test_invalid_photo_rejected(self, _geocode):
        self.login(self.merchant)
        bad = base64.b64encode(b'bukan gambar').decode()
        for value in (bad, 'bukan-base64!!'):
            with self.subTest(value=value):
                response = self.client.patch(f'{BASE}my/', {'photo': value}, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertIn('photo', response.json())

    def test_toggle_active_and_delete(self, _geocode):
        self.login(self.merchant)
        off = self.client.post(f'{BASE}my/toggle-active/')
        self.assertFalse(off.json()['is_active'])
        self.assertNotIn(self.near.id, {s['id'] for s in self.client.get(BASE).json()})

        on = self.client.post(f'{BASE}my/toggle-active/')
        self.assertTrue(on.json()['is_active'])

        deleted = self.client.delete(f'{BASE}my/')
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(MerchantStore.objects.filter(pk=self.near.pk).exists())
        self.assertEqual(self.client.delete(f'{BASE}my/').status_code, 404)

    def test_post_alternatives_for_mobile(self, _geocode):
        """Aplikasi (CookieRequest) hanya bisa POST, jadi edit/hapus punya route POST."""
        self.login(self.merchant)
        edited = self.client.post(f'{BASE}my/edit/', {'name': 'Roti Senja Baru'}, format='json')
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(edited.json()['store']['name'], 'Roti Senja Baru')

        self.assertEqual(self.client.get(f'{BASE}my/edit/').status_code, 405)
        deleted = self.client.post(f'{BASE}my/delete/')
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(MerchantStore.objects.filter(owner=self.merchant).exists())


class GeocodeTests(MerchantStoreApiTestCase):
    @mock.patch('merchant_store.api.geocode_address', return_value={'lat': -6.36, 'lng': 106.83, 'display_name': 'Beji, Depok'})
    def test_geocode_success(self, _geocode):
        response = self.client.get(f'{BASE}geocode/', {'q': 'Beji Depok'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['display_name'], 'Beji, Depok')

    def test_geocode_errors(self):
        self.assertEqual(self.client.get(f'{BASE}geocode/', {'q': 'ab'}).status_code, 400)
        with mock.patch('merchant_store.api.geocode_address', return_value=None):
            self.assertEqual(self.client.get(f'{BASE}geocode/', {'q': 'tidak ada'}).status_code, 404)
        with mock.patch('merchant_store.api.geocode_address', side_effect=GeocodingError('x')):
            self.assertEqual(self.client.get(f'{BASE}geocode/', {'q': 'Depok'}).status_code, 502)