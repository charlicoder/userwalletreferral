from django.urls import path

from . import views

app_name = "referrals"

urlpatterns = [
    path("referrals/", views.ReferralSummaryView.as_view(), name="summary"),
    path("referrals/link/", views.ReferralLinkView.as_view(), name="link"),
    path("referrals/history/", views.ReferralHistoryView.as_view(), name="history"),
    path("referrals/rewards/", views.ReferralRewardsView.as_view(), name="rewards"),
]
