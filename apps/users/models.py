import uuid

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.db.models import Q
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from phonenumber_field.modelfields import PhoneNumberField

from apps.core.models import CreatedModel, TimeStampedModel


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create(self, email, mobile, password, **extra):
        if not email and not mobile:
            raise ValueError("A user needs an email address or a mobile number.")
        email = self.normalize_email(email).lower() if email else None
        user = self.model(email=email, mobile=mobile or None, **extra)
        user.set_password(password)  # password=None stores an unusable password (social login)
        user.save(using=self._db)
        return user

    def create_user(self, email=None, mobile=None, password=None, **extra):
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create(email, mobile, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        extra.update(is_staff=True, is_superuser=True, is_active=True, is_email_verified=True)
        return self._create(email, None, password, **extra)


class User(AbstractBaseUser, PermissionsMixin):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True, null=True, blank=True)
    mobile = PhoneNumberField(unique=True, null=True, blank=True)
    is_active = models.BooleanField(
        default=False, db_index=True,
        help_text="Off until the user verifies; staff can switch it off to deactivate an account.")
    is_email_verified = models.BooleanField(default=False)
    is_mobile_verified = models.BooleanField(default=False)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(default=timezone.now, db_index=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: list[str] = []

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(email__isnull=False) | Q(mobile__isnull=False),
                name="user_has_email_or_mobile",
            ),
        ]

    def save(self, *args, **kwargs):
        # Blank form values must be NULL so the unique constraints ignore them.
        self.email = self.email.lower() if self.email else None
        self.mobile = self.mobile or None
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return self.email or str(self.mobile)


class Profile(TimeStampedModel):
    class Gender(models.TextChoices):
        MALE = "male"
        FEMALE = "female"
        OTHER = "other"
        UNDISCLOSED = "undisclosed", "Prefer not to say"

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    first_name = models.CharField(max_length=80, blank=True)
    last_name = models.CharField(max_length=80, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=12, choices=Gender, blank=True)
    country = models.CharField(max_length=2, blank=True, help_text="ISO 3166-1 alpha-2, e.g. BD")
    whatsapp_number = PhoneNumberField(blank=True)
    telegram_handle = models.CharField(max_length=64, blank=True)
    avatar = models.ImageField(upload_to="avatars/%Y/%m/", blank=True)

    def __str__(self) -> str:
        return f"Profile of {self.user}"


class VerificationAttempt(CreatedModel):
    """Tracks OTP / email-code attempts. SMS codes are generated and checked by Twilio Verify."""

    class Channel(models.TextChoices):
        SMS = "sms"
        EMAIL = "email"

    class Purpose(models.TextChoices):
        REGISTER = "register"
        LOGIN = "login"
        PASSWORD_RESET = "password_reset"
        CHANGE_CONTACT = "change_contact"

    class Status(models.TextChoices):
        PENDING = "pending"
        VERIFIED = "verified"
        EXPIRED = "expired"
        LOCKED = "locked", "Locked (too many attempts)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, null=True, blank=True, related_name="verifications"
    )
    channel = models.CharField(max_length=5, choices=Channel)
    target = models.CharField(max_length=254, help_text="Email address or E.164 mobile number")
    purpose = models.CharField(max_length=20, choices=Purpose)
    code_hash = models.CharField(max_length=128, blank=True, help_text="Email codes only")
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    expires_at = models.DateTimeField()
    status = models.CharField(max_length=8, choices=Status, default=Status.PENDING)

    class Meta:
        indexes = [models.Index(fields=["target", "purpose", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.purpose} via {self.channel} to {self.target}"


@receiver(post_save, sender=User)
def create_profile(sender, instance, created, **kwargs):
    """Every user has a profile, however the account was created (API, social, admin)."""
    if created:
        Profile.objects.get_or_create(user=instance)
