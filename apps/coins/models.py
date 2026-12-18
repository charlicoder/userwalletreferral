
from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q

from apps.core.models import CreatedModel, SingletonModel, TimeStampedModel, UUIDModel

User = settings.AUTH_USER_MODEL


class Category(models.TextChoices):
    PURCHASED = "purchased"
    PROMOTIONAL = "promotional"
    WINNINGS = "winnings"


# ---------------------------------------------------------------- wallet & ledger


class Wallet(TimeStampedModel):
    """One per user. Balances are a cache of the ledger; this row is the lock target."""

    class Status(models.TextChoices):
        ACTIVE = "active"
        FROZEN = "frozen"

    user = models.OneToOneField(User, primary_key=True, on_delete=models.PROTECT,
                                related_name="wallet")
    purchased_balance = models.BigIntegerField(default=0)
    promotional_balance = models.BigIntegerField(default=0)
    winnings_balance = models.BigIntegerField(default=0)
    status = models.CharField(max_length=8, choices=Status, default=Status.ACTIVE, db_index=True)
    version = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(purchased_balance__gte=0),
                                   name="wallet_purchased_non_negative"),
            models.CheckConstraint(condition=Q(promotional_balance__gte=0),
                                   name="wallet_promotional_non_negative"),
            models.CheckConstraint(condition=Q(winnings_balance__gte=0),
                                   name="wallet_winnings_non_negative"),
        ]

    @property
    def total_balance(self) -> int:
        return self.purchased_balance + self.promotional_balance + self.winnings_balance

    def __str__(self) -> str:
        return f"Wallet of {self.user} ({self.total_balance})"


class LedgerAccount(CreatedModel):
    """A user's per-category account, or a system account (payments, promos, game pools)."""

    class Kind(models.TextChoices):
        USER = "user"
        SYSTEM = "system"

    code = models.CharField(max_length=120, unique=True)
    kind = models.CharField(max_length=6, choices=Kind)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                             related_name="ledger_accounts")
    category = models.CharField(max_length=12, choices=Category, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(Q(kind="user", user__isnull=False) & ~Q(category=""))
                | Q(kind="system", user__isnull=True),
                name="ledger_account_kind_consistent",
            ),
            models.UniqueConstraint(fields=["user", "category"], condition=Q(kind="user"),
                                    name="ledger_account_one_per_user_category"),
        ]

    def __str__(self) -> str:
        return self.code


class JournalTransaction(UUIDModel, CreatedModel):
    """Append-only. One per business operation; its entries must balance."""

    class Kind(models.TextChoices):
        PURCHASE = "purchase"
        PACKAGE_BONUS = "package_bonus"
        WELCOME_BONUS = "welcome_bonus"
        REFERRAL_BONUS = "referral_bonus"
        REFERRAL_COMMISSION = "referral_commission"
        CAMPAIGN = "campaign"
        ADMIN_CREDIT = "admin_credit"
        ADMIN_DEBIT = "admin_debit"
        GAME_DEBIT = "game_debit"
        GAME_CREDIT = "game_credit"
        GAME_REVERSAL = "game_reversal"
        TRANSFER = "transfer"

    kind = models.CharField(max_length=24, choices=Kind, db_index=True)
    status = models.CharField(max_length=8, default="posted", editable=False)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                             related_name="journal_transactions")
    reference_type = models.CharField(max_length=30, blank=True)
    reference_id = models.CharField(max_length=64, blank=True, db_index=True)
    idempotency_scope = models.CharField(max_length=64)
    idempotency_key = models.CharField(max_length=128)
    request_hash = models.CharField(max_length=64, blank=True)
    correlation_id = models.CharField(max_length=64, blank=True, db_index=True)
    reverses = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="reversed_by")
    description = models.CharField(max_length=255, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["idempotency_scope", "idempotency_key"],
                                    name="journal_idempotency_uniq"),
        ]
        indexes = [models.Index(fields=["user", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.kind} {self.id}"


class LedgerEntry(CreatedModel):
    class Direction(models.TextChoices):
        DEBIT = "debit"
        CREDIT = "credit"

    transaction = models.ForeignKey(JournalTransaction, on_delete=models.PROTECT,
                                    related_name="entries")
    account = models.ForeignKey(LedgerAccount, on_delete=models.PROTECT, related_name="entries")
    direction = models.CharField(max_length=6, choices=Direction)
    amount = models.BigIntegerField()
    balance_after = models.BigIntegerField(null=True, blank=True)
    coin_category = models.CharField(max_length=12, choices=Category, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="ledger_entry_amount_positive"),
        ]
        indexes = [models.Index(fields=["account", "id"])]

    def __str__(self) -> str:
        return f"{self.direction} {self.amount} {self.account_id}"


def default_spending_order() -> list[str]:
    return ["promotional", "winnings", "purchased"]


class SpendingPolicy(SingletonModel):
    """Wallet-wide rules edited in the admin. All coins are equal to the player: the order
    only decides which category a debit is recorded against."""

    order = models.JSONField(default=default_spending_order,
                             help_text='Ordered list, e.g. ["promotional","winnings","purchased"]')
    welcome_bonus = models.PositiveBigIntegerField(
        default=300, help_text="Promotional coins credited when a wallet is created")

    class Meta(SingletonModel.Meta):
        verbose_name = "wallet settings"
        verbose_name_plural = "wallet settings"

    def clean(self):
        if sorted(self.order or []) != sorted(c.value for c in Category):
            raise ValidationError({"order": "Must list each of purchased, promotional and "
                                            "winnings exactly once."})

    def __str__(self) -> str:
        return " → ".join(self.order)


# ---------------------------------------------------------------- packages & payments


class CoinPackage(UUIDModel, TimeStampedModel):
    name = models.CharField(max_length=80)
    price_amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="USD")
    purchased_coins = models.PositiveBigIntegerField()
    bonus_coins = models.PositiveBigIntegerField(default=0,
                                                 help_text="Credited as promotional coins")
    countries = ArrayField(models.CharField(max_length=2), blank=True, default=list,
                           help_text="ISO country codes. Empty means available everywhere.")
    is_active = models.BooleanField(default=True, db_index=True)
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    badge = models.CharField(max_length=40, blank=True, help_text="e.g. 'Best value'")

    class Meta:
        ordering = ["sort_order", "price_amount"]
        constraints = [
            models.CheckConstraint(condition=Q(price_amount__gt=0), name="package_price_positive"),
            models.CheckConstraint(condition=Q(purchased_coins__gt=0),
                                   name="package_coins_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.price_amount} {self.currency})"


class Payment(UUIDModel, TimeStampedModel):
    class Gateway(models.TextChoices):
        STRIPE = "stripe"
        BKASH = "bkash", "bKash"

    class Status(models.TextChoices):
        INITIATED = "initiated"
        PENDING = "pending"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        CANCELLED = "cancelled"
        DISPUTED = "disputed"

    reference = models.CharField(max_length=40, unique=True)
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="payments")
    package = models.ForeignKey(CoinPackage, null=True, on_delete=models.PROTECT,
                                related_name="payments")
    # Snapshot, so later package edits never change what this payment bought.
    purchased_coins = models.PositiveBigIntegerField()
    bonus_coins = models.PositiveBigIntegerField(default=0)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3)
    gateway = models.CharField(max_length=10, choices=Gateway)
    gateway_payment_id = models.CharField(max_length=128, blank=True)
    status = models.CharField(max_length=10, choices=Status, default=Status.INITIATED,
                              db_index=True)
    journal_transaction = models.OneToOneField(JournalTransaction, null=True, blank=True,
                                               on_delete=models.PROTECT, related_name="payment")
    raw_last_event = models.JSONField(default=dict, blank=True)
    succeeded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["gateway", "gateway_payment_id"],
                                    condition=~Q(gateway_payment_id=""),
                                    name="payment_gateway_id_uniq"),
        ]
        indexes = [models.Index(fields=["user", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.reference} {self.status}"


class PaymentWebhookEvent(CreatedModel):
    """Raw inbound webhooks, deduplicated before any work is done."""

    gateway = models.CharField(max_length=10, choices=Payment.Gateway)
    gateway_event_id = models.CharField(max_length=128)
    payload = models.JSONField()
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["gateway", "gateway_event_id"],
                                    name="webhook_event_uniq"),
        ]

    def __str__(self) -> str:
        return f"{self.gateway}:{self.gateway_event_id}"


# ---------------------------------------------------------------- games


class Game(UUIDModel, TimeStampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active"
        SUSPENDED = "suspended"

    class Permission(models.TextChoices):
        BALANCE = "balance"
        DEDUCT = "deduct"
        CREDIT = "credit"
        REVERSE = "reverse"
        PROMO_CREDIT = "promo_credit", "Credit promotional coins"

    slug = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=80)
    status = models.CharField(max_length=10, choices=Status, default=Status.ACTIVE)
    permissions = ArrayField(models.CharField(max_length=20, choices=Permission),
                             default=list, blank=True)
    config = models.JSONField(default=dict, blank=True)
    pool_account = models.OneToOneField(LedgerAccount, null=True, blank=True, editable=False,
                                        on_delete=models.PROTECT, related_name="game")

    def __str__(self) -> str:
        return self.name


class GameCredential(CreatedModel):
    """Per-game API keys. Two active keys may exist during rotation."""

    class Status(models.TextChoices):
        ACTIVE = "active"
        REVOKED = "revoked"

    game = models.ForeignKey(Game, on_delete=models.CASCADE, related_name="credentials")
    key_id = models.CharField(max_length=40, unique=True)
    secret_encrypted = models.TextField(blank=True, editable=False)
    status = models.CharField(max_length=8, choices=Status, default=Status.ACTIVE)
    expires_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True, editable=False)

    def __str__(self) -> str:
        return f"{self.game.slug}:{self.key_id} ({self.status})"


class GameTransaction(UUIDModel, TimeStampedModel):
    class Type(models.TextChoices):
        DEDUCT = "deduct"
        CREDIT = "credit"
        REVERSE = "reverse"

    class Status(models.TextChoices):
        COMPLETED = "completed"
        REVERSED = "reversed"

    game = models.ForeignKey(Game, on_delete=models.PROTECT, related_name="transactions")
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="game_transactions")
    game_reference = models.CharField(max_length=100)
    type = models.CharField(max_length=8, choices=Type)
    amount = models.BigIntegerField()
    breakdown = models.JSONField(default=dict)
    balance_before = models.BigIntegerField()
    balance_after = models.BigIntegerField()
    status = models.CharField(max_length=10, choices=Status, default=Status.COMPLETED)
    original = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="reversals")
    journal_transaction = models.OneToOneField(JournalTransaction, on_delete=models.PROTECT,
                                               related_name="game_transaction")
    idempotency_key = models.CharField(max_length=128)
    correlation_id = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["game", "type", "game_reference"],
                                    name="game_tx_reference_uniq"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="game_tx_amount_positive"),
        ]
        indexes = [models.Index(fields=["game", "-created_at"]),
                   models.Index(fields=["user", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.game_id}:{self.type}:{self.game_reference}"


# ---------------------------------------------------------------- transfers


class TransferSettings(SingletonModel):
    enabled = models.BooleanField(default=True)
    min_amount = models.PositiveBigIntegerField(default=10, help_text="Smallest transfer, in coins")
    max_amount = models.PositiveBigIntegerField(null=True, blank=True,
                                                help_text="Largest single transfer (optional)")
    daily_limit = models.PositiveBigIntegerField(null=True, blank=True,
                                                 help_text="Max coins a user can send per day")
    daily_count_limit = models.PositiveIntegerField(null=True, blank=True,
                                                    help_text="Max transfers per user per day")

    class Meta(SingletonModel.Meta):
        verbose_name = "transfer settings"
        verbose_name_plural = "transfer settings"

    def clean(self):
        if self.max_amount is not None and self.max_amount < self.min_amount:
            raise ValidationError({"max_amount": "Must be at least the minimum amount."})

    def __str__(self) -> str:
        return f"Transfers (min {self.min_amount})"


class Transfer(UUIDModel, CreatedModel):
    sender = models.ForeignKey(User, on_delete=models.PROTECT, related_name="sent_transfers")
    recipient = models.ForeignKey(User, on_delete=models.PROTECT, related_name="received_transfers")
    amount = models.BigIntegerField()
    breakdown = models.JSONField(default=dict)
    journal_transaction = models.OneToOneField(JournalTransaction, on_delete=models.PROTECT,
                                               related_name="transfer")
    idempotency_key = models.CharField(max_length=128)
    note = models.CharField(max_length=140, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~Q(sender=F("recipient")), name="transfer_not_self"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="transfer_amount_positive"),
            models.UniqueConstraint(fields=["sender", "idempotency_key"],
                                    name="transfer_idempotency_uniq"),
        ]
        indexes = [models.Index(fields=["sender", "-created_at"]),
                   models.Index(fields=["recipient", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.sender_id} → {self.recipient_id}: {self.amount}"


