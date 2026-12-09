"""Rute API untuk aplikasi Flutter."""

from django.urls import include, path

from community.api import (
    CommunityFeed, FoodHackCommentDelete, FoodHackCommentEdit, FoodHackCommentLike, FoodHackComments,
    FoodHackDelete, FoodHackDetail, FoodHackEdit, FoodHackList,
    FoodHackUpvote, ReviewableOrders, VerifiedReviewDetail, VerifiedReviewList, VerifiedReviewReply,
)
from eco_impact.api import (
    ImpactLogCreateAPI, ImpactLogDeleteAPI, ImpactLogEditAPI,
    ImpactLogList, ImpactSummaryAPI,
)
from merchant_store.api import MerchantStoreList
from order.api import OrderAction, OrderList, OrderPickupCode

from .account_views import PasswordResetConfirmView, PasswordResetRequestView, ProfileView
from .views import LoginView, LogoutView, MeView, RegisterView, api_root

app_name = "api"

urlpatterns = [
    path("", api_root, name="root"),
    path("auth/login/", LoginView.as_view(), name="login"),
    path("auth/register/", RegisterView.as_view(), name="register"),
    path("auth/logout/", LogoutView.as_view(), name="logout"),
    path("auth/me/", MeView.as_view(), name="me"),
    path("auth/profile/", ProfileView.as_view(), name="profile"),
    path("auth/password/reset/", PasswordResetRequestView.as_view(), name="password-reset"),
    path("auth/password/reset/confirm/", PasswordResetConfirmView.as_view(), name="password-reset-confirm"),
    path("surprise-bags/", include("surprise_bag.api_urls")),
    path("orders/", OrderList.as_view(), name="orders"),
    path("orders/<uuid:pk>/pickup-code/", OrderPickupCode.as_view(), name="order-pickup-code"),
    path("orders/<uuid:pk>/<str:action>/", OrderAction.as_view(), name="order-action"),
    path("merchant-stores/", MerchantStoreList.as_view(), name="merchant-stores"),
    path("merchant-stores/", include("merchant_store.api_urls")),
    path("community/feed/", CommunityFeed.as_view(), name="community-feed"),
    path("community/food-hacks/", FoodHackList.as_view(), name="food-hacks"),
    path("community/food-hacks/<int:pk>/", FoodHackDetail.as_view(), name="food-hack-detail"),
    path("community/food-hacks/<int:pk>/edit/", FoodHackEdit.as_view(), name="food-hack-edit"),
    path("community/food-hacks/<int:pk>/delete/", FoodHackDelete.as_view(), name="food-hack-delete"),
    path("community/food-hacks/<int:pk>/upvote/", FoodHackUpvote.as_view(), name="food-hack-upvote"),
    path("community/food-hacks/<int:pk>/comments/", FoodHackComments.as_view(), name="food-hack-comments"),
    path("community/food-hacks/<int:pk>/comments/<int:comment_pk>/edit/",
         FoodHackCommentEdit.as_view(), name="food-hack-comment-edit"),
    path("community/food-hacks/<int:pk>/comments/<int:comment_pk>/delete/",
         FoodHackCommentDelete.as_view(), name="food-hack-comment-delete"),
    path("community/food-hacks/<int:pk>/comments/<int:comment_pk>/like/",
         FoodHackCommentLike.as_view(), name="food-hack-comment-like"),
    path("community/reviews/", VerifiedReviewList.as_view(), name="verified-reviews"),
    path("community/reviewable-orders/", ReviewableOrders.as_view(), name="reviewable-orders"),
    path("community/reviews/<int:pk>/", VerifiedReviewDetail.as_view(), name="verified-review-detail"),
    path("community/reviews/<int:pk>/reply/", VerifiedReviewReply.as_view(), name="verified-review-reply"),
    path("eco-impact/logs/", ImpactLogList.as_view(), name="impact-logs"),
    path("eco-impact/summary/", ImpactSummaryAPI.as_view(), name="impact-summary"),
    path("eco-impact/logs/create/", ImpactLogCreateAPI.as_view(), name="impact-log-create"),
    path("eco-impact/logs/<uuid:pk>/edit/", ImpactLogEditAPI.as_view(), name="impact-log-edit"),
    path("eco-impact/logs/<uuid:pk>/delete/", ImpactLogDeleteAPI.as_view(), name="impact-log-delete"),
]
