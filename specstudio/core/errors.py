from __future__ import annotations


class ApiError(Exception):
    """An error that is safe to show to the client. Never put secrets in here."""

    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details or {}

    def to_dict(self) -> dict:
        d = {"error": {"code": self.code, "message": self.message}}
        if self.details:
            d["error"]["details"] = self.details
        return d


def not_found(what: str = "المورد") -> ApiError:
    return ApiError(404, "not_found", f"{what} غير موجود")


def conflict(code: str, message: str, **details) -> ApiError:
    return ApiError(409, code, message, details)


def bad(code: str, message: str, **details) -> ApiError:
    return ApiError(400, code, message, details)
