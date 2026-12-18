from django.conf import settings
from django.db.models import Count, Q, Sum
from drf_spectacular.utils import extend_schema
from rest_framework import generics
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Referral, ReferralReward, ReferralSettings
from .serializers import (
    ReferralHistorySerializer,
    ReferralLinkSerializer,
    ReferralRewardSerializer,
    ReferralSummarySerializer,
)
from .services import ensure_code


def _link(code: str) -> str:
    return f"{settings.FRONTEND_BASE_URL.rstrip('/')}/register?ref={code}"


class ReferralLinkView(APIView):
    @extend_schema(tags=["Referrals"], responses=ReferralLinkSerializer,
                   summary="My referral code and shareable link")
    def get(self, request):
        code = ensure_code(request.user).code
        return Response({"code": code, "url": _link(code)})


class ReferralSummaryView(APIView):
    @extend_schema(tags=["Referrals"], responses=ReferralSummarySerializer,
                   summary="My referral summary")
    def get(self, request):
        code = ensure_code(request.user).code
        stats = Referral.objects.filter(referrer=request.user).aggregate(
            total=Count("id"), qualified=Count("id", filter=Q(status="qualified")))
        earned = ReferralReward.objects.filter(referral__referrer=request.user).aggregate(
            total=Sum("amount"))["total"] or 0
        cfg = ReferralSettings.load()
        return Response({
            "code": code, "url": _link(code), "total_referred": stats["total"],
            "qualified": stats["qualified"], "coins_earned": earned,
            "registration_bonus": cfg.registration_bonus,
            "commission_percent": cfg.commission_percent})


class ReferralHistoryView(generics.ListAPIView):
    serializer_class = ReferralHistorySerializer

    @extend_schema(tags=["Referrals"], summary="People I referred")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        return Referral.objects.filter(referrer=self.request.user).select_related("referred")


class ReferralRewardsView(generics.ListAPIView):
    serializer_class = ReferralRewardSerializer

    @extend_schema(tags=["Referrals"], summary="Coins I earned from referrals")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        return ReferralReward.objects.filter(referral__referrer=self.request.user)
