"""Rute API Surprise Bag. Di-include dari api/urls.py dengan prefix /api/surprise-bags/."""

from django.urls import path

from . import api

urlpatterns = [
    path('', api.SurpriseBagList.as_view(), name='surprise-bags'),
    path('catalog/', api.SurpriseBagCatalog.as_view(), name='surprise-bag-catalog'),
    path('options/', api.SurpriseBagOptions.as_view(), name='surprise-bag-options'),
    path('mine/', api.MySurpriseBags.as_view(), name='surprise-bag-mine'),
    path('<uuid:pk>/', api.SurpriseBagDetail.as_view(), name='surprise-bag-detail'),
    path('<uuid:pk>/edit/', api.SurpriseBagEdit.as_view(), name='surprise-bag-edit'),
    path('<uuid:pk>/delete/', api.SurpriseBagDelete.as_view(), name='surprise-bag-delete'),
    path('<uuid:pk>/stock/', api.SurpriseBagStock.as_view(), name='surprise-bag-stock'),
    path('<uuid:pk>/toggle-active/', api.SurpriseBagToggleActive.as_view(), name='surprise-bag-toggle-active'),
    path('<uuid:pk>/wishlist/', api.SurpriseBagWishlistToggle.as_view(), name='surprise-bag-wishlist'),
]