"""Other apps react to these instead of `users` importing them (wallets, referrals)."""

from django.dispatch import Signal

# user, referral_code (str|None), ip (str|None), fingerprint (str)
user_registered = Signal()
# user, channel ("email" | "mobile" | "social")
user_verified = Signal()
