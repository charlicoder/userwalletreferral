from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.core.models import CreatedModel, SingletonModel, TimeStampedModel, UUIDModel

User = settings.AUTH_USER_MODEL


class ReferralCode(CreatedModel):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="referral_code")
    code = models.CharField(max_length=16, unique=True)

    def __str__(self) -> str:
        return self.code


class Referral(UUIDModel, TimeStampedModel):
    class Status(models.TextChoices):
        REGISTERED = "registered"
        QUALIFIED = "qualified", "Qualified (verified)"
        REJECTED = "rejected"

    class Review(models.TextChoices):
        NONE = "none", "No review needed"
        PENDING = "pending"
        APPROVED = "approved"
        REJECTED = "rejected"

    referrer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="referrals_made")
    referred = models.OneToOneField(User, on_delete=models.PROTECT, related_name="referred_by")
    status = models.CharField(max_length=10, choices=Status, default=Status.REGISTERED,
                              db_index=True)
    registered_at = models.DateTimeField(auto_now_add=True)
    qualified_at = models.DateTimeField(null=True, blank=True)
    signup_ip = models.GenericIPAddressField(null=True, blank=True)
    device_fingerprint = models.CharField(max_length=128, blank=True)
    fraud_flags = models.JSONField(default=dict, blank=True)
    review_status = models.CharField(max_length=10, choices=Review, default=Review.NONE,
                                     db_index=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~Q(referrer=F("referred")), name="referral_not_self"),
        ]
        indexes = [models.Index(fields=["referrer", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.referrer_id} → {self.referred_id}"


class ReferralSettings(SingletonModel):
    class Basis(models.TextChoices):
        PURCHASED_COINS = "purchased_coins", "Purchased coin quantity"
        TOTAL_COINS = "total_coins", "Purchased plus bonus coins"

    is_active = models.BooleanField(default=True, help_text="Campaign on/off")
    registration_bonus = models.PositiveBigIntegerField(
        default=100, help_text="Promotional coins to the referrer when the referred user verifies")
    commission_percent = models.DecimalField(max_digits=5, decimal_places=2, default=10)
    commission_basis = models.CharField(max_length=20, choices=Basis,
                                        default=Basis.PURCHASED_COINS)
    min_qualifying_purchase = models.PositiveBigIntegerField(
        default=0,
        help_text="Smallest purchase (in purchased coins) that earns commission; 0 = any")
    max_commission_per_purchase = models.PositiveBigIntegerField(null=True, blank=True)
    max_lifetime_commission_per_referral = models.PositiveBigIntegerField(null=True, blank=True)
    require_verification = models.BooleanField(
        default=True, help_text="Pay the registration bonus only after the referred user verifies")

    class Meta(SingletonModel.Meta):
        verbose_name = "referral settings"
        verbose_name_plural = "referral settings"
        constraints = [
            *SingletonModel.Meta.constraints,
            models.CheckConstraint(
                condition=Q(commission_percent__gte=0, commission_percent__lte=100),
                name="referral_commission_percent_range"),
        ]

    def __str__(self) -> str:
        return f"Referral settings ({self.commission_percent}%, bonus {self.registration_bonus})"


class ReferralReward(UUIDModel, CreatedModel):
    class Kind(models.TextChoices):
        REGISTRATION = "registration"
        COMMISSION = "commission"

    referral = models.ForeignKey(Referral, on_delete=models.PROTECT, related_name="rewards")
    kind = models.CharField(max_length=12, choices=Kind)
    payment = models.ForeignKey("coins.Payment", null=True, blank=True, on_delete=models.PROTECT,
                                related_name="referral_rewards")
    amount = models.BigIntegerField()
    basis_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    percent_applied = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    journal_transaction = models.OneToOneField("coins.JournalTransaction",
                                               on_delete=models.PROTECT,
                                               related_name="referral_reward")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="reward_amount_positive"),
            # each purchase pays commission once; each referral pays the signup bonus once
            models.UniqueConstraint(fields=["payment", "kind"], condition=Q(payment__isnull=False),
                                    name="reward_once_per_payment"),
            models.UniqueConstraint(fields=["referral"], condition=Q(kind="registration"),
                                    name="reward_registration_once"),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.amount}"
