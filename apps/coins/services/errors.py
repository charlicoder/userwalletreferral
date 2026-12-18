from rest_framework import status

from apps.core.exceptions import ConflictError, DomainError


class InsufficientBalance(DomainError):
    default_code = "insufficient_balance"
    default_detail = "Not enough coins."


class WalletNotFound(DomainError):
    status_code = status.HTTP_404_NOT_FOUND
    default_code = "wallet_not_found"
    default_detail = "Wallet not found."


class WalletFrozen(DomainError):
    status_code = status.HTTP_403_FORBIDDEN
    default_code = "wallet_frozen"
    default_detail = "This wallet is frozen."


class IdempotencyConflict(ConflictError):
    default_code = "idempotency_conflict"
    default_detail = "This idempotency key was already used with a different request."


class DuplicateReference(ConflictError):
    default_code = "duplicate_reference"
    default_detail = "This reference was already used."


class AlreadyReversed(ConflictError):
    default_code = "already_reversed"
    default_detail = "This transaction was already reversed."


class TransferError(DomainError):
    default_code = "transfer_error"
