from django.contrib import admin, messages
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone

from .models import OutboxEvent, ProcessedEvent


class ReadOnlyAdminMixin:
    """For append-only data (ledger, payments, game transactions): view and search only."""

    show_full_result_count = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class SingletonAdmin(admin.ModelAdmin):
    """Settings with a single row: the list page jumps straight to the edit form."""

    def has_add_permission(self, request):
        return False  # the row is created on first visit

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        obj = self.model.load()
        opts = self.model._meta
        return HttpResponseRedirect(
            reverse(f"admin:{opts.app_label}_{opts.model_name}_change", args=[obj.pk])
        )


@admin.register(OutboxEvent)
class OutboxEventAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("created_at", "event_type", "queue", "status", "attempts", "published_at")
    list_filter = ("status", "queue", "event_type")
    search_fields = ("id", "aggregate_id", "correlation_id", "idempotency_key")
    date_hierarchy = "created_at"
    actions = ["retry_selected"]

    @admin.action(description="Retry selected events (set back to pending)")
    def retry_selected(self, request, queryset):
        count = queryset.exclude(status=OutboxEvent.Status.PUBLISHED).update(
            status=OutboxEvent.Status.PENDING, attempts=0, next_attempt_at=timezone.now()
        )
        self.message_user(request, f"{count} event(s) queued for publishing.", messages.SUCCESS)

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ProcessedEvent)
class ProcessedEventAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("created_at", "consumer", "event_id")
    list_filter = ("consumer",)
    search_fields = ("event_id",)
