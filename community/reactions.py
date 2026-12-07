from django.db import transaction
from django.db.models import Count, Exists, OuterRef
from django.shortcuts import get_object_or_404

from .models import CommunityComment, CommunityPost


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


def get_comments_with_likes(post, user):
    viewer_likes = CommunityComment.likes.through.objects.filter(
        communitycomment_id=OuterRef('pk'), user_id=user.pk,
    )
    return post.comments.annotate(like_count=Count('likes'), has_liked=Exists(viewer_likes))


@transaction.atomic
def toggle_food_hack_comment_like(post, comment_pk, user):
    comment = get_object_or_404(post.comments.select_for_update(), pk=comment_pk)
    was_liked = comment.likes.filter(pk=user.pk).exists()
    if was_liked:
        comment.likes.remove(user)
    else:
        comment.likes.add(user)
    return {
        'comment_id': comment.pk,
        'has_liked': not was_liked,
        'like_count': comment.likes.count(),
    }
