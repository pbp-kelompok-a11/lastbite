from django.core.paginator import Paginator
from django.db.models import Count, Exists, F, OuterRef, Q

from order.models import Order

from .models import CommunityPost


FEED_SORT_OPTIONS = {
    'all': [('newest', 'Newest'), ('oldest', 'Oldest')],
    'food_hack': [('newest', 'Newest'), ('oldest', 'Oldest'), ('likes', 'Most Liked')],
    'review': [('newest', 'Newest'), ('oldest', 'Oldest'),
               ('rating_highest', 'Highest Rated'), ('rating_lowest', 'Lowest Rated')],
}

FEED_ORDERING = {
    'newest': ('-created_at', '-pk'),
    'oldest': ('created_at', 'pk'),
    'likes': ('-upvote_count', '-created_at', '-pk'),
    'rating_highest': ('-rating', '-created_at', '-pk'),
    'rating_lowest': ('rating', '-created_at', '-pk'),
}

POSTS_PER_PAGE = 10


def get_visible_posts_with_counts(user):
    # Food Hack selalu masuk feed; Review harus berasal dari pesanan yang valid.
    food_hack_filter = Q(post_type=CommunityPost.PostType.FOOD_HACK)
    verified_review_filter = Q(
        post_type=CommunityPost.PostType.REVIEW,
        related_order__status=Order.Status.COMPLETED,
        related_order__customer_id=F('author_id'),
    )

    # OuterRef menghubungkan pengecekan like ke setiap postingan pada query utama.
    user_votes = CommunityPost.upvotes.through.objects.filter(
        communitypost_id=OuterRef('pk'),
        user_id=user.pk,
    )

    return (
        CommunityPost.objects.filter(food_hack_filter | verified_review_filter)
        .select_related('author__profile', 'related_order__surprise_bag__merchant__merchant_store')
        .annotate(
            upvote_count=Count('upvotes', distinct=True),
            has_upvoted=Exists(user_votes),
            comment_count=Count('comments', distinct=True),
        )
        .order_by('-created_at', '-pk')
    )


def get_food_hacks_with_counts(user):
    return get_visible_posts_with_counts(user).filter(post_type=CommunityPost.PostType.FOOD_HACK)


def read_feed_filters(params):
    # Gunakan default jika filter dari URL tidak valid.
    post_type = params.get('post_type', 'all')
    if post_type not in ('all', CommunityPost.PostType.FOOD_HACK, CommunityPost.PostType.REVIEW):
        post_type = 'all'
    query = params.get('q', '').strip()
    sort_options = FEED_SORT_OPTIONS
    sort = params.get('sort', 'newest')
    if sort not in dict(sort_options[post_type]):
        sort = 'newest'
    liked_only = post_type == 'food_hack' and params.get('liked') == '1'
    mine_only = post_type == 'all' and params.get('mine') == '1'
    rating = 'all'
    if post_type == 'review':
        rating = params.get('rating', 'all')
    if rating not in ('all', '1', '2', '3', '4', '5'):
        rating = 'all'
    return {
        'post_type': post_type,
        'query': query,
        'sort': sort,
        'liked_only': liked_only,
        'mine_only': mine_only,
        'rating': rating,
        'sort_options': sort_options,
    }


def filter_posts(posts, user, filters):
    post_type = filters['post_type']
    query = filters['query']
    liked_only = filters['liked_only']
    mine_only = filters['mine_only']
    rating = filters['rating']
    if mine_only:
        posts = posts.filter(author=user)
    if post_type != 'all':
        posts = posts.filter(post_type=post_type)
    # Cari di judul dan isi postingan.
    if query:
        posts = posts.filter(Q(title__icontains=query) | Q(content__icontains=query))
    if rating != 'all':
        posts = posts.filter(rating=int(rating))
    if liked_only:
        posts = posts.filter(has_upvoted=True)
    return posts


def sort_posts(posts, sort):
    # Awalan '-' untuk urutan menurun.
    # pk menjaga urutan saat nilai utama sama.
    return posts.order_by(*FEED_ORDERING[sort])


def get_feed_page(user, filters, page_number):
    posts = filter_posts(get_visible_posts_with_counts(user), user, filters)
    posts = sort_posts(posts, filters['sort'])
    return Paginator(posts, POSTS_PER_PAGE).get_page(page_number)
