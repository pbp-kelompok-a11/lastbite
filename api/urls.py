"""Rute API untuk aplikasi Flutter."""

from django.urls import path

from community.api import (
    CommunityFeed, FoodHackCommentDelete, FoodHackCommentEdit, FoodHackCommentLike, FoodHackComments,
    FoodHackDelete, FoodHackDetail, FoodHackEdit, FoodHackList,
    FoodHackUpvote, VerifiedReviewList,
)
from eco_impact.api import (
    ImpactLogCreateAPI, ImpactLogDeleteAPI, ImpactLogEditAPI,
    ImpactLogList, ImpactSummaryAPI,
)
from merchant_store.api import MerchantStoreList
from order.api import OrderList
from surprise_bag.api import SurpriseBagList

from .views import LoginView, LogoutView, MeView, RegisterView, api_root

app_name = "api"

urlpatterns = [
    path("", api_root, name="root"),
    path("auth/login/", LoginView.as_view(), name="login"),
    path("auth/register/", RegisterView.as_view(), name="register"),
    path("auth/logout/", LogoutView.as_view(), name="logout"),
    path("auth/me/", MeView.as_view(), name="me"),
    path("surprise-bags/", SurpriseBagList.as_view(), name="surprise-bags"),
    path("orders/", OrderList.as_view(), name="orders"),
    path("merchant-stores/", MerchantStoreList.as_view(), name="merchant-stores"),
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
    path("eco-impact/logs/", ImpactLogList.as_view(), name="impact-logs"),
    path("eco-impact/summary/", ImpactSummaryAPI.as_view(), name="impact-summary"),
    path("eco-impact/logs/create/", ImpactLogCreateAPI.as_view(), name="impact-log-create"),
    path("eco-impact/logs/<uuid:pk>/edit/", ImpactLogEditAPI.as_view(), name="impact-log-edit"),
    path("eco-impact/logs/<uuid:pk>/delete/", ImpactLogDeleteAPI.as_view(), name="impact-log-delete"),
]
