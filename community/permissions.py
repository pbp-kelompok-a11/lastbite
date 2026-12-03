from accounts.permissions import is_customer, is_merchant


def can_use_food_hacks(user):
    return is_customer(user) or is_merchant(user)


def can_manage_food_hack(user, post):
    return user.pk == post.author_id and can_use_food_hacks(user)
