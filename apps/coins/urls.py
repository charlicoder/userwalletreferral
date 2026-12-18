from django.urls import path

from . import game_views, views

app_name = "coins"

urlpatterns = [
    path("wallet/", views.WalletView.as_view(), name="wallet"),
    path("wallet/transactions/", views.WalletTransactionsView.as_view(), name="transactions"),
    path("wallet/transfer/", views.TransferView.as_view(), name="transfer"),
    path("wallet/transfers/", views.TransferListView.as_view(), name="transfers"),
    path("coins/packages/", views.PackageListView.as_view(), name="packages"),
    path("games/", game_views.GameListView.as_view(), name="games"),
    path("games/wallet/balance/", game_views.GameBalanceView.as_view(), name="game-balance"),
    path("games/wallet/deduct/", game_views.GameDeductView.as_view(), name="game-deduct"),
    path("games/wallet/credit/", game_views.GameCreditView.as_view(), name="game-credit"),
    path("games/wallet/reverse/", game_views.GameReverseView.as_view(), name="game-reverse"),
    path("games/transactions/", game_views.GameTransactionListView.as_view(),
         name="game-transactions"),
]
