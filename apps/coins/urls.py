from django.urls import path

from . import views

app_name = "coins"

urlpatterns = [
    path("wallet/", views.WalletView.as_view(), name="wallet"),
    path("wallet/transactions/", views.WalletTransactionsView.as_view(), name="transactions"),
    path("wallet/transfer/", views.TransferView.as_view(), name="transfer"),
    path("wallet/transfers/", views.TransferListView.as_view(), name="transfers"),
    path("coins/packages/", views.PackageListView.as_view(), name="packages"),
]
