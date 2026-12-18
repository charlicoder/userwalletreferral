from rest_framework import serializers

from .models import Referral, ReferralReward


class ReferralLinkSerializer(serializers.Serializer):
    code = serializers.CharField()
    url = serializers.URLField()


class ReferralSummarySerializer(ReferralLinkSerializer):
    total_referred = serializers.IntegerField()
    qualified = serializers.IntegerField()
    coins_earned = serializers.IntegerField()
    registration_bonus = serializers.IntegerField(help_text="Coins you earn when a friend verifies")
    commission_percent = serializers.DecimalField(max_digits=5, decimal_places=2)


class ReferralHistorySerializer(serializers.ModelSerializer):
    referred = serializers.SerializerMethodField(help_text="Masked contact of the referred user")

    class Meta:
        model = Referral
        fields = ["id", "referred", "status", "registered_at", "qualified_at"]

    def get_referred(self, obj) -> str:
        from apps.users.services import mask

        user = obj.referred
        return mask("email", user.email) if user.email else mask("mobile", str(user.mobile))


class ReferralRewardSerializer(serializers.ModelSerializer):
    referral_id = serializers.UUIDField(read_only=True)
    payment_id = serializers.UUIDField(read_only=True, allow_null=True)

    class Meta:
        model = ReferralReward
        fields = ["id", "kind", "amount", "referral_id", "payment_id", "percent_applied",
                  "created_at"]
