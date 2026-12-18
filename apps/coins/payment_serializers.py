from django.conf import settings
from rest_framework import serializers

from .models import Payment


class PurchaseRequestSerializer(serializers.Serializer):
    package_id = serializers.UUIDField()
    gateway = serializers.CharField(help_text="stripe or bkash (any configured provider)")

    def validate_gateway(self, value):
        if value not in settings.PAYMENT_GATEWAYS:
            raise serializers.ValidationError(
                f"Choose one of: {', '.join(settings.PAYMENT_GATEWAYS)}.")
        return value


class PaymentSerializer(serializers.ModelSerializer):
    payment_id = serializers.UUIDField(source="id")
    checkout_url = serializers.URLField(read_only=True, required=False, allow_null=True,
                                        help_text="Send the player here to pay")
    total_coins = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = ["payment_id", "reference", "status", "gateway", "amount", "currency",
                  "purchased_coins", "bonus_coins", "total_coins", "checkout_url",
                  "created_at", "succeeded_at"]

    def get_total_coins(self, obj) -> int:
        return obj.purchased_coins + obj.bonus_coins


class VerifyRequestSerializer(serializers.Serializer):
    payment_id = serializers.UUIDField()
