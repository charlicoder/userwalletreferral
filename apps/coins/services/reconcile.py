"""Compare the cached wallet balances with the ledger, which is the source of truth."""

from django.db.models import Sum

from ..models import LedgerEntry, Wallet


def ledger_balances(user_id) -> dict[str, int]:
    """Net coins per category according to the ledger (credits minus debits)."""
    totals = {"purchased": 0, "promotional": 0, "winnings": 0}
    rows = (
        LedgerEntry.objects.filter(account__user_id=user_id)
        .values("account__category", "direction")
        .annotate(total=Sum("amount"))
    )
    for row in rows:
        sign = 1 if row["direction"] == "credit" else -1
        totals[row["account__category"]] += sign * row["total"]
    return totals


def check_wallet(wallet: Wallet) -> dict[str, tuple[int, int]]:
    """Returns {category: (cached, ledger)} for every category that disagrees."""
    expected = ledger_balances(wallet.user_id)
    return {
        cat: (getattr(wallet, f"{cat}_balance"), value)
        for cat, value in expected.items()
        if getattr(wallet, f"{cat}_balance") != value
    }
