import base64
import io
import shutil
import tempfile
import uuid
from datetime import time

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.test import APITestCase

from accounts.models import UserProfile
from merchant_store.models import MerchantStore
from order.models import Order

from .models import BagWishlist, SurpriseBag

API = '/api/surprise-bags/'
TEMP_MEDIA = tempfile.mkdtemp()


def _png_base64():
    buffer = io.BytesIO()
    Image.new('RGB', (4, 4), 'orange').save(buffer, format='PNG')
    return base64.b64encode(buffer.getvalue()).decode()


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class SurpriseBagApiTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.merchant = users.create_user(username='sb-merchant', password='pass12345')
        cls.other_merchant = users.create_user(username='sb-merchant-2', password='pass12345')
        cls.customer = users.create_user(username='sb-customer', password='pass12345')
        for user, role in (
            (cls.merchant, UserProfile.Role.MERCHANT),
            (cls.other_merchant, UserProfile.Role.MERCHANT),
            (cls.customer, UserProfile.Role.CUSTOMER),
        ):
            UserProfile.objects.create(user=user, role=role)
        cls.store = MerchantStore.objects.create(
            owner=cls.merchant, name='Roti Senja', opening_time=time(9), closing_time=time(21),
        )

        fields = {'original_price': 40000, 'discounted_price': 20000, 'pickup_start': time(18), 'pickup_end': time(20)}
        cls.bag = SurpriseBag.objects.create(
            merchant=cls.merchant, name='Roti Pilihan', description='Roti surplus', category='bakery', stock=4, **fields,
        )
        cls.sold_out = SurpriseBag.objects.create(merchant=cls.merchant, name='Paket Habis', description='-', stock=0, **fields)
        cls.inactive = SurpriseBag.objects.create(
            merchant=cls.merchant, name='Paket Nonaktif', description='-', is_active=False, **fields,
        )
        cls.other_bag = SurpriseBag.objects.create(
            merchant=cls.other_merchant, name='Bento Sore', description='Bento', category='meal', stock=5,
            original_price=36000, discounted_price=24000, pickup_start=time(17), pickup_end=time(19),
        )

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA, ignore_errors=True)

    def post_json(self, path, data=None):
        return self.client.post(path, data or {}, format='json')

    def valid_payload(self, **overrides):
        return {
            'name': 'Paket Baru', 'description': 'Isi paket', 'category': 'snack',
            'original_price': 30000, 'discounted_price': 18000, 'stock': 3,
            'pickup_start': '18:00', 'pickup_end': '20:00', **overrides,
        }

    # ---------- READ ----------

    def test_list_shows_only_active_bags_with_stock(self):
        ids = {bag['id'] for bag in self.client.get(API).json()}
        self.assertIn(str(self.bag.pk), ids)
        self.assertNotIn(str(self.sold_out.pk), ids)
        self.assertNotIn(str(self.inactive.pk), ids)

    def test_list_keeps_legacy_fields_for_home_and_order(self):
        # Beranda dan halaman Reservasi (modul Order) di Flutter membaca merchant_name & image_src.
        bag = next(b for b in self.client.get(API).json() if b['id'] == str(self.bag.pk))
        self.assertEqual(bag['merchant_name'], 'Roti Senja')
        self.assertEqual(bag['store_name'], 'Roti Senja')
        self.assertEqual(bag['image_src'], '')
        self.assertEqual(bag['pickup_start'], '18:00')
        
    # Catatan: migrasi seed ikut mengisi database tes, jadi tes membandingkan isi, bukan jumlah.
    def test_list_filters_by_category_search_and_price(self):
        meals = self.client.get(API, {'category': 'meal'}).json()
        self.assertIn('Bento Sore', [b['name'] for b in meals])
        self.assertTrue(all(b['category'] == 'meal' for b in meals))

        found = [b['name'] for b in self.client.get(API, {'q': 'Roti Pilihan'}).json()]
        self.assertIn('Roti Pilihan', found)
        self.assertNotIn('Bento Sore', found)

        prices = [b['discounted_price'] for b in self.client.get(API, {'max_price': 21000}).json()]
        self.assertTrue(prices and all(price <= 21000 for price in prices))

    def test_list_can_include_sold_out(self):
        ids = {bag['id'] for bag in self.client.get(API, {'stock': 'all'}).json()}
        self.assertIn(str(self.sold_out.pk), ids)
        self.assertNotIn(str(self.inactive.pk), ids)

    def test_bag_json_format(self):
        bag = next(b for b in self.client.get(API).json() if b['id'] == str(self.bag.pk))
        self.assertEqual(bag['original_price'], 40000.0)
        self.assertEqual(bag['discount_percent'], 50)
        self.assertEqual(bag['pickup_start'], '18:00')
        self.assertEqual(bag['store_name'], 'Roti Senja')
        self.assertEqual(bag['store_id'], self.store.pk)
        self.assertEqual(bag['category_label'], 'Bakery & Pastry')
        self.assertFalse(bag['is_wishlisted'])

    def test_catalog_is_paginated(self):
        data = self.client.get(f'{API}catalog/').json()
        self.assertEqual(set(data), {'count', 'page', 'page_size', 'total_pages', 'results'})
        self.assertEqual(data['count'], len(self.client.get(API).json()))
        self.assertEqual((data['page'], data['page_size']), (1, 12))
        self.assertLessEqual(len(data['results']), 12)

        # nomor halaman ngawur dikoreksi ke halaman yang valid
        last = self.client.get(f'{API}catalog/', {'page': 999}).json()
        self.assertEqual(last['page'], last['total_pages'])

    def test_options_lists_categories_and_sorts(self):
        data = self.client.get(f'{API}options/').json()
        self.assertIn('bakery', [c['value'] for c in data['categories']])
        self.assertIn('price_asc', [s['value'] for s in data['sort_options']])
        self.assertEqual(data['discount_range'], {'min': 30, 'max': 50})

    def test_detail_flags_per_role(self):
        url = f'{API}{self.bag.pk}/'
        guest = self.client.get(url).json()
        self.assertFalse(guest['can_order'] or guest['can_wishlist'] or guest['is_owner'])

        self.client.force_login(self.customer)
        customer = self.client.get(url).json()
        self.assertTrue(customer['can_order'] and customer['can_wishlist'])

        self.client.force_login(self.merchant)
        self.assertTrue(self.client.get(url).json()['is_owner'])

    def test_inactive_bag_detail_only_for_owner(self):
        url = f'{API}{self.inactive.pk}/'
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.other_merchant)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.merchant)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_unknown_bag_returns_404(self):
        self.assertEqual(self.client.get(f'{API}{uuid.uuid4()}/').status_code, 404)

    # ---------- CREATE ----------

    def test_merchant_creates_bag(self):
        self.client.force_login(self.merchant)
        response = self.post_json(API, self.valid_payload(merchant=self.other_merchant.pk))
        self.assertEqual(response.status_code, 201)
        bag = SurpriseBag.objects.get(pk=response.json()['bag']['id'])
        self.assertEqual(bag.merchant, self.merchant)  # merchant dari payload diabaikan
        self.assertTrue(bag.is_active)
        self.assertIn('message', response.json())

    def test_create_with_photo_base64(self):
        self.client.force_login(self.merchant)
        response = self.post_json(API, self.valid_payload(photo=f'data:image/png;base64,{_png_base64()}'))
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()['bag']['image_url'].startswith('http'))

    def test_create_rejects_invalid_photo(self):
        self.client.force_login(self.merchant)
        response = self.post_json(API, self.valid_payload(photo=base64.b64encode(b'bukan gambar').decode()))
        self.assertEqual(response.status_code, 400)
        self.assertIn('photo', response.json())

    def test_create_validates_discount_range_and_pickup_time(self):
        self.client.force_login(self.merchant)
        response = self.post_json(API, self.valid_payload(discounted_price=27000))  # diskon 10%
        self.assertEqual(response.status_code, 400)
        self.assertIn('discounted_price', response.json())
        response = self.post_json(API, self.valid_payload(pickup_start='20:00', pickup_end='18:00'))
        self.assertEqual(response.status_code, 400)
        self.assertIn('pickup_end', response.json())

    def test_create_rejects_non_merchant_and_non_json(self):
        self.assertEqual(self.post_json(API, self.valid_payload()).status_code, 403)
        self.client.force_login(self.customer)
        self.assertEqual(self.post_json(API, self.valid_payload()).status_code, 403)
        self.client.force_login(self.merchant)
        self.assertEqual(self.client.post(API, self.valid_payload()).status_code, 415)  # form-data
        self.assertEqual(self.post_json(API, self.valid_payload(name=['a'])).status_code, 400)
        self.assertEqual(self.client.post(API, '[1, 2]', content_type='application/json').status_code, 400)

    # ---------- MINE / UPDATE / STOCK / TOGGLE / DELETE ----------

    def test_mine_lists_only_own_bags_including_inactive(self):
        self.client.force_login(self.merchant)
        names = {bag['name'] for bag in self.client.get(f'{API}mine/').json()}
        self.assertEqual(names, {'Roti Pilihan', 'Paket Habis', 'Paket Nonaktif'})
        inactive = [bag['name'] for bag in self.client.get(f'{API}mine/', {'status': 'inactive'}).json()]
        self.assertEqual(inactive, ['Paket Nonaktif'])
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(f'{API}mine/').status_code, 403)

    def test_edit_updates_allowed_fields_only(self):
        self.client.force_login(self.merchant)
        response = self.post_json(f'{API}{self.bag.pk}/edit/', {
            'discounted_price': 24000, 'stock': 9, 'name': 'Nama Dibajak', 'original_price': 1,
        })
        self.assertEqual(response.status_code, 200)
        self.bag.refresh_from_db()
        self.assertEqual((self.bag.discounted_price, self.bag.stock), (24000, 9))
        self.assertEqual((self.bag.name, self.bag.original_price), ('Roti Pilihan', 40000))
        self.assertEqual(self.bag.pickup_start, time(18))  # field yang tidak dikirim tetap

    def test_edit_validates_discount(self):
        self.client.force_login(self.merchant)
        response = self.post_json(f'{API}{self.bag.pk}/edit/', {'discounted_price': 10000})  # diskon 75%
        self.assertEqual(response.status_code, 400)
        self.assertIn('discounted_price', response.json())

    def test_other_merchant_cannot_touch_bag(self):
        self.client.force_login(self.other_merchant)
        for action, body in (('edit', {'stock': 1}), ('stock', {'delta': 1}), ('toggle-active', {}), ('delete', {})):
            with self.subTest(action=action):
                self.assertEqual(self.post_json(f'{API}{self.bag.pk}/{action}/', body).status_code, 404)
        self.bag.refresh_from_db()
        self.assertEqual((self.bag.stock, self.bag.is_active), (4, True))

    def test_stock_update(self):
        self.client.force_login(self.merchant)
        url = f'{API}{self.bag.pk}/stock/'
        self.assertEqual(self.post_json(url, {'delta': 2}).json()['bag']['stock'], 6)
        self.assertEqual(self.post_json(url, {'stock': 1}).json()['bag']['stock'], 1)
        self.assertEqual(self.post_json(url, {'delta': -5}).status_code, 400)
        self.assertEqual(self.post_json(url, {'stock': '3'}).status_code, 400)
        self.assertEqual(self.post_json(url, {'stock': True}).status_code, 400)
        self.assertEqual(self.post_json(url, {}).status_code, 400)
        self.bag.refresh_from_db()
        self.assertEqual(self.bag.stock, 1)

    def test_toggle_active(self):
        self.client.force_login(self.merchant)
        url = f'{API}{self.bag.pk}/toggle-active/'
        self.assertFalse(self.post_json(url).json()['bag']['is_active'])
        self.assertTrue(self.post_json(url, {'is_active': True}).json()['bag']['is_active'])
        self.assertEqual(self.post_json(url, {'is_active': 'ya'}).status_code, 400)

    def test_delete_bag_without_orders(self):
        self.client.force_login(self.merchant)
        response = self.post_json(f'{API}{self.sold_out.pk}/delete/')
        self.assertEqual(response.json()['deleted'], True)
        self.assertFalse(SurpriseBag.objects.filter(pk=self.sold_out.pk).exists())

    def test_delete_bag_with_orders_deactivates_it(self):
        Order.objects.create(
            customer=self.customer, surprise_bag=self.bag, food_name=self.bag.name, quantity=1,
            original_price=40000, discounted_price=20000, pickup_date=timezone.localdate(),
            pickup_start=time(18), pickup_end=time(20), reservation_key=uuid.uuid4(),
        )
        self.client.force_login(self.merchant)
        response = self.post_json(f'{API}{self.bag.pk}/delete/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()['deleted'], response.json()['deactivated']), (False, True))
        self.bag.refresh_from_db()
        self.assertFalse(self.bag.is_active)

    # ---------- WISHLIST ----------

    def test_customer_toggles_wishlist(self):
        self.client.force_login(self.customer)
        url = f'{API}{self.bag.pk}/wishlist/'
        self.assertTrue(self.post_json(url).json()['wishlisted'])
        self.assertTrue(self.client.get(f'{API}{self.bag.pk}/').json()['is_wishlisted'])
        self.assertFalse(self.post_json(url).json()['wishlisted'])
        self.assertFalse(BagWishlist.objects.filter(customer=self.customer).exists())

    def test_wishlist_rules(self):
        url = f'{API}{self.bag.pk}/wishlist/'
        self.assertEqual(self.post_json(url).status_code, 403)  # guest
        self.client.force_login(self.merchant)
        self.assertEqual(self.post_json(url).status_code, 403)
        self.client.force_login(self.customer)
        self.assertEqual(self.post_json(f'{API}{self.inactive.pk}/wishlist/').status_code, 404)
        # paket nonaktif yang sudah tersimpan tetap bisa dihapus dari wishlist
        BagWishlist.objects.create(customer=self.customer, bag=self.inactive)
        self.assertFalse(self.post_json(f'{API}{self.inactive.pk}/wishlist/').json()['wishlisted'])