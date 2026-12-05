from collections.abc import Mapping

from django.db.models import Count, F
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import ListAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from order.models import Order

from .feed import get_feed_page, get_food_hacks_with_counts, read_feed_filters
from .forms import FoodHackForm
from .models import CommunityPost
from .permissions import can_manage_food_hack, can_use_food_hacks


class FoodHackSerializer(serializers.ModelSerializer):
    author = serializers.CharField(source='author.get_username', read_only=True)
    upvote_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = CommunityPost
        fields = ('id', 'title', 'content', 'author', 'upvote_count', 'created_at')


class FoodHackDetailSerializer(FoodHackSerializer):
    author_id = serializers.IntegerField(read_only=True)
    comment_count = serializers.IntegerField(read_only=True)
    has_upvoted = serializers.BooleanField(read_only=True)
    can_edit = serializers.SerializerMethodField()

    class Meta(FoodHackSerializer.Meta):
        fields = FoodHackSerializer.Meta.fields + ('author_id', 'comment_count', 'has_upvoted', 'can_edit')

    def get_can_edit(self, post):
        return can_manage_food_hack(self.context['request'].user, post)


class VerifiedReviewSerializer(serializers.ModelSerializer):
    author = serializers.CharField(source='author.get_username', read_only=True)
    merchant_name = serializers.CharField(
        source='related_order.surprise_bag.merchant_name', read_only=True,
    )

    class Meta:
        model = CommunityPost
        fields = ('id', 'title', 'content', 'author', 'merchant_name', 'rating', 'created_at')


class FoodHackList(ListAPIView):
    permission_classes = [AllowAny]
    serializer_class = FoodHackSerializer
    queryset = (
        CommunityPost.objects.filter(post_type=CommunityPost.PostType.FOOD_HACK)
        .select_related('author')
        .annotate(upvote_count=Count('upvotes'))
        .order_by('-created_at', '-pk')
    )


    def post(self, request):
        if not can_use_food_hacks(request.user):
            raise PermissionDenied('Hanya Customer dan Merchant yang dapat membuat Food Hack.')

        data = request.data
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

        # Gunakan validasi yang sama dengan form web. Identitas dan jenis post
        # diambil dari sesi dan endpoint ini.
        post = CommunityPost(author=request.user, post_type=CommunityPost.PostType.FOOD_HACK)
        form = FoodHackForm(data, instance=post)
        if not form.is_valid():
            raise ValidationError({field: list(errors) for field, errors in form.errors.items()})

        post = form.save()
        return Response({'id': post.pk}, status=status.HTTP_201_CREATED)


class VerifiedReviewList(ListAPIView):
    permission_classes = [AllowAny]
    serializer_class = VerifiedReviewSerializer
    queryset = (
        CommunityPost.objects.filter(
            post_type=CommunityPost.PostType.REVIEW,
            related_order__status=Order.Status.COMPLETED,
            related_order__customer_id=F('author_id'),
        )
        .select_related('author', 'related_order__surprise_bag__merchant__merchant_store')
        .order_by('-created_at', '-pk')
    )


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
                data = FoodHackSerializer(post).data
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
            # Kode ini dipakai Flutter untuk membedakan 404 dari kegagalan jaringan.
            return Response(
                {'code': 'food_hack_not_found', 'detail': 'Food Hack tidak ditemukan.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(FoodHackDetailSerializer(post, context={'request': request}).data)
