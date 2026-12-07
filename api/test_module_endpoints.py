import uuid
from datetime import time, timedelta

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from accounts.models import UserProfile
from community.models import CommunityComment, CommunityPost, MerchantReviewReply
from eco_impact.models import ImpactLog
from merchant_store.models import MerchantStore
from order.models import Order
from surprise_bag.models import SurpriseBag


class ModuleEndpointTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.customer = user_model.objects.create_user(username='api-customer')
        cls.other_customer = user_model.objects.create_user(username='api-other-customer')
        cls.merchant = user_model.objects.create_user(username='api-merchant')
        for user, role in (
            (cls.customer, UserProfile.Role.CUSTOMER),
            (cls.other_customer, UserProfile.Role.CUSTOMER),
            (cls.merchant, UserProfile.Role.MERCHANT),
        ):
            UserProfile.objects.create(user=user, role=role)

        cls.store = MerchantStore.objects.create(
            owner=cls.merchant, name='Toko API', opening_time=time(9), closing_time=time(20),
        )
        bag_fields = {
            'merchant': cls.merchant, 'original_price': 30000, 'discounted_price': 12000,
            'pickup_start': time(18), 'pickup_end': time(20),
        }
        cls.bag = SurpriseBag.objects.create(name='Paket tersedia', **bag_fields)
        cls.sold_out_bag = SurpriseBag.objects.create(name='Paket habis', stock=0, **bag_fields)
        cls.inactive_bag = SurpriseBag.objects.create(name='Paket nonaktif', is_active=False, **bag_fields)

        cls.orders = []
        for customer in (cls.customer, cls.other_customer):
            cls.orders.append(Order.objects.create(
                customer=customer, surprise_bag=cls.bag, food_name=cls.bag.name, quantity=1,
                original_price=30000, discounted_price=12000, pickup_date=timezone.localdate(),
                pickup_start=time(18), pickup_end=time(20), reservation_key=uuid.uuid4(),
                status=Order.Status.COMPLETED, completed_at=timezone.now(),
            ))
            ImpactLog.objects.create(
                user=customer, food_name=customer.username, original_price=30000,
                discounted_price=12000,
            )

        cls.hack = CommunityPost.objects.create(author=cls.customer, title='Simpan roti')
        cls.hack.upvotes.add(cls.other_customer)
        cls.review = CommunityPost.objects.create(
            author=cls.customer, title='Ulasan valid', post_type=CommunityPost.PostType.REVIEW,
            related_order=cls.orders[0], rating=5,
        )
        cls.unverified_review = CommunityPost.objects.create(
            author=cls.customer, title='Pesanan milik akun lain',
            post_type=CommunityPost.PostType.REVIEW, related_order=cls.orders[1], rating=5,
        )

    def get_list(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_guest_reads_available_bags_active_stores_and_community(self):
        bags = self.get_list('/api/surprise-bags/')
        bag_ids = {bag['id'] for bag in bags}
        self.assertIn(str(self.bag.pk), bag_ids)
        self.assertNotIn(str(self.sold_out_bag.pk), bag_ids)
        self.assertNotIn(str(self.inactive_bag.pk), bag_ids)
        stores = self.get_list('/api/merchant-stores/')
        self.assertIn(self.store.pk, {store['id'] for store in stores})
        hacks = self.get_list('/api/community/food-hacks/')
        hack_votes = {hack['id']: hack['upvote_count'] for hack in hacks}
        self.assertEqual(hack_votes.get(self.hack.pk), 1)
        self.assertNotIn(self.review.pk, hack_votes)
        reviews = self.get_list('/api/community/reviews/')
        review_ids = {review['id'] for review in reviews}
        self.assertIn(self.review.pk, review_ids)
        self.assertNotIn(self.unverified_review.pk, review_ids)
        self.assertNotIn(self.hack.pk, review_ids)

    def test_guest_cannot_read_private_endpoints(self):
        for path in ('/api/orders/', '/api/eco-impact/logs/'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)

    def test_customer_reads_only_own_orders_and_impact_logs(self):
        self.client.force_login(self.customer)
        orders = self.get_list('/api/orders/')
        self.assertEqual([order['id'] for order in orders], [str(self.orders[0].pk)])
        self.assertNotIn('pickup_code', orders[0])
        logs = self.get_list('/api/eco-impact/logs/')
        self.assertEqual([log['food_name'] for log in logs], [self.customer.username])

    def test_merchant_reads_own_orders_but_cannot_read_impact_logs(self):
        self.client.force_login(self.merchant)
        orders = self.get_list('/api/orders/')
        self.assertCountEqual([order['id'] for order in orders], [str(order.pk) for order in self.orders])
        self.assertEqual(self.client.get('/api/eco-impact/logs/').status_code, 403)


    def get_feed(self, **params):
        response = self.client.get('/api/community/feed/', params)
        self.assertEqual(response.status_code, 200)
        return response.json()

    @override_settings(
        CORS_ALLOWED_ORIGINS=['https://flutter.example.test'],
        CORS_ALLOWED_ORIGIN_REGEXES=[],
    )
    def test_community_writes_use_json_and_leave_web_csrf_protected(self):
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.customer)
        comment = CommunityComment.objects.create(post=self.hack, author=self.customer, content='Induk')
        food_hack = [self.hack.pk]
        comment_path = [self.hack.pk, comment.pk]
        for name, args in (
            ('food-hacks', []),
            ('food-hack-edit', food_hack),
            ('food-hack-delete', food_hack),
            ('food-hack-upvote', food_hack),
            ('food-hack-comments', food_hack),
            ('food-hack-comment-edit', comment_path),
            ('food-hack-comment-delete', comment_path),
            ('food-hack-comment-like', comment_path),
            ('verified-reviews', []),
            ('verified-review-reply', [self.review.pk]),
        ):
            with self.subTest(name=name):
                path = reverse(f'api:{name}', args=args)
                self.assertEqual(client.post(path, {}, format='multipart').status_code, 415)

        path = reverse('api:food-hack-upvote', args=food_hack)
        for origin, allowed in (('https://flutter.example.test', True), ('https://other.example.test', False)):
            preflight = client.options(
                path, HTTP_ORIGIN=origin, HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
                HTTP_ACCESS_CONTROL_REQUEST_HEADERS='content-type',
            )
            self.assertEqual(preflight.headers.get('Access-Control-Allow-Origin'), origin if allowed else None)

        web = reverse('community:post_upvote', args=food_hack)
        self.assertEqual(client.post(web).status_code, 403)
        self.assertFalse(self.hack.upvotes.filter(pk=self.customer.pk).exists())
        response = client.post(path, {}, format='json', HTTP_ORIGIN='https://flutter.example.test')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['has_upvoted'])

    def test_expired_community_session_rejects_writes_and_keeps_public_feed(self):
        self.client.force_login(self.customer)
        session_key = self.client.session.session_key
        Session.objects.filter(session_key=session_key).update(expire_date=timezone.now() - timedelta(seconds=1))
        private_feed = self.client.get(reverse('api:community-feed'), {'mine': '1'})
        self.assertEqual(private_feed.status_code, 403)
        self.assertEqual(self.client.get(reverse('api:reviewable-orders')).status_code, 403)
        upvote_path = reverse('api:food-hack-upvote', args=[self.hack.pk])
        self.assertEqual(self.client.post(upvote_path, {}, format='json').status_code, 403)
        self.assertFalse(self.hack.upvotes.filter(pk=self.customer.pk).exists())
        self.assertEqual(self.client.get(reverse('api:community-feed')).status_code, 200)

    def test_community_feed_paginates_both_post_types_with_stable_order(self):
        CommunityPost.objects.bulk_create([
            CommunityPost(author=self.customer, title=f'Food Hack {index}')
            for index in range(11)
        ])
        CommunityPost.objects.update(created_at=timezone.now())

        first_page = self.get_feed()
        second_page = self.get_feed(page=2)
        posts = first_page['results'] + second_page['results']
        expected_ids = list(
            CommunityPost.objects.exclude(pk=self.unverified_review.pk)
            .order_by('-pk').values_list('pk', flat=True)
        )

        self.assertEqual(first_page['count'], 13)
        self.assertEqual(first_page['page_size'], 10)
        self.assertEqual(first_page['total_pages'], 2)
        self.assertEqual(len(first_page['results']), 10)
        self.assertEqual(second_page['page'], 2)
        self.assertEqual([post['id'] for post in posts], expected_ids)
        self.assertEqual({post['post_type'] for post in posts}, {'food_hack', 'review'})

    def test_community_search_matches_title_and_content_with_most_liked_sort(self):
        content_match = CommunityPost.objects.create(
            author=self.merchant, title='Sarapan', content='Panggang roti sampai renyah.',
        )

        feed = self.get_feed(post_type='food_hack', q='  ROTI  ', sort='likes')

        self.assertEqual(
            [post['id'] for post in feed['results']], [self.hack.pk, content_match.pk],
        )

    def make_review_order(self, customer=None, status=Order.Status.COMPLETED):
        return Order.objects.create(
            customer=customer or self.customer, surprise_bag=self.bag, food_name=self.bag.name,
            quantity=1, original_price=30000, discounted_price=12000, pickup_date=timezone.localdate(),
            pickup_start=time(18), pickup_end=time(20), reservation_key=uuid.uuid4(),
            status=status, completed_at=timezone.now() if status == Order.Status.COMPLETED else None,
        )

    def test_reviewable_orders_and_created_review_share_data_with_web_and_feed(self):
        list_path = reverse('api:reviewable-orders')
        create_path = reverse('api:verified-reviews')
        order = self.make_review_order()
        self.make_review_order(status=Order.Status.PENDING)
        self.make_review_order(customer=self.other_customer)
        payload = {'related_order': str(order.pk), 'rating': 4, 'content': '  Masih hangat.  '}
        for viewer in (None, self.merchant):
            if viewer:
                self.client.force_login(viewer)
            self.assertEqual(self.client.get(list_path).status_code, 403)
            self.assertEqual(self.client.post(create_path, payload, format='json').status_code, 403)

        self.client.force_login(self.customer)
        eligible = self.client.get(list_path).json()['results']
        self.assertEqual([item['id'] for item in eligible], [str(order.pk)])
        self.assertEqual(eligible[0]['merchant_name'], self.store.name)
        self.assertEqual(eligible[0]['total_price'], '12000.00')
        response = self.client.post(create_path, {
            **payload, 'title': 'Judul dari klien', 'author': self.other_customer.pk,
        }, format='json')
        self.assertEqual(response.status_code, 201)
        review = CommunityPost.objects.get(pk=response.json()['id'])
        self.assertEqual((review.title, review.content, review.rating), (
            f'Review {order.food_name}', 'Masih hangat.', 4,
        ))
        self.assertEqual(review.author, self.customer)
        self.assertEqual(review.related_order, order)
        self.assertEqual(self.client.get(list_path).json()['results'], [])

        duplicate = self.client.post(create_path, payload, format='json')
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn('related_order', duplicate.json())
        self.assertEqual(order.community_posts.filter(post_type=CommunityPost.PostType.REVIEW).count(), 1)
        feed = self.get_feed(post_type='review')['results']
        self.assertIn(review.pk, [item['id'] for item in feed])
        self.assertContains(self.client.get(reverse('community:review_detail', args=[review.pk])), review.content)

    def test_create_verified_review_rejects_invalid_order_rating_and_content(self):
        path = reverse('api:verified-reviews')
        order = self.make_review_order()
        pending = self.make_review_order(status=Order.Status.PENDING)
        foreign = self.make_review_order(customer=self.other_customer)
        self.client.force_login(self.customer)
        payload = {'related_order': str(order.pk), 'rating': 5, 'content': 'Uji'}
        for field, value in (
            ('related_order', str(pending.pk)),
            ('related_order', str(foreign.pk)),
            ('related_order', str(uuid.uuid4())),
            ('related_order', 'UUID salah'),
            ('rating', 0),
            ('rating', 6),
            ('content', '   '),
            ('content', ['bukan teks']),
        ):
            with self.subTest(field=field, value=value):
                response = self.client.post(path, {**payload, field: value}, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.json())
        self.assertFalse(order.community_posts.exists())

    def test_verified_review_detail_includes_web_reply_and_merchant_permissions(self):
        path = reverse('api:verified-review-detail', args=[self.review.pk])
        guest = self.client.get(path)
        self.assertEqual(guest.status_code, 200)
        self.assertEqual(guest.json()['id'], self.review.pk)
        self.assertEqual(guest.json()['merchant_name'], self.store.name)
        self.assertEqual(guest.json()['rating'], self.review.rating)
        self.assertIsNone(guest.json()['merchant_reply'])
        self.assertFalse(guest.json()['can_reply'])

        self.client.force_login(self.merchant)
        web_path = reverse('community:review_reply', args=[self.review.pk])
        response = self.client.post(web_path, {'content': 'Terima kasih sudah mampir.'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.client.get(path).json()['can_reply'])
        self.assertEqual(self.client.post(path, {'content': 'Uji'}, format='json').status_code, 405)

        other_merchant = get_user_model().objects.create_user(username='other-review-merchant')
        UserProfile.objects.create(user=other_merchant, role=UserProfile.Role.MERCHANT)
        for viewer in (self.customer, other_merchant, None):
            self.client.logout()
            if viewer is not None:
                self.client.force_login(viewer)
            data = self.client.get(path).json()
            self.assertFalse(data['can_reply'])
            self.assertEqual(data['merchant_reply']['content'], 'Terima kasih sudah mampir.')
            self.assertTrue(data['merchant_reply']['created_at'])
            self.assertNotIn('related_order', data)

    def test_merchant_reply_can_be_created_in_api_and_edited_from_either_client(self):
        api = reverse('api:verified-review-reply', args=[self.review.pk])
        web = reverse('community:review_reply', args=[self.review.pk])
        self.client.force_login(self.merchant)
        response = self.client.post(api, {'content': '  Terima kasih!  '}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['can_reply'])
        self.assertEqual(response.json()['merchant_reply']['content'], 'Terima kasih!')
        reply = MerchantReviewReply.objects.get(review=self.review)
        self.assertEqual(reply.merchant, self.merchant)
        self.assertEqual(self.client.post(web, {'content': 'Balasan dari web'}).status_code, 302)

        for invalid in ('   ', 'x' * 2001, ['bukan teks']):
            response = self.client.post(api, {'content': invalid}, format='json')
            self.assertEqual(response.status_code, 400)
            self.assertTrue(response.json()['content'])
        reply.refresh_from_db()
        self.assertEqual(reply.content, 'Balasan dari web')

        updated = self.client.post(api, {'content': 'Balasan diperbarui.'}, format='json')
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()['merchant_reply']['content'], 'Balasan diperbarui.')
        self.assertEqual(MerchantReviewReply.objects.get(review=self.review).pk, reply.pk)
        self.client.logout()
        detail = self.client.get(reverse('api:verified-review-detail', args=[self.review.pk]))
        self.assertEqual(detail.json()['merchant_reply']['content'], 'Balasan diperbarui.')
        self.assertFalse(detail.json()['can_reply'])
        self.assertContains(
            self.client.get(reverse('community:review_detail', args=[self.review.pk])),
            'Balasan diperbarui.',
        )

    def test_reply_api_rejects_guest_customer_other_merchant_and_invalid_reviews(self):
        path = reverse('api:verified-review-reply', args=[self.review.pk])
        data = {'content': 'Balasan'}
        other_merchant = get_user_model().objects.create_user(username='unrelated-reply-merchant')
        UserProfile.objects.create(user=other_merchant, role=UserProfile.Role.MERCHANT)
        for viewer in (None, self.customer, other_merchant):
            if viewer is not None:
                self.client.force_login(viewer)
            self.assertEqual(self.client.post(path, data, format='json').status_code, 403)

        self.client.force_login(self.merchant)
        self.assertEqual(self.client.get(path).status_code, 405)
        invalid = reverse('api:verified-review-reply', args=[self.unverified_review.pk])
        self.assertEqual(self.client.post(invalid, data, format='json').status_code, 403)
        food_hack = reverse('api:verified-review-reply', args=[self.hack.pk])
        self.assertEqual(self.client.post(food_hack, data, format='json').status_code, 404)
        Order.objects.filter(pk=self.orders[0].pk).update(status=Order.Status.PENDING, completed_at=None)
        self.assertEqual(self.client.post(path, data, format='json').status_code, 403)
        self.assertFalse(MerchantReviewReply.objects.exists())

    def test_verified_review_detail_rejects_unverified_orders_and_other_posts(self):
        no_order = CommunityPost.objects.create(
            author=self.customer, title='Tanpa pesanan', post_type=CommunityPost.PostType.REVIEW,
        )
        for pk in (self.hack.pk, self.unverified_review.pk, no_order.pk, 999999):
            response = self.client.get(reverse('api:verified-review-detail', args=[pk]))
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()['code'], 'verified_review_not_found')

        Order.objects.filter(pk=self.orders[0].pk).update(
            status=Order.Status.PENDING, completed_at=None,
        )
        path = reverse('api:verified-review-detail', args=[self.review.pk])
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_community_can_sort_and_filter_verified_reviews_by_rating(self):
        review = self.unverified_review
        review.author = self.other_customer
        review.rating = 2
        review.save(update_fields=['author', 'rating'])

        lowest = self.get_feed(post_type='review', sort='rating_lowest')
        highest = self.get_feed(post_type='review', sort='rating_highest')
        filtered = self.get_feed(post_type='review', rating='5')

        self.assertEqual([post['id'] for post in lowest['results']], [review.pk, self.review.pk])
        self.assertEqual([post['id'] for post in highest['results']], [self.review.pk, review.pk])
        self.assertEqual([post['id'] for post in filtered['results']], [self.review.pk])

    def test_community_private_filters_require_and_use_the_session_user(self):
        mine_params = {'mine': '1'}
        liked_params = {'post_type': 'food_hack', 'liked': '1'}
        for params in (mine_params, liked_params):
            with self.subTest(params=params):
                denied = self.client.get('/api/community/feed/', params)
                self.assertEqual(denied.status_code, 403)

        self.client.force_login(self.other_customer)
        self.assertEqual(self.get_feed(**mine_params)['results'], [])
        self.assertEqual(
            [post['id'] for post in self.get_feed(**liked_params)['results']], [self.hack.pk],
        )

        self.client.force_login(self.customer)
        own_posts = self.get_feed(**mine_params)['results']
        self.assertCountEqual([post['id'] for post in own_posts], [self.review.pk, self.hack.pk])
        self.assertEqual(self.get_feed(**liked_params)['results'], [])


    def test_food_hack_detail_returns_counts_and_flags_for_each_viewer(self):
        CommunityComment.objects.create(post=self.hack, author=self.other_customer, content='Enak!')
        self.hack.upvotes.add(self.merchant)
        merchant_hack = CommunityPost.objects.create(author=self.merchant, title='Tips toko')
        path = f'/api/community/food-hacks/{self.hack.pk}/'

        for user, can_edit, has_upvoted in (
            (None, False, False),
            (self.customer, True, False),
            (self.other_customer, False, True),
            (self.merchant, False, True),
        ):
            with self.subTest(user=user):
                if user:
                    self.client.force_login(user)
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                data = response.json()
                self.assertEqual(data['id'], self.hack.pk)
                self.assertEqual(data['author_id'], self.customer.pk)
                self.assertEqual(data['upvote_count'], 2)
                self.assertEqual(data['comment_count'], 1)
                self.assertIs(data['can_edit'], can_edit)
                self.assertIs(data['has_upvoted'], has_upvoted)

        response = self.client.get(f'/api/community/food-hacks/{merchant_hack.pk}/')
        self.assertIs(response.json()['can_edit'], True)

    def test_food_hack_detail_returns_json_404_for_deleted_post_or_review(self):
        deleted_id = self.hack.pk
        self.hack.delete()

        for post_id in (deleted_id, self.review.pk):
            with self.subTest(post_id=post_id):
                response = self.client.get(f'/api/community/food-hacks/{post_id}/')
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json()['code'], 'food_hack_not_found')

    def test_food_hack_create_requires_customer_or_merchant(self):
        path = '/api/community/food-hacks/'
        payload = {'title': 'Simpan roti', 'content': 'Masukkan ke wadah tertutup.'}
        self.assertEqual(self.client.post(path, payload, format='json').status_code, 403)

        user_without_role = get_user_model().objects.create_user(username='no-role')
        self.client.force_login(user_without_role)
        self.assertEqual(self.client.post(path, payload, format='json').status_code, 403)

    def test_food_hack_create_uses_session_author_and_appears_in_web_and_api(self):
        path = '/api/community/food-hacks/'
        for viewer in (self.customer, self.merchant):
            with self.subTest(viewer=viewer):
                self.client.force_login(viewer)
                response = self.client.post(path, {
                    'title': f'  Tips dari {viewer.username}  ',
                    'content': '  Masukkan roti ke wadah tertutup.  ',
                    'author': self.other_customer.pk,
                    'post_type': 'review',
                }, format='json')
                self.assertEqual(response.status_code, 201, response.data)

                post = CommunityPost.objects.get(pk=response.json()['id'])
                self.assertEqual(post.author, viewer)
                self.assertEqual(post.post_type, CommunityPost.PostType.FOOD_HACK)
                self.assertEqual(post.title, f'Tips dari {viewer.username}')
                self.assertEqual(post.content, 'Masukkan roti ke wadah tertutup.')
                self.assertIn(post.pk, [item['id'] for item in self.get_feed()['results']])
                web_detail = self.client.get(reverse('community:post_detail', args=[post.pk]))
                self.assertContains(web_detail, post.title)

    def test_food_hack_create_returns_validation_errors_without_saving(self):
        path = '/api/community/food-hacks/'
        self.client.force_login(self.customer)
        count = CommunityPost.objects.count()
        for payload, field in (
            ({'title': '   ', 'content': 'Valid'}, 'title'),
            ({'title': 'x' * 256, 'content': 'Valid'}, 'title'),
            ({'title': 'Valid', 'content': '   '}, 'content'),
            ({'title': 'Valid'}, 'content'),
            ({'title': ['Invalid'], 'content': 'Valid'}, 'title'),
        ):
            with self.subTest(field=field, payload=payload):
                response = self.client.post(path, payload, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json()[field])
        self.assertEqual(CommunityPost.objects.count(), count)

    def test_food_hack_edit_validates_owner_and_updates_the_shared_post(self):
        path = f'/api/community/food-hacks/{self.hack.pk}/edit/'
        payload = {'title': '  Simpan roti lebih lama  ', 'content': '  Bekukan roti.  '}
        for viewer in (None, self.other_customer, self.merchant):
            with self.subTest(viewer=viewer):
                if viewer is not None:
                    self.client.force_login(viewer)
                response = self.client.post(path, payload, format='json')
                self.assertEqual(response.status_code, 403)
        self.hack.refresh_from_db()
        self.assertEqual(self.hack.title, 'Simpan roti')

        self.client.force_login(self.customer)
        for invalid, field in (
            ({**payload, 'title': 'x' * 256}, 'title'),
            ({**payload, 'content': '   '}, 'content'),
        ):
            response = self.client.post(path, invalid, format='json')
            self.assertEqual(response.status_code, 400)
            self.assertTrue(response.json()[field])
        response = self.client.post(path, {
            **payload, 'author': self.other_customer.pk, 'post_type': 'review',
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'id': self.hack.pk})
        self.hack.refresh_from_db()
        self.assertEqual(self.hack.title, 'Simpan roti lebih lama')
        self.assertEqual(self.hack.content, 'Bekukan roti.')
        self.assertEqual(self.hack.author, self.customer)
        self.assertEqual(self.hack.post_type, CommunityPost.PostType.FOOD_HACK)
        web_detail = self.client.get(reverse('community:post_detail', args=[self.hack.pk]))
        self.assertContains(web_detail, self.hack.title)

    def test_food_hack_delete_requires_owner_and_removes_post_from_feed_and_web(self):
        post = CommunityPost.objects.create(author=self.merchant, title='Tips dari toko')
        path = f'/api/community/food-hacks/{post.pk}/delete/'
        self.assertEqual(self.client.post(path, {}, format='json').status_code, 403)
        self.client.force_login(self.customer)
        self.assertEqual(self.client.post(path, {}, format='json').status_code, 403)
        self.assertTrue(CommunityPost.objects.filter(pk=post.pk).exists())

        self.client.force_login(self.merchant)
        self.assertEqual(self.client.get(path).status_code, 405)
        response = self.client.post(path, {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'id': post.pk})
        self.assertNotIn(post.pk, [item['id'] for item in self.get_feed()['results']])
        self.assertEqual(self.client.get(reverse('community:post_detail', args=[post.pk])).status_code, 404)
        repeated = self.client.post(path, {}, format='json')
        self.assertEqual(repeated.status_code, 404)
        self.assertEqual(repeated.json()['code'], 'food_hack_not_found')

    def test_food_hack_mutations_do_not_accept_review_ids(self):
        self.client.force_login(self.customer)
        for action in ('edit', 'delete'):
            response = self.client.post(
                f'/api/community/food-hacks/{self.review.pk}/{action}/',
                {'title': 'Ubah ulasan', 'content': 'Isi'}, format='json',
            )
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()['code'], 'food_hack_not_found')
        self.assertTrue(CommunityPost.objects.filter(pk=self.review.pk).exists())

    def test_food_hack_upvote_syncs_api_feed_detail_and_web(self):
        path = f'/api/community/food-hacks/{self.hack.pk}/upvote/'
        detail_path = reverse('api:food-hack-detail', args=[self.hack.pk])
        web_path = reverse('community:post_upvote', args=[self.hack.pk])

        guest = self.client.get(detail_path).json()
        self.assertFalse(guest['can_upvote'])
        self.assertEqual(self.client.post(path, {}, format='json').status_code, 403)

        for viewer in (self.customer, self.merchant):
            with self.subTest(viewer=viewer):
                self.client.force_login(viewer)
                response = self.client.post(path, {}, format='json')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {
                    'post_id': self.hack.pk, 'has_upvoted': True, 'upvote_count': 2,
                })
                detail = self.client.get(detail_path).json()
                self.assertTrue(detail['can_upvote'])
                self.assertTrue(detail['has_upvoted'])
                feed = self.get_feed(post_type='food_hack', liked='1')['results']
                self.assertEqual(len(feed), 1)
                self.assertEqual(feed[0]['id'], self.hack.pk)
                self.assertEqual(feed[0]['upvote_count'], 2)
                self.assertTrue(feed[0]['has_upvoted'])

                web = self.client.post(web_path, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
                self.assertEqual(web.json(), {
                    'post_id': self.hack.pk, 'has_upvoted': False, 'upvote_count': 1,
                })
                self.assertFalse(self.client.get(detail_path).json()['has_upvoted'])
                self.assertEqual(self.get_feed(post_type='food_hack', liked='1')['results'], [])

    def test_food_hack_upvote_rejects_unsupported_roles_and_review_ids(self):
        user_without_role = get_user_model().objects.create_user(username='no-upvote-role')
        self.client.force_login(user_without_role)
        path = f'/api/community/food-hacks/{self.hack.pk}/upvote/'
        self.assertEqual(self.client.post(path, {}, format='json').status_code, 403)
        self.client.force_login(self.customer)
        review_path = f'/api/community/food-hacks/{self.review.pk}/upvote/'
        self.assertEqual(self.client.post(review_path, {}, format='json').status_code, 404)
        self.assertFalse(self.review.upvotes.exists())

    def test_food_hack_comments_are_public_scoped_and_ordered(self):
        root = CommunityComment.objects.create(post=self.hack, author=self.customer, content='Bagus!')
        reply = CommunityComment.objects.create(
            post=self.hack, author=self.merchant, content='Saya setuju.', parent=root,
        )
        other = CommunityPost.objects.create(author=self.merchant, title='Postingan lain')
        CommunityComment.objects.create(post=other, author=self.merchant, content='Di post lain')
        self.hack.comments.update(created_at=timezone.now())
        path = reverse('api:food-hack-comments', args=[self.hack.pk])

        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        guest = response.json()
        self.assertFalse(guest['can_comment'])
        self.assertEqual([comment['id'] for comment in guest['results']], [root.pk, reply.pk])
        self.assertFalse(guest['results'][0]['can_edit'])
        self.assertEqual(guest['results'][1]['parent_id'], root.pk)
        self.assertEqual(guest['results'][1]['parent_author'], self.customer.username)

        self.client.force_login(self.merchant)
        account = self.client.get(path).json()
        self.assertTrue(account['can_comment'])
        self.assertEqual([comment['can_edit'] for comment in account['results']], [False, True])
        review_path = reverse('api:food-hack-comments', args=[self.review.pk])
        self.assertEqual(self.client.get(review_path).status_code, 404)
        self.assertEqual(self.client.post(review_path, {'content': 'Uji'}, format='json').status_code, 404)

    def test_food_hack_comment_creation_validates_role_content_and_shared_count(self):
        path = reverse('api:food-hack-comments', args=[self.hack.pk])
        self.assertEqual(self.client.post(path, {'content': 'Uji'}, format='json').status_code, 403)
        user_without_role = get_user_model().objects.create_user(username='no-comment-role')
        self.client.force_login(user_without_role)
        self.assertEqual(self.client.post(path, {'content': 'Uji'}, format='json').status_code, 403)

        self.client.force_login(self.customer)
        for payload, field in (
            ({'content': '   '}, 'content'),
            ({'content': 'x' * 2001}, 'content'),
            ({'content': ['Uji']}, 'content'),
        ):
            with self.subTest(field=field):
                response = self.client.post(path, payload, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json()[field])
        self.assertEqual(self.hack.comments.count(), 0)

        for index, viewer in enumerate((self.customer, self.merchant), start=1):
            with self.subTest(viewer=viewer):
                self.client.force_login(viewer)
                response = self.client.post(
                    path, {'content': f'  Komentar {index}  ', 'author': self.other_customer.pk},
                    format='json',
                )
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.json()['comment_count'], index)
                comment = self.hack.comments.get(pk=response.json()['id'])
                self.assertEqual(comment.author, viewer)
                self.assertEqual(comment.content, f'Komentar {index}')
                self.assertIsNone(comment.parent_id)
                web = self.client.get(reverse('community:post_detail', args=[self.hack.pk]))
                self.assertContains(web, comment.content)

        detail = self.client.get(reverse('api:food-hack-detail', args=[self.hack.pk])).json()
        self.assertEqual(detail['comment_count'], 2)
        feed = self.get_feed(post_type='food_hack')['results']
        self.assertEqual(feed[0]['comment_count'], 2)

    def test_food_hack_replies_use_existing_comments_from_the_same_post(self):
        root = CommunityComment.objects.create(post=self.hack, author=self.customer, content='Induk')
        other_post = CommunityPost.objects.create(author=self.merchant, title='Food Hack lain')
        foreign_comment = CommunityComment.objects.create(
            post=other_post, author=self.merchant, content='Komentar di post lain',
        )
        path = reverse('api:food-hack-comments', args=[self.hack.pk])
        payload = {'content': 'Balasan dari aplikasi.', 'parent_id': root.pk}
        self.assertEqual(self.client.post(path, payload, format='json').status_code, 403)
        self.client.force_login(self.merchant)

        for invalid in (True, str(root.pk), float(root.pk), 0, -1, 2**63):
            with self.subTest(parent_id=invalid):
                response = self.client.post(path, {**payload, 'parent_id': invalid}, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertIn('parent_id', response.json())
        for unavailable in (foreign_comment.pk, foreign_comment.pk + 100):
            response = self.client.post(path, {**payload, 'parent_id': unavailable}, format='json')
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()['code'], 'food_hack_comment_not_found')
        self.assertEqual(self.hack.comments.count(), 1)

        # ID masukan tidak dapat mengubah komentar induk atau menjadi ID balasan.
        response = self.client.post(path, {**payload, 'id': root.pk}, format='json')
        self.assertEqual(response.status_code, 201)
        reply = self.hack.comments.get(pk=response.json()['id'])
        self.assertNotEqual(reply.pk, root.pk)
        self.assertEqual(reply.parent_id, root.pk)
        self.assertEqual(reply.author, self.merchant)
        self.assertEqual(response.json()['comment_count'], 2)

        self.client.force_login(self.customer)
        nested = self.client.post(path, {
            'content': 'Balasan berikutnya.', 'parent_id': reply.pk,
        }, format='json')
        self.assertEqual(nested.status_code, 201)
        self.assertEqual(nested.json()['comment_count'], 3)
        listing = self.client.get(path).json()['results']
        self.assertEqual([item['parent_id'] for item in listing], [None, root.pk, reply.pk])
        self.assertEqual(listing[2]['parent_author'], self.merchant.username)
        web = self.client.get(reverse('community:post_detail', args=[self.hack.pk]))
        self.assertContains(web, payload['content'])
        self.assertContains(web, 'Balasan berikutnya.')
        feed = self.get_feed(post_type='food_hack')['results']
        self.assertEqual(next(item for item in feed if item['id'] == self.hack.pk)['comment_count'], 3)

    def test_comment_like_syncs_web_and_api_without_changing_post_likes(self):
        root = CommunityComment.objects.create(post=self.hack, author=self.customer, content='Induk')
        reply = CommunityComment.objects.create(
            post=self.hack, author=self.merchant, parent=root, content='Balasan',
        )
        web = reverse('community:comment_like', args=[self.hack.pk, reply.pk])
        api = reverse('api:food-hack-comment-like', args=[self.hack.pk, reply.pk])
        listing = reverse('api:food-hack-comments', args=[self.hack.pk])
        self.assertEqual(self.client.post(api, {}, format='json').status_code, 403)

        self.client.force_login(self.customer)
        self.assertEqual(self.client.post(web, HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, 200)
        self.client.force_login(self.merchant)
        before = self.client.get(listing).json()['results']
        self.assertEqual([(item['like_count'], item['has_liked']) for item in before], [
            (0, False), (1, False),
        ])

        response = self.client.post(api, {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'comment_id': reply.pk, 'like_count': 2, 'has_liked': True})
        refreshed = self.client.get(listing).json()['results'][1]
        self.assertEqual((refreshed['like_count'], refreshed['has_liked']), (2, True))
        detail = self.client.get(reverse('community:post_detail', args=[self.hack.pk]))
        rendered = next(comment for comment in detail.context['comments'] if comment.pk == reply.pk)
        self.assertEqual((rendered.like_count, rendered.has_liked), (2, True))
        self.assertEqual(self.hack.upvotes.count(), 1)

        response = self.client.post(api, {}, format='json')
        self.assertEqual(response.json(), {'comment_id': reply.pk, 'like_count': 1, 'has_liked': False})
        self.client.logout()
        guest = self.client.get(listing).json()['results'][1]
        self.assertEqual((guest['like_count'], guest['has_liked']), (1, False))

    def test_comment_like_checks_role_and_food_hack_scope(self):
        comment = CommunityComment.objects.create(post=self.hack, author=self.customer, content='Komentar')
        other = CommunityPost.objects.create(author=self.merchant, title='Food Hack lain')
        path = reverse('api:food-hack-comment-like', args=[self.hack.pk, comment.pk])
        no_role = get_user_model().objects.create_user(username='no-comment-like-role')
        self.client.force_login(no_role)
        self.assertEqual(self.client.post(path, {}, format='json').status_code, 403)

        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(path).status_code, 405)
        wrong_post = reverse('api:food-hack-comment-like', args=[other.pk, comment.pk])
        response = self.client.post(wrong_post, {}, format='json')
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()['code'], 'food_hack_comment_not_found')
        review = reverse('api:food-hack-comment-like', args=[self.review.pk, comment.pk])
        self.assertEqual(self.client.post(review, {}, format='json').status_code, 404)
        self.assertFalse(comment.likes.exists())

    def test_food_hack_comment_edit_validates_owner_post_and_content(self):
        root = CommunityComment.objects.create(post=self.hack, author=self.customer, content='Induk')
        reply = CommunityComment.objects.create(
            post=self.hack, author=self.merchant, content='Balasan', parent=root,
        )
        edit = reverse('api:food-hack-comment-edit', args=[self.hack.pk, reply.pk])
        data = {'content': '  Balasan baru  '}
        self.assertEqual(self.client.post(edit, data, format='json').status_code, 403)
        self.client.force_login(self.customer)
        self.assertEqual(self.client.post(edit, data, format='json').status_code, 403)

        self.client.force_login(self.merchant)
        other_post = CommunityPost.objects.create(author=self.merchant, title='Food Hack lain')
        wrong_path = reverse('api:food-hack-comment-edit', args=[other_post.pk, reply.pk])
        self.assertEqual(self.client.post(wrong_path, data, format='json').status_code, 404)
        for content in ('   ', 'x' * 2001):
            response = self.client.post(edit, {'content': content}, format='json')
            self.assertEqual(response.status_code, 400)
            self.assertTrue(response.json()['content'])
        reply.refresh_from_db()
        self.assertEqual(reply.content, 'Balasan')

        response = self.client.post(edit, {
            **data, 'author': self.customer.pk, 'parent_id': None, 'post': other_post.pk,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'id': reply.pk, 'comment_count': 2})
        reply.refresh_from_db()
        self.assertEqual(reply.content, 'Balasan baru')
        self.assertEqual(reply.parent_id, root.pk)
        self.assertEqual(reply.post_id, self.hack.pk)
        self.assertEqual(reply.author, self.merchant)
        web = self.client.get(reverse('community:post_detail', args=[self.hack.pk]))
        self.assertContains(web, 'Balasan baru')

    def test_food_hack_comment_delete_preserves_replies_and_updates_count(self):
        root = CommunityComment.objects.create(post=self.hack, author=self.customer, content='Komentar induk')
        reply = CommunityComment.objects.create(
            post=self.hack, author=self.merchant, content='Balasan yang tetap ada', parent=root,
        )
        delete = reverse('api:food-hack-comment-delete', args=[self.hack.pk, root.pk])
        self.client.force_login(self.merchant)
        self.assertEqual(self.client.post(delete, {}, format='json').status_code, 403)
        self.assertTrue(self.hack.comments.filter(pk=root.pk).exists())

        self.client.force_login(self.customer)
        response = self.client.post(delete, {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'id': root.pk, 'comment_count': 1})
        reply.refresh_from_db()
        self.assertIsNone(reply.parent_id)
        missing = self.client.post(delete, {}, format='json')
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()['code'], 'food_hack_comment_not_found')
        listing = self.client.get(reverse('api:food-hack-comments', args=[self.hack.pk])).json()
        self.assertEqual([item['id'] for item in listing['results']], [reply.pk])
        self.assertIsNone(listing['results'][0]['parent_author'])
        web = self.client.get(reverse('community:post_detail', args=[self.hack.pk]))
        self.assertContains(web, reply.content)
        self.assertNotContains(web, root.content)
        self.assertEqual(self.get_feed(post_type='food_hack')['results'][0]['comment_count'], 1)
