from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED

from django import forms
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, OperationalError, connection, transaction
from django.shortcuts import get_object_or_404

from order.models import Order

from .models import CommunityComment, CommunityPost, MerchantReviewReply
from .permissions import can_reply_to_review


class FoodHackForm(forms.ModelForm):
    class Meta:
        model = CommunityPost
        fields = ['title', 'content']
        labels = {'title': 'Judul', 'content': 'Konten'}
        widgets = {
            'title': forms.TextInput(attrs={'placeholder': 'Contoh: Cara menyimpan roti surplus'}),
            'content': forms.Textarea(attrs={
                'rows': 8,
                'placeholder': 'Ceritakan tips dan langkah-langkahnya di sini.',
            }),
        }


class ReviewForm(forms.ModelForm):
    # Ubah nilai rating dari teks menjadi angka.
    rating = forms.TypedChoiceField(
        choices=[(number, f'{number} bintang') for number in range(1, 6)],
        coerce=int,
        widget=forms.RadioSelect,
        label='Bagaimana pengalamanmu?',
        error_messages={'required': 'Pilih rating bintang terlebih dahulu.'},
    )

    class Meta:
        model = CommunityPost
        fields = ['related_order', 'rating', 'content']
        labels = {
            'related_order': 'Pesanan yang diulas',
            'content': 'Ceritakan pengalamanmu',
        }
        widgets = {
            'content': forms.Textarea(attrs={
                'rows': 6,
                'placeholder': 'Bagaimana rasa, porsi, dan kondisi makanan yang kamu terima?',
            }),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)

        # Batasi pilihan pesanan berdasarkan user yang membuka form.
        order_field = self.fields['related_order']
        order_field.required = True
        order_field.queryset = self.get_reviewable_orders(user)
        order_field.label_from_instance = self.format_order_label
        order_field.error_messages['invalid_choice'] = 'Pesanan tidak tersedia atau sudah diulas.'

    @staticmethod
    def get_reviewable_orders(user):
        if user is None:
            return Order.objects.none()

        # Ambil pesanan selesai yang belum diulas.
        return (
            Order.objects.filter(customer=user, status=Order.Status.COMPLETED)
            .exclude(community_posts__post_type=CommunityPost.PostType.REVIEW)
            .select_related('surprise_bag__merchant__merchant_store')
        )

    @staticmethod
    def format_order_label(order):
        # Tanggal dan ID membedakan pesanan dengan makanan yang sama.
        return (
            f'{order.food_name} | {order.surprise_bag.merchant_name} | '
            f'{order.pickup_date:%d/%m/%Y} | {str(order.pk)[:8]}'
        )

    def clean(self):
        cleaned_data = super().clean()
        order = cleaned_data.get('related_order')

        # Buat judul otomatis dari nama makanan.
        if order:
            self.instance.title = f'Review {order.food_name}'

        return cleaned_data


def save_review_for_completed_order(form, user):
    order_id = form.cleaned_data['related_order'].pk
    reviews = CommunityPost.objects.filter(related_order_id=order_id, post_type=CommunityPost.PostType.REVIEW)
    try:
        with transaction.atomic():
            # Web dan API mengunci pesanan yang sama sebelum memeriksa ulang kelayakan.
            order = Order.objects.select_for_update().filter(
                pk=order_id, customer=user, status=Order.Status.COMPLETED,
            ).first()
            if order is None or reviews.exists():
                form.add_error('related_order', 'Pesanan tidak tersedia atau sudah diulas.')
            else:
                return form.save()
    except IntegrityError:
        # Constraint unik tetap melindungi pesanan jika ada penulis lain.
        if not reviews.exists():
            raise
        form.add_error('related_order', 'Pesanan ini sudah diulas.')
    except OperationalError as error:
        # SQLite lokal dapat menolak penulis kedua saat transaksi pertama masih berjalan.
        sqlite_code = getattr(error.__cause__, 'sqlite_errorcode', 0) & 0xFF
        if connection.vendor != 'sqlite' or sqlite_code not in (SQLITE_BUSY, SQLITE_LOCKED):
            raise
        form.add_error('related_order', 'Pesanan sedang diproses. Muat ulang daftar pesanan.')
    return None


class ReviewReplyForm(forms.ModelForm):
    class Meta:
        model = MerchantReviewReply
        fields = ['content']
        labels = {'content': 'Balasan Merchant'}
        widgets = {
            'content': forms.Textarea(attrs={
                'rows': 4,
                'maxlength': 2000,
                'placeholder': 'Tanggapi pengalaman Customer dengan ramah.',
            }),
        }


@transaction.atomic
def save_merchant_review_reply(review_id, user, data):
    # Kunci ulasan yang sama untuk balasan dari web dan Flutter.
    post = get_object_or_404(
        CommunityPost.objects.select_for_update(),
        pk=review_id, post_type=CommunityPost.PostType.REVIEW,
    )
    if not can_reply_to_review(user, post):
        raise PermissionDenied('Hanya Merchant pemilik pesanan yang dapat membalas Review ini.')
    reply = MerchantReviewReply.objects.filter(review=post).first()
    form = ReviewReplyForm(data, instance=reply or MerchantReviewReply(
        review=post, merchant=user,
    ))
    if form.is_valid():
        form.save()
    return post, form


class CommunityCommentForm(forms.ModelForm):
    class Meta:
        model = CommunityComment
        fields = ['content']
        labels = {'content': 'Komentar'}
        widgets = {
            'content': forms.Textarea(attrs={
                'rows': 3,
                'maxlength': 2000,
                'placeholder': 'Bagikan pendapat atau pengalamanmu tentang tips ini.',
            }),
        }
