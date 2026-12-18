from rest_framework import serializers

from .models import CoinPackage, LedgerEntry, Transfer


class WalletSerializer(serializers.Serializer):
    purchased = serializers.IntegerField()
    promotional = serializers.IntegerField()
    winnings = serializers.IntegerField()
    total = serializers.IntegerField()
    status = serializers.CharField()


class LedgerLineSerializer(serializers.ModelSerializer):
    transaction_id = serializers.UUIDField(source="transaction.id")
    kind = serializers.CharField(source="transaction.kind")
    description = serializers.CharField(source="transaction.description")
    reference_type = serializers.CharField(source="transaction.reference_type")
    reference_id = serializers.CharField(source="transaction.reference_id")
    category = serializers.CharField(source="coin_category")
    type = serializers.SerializerMethodField(help_text="credit or debit")

    class Meta:
        model = LedgerEntry
        fields = ["id", "transaction_id", "kind", "type", "category", "amount", "balance_after",
                  "description", "reference_type", "reference_id", "created_at"]

    def get_type(self, obj) -> str:
        return obj.direction


class CoinPackageSerializer(serializers.ModelSerializer):
    total_coins = serializers.SerializerMethodField()

    class Meta:
        model = CoinPackage
        fields = ["id", "name", "price_amount", "currency", "purchased_coins", "bonus_coins",
                  "total_coins", "badge"]

    def get_total_coins(self, obj) -> int:
        return obj.purchased_coins + obj.bonus_coins


class TransferRequestSerializer(serializers.Serializer):
    recipient = serializers.CharField(
        help_text="Recipient's user ID, email, mobile number (+country code) or referral code")
    amount = serializers.IntegerField(min_value=1)
    note = serializers.CharField(required=False, allow_blank=True, max_length=140)


class TransferSerializer(serializers.ModelSerializer):
    direction = serializers.SerializerMethodField(help_text="sent or received")
    sender_id = serializers.UUIDField(read_only=True)
    recipient_id = serializers.UUIDField(read_only=True)

    class Meta:
        model = Transfer
        fields = ["id", "direction", "sender_id", "recipient_id", "amount", "breakdown", "note",
                  "created_at"]

    def get_direction(self, obj) -> str:
        return "sent" if obj.sender_id == self.context["request"].user.pk else "received"
