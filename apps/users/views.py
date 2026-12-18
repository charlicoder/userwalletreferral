from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenRefreshView

from apps.core.exceptions import ConflictError

from . import security, services
from .models import User, VerificationAttempt
from .serializers import (
    AvatarSerializer,
    LoginSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
    ProfileUpdateSerializer,
    RefreshSerializer,
    RegisterSerializer,
    ResendOTPSerializer,
    SocialLoginSerializer,
    UserSerializer,
    VerifyOTPSerializer,
)

Purpose = VerificationAttempt.Purpose

TokensSerializer = inline_serializer("AuthTokens", {
    "access": serializers.CharField(), "refresh": serializers.CharField(),
    "user": UserSerializer(),
})
VerificationSentSerializer = inline_serializer("VerificationSent", {
    "user_id": serializers.UUIDField(),
    "verification": inline_serializer("VerificationInfo", {
        "channel": serializers.CharField(), "sent_to": serializers.CharField(),
        "expires_in": serializers.IntegerField()}),
})


class PublicView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"


class OTPThrottledView(PublicView):
    throttle_scope = "otp"


def _auth_response(user, code=status.HTTP_200_OK):
    return Response({**services.tokens_for(user), "user": UserSerializer(user).data}, status=code)


class RegisterView(OTPThrottledView):
    @extend_schema(tags=["Auth"], request=RegisterSerializer,
                   responses={201: VerificationSentSerializer},
                   summary="Register with an email address or a mobile number")
    def post(self, request):
        ser = RegisterSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        result = services.register(
            email=d.get("email"), mobile=d.get("mobile"), password=d["password"],
            referral_code=(d.get("referral_code") or "").strip().upper() or None,
            country=d.get("country", ""), ip=security.client_ip(request),
            fingerprint=request.headers.get("X-Device-Fingerprint", "")[:128],
        )
        return Response({"user_id": result["user"].pk, "verification": result["verification"]},
                        status=status.HTTP_201_CREATED)


class VerifyOTPView(PublicView):
    @extend_schema(tags=["Auth"], request=VerifyOTPSerializer, responses={200: TokensSerializer},
                   summary="Verify the code sent by SMS or email",
                   description="For `register` this activates the account and returns tokens.")
    def post(self, request):
        ser = VerifyOTPSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        user = services.verify(target=d["target"], code=d["code"], purpose=d["purpose"])
        return _auth_response(user)


class ResendOTPView(OTPThrottledView):
    @extend_schema(tags=["Auth"], request=ResendOTPSerializer, responses={202: None},
                   summary="Send a new verification code")
    def post(self, request):
        ser = ResendOTPSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        kind, target = services.parse_identifier(ser.validated_data["target"])
        purpose = ser.validated_data["purpose"]
        pending = VerificationAttempt.objects.filter(
            target=target, purpose=purpose).order_by("-created_at").first()
        # Same answer whether or not the target exists, so accounts cannot be enumerated.
        if pending and pending.user_id:
            services.start_verification(user=pending.user, kind=kind, target=target,
                                        purpose=purpose)
        return Response(status=status.HTTP_202_ACCEPTED)


class LoginView(PublicView):
    @extend_schema(tags=["Auth"], request=LoginSerializer, responses={200: TokensSerializer},
                   summary="Log in with email or mobile number and password")
    def post(self, request):
        ser = LoginSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        user = services.login(**ser.validated_data)
        return _auth_response(user)


class SocialLoginView(PublicView):
    @extend_schema(tags=["Auth"], request=SocialLoginSerializer, responses={200: TokensSerializer},
                   summary="Sign in with Google or Facebook",
                   description="The token is verified with the provider on the server.")
    def post(self, request):
        ser = SocialLoginSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        user = services.social_login(
            provider=d["provider"], token=d["token"],
            referral_code=(d.get("referral_code") or "").strip().upper() or None,
            ip=security.client_ip(request),
            fingerprint=request.headers.get("X-Device-Fingerprint", "")[:128])
        return _auth_response(user)


class RefreshView(TokenRefreshView):
    """Exchange a refresh token for a new access token; the refresh token is rotated."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(tags=["Auth"], summary="Refresh the access token",
                   responses=inline_serializer("RefreshResult", {
                       "access": serializers.CharField(), "refresh": serializers.CharField()}))
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)


class LogoutView(APIView):
    @extend_schema(tags=["Auth"], request=RefreshSerializer, responses={204: None},
                   summary="Log out (revokes the refresh token)")
    def post(self, request):
        ser = RefreshSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.logout(ser.validated_data["refresh"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class PasswordResetView(OTPThrottledView):
    @extend_schema(tags=["Auth"], request=PasswordResetRequestSerializer, responses={202: None},
                   summary="Request a password reset code",
                   description="Always answers 202, whether or not the account exists.")
    def post(self, request):
        ser = PasswordResetRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.request_password_reset(ser.validated_data["identifier"])
        return Response(status=status.HTTP_202_ACCEPTED)


class PasswordResetConfirmView(PublicView):
    @extend_schema(tags=["Auth"], request=PasswordResetConfirmSerializer, responses={204: None},
                   summary="Set a new password with the reset code",
                   description="All existing sessions of the account are revoked.")
    def post(self, request):
        ser = PasswordResetConfirmSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.confirm_password_reset(**ser.validated_data)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProfileView(APIView):
    @extend_schema(tags=["Profile"], responses=UserSerializer, summary="Get my account and profile")
    def get(self, request):
        return Response(UserSerializer(request.user).data)


class ProfileUpdateView(APIView):
    @extend_schema(
        tags=["Profile"], request=ProfileUpdateSerializer,
        responses=inline_serializer("ProfileUpdated", {
            "user": UserSerializer(),
            "pending_verification": serializers.ListField(child=serializers.CharField())}),
        summary="Update my profile",
        description="A new `email` or `mobile` is only applied after the code sent to it "
                    "is confirmed through `auth/verify-otp/` with purpose `change_contact`.")
    def patch(self, request):
        ser = ProfileUpdateSerializer(request.user.profile, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        data = dict(ser.validated_data)
        new_email, new_mobile = data.pop("email", None), data.pop("mobile", None)
        for key, value in data.items():
            setattr(request.user.profile, key, value)
        request.user.profile.save()

        pending = []
        for kind, value in (("email", new_email and new_email.lower()), ("mobile", new_mobile)):
            current = getattr(request.user, kind)
            if not value or (current is not None and str(current) == str(value)):
                continue
            if User.objects.exclude(pk=request.user.pk).filter(**{kind: value}).exists():
                raise ConflictError("That address is already in use.", code="account_exists")
            services.start_verification(user=request.user, kind=kind, target=value,
                                        purpose=Purpose.CHANGE_CONTACT)
            pending.append(kind)
        request.user.refresh_from_db()
        return Response({"user": UserSerializer(request.user).data,
                         "pending_verification": pending})

    put = patch


class AvatarView(APIView):
    @extend_schema(tags=["Profile"], request={"multipart/form-data": AvatarSerializer},
                   responses={200: UserSerializer}, summary="Upload my avatar",
                   description="JPEG, PNG or WebP, up to 2 MB. Stored in S3 in production.")
    def post(self, request):
        ser = AvatarSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        profile = request.user.profile
        old = profile.avatar.name if profile.avatar else None
        profile.avatar.save(ser.validated_data["avatar"].name, ser.validated_data["avatar"])
        if old:
            profile.avatar.storage.delete(old)
        return Response(UserSerializer(request.user).data)


