from django.contrib import admin, messages

from apps.core.admin import ReadOnlyAdminMixin, SingletonAdmin

from .models import (
    CoinPackage,
    Game,
    GameCredential,
    GameTransaction,
    JournalTransaction,
    LedgerAccount,
    LedgerEntry,
    Payment,
    PaymentWebhookEvent,
    SpendingPolicy,
    Transfer,
    TransferSettings,
    Wallet,
)
from .services import games

# ---- wallet and ledger: the ledger is append-only, so these pages are view-only -------------


@admin.register(Wallet)
class WalletAdmin(admin.ModelAdmin):
    """Balances are derived from the ledger and cannot be edited here. Staff can freeze or
    unfreeze a wallet; credits and debits go through the ledger service (admin adjustment)."""

    list_display = ("user", "purchased_balance", "promotional_balance", "winnings_balance",
                    "total", "status", "updated_at")
    list_filter = ("status",)
    search_fields = ("user__email", "user__mobile", "user__id")
    raw_id_fields = ("user",)
    list_select_related = ("user",)
    show_full_result_count = False
    actions = ["freeze", "unfreeze"]
    readonly_fields = ("user", "purchased_balance", "promotional_balance", "winnings_balance",
                       "version", "created_at", "updated_at")
    fields = ("user", "status", "purchased_balance", "promotional_balance", "winnings_balance",
              "version", "created_at", "updated_at")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Total")
    def total(self, obj):
        return obj.total_balance

    @admin.action(description="Freeze selected wallets")
    def freeze(self, request, queryset):
        count = queryset.update(status=Wallet.Status.FROZEN)
        self.message_user(request, f"{count} wallet(s) frozen.", messages.SUCCESS)

    @admin.action(description="Unfreeze selected wallets")
    def unfreeze(self, request, queryset):
        count = queryset.update(status=Wallet.Status.ACTIVE)
        self.message_user(request, f"{count} wallet(s) unfrozen.", messages.SUCCESS)


@admin.register(LedgerAccount)
class LedgerAccountAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("code", "kind", "category", "user", "created_at")
    list_filter = ("kind", "category")
    search_fields = ("code", "user__email")
    raw_id_fields = ("user",)


class LedgerEntryInline(admin.TabularInline):
    model = LedgerEntry
    extra = 0
    can_delete = False
    raw_id_fields = ("account",)
    readonly_fields = ("account", "direction", "amount", "balance_after", "coin_category")

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(JournalTransaction)
class JournalTransactionAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("created_at", "kind", "user", "reference_type", "reference_id", "id")
    list_filter = ("kind",)
    search_fields = ("id", "user__email", "reference_id", "idempotency_key", "correlation_id")
    raw_id_fields = ("user", "reverses")
    date_hierarchy = "created_at"
    list_select_related = ("user",)
    inlines = [LedgerEntryInline]


@admin.register(LedgerEntry)
class LedgerEntryAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("id", "created_at", "account", "direction", "amount", "balance_after",
                    "transaction")
    list_filter = ("direction", "coin_category")
    search_fields = ("account__code", "transaction__id")
    raw_id_fields = ("transaction", "account")
    list_select_related = ("account",)


@admin.register(SpendingPolicy)
class SpendingPolicyAdmin(SingletonAdmin):
    pass


# ---- packages and payments -------------------------------------------------------------------


@admin.register(CoinPackage)
class CoinPackageAdmin(admin.ModelAdmin):
    list_display = ("name", "price_amount", "currency", "purchased_coins", "bonus_coins",
                    "is_active", "sort_order", "badge")
    list_editable = ("is_active", "sort_order")
    list_filter = ("is_active", "currency")
    search_fields = ("name",)
    fieldsets = (
        (None, {"fields": ("name", "badge", "is_active", "sort_order")}),
        ("Price", {"fields": ("price_amount", "currency")}),
        ("Coins", {"fields": ("purchased_coins", "bonus_coins")}),
        ("Availability", {"fields": ("countries", "valid_from", "valid_until")}),
    )


@admin.register(Payment)
class PaymentAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    actions = ["flag_disputed", "check_with_gateway"]

    list_display = ("created_at", "reference", "user", "gateway", "amount", "currency", "status")
    list_filter = ("gateway", "status", "currency")
    search_fields = ("reference", "gateway_payment_id", "user__email")
    raw_id_fields = ("user", "package", "journal_transaction")
    date_hierarchy = "created_at"
    list_select_related = ("user",)

    @admin.action(description="Flag as disputed (no coins are taken back)")
    def flag_disputed(self, request, queryset):
        count = queryset.filter(status=Payment.Status.SUCCEEDED).update(
            status=Payment.Status.DISPUTED)
        self.message_user(request, f"{count} payment(s) flagged for review.", messages.WARNING)

    @admin.action(description="Ask the gateway for the latest status")
    def check_with_gateway(self, request, queryset):
        from .services.payments import verify_with_gateway

        for payment in queryset.filter(status=Payment.Status.PENDING)[:50]:
            verify_with_gateway(payment)
        self.message_user(request, "Checked.", messages.SUCCESS)


@admin.register(PaymentWebhookEvent)
class PaymentWebhookEventAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("created_at", "gateway", "gateway_event_id", "processed_at")
    list_filter = ("gateway",)
    search_fields = ("gateway_event_id",)


# ---- games -----------------------------------------------------------------------------------


class GameCredentialInline(admin.TabularInline):
    model = GameCredential
    extra = 0
    fields = ("key_id", "status", "expires_at", "last_used_at")
    readonly_fields = ("last_used_at",)


@admin.register(Game)
class GameAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "status", "permissions", "created_at")
    list_filter = ("status",)
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}
    inlines = [GameCredentialInline]
    actions = ["issue_api_key", "rotate_api_key", "revoke_api_keys"]

    @admin.action(description="Issue a new API key (the secret is shown once)")
    def issue_api_key(self, request, queryset):
        for game in queryset:
            credential, secret = games.issue_key(game)
            self.message_user(
                request, f"{game.name}: key id {credential.key_id}  secret {secret}  "
                         "(copy it now; it cannot be shown again)", messages.WARNING)

    @admin.action(description="Rotate API key (old keys stop working after 24 hours)")
    def rotate_api_key(self, request, queryset):
        for game in queryset:
            credential, secret = games.rotate(game)
            self.message_user(
                request, f"{game.name}: new key id {credential.key_id}  secret {secret}  "
                         "(copy it now; old keys work for 24 more hours)", messages.WARNING)

    @admin.action(description="Revoke all API keys now")
    def revoke_api_keys(self, request, queryset):
        count = GameCredential.objects.filter(
            game__in=queryset, status=GameCredential.Status.ACTIVE
        ).update(status=GameCredential.Status.REVOKED)
        self.message_user(request, f"Revoked {count} key(s).", messages.SUCCESS)


@admin.register(GameCredential)
class GameCredentialAdmin(admin.ModelAdmin):
    """Secrets are never shown. Revoke a key by setting its status to revoked."""

    list_display = ("key_id", "game", "status", "expires_at", "last_used_at")
    list_filter = ("status", "game")
    search_fields = ("key_id", "game__slug")


@admin.register(GameTransaction)
class GameTransactionAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("created_at", "game", "type", "game_reference", "user", "amount", "status")
    list_filter = ("game", "type", "status")
    search_fields = ("game_reference", "idempotency_key", "user__email", "id")
    raw_id_fields = ("user", "original", "journal_transaction")
    date_hierarchy = "created_at"
    list_select_related = ("game", "user")


# ---- transfers -------------------------------------------------------------------------------


@admin.register(TransferSettings)
class TransferSettingsAdmin(SingletonAdmin):
    pass


@admin.register(Transfer)
class TransferAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("created_at", "sender", "recipient", "amount", "note")
    search_fields = ("sender__email", "recipient__email", "id", "idempotency_key")
    raw_id_fields = ("sender", "recipient", "journal_transaction")
    date_hierarchy = "created_at"
    list_select_related = ("sender", "recipient")
