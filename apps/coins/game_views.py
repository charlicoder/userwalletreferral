from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.pagination import DefaultCursorPagination

from .game_auth import GameAuthentication, GamePrincipal, GameRateThrottle, HasGamePermission
from .game_serializers import (
    BalanceQuerySerializer,
    BalanceSerializer,
    CreditSerializer,
    DeductSerializer,
    GameListSerializer,
    GameTransactionSerializer,
    ReverseSerializer,
)
from .models import Game, GameTransaction
from .services import game_wallet

GAME_ERRORS = "Errors: `insufficient_balance`, `wallet_frozen`, `user_not_found`, " \
              "`idempotency_conflict`, `invalid_signature`, `replay_detected`."


class GameListView(generics.ListAPIView):
    """For apps and players: which games exist. Not a game-to-server call."""

    serializer_class = GameListSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None
    queryset = Game.objects.filter(status=Game.Status.ACTIVE).order_by("name")

    @extend_schema(tags=["Games"], summary="List active games")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class GameAPIView(APIView):
    authentication_classes = [GameAuthentication]
    permission_classes = [HasGamePermission]
    throttle_classes = [GameRateThrottle]
    required_game_permission: str | None = None

    @property
    def game(self) -> Game:
        principal: GamePrincipal = self.request.user
        return principal.game


def _tx_response(record, created):
    return Response(GameTransactionSerializer(record).data,
                    status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class GameBalanceView(GameAPIView):
    required_game_permission = "balance"

    @extend_schema(tags=["Game wallet"], parameters=[BalanceQuerySerializer],
                   responses=BalanceSerializer, summary="A player's balances",
                   auth=[{"GameHMAC": []}])
    def get(self, request):
        ser = BalanceQuerySerializer(data=request.query_params)
        ser.is_valid(raise_exception=True)
        w = game_wallet.balance(ser.validated_data["user_id"])
        return Response({
            "user_id": w.user_id, "purchased": w.purchased_balance,
            "promotional": w.promotional_balance, "winnings": w.winnings_balance,
            "total": w.total_balance, "wallet_status": w.status})


class GameDeductView(GameAPIView):
    required_game_permission = "deduct"

    @extend_schema(
        tags=["Game wallet"], request=DeductSerializer, responses={201: GameTransactionSerializer},
        summary="Deduct coins (entry fee, ticket, in-game purchase)", auth=[{"GameHMAC": []}],
        description="Coins are taken following the admin spending order, atomically. "
                    "201 for a new deduct, 200 when `game_reference` was already processed. "
                    + GAME_ERRORS)
    def post(self, request):
        ser = DeductSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        record, created = game_wallet.deduct(
            self.game, d["user_id"], d["amount"], d["game_reference"], d.get("reason", ""))
        return _tx_response(record, created)


class GameCreditView(GameAPIView):
    required_game_permission = "credit"

    @extend_schema(
        tags=["Game wallet"], request=CreditSerializer, responses={201: GameTransactionSerializer},
        summary="Credit coins (winnings, rewards)", auth=[{"GameHMAC": []}],
        description="Winnings go to the player's `winnings` balance. 201 for a new credit, "
                    "200 for a repeated `game_reference`. " + GAME_ERRORS)
    def post(self, request):
        ser = CreditSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        if d["category"] == "promotional" and "promo_credit" not in self.game.permissions:
            raise PermissionDenied("This game may not credit promotional coins.")
        record, created = game_wallet.credit(
            self.game, d["user_id"], d["amount"], d["game_reference"], d.get("reason", ""),
            d["category"])
        return _tx_response(record, created)


class GameReverseView(GameAPIView):
    required_game_permission = "reverse"

    @extend_schema(
        tags=["Game wallet"], request=ReverseSerializer, responses={201: GameTransactionSerializer},
        summary="Reverse an earlier deduct or credit", auth=[{"GameHMAC": []}],
        description="Posts compensating entries on the same balances. A transaction can be "
                    "reversed once; repeating the call returns the first reversal. "
                    "Errors: `original_not_found`, `insufficient_balance` (the coins were "
                    "already spent).")
    def post(self, request):
        ser = ReverseSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        record, created = game_wallet.reverse(
            self.game, d["original_type"], d["original_game_reference"], d.get("reason", ""))
        return _tx_response(record, created)


class GameTransactionListView(generics.ListAPIView):
    authentication_classes = [GameAuthentication]
    permission_classes = [HasGamePermission]
    throttle_classes = [GameRateThrottle]
    required_game_permission = None
    serializer_class = GameTransactionSerializer
    pagination_class = DefaultCursorPagination

    @extend_schema(
        tags=["Game wallet"], summary="This game's transactions", auth=[{"GameHMAC": []}],
        parameters=[OpenApiParameter("user_id", str), OpenApiParameter("type", str),
                    OpenApiParameter("game_reference", str)])
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        qs = GameTransaction.objects.filter(game=self.request.user.game)
        p = self.request.query_params
        for field in ("user_id", "type", "game_reference"):
            if p.get(field):
                qs = qs.filter(**{field: p[field]})
        return qs
