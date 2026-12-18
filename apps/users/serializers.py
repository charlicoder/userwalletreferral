import io
import uuid

from django.contrib.auth.password_validation import validate_password
from django.core.files.base import ContentFile
from PIL import Image, UnidentifiedImageError
from rest_framework import serializers

from .models import Profile, User, VerificationAttempt
from .services import parse_identifier

AVATAR_MAX_BYTES = 2 * 1024 * 1024
AVATAR_MAX_SIDE = 4000
AVATAR_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}


class RegisterSerializer(serializers.Serializer):
    email = serializers.EmailField(required=False)
    mobile = serializers.CharField(
        required=False, help_text="With country code, e.g. +8801712345678")
    password = serializers.CharField(write_only=True, style={"input_type": "password"})
    referral_code = serializers.CharField(required=False, allow_blank=True, max_length=16)
    country = serializers.CharField(required=False, allow_blank=True, max_length=2)

    def validate(self, attrs):
        if bool(attrs.get("email")) == bool(attrs.get("mobile")):
            raise serializers.ValidationError("Provide either an email address or a mobile number.")
        if attrs.get("mobile"):
            kind, attrs["mobile"] = parse_identifier(attrs["mobile"])
            if kind != "mobile":
                raise serializers.ValidationError({"mobile": "Not a mobile number."})
        validate_password(attrs["password"])
        return attrs


class VerifyOTPSerializer(serializers.Serializer):
    target = serializers.CharField(
        help_text="The email address or mobile number the code was sent to")
    code = serializers.CharField(max_length=10)
    purpose = serializers.ChoiceField(
        choices=[VerificationAttempt.Purpose.REGISTER, VerificationAttempt.Purpose.CHANGE_CONTACT],
        default=VerificationAttempt.Purpose.REGISTER)


class ResendOTPSerializer(serializers.Serializer):
    target = serializers.CharField()
    purpose = serializers.ChoiceField(
        choices=[VerificationAttempt.Purpose.REGISTER, VerificationAttempt.Purpose.CHANGE_CONTACT],
        default=VerificationAttempt.Purpose.REGISTER)


class LoginSerializer(serializers.Serializer):
    identifier = serializers.CharField(help_text="Email address or mobile number")
    password = serializers.CharField(write_only=True, style={"input_type": "password"})


class SocialLoginSerializer(serializers.Serializer):
    provider = serializers.ChoiceField(choices=["google", "facebook"])
    token = serializers.CharField(
        help_text="Google: the ID token. Facebook: the user access token.")
    referral_code = serializers.CharField(required=False, allow_blank=True, max_length=16)


class RefreshSerializer(serializers.Serializer):
    refresh = serializers.CharField()


class PasswordResetRequestSerializer(serializers.Serializer):
    identifier = serializers.CharField()


class PasswordResetConfirmSerializer(serializers.Serializer):
    identifier = serializers.CharField()
    code = serializers.CharField(max_length=10)
    new_password = serializers.CharField(write_only=True, style={"input_type": "password"})

    def validate_new_password(self, value):
        validate_password(value)
        return value


class ProfileSerializer(serializers.ModelSerializer):
    avatar_url = serializers.SerializerMethodField()

    class Meta:
        model = Profile
        fields = ["first_name", "last_name", "date_of_birth", "gender", "country",
                  "whatsapp_number", "telegram_handle", "avatar_url"]
        read_only_fields = ["avatar_url"]

    def get_avatar_url(self, obj) -> str | None:
        return obj.avatar.url if obj.avatar else None

    def validate_country(self, value):
        return value.upper()

    def validate_whatsapp_number(self, value):
        return value or ""


class UserSerializer(serializers.ModelSerializer):
    profile = ProfileSerializer(read_only=True)
    mobile = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["id", "email", "mobile", "is_email_verified", "is_mobile_verified",
                  "date_joined", "profile"]
        read_only_fields = fields

    def get_mobile(self, obj) -> str | None:
        return str(obj.mobile) if obj.mobile else None


class ProfileUpdateSerializer(ProfileSerializer):
    """Profile fields plus optional new email / mobile, which are verified before they apply."""

    email = serializers.EmailField(required=False)
    mobile = serializers.CharField(required=False)

    class Meta(ProfileSerializer.Meta):
        fields = ProfileSerializer.Meta.fields + ["email", "mobile"]

    def validate_mobile(self, value):
        kind, number = parse_identifier(value)
        if kind != "mobile":
            raise serializers.ValidationError("Not a mobile number.")
        return number


class AvatarSerializer(serializers.Serializer):
    avatar = serializers.ImageField()

    def validate_avatar(self, upload):
        if upload.size > AVATAR_MAX_BYTES:
            raise serializers.ValidationError("The image must be 2 MB or smaller.")
        try:
            image = Image.open(upload)
            image.load()
        except (UnidentifiedImageError, OSError) as exc:
            raise serializers.ValidationError("That file is not a valid image.") from exc
        if image.format not in AVATAR_FORMATS:
            raise serializers.ValidationError("Use a JPEG, PNG or WebP image.")
        if max(image.size) > AVATAR_MAX_SIDE:
            raise serializers.ValidationError("The image is too large (max 4000 px).")
        # Re-encode so metadata and any embedded payload are dropped.
        clean = io.BytesIO()
        fmt = image.format
        image.convert("RGBA" if fmt != "JPEG" else "RGB").save(clean, fmt)
        return ContentFile(clean.getvalue(), name=f"{uuid.uuid4().hex}.{AVATAR_FORMATS[fmt]}")
