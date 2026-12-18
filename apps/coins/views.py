import contextlib
import uuid

from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core.exceptions import DomainError
from apps.core.pagination import DefaultCursorPagination
from apps.referrals.models import ReferralCode
from apps.users.models import User
from apps.users.services import find_user

from .models import CoinPackage, LedgerEntry, Transfer, Wallet
from .serializers import (
    CoinPackageSerializer,
    LedgerLineSerializer,
    TransferRequestSerializer,
    TransferSerializer,
    WalletSerializer,
)
from .services import wallet as wallet_service


class IdPagination(DefaultCursorPagination):
    ordering = "-id"


def _wallet_for(user) -> Wallet:
    return Wallet.objects.get(user=user)


def idempotency_key(request) -> str:
    key = request.headers.get("Idempotency-Key", "").strip()
    if not 8 <= len(key) <= 64:
        raise ValidationError({"Idempotency-Key": "Send a unique Idempotency-Key header "
                                                  "(8 to 64 characters)."})
    return key


class WalletView(APIView):
    @extend_schema(tags=["Wallet"], responses=WalletSerializer,
                   summary="My coin balances (purchased, promotional, winnings, total)")
    def get(self, request):
        w = _wallet_for(request.user)
        return Response({
            "purchased": w.purchased_balance, "promotional": w.promotional_balance,
            "winnings": w.winnings_balance, "total": w.total_balance, "status": w.status})


class WalletTransactionsView(generics.ListAPIView):
    serializer_class = LedgerLineSerializer
    pagination_class = IdPagination

    @extend_schema(
        tags=["Wallet"], summary="My transaction history",
        parameters=[
            OpenApiParameter("kind", str, description="e.g. purchase, game_debit, transfer"),
            OpenApiParameter("category", str, description="purchased, promotional or winnings"),
            OpenApiParameter("from", str, description="ISO date or datetime"),
            OpenApiParameter("to", str, description="ISO date or datetime"),
        ])
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        qs = LedgerEntry.objects.filter(account__user=self.request.user).select_related(
            "transaction")
        p = self.request.query_params
        if p.get("kind"):
            qs = qs.filter(transaction__kind=p["kind"])
        if p.get("category"):
            qs = qs.filter(coin_category=p["category"])
        if p.get("from"):
            qs = qs.filter(created_at__gte=p["from"])
        if p.get("to"):
            qs = qs.filter(created_at__lte=p["to"])
        return qs


class PackageListView(generics.ListAPIView):
    serializer_class = CoinPackageSerializer
    pagination_class = None

    @extend_schema(tags=["Coins"], summary="Coin packages I can buy",
                   description="Active packages available in my country and right now.")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        now = timezone.now()
        country = (self.request.user.profile.country or "").upper()
        qs = CoinPackage.objects.filter(is_active=True).filter(
            Q(valid_from__isnull=True) | Q(valid_from__lte=now),
            Q(valid_until__isnull=True) | Q(valid_until__gte=now),
        )
        countries = Q(countries=[])
        if country:
            countries |= Q(countries__contains=[country])
        return qs.filter(countries)


def resolve_recipient(value: str) -> User:
    value = value.strip()
    user = None
    with contextlib.suppress(ValueError):  # not a user ID: try the other ways to name someone
        user = User.objects.filter(pk=uuid.UUID(value)).first()
    if user is None and ("@" in value or value.startswith("+")):
        try:
            user = find_user(value)
        except DomainError:
            user = None
    if user is None:
        code = ReferralCode.objects.select_related("user").filter(code=value.upper()).first()
        user = code.user if code else None
    if user is None:
        raise DomainError("Recipient not found.", code="recipient_not_found")
    return user


class TransferView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "transfer"

    @extend_schema(
        tags=["Wallet"], request=TransferRequestSerializer, responses={201: TransferSerializer},
        summary="Send coins to another user",
        description="Needs an `Idempotency-Key` header. The amount must be at least the "
                    "minimum set by the admin. The recipient gets the same coin categories "
                    "that the coins were taken from.")
    def post(self, request):
        ser = TransferRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        recipient = resolve_recipient(ser.validated_data["recipient"])
        result = wallet_service.transfer(
            request.user, recipient, ser.validated_data["amount"],
            idempotency_key=idempotency_key(request), note=ser.validated_data.get("note", ""))
        return Response(TransferSerializer(result, context={"request": request}).data,
                        status=status.HTTP_201_CREATED)


class TransferListView(generics.ListAPIView):
    serializer_class = TransferSerializer

    @extend_schema(tags=["Wallet"], summary="Transfers I sent or received")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        u = self.request.user
        return Transfer.objects.filter(Q(sender=u) | Q(recipient=u))
