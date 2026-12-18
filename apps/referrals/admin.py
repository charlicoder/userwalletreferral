from django.contrib import admin, messages

from apps.core.admin import ReadOnlyAdminMixin, SingletonAdmin

from . import services
from .models import Referral, ReferralCode, ReferralReward, ReferralSettings


@admin.register(ReferralSettings)
class ReferralSettingsAdmin(SingletonAdmin):
    fieldsets = (
        ("Campaign", {"fields": ("is_active", "require_verification")}),
        ("Registration bonus", {"fields": ("registration_bonus",)}),
        ("Purchase commission", {"fields": (
            "commission_percent", "commission_basis", "min_qualifying_purchase",
            "max_commission_per_purchase", "max_lifetime_commission_per_referral")}),
    )


@admin.register(ReferralCode)
class ReferralCodeAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("code", "user", "created_at")
    search_fields = ("code", "user__email", "user__mobile")
    raw_id_fields = ("user",)


@admin.register(Referral)
class ReferralAdmin(admin.ModelAdmin):
    """Everything is read-only except the fraud review decision."""

    list_display = ("created_at", "referrer", "referred", "status", "review_status")
    list_filter = ("status", "review_status")
    search_fields = ("referrer__email", "referred__email", "signup_ip", "device_fingerprint")
    raw_id_fields = ("referrer", "referred")
    list_select_related = ("referrer", "referred")
    show_full_result_count = False
    actions = ["approve_and_reward", "reject"]

    @admin.action(description="Approve and pay the signup bonus")
    def approve_and_reward(self, request, queryset):
        paid = 0
        for referral in queryset.select_related("referrer", "referred"):
            referral.review_status = Referral.Review.APPROVED
            referral.save(update_fields=["review_status", "updated_at"])
            paid += bool(services.reward_registration(referral))
        self.message_user(request, f"Approved {queryset.count()}, paid {paid}.", messages.SUCCESS)

    @admin.action(description="Reject (no bonus)")
    def reject(self, request, queryset):
        count = queryset.update(review_status=Referral.Review.REJECTED)
        self.message_user(request, f"Rejected {count}.", messages.SUCCESS)

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields if f.name != "review_status"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ReferralReward)
class ReferralRewardAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("created_at", "kind", "referral", "amount", "percent_applied", "payment")
    list_filter = ("kind",)
    search_fields = ("referral__referrer__email", "payment__reference")
    raw_id_fields = ("referral", "payment", "journal_transaction")
    date_hierarchy = "created_at"
