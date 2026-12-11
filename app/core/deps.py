"""FastAPI dependency injection: database session, user auth, and role guards."""

import uuid
from collections.abc import Callable

import jwt
from fastapi import Depends, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.errors import StampedeException
from app.core.security import decode_access_token
from app.db.models import User, UserRole
from app.db.session import get_db

security_bearer = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security_bearer),
    db: Session = Depends(get_db),
) -> User:
    """Extract and validate the JWT Bearer token and return the User instance."""
    if credentials is None:
        raise StampedeException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="UNAUTHORIZED",
            message="Authentication credentials were not provided.",
        )

    token = credentials.credentials
    try:
        payload = decode_access_token(token)
        user_id_str: str | None = payload.get("sub")
        if user_id_str is None:
            raise StampedeException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                code="INVALID_TOKEN",
                message="Malformed token claims.",
            )
        user_id = uuid.UUID(user_id_str)
    except (jwt.PyJWTError, ValueError):
        raise StampedeException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="INVALID_TOKEN",
            message="Token is invalid or expired.",
        ) from None

    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise StampedeException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="USER_NOT_FOUND",
            message="User associated with this token does not exist.",
        )

    return user


def require_role(*allowed_roles: UserRole) -> Callable[[User], User]:
    """Role-guard dependency factory ensuring the current user has permitted roles."""

    def role_checker(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in allowed_roles:
            raise StampedeException(
                status_code=status.HTTP_403_FORBIDDEN,
                code="FORBIDDEN",
                message="User does not have permission to perform this action.",
            )
        return current_user

    return role_checker
