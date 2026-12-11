"""Standardized application error definitions."""

from typing import Any

from fastapi import HTTPException, status


class StampedeException(HTTPException):
    """Base exception for application errors following api_contract conventions."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(status_code=status_code, detail=message)
        self.code = code
        self.message = message
        self.details = details or {}


class BadRequestException(StampedeException):
    def __init__(
        self, message: str, code: str = "BAD_REQUEST", details: dict[str, Any] | None = None
    ):
        super().__init__(
            status_code=status.HTTP_400_BAD_REQUEST, code=code, message=message, details=details
        )


class UnauthorizedException(StampedeException):
    def __init__(
        self,
        message: str = "Unauthorized",
        code: str = "UNAUTHORIZED",
        details: dict[str, Any] | None = None,
    ):
        super().__init__(
            status_code=status.HTTP_401_UNAUTHORIZED, code=code, message=message, details=details
        )


class ForbiddenException(StampedeException):
    def __init__(
        self,
        message: str = "Forbidden",
        code: str = "FORBIDDEN",
        details: dict[str, Any] | None = None,
    ):
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN, code=code, message=message, details=details
        )


class NotFoundException(StampedeException):
    def __init__(
        self,
        message: str = "Resource not found",
        code: str = "NOT_FOUND",
        details: dict[str, Any] | None = None,
    ):
        super().__init__(
            status_code=status.HTTP_404_NOT_FOUND, code=code, message=message, details=details
        )


class ConflictException(StampedeException):
    def __init__(
        self,
        message: str = "Conflict",
        code: str = "CONFLICT",
        details: dict[str, Any] | None = None,
    ):
        super().__init__(
            status_code=status.HTTP_409_CONFLICT, code=code, message=message, details=details
        )
