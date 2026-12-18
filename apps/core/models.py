import uuid

from django.db import models
from django.db.models import Q
from django.utils import timezone


class CreatedModel(models.Model):
    """For append-only tables: no updated_at, since rows never change."""

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        abstract = True


class TimeStampedModel(CreatedModel):
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class UUIDModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class SingletonModel(TimeStampedModel):
    """Admin-edited settings: exactly one row, always pk=1."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="%(app_label)s_%(class)s_singleton"),
        ]

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class OutboxEvent(CreatedModel):
    """Transactional outbox: written in the same DB transaction as the business change."""

    class Status(models.TextChoices):
        PENDING = "pending"
        PUBLISHED = "published"
        FAILED = "failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)  # = event_id
    event_type = models.CharField(max_length=100, db_index=True)
    event_version = models.CharField(max_length=10, default="1.0")
    queue = models.CharField(max_length=30)
    aggregate_id = models.CharField(max_length=64)
    payload = models.JSONField()
    correlation_id = models.CharField(max_length=64, blank=True)
    idempotency_key = models.CharField(max_length=128, blank=True)
    status = models.CharField(max_length=10, choices=Status, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    published_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["next_attempt_at"],
                condition=Q(status="pending"),
                name="outbox_pending_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.event_type} [{self.status}]"


class ProcessedEvent(CreatedModel):
    """Consumer-side dedupe: one row per (consumer, event)."""

    consumer = models.CharField(max_length=60)
    event_id = models.UUIDField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["consumer", "event_id"], name="processed_event_uniq"),
        ]

    def __str__(self) -> str:
        return f"{self.consumer}:{self.event_id}"
