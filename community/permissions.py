from accounts.permissions import is_customer, is_merchant


def can_use_food_hacks(user):
    return is_customer(user) or is_merchant(user)


def can_manage_food_hack(user, post):
    return user.pk == post.author_id and can_use_food_hacks(user)


def can_reply_to_review(user, post):
    return (
        is_merchant(user)
        and post.is_verified_purchase
        and post.related_order.surprise_bag.merchant_id == user.pk
    )
