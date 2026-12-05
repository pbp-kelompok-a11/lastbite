from django.db import transaction
from django.shortcuts import get_object_or_404

from .models import CommunityPost


@transaction.atomic
def toggle_food_hack_upvote(pk, user):
    # Web dan API memakai kunci yang sama untuk menghitung hasil setelah toggle.
    post = get_object_or_404(
        CommunityPost.objects.select_for_update(),
        pk=pk, post_type=CommunityPost.PostType.FOOD_HACK,
    )
    was_upvoted = post.upvotes.filter(pk=user.pk).exists()
    if was_upvoted:
        post.upvotes.remove(user)
    else:
        post.upvotes.add(user)
    return {
        'post_id': pk,
        'has_upvoted': not was_upvoted,
        'upvote_count': post.upvotes.count(),
    }
