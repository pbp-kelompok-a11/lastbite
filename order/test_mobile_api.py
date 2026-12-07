import uuid
from datetime import time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import UserProfile
from eco_impact.models import ImpactLog
from surprise_bag.models import SurpriseBag

from .models import Order


class MobileOrderTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.customer = users.create_user(username='customer')
        cls.other_customer = users.create_user(username='other-customer')
        cls.merchant = users.create_user(username='merchant')
        cls.other_merchant = users.create_user(username='other-merchant')
        for user, role in (
            (cls.customer, UserProfile.Role.CUSTOMER),
            (cls.other_customer, UserProfile.Role.CUSTOMER),
            (cls.merchant, UserProfile.Role.MERCHANT),
            (cls.other_merchant, UserProfile.Role.MERCHANT),
        ):
            UserProfile.objects.create(user=user, role=role)
        cls.bag = SurpriseBag.objects.create(
            merchant=cls.merchant, name='Paket roti', stock=3,
            original_price=30000, discounted_price=12000,
            pickup_start=time(18), pickup_end=time(20),
        )

    def _reserve(self, payload):
        day = timezone.localtime().replace(hour=17)
        with patch('order.services.timezone.localtime', return_value=day):
            return self.client.post('/api/orders/', payload, format='json')

    def _payload(self):
        return {'surprise_bag': str(self.bag.pk), 'quantity': 2,
                'reservation_key': str(uuid.uuid4())}

    def test_reservation_retry_and_pending_cancellation_restore_stock(self):
        payload = self._payload()
        self.assertEqual(self._reserve(payload).status_code, 403)
        self.client.force_login(self.merchant)
        self.assertEqual(self._reserve(payload).status_code, 403)
        self.client.force_login(self.customer)
        created = self._reserve(payload)
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual(created.json()['total_price'], 24000)
        self.assertNotIn('pickup_code', created.data)
        self.assertEqual(self._reserve(payload).data['id'], created.data['id'])
        self.assertEqual(self._reserve(self._payload()).status_code, 409)
        self.bag.refresh_from_db()
        self.assertEqual(self.bag.stock, 1)

        url = f"/api/orders/{created.data['id']}/cancel/"
        self.assertEqual(self.client.post(url, {'action': 'cancel'}).status_code, 415)
        self.assertEqual(self.client.post(url, format='json').status_code, 415)
        self.client.force_login(self.other_customer)
        self.assertEqual(self.client.post(url, {}, format='json').status_code, 404)
        self.client.force_login(self.customer)
        cancelled = self.client.post(url, {}, format='json')
        self.assertEqual(cancelled.data['status'], Order.Status.CANCELLED)
        self.assertEqual(self.client.post(url, {}, format='json').status_code, 409)
        self.assertEqual(Order.objects.count(), 1)
        self.bag.refresh_from_db()
        self.assertEqual(self.bag.stock, 3)

    def test_only_owner_reads_pickup_code_and_only_store_completes_order(self):
        self.client.force_login(self.customer)
        order_id = self._reserve(self._payload()).data['id']
        url = f'/api/orders/{order_id}/'
        code_response = self.client.get(url + 'pickup-code/')
        code = code_response.data['pickup_code']
        self.assertIn('no-store', code_response['Cache-Control'])
        self.client.force_login(self.other_customer)
        self.assertEqual(self.client.get(url + 'pickup-code/').status_code, 404)
        self.client.force_login(self.other_merchant)
        self.assertEqual(self.client.post(url + 'ready/', {}, format='json').status_code, 404)
        self.client.force_login(self.merchant)
        self.assertEqual(self.client.get(url + 'pickup-code/').status_code, 403)
        self.assertEqual(self.client.post(url + 'ready/', {}, format='json').data['status'],
                         Order.Status.READY_TO_PICKUP)
        self.client.force_login(self.customer)
        self.assertEqual(self.client.post(url + 'cancel/', {}, format='json').status_code, 409)
        self.client.force_login(self.merchant)
        wrong = 'FFFFFFFF' if code != 'FFFFFFFF' else '00000000'
        self.assertEqual(self.client.post(url + 'complete/', {'pickup_code': wrong},
                                          format='json').status_code, 409)
        payload = {'pickup_code': code.lower()}
        completed = self.client.post(url + 'complete/', payload, format='json')
        self.assertEqual(completed.data['status'], Order.Status.COMPLETED)
        self.assertEqual(self.client.post(url + 'complete/', payload, format='json').status_code, 409)
        self.assertEqual(ImpactLog.objects.filter(source='order', order_id=order_id).count(), 1)
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(url + 'pickup-code/').status_code, 404)
