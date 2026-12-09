from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.urls import reverse
from rest_framework.test import APITestCase

from accounts.models import UserProfile


class MobileAccountTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username='nadia', email='nadia@example.test', password='OldDemoPass123!',
        )
        UserProfile.objects.create(user=self.user, role='customer')

    def test_profile_requires_current_password_and_keeps_role(self):
        self.client.force_login(self.user)
        url = reverse('api:profile')
        fields = {
            'username': 'nadia_baru', 'email': 'baru@example.test',
            'full_name': 'Nadia Putri', 'role': 'merchant',
        }
        invalid = self.client.post(url, {**fields, 'current_password': 'wrong'}, format='json')
        self.assertEqual(invalid.status_code, 400)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, 'nadia')

        updated = self.client.post(url, {**fields, 'current_password': 'OldDemoPass123!'}, format='json')
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.data['role'], 'customer')
        me = self.client.get(reverse('api:me'))
        self.assertEqual(me.data['username'], 'nadia_baru')
        self.assertEqual(me.data['nama_lengkap'], 'Nadia Putri')

    def test_password_reset_requires_email_code_and_cannot_reuse_it(self):
        request_url = reverse('api:password-reset')
        matched = self.client.post(request_url, {
            'username': 'nadia', 'email': 'nadia@example.test',
        }, format='json')
        unmatched = self.client.post(request_url, {
            'username': 'nadia', 'email': 'other@example.test',
        }, format='json')
        self.assertEqual(matched.data, unmatched.data)
        self.assertEqual(len(mail.outbox), 1)
        code = mail.outbox[0].body.splitlines()[0].split()[-1]

        confirm_url = reverse('api:password-reset-confirm')
        fields = {
            'username': 'nadia',
            'new_password1': 'NewDemoPass982!',
            'new_password2': 'NewDemoPass982!',
        }
        self.assertEqual(self.client.post(confirm_url, {**fields, 'code': 'wrong'}, format='json').status_code, 400)
        self.assertEqual(self.client.post(confirm_url, {**fields, 'code': code}, format='json').status_code, 200)
        self.assertEqual(self.client.post(confirm_url, {**fields, 'code': code}, format='json').status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('NewDemoPass982!'))
