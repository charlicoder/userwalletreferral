from django.urls import path

from . import game_views, payment_views, views

app_name = "coins"

urlpatterns = [
    path("wallet/", views.WalletView.as_view(), name="wallet"),
    path("wallet/transactions/", views.WalletTransactionsView.as_view(), name="transactions"),
    path("wallet/transfer/", views.TransferView.as_view(), name="transfer"),
    path("wallet/transfers/", views.TransferListView.as_view(), name="transfers"),
    path("coins/packages/", views.PackageListView.as_view(), name="packages"),
    path("coins/purchase/", payment_views.PurchaseView.as_view(), name="purchase"),
    path("payments/verify/", payment_views.VerifyPaymentView.as_view(), name="payment-verify"),
    path("payments/webhooks/<slug:gateway>/", payment_views.WebhookView.as_view(),
         name="payment-webhook"),
    path("payments/bkash/callback/", payment_views.BkashCallbackView.as_view(),
         name="bkash-callback"),
    path("games/", game_views.GameListView.as_view(), name="games"),
    path("games/wallet/balance/", game_views.GameBalanceView.as_view(), name="game-balance"),
    path("games/wallet/deduct/", game_views.GameDeductView.as_view(), name="game-deduct"),
    path("games/wallet/credit/", game_views.GameCreditView.as_view(), name="game-credit"),
    path("games/wallet/reverse/", game_views.GameReverseView.as_view(), name="game-reverse"),
    path("games/transactions/", game_views.GameTransactionListView.as_view(),
         name="game-transactions"),
]
