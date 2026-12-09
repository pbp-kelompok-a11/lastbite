from collections.abc import Mapping

from django.db import transaction
from django.db.models import Count, F
from django.http import Http404
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, UnsupportedMediaType, ValidationError
from rest_framework.generics import ListAPIView
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import is_customer, is_merchant
from order.models import Order

from .feed import get_feed_page, get_food_hacks_with_counts, read_feed_filters
from .forms import (
    CommunityCommentForm, FoodHackForm, ReviewForm, save_merchant_review_reply,
    save_review_for_completed_order,
)
from .models import CommunityComment, CommunityPost, MerchantReviewReply
from .permissions import can_manage_food_hack, can_reply_to_review, can_use_food_hacks
from .reactions import get_comments_with_likes, toggle_food_hack_comment_like, toggle_food_hack_upvote


class CommunityJsonWrites:
    parser_classes = [JSONParser]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        media_type = request.content_type.split(';', 1)[0].strip().lower()
        if request.method == 'POST' and media_type != 'application/json':
            # Aksi tanpa payload juga wajib JSON agar browser lintas origin memakai preflight.
            raise UnsupportedMediaType(request.content_type)


class FoodHackNotFound(NotFound):
    default_detail = {
        'code': 'food_hack_not_found',
        'detail': 'Food Hack tidak ditemukan.',
    }


class VerifiedReviewNotFound(NotFound):
    default_detail = {
        'code': 'verified_review_not_found',
        'detail': 'Ulasan terverifikasi tidak ditemukan.',
    }


def _save_food_hack(data, post):
    if not isinstance(data, Mapping):
        raise ValidationError({'detail': 'Kirim judul dan isi Food Hack.'})
    field_labels = {'title': 'Judul', 'content': 'Isi Food Hack'}
    invalid_types = {
        field: [f'{label} harus berupa teks.']
        for field, label in field_labels.items()
        if field in data and not isinstance(data[field], str)
    }
    if invalid_types:
        raise ValidationError(invalid_types)
    # Gunakan validasi yang sama dengan form web untuk pembuatan dan edit.
    form = FoodHackForm(data, instance=post)
    if not form.is_valid():
        raise ValidationError({field: list(errors) for field, errors in form.errors.items()})
    return form.save()


def _locked_owned_food_hack(user, pk):
    # Panggil di dalam transaksi agar edit dan hapus pada posting yang sama
    # tidak menimpa perubahan yang belum selesai.
    post = CommunityPost.objects.select_for_update().filter(
        pk=pk, post_type=CommunityPost.PostType.FOOD_HACK,
    ).first()
    if post is None:
        raise FoodHackNotFound()
    if not can_manage_food_hack(user, post):
        raise PermissionDenied('Hanya pemilik yang dapat mengelola Food Hack ini.')
    return post


class FoodHackSerializer(serializers.ModelSerializer):
    author = serializers.CharField(source='author.get_username', read_only=True)
    author_is_merchant = serializers.SerializerMethodField()
    upvote_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = CommunityPost
        fields = ('id', 'title', 'content', 'author', 'author_is_merchant', 'upvote_count', 'created_at')

    def get_author_is_merchant(self, post):
        return is_merchant(post.author)


class FoodHackDetailSerializer(FoodHackSerializer):
    author_id = serializers.IntegerField(read_only=True)
    comment_count = serializers.IntegerField(read_only=True)
    has_upvoted = serializers.BooleanField(read_only=True)
    can_edit = serializers.SerializerMethodField()
    can_upvote = serializers.SerializerMethodField()

    class Meta(FoodHackSerializer.Meta):
        fields = FoodHackSerializer.Meta.fields + ('author_id', 'comment_count', 'has_upvoted', 'can_edit', 'can_upvote')

    def get_can_edit(self, post):
        return can_manage_food_hack(self.context['request'].user, post)


    def get_can_upvote(self, post):
        return can_use_food_hacks(self.context['request'].user)


class VerifiedReviewSerializer(serializers.ModelSerializer):
    author = serializers.CharField(source='author.get_username', read_only=True)
    merchant_name = serializers.CharField(
        source='related_order.surprise_bag.merchant_name', read_only=True,
    )

    class Meta:
        model = CommunityPost
        fields = ('id', 'title', 'content', 'author', 'merchant_name', 'rating', 'created_at')


class MerchantReviewReplySerializer(serializers.ModelSerializer):
    author = serializers.CharField(source='merchant.get_username', read_only=True)

    class Meta:
        model = MerchantReviewReply
        fields = ('content', 'author', 'created_at', 'updated_at')


class VerifiedReviewDetailSerializer(VerifiedReviewSerializer):
    food_name = serializers.CharField(source='related_order.food_name', read_only=True)
    pickup_date = serializers.DateField(source='related_order.pickup_date', read_only=True)
    merchant_reply = MerchantReviewReplySerializer(read_only=True, allow_null=True)
    can_reply = serializers.SerializerMethodField()

    class Meta(VerifiedReviewSerializer.Meta):
        fields = VerifiedReviewSerializer.Meta.fields + (
            'food_name', 'pickup_date', 'merchant_reply', 'can_reply',
        )

    def get_can_reply(self, post):
        return can_reply_to_review(self.context['request'].user, post)


class FoodHackList(CommunityJsonWrites, ListAPIView):
    permission_classes = [AllowAny]
    serializer_class = FoodHackSerializer
    queryset = (
        CommunityPost.objects.filter(post_type=CommunityPost.PostType.FOOD_HACK)
        .select_related('author__profile')
        .annotate(upvote_count=Count('upvotes'))
        .order_by('-created_at', '-pk')
    )


    def post(self, request):
        if not can_use_food_hacks(request.user):
            raise PermissionDenied('Hanya Customer dan Merchant yang dapat membuat Food Hack.')

        post = CommunityPost(author=request.user, post_type=CommunityPost.PostType.FOOD_HACK)
        post = _save_food_hack(request.data, post)
        return Response({'id': post.pk}, status=status.HTTP_201_CREATED)


def _verified_reviews():
    # Daftar dan detail memverifikasi pembelian dengan syarat yang sama.
    return (
        CommunityPost.objects.filter(
            post_type=CommunityPost.PostType.REVIEW,
            related_order__status=Order.Status.COMPLETED,
            related_order__customer_id=F('author_id'),
        )
        .select_related('author', 'related_order__surprise_bag__merchant__merchant_store')
        .order_by('-created_at', '-pk')
    )


class VerifiedReviewList(CommunityJsonWrites, ListAPIView):
    permission_classes = [AllowAny]
    serializer_class = VerifiedReviewSerializer
    queryset = _verified_reviews()

    def post(self, request):
        if not is_customer(request.user):
            raise PermissionDenied('Hanya Customer yang dapat menulis review.')
        data = request.data
        if not isinstance(data, Mapping):
            raise ValidationError({'detail': 'Kirim pesanan, rating, dan isi ulasan.'})
        if 'content' in data and not isinstance(data['content'], str):
            raise ValidationError({'content': ['Isi ulasan harus berupa teks.']})
        if 'related_order' in data and not isinstance(data['related_order'], str):
            raise ValidationError({'related_order': ['ID pesanan tidak valid.']})

        post = CommunityPost(
            author=request.user, post_type=CommunityPost.PostType.REVIEW, title='Review pesanan',
        )
        form = ReviewForm(data, instance=post, user=request.user)
        if form.is_valid():
            saved = save_review_for_completed_order(form, request.user)
            if saved is not None:
                return Response({'id': saved.pk}, status=status.HTTP_201_CREATED)
        raise ValidationError({field: list(errors) for field, errors in form.errors.items()})


class ReviewableOrderSerializer(serializers.ModelSerializer):
    merchant_name = serializers.CharField(source='surprise_bag.merchant_name', read_only=True)
    total_price = serializers.DecimalField(max_digits=None, decimal_places=2, read_only=True)

    class Meta:
        model = Order
        fields = ('id', 'food_name', 'merchant_name', 'pickup_date', 'total_price')


@method_decorator(never_cache, name='dispatch')
class ReviewableOrders(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not is_customer(request.user):
            raise PermissionDenied('Hanya Customer yang dapat menulis review.')
        orders = ReviewForm.get_reviewable_orders(request.user).order_by('-completed_at', '-pk')
        return Response({'results': ReviewableOrderSerializer(orders, many=True).data})


@method_decorator(never_cache, name='dispatch')
class VerifiedReviewDetail(APIView):
    permission_classes = [AllowAny]

    def get(self, request, pk):
        post = _verified_reviews().select_related('merchant_reply').filter(pk=pk).first()
        if post is None:
            raise VerifiedReviewNotFound()
        serializer = VerifiedReviewDetailSerializer(post, context={'request': request})
        return Response(serializer.data)


@method_decorator(never_cache, name='dispatch')
class VerifiedReviewReply(CommunityJsonWrites, APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        data = request.data
        if not isinstance(data, Mapping) or not isinstance(data.get('content', ''), str):
            raise ValidationError({'content': ['Balasan harus berupa teks.']})
        try:
            post, form = save_merchant_review_reply(pk, request.user, data)
        except Http404 as error:
            raise VerifiedReviewNotFound() from error
        if form.errors:
            raise ValidationError({field: list(errors) for field, errors in form.errors.items()})
        serializer = VerifiedReviewDetailSerializer(post, context={'request': request})
        return Response(serializer.data)


@method_decorator(never_cache, name='dispatch')
class CommunityFeed(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        filters = read_feed_filters(request.query_params)
        if (filters['mine_only'] or filters['liked_only']) and not request.user.is_authenticated:
            raise PermissionDenied('Masuk untuk menggunakan filter ini.')

        page = get_feed_page(request.user, filters, request.query_params.get('page'))
        results = []
        for post in page:
            if post.post_type == CommunityPost.PostType.FOOD_HACK:
                data = {
                    **FoodHackSerializer(post).data,
                    'has_upvoted': post.has_upvoted,
                    'comment_count': post.comment_count,
                }
            else:
                data = VerifiedReviewSerializer(post).data
            results.append({'post_type': post.post_type, **data})

        return Response({
            'count': page.paginator.count,
            'page': page.number,
            'page_size': page.paginator.per_page,
            'total_pages': page.paginator.num_pages,
            'results': results,
        })


@method_decorator(never_cache, name='dispatch')
class FoodHackDetail(APIView):
    permission_classes = [AllowAny]

    def get(self, request, pk):
        post = get_food_hacks_with_counts(request.user).filter(pk=pk).first()
        if post is None:
            raise FoodHackNotFound()
        return Response(FoodHackDetailSerializer(post, context={'request': request}).data)


class FoodHackEdit(CommunityJsonWrites, APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, pk):
        post = _locked_owned_food_hack(request.user, pk)
        _save_food_hack(request.data, post)
        return Response({'id': pk})


class FoodHackDelete(CommunityJsonWrites, APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, pk):
        post = _locked_owned_food_hack(request.user, pk)
        post.delete()
        # CookieRequest decodes the response body as JSON.
        return Response({'id': pk})


class FoodHackUpvote(CommunityJsonWrites, APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if not can_use_food_hacks(request.user):
            raise PermissionDenied('Hanya Customer dan Merchant yang dapat menyukai Food Hack.')
        try:
            return Response(toggle_food_hack_upvote(pk, request.user))
        except Http404 as error:
            raise FoodHackNotFound() from error


class FoodHackCommentNotFound(NotFound):
    default_detail = {
        'code': 'food_hack_comment_not_found',
        'detail': 'Komentar tidak ditemukan.',
    }


def _get_food_hack_for_comments(pk, *, for_update=False):
    posts = CommunityPost.objects.filter(pk=pk, post_type=CommunityPost.PostType.FOOD_HACK)
    if for_update:
        posts = posts.select_for_update()
    post = posts.first()
    if post is None:
        raise FoodHackNotFound()
    return post


def _save_comment(data, comment):
    if not isinstance(data, Mapping) or not isinstance(data.get('content', ''), str):
        raise ValidationError({'content': ['Isi komentar harus berupa teks.']})
    form = CommunityCommentForm(data, instance=comment)
    if not form.is_valid():
        raise ValidationError({field: list(errors) for field, errors in form.errors.items()})
    return form.save()


def _locked_owned_comment(user, post, comment_pk):
    # Post dikunci lebih dahulu agar jumlah komentar dihitung setelah mutasi.
    comment = post.comments.select_for_update().filter(pk=comment_pk).first()
    if comment is None:
        raise FoodHackCommentNotFound()
    if comment.author_id != user.pk or not can_use_food_hacks(user):
        raise PermissionDenied('Hanya penulis yang dapat mengelola komentar ini.')
    return comment


class FoodHackCommentSerializer(serializers.ModelSerializer):
    author = serializers.CharField(source='author.get_username', read_only=True)
    author_is_merchant = serializers.SerializerMethodField()
    is_post_author = serializers.SerializerMethodField()
    parent_id = serializers.IntegerField(read_only=True)
    parent_author = serializers.CharField(
        source='parent.author.get_username', allow_null=True, read_only=True,
    )
    can_edit = serializers.SerializerMethodField()
    like_count = serializers.IntegerField(read_only=True)
    has_liked = serializers.BooleanField(read_only=True)

    class Meta:
        model = CommunityComment
        fields = (
            'id', 'author', 'author_is_merchant', 'is_post_author',
            'content', 'created_at', 'parent_id', 'parent_author',
            'can_edit', 'like_count', 'has_liked',
        )

    def get_can_edit(self, comment):
        return self.context['can_comment'] and self.context['user_id'] == comment.author_id

    def get_author_is_merchant(self, comment):
        return is_merchant(comment.author)

    def get_is_post_author(self, comment):
        return comment.author_id == self.context['post_author_id']


@method_decorator(never_cache, name='dispatch')
class FoodHackComments(CommunityJsonWrites, APIView):
    permission_classes = [AllowAny]

    def get(self, request, pk):
        post = _get_food_hack_for_comments(pk)
        comments = (
            get_comments_with_likes(post, request.user)
            .select_related('author__profile', 'parent__author')
            .order_by('created_at', 'pk')
        )
        can_comment = can_use_food_hacks(request.user)
        serializer = FoodHackCommentSerializer(
            comments, many=True,
            context={
                'can_comment': can_comment,
                'user_id': request.user.pk,
                'post_author_id': post.author_id,
            },
        )
        return Response({'results': serializer.data, 'can_comment': can_comment})

    @transaction.atomic
    def post(self, request, pk):
        if not can_use_food_hacks(request.user):
            raise PermissionDenied('Hanya Customer dan Merchant yang dapat berkomentar.')
        post = _get_food_hack_for_comments(pk, for_update=True)
        parent_id = request.data.get('parent_id') if isinstance(request.data, Mapping) else None
        parent = None
        if parent_id is not None:
            if type(parent_id) is not int or not 0 < parent_id <= 2**63 - 1:
                raise ValidationError({'parent_id': ['ID komentar yang dibalas tidak valid.']})
            # Pilih komentar yang sudah ada di post ini sebagai induk komentar baru.
            parent = post.comments.filter(pk=parent_id).first()
            if parent is None:
                raise FoodHackCommentNotFound()

        comment = _save_comment(
            request.data, CommunityComment(post=post, author=request.user, parent=parent),
        )
        return Response(
            {'id': comment.pk, 'comment_count': post.comments.count()},
            status=status.HTTP_201_CREATED,
        )


class FoodHackCommentEdit(CommunityJsonWrites, APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, pk, comment_pk):
        post = _get_food_hack_for_comments(pk, for_update=True)
        comment = _locked_owned_comment(request.user, post, comment_pk)
        _save_comment(request.data, comment)
        return Response({'id': comment_pk, 'comment_count': post.comments.count()})


class FoodHackCommentDelete(CommunityJsonWrites, APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, pk, comment_pk):
        post = _get_food_hack_for_comments(pk, for_update=True)
        comment = _locked_owned_comment(request.user, post, comment_pk)
        comment.delete()
        return Response({'id': comment_pk, 'comment_count': post.comments.count()})


class FoodHackCommentLike(CommunityJsonWrites, APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk, comment_pk):
        if not can_use_food_hacks(request.user):
            raise PermissionDenied('Hanya Customer dan Merchant yang dapat menyukai komentar.')
        post = _get_food_hack_for_comments(pk)
        try:
            return Response(toggle_food_hack_comment_like(post, comment_pk, request.user))
        except Http404 as error:
            raise FoodHackCommentNotFound() from error
