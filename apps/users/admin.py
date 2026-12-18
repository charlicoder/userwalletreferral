from django.contrib import admin, messages
from django.contrib.auth import forms as auth_forms
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from apps.core.admin import ReadOnlyAdminMixin

from .models import Profile, User, VerificationAttempt


class UserCreationForm(auth_forms.AdminUserCreationForm):
    class Meta:
        model = User
        fields = ("email", "mobile")


class UserChangeForm(auth_forms.UserChangeForm):
    class Meta(auth_forms.UserChangeForm.Meta):
        model = User
        fields = "__all__"


class ProfileInline(admin.StackedInline):
    model = Profile
    can_delete = False
    raw_id_fields = ()
    extra = 0


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    form = UserChangeForm
    add_form = UserCreationForm
    inlines = [ProfileInline]
    ordering = ("-date_joined",)
    list_display = ("email", "mobile", "is_active", "is_email_verified", "is_mobile_verified",
                    "is_staff", "date_joined")
    list_filter = ("is_active", "is_email_verified", "is_mobile_verified", "is_staff",
                   "is_superuser")
    search_fields = ("email", "mobile", "id", "profile__first_name", "profile__last_name")
    show_full_result_count = False
    readonly_fields = ("last_login", "date_joined")
    fieldsets = (
        (None, {"fields": ("email", "mobile", "password")}),
        ("Account", {"fields": ("is_active", "is_email_verified", "is_mobile_verified")}),
        ("Permissions", {"fields": ("is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (None, {
            "classes": ("wide",),
            "fields": ("email", "mobile", "usable_password", "password1", "password2"),
        }),
    )
    actions = ["activate_users", "deactivate_users"]

    @admin.action(description="Activate selected accounts")
    def activate_users(self, request, queryset):
        count = queryset.update(is_active=True)
        self.message_user(request, f"{count} account(s) activated.", messages.SUCCESS)

    @admin.action(description="Deactivate selected accounts")
    def deactivate_users(self, request, queryset):
        count = queryset.exclude(pk=request.user.pk).update(is_active=False)
        self.message_user(request, f"{count} account(s) deactivated.", messages.SUCCESS)


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "first_name", "last_name", "country", "gender", "updated_at")
    list_filter = ("country", "gender")
    search_fields = ("user__email", "user__mobile", "first_name", "last_name", "telegram_handle")
    raw_id_fields = ("user",)
    list_select_related = ("user",)
    show_full_result_count = False


@admin.register(VerificationAttempt)
class VerificationAttemptAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("created_at", "target", "channel", "purpose", "attempts", "status")
    list_filter = ("channel", "purpose", "status")
    search_fields = ("target", "user__email")
    raw_id_fields = ("user",)
    date_hierarchy = "created_at"
