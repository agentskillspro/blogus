"""Errors that stop a blogus command.

Every error has a stable `code`, a human `message` and `next`: the commands
that would get the user (or an agent) unstuck. The CLI turns them into exit
code 2 and, with --json, into the envelope's `error` object.
"""


class BlogusError(Exception):
    code = "error"

    def __init__(self, message: str, next: list[str] | None = None, code: str | None = None):
        super().__init__(message)
        self.message = message
        self.next = list(next or [])
        if code:
            self.code = code

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "next": self.next}


class NotInitialized(BlogusError):
    code = "not_initialized"


class LockMissing(BlogusError):
    code = "lock_missing"


class LockInvalid(BlogusError):
    code = "lock_invalid"


class NotFound(BlogusError):
    code = "not_found"


class AlreadyExists(BlogusError):
    code = "already_exists"


class InvalidInput(BlogusError):
    code = "invalid_input"


class NeedsConfirmation(BlogusError):
    code = "needs_confirmation"


class LLMExtraMissing(BlogusError):
    code = "llm_extra_missing"


class ProviderKeyMissing(BlogusError):
    code = "provider_key_missing"


class ProviderError(BlogusError):
    code = "provider_error"


class GitUnavailable(BlogusError):
    code = "git_unavailable"


class ApiError(BlogusError):
    code = "api_error"


class NotSignedIn(ApiError):
    code = "not_signed_in"
