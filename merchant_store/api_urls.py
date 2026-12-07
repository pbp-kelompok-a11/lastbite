"""
Rute API Modul Merchant Store (di bawah /api/merchant-stores/).
Daftar toko (GET /api/merchant-stores/) didaftarkan langsung di api/urls.py.
"""

from django.urls import path

from .api import (
    GeocodeView,
    MerchantStoreDetail,
    MyStoreDeleteView,
    MyStoreEditView,
    MyStoreToggleActiveView,
    MyStoreView,
    StoreRateView,
    WishlistToggleView,
    WishlistView,
)

urlpatterns = [
    path('wishlist/', WishlistView.as_view(), name='merchant-store-wishlist'),
    path('my/', MyStoreView.as_view(), name='merchant-store-mine'),
    path('my/edit/', MyStoreEditView.as_view(), name='merchant-store-edit'),
    path('my/delete/', MyStoreDeleteView.as_view(), name='merchant-store-delete'),
    path('my/toggle-active/', MyStoreToggleActiveView.as_view(), name='merchant-store-toggle-active'),
    path('geocode/', GeocodeView.as_view(), name='merchant-store-geocode'),
    path('<int:pk>/', MerchantStoreDetail.as_view(), name='merchant-store-detail'),
    path('<int:pk>/wishlist/', WishlistToggleView.as_view(), name='merchant-store-wishlist-toggle'),
    path('<int:pk>/rate/', StoreRateView.as_view(), name='merchant-store-rate'),
]