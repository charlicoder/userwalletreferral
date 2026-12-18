from rest_framework import serializers

from .models import Game, GameTransaction


class GameListSerializer(serializers.ModelSerializer):
    class Meta:
        model = Game
        fields = ["id", "slug", "name"]


class BalanceQuerySerializer(serializers.Serializer):
    user_id = serializers.UUIDField()


class BalanceSerializer(serializers.Serializer):
    user_id = serializers.UUIDField()
    purchased = serializers.IntegerField()
    promotional = serializers.IntegerField()
    winnings = serializers.IntegerField()
    total = serializers.IntegerField()
    wallet_status = serializers.CharField()


class DeductSerializer(serializers.Serializer):
    user_id = serializers.UUIDField()
    amount = serializers.IntegerField(min_value=1, max_value=10**12)
    game_reference = serializers.CharField(
        max_length=100, help_text="Your unique id for this operation, e.g. match-88123-entry. "
                                  "Sending it again returns the first result.")
    reason = serializers.CharField(required=False, allow_blank=True, max_length=200)


class CreditSerializer(DeductSerializer):
    category = serializers.ChoiceField(
        choices=["winnings", "promotional"], default="winnings",
        help_text="`promotional` needs the promo_credit permission")


class ReverseSerializer(serializers.Serializer):
    original_type = serializers.ChoiceField(choices=["deduct", "credit"])
    original_game_reference = serializers.CharField(max_length=100)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=200)


class GameTransactionSerializer(serializers.ModelSerializer):
    transaction_id = serializers.UUIDField(source="id")
    user_id = serializers.UUIDField()
    game_id = serializers.UUIDField()
    original_id = serializers.UUIDField(allow_null=True)
    timestamp = serializers.DateTimeField(source="created_at")

    class Meta:
        model = GameTransaction
        fields = ["transaction_id", "user_id", "game_id", "game_reference", "type", "amount",
                  "breakdown", "balance_before", "balance_after", "status", "original_id",
                  "idempotency_key", "correlation_id", "timestamp"]
