"""Errors the write layer raises. `code` is stable and safe to show; messages never include secrets."""


class WriteError(Exception):
    code = "error"
    retryable = False


class ValidationError(WriteError):
    code = "invalid"


class AuthError(WriteError):
    code = "unauthorized"


class ForbiddenError(WriteError):
    code = "forbidden"


class WritesDisabled(WriteError):
    code = "writes_disabled"


class ConflictError(WriteError):
    code = "idempotency_conflict"


class ConfirmationRequired(WriteError):
    code = "confirmation_required"


class ProposalError(WriteError):
    code = "proposal_invalid"


class BusyError(WriteError):
    code = "busy"
    retryable = True
